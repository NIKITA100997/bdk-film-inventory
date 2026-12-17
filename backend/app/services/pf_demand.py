"""Потребность в производстве п/ф (раздел про минимальные остатки п/ф).

  нужно      = остаток плана по открытым заданиям цеха на деталь
               (сколько ещё окутать) + минимальный остаток детали;
  есть       = живые партии детали на любом этапе (кроме списанных и
               отложенных в переработку) + ещё не сделанное по открытым
               заданиям участкам на первый этап детали («в работе»);
  не хватает = нужно − есть;
  произвести = не хватает, но не меньше минимальной партии.

Задание участку создаёт начальник кнопкой — предложение, не автоматика.

Резерв на задание (как обеспечение заказа в 1С): часть остатка закреплена
за заданием цеха — явный резерв (PartReservation) плюс сделанное по
заданиям п/ф «под это задание» (ProductionTask.for_task_id), не больше
остатка задания по детали. Остаток распределяется по резервам от старых
заданий к новым; «свободно» = остаток − обеспеченные резервы. Чужой
резерв расходовать нельзя (check_foreign_reserve): отчёт другого задания
или расход без задания, который залезает в него, не принимается."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from functools import cache

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.areas import Area
from app.models.dictionaries import Part, PartStage
from app.models.part_units import PartReservation, PartUnit, PartUnitStatus
from app.models.production import ProductionTask, ProductionTaskLine, ProductionTaskLineReport
from app.models.sites import Site
from app.services import normatives
from app.services.route_snapshot import task_site
from app.services.film_check import is_pet_film, is_stoevaya_mk
from app.services.part_units import reported_good_pieces_by_unit


@dataclass(frozen=True)
class PfDemandSource:
    """Задание цеха, из которого набралась потребность детали."""

    task_id: int
    task_name: str
    open_plan: float
    done: float
    remaining: float
    reserve_set: float = 0.0  # явный резерв, как его ввели
    reserved: float = 0.0  # обеспечено остатком (резерв + сделанное под задание)
    in_work: float = 0.0  # производится под задание
    shortage: float = 0.0  # не обеспечено ни резервом, ни производством
    due_date: date | None = None
    area: str | None = None
    area_stock: float = 0.0
    is_pet: bool = False
    site_id: int | None = None
    site_name: str | None = None


@dataclass(frozen=True)
class PfDemandRow:
    part_id: int
    part_name: str
    min_stock: float | None
    min_batch: float | None
    batch_multiple: float | None
    task_demand: float
    stock: float
    in_work: float
    need: float
    shortage: float
    suggested: float
    first_stage_id: int
    first_stage_name: str
    first_stage_area: str | None
    sources: list[PfDemandSource]
    task_demand_pet: float = 0.0
    task_demand_standard: float = 0.0
    stock_pet: float = 0.0
    stock_standard: float = 0.0
    shortage_pet: float = 0.0
    reserved: float = 0.0  # остатка в резерве под задания
    free: float = 0.0  # остаток без резервов
    item_id: int | None = None  # позиция номенклатуры — у неё нормативы
    # нехватка по приоритетам (28.10): под задания — срочно, до мин. остатка — пополнение
    shortage_tasks: float = 0.0
    shortage_min: float = 0.0
    storage_stock: float = 0.0
    area_stock: float = 0.0
    stock_by_area: dict[str, float] = field(default_factory=dict)
    target_areas: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=list)


def compute_suggestion(
    *, task_demand: float, min_stock: float | None, stock: float, in_work: float, min_batch: float | None,
    batch_multiple: float | None = None,
) -> tuple[float, float, float]:
    """(нужно, не хватает, произвести) — общий расчёт нормативов
    (services/normatives.py), как у плёнки и материалов."""
    return normatives.suggest(
        demand=task_demand, have=stock + in_work, norms=normatives.Norms(min_stock, min_batch, batch_multiple)
    )


def part_norms(p: Part) -> "normatives.Norms":
    """Нормативы детали — у её позиции номенклатуры (с 08.10) с fallback на Part."""
    norms = normatives.norms_of(p.item)
    min_stock = norms.min_stock if norms.min_stock is not None else (float(p.min_stock_pieces) if getattr(p, "min_stock_pieces", None) is not None else None)
    min_batch = norms.min_batch if norms.min_batch is not None else (float(p.min_batch_pieces) if getattr(p, "min_batch_pieces", None) is not None else None)
    return normatives.Norms(min_stock=min_stock, min_batch=min_batch, batch_multiple=norms.batch_multiple)


def task_part_remaining(lines: list[tuple[float, float, bool]]) -> float:
    """Сколько ещё нужно сделать детали по одному заданию цеха — по всем её
    строкам в задании вместе (план, сделано, строка закрыта). Мастер
    отчитывается за общий штрипс по одной строке, поэтому одни строки
    перевыполнены, а соседние той же детали стоят на нуле — построчно это
    выглядело бы как потребность. Закрытая строка (выдача или производство
    закрыты) из плана выпадает, но сделанное по ней сверх её плана
    засчитывается соседним."""
    open_plan = sum(plan for plan, _, closed in lines if not closed)
    credited = sum(good for _, good, _ in lines) - sum(min(good, plan) for plan, good, closed in lines if closed)
    return max(0.0, open_plan - credited)


def _task_demand_by_part(db: Session) -> dict[int, list[PfDemandSource]]:
    query = (
        db.query(ProductionTaskLine)
        .join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id)
        .options(joinedload(ProductionTaskLine.task).joinedload(ProductionTask.product_model))
        # Строки-операции (сделать деталь) — не потребность, а «в работе»,
        # см. _in_work_by_first_stage; потребность — строки, расходующие п/ф.
        .filter(
            ProductionTask.is_active.is_(True),
            ProductionTaskLine.part_name.isnot(None),
            ProductionTaskLine.part_stage_id.is_(None),
        )
    )
    lines = query.all()
    if not lines:
        return {}
    material_ids = {line.material_id for line in lines if line.material_id}
    color_ids = {line.color_id for line in lines if line.color_id}
    from app.models.dictionaries import Color, Material
    materials = {m.id: m.name for m in db.query(Material).filter(Material.id.in_(material_ids)).all()} if material_ids else {}
    colors = {c.id: c.name for c in db.query(Color).filter(Color.id.in_(color_ids)).all()} if color_ids else {}

    good = dict(
        db.query(ProductionTaskLineReport.task_line_id, func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0))
        .filter(
            ProductionTaskLineReport.task_line_id.in_([line.id for line in lines]),
            ProductionTaskLineReport.counts_toward_line.is_(True),
        )
        .group_by(ProductionTaskLineReport.task_line_id)
        .all()
    )
    part_ids = {line.part_id for line in lines if line.part_id}
    part_names = {p.id: p.name for p in db.query(Part).filter(Part.id.in_(part_ids)).all()} if part_ids else {}

    # Раздел про единую номенклатуру — деталь строки по ссылке; строки без
    # ссылки (название не совпало ни с одной деталью) в потребность не идут,
    # они видны в «Номенклатура → Строки без детали».
    by_task_part: dict[tuple[int, int, bool], list[tuple[float, float, bool, bool]]] = defaultdict(list)
    for line in lines:
        if line.part_id is None:
            continue
        pname = part_names.get(line.part_id, "")
        is_mk = is_stoevaya_mk(pname)
        line_pet = is_mk and is_pet_film(materials.get(line.material_id), colors.get(line.color_id))
        by_task_part[(line.task_id, line.part_id, line_pet)].append(
            (float(line.quantity_pieces), float(good.get(line.id, 0)), line.is_closed or line.production_closed, line_pet)
        )
    tasks = {line.task_id: line.task for line in lines}
    area_map = {a.code: a for a in db.query(Area).all()}
    site_map = {s.id: s for s in db.query(Site).all()}
    from app.models.production_orders import ProductionOrder
    order_ids = [t.production_order_id for t in tasks.values() if t.production_order_id]
    orders = {o.id: o for o in db.query(ProductionOrder).filter(ProductionOrder.id.in_(order_ids)).all()} if order_ids else {}
    demand: dict[int, list[PfDemandSource]] = defaultdict(list)
    for (task_id, part_id, is_pet), part_lines in by_task_part.items():
        remaining = task_part_remaining([(p, g, c) for p, g, c, _ in part_lines])
        if remaining <= 0:
            continue
        task = tasks[task_id]
        order = orders.get(task.production_order_id) if task.production_order_id else None
        due_date = (order.ship_date or order.promised_ready) if order else None
        site_id, site_name = task_site(task, area_map, site_map)
        demand[part_id].append(
            PfDemandSource(
                task_id=task_id,
                task_name=(task.product_model.name if task.product_model else None) or task.name or f"Задание №{task_id}",
                open_plan=sum(plan for plan, _, closed, _ in part_lines if not closed),
                done=sum(good for _, good, _, _ in part_lines),
                remaining=remaining,
                due_date=due_date,
                area=task.area,
                is_pet=is_pet,
                site_id=site_id,
                site_name=site_name,
            )
        )
    return demand


def _stock_by_part_details(
    db: Session,
) -> tuple[dict[int, float], dict[int, float], dict[int, float], dict[tuple[int, str], float], dict[int, float]]:
    units = (
        db.query(PartUnit)
        .filter(PartUnit.status.in_([PartUnitStatus.NA_KHRANENII, PartUnitStatus.VYDAN_UCHASTKU]))
        .all()
    )
    reported = reported_good_pieces_by_unit(db, [u.id for u in units])
    part_names_all = {p.id: p.name for p in db.query(Part).filter(Part.id.in_([u.part_id for u in units])).all()} if units else {}
    total_stock: dict[int, float] = defaultdict(float)
    storage_stock: dict[int, float] = defaultdict(float)
    area_stock: dict[int, float] = defaultdict(float)
    area_part_stock: dict[tuple[int, str], float] = defaultdict(float)
    pet_stock: dict[int, float] = defaultdict(float)
    for u in units:
        left = max(0.0, float(u.quantity_pieces) - reported.get(u.id, 0.0))
        if left <= 0:
            continue
        total_stock[u.part_id] += left
        if getattr(u, "film_restriction", None) == "pet" and is_stoevaya_mk(part_names_all.get(u.part_id)):
            pet_stock[u.part_id] += left
        # A unit on storage with an area is in that area's home warehouse.
        # Treat it as local stock for demand coverage; only units without an
        # area belong to the central/unassigned warehouse balance.
        if u.status == PartUnitStatus.NA_KHRANENII and not u.area:
            storage_stock[u.part_id] += left
        else:
            area_stock[u.part_id] += left
            if u.area:
                area_part_stock[(u.part_id, u.area)] += left
    return total_stock, storage_stock, area_stock, area_part_stock, pet_stock


def _stock_by_part(db: Session) -> dict[int, float]:
    total_stock, _, _, _, _ = _stock_by_part_details(db)
    return total_stock


def _first_stage_work(
    db: Session, first_stage_ids: set[int], *, owners: dict[int, int] | None = None
) -> tuple[dict[int, float], dict[tuple[int, int], list[float]]]:
    """(в работе по первому этапу — всё; {(задание-получатель, деталь):
    [сделано, в работе]} — по заданиям п/ф «под задание»). Сделанное
    считается и у архивного задания п/ф: детали уже родились под задание."""
    if not first_stage_ids:
        return {}, {}
    lines = (
        db.query(ProductionTaskLine)
        .join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id)
        .options(joinedload(ProductionTaskLine.task))
        .filter(
            or_(ProductionTask.is_active.is_(True), ProductionTask.for_task_id.isnot(None)),
            ProductionTaskLine.part_stage_id.in_(first_stage_ids),
        )
        .all()
    )
    if not lines:
        return {}, {}
    good = dict(
        db.query(ProductionTaskLineReport.task_line_id, func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0))
        .filter(
            ProductionTaskLineReport.task_line_id.in_([line.id for line in lines]),
            ProductionTaskLineReport.counts_toward_line.is_(True),
        )
        .group_by(ProductionTaskLineReport.task_line_id)
        .all()
    )
    in_work: dict[int, float] = defaultdict(float)
    linked: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
    from app.models.production_orders import ProductionOrder
    from app.services.shield_sanding import redirected_sanding_supply, skipped_sanding_lines, sanding_supply_targets

    production_order_ids = {line.task.production_order_id for line in lines if line.task.production_order_id}
    orders = {
        order.id: order for order in db.query(ProductionOrder).filter(ProductionOrder.id.in_(production_order_ids))
    } if production_order_ids else {}
    redirects = sanding_supply_targets(db, orders, lines)
    for line in lines:
        order = orders.get(line.task.production_order_id)
        if line.id in skipped_sanding_lines(order):
            continue
        made = float(good.get(line.id, 0))
        left = max(0.0, float(line.quantity_pieces) - made) if line.task.is_active else 0.0
        in_work[line.part_stage_id] += left
        consumer_task_id = redirected_sanding_supply(order, line) or redirects.get(line.id) or line.task.for_task_id
        if consumer_task_id is not None and line.part_id is not None:
            if owners is not None:
                owners[line.id] = consumer_task_id
            acc = linked[(consumer_task_id, line.part_id)]
            acc[0] += made
            acc[1] += left
    return in_work, linked


def allocate_reserves(
    stock: float, wants: list[tuple[float, float, float]]
) -> list[tuple[float, float, float]]:
    """Распределить остаток детали по заданиям (в порядке списка — от
    старых к новым). wants — (остаток задания, хочет в резерв, производится
    под задание); результат — (обеспечено остатком, в работе под задание,
    не хватает). Резерв не больше остатка задания и не больше того, что
    осталось на складе после более старых заданий."""
    left = stock
    out = []
    for remaining, want, work in wants:
        got = max(0.0, min(remaining, want, left))
        left -= got
        in_work = max(0.0, min(work, remaining - got))
        out.append((round(got, 2), round(in_work, 2), round(max(0.0, remaining - got - in_work), 2)))
    return out


def _merge_by_task(sources: list[PfDemandSource]) -> list[PfDemandSource]:
    """Одна строка на задание (или пару задание + пометка ПЭТ для стоевых МК):
    у задания может быть несколько операций с той же деталью — резерв и нехватка
    считаются на задание, но если деталь идёт и под ПЭТ, и под стандартную
    плёнку, разделение сохраняется."""
    by_task: dict[tuple[int, bool], PfDemandSource] = {}
    for s in sources:
        key = (s.task_id, bool(s.is_pet))
        cur = by_task.get(key)
        by_task[key] = (
            s
            if cur is None
            else replace(
                cur,
                open_plan=cur.open_plan + s.open_plan,
                done=cur.done + s.done,
                remaining=cur.remaining + s.remaining,
                due_date=cur.due_date or s.due_date,
                area=cur.area or s.area,
                site_id=cur.site_id or s.site_id,
                site_name=cur.site_name or s.site_name,
            )
        )
    return sorted(by_task.values(), key=lambda s: (s.task_id, bool(s.is_pet)))


@dataclass
class _State:
    parts: list[Part]
    first_stage: dict[int, PartStage]
    demand: dict[int, list[PfDemandSource]]  # по детали, с резервами
    stock: dict[int, float]
    reserved: dict[int, float]
    in_work: dict[int, float]  # по детали, всё
    unlinked_in_work: dict[int, float]  # по детали, не под конкретное задание
    storage_stock: dict[int, float] = field(default_factory=dict)
    area_stock: dict[int, float] = field(default_factory=dict)
    area_part_stock: dict[tuple[int, str], float] = field(default_factory=dict)
    pet_stock: dict[int, float] = field(default_factory=dict)
    supply_owners: dict[int, int] = field(default_factory=dict)


def _state(db: Session) -> _State:
    # этапы — одним запросом (14.10: было по запросу на деталь, ~560 на расчёт)
    parts = [
        p for p in db.query(Part).options(selectinload(Part.stages), selectinload(Part.item)).filter(Part.is_active.is_(True)).all() if p.stages
    ]  # позиция — для нормативов (part_norms), тем же махом (14.10)
    first_stage = {p.id: min(p.stages, key=lambda s: s.sequence_order) for p in parts}
    raw = _task_demand_by_part(db)
    for part_id, sources in _operation_demand_by_part(db).items():
        raw.setdefault(part_id, []).extend(sources)
    stock, storage_stock, area_stock_by_part, area_part_stock, pet_stock = _stock_by_part_details(db)
    owners = {}
    in_work_by_stage, linked = _first_stage_work(db, {s.id for s in first_stage.values()}, owners=owners)
    reserve_set = {(r.task_id, r.part_id): float(r.quantity_pieces) for r in db.query(PartReservation)}

    demand: dict[int, list[PfDemandSource]] = {}
    reserved: dict[int, float] = defaultdict(float)
    for part_id, sources in raw.items():
        merged = _merge_by_task(sources)
        wants = []
        for s in merged:
            made, work = linked.get((s.task_id, part_id), (0.0, 0.0))
            wants.append((s.remaining, reserve_set.get((s.task_id, part_id), 0.0) + made, work))
        out = []
        for s, (got, in_work, short) in zip(merged, allocate_reserves(stock.get(part_id, 0.0), wants)):
            reserved[part_id] += got
            out.append(
                replace(s, reserve_set=reserve_set.get((s.task_id, part_id), 0.0), reserved=got, in_work=in_work, shortage=short, area_stock=round(area_part_stock.get((part_id, s.area), 0.0), 2) if s.area else 0.0)
            )
        demand[part_id] = out

    in_work: dict[int, float] = {}
    linked_work_by_part: dict[int, float] = defaultdict(float)
    for (_task_id, part_id), (_made, linked_work) in linked.items():
        linked_work_by_part[part_id] += linked_work
    unlinked: dict[int, float] = {}
    for p in parts:
        w = in_work_by_stage.get(first_stage[p.id].id, 0.0)
        in_work[p.id] = w
        unlinked[p.id] = max(0.0, w - linked_work_by_part.get(p.id, 0.0))
    return _State(parts, first_stage, demand, stock, reserved, in_work, unlinked, storage_stock, area_stock_by_part, area_part_stock, pet_stock, owners)


def _row(st: _State, p: Part, *, sources, task_demand, stock, in_work, min_stock) -> PfDemandRow:
    fs = st.first_stage[p.id]
    norms = part_norms(p)
    min_batch = norms.min_batch
    need, shortage, suggested = compute_suggestion(
        task_demand=task_demand, min_stock=min_stock, stock=stock, in_work=in_work, min_batch=min_batch,
        batch_multiple=norms.batch_multiple,
    )
    total = st.stock.get(p.id, 0.0)
    reserved = st.reserved.get(p.id, 0.0)
    is_mk = is_stoevaya_mk(p.name)
    stock_pet = round(st.pet_stock.get(p.id, 0.0), 2) if is_mk else 0.0
    stock_standard = round(max(0.0, total - stock_pet), 2) if is_mk else total
    task_demand_pet = round(sum(s.remaining for s in sources if getattr(s, "is_pet", False)), 2) if is_mk else 0.0
    task_demand_standard = round(max(0.0, task_demand - task_demand_pet), 2) if is_mk else task_demand
    shortage_pet = round(max(0.0, task_demand_pet - stock_pet), 2) if is_mk else 0.0
    return PfDemandRow(
        part_id=p.id, part_name=p.name,
        min_stock=norms.min_stock, min_batch=min_batch, batch_multiple=norms.batch_multiple,
        task_demand=task_demand, stock=stock, in_work=in_work, need=need, shortage=shortage, suggested=suggested,
        task_demand_pet=task_demand_pet,
        task_demand_standard=task_demand_standard,
        stock_pet=stock_pet,
        stock_standard=stock_standard,
        shortage_pet=shortage_pet,
        **dict(zip(("shortage_tasks", "shortage_min"),
                   normatives.split_shortage(demand=task_demand, have=stock + in_work, shortage=shortage))),
        first_stage_id=fs.id, first_stage_name=fs.name, first_stage_area=fs.area, sources=sources,
        reserved=round(reserved, 2), free=round(max(0.0, total - reserved), 2), item_id=p.item_id,
        storage_stock=round(st.storage_stock.get(p.id, 0.0), 2),
        area_stock=round(st.area_stock.get(p.id, 0.0), 2),
        stock_by_area={area: round(qty, 2) for (pid, area), qty in st.area_part_stock.items() if pid == p.id},
        target_areas=list(dict.fromkeys(s.area for s in sources if s.area)),
        sites=sorted({s.site_name for s in sources if s.site_name}),
    )


def _operation_demand_by_part(db: Session) -> dict[int, list[PfDemandSource]]:
    """Потребность в комплектующих п/ф от открытых строк-операций (единая
    модель): заказов на производство (дверь → каркас, цветная панель) и
    заданий на сами п/ф (цветная панель → сырая панель) — многоуровневый
    расчёт, как MRP. Строка расходует комплектующие, которые по составу её
    позиции нужны на этой операции (компонент без операции — на первой).
    Остаток — план строки минус годные и брак по ней: на них комплектующие
    уже списаны."""
    from app.models.items import Item, ItemComponent
    from app.models.production_orders import ProductionOrder
    from app.services.component_snapshot import snapshot_components
    from app.services.components import planned_components
    from app.services.shield_sanding import sanding_input_stage

    out: dict[int, list[PfDemandSource]] = defaultdict(list)
    q = (
        db.query(ProductionTaskLine, ProductionTask)
        .join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id)
        .options(joinedload(ProductionTaskLine.task).joinedload(ProductionTask.product_model))
        .filter(ProductionTask.is_active.is_(True), ProductionTaskLine.part_stage_id.isnot(None))
    )
    rows = q.all()
    if not rows:
        return out
    parts_by_item = {
        p.item_id: p
        for p in db.query(Part).options(selectinload(Part.stages)).filter(Part.is_active.is_(True)).all()
        if p.stages
    }
    done_by_line = dict(
        db.query(
            ProductionTaskLineReport.task_line_id,
            func.coalesce(func.sum(ProductionTaskLineReport.good_pieces + ProductionTaskLineReport.defect_pieces), 0),
        )
        .filter(
            ProductionTaskLineReport.task_line_id.in_([ln.id for ln, _ in rows]),
            ProductionTaskLineReport.counts_toward_line.is_(True),
        )
        .group_by(ProductionTaskLineReport.task_line_id)
        .all()
    )
    order_ids = {task.production_order_id for _, task in rows if task.production_order_id is not None}
    orders = {
        o.id: o for o in db.query(ProductionOrder).filter(ProductionOrder.id.in_(order_ids)).all()
    } if order_ids else {}
    material_ids = {line.material_id for line, _ in rows if line.material_id}
    color_ids = {line.color_id for line, _ in rows if line.color_id}
    from app.models.dictionaries import Color, Material
    materials = {m.id: m.name for m in db.query(Material).filter(Material.id.in_(material_ids)).all()} if material_ids else {}
    colors = {c.id: c.name for c in db.query(Color).filter(Color.id.in_(color_ids)).all()} if color_ids else {}

    # Маршруты и составы заранее загружаются для всех строк. Раньше цикл
    # делал отдельный запрос за этапом и за составом для каждой строки.
    stage_ids = {line.part_stage_id for line, _ in rows if line.part_stage_id is not None}
    stages = {
        stage.id: stage
        for stage in db.query(PartStage)
        .options(joinedload(PartStage.item).selectinload(Item.stages))
        .filter(PartStage.id.in_(stage_ids))
        .all()
    } if stage_ids else {}
    parent_item_ids = {
        stages[line.part_stage_id].item_id for line, _ in rows
        if line.component_snapshot is None and line.part_stage_id in stages
    }
    components_by_parent: dict[int, list] = defaultdict(list)
    if parent_item_ids:
        for component in (
            db.query(ItemComponent)
            .filter(ItemComponent.parent_item_id.in_(parent_item_ids))
            .order_by(ItemComponent.sort_order, ItemComponent.id)
            .all()
        ):
            components_by_parent[component.parent_item_id].append(component)
    planned_by_parent = {
        item_id: planned_components(components)
        for item_id, components in components_by_parent.items()
    }
    for line, task in rows:
        if line.is_closed or line.production_closed:
            continue
        stage = stages.get(line.part_stage_id)
        if stage is None:
            continue
        first_id = min(stage.item.stages, key=lambda s: s.sequence_order).id if stage.item.stages else stage.id
        order = orders.get(task.production_order_id) if task.production_order_id else None
        input_stage = sanding_input_stage(order, line, stage)
        stage_ids = {stage.id} if input_stage is None else {stage.id, input_stage.id}
        if line.component_snapshot is None:
            comps = [
                c for c in planned_by_parent.get(stage.item_id, [])
                if (c.stage_id or first_id) in stage_ids
            ]
        else:
            comps = [
                c for c in planned_components(snapshot_components(line.component_snapshot))
                if c.stage_id in stage_ids
            ]
        if not comps:
            continue
        done = float(done_by_line.get(line.id, 0))
        units_left = max(0.0, float(line.quantity_pieces) - done)
        if units_left <= 0:
            continue
        label = f"Заказ №{order.id} «{order.name}»" if order else (task.name or f"Задание №{task.id}")
        due_date = (order.ship_date or order.promised_ready) if order else None
        line_is_pet = is_pet_film(materials.get(line.material_id), colors.get(line.color_id))
        area_map = {a.code: a for a in db.query(Area).all()}
        site_map = {s.id: s for s in db.query(Site).all()}
        site_id, site_name = task_site(task, area_map, site_map)
        for comp in comps:
            part = parts_by_item.get(comp.component_item_id)
            if part is None:
                continue
            per = float(comp.qty_per_unit)
            out[part.id].append(
                PfDemandSource(
                    task_id=task.id, task_name=f"{label}: {stage.name}",
                    open_plan=round(float(line.quantity_pieces) * per, 2), done=round(done * per, 2),
                    remaining=round(units_left * per, 2),
                    due_date=due_date,
                    area=task.area,
                    is_pet=line_is_pet and is_stoevaya_mk(part.name),
                    site_id=site_id,
                    site_name=site_name,
                )
            )
    return out


@dataclass(frozen=True)
class PartReserve:
    part_id: int
    stock: float
    reserved: float
    free: float
    tasks: list[PfDemandSource]  # задания с обеспеченным резервом


def reserves_by_part(db: Session) -> list[PartReserve]:
    """Резерв п/ф по деталям для экранов остатков: сколько из остатка
    закреплено за заданиями цеха (обеспечено) и сколько свободно."""
    st = _state(db)
    out = []
    for part_id, sources in st.demand.items():
        tasks = [s for s in sources if s.reserved > 0]
        if not tasks:
            continue
        stock = st.stock.get(part_id, 0.0)
        reserved = st.reserved.get(part_id, 0.0)
        out.append(PartReserve(part_id, round(stock, 2), round(reserved, 2), round(max(0.0, stock - reserved), 2), tasks))
    return out


def load_part_reserve_state(
    db: Session, part_ids: set[int], *, flush: bool = False, snapshot: _State | None = None,
) -> _State | None:
    if not part_ids:
        return None
    has_reserve = db.query(PartReservation.id).filter(PartReservation.part_id.in_(part_ids)).first() is not None
    has_linked = (
        db.query(ProductionTaskLine.id)
        .join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id)
        .filter(ProductionTaskLine.part_id.in_(part_ids), ProductionTask.for_task_id.isnot(None))
        .first()
        is not None
    )
    if not has_reserve and not has_linked:
        return None
    if flush:
        db.flush()
    return snapshot if snapshot is not None else _state(db)


def foreign_reserve_limit(state: _State, part_id: int, task_id: int | None, allocated=None):
    others = [s for s in state.demand.get(part_id, ()) if s.task_id != task_id and s.reserved > 0]
    allocated = allocated or {}
    by_owner = defaultdict(float)
    for source in others:
        by_owner[source.task_id] += source.reserved
    reserved = sum(max(0.0, qty - allocated.get(owner, 0.0)) for owner, qty in by_owner.items())
    available = max(0.0, state.stock.get(part_id, 0.0) - reserved - sum(allocated.values()))
    return available, reserved, others


def preview_reserve_loader(db: Session):
    """Reuse one stock snapshot and the applicability result for each component."""
    snapshot = None

    @cache
    def load(part_id: int) -> _State | None:
        nonlocal snapshot
        state = load_part_reserve_state(db, {part_id}, snapshot=snapshot)
        if state is not None:
            snapshot = state
        return state

    return load


def check_foreign_reserve(
    db: Session, *, part_id: int, quantity: float, task_id: int | None, load_preview=None, allocated=None,
) -> None:
    """Запрет расходовать чужой резерв: задание task_id (None — расход без
    задания) может взять не больше остатка детали за вычетом обеспеченных
    резервов других заданий. ValueError — ничего не расходуется. Детали без
    резервов и без заданий п/ф «под задание» не проверяются вовсе."""
    if quantity <= 0:
        return
    st = load_preview(part_id) if load_preview is not None else load_part_reserve_state(db, {part_id}, flush=True)
    if st is None:
        return
    available, reserved, others = foreign_reserve_limit(st, part_id, task_id, allocated)
    if reserved <= 0:
        return
    if quantity > available + 1e-9:
        part = db.get(Part, part_id)
        by_task = defaultdict(float)
        for source in others:
            by_task[source.task_id] += source.reserved
        tasks = ", ".join(
            f"№{owner} ({qty - (allocated or {}).get(owner, 0):g} шт)"
            for owner, qty in by_task.items() if qty > (allocated or {}).get(owner, 0)
        )
        raise ValueError(
            f"«{part.name if part else part_id}»: {reserved:g} шт в резерве под задания {tasks}. "
            f"{'Этому заданию' if task_id else 'Без задания'} доступно {max(0.0, available):g} шт, нужно {quantity:g} шт — "
            f"снимите или уменьшите резерв в «Обеспечение п/ф» того задания"
        )


def compute_pf_demand(
    db: Session, task_ids: list[int] | None = None, site: str | None = None,
    through_area: str | None = None,
) -> list[PfDemandRow]:
    """Детали с этапами, у которых задан минимальный остаток, есть
    потребность по заданиям цеха или заказам на производство, или что-то в
    работе.

    task_ids — только выбранные задания цеха: «что произвести, чтобы
    закрыть именно их». Минимальный остаток тогда не добавляется (запас —
    не про конкретное задание); «есть» — свободный остаток плюс резерв этих
    заданий (резервы других заданий не в счёт), «в работе» — производимое
    под эти задания плюс запущенное без привязки к заданию; в список
    попадают только детали этих заданий.

    site — площадка ('Северный' | 'Фабрика'): фильтрует потребность по площадке.

    through_area — код участка: в список попадают только детали, чей
    маршрут проходит через этот участок (этап с этим участком). Задания
    при этом не режутся: у детали остаются все источники потребности.
    Пусто — без ограничения по маршруту."""
    st = _state(db)
    selected = set(task_ids or [])
    rows = []
    for p in st.parts:
        if through_area and not any(stage.area == through_area for stage in p.stages):
            continue
        sources = st.demand.get(p.id, [])
        if site:
            sources = [s for s in sources if s.site_name == site]
            if not sources:
                continue
        if selected:
            sources = [s for s in sources if s.task_id in selected]
            d = sum(s.remaining for s in sources)
            if d <= 0:
                continue
            free = max(0.0, st.stock.get(p.id, 0.0) - st.reserved.get(p.id, 0.0))
            stock = free + sum(s.reserved for s in sources)
            in_work = st.unlinked_in_work.get(p.id, 0.0) + sum(s.in_work for s in sources)
            rows.append(_row(st, p, sources=sources, task_demand=d, stock=stock, in_work=in_work, min_stock=None))
            continue
        d = sum(s.remaining for s in sources)
        w = st.in_work.get(p.id, 0.0)
        min_stock = part_norms(p).min_stock
        stk = st.stock.get(p.id, 0.0)
        if min_stock is None and d <= 0 and w <= 0 and stk <= 0:
            continue
        rows.append(
            _row(st, p, sources=sources, task_demand=d, stock=stk, in_work=w, min_stock=min_stock)
        )
    # сначала нехватка под задания и дефицит на участках-потребителях, затем пополнение до мин. остатка
    return sorted(
        rows,
        key=lambda r: (
            -r.shortage_tasks,
            -max(0.0, r.task_demand - r.area_stock),
            -r.shortage,
            -r.storage_stock,
            r.part_name,
        ),
    )


def compute_pf_preview(db: Session, items: list[tuple[int, float]]) -> list[PfDemandRow]:
    """Обеспечение п/ф ещё не созданного задания: сколько нужно по его
    строкам (деталь, шт) против свободного остатка (без резервов других
    заданий) и запущенного без привязки к заданию. Детали без этапов (п/ф не
    учитывается партиями) пропускаются."""
    st = _state(db)
    need: dict[int, float] = defaultdict(float)
    for part_id, qty in items:
        need[part_id] += qty
    rows = []
    for p in st.parts:
        if need.get(p.id, 0) <= 0:
            continue
        free = max(0.0, st.stock.get(p.id, 0.0) - st.reserved.get(p.id, 0.0))
        rows.append(
            _row(st, p, sources=[], task_demand=need[p.id], stock=free,
                 in_work=st.unlinked_in_work.get(p.id, 0.0), min_stock=None)
        )
    return sorted(rows, key=lambda r: (-r.shortage, r.part_name))
