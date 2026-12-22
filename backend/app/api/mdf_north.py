from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from re import IGNORECASE, search
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import require_permission
from app.db.session import get_db
from app.models.items import Item, ItemKind
from app.models.mdf_north import MdfMove, MdfPosition
from app.models.purchasing import PurchaseRequest
from app.models.users import User
from app.services.materials import is_mdf

router = APIRouter(prefix="/mdf-north", tags=["mdf-north"])
view = require_permission("production_tasks.report", "production_tasks.manage", "materials.manage", "purchasing.manage")
operate = require_permission("production_tasks.report", "production_tasks.manage", "materials.manage")
manage = require_permission("production_tasks.manage", "materials.manage")
buy = require_permission("production_tasks.manage", "purchasing.manage")
Positive = Annotated[int, Field(gt=0, le=1_000_000, strict=True)]


def today() -> date:
    return datetime.now(ZoneInfo("Europe/Moscow")).date()


def label(position: MdfPosition, item: Item) -> str:
    return f"{item.name} · {position.thickness_mm.normalize():f} × {position.width_mm} × {position.length_mm} мм"


def thickness_from_name(name: str) -> Decimal | None:
    match = search(r"(\d+(?:[.,]\d+)?)\s*мм\b", name, flags=IGNORECASE)
    return Decimal(match.group(1).replace(",", ".")) if match else None


def positions(db: Session):
    return db.execute(
        select(MdfPosition, Item).join(Item, Item.id == MdfPosition.item_id)
        .order_by(MdfPosition.thickness_mm, Item.name, MdfPosition.width_mm, MdfPosition.length_mm)
    ).all()


def totals(db: Session):
    return dict(db.execute(select(MdfMove.position_id, func.sum(MdfMove.quantity)).group_by(MdfMove.position_id)).all())


@router.get("")
def stock(db: Session = Depends(get_db), user: User = Depends(view)):
    balances = totals(db)
    return [{
        "id": p.id, "item_id": i.id, "name": label(p, i), "balance": balances.get(p.id, 0),
    } for p, i in positions(db)]


@router.get("/catalog")
def catalog(db: Session = Depends(get_db), user: User = Depends(manage)):
    items = db.scalars(select(Item).join(ItemKind, ItemKind.id == Item.kind_id)
                       .where(ItemKind.code == "material", Item.is_active.is_(True)).order_by(Item.name))
    return [{"id": item.id, "name": item.name, "thickness_mm": thickness_from_name(item.name)}
            for item in items if is_mdf(item)]


class PositionIn(BaseModel):
    item_id: int
    thickness_mm: Decimal | None = Field(None, gt=0, le=1000, max_digits=8, decimal_places=2)
    width_mm: Positive
    length_mm: Positive


@router.post("/positions", status_code=201)
def add_position(payload: PositionIn, db: Session = Depends(get_db), user: User = Depends(manage)):
    item = db.get(Item, payload.item_id)
    if not item or item.kind.code != "material" or not item.is_active or not is_mdf(item):
        raise HTTPException(422, "Выберите действующую позицию МДФ")
    thickness = thickness_from_name(item.name)
    if thickness is not None and payload.thickness_mm is not None and payload.thickness_mm != thickness:
        raise HTTPException(422, f"Толщина должна совпадать с позицией «{item.name}»")
    thickness = thickness if thickness is not None else payload.thickness_mm
    if thickness is None:
        raise HTTPException(422, "Укажите толщину листа")
    position = MdfPosition(**payload.model_dump(exclude={"thickness_mm"}), thickness_mm=thickness)
    db.add(position)
    try:
        db.flush()
        position_id = position.id
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Такой формат позиции уже есть") from exc
    return {"id": position_id}


class LineIn(BaseModel):
    position_id: int
    quantity: Positive
    request_id: int | None = None


class MoveIn(BaseModel):
    kind: Literal["opening", "receipt", "issue"]
    day: date
    note: str | None = Field(None, max_length=255)
    lines: list[LineIn] = Field(min_length=1, max_length=100)


def lock_positions(db: Session, ids: set[int]):
    rows = db.scalars(select(MdfPosition).where(MdfPosition.id.in_(ids)).order_by(MdfPosition.id).with_for_update()).all()
    if len(rows) != len(ids):
        raise HTTPException(404, "Позиция МДФ не найдена")
    return {row.id: row for row in rows}


def check_balance(db: Session, position_id: int, day: date, change: int):
    amounts = dict(db.execute(select(MdfMove.day, func.sum(MdfMove.quantity))
                              .where(MdfMove.position_id == position_id)
                              .group_by(MdfMove.day)).all())
    amounts[day] = amounts.get(day, 0) + change
    running = 0
    for bucket, count in sorted(amounts.items()):
        running += count
        if running < 0:
            raise HTTPException(409, f"Недостаточно листов: позиция №{position_id}, {bucket:%d.%m.%Y}, не хватает {-running} л.")


def requested_received(db: Session, request_id: int) -> int:
    return db.scalar(select(func.coalesce(func.sum(MdfMove.quantity), 0)).where(MdfMove.request_id == request_id))


@router.post("/moves", status_code=201)
def add_move(payload: MoveIn, db: Session = Depends(get_db), user: User = Depends(operate)):
    if payload.day > today():
        raise HTTPException(422, "Дата операции ещё не наступила")
    ids = {line.position_id for line in payload.lines}
    if len(ids) != len(payload.lines):
        raise HTTPException(422, "Позиция повторяется в документе")
    lock_positions(db, ids)
    document = str(uuid4())
    for line in payload.lines:
        if payload.kind == "opening" and db.scalar(
            select(MdfMove.id).where(MdfMove.position_id == line.position_id).limit(1)
        ):
            raise HTTPException(409, "Начальный остаток можно внести только до первого движения позиции")
        quantity = -line.quantity if payload.kind == "issue" else line.quantity
        if quantity < 0:
            check_balance(db, line.position_id, payload.day, quantity)
        if line.request_id is not None:
            request = db.scalar(select(PurchaseRequest).where(PurchaseRequest.id == line.request_id).with_for_update())
            if payload.kind != "receipt" or not request or request.mdf_position_id != line.position_id or request.status == "closed":
                raise HTTPException(422, "Выберите открытую заявку на эту позицию")
            remaining = int(request.quantity) - requested_received(db, request.id)
            if quantity > remaining:
                raise HTTPException(409, f"По заявке осталось принять {remaining} л.")
            if quantity == remaining:
                request.status = "closed"
                request.closed_at = func.now()
        db.add(MdfMove(document=document, position_id=line.position_id, request_id=line.request_id,
                       kind=payload.kind, quantity=quantity, day=payload.day, created_by=user.id, note=payload.note))
    db.commit()
    return {"document": document}


class ReverseIn(BaseModel):
    reason: str = Field(min_length=1, max_length=255, pattern=r"\S")


@router.post("/moves/{move_id}/reverse")
def reverse_move(move_id: int, payload: ReverseIn, db: Session = Depends(get_db), user: User = Depends(operate)):
    move = db.get(MdfMove, move_id)
    if not move or move.reversal_of is not None:
        raise HTTPException(404, "Исходное движение не найдено")
    lock_positions(db, {move.position_id})
    if db.scalar(select(MdfMove.id).where(MdfMove.reversal_of == move_id)):
        raise HTTPException(409, "Движение уже отменено")
    if move.quantity > 0:
        check_balance(db, move.position_id, move.day, -move.quantity)
    if move.request_id is not None:
        request = db.scalar(select(PurchaseRequest).where(PurchaseRequest.id == move.request_id).with_for_update())
        request.status = "open"
        request.closed_at = None
    db.add(MdfMove(document=str(uuid4()), position_id=move.position_id, request_id=move.request_id,
                   reversal_of=move.id, kind=move.kind, quantity=-move.quantity, day=move.day,
                   created_by=user.id, note=payload.reason.strip()))
    db.commit()
    return {"ok": True}


class RequestIn(BaseModel):
    position_id: int
    quantity: Positive
    need_by: date
    note: str | None = Field(None, max_length=160)


@router.post("/requests", status_code=201)
def add_request(payload: RequestIn, db: Session = Depends(get_db), user: User = Depends(buy)):
    position = db.get(MdfPosition, payload.position_id)
    if not position:
        raise HTTPException(404, "Позиция МДФ не найдена")
    item = db.get(Item, position.item_id)
    note = f"Северный · {position.thickness_mm.normalize():f} × {position.width_mm} × {position.length_mm} мм · листы"
    request = PurchaseRequest(item_id=item.id, mdf_position_id=position.id, quantity=payload.quantity,
                              need_by=payload.need_by, note=f"{note}. {payload.note}" if payload.note else note,
                              origin="mdf_north", created_by=user.id)
    db.add(request)
    db.flush()
    request_id = request.id
    db.commit()
    return {"id": request_id}


@router.get("/requests")
def requests(db: Session = Depends(get_db), user: User = Depends(view)):
    receipts = (select(MdfMove.request_id, func.sum(MdfMove.quantity).label("received"))
                .where(MdfMove.request_id.is_not(None)).group_by(MdfMove.request_id).subquery())
    rows = db.execute(select(PurchaseRequest, func.coalesce(receipts.c.received, 0))
                      .outerjoin(receipts, receipts.c.request_id == PurchaseRequest.id)
                      .where(PurchaseRequest.mdf_position_id.is_not(None)).order_by(PurchaseRequest.id.desc()))
    return [{"id": req.id, "position_id": req.mdf_position_id, "quantity": int(req.quantity),
             "received": received, "need_by": req.need_by, "status": req.status} for req, received in rows]


@router.get("/report")
def report(start: date, end: date, position_id: int | None = None,
           db: Session = Depends(get_db), user: User = Depends(view)):
    if not start <= end <= today() or (end - start).days > 366:
        raise HTTPException(422, "Выберите период до 367 дней без будущих дат")
    names = {p.id: label(p, i) for p, i in positions(db)}
    if position_id is not None:
        names = {key: name for key, name in names.items() if key == position_id}
    first_days = dict(db.execute(select(MdfMove.position_id, func.min(MdfMove.day))
                                 .where(MdfMove.position_id.in_(names)).group_by(MdfMove.position_id)).all())
    rows = db.execute(select(MdfMove, User).join(User, User.id == MdfMove.created_by)
                      .where(MdfMove.day.between(start, end), MdfMove.position_id.in_(names))
                      .order_by(MdfMove.day.desc(), MdfMove.id.desc())).all()
    reversed_ids = set(db.scalars(select(MdfMove.reversal_of).where(MdfMove.reversal_of.in_([m.id for m, _ in rows]))))
    usage = defaultdict(int)
    movements = []
    for move, author in rows:
        if move.kind == "issue":
            usage[move.position_id, move.day - timedelta(days=move.day.weekday())] -= move.quantity
        movements.append({"id": move.id, "document": move.document, "name": names[move.position_id],
                          "day": move.day, "kind": move.kind, "quantity": move.quantity, "note": move.note,
                          "author": author.username, "request_id": move.request_id, "reversal_of": move.reversal_of,
                          "reversed": move.id in reversed_ids})
    weeks = []
    for key, name in names.items():
        if key not in first_days or first_days[key] > end:
            continue
        first = max(start, first_days[key])
        week = first - timedelta(days=first.weekday())
        while week <= end:
            days = (min(end, week + timedelta(days=6)) - max(first, week)).days + 1
            consumed = usage[key, week]
            weeks.append({"week": week, "name": name, "days": days, "used": consumed, "average": round(consumed / days, 2)})
            week += timedelta(days=7)
    return {"moves": movements, "weeks": sorted(weeks, key=lambda row: (row["week"], row["name"]), reverse=True)}
