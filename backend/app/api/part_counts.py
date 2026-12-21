"""Инвентаризация по месту (27.10; до того — пересчёт п/ф на участке, 06.10).
Модель и смысл — models/part_counts.py, логика — services/stock_counts.py
(п/ф — services/part_counts.py). Право — по виду: что в месте можно
считать, решают права на виды (services/stock_counts.PLACE_KINDS)."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, joinedload

from app.core.security import get_permission_codes, require_permission
from app.db.session import get_db
from app.models.areas import Area
from app.models.dictionaries import MaterialSku, Part, PartStage
from app.models.items import Item, ItemGroup, item_unit, sku_item_name
from app.models.part_counts import (
    COUNT_CLOSED,
    COUNT_IN_PROGRESS,
    DECISION_KEEP,
    KIND_FG,
    KIND_FILM,
    KIND_MATERIAL,
    KIND_PF,
    PLACE_AREA,
    PLACE_FG,
    PLACE_MATERIALS,
    PLACE_WAREHOUSE,
    PartCountLine,
    PartCountSession,
)
from app.models.sites import Site
from app.models.storage import Rack, Warehouse
from app.models.units import MaterialUnit, UnitStatus
from app.models.users import User
from app.services import part_counts as pf
from app.services import stock_counts as svc

router = APIRouter(prefix="/part-counts", tags=["part-counts"])

# допуск к инвентаризации — любое право на пересчёт какого-нибудь вида; что
# именно в месте можно считать — по видам (_kinds)
count_any = require_permission(*sorted({c for kinds in svc.PLACE_KINDS.values() for _, codes in kinds for c in codes}))

PLACE_LABEL = {PLACE_AREA: "Участок", PLACE_WAREHOUSE: "Склад плёнки", PLACE_MATERIALS: "Склад материалов", PLACE_FG: "Склад ГП"}


def _kinds(user: User, place_type: str) -> list[str]:
    return svc.kinds_for(place_type, get_permission_codes(user), user.is_superuser)


def _require(user: User, s: PartCountSession) -> None:
    if not _kinds(user, s.place_type):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет прав на инвентаризацию этого места")


class ScopeIn(BaseModel):
    group_ids: list[int] = []
    # стадии позиции: blank / bare / laminated / stripped
    stages: list[str] = []
    rack_id: int | None = None
    cell_codes: list[str] = Field(default_factory=list)


class SessionCreate(BaseModel):
    place_type: str = PLACE_AREA
    place_ref: str | None = None
    area: str | None = None  # прежний вызов — участок
    scope: ScopeIn = ScopeIn()
    note: str | None = Field(default=None, max_length=255)
    kinds: list[str] = []


class LineOut(BaseModel):
    id: int
    kind: str
    name: str
    unit: str
    detail: str | None  # этап п/ф / «рулон 1250 мм» / площадка
    lot: str | None  # номер партии / рулона
    part_unit_id: int | None
    material_unit_id: int | None
    part_id: int | None
    item_id: int | None
    group_name: str | None
    stage_id: int | None
    stage_name: str | None
    manufactured_at: str | None
    location_code: str | None
    dimensions: str | None = None
    elsewhere: str | None  # плёнка, найденная тут, а по учёту — в другом месте
    expected_qty: float
    counted_qty: float | None
    diff: float | None
    decision: str | None
    allowed: list[str]
    reason: str | None
    note: str | None
    result_part_unit_id: int | None


class SessionOut(BaseModel):
    id: int
    place_type: str
    place_ref: str | None
    place_name: str
    area: str | None
    area_name: str
    kinds: list[str]
    scope: dict | None
    status: str
    note: str | None
    started_by: int
    started_at: datetime
    closed_at: datetime | None
    lines_total: int
    lines_counted: int
    lines_diff: int
    lines_open: int  # расхождения без решения (после закрытия)


class SessionDetail(SessionOut):
    lines: list[LineOut]


def _session(db: Session, session_id: int, user: User) -> PartCountSession:
    s = db.get(PartCountSession, session_id)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Пересчёт не найден")
    _require(user, s)
    return s


def _line(db: Session, s: PartCountSession, line_id: int) -> PartCountLine:
    line = db.get(PartCountLine, line_id)
    if line is None or line.session_id != s.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Строка не найдена")
    return line


def _place_name(db: Session, s: PartCountSession) -> str:
    if s.place_type == PLACE_AREA:
        a = db.get(Area, s.area) if s.area else None
        return a.name if a else (s.area or "—")
    if s.place_type == PLACE_WAREHOUSE:
        w = db.get(Warehouse, int(s.place_ref)) if s.place_ref else None
        return w.name if w else "склад"
    if s.place_type == PLACE_FG:
        site = db.get(Site, int(s.place_ref)) if s.place_ref else None
        return f"Склад ГП · {site.name}" if site else "Склад ГП"
    return "Склад материалов"


def _summary(db: Session, s: PartCountSession, lines: list[PartCountLine], user: User) -> dict:
    diffs = [ln for ln in lines if pf.diff_of(float(ln.expected_qty), None if ln.counted_qty is None else float(ln.counted_qty))]
    name = _place_name(db, s)
    # Только те виды, которые РЕАЛЬНО есть в строках, либо если строк пока 0 — из охвата scope.kinds, иначе из доступных
    lines_kinds = sorted({ln.kind for ln in lines})
    if lines_kinds:
        kinds = lines_kinds
    elif s.scope and isinstance(s.scope, dict) and s.scope.get("kinds"):
        kinds = sorted(s.scope["kinds"])
    else:
        kinds = sorted(_kinds(user, s.place_type))
    return dict(
        id=s.id, place_type=s.place_type, place_ref=s.place_ref, place_name=name, area=s.area, area_name=name,
        kinds=kinds, scope=s.scope, status=s.status, note=s.note,
        started_by=s.started_by, started_at=s.started_at, closed_at=s.closed_at, lines_total=len(lines),
        lines_counted=sum(1 for ln in lines if ln.counted_qty is not None), lines_diff=len(diffs),
        lines_open=sum(1 for ln in diffs if ln.decision is None),
    )


def _lines_out(db: Session, s: PartCountSession, lines: list[PartCountLine]) -> list[LineOut]:
    from app.models.part_units import PartUnit
    from app.services.warehouses import rack_warehouse_names, resolve_warehouse_name

    part_ids = {ln.part_id for ln in lines if ln.part_id}
    parts = {p.id: p for p in db.query(Part).filter(Part.id.in_(part_ids))} if part_ids else {}
    stage_ids = {ln.stage_id for ln in lines if ln.stage_id}
    stages = {st.id: st for st in db.query(PartStage).filter(PartStage.id.in_(stage_ids))} if stage_ids else {}
    pu_ids = {ln.part_unit_id for ln in lines if ln.part_unit_id}
    punits = {u.id: u for u in db.query(PartUnit).filter(PartUnit.id.in_(pu_ids))} if pu_ids else {}
    mu_ids = {ln.material_unit_id for ln in lines if ln.material_unit_id}
    munits = (
        {
            u.id: u
            for u in db.query(MaterialUnit)
            .options(
                joinedload(MaterialUnit.material_sku).joinedload(MaterialSku.material),
                joinedload(MaterialUnit.material_sku).joinedload(MaterialSku.color),
                joinedload(MaterialUnit.material_sku).joinedload(MaterialSku.thickness),
                joinedload(MaterialUnit.material_sku).joinedload(MaterialSku.manufacturer),
            )
            .filter(MaterialUnit.id.in_(mu_ids))
        }
        if mu_ids
        else {}
    )
    item_ids = {p.item_id for p in parts.values() if p.item_id} | {ln.item_id for ln in lines if ln.item_id}
    items = {i.id: i for i in db.query(Item).filter(Item.id.in_(item_ids))} if item_ids else {}
    groups = {g.id: g.name for g in db.query(ItemGroup)}
    sites = {x.id: x.name for x in db.query(Site)}
    areas = {a.code: a.name for a in db.query(Area)}
    wh = rack_warehouse_names(db) if munits else {}
    out = []
    for ln in lines:
        exp = float(ln.expected_qty)
        cnt = None if ln.counted_qty is None else float(ln.counted_qty)
        base = dict(
            id=ln.id, kind=ln.kind, part_unit_id=ln.part_unit_id, material_unit_id=ln.material_unit_id, part_id=ln.part_id,
            stage_id=ln.stage_id, expected_qty=exp, counted_qty=cnt, diff=pf.diff_of(exp, cnt), decision=ln.decision,
            allowed=pf.allowed_decisions(exp, cnt) if ln.decision is None else [], reason=ln.reason, note=ln.note,
            result_part_unit_id=ln.result_part_unit_id, manufactured_at=None, location_code=None, elsewhere=None,
            stage_name=None, lot=None, detail=None, group_name=None, item_id=ln.item_id, dimensions=None,
        )
        if ln.kind == KIND_PF:
            part = parts.get(ln.part_id)
            item = items.get(part.item_id) if part and part.item_id else None
            unit = punits.get(ln.part_unit_id) if ln.part_unit_id else None
            st = stages.get(ln.stage_id)
            dims = None
            if part:
                p_dims = []
                if part.length_m:
                    p_dims.append(f"{round(float(part.length_m) * 1000):g}")
                if part.width_mm:
                    p_dims.append(f"{float(part.width_mm):g}")
                if p_dims:
                    dims = " × ".join(p_dims) + " мм"
            base.update(
                name=part.name if part else f"#{ln.part_id}", unit="шт", item_id=item.id if item else None,
                group_name=groups.get(item.group_id) if item and item.group_id else None,
                stage_name=st.name if st else "—", detail=st.name if st else None,
                lot=f"П-{ln.part_unit_id}" if ln.part_unit_id else None,
                manufactured_at=unit.manufactured_at.isoformat() if unit and unit.manufactured_at else None,
                location_code=unit.location_code if unit else None,
                dimensions=dims,
            )
        elif ln.kind == KIND_FILM:
            u = munits.get(ln.material_unit_id)
            sku = u.material_sku if u else None
            here = u is not None and (ln.expected_qty > 0 or svc.film_is_here(db, s, u))
            where = None
            if u is not None and not here:
                where = areas.get(u.area) if u.area else resolve_warehouse_name(wh, u.location_code) or u.status.value.replace("_", " ")
            base.update(
                name=sku_item_name(sku.material.name, sku.color.name, sku.thickness.value_mm, sku.manufacturer.name) if sku else "плёнка",
                unit="м", item_id=sku.item_id if sku else None, lot=f"№{ln.material_unit_id}",
                detail=f"{'штрипс' if u.is_strip else 'рулон'} {float(u.width_mm):g} мм" if u else None,
                dimensions=f"{float(u.width_mm):g} мм" if u else None,
                location_code=u.location_code if u else None, elsewhere=where,
                manufactured_at=u.created_at.date().isoformat() if u and u.created_at else None,
            )
        else:
            item = items.get(ln.item_id)
            base.update(
                name=item.name if item else f"#{ln.item_id}", unit=item_unit(item) if item else "",
                group_name=groups.get(item.group_id) if item and item.group_id else None,
                detail=sites.get(ln.site_id) if ln.kind == KIND_FG else None,
            )
        out.append(LineOut(**base))
    if s.place_type == PLACE_AREA:
        order = {KIND_PF: 0, KIND_FILM: 1, KIND_MATERIAL: 2, KIND_FG: 3}
    else:
        order = {KIND_FILM: 0, KIND_PF: 1, KIND_MATERIAL: 2, KIND_FG: 3}
    # плёнка — по ячейке (идут вдоль стеллажей), прочее — по группе и названию
    out.sort(key=lambda x: (order.get(x.kind, 9), x.location_code or "яяя" if x.kind == KIND_FILM else "", x.group_name or "", x.name,
                            x.stage_name or "", x.manufactured_at or "", x.id))
    return out


def _detail(db: Session, s: PartCountSession, user: User) -> SessionDetail:
    lines = db.query(PartCountLine).filter(PartCountLine.session_id == s.id).all()
    return SessionDetail(**_summary(db, s, lines, user), lines=_lines_out(db, s, lines))


class PlaceOut(BaseModel):
    place_type: str
    place_ref: str | None
    name: str
    group: str
    kinds: list[str]


@router.get("/places", response_model=list[PlaceOut])
def places(db: Session = Depends(get_db), user: User = Depends(count_any)) -> list[PlaceOut]:
    """Места, которые этот пользователь может пересчитать, и что в них считается."""
    out: list[PlaceOut] = []
    if k := _kinds(user, PLACE_WAREHOUSE):
        for w in db.query(Warehouse).filter(Warehouse.is_active.is_(True)).order_by(Warehouse.name):
            out.append(PlaceOut(place_type=PLACE_WAREHOUSE, place_ref=str(w.id), name=w.name, group=PLACE_LABEL[PLACE_WAREHOUSE], kinds=k))
    if k := _kinds(user, PLACE_AREA):
        for a in db.query(Area).filter(Area.is_active.is_(True)).order_by(Area.name):
            out.append(PlaceOut(place_type=PLACE_AREA, place_ref=a.code, name=a.name, group=PLACE_LABEL[PLACE_AREA], kinds=k))
    if k := _kinds(user, PLACE_MATERIALS):
        out.append(PlaceOut(place_type=PLACE_MATERIALS, place_ref=None, name="Склад материалов", group=PLACE_LABEL[PLACE_MATERIALS], kinds=k))
    if k := _kinds(user, PLACE_FG):
        for site in db.query(Site).filter(Site.is_active.is_(True)).order_by(Site.name):
            out.append(PlaceOut(place_type=PLACE_FG, place_ref=str(site.id), name=f"Склад ГП · {site.name}", group=PLACE_LABEL[PLACE_FG], kinds=k))
    return out


@router.get("", response_model=list[SessionOut])
def list_sessions(db: Session = Depends(get_db), user: User = Depends(count_any)) -> list[SessionOut]:
    sessions = db.query(PartCountSession).order_by(PartCountSession.started_at.desc()).limit(200).all()
    out = []
    for s in sessions:
        if not _kinds(user, s.place_type):
            continue
        lines = db.query(PartCountLine).filter(PartCountLine.session_id == s.id).all()
        out.append(SessionOut(**_summary(db, s, lines, user)))
    return out


def _warehouse_scope(db: Session, warehouse_id: int, payload: ScopeIn) -> dict:
    scope = payload.model_dump(exclude_defaults=True)
    if payload.rack_id is None and not payload.cell_codes:
        return scope
    rack = db.get(Rack, payload.rack_id) if payload.rack_id is not None else None
    if not rack or not rack.is_active or rack.warehouse_id != warehouse_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Выберите действующий стеллаж этого склада")
    rack_cells = svc.rack_cell_codes(rack)
    requested = {code.strip().upper() for code in payload.cell_codes}
    if not requested.issubset(set(rack_cells)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Ячейки должны принадлежать выбранному стеллажу")
    scope.update(rack_code=rack.code, only_selected_cells=bool(requested),
                 cell_codes=[code for code in rack_cells if not requested or code in requested])
    return scope


@router.post("/warehouse-preview")
def warehouse_preview(
    payload: SessionCreate, db: Session = Depends(get_db), user: User = Depends(count_any),
) -> dict[str, int]:
    if not _kinds(user, PLACE_WAREHOUSE):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет прав на инвентаризацию склада")
    ref = payload.place_ref or ""
    if not ref.isdigit() or db.get(Warehouse, int(ref)) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Склад не найден")
    scope = _warehouse_scope(db, int(ref), payload.scope)
    draft = PartCountSession(place_type=PLACE_WAREHOUSE, place_ref=ref, scope=scope)
    units = svc.film_at_place(db, draft)
    return {"expected_units": sum(qty > 0 for qty in svc.film_remaining(db, units).values())}


@router.post("", response_model=SessionDetail, status_code=status.HTTP_201_CREATED)
def start_session(payload: SessionCreate, db: Session = Depends(get_db), user: User = Depends(count_any)) -> SessionDetail:
    """Открыть инвентаризацию места: лист — всё, что там по учёту, тех видов,
    которые этот пользователь вправе считать."""
    place_type = payload.place_type
    ref = payload.place_ref if place_type != PLACE_AREA else (payload.place_ref or payload.area)
    if place_type not in PLACE_LABEL:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестное место")
    available_kinds = _kinds(user, place_type)
    if not available_kinds:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет прав на инвентаризацию этого места")
    target_kinds = [k for k in payload.kinds if k in available_kinds] if payload.kinds else available_kinds
    if not target_kinds:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Не выбраны виды продукции для пересчёта")
    if place_type == PLACE_AREA and (not ref or db.get(Area, ref) is None):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Участок не найден")
    if place_type == PLACE_WAREHOUSE and (not (ref or "").isdigit() or db.get(Warehouse, int(ref)) is None):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Склад не найден")
    if place_type == PLACE_FG and (not (ref or "").isdigit() or db.get(Site, int(ref)) is None):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Площадка не найдена")
    scope = payload.scope.model_dump(exclude_defaults=True)
    if place_type == PLACE_WAREHOUSE:
        db.query(Warehouse.id).filter(Warehouse.id == int(ref)).with_for_update().one()
        scope = _warehouse_scope(db, int(ref), payload.scope)
    elif payload.scope.rack_id is not None or payload.scope.cell_codes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Стеллаж можно выбрать в складской ревизии")
    # одна открытая инвентаризация на место: расхождение берётся из листа, и
    # два листа одного места провели бы одну недостачу дважды (28.10)
    place_ref = str(int(ref)) if place_type == PLACE_WAREHOUSE else (ref if place_type != PLACE_MATERIALS else None)
    busy = (
        db.query(PartCountSession.id)
        .filter(
            PartCountSession.status == COUNT_IN_PROGRESS,
            PartCountSession.place_type == place_type,
            # у участка — по area: в пересчётах п/ф до 27.10 place_ref пуст
            PartCountSession.area == ref if place_type == PLACE_AREA
            else PartCountSession.place_ref.is_(None) if place_ref is None
            else PartCountSession.place_ref == place_ref,
        )
        .first()
    )
    if busy:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"По этому месту уже идёт инвентаризация №{busy.id} — продолжите её или отмените"
        )
    if payload.kinds:
        scope["kinds"] = target_kinds
    s = PartCountSession(
        place_type=place_type, place_ref=place_ref,
        area=ref if place_type == PLACE_AREA else None, scope=scope or None,
        status=COUNT_IN_PROGRESS, note=payload.note, started_by=user.id,
    )
    db.add(s)
    db.flush()
    svc.build_lines(db, s, target_kinds)
    db.commit()
    return _detail(db, s, user)


@router.get("/{session_id}", response_model=SessionDetail)
def get_session(session_id: int, db: Session = Depends(get_db), user: User = Depends(count_any)) -> SessionDetail:
    return _detail(db, _session(db, session_id, user), user)


class CountIn(BaseModel):
    counted_qty: float | None = Field(default=None, ge=0)


class PartGroupCountIn(BaseModel):
    part_id: int
    stage_id: int | None = None
    counted_qty: float | None = Field(default=None, ge=0)


def _set_count(db: Session, s: PartCountSession, line: PartCountLine, qty: float | None, user: User) -> None:
    if not (line.kind == KIND_PF and line.part_unit_id is None):
        line.expected_qty = svc.current_expected(db, s, line)
    line.counted_qty = qty
    line.counted_by = user.id if qty is not None else None
    line.counted_at = datetime.now(timezone.utc) if qty is not None else None


@router.put("/{session_id}/lines/{line_id}", response_model=SessionDetail)
def set_count(
    session_id: int, line_id: int, payload: CountIn, db: Session = Depends(get_db), user: User = Depends(count_any)
) -> SessionDetail:
    """Факт по строке. «По учёту» обновляется в этот момент — если успели
    отчитаться, выдать или отгрузить после открытия, сравниваем с тем, что
    числилось сейчас."""
    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    _set_count(db, s, _line(db, s, line_id), payload.counted_qty, user)
    db.commit()
    return _detail(db, s, user)


@router.put("/{session_id}/parts/count", response_model=SessionDetail)
def set_part_group_count(
    session_id: int, payload: PartGroupCountIn, db: Session = Depends(get_db), user: User = Depends(count_any)
) -> SessionDetail:
    """Ввод фактического остатка по детали (П/Ф). Объединяет все партии этой детали,
    актуализирует учётный остаток и распределяет факт по партиям."""
    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    now = datetime.now(timezone.utc)
    q = (
        db.query(PartCountLine)
        .filter(PartCountLine.session_id == s.id, PartCountLine.kind == KIND_PF, PartCountLine.part_id == payload.part_id)
    )
    if payload.stage_id is not None:
        q = q.filter(PartCountLine.stage_id == payload.stage_id)
    lines = q.all()
    if not lines:
        if payload.counted_qty is not None and payload.counted_qty > 0:
            stage_id = payload.stage_id
            if stage_id is None and s.area:
                stage = pf.stage_at_area(db, payload.part_id, s.area)
                if stage:
                    stage_id = stage.id
            extra_line = PartCountLine(
                session_id=s.id, kind=KIND_PF, part_id=payload.part_id, stage_id=stage_id,
                expected_qty=0, counted_qty=payload.counted_qty, counted_by=user.id, counted_at=now
            )
            db.add(extra_line)
            db.commit()
            return _detail(db, s, user)
        else:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Строки детали не найдены")

    # Актуализируем учёт
    for ln in lines:
        if ln.part_unit_id is not None:
            ln.expected_qty = svc.current_expected(db, s, ln)

    total_expected = sum(float(ln.expected_qty) for ln in lines)

    if payload.counted_qty is None:
        for ln in lines:
            ln.counted_qty = None
            ln.counted_by = None
            ln.counted_at = None
    else:
        target = float(payload.counted_qty)
        if target == total_expected:
            for ln in lines:
                ln.counted_qty = float(ln.expected_qty)
                ln.counted_by = user.id
                ln.counted_at = now
        elif target < total_expected:
            from app.models.part_units import PartUnit
            pu_ids = {ln.part_unit_id for ln in lines if ln.part_unit_id}
            punits = {u.id: u for u in db.query(PartUnit).filter(PartUnit.id.in_(pu_ids))} if pu_ids else {}
            sorted_lines = sorted(
                lines,
                key=lambda l: (
                    punits[l.part_unit_id].manufactured_at
                    if l.part_unit_id and l.part_unit_id in punits and punits[l.part_unit_id].manufactured_at
                    else datetime.max.replace(tzinfo=timezone.utc),
                    l.id,
                ),
            )
            rem = target
            for ln in sorted_lines:
                exp = float(ln.expected_qty)
                take = min(exp, rem)
                ln.counted_qty = take
                ln.counted_by = user.id
                ln.counted_at = now
                rem = max(0.0, rem - take)
        else:
            for ln in lines[:-1]:
                ln.counted_qty = float(ln.expected_qty)
                ln.counted_by = user.id
                ln.counted_at = now
            last_ln = lines[-1]
            last_ln.counted_qty = float(last_ln.expected_qty) + (target - total_expected)
            last_ln.counted_by = user.id
            last_ln.counted_at = now

    db.commit()
    return _detail(db, s, user)


class ExtraIn(BaseModel):
    kind: str = KIND_PF
    part_id: int | None = None
    part_unit_id: int | None = None
    item_id: int | None = None
    material_unit_id: int | None = None
    counted_qty: float | None = Field(default=None, gt=0)
    location_code: str | None = None


@router.post("/{session_id}/lines", response_model=SessionDetail, status_code=status.HTTP_201_CREATED)
def add_extra(session_id: int, payload: ExtraIn, db: Session = Depends(get_db), user: User = Depends(count_any)) -> SessionDetail:
    """Найдено сверх листа: п/ф — деталь с операцией на этом участке;
    материал / изделие — позиция; плёнка — рулон по номеру бирки (если он
    уже в листе — просто отмечается найденным)."""
    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    if payload.kind not in _kinds(user, s.place_type):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Этот вид в этом месте не считается")
    now = datetime.now(timezone.utc)
    if payload.kind == KIND_PF:
        if payload.part_unit_id:
            from app.models.part_units import PartUnit
            pu = db.get(PartUnit, payload.part_unit_id)
            if pu is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Партия ПФ не найдена")
            line = (
                db.query(PartCountLine)
                .filter(PartCountLine.session_id == s.id, PartCountLine.part_unit_id == pu.id)
                .first()
            )
            if line is not None:
                if line.counted_qty is None or payload.counted_qty:
                    _set_count(db, s, line, payload.counted_qty or float(line.expected_qty), user)
            else:
                qty = payload.counted_qty or float(pu.quantity)
                db.add(PartCountLine(session_id=s.id, kind=KIND_PF, part_unit_id=pu.id, part_id=pu.part_id, stage_id=pu.stage_id, expected_qty=0,
                                     counted_qty=qty, counted_by=user.id, counted_at=now))
        elif payload.part_id is None or not payload.counted_qty:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Укажите деталь и количество")
        else:
            stage = pf.stage_at_area(db, payload.part_id, s.area)
            if stage is None:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "У этой детали нет операции на этом участке")
            db.add(PartCountLine(session_id=s.id, kind=KIND_PF, part_id=payload.part_id, stage_id=stage.id, expected_qty=0,
                                 counted_qty=payload.counted_qty, counted_by=user.id, counted_at=now))
    elif payload.kind == KIND_FILM:
        unit = db.get(MaterialUnit, payload.material_unit_id) if payload.material_unit_id else None
        if unit is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Рулона с таким номером нет — заведите его приёмкой без документа")
        line = (
            db.query(PartCountLine)
            .filter(PartCountLine.session_id == s.id, PartCountLine.material_unit_id == unit.id)
            .first()
        )
        if line is not None:
            if line.counted_qty is None or payload.counted_qty:
                _set_count(db, s, line, payload.counted_qty or float(line.expected_qty), user)
        else:
            rem = svc.film_remaining(db, [unit])[unit.id] if unit.status.value != "Списан" else 0.0
            qty = payload.counted_qty or rem
            if not qty:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Рулон списан — укажите, сколько метров нашли")
            db.add(PartCountLine(session_id=s.id, kind=KIND_FILM, material_unit_id=unit.id, expected_qty=0,
                                 counted_qty=qty, counted_by=user.id, counted_at=now))
    else:
        item = db.get(Item, payload.item_id) if payload.item_id else None
        if item is None or not payload.counted_qty:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Укажите позицию и количество")
        dup = db.query(PartCountLine).filter(PartCountLine.session_id == s.id, PartCountLine.item_id == item.id).first()
        if dup is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "Эта позиция уже в листе — введите факт в её строке")
        site_id = int(s.place_ref) if payload.kind == KIND_FG else None
        db.add(PartCountLine(session_id=s.id, kind=payload.kind, item_id=item.id, site_id=site_id, expected_qty=0,
                             counted_qty=payload.counted_qty, counted_by=user.id, counted_at=now))
    db.commit()
    return _detail(db, s, user)


@router.delete("/{session_id}/lines/{line_id}", response_model=SessionDetail)
def remove_extra(session_id: int, line_id: int, db: Session = Depends(get_db), user: User = Depends(count_any)) -> SessionDetail:
    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    line = _line(db, s, line_id)
    if line.part_unit_id is not None or (line.kind != KIND_PF and float(line.expected_qty) > 0):
        raise HTTPException(status.HTTP_409_CONFLICT, "Строку из листа не удалить — введите факт 0")
    db.delete(line)
    db.commit()
    return _detail(db, s, user)


@router.post("/{session_id}/close", response_model=SessionDetail)
def close_session(session_id: int, db: Session = Depends(get_db), user: User = Depends(count_any)) -> SessionDetail:
    """Закрыть пересчёт: факт больше не меняется, по расхождениям —
    решения. Не посчитанные строки остаются как по учёту."""
    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    s.status = COUNT_CLOSED
    s.closed_by = user.id
    s.closed_at = datetime.now(timezone.utc)
    db.commit()
    return _detail(db, s, user)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancel_session(session_id: int, db: Session = Depends(get_db), user: User = Depends(count_any)) -> None:
    """Отменить пересчёт, пока он открыт, — ничего ещё не применялось."""
    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Закрытый пересчёт не отменяется")
    db.query(PartCountLine).filter(PartCountLine.session_id == s.id).delete()
    db.delete(s)
    db.commit()


class ResolveIn(BaseModel):
    decision: str
    reason: str | None = None
    note: str | None = Field(default=None, max_length=200)


def _resolve_one(db: Session, s: PartCountSession, line: PartCountLine, payload: ResolveIn, user: User) -> None:
    if line.kind == KIND_FILM and payload.decision != DECISION_KEEP:
        moved = (s.scope or {}).get("moved_film") or {}
        if str(line.id) in moved and not svc.film_is_here(db, s, db.get(MaterialUnit, line.material_unit_id)):
            raise HTTPException(status.HTTP_409_CONFLICT, "Единица перемещена на другой склад. Уточните метраж по новому адресу")
    if line.decision is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "По строке уже принято решение")
    try:
        svc.resolve_line(db, session=s, line=line, decision=payload.decision, reason=payload.reason, note=payload.note, user_id=user.id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e


@router.post("/{session_id}/lines/{line_id}/resolve", response_model=SessionDetail)
def resolve(
    session_id: int, line_id: int, payload: ResolveIn, db: Session = Depends(get_db), user: User = Depends(count_any)
) -> SessionDetail:
    """Решение по расхождению закрытого пересчёта: списать недостачу,
    оприходовать излишек или оставить учёт как есть — запись в журнал с
    номером инвентаризации."""
    s = _session(db, session_id, user)
    if s.status != COUNT_CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, "Сначала закройте пересчёт")
    _resolve_one(db, s, _line(db, s, line_id), payload, user)
    db.commit()
    return _detail(db, s, user)


class ResolveAllIn(ResolveIn):
    line_ids: list[int] = Field(min_length=1)


@router.post("/{session_id}/resolve", response_model=SessionDetail)
def resolve_many(session_id: int, payload: ResolveAllIn, db: Session = Depends(get_db), user: User = Depends(count_any)) -> SessionDetail:
    """Одно решение сразу по многим строкам («списать все недостачи»,
    «оприходовать все излишки») — всё или ничего."""
    s = _session(db, session_id, user)
    if s.status != COUNT_CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, "Сначала закройте пересчёт")
    for line_id in payload.line_ids:
        _resolve_one(db, s, _line(db, s, line_id), payload, user)
    db.commit()
    return _detail(db, s, user)


class AreaPartOut(BaseModel):
    part_id: int
    part_name: str
    stage_name: str


@router.get("/area-parts/{area}", response_model=list[AreaPartOut])
def area_parts(area: str, db: Session = Depends(get_db), user: User = Depends(count_any)) -> list[AreaPartOut]:
    """Детали, у которых есть операция на участке, — выбор для «найдено сверх листа»."""
    rows = (
        db.query(Part.id, Part.name, PartStage.name, PartStage.sequence_order)
        .join(PartStage, PartStage.part_id == Part.id)
        .filter(PartStage.area == area, Part.is_active.is_(True))
        .order_by(Part.name, PartStage.sequence_order.desc())
        .all()
    )
    seen: dict[int, AreaPartOut] = {}
    for pid, pname, sname, _ in rows:
        seen.setdefault(pid, AreaPartOut(part_id=pid, part_name=pname, stage_name=sname))
    return list(seen.values())


class ScanCodeIn(BaseModel):
    barcode: str
    current_cell: str | None = None
    auto_confirm: bool = True


class ScanCodeOut(BaseModel):
    action: str  # "cell_selected", "unit_confirmed", "unit_mismatch", "unit_added", "part_unit_confirmed", "part_unit_added", "not_found"
    message: str
    cell_code: str | None = None
    line_id: int | None = None
    is_mismatch: bool = False
    expected_location: str | None = None
    unit_id: int | None = None
    part_unit_id: int | None = None
    session: SessionDetail


class RelocateLineIn(BaseModel):
    new_location_code: str


class ConfirmCellIn(BaseModel):
    cell_code: str


@router.post("/{session_id}/scan", response_model=ScanCodeOut)
def scan_code(
    session_id: int, payload: ScanCodeIn, db: Session = Depends(get_db), user: User = Depends(count_any)
) -> ScanCodeOut:
    """Экспресс-сканирование штрихкода/QR у стеллажа:
    - если отсканирована ячейка -> выбирает ячейку;
    - если рулон/штрипс плёнки или партия ПФ -> находит в листе (или добавляет сверх листа),
      проверяет совпадение с текущей ячейкой и подтверждает факт."""
    from app.models.events import EventType
    from app.models.part_units import PartUnit
    from app.services.events import record_event
    from app.services.movements import parse_lot

    s = _session(db, session_id, user)
    db.refresh(s, with_for_update=True)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")

    raw = payload.barcode.strip()
    raw_upper = raw.upper()

    lines_query = db.query(PartCountLine).filter(PartCountLine.session_id == s.id).all()
    lines_detail = _lines_out(db, s, lines_query)
    cell_codes = {
        (l.location_code or "").upper()
        for l in lines_detail
        if l.location_code
    }
    scoped_cells = set((s.scope or {}).get("cell_codes") or [])
    if s.place_type == PLACE_WAREHOUSE:
        racks = db.query(Rack).filter(Rack.warehouse_id == int(s.place_ref), Rack.is_active.is_(True))
        cell_codes.update(code for rack in racks for code in svc.rack_cell_codes(rack))
    if scoped_cells and ((raw_upper in cell_codes and raw_upper not in scoped_cells)
                         or (payload.current_cell and payload.current_cell.strip().upper() not in scoped_cells)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Ячейка находится вне охвата этой ревизии")
    is_known_cell = raw_upper in cell_codes or raw_upper in scoped_cells

    if is_known_cell and not raw.isdigit():
        return ScanCodeOut(
            action="cell_selected",
            cell_code=raw_upper,
            message=f"Выбрана ячейка {raw_upper}",
            session=_detail(db, s, user),
        )

    parsed = parse_lot(raw)
    now = datetime.now(timezone.utc)

    def record_film_scan(line: PartCountLine) -> bool:
        scope = dict(s.scope or {})
        found = dict(scope.get("found_film") or {})
        key = str(line.id)
        cell = (payload.current_cell or "").strip().upper() or None
        if key in found and found[key] == cell:
            return False
        found[key] = cell
        scope["found_film"] = found
        s.scope = scope
        return True

    # Рулон плёнки
    if parsed and (parsed[0] == "film" or parsed[0] is None):
        unit_id = parsed[1]
        unit = db.get(MaterialUnit, unit_id)
        if unit is not None:
            line = db.query(PartCountLine).filter(
                PartCountLine.session_id == s.id, PartCountLine.material_unit_id == unit.id
            ).first()
            if line is not None:
                orig_loc = unit.location_code
                cur_loc = (payload.current_cell or "").strip().upper()
                is_mismatch = bool(cur_loc and (orig_loc or "").upper() != cur_loc)
                found_now = record_film_scan(line)
                if payload.auto_confirm and not is_mismatch and line.counted_qty is None:
                    _set_count(db, s, line, float(line.expected_qty), user)
                db.commit()
                action = "unit_mismatch" if is_mismatch else "unit_confirmed"
                msg = (
                    f"Рулон №{unit.id}: по учёту {orig_loc or 'адрес не указан'}, отсканирован в {cur_loc}"
                    if is_mismatch
                    else f"Рулон №{unit.id} · факт уже зафиксирован" if line.counted_qty is not None
                    else f"Рулон №{unit.id} найден. Подтвердите метраж в карточке" if found_now
                    else f"Рулон №{unit.id} уже отмечен. Метраж ещё не подтверждён"
                )
                return ScanCodeOut(
                    action=action,
                    message=msg,
                    line_id=line.id,
                    unit_id=unit.id,
                    is_mismatch=is_mismatch,
                    expected_location=orig_loc,
                    session=_detail(db, s, user),
                )
            else:
                rem = svc.film_remaining(db, [unit])[unit.id] if unit.status.value != "Списан" else 0.0
                qty = rem if payload.auto_confirm else None
                new_line = PartCountLine(
                    session_id=s.id,
                    kind=KIND_FILM,
                    material_unit_id=unit.id,
                    expected_qty=0,
                    counted_qty=qty,
                    counted_by=user.id if qty is not None else None,
                    counted_at=now if qty is not None else None,
                )
                db.add(new_line)
                db.flush()
                record_film_scan(new_line)
                db.commit()
                return ScanCodeOut(
                    action="unit_added",
                    message=f"Рулон №{unit.id} добавлен сверх листа. Проверьте адрес и фактический метраж",
                    line_id=new_line.id,
                    unit_id=unit.id,
                    session=_detail(db, s, user),
                )

    # Партия ПФ
    if parsed and parsed[0] == "pf":
        pu_id = parsed[1]
        pu = db.get(PartUnit, pu_id)
        if pu is not None:
            line = db.query(PartCountLine).filter(
                PartCountLine.session_id == s.id, PartCountLine.part_unit_id == pu.id
            ).first()
            if line is not None:
                orig_loc = pu.location_code
                cur_loc = (payload.current_cell or "").strip().upper()
                is_mismatch = bool(cur_loc and orig_loc and orig_loc.upper() != cur_loc)
                if payload.auto_confirm:
                    _set_count(db, s, line, float(line.expected_qty) if line.counted_qty is None else line.counted_qty, user)
                    db.commit()
                action = "part_unit_mismatch" if is_mismatch else "part_unit_confirmed"
                msg = (
                    f"Партия ПФ-{pu.id} числится в {orig_loc}, но отсканирована в {cur_loc}"
                    if is_mismatch
                    else f"Партия ПФ-{pu.id} подтверждена ({float(line.expected_qty):g} шт)"
                )
                return ScanCodeOut(
                    action=action,
                    message=msg,
                    line_id=line.id,
                    part_unit_id=pu.id,
                    is_mismatch=is_mismatch,
                    expected_location=orig_loc,
                    session=_detail(db, s, user),
                )
            else:
                qty = float(pu.quantity)
                new_line = PartCountLine(
                    session_id=s.id,
                    kind=KIND_PF,
                    part_unit_id=pu.id,
                    part_id=pu.part_id,
                    stage_id=pu.stage_id,
                    expected_qty=0,
                    counted_qty=qty,
                    counted_by=user.id,
                    counted_at=now,
                )
                db.add(new_line)
                db.commit()
                db.refresh(new_line)
                return ScanCodeOut(
                    action="part_unit_added",
                    message=f"Партия ПФ-{pu.id} добавлена сверх листа ({qty:g} шт)",
                    line_id=new_line.id,
                    part_unit_id=pu.id,
                    session=_detail(db, s, user),
                )

    if raw and s.place_type == PLACE_WAREHOUSE:
        scope = dict(s.scope or {})
        unknown = dict(scope.get("unknown_barcodes") or {})
        key = raw_upper[:255]
        unknown[key] = (payload.current_cell or "").strip().upper() or None
        scope["unknown_barcodes"] = unknown
        s.scope = scope
        db.commit()

    return ScanCodeOut(
        action="not_found",
        message=f"Код «{raw}» не распознан как ячейка, рулон или партия ПФ",
        session=_detail(db, s, user),
    )


@router.post("/{session_id}/lines/{line_id}/relocate", response_model=SessionDetail)
def relocate_line_unit(
    session_id: int,
    line_id: int,
    payload: RelocateLineIn,
    db: Session = Depends(get_db),
    user: User = Depends(count_any),
) -> SessionDetail:
    """Провести перемещение найденной единицы сразу, с записью в журнал."""
    from app.models.events import EventType
    from app.models.part_units import PartUnit
    from app.services.events import record_event

    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    line = _line(db, s, line_id)
    db.refresh(s, with_for_update=True)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    new_loc = payload.new_location_code.strip()
    if line.material_unit_id:
        from app.services.unit_stock import get_storable_unit, validate_zone_rule

        if not user.is_superuser and "units.place" not in get_permission_codes(user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет права размещать плёнку")
        new_loc = new_loc.upper()
        racks = db.query(Rack).filter(Rack.is_active.is_(True))
        if not any(new_loc in svc.rack_cell_codes(rack) for rack in racks):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Выберите существующую ячейку")
        unit = get_storable_unit(db, line.material_unit_id)
        if unit.status not in svc.FILM_AT_WAREHOUSE:
            raise HTTPException(status.HTTP_409_CONFLICT, "Единицу нельзя переместить в её текущем статусе")
        if unit.location_code != new_loc:
            validate_zone_rule(db, new_loc, unit.material_sku)
            from_cell = unit.location_code
            unit.status = UnitStatus.NA_KHRANENII
            unit.location_code = new_loc
            scope = dict(s.scope or {})
            moved = dict(scope.get("moved_film") or {})
            moved[str(line.id)] = new_loc
            sources = dict(scope.get("moved_film_from") or {})
            sources.setdefault(str(line.id), from_cell)
            scope["moved_film_from"] = sources
            scope["moved_film"] = moved
            s.scope = scope
            if svc.film_is_here(db, s, unit):
                line.expected_qty = svc.current_expected(db, s, line)
            record_event(
                db,
                unit=unit,
                event_type=EventType.INVENTARIZATSIYA_PEREMESHCHENO,
                user_id=user.id,
                from_cell=from_cell,
                to_cell=new_loc,
                write_off_note=f"Перемещение при экспресс-инвентаризации №{s.id}",
            )
    elif line.part_unit_id:
        pu = db.get(PartUnit, line.part_unit_id)
        if pu:
            pu.location_code = new_loc
    db.commit()
    return _detail(db, s, user)


@router.post("/{session_id}/confirm-cell", response_model=SessionDetail)
def confirm_cell(
    session_id: int,
    payload: ConfirmCellIn,
    db: Session = Depends(get_db),
    user: User = Depends(count_any),
) -> SessionDetail:
    """Подтвердить все оставшиеся непосчитанные единицы в ячейке одним тапом."""
    s = _session(db, session_id, user)
    if s.status != COUNT_IN_PROGRESS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Пересчёт уже закрыт")
    lines_db = db.query(PartCountLine).filter(PartCountLine.session_id == s.id).all()
    lines_out = _lines_out(db, s, lines_db)
    target_cell = payload.cell_code.strip().upper()
    scoped_cells = (s.scope or {}).get("cell_codes")
    if scoped_cells is not None and target_cell not in scoped_cells:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Ячейка находится вне охвата этой ревизии")
    for lout in lines_out:
        if (lout.location_code or "").upper() == target_cell and lout.counted_qty is None and lout.expected_qty > 0:
            db_ln = db.get(PartCountLine, lout.id)
            if db_ln:
                _set_count(db, s, db_ln, float(db_ln.expected_qty), user)
    db.commit()
    return _detail(db, s, user)
