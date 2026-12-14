"""Заказ на производство (единая модель, пункт 4).

Запуск раскладывает заказ по маршрутам позиций: одно задание («Задания
цеха») на каждый участок, строка — на каждую операцию каждой позиции
заказа. Строки без плёнки, с операцией техкарты: отчёт по ним двигает
партии, если позиция — деталь п/ф, и списывает в производство
комплектующие, которые по составу расходуются на этой операции
(consume_components_at_operation). Комплектующие обеспечиваются через
«Потребность п/ф» (заказ × состав, services/pf_demand.py)."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import false, func
from sqlalchemy.orm import Session

from app.core.constants import PART_UNIT_AUTO_WRITE_OFF_REASON_CODE
from app.models.areas import Area
from app.models.dictionaries import Part, PartStage
from app.models.items import Item, ItemComponent
from app.models.part_units import PartUnit, PartUnitStatus
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.production_orders import ORDER_CLOSED, ORDER_DRAFT, ORDER_RELEASED, ProductionOrder, ProductionOrderLine
from app.services.component_snapshot import ComponentUse, capture_components, operation_components
from app.services.components import live_item_names
from app.services.shield_sanding import WITHOUT_SANDING_REPORT, sanding_successors
from app.services.part_units import lock_part_lots, mint_part_unit, reported_good_pieces_by_unit, write_off_part_unit
from app.services.materials import KIND_MATERIAL, balances as material_balances, lock_material_items
from app.services.materials import consume as consume_material
from app.services.pf_demand import check_foreign_reserve
from app.services.lot_cost import note_component_cost


class OrderError(ValueError):
    pass


def without_route(item: Item | None) -> bool:
    """Изделие ведётся без этапов (16.10): у его типа нет маршрута (царговые
    пока так). В заказе — «в работе» с запуска, «готово» — отметкой
    (приход на склад готовой). У щитовой без маршрута — ошибка техкарты."""
    if item is None or item.stages:
        return False
    if item.type is not None:
        return not item.type.operations
    # изделие без типа, заведённое из счёта (новый погонаж и т.п., 19.10)
    kind = getattr(item, "kind", None)
    return kind is not None and kind.code == "izdelie"


def release_order(db: Session, order: ProductionOrder, user_id: int) -> list[ProductionTask]:
    """Запустить заказ: задания участкам по маршрутам позиций (без commit).
    Позиция без маршрута — ошибка, заказ не запускается целиком; кроме
    изделий без этапов (without_route) — они идут без заданий."""
    if order.status != ORDER_DRAFT:
        raise OrderError("Запустить можно только черновик заказа")
    if not order.lines:
        raise OrderError("В заказе нет строк")
    names = live_item_names(db, {ln.item_id for ln in order.lines})
    no_route = [
        names.get(ln.item_id, f"#{ln.item_id}") for ln in order.lines
        if not db.get(Item, ln.item_id).stages and not without_route(db.get(Item, ln.item_id))
    ]
    if no_route:
        raise OrderError("Нет маршрута у позиций: " + ", ".join(no_route) + " — задайте его в техкарте")
    area_names = {a.code: a.name for a in db.query(Area)}
    tasks: dict[str, ProductionTask] = {}
    components_cache: dict[int, list[dict]] = {}
    for ln in order.lines:
        item = db.get(Item, ln.item_id)
        part = db.query(Part).filter(Part.item_id == item.id).first()
        original_stages = sorted(item.stages, key=lambda s: s.sequence_order)
        successors = sanding_successors(item)
        stages = [stage for stage in original_stages if stage.id not in successors]
        # У детали п/ф последний этап — не операция, а готовая деталь на
        # хранении (как и в задании без плёнки): его в задание не берём.
        if part is not None and len(stages) > 1:
            stages = stages[:-1]
        for stage in stages:
            if not stage.area:
                raise OrderError(f"«{names.get(item.id)}»: у операции «{stage.name}» не задан участок")
            task = tasks.get(stage.area)
            if task is None:
                task = ProductionTask(
                    name=f"Заказ №{order.id} «{order.name}» — {area_names.get(stage.area, stage.area)}",
                    area=stage.area, created_by=user_id, production_order_id=order.id, is_active=True,
                )
                db.add(task)
                tasks[stage.area] = task
            task.lines.append(
                ProductionTaskLine(
                    quantity_pieces=ln.quantity, part_stage_id=stage.id, part_id=part.id if part else None,
                    part_name=names.get(item.id, item.name), width_mm=float(part.width_mm) if part else 0, length_m=0,
                    order_line_id=ln.id,
                    starts_part_after_blank=bool(part and stage is stages[0] and original_stages[0].id in successors),
                    component_snapshot=capture_components(db, item, components_cache, successor_stages=successors),
                )
            )
    order.release_settings = {**(order.release_settings or {}), WITHOUT_SANDING_REPORT: True}
    order.status = ORDER_RELEASED
    order.released_at = datetime.now(timezone.utc)
    db.flush()
    return list(tasks.values())


def attach_tasks_to_order(
    db: Session, tasks: list[ProductionTask], *, name: str, user_id: int, order_id: int | None = None,
    ship_date=None, kind: str = "customer",
) -> ProductionOrder:
    """Любое задание цеха — внутри заказа на производство (как в ERP: заказ
    → этапы на участки). order_id — добавить к запущенному заказу; без него
    — новый заказ под это задание: без строк позиций (работу задают строки
    самих заданий — плёнка, операции), сразу запущенный. Без commit."""
    if order_id is not None:
        order = db.get(ProductionOrder, order_id)
        if order is None:
            raise OrderError("Заказ не найден")
        if order.status != ORDER_RELEASED:
            raise OrderError("Добавить задание можно только в запущенный заказ")
    else:
        if ship_date is None:
            raise OrderError("Укажите срок — дату, к которой нужно сделать (от неё считаются сроки операций)")
        order = ProductionOrder(
            name=(" ".join(name.split()) or "Заказ")[:255], status=ORDER_RELEASED,
            released_at=datetime.now(timezone.utc), created_by=user_id, ship_date=ship_date, kind=kind,
        )
        db.add(order)
        db.flush()
    for task in tasks:
        task.production_order_id = order.id
    db.flush()
    # Сроки нового задания — в плане сразу (п/ф щитовых и работы участка).
    from app.services.planning import schedule_order

    schedule_order(db, order, user_id)
    return order


def sync_task_order(db: Session, order_id: int | None) -> None:
    """Заказ без строк позиций живёт своими заданиями: все в архиве — заказ
    закрыт, есть активное — запущен, заданий не осталось — заказ удаляется.
    Заказы с позициями ведут себя как раньше (закрывает начальник)."""
    if order_id is None:
        return
    db.flush()
    order = db.get(ProductionOrder, order_id)
    if order is None or order.lines:
        return
    tasks = db.query(ProductionTask).filter(ProductionTask.production_order_id == order_id).all()
    if not tasks:
        db.delete(order)
    elif any(t.is_active for t in tasks):
        order.status = ORDER_RELEASED
    else:
        order.status = ORDER_CLOSED
    db.flush()


COMPLETE_NOTE = "Закрыто: сделано полностью, без отчёта (плёнка списывается метражом)"


def complete_tasks(db: Session, tasks: list[ProductionTask]) -> None:
    for task in tasks:
        for line in task.lines:
            administratively_close_line(db, line)
        task.is_active = False
    db.flush()


def line_done_pieces(db: Session, line_id: int) -> float:
    """Засчитано по строке (годные + брак, отчёты «в счёт строки»)."""
    from sqlalchemy import func

    from app.models.production import ProductionTaskLineReport

    return float(
        db.query(func.coalesce(func.sum(ProductionTaskLineReport.good_pieces + ProductionTaskLineReport.defect_pieces), 0))
        .filter(ProductionTaskLineReport.task_line_id == line_id, ProductionTaskLineReport.counts_toward_line.is_(True))
        .scalar()
    )


def administratively_close_line(db: Session, line: ProductionTaskLine) -> None:
    """Stop work on the line without changing production or stock."""
    from app.services.defect_replacements import check_capacity

    check_capacity(db, line, 0, close=True)
    line.production_closed = True
    line.is_closed = True


def mark_line_ready(db: Session, order: ProductionOrder, line: ProductionOrderLine, qty: float, site_id: int | None, user_id: int):
    """«Готово» по строке изделия без этапов (16.10): приход на склад готовой
    продукции — дальше заказ клиента «готов» и отгрузка, как у всех."""
    from app.models.finished_goods import FG_RECEIPT, FgMove
    from app.services.finished_goods import lock_fg_items, totals_by_order_line

    if order.status != ORDER_RELEASED:
        raise OrderError("Отметить готовность можно только в запущенном заказе")
    if line.order_id != order.id:
        raise OrderError("Строка не из этого заказа")
    if not without_route(db.get(Item, line.item_id)):
        raise OrderError("У позиции есть маршрут — готовность считается по отчётам участков")
    lock_fg_items(db, [line.item_id])
    done = totals_by_order_line(db, [line.id]).get(line.id, {}).get("received", 0.0)
    left = round(float(line.quantity) - done, 2)
    if qty <= 0 or qty > left + 1e-9:
        raise OrderError(f"Можно отметить не больше {left:g} шт — столько осталось по строке" if left > 0 else "Строка уже готова целиком")
    move = FgMove(
        item_id=line.item_id, qty=qty, kind=FG_RECEIPT, site_id=site_id, order_line_id=line.id, invoice_no=line.invoice_no,
        user_id=user_id, note=f"Готово (без этапов): заказ №{order.id}",
    )
    db.add(move)
    db.flush()
    return move


def close_order(db: Session, order: ProductionOrder) -> None:
    if order.status != ORDER_RELEASED:
        raise OrderError("Закрыть можно только запущенный заказ")
    order.status = ORDER_CLOSED
    from app.services import film_reserve

    for task in db.query(ProductionTask).filter(ProductionTask.production_order_id == order.id):
        task.is_active = False
        film_reserve.release_task(db, task, None, "заказ закрыт")
    db.flush()


def _final_stage(part: Part) -> PartStage | None:
    return max(part.stages, key=lambda s: s.sequence_order) if part.stages else None


def detail_targets(db: Session, part: Part, from_defect: bool = False) -> list[tuple[Part, PartStage, float]]:
    """В какие детали по составу идёт деталь-комплектующее (заготовка до
    фрезеровки → детали с пазом): (деталь, операция расхода, норма на 1 шт).
    from_defect — из брака этой детали (строки состава «только брак»):
    операция не указана — первая операция детали."""
    if part.item_id is None:
        return []
    q = db.query(ItemComponent).filter(ItemComponent.component_item_id == part.item_id, ItemComponent.from_defect.is_(from_defect))
    if not from_defect:
        q = q.filter(ItemComponent.stage_id.isnot(None))
    out = []
    for comp in q:
        target = db.query(Part).filter(Part.item_id == comp.parent_item_id, Part.is_active.is_(True)).first()
        if target is None:
            continue
        stage = db.get(PartStage, comp.stage_id) if comp.stage_id else None
        if stage is None and from_defect and target.stages:
            stage = min(target.stages, key=lambda s: s.sequence_order)
        if stage is not None:
            out.append((target, stage, float(comp.qty_per_unit)))
    return sorted(out, key=lambda x: x[0].name)


def recycle_to_detail(
    db: Session, *, source_part_id: int, area: str, target_part_id: int, quantity_pieces: float, user_id: int,
    note: str | None = None,
) -> PartUnit:
    """«Переработать в деталь» по составу: брак детали (В_переработку, на
    участке area, FIFO) — в деталь, у которой в составе он отмечен «только
    брак» (36х100 из брака 36х108). Партия детали рождается на операции,
    где брак расходуется, брак списывается по норме состава событием
    «Переработка». Без commit."""
    from app.models.part_units import PartEventType
    from app.services.part_units import _split_or_reuse, record_part_event

    if quantity_pieces <= 0:
        raise ValueError("Укажите количество деталей")
    source = db.get(Part, source_part_id)
    if source is None:
        raise ValueError("Деталь-источник не найдена")
    target = next(((t, s, q) for t, s, q in detail_targets(db, source, from_defect=True) if t.id == target_part_id), None)
    if target is None:
        raise ValueError(f"По составу брак «{source.name}» не идёт в выбранную деталь")
    part, stage, per_unit = target
    if not stage.area:
        raise ValueError(f"У операции «{stage.name}» детали «{part.name}» не указан участок")
    need = round(per_unit * quantity_pieces, 4)
    db.flush()
    candidates = lock_part_lots(db.query(PartUnit).filter(
        PartUnit.part_id == source.id, PartUnit.area == area, PartUnit.status == PartUnitStatus.V_PERERABOTKU,
    ))
    available = sum(float(c.quantity_pieces) for c in candidates)
    if available + 1e-9 < need:
        raise ValueError(f"В переработке «{source.name}» {available:g} шт, а на {quantity_pieces:g} шт «{part.name}» нужно {need:g}")
    new_unit = mint_part_unit(
        db, part=part, quantity_pieces=quantity_pieces, user_id=user_id, stage_id=stage.id,
        note=(note or f"Из брака «{source.name}»")[:255],
    )
    db.flush()
    remaining = need
    labels = []
    for c in candidates:
        if remaining <= 1e-9:
            break
        take = min(remaining, float(c.quantity_pieces))
        piece = _split_or_reuse(db, c, take)
        piece.status = PartUnitStatus.SPISAN
        record_part_event(
            db, unit=piece, event_type=PartEventType.PERERABOTKA, user_id=user_id, quantity_delta=-take,
            related_part_unit_id=new_unit.id, note=note,
        )
        labels.append(f"№{piece.id} ({take:g} шт)")
        remaining -= take
    record_part_event(
        db, unit=new_unit, event_type=PartEventType.PERERABOTKA, user_id=user_id, quantity_delta=quantity_pieces,
        to_stage_id=stage.id, note=f"Из брака: {', '.join(labels)}"[:255],
    )
    db.flush()
    return new_unit


def make_detail_from_unit(
    db: Session, *, unit: PartUnit, target_part_id: int, quantity_pieces: float, user_id: int,
    occurred_at: datetime | None = None,
) -> PartUnit:
    """«Сделать деталь из заготовки» без задания (как «Перевести дальше»):
    операция детали, на которой по составу расходуется эта заготовка, —
    выполнена. Заготовка списывается в производство (норма × штук), партия
    детали рождается на этой операции, на её участке (у МК: отфрезерована и
    лежит на участке п/ф; на окутку — «Перевести на следующий этап», как
    остальные партии). Без commit."""
    if quantity_pieces <= 0:
        raise ValueError("Укажите количество деталей")
    target = next(((t, s, q) for t, s, q in detail_targets(db, unit.part) if t.id == target_part_id), None)
    if target is None:
        raise ValueError(f"«{unit.part.name}» по составу не идёт в выбранную деталь")
    part, stage, per_unit = target
    final = _final_stage(unit.part)
    if final is not None and unit.stage_id != final.id:
        raise ValueError(f"Партия ещё не готова: она на этапе «{unit.stage.name}», а нужна на «{final.name}»")
    if unit.status not in (PartUnitStatus.VYDAN_UCHASTKU, PartUnitStatus.NA_KHRANENII):
        raise ValueError("Из этой партии сейчас ничего не сделать — она не на участке и не на хранении")
    if not stage.area:
        raise ValueError(f"У операции «{stage.name}» детали «{part.name}» не указан участок")
    need = round(per_unit * quantity_pieces, 4)
    if need > float(unit.quantity_pieces) + 1e-9:
        raise ValueError(f"В партии №{unit.id} {float(unit.quantity_pieces):g} шт, а на {quantity_pieces:g} шт детали нужно {need:g}")
    # Без задания — зарезервированное под задания цеха не трогаем.
    check_foreign_reserve(db, part_id=unit.part_id, quantity=need, task_id=None)
    when = occurred_at or datetime.now(timezone.utc)
    write_off_part_unit(
        db, unit=unit, quantity_pieces=need, reason=PART_UNIT_AUTO_WRITE_OFF_REASON_CODE, user_id=user_id,
        note=f"В производство: {part.name} — {stage.name}"[:255], occurred_at=when,
    )
    new_unit = mint_part_unit(
        db, part=part, quantity_pieces=quantity_pieces, user_id=user_id, stage_id=stage.id,
        manufactured_at=when.date(), note=f"Из партии №{unit.id} «{unit.part.name}»"[:255],
    )
    db.flush()
    return new_unit



def component_input_units(db: Session, part: Part, area: str, from_defect: bool, *, lock: bool = False):
    def read(query):
        if lock:
            db.flush()
            return lock_part_lots(query)
        return query.order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc()).all()

    if from_defect:
        units = read(db.query(PartUnit).filter(
            PartUnit.part_id == part.id, PartUnit.status == PartUnitStatus.V_PERERABOTKU,
        ))
        return units, "брака в переработке"
    if db.query(PartUnit.id).filter(PartUnit.part_id == part.id).first() is None:
        return None
    q = db.query(PartUnit).filter(
        PartUnit.part_id == part.id,
        PartUnit.status.in_([PartUnitStatus.VYDAN_UCHASTKU, PartUnitStatus.NA_KHRANENII]),
    )
    final = _final_stage(part)
    if final is not None:
        q = q.filter(PartUnit.stage_id == final.id)
    # Последний этап без участка («Готово» — общий запас: заготовка МДФ
    # щитовой панели идёт дальше то на ламинацию, то на фрезеровку) или
    # этап готовности к ламинации (между Прессами и Фабрикой) —
    # партии берутся с любого участка; иначе — только с участка операции.
    anywhere = final is not None and (
        final.area is None
        or final.name in ("Готово", "Готова к ламинации")
        or (final.area in ("uchastok_membranno_vakuumnykh_pressov", "fabrika") and area in ("uchastok_membranno_vakuumnykh_pressov", "fabrika"))
    )
    if not anywhere:
        q = q.filter(PartUnit.area == area)
    units = read(q)
    return units, "готовых" if anywhere else "готовых на участке"


def operation_component_groups(db, stage, input_stage_id, component_snapshot):
    # Компонент без операции — на первой операции позиции (как и в
    # «Потребности п/ф», services/pf_demand.py).
    first = min(stage.item.stages, key=lambda s: s.sequence_order) if stage.item and stage.item.stages else stage
    component_stage_ids = [stage.id] if input_stage_id is None else [stage.id, input_stage_id]
    if component_snapshot is not None:
        # Состав снимка (зафиксирован при выпуске задания) — с учётом входной
        # операции: у щита шлифовка идёт вместе со своей операцией.
        comps = operation_components(
            component_snapshot, stage, (input_stage_id,) if input_stage_id is not None else ()
        )
    else:
        comps = (
            db.query(ItemComponent)
            .filter(
                ItemComponent.parent_item_id == stage.item_id,
                ItemComponent.stage_id.in_(component_stage_ids)
                | (ItemComponent.stage_id.is_(None) if first.id in component_stage_ids else false()),
            )
            .order_by(ItemComponent.sort_order, ItemComponent.id)
            .all()
        )
    # Группы «или» (alt_group) — берётся по порядку, можно добрать из
    # нескольких вариантов; строка без группы — сама себе группа.
    groups: list[list[ItemComponent | ComponentUse]] = []
    by_alt: dict[int, list[ItemComponent | ComponentUse]] = {}
    for comp in comps:
        if comp.alt_group is None:
            groups.append([comp])
        elif comp.alt_group in by_alt:
            by_alt[comp.alt_group].append(comp)
        else:
            by_alt[comp.alt_group] = [comp]
            groups.append(by_alt[comp.alt_group])
    return groups


def component_planner(
    db: Session, *, stage: PartStage, area: str, task_id: int | None = None,
    input_stage_id: int | None = None, component_snapshot: list[dict] | None = None,
    lock: bool = False,
):
    """Prepare a BOM allocator for reporting or read-only previews."""
    if lock:
        db.flush()
    groups = operation_component_groups(db, stage, input_stage_id, component_snapshot)
    items = {c.component_item_id: db.get(Item, c.component_item_id) for group in groups for c in group}
    material_ids = [id_ for id_, item in items.items() if item is not None and item.kind.code == KIND_MATERIAL]
    if lock:
        lock_material_items(db, material_ids)
    raw_stock = {id_: Decimal(str(qty)) for id_, qty in material_balances(db, material_ids).items()}
    lot_stock: dict[int, Decimal] = {}
    lot_pools = {}
    for group in groups:
        for comp in group:
            item = items[comp.component_item_id]
            if item is None:
                raise ValueError(f"Компонент состава №{comp.component_item_id} не найден")
            if float(comp.qty_per_unit) <= 0:
                raise ValueError(f"«{item.name}»: норма расхода должна быть больше нуля")
            if item.kind.code == KIND_MATERIAL:
                if comp.from_defect:
                    raise ValueError(f"«{item.name}»: для сырья не задан учёт партий брака")
                continue
            key = (item.id, bool(comp.from_defect))
            if key in lot_pools:
                continue
            part = db.query(Part).filter(Part.item_id == item.id).first()
            if part is None:
                raise ValueError(f"«{item.name}»: для компонента состава не настроен учёт партий П/Ф")
            units, _ = component_input_units(db, part, area, comp.from_defect, lock=lock) or ([], "")
            reported = reported_good_pieces_by_unit(db, [u.id for u in units]) if not comp.from_defect else {}
            for unit in units:
                lot_stock.setdefault(unit.id, max(Decimal(0), Decimal(str(unit.quantity_pieces))
                                                   - Decimal(str(reported.get(unit.id, 0)))))
            lot_pools[key] = part, units

    def allocate(quantity, *, used_raw=None, used_lots=None, used_parts=None, shortages: list[str] | None = None):
        used_raw, used_lots, used_parts = used_raw or {}, used_lots or {}, used_parts or {}
        raw_free = {id_: qty - used_raw.get(id_, 0) for id_, qty in raw_stock.items()}
        lot_free = {id_: max(Decimal(0), qty - used_lots.get(id_, 0)) for id_, qty in lot_stock.items()}
        ordinary_totals = defaultdict(float)
        raw_plan = defaultdict(Decimal)
        lot_plan = []
        qty = Decimal(str(quantity))
        if shortages is not None:
            mandatory_raw = defaultdict(list)
            for options in groups:
                if len(options) == 1:
                    comp = options[0]
                    if items[comp.component_item_id].kind.code == KIND_MATERIAL:
                        mandatory_raw[comp.component_item_id].append(Decimal(str(comp.qty_per_unit)))
            for item_id, rates in mandatory_raw.items():
                item = items[item_id]
                available = max(Decimal(0), raw_free.get(item_id, Decimal(0)))
                unit = item.unit or item.kind.unit or 'ед'
                required = sum((qty * rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) for rate in rates)
                if required > available:
                    norm = " + ".join(f"{rate.normalize():f}" for rate in rates)
                    shortages.append(
                        f"«{item.name}»: доступно {available.normalize():f} {unit}, "
                        f"требуется {required.normalize():f} {unit} (норма на изделие: {norm} {unit})"
                    )
        # Satisfy required inputs before flexible groups use the same stock.
        for group in sorted(groups, key=lambda options: len(options) > 1):
            left = qty
            variants = []
            for comp in group:
                item = items[comp.component_item_id]
                per = Decimal(str(comp.qty_per_unit))
                if item.kind.code == KIND_MATERIAL:
                    available = max(Decimal(0), raw_free.get(item.id, Decimal(0)))
                    candidates = None
                    quantum = Decimal("0.0001")
                else:
                    key = (item.id, bool(comp.from_defect))
                    part, candidates = lot_pools[key]
                    available = sum((lot_free[u.id] for u in candidates), Decimal(0))
                    quantum = Decimal("0.01")
                variants.append(f"«{item.name}»: доступно {available:g} {item.unit or 'ед'}, "
                                f"требуется {(left * per).quantize(quantum, rounding=ROUND_HALF_UP):g}")
                needed = (left * per).quantize(quantum, rounding=ROUND_HALF_UP)
                take = min(needed, available)
                if take > 0:
                    if candidates is None:
                        raw_plan[item.id] += take
                        raw_free[item.id] -= take
                    else:
                        if not comp.from_defect:
                            ordinary_totals[part.id] += float(take)
                        remaining = take
                        for unit in candidates:
                            from_lot = min(remaining, lot_free[unit.id])
                            if from_lot > 0:
                                lot_free[unit.id] -= from_lot
                                lot_plan.append((comp, unit, from_lot))
                                remaining -= from_lot
                            if remaining <= 0:
                                break
                if take == needed:
                    left = Decimal(0)
                    break
                left -= take / per
            if left > 0:
                message = f"Не хватает компонентов для операции «{stage.name}» — " + "; ".join(variants)
                if shortages is None:
                    raise ValueError(message)
                if len(group) != 1 or items[group[0].component_item_id].kind.code != KIND_MATERIAL:
                    shortages.append(message)

        for part_id, needed in ordinary_totals.items():
            try:
                check_foreign_reserve(db, part_id=part_id, quantity=needed + used_parts.get(part_id, 0), task_id=task_id)
            except ValueError as error:
                if shortages is None:
                    raise
                shortages.append(str(error))
        return raw_plan, lot_plan, ordinary_totals

    return items, bool(groups), allocate


def consume_components_at_operation(
    db: Session, *, stage: PartStage, area: str, quantity: float, user_id: int, note: str | None = None,
    task_id: int | None = None, task_line_id: int | None = None,
    input_stage_id: int | None = None,
    component_snapshot: list[dict] | None = None,
) -> list[tuple[PartUnit, float]]:
    """Plan all BOM withdrawals against locked stock, then apply the plan."""
    if quantity <= 0:
        return []
    items, _, allocate = component_planner(
        db, stage=stage, area=area, task_id=task_id, input_stage_id=input_stage_id,
        component_snapshot=component_snapshot, lock=True,
    )
    raw_plan, lot_plan, _ = allocate(quantity)
    for item_id, needed in raw_plan.items():
        consume_material(db, item=items[item_id], qty=float(needed), user_id=user_id, task_line_id=task_line_id,
                         note=note or f"В производство: {stage.name}")
    written: list[tuple[PartUnit, float]] = []
    for comp, unit, needed in lot_plan:
        take = float(needed)
        written_unit = write_off_part_unit(
            db, unit=unit, quantity_pieces=take, reason=PART_UNIT_AUTO_WRITE_OFF_REASON_CODE, user_id=user_id,
            note=note or (f"Из брака в производство: {stage.name}" if comp.from_defect else f"В производство: {stage.name}"),
            task_line_id=task_line_id,
        )
        written.append((written_unit, take))
        note_component_cost(db, task_line_id, take, unit.unit_cost_rub)
    db.flush()
    return written
