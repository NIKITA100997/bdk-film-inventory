from collections import defaultdict
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, selectinload

from app.core.security import require_permission
from app.db.session import get_db
from app.models.dictionaries import Part
from app.models.items import match_part_id
from app.models.part_units import PartReservation
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.users import User
from app.models.areas import Area
from app.services.operation_roles import film_stage
from app.models.production_orders import ProductionOrder
from app.services.production_orders import OrderError, attach_tasks_to_order
from app.services.pf_demand import PfDemandRow, compute_pf_demand, compute_pf_preview, reserves_by_part

router = APIRouter(prefix="/pf-demand", tags=["pf-demand"])

manage = require_permission("production_tasks.manage")
view = require_permission("production_tasks.manage", "production_tasks.view", "part_units.manage", "part_units.view")
# Резерв виден и на остатках п/ф — там же, где их видит кладовщик п/ф.
view_stock = require_permission(
    "production_tasks.manage", "production_tasks.view", "part_units.manage", "part_units.view", "part_storage.manage"
)


class PfDemandSourceOut(BaseModel):
    task_id: int
    task_name: str
    open_plan: float
    done: float
    remaining: float
    reserve_set: float
    reserved: float
    in_work: float
    shortage: float
    due_date: date | None = None
    area: str | None = None
    area_stock: float = 0.0
    is_pet: bool = False
    site_id: int | None = None
    site_name: str | None = None


class PfDemandOut(BaseModel):
    part_id: int
    part_name: str
    min_stock: float | None
    min_batch: float | None
    batch_multiple: float | None = None
    item_id: int | None = None
    task_demand: float
    task_demand_pet: float = 0.0
    task_demand_standard: float = 0.0
    stock: float
    stock_pet: float = 0.0
    stock_standard: float = 0.0
    shortage_pet: float = 0.0
    in_work: float
    need: float
    shortage: float
    suggested: float
    shortage_tasks: float = 0.0
    shortage_min: float = 0.0
    first_stage_id: int
    first_stage_name: str
    first_stage_area: str | None
    sources: list[PfDemandSourceOut]
    reserved: float
    free: float
    storage_stock: float = 0.0
    area_stock: float = 0.0
    stock_by_area: dict[str, float] = Field(default_factory=dict)
    target_areas: list[str] = Field(default_factory=list)
    sites: list[str] = Field(default_factory=list)
    # Ламинация панели: участок по маршруту (прессы) и альтернатива — окутка
    # на Фабрике для крупной партии (от factory_min_pieces).
    lamination_area: str | None = None
    factory_area: str | None = None
    factory_min_pieces: float | None = None


class PfDemandTaskItem(BaseModel):
    part_id: int
    quantity_pieces: float = Field(gt=0)
    # Участок ламинации панели для этого задания (прессы / Фабрика); пусто — по маршруту.
    lamination_area: str | None = None


class PfDemandTasksCreate(BaseModel):
    items: list[PfDemandTaskItem] = Field(min_length=1)
    ship_date: date | None = None
    # Задание цеха, под которое производятся п/ф: сделанное уходит в его резерв.
    for_task_id: int | None = None


class PfPreviewItem(BaseModel):
    part_id: int | None = None
    part_name: str | None = None
    width_mm: float | None = None
    length_m: float | None = None
    quantity_pieces: float = Field(gt=0)


class PfPreviewIn(BaseModel):
    items: list[PfPreviewItem] = Field(min_length=1)


class PfReservationIn(BaseModel):
    task_id: int
    part_id: int
    # 0 — снять резерв.
    quantity_pieces: float = Field(ge=0)


class PfDemandTasksOut(BaseModel):
    task_ids: list[int]


manage_pf = require_permission("production_tasks.manage", "part_units.manage", "part_storage.manage")


class PfTransferIn(BaseModel):
    part_id: int
    quantity_pieces: float = Field(gt=0)
    target_area: str = Field(min_length=1)
    note: str | None = None


class PfTransferOut(BaseModel):
    transferred_pieces: float
    transferred_units_count: int
    target_area: str


class PfProduceIn(BaseModel):
    part_id: int
    quantity_pieces: float = Field(gt=0)
    stage_id: int | None = None
    transfer_to_area: str | None = None
    note: str | None = None
    film_restriction: str | None = None


class PfProduceOut(BaseModel):
    unit_id: int
    part_id: int
    quantity_pieces: float
    status: str
    area: str | None = None

@router.get("", response_model=list[PfDemandOut])
def list_pf_demand(
    task_ids: list[int] | None = Query(default=None),
    site: str | None = Query(default=None, description="Площадка: 'Северный' | 'Фабрика'"),
    through_area: str | None = Query(
        default=None, description="Код участка: только детали, чей маршрут проходит через него"
    ),
    db: Session = Depends(get_db),
    user: User = Depends(view),
) -> list[PfDemandOut]:
    return _outs(
        compute_pf_demand(db, task_ids, site=site, through_area=through_area),
        db,
        include_lamination=True,
    )


def _outs(
    rows: list[PfDemandRow], db: Session | None = None, *, include_lamination: bool = False
) -> list[PfDemandOut]:
    """Собрать DTO списком: маршрут и настройки участков читаются одним
    батчем, а не отдельными запросами для каждой детали п/ф."""
    extra_by_part: dict[int, dict] = {}
    if db is not None and include_lamination and rows:
        part_ids = {row.part_id for row in rows}
        parts = {
            part.id: part
            for part in db.query(Part)
            .options(selectinload(Part.stages))
            .filter(Part.id.in_(part_ids))
            .all()
        }
        lamination_areas = {
            lam.area
            for part in parts.values()
            if (lam := film_stage(part.stages)) is not None and lam.area is not None
        }
        area_settings = {
            area.code: (area.big_batch_area, area.big_batch_min_pieces)
            for area in db.query(Area).filter(Area.code.in_(lamination_areas)).all()
        } if lamination_areas else {}
        for part_id, part in parts.items():
            lam = film_stage(part.stages)
            target, min_pieces = area_settings.get(lam.area, (None, None)) if lam is not None else (None, None)
            if target:
                extra_by_part[part_id] = {
                    "lamination_area": lam.area,
                    "factory_area": target,
                    "factory_min_pieces": float(min_pieces) if min_pieces is not None else None,
                }
    return [
        PfDemandOut(
            **{
                **row.__dict__,
                "sources": [PfDemandSourceOut(**source.__dict__) for source in row.sources],
                **extra_by_part.get(row.part_id, {}),
            }
        )
        for row in rows
    ]


class PartReserveOut(BaseModel):
    part_id: int
    stock: float
    reserved: float
    free: float
    tasks: list[PfDemandSourceOut]


@router.get("/reserves", response_model=list[PartReserveOut])
def list_reserves(db: Session = Depends(get_db), user: User = Depends(view_stock)) -> list[PartReserveOut]:
    """Резерв п/ф по деталям — для экранов остатков (только детали с резервом)."""
    return [
        PartReserveOut(**{**r.__dict__, "tasks": [PfDemandSourceOut(**s.__dict__) for s in r.tasks]})
        for r in reserves_by_part(db)
    ]


@router.post("/preview", response_model=list[PfDemandOut])
def preview_pf_demand(payload: PfPreviewIn, db: Session = Depends(get_db), user: User = Depends(view)) -> list[PfDemandOut]:
    """Обеспечение п/ф для задания, которое ещё только составляют: строки
    с деталью по ссылке или по названию (как при сохранении задания)."""
    items = []
    for it in payload.items:
        part_id = it.part_id
        if part_id is None and it.part_name:
            part_id = match_part_id(db, it.part_name, it.width_mm, it.length_m)
        if part_id is not None:
            items.append((part_id, it.quantity_pieces))
    return _outs(compute_pf_preview(db, items)) if items else []


@router.put("/reservations", status_code=status.HTTP_204_NO_CONTENT)
def set_reservation(payload: PfReservationIn, db: Session = Depends(get_db), user: User = Depends(manage)) -> None:
    """Резерв детали на задание цеха (штуки; 0 — снять). Больше остатка
    задания по детали в расчёте не действует — лишнее просто не учитывается."""
    task = db.get(ProductionTask, payload.task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задание не найдено")
    if not task.is_active:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Задание в архиве — резерв не нужен")
    if db.get(Part, payload.part_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Деталь не найдена")
    res = db.query(PartReservation).filter_by(task_id=payload.task_id, part_id=payload.part_id).one_or_none()
    if payload.quantity_pieces <= 0:
        if res is not None:
            db.delete(res)
    elif res is None:
        db.add(PartReservation(
            task_id=payload.task_id, part_id=payload.part_id, quantity_pieces=payload.quantity_pieces, created_by=user.id
        ))
    else:
        res.quantity_pieces = payload.quantity_pieces
    db.commit()


@router.post("/transfer", response_model=PfTransferOut)
def transfer_pf(
    payload: PfTransferIn,
    db: Session = Depends(get_db),
    user: User = Depends(manage_pf),
) -> PfTransferOut:
    """Переместить N шт полуфабриката со склада (или других участков) на целевой участок цеха."""
    from app.services.part_units import transfer_part_units_to_area

    try:
        units = transfer_part_units_to_area(
            db,
            part_id=payload.part_id,
            quantity_pieces=payload.quantity_pieces,
            target_area=payload.target_area,
            user_id=user.id,
            note=payload.note,
        )
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from e

    total_qty = sum(float(u.quantity_pieces) for u in units)
    return PfTransferOut(
        transferred_pieces=round(total_qty, 2),
        transferred_units_count=len(units),
        target_area=payload.target_area,
    )


@router.post("/produce", response_model=PfProduceOut, status_code=status.HTTP_201_CREATED)
def produce_pf(
    payload: PfProduceIn,
    db: Session = Depends(get_db),
    user: User = Depends(manage_pf),
) -> PfProduceOut:
    """Быстрый выпуск партии полуфабрикатов мастером с опциональным перемещением на участок."""
    from app.services.part_units import produce_part_units_quick

    try:
        unit = produce_part_units_quick(
            db,
            part_id=payload.part_id,
            quantity_pieces=payload.quantity_pieces,
            user_id=user.id,
            stage_id=payload.stage_id,
            transfer_to_area=payload.transfer_to_area,
            note=payload.note,
            film_restriction=payload.film_restriction,
        )
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from e

    return PfProduceOut(
        unit_id=unit.id,
        part_id=unit.part_id,
        quantity_pieces=float(unit.quantity_pieces),
        status=unit.status.value if hasattr(unit.status, "value") else str(unit.status),
        area=unit.area,
    )

@router.post("/tasks", response_model=PfDemandTasksOut, status_code=status.HTTP_201_CREATED)
def create_pf_tasks(
    payload: PfDemandTasksCreate, db: Session = Depends(get_db), user: User = Depends(manage)
) -> PfDemandTasksOut:
    """Задания цеха на производство п/ф — по всем операциям маршрута детали
    (как запуск заказа): задание на участок, строка на операцию. Последний
    этап многоэтапной детали — готовая деталь на хранении, не операция."""
    by_area: dict[str, list[tuple[Part, float, int]]] = defaultdict(list)
    missing_area: list[str] = []
    for item in payload.items:
        part = db.get(Part, item.part_id)
        if part is None or not part.stages:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"У детали #{item.part_id} не настроены этапы")
        stages = sorted(part.stages, key=lambda s: s.sequence_order)
        if len(stages) > 1:
            stages = stages[:-1]
        for stage in stages:
            if stage.area is None:
                missing_area.append(f"{part.name} ({stage.name})")
                continue
            area = stage.area
            if item.lamination_area and stage is film_stage(part.stages):
                if db.get(Area, item.lamination_area) is None:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Участок ламинации не найден")
                area = item.lamination_area
            by_area[area].append((part, item.quantity_pieces, stage.id))
    if missing_area:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "У этапов не указан участок: " + ", ".join(missing_area) + " — настройте маршрут детали",
        )
    for_task = None
    if payload.for_task_id is not None:
        for_task = db.get(ProductionTask, payload.for_task_id)
        if for_task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Задание, под которое делаются п/ф, не найдено")
    today = date.today().strftime("%d.%m.%Y")
    task_ids = []
    tasks: list[ProductionTask] = []
    for area, items in by_area.items():
        # Без задания-получателя это пополнение склада — срок «готово к».
        ship = f", готово к {payload.ship_date.strftime('%d.%m.%Y')}" if payload.ship_date else ""
        name = f"П/ф на склад от {today}{ship}"
        if for_task is not None:
            label = for_task.name or (for_task.product_model.name if for_task.product_model else "")
            name = f"П/ф под задание №{for_task.id} «{label}»"[:255]
        task = ProductionTask(
            area=area, name=name, is_active=True, created_by=user.id,
            for_task_id=for_task.id if for_task is not None else None,
        )
        for part, qty, stage_id in items:
            task.lines.append(
                ProductionTaskLine(
                    quantity_pieces=qty, part_stage_id=stage_id, part_id=part.id, part_name=part.name,
                    width_mm=part.width_mm or 0, length_m=0,
                )
            )
        db.add(task)
        db.flush()
        tasks.append(task)
        task_ids.append(task.id)
    # Задания на п/ф — внутри заказа: под задание — в его заказ, иначе новый.
    order_id = for_task.production_order_id if for_task is not None else None
    order_name = tasks[0].name if tasks else "Производство п/ф"
    try:
        attach_tasks_to_order(
            db, tasks, name=order_name, user_id=user.id, order_id=order_id,
            ship_date=payload.ship_date or (db.get(ProductionOrder, order_id).ship_date if order_id else None),
            # Не под чужое задание — пополнение остатка: заказ «на склад».
            kind="stock" if order_id is None else "customer",
        )
    except OrderError as e:
        if order_id is None:
            db.rollback()
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from e
        # Заказ того задания уже закрыт — свой заказ под п/ф, срок — как у него.
        attach_tasks_to_order(
            db, tasks, name=order_name, user_id=user.id,
            ship_date=payload.ship_date or db.get(ProductionOrder, order_id).ship_date or date.today(),
        )
    db.commit()
    return PfDemandTasksOut(task_ids=task_ids)


# ─── средний расход и мин. остаток (14.10) ─────────────────────────────────

manage_norms = require_permission("production_tasks.manage", "part_units.manage")


class ConsumptionRowOut(BaseModel):
    item_id: int
    part_id: int
    name: str
    consumed: float
    to_work: float
    per_week: float
    per_day: float
    reserve_days: float | None
    min_stock: float | None
    suggested_min: float | None


class ConsumptionOut(BaseModel):
    weeks: int
    workdays: int
    date_from: date
    date_to: date
    rows: list[ConsumptionRowOut]


@router.get("/consumption", response_model=ConsumptionOut)
def consumption(weeks: int = Query(default=4, ge=1, le=26), db: Session = Depends(get_db), user: User = Depends(view)) -> ConsumptionOut:
    """Средний расход п/ф за последние недели и мин. остаток от него."""
    from app.services.consumption import pf_consumption

    rows, days, start, end = pf_consumption(db, weeks)
    return ConsumptionOut(weeks=weeks, workdays=days, date_from=start, date_to=end, rows=[ConsumptionRowOut(**r.__dict__) for r in rows])


class ReserveDaysIn(BaseModel):
    item_id: int
    reserve_days: float | None = Field(default=None, ge=0, le=365)
    weeks: int = Field(default=4, ge=1, le=26)
    apply: bool = True  # сразу поставить мин. остаток = расход в день × дни


class ApplyIn(BaseModel):
    weeks: int = Field(default=4, ge=1, le=26)
    item_ids: list[int] = []  # пусто — все, у кого заданы дни запаса


@router.put("/consumption/reserve-days", response_model=ConsumptionRowOut | None)
def set_reserve_days(payload: ReserveDaysIn, db: Session = Depends(get_db), user: User = Depends(manage_norms)) -> ConsumptionRowOut | None:
    """Дни запаса — вручную; мин. остаток — от среднего расхода за период."""
    from app.models.items import Item
    from app.services.consumption import apply_min_stock, pf_consumption

    item = db.get(Item, payload.item_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Позиция не найдена")
    item.reserve_days = payload.reserve_days
    db.flush()
    rows, *_ = pf_consumption(db, payload.weeks)
    row = next((r for r in rows if r.item_id == item.id), None)
    if payload.apply and row is not None:
        apply_min_stock(db, item, row.suggested_min)
        row.min_stock = row.suggested_min
    db.commit()
    return ConsumptionRowOut(**row.__dict__) if row else None


@router.post("/consumption/apply")
def apply_reserve(payload: ApplyIn, db: Session = Depends(get_db), user: User = Depends(manage_norms)) -> dict:
    """Пересчитать мин. остатки по текущему расходу у всех (или выбранных)
    позиций с заданными днями запаса."""
    from app.models.items import Item
    from app.services.consumption import apply_min_stock, pf_consumption

    rows, *_ = pf_consumption(db, payload.weeks)
    changed = 0
    for r in rows:
        if r.reserve_days is None or (payload.item_ids and r.item_id not in payload.item_ids):
            continue
        if r.min_stock != r.suggested_min:
            apply_min_stock(db, db.get(Item, r.item_id), r.suggested_min)
            changed += 1
    db.commit()
    return {"changed": changed}
