"""Linked replacement work and quantity holds for rejected production pieces."""

from collections import defaultdict
from datetime import datetime, timezone
from math import ceil

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.production import (
    DefectReplacement, DefectReplacementHold, DefectReplacementStep,
    ProductionTask, ProductionTaskLine, ProductionTaskLineReport,
)
from app.models.production_orders import ORDER_RELEASED, ProductionOrder, ProductionOrderLine
from app.services.planning import order_chains, previous_order_line_sources, route_predecessors
from app.services.task_line_sources import allocate_source_quantities, source_allocations


def line_totals(db: Session, ids: set[int]) -> dict[int, tuple[float, float]]:
    if not ids:
        return {}
    report = ProductionTaskLineReport
    return {
        line_id: (float(good), float(defect))
        for line_id, good, defect in db.query(
            report.task_line_id, func.sum(report.good_pieces), func.sum(report.defect_pieces),
        ).filter(report.task_line_id.in_(ids), report.counts_toward_line.is_(True))
        .group_by(report.task_line_id)
    }


def held_quantities(db: Session, ids: set[int]) -> dict[int, int]:
    if not ids:
        return {}
    holds = db.query(DefectReplacementHold, DefectReplacement).join(
        DefectReplacement, DefectReplacement.id == DefectReplacementHold.replacement_id,
    ).filter(DefectReplacementHold.line_id.in_(ids)).all()
    totals = line_totals(db, {case.final_line_id for _, case in holds})
    held: dict[int, int] = defaultdict(int)
    for hold, case in holds:
        outstanding = max(0, case.quantity - totals.get(case.final_line_id, (0, 0))[0])
        held[hold.line_id] += ceil(hold.quantity * outstanding / case.quantity - 1e-9)
    return dict(held)


def lock_lines(db: Session, ids: set[int]) -> None:
    if ids:
        db.query(ProductionTaskLine.id).filter(ProductionTaskLine.id.in_(ids)).order_by(
            ProductionTaskLine.id,
        ).with_for_update().all()


def input_return_lines(db, final_ids):
    """Only explicitly marked routes return inputs. Legacy routes credited finished operations."""
    if not final_ids:
        return set()
    rows = db.query(ProductionTaskLine.id, ProductionOrder.release_settings).join(
        ProductionTask, ProductionTask.id == ProductionTaskLine.task_id,
    ).join(ProductionOrder, ProductionOrder.id == ProductionTask.production_order_id).filter(
        ProductionTaskLine.id.in_(final_ids), ProductionOrder.kind == "rework",
    )
    return {lid for lid, settings in rows if lid in (settings or {}).get("return_input_lines", [])}


def origin_replacement_quantities(db: Session, ids: set[int]) -> dict[int, tuple[int, float]]:
    """Committed and outstanding replacement pieces on the rejected operation itself."""
    if not ids:
        return {}
    report = ProductionTaskLineReport
    cases = db.query(report.task_line_id, DefectReplacement).join(
        DefectReplacement, DefectReplacement.report_id == report.id,
    ).filter(report.task_line_id.in_(ids)).all()
    totals = line_totals(db, {case.final_line_id for _, case in cases})
    inputs = input_return_lines(db, {case.final_line_id for _, case in cases})
    result: dict[int, tuple[int, float]] = {}
    for line_id, case in cases:
        planned, outstanding = result.get(line_id, (0, 0))
        returned = min(case.quantity, totals.get(case.final_line_id, (0, 0))[0])
        blocked = case.quantity - returned if case.final_line_id in inputs else case.quantity
        result[line_id] = (planned + blocked, outstanding + case.quantity - returned)
    return result


def check_capacity(
    db: Session, line: ProductionTaskLine, quantity: float, *, close: bool = False, synthetic: bool = False, lock: bool = True,
) -> None:
    if lock:
        lock_lines(db, {line.id})
    step = db.get(DefectReplacementStep, line.id)
    held = held_quantities(db, {line.id}).get(line.id, 0)
    origins = origin_replacement_quantities(db, {line.id})
    committed, outstanding = origins.get(line.id, (0, 0))
    if step is None and not held and line.id not in origins:
        return
    ids = {line.id}
    if step and step.previous_line_id:
        ids.add(step.previous_line_id)
    totals = line_totals(db, ids)
    good, defect = totals.get(line.id, (0, 0))
    if line.id in origins:
        free = max(0, float(line.quantity_pieces) - good - committed)
        if (close and outstanding > 1e-9) or quantity > free + 1e-9:
            if outstanding > 1e-9:
                raise HTTPException(409, f"Ожидается замена брака: {outstanding:g} шт. Для обычной сдачи доступно {free:g} шт")
            raise HTTPException(409, f"Замена брака уже зачтена. Для обычной сдачи доступно {free:g} шт")
    if step:
        if quantity > max(0, float(line.quantity_pieces) - good) + 1e-9:
            raise HTTPException(409, "Количество превышает остаток по заданию на замену брака")
        if synthetic and quantity > 0:
            raise HTTPException(409, "Сдайте фактический выпуск по заданию на замену брака")
        if close and good < float(line.quantity_pieces):
            raise HTTPException(409, "Задание на замену ещё не выполнено")
        if step.previous_line_id:
            available = totals.get(step.previous_line_id, (0, 0))[0] - good - defect
            if quantity > available + 1e-9:
                raise HTTPException(409, f"По предыдущей операции замены доступно {max(0, available):g} шт")
    if held and (close or good + defect + quantity > float(line.quantity_pieces) - held + 1e-9):
        available = max(0, float(line.quantity_pieces) - good - defect - held)
        raise HTTPException(409, f"Ожидается замена брака: {held} шт. Сейчас доступно {available:g} шт")


def replacement_context(db: Session, line: ProductionTaskLine) -> int | None:
    step = db.get(DefectReplacementStep, line.id)
    if step:
        case = db.get(DefectReplacement, step.replacement_id)
        return db.get(ProductionOrderLine, case.order_line_id).order_id
    return line.task.production_order_id


def report_replacements(db: Session, report: ProductionTaskLineReport) -> dict:
    line = report.task_line
    sources = source_allocations(db, [line]).get(line.id, {})
    allocations = allocate_source_quantities(float(line.quantity_pieces), sources, precision=0)
    candidates = (
        db.query(ProductionOrderLine).filter(ProductionOrderLine.id.in_(allocations)).all()
        if allocations else []
    )
    from app.models.items import Item, ItemType
    from app.services.item_attrs import effective_direction

    items = {item.id: (item, item_type) for item, item_type in db.query(Item, ItemType)
             .outerjoin(ItemType, Item.type_id == ItemType.id)
             .filter(Item.id.in_({row.item_id for row in candidates}))} if candidates else {}
    pooled = line.part_id is not None and line.task.area != "skleyka_shchitov" and bool(items) and all(
        effective_direction(item, item_type) == "shield" for item, item_type in items.values()
    )
    cases = db.query(DefectReplacement).filter_by(report_id=report.id).order_by(DefectReplacement.id).all()
    return {
        "remaining": max(0, int(report.defect_pieces) - sum(case.quantity for case in cases)),
        "pooled": pooled,
        "sources": [
            {"id": row.id, "name": items[row.item_id][0].name if row.item_id in items else "", "invoice": row.invoice_no, "quantity": allocations[row.id]}
            for row in sorted(candidates, key=lambda item: item.id) if allocations[row.id] > 0 and row.order_id == line.task.production_order_id
            and all(case.order_line_id != row.id for case in cases)
        ],
        "replacements": [
            {
                "id": case.id, "quantity": case.quantity,
                "order_id": db.query(ProductionTask.production_order_id).join(
                    ProductionTaskLine, ProductionTaskLine.task_id == ProductionTask.id,
                ).filter(ProductionTaskLine.id == case.final_line_id).scalar(),
                "task_ids": [task_id for (task_id,) in db.query(ProductionTaskLine.task_id)
                    .join(DefectReplacementStep, DefectReplacementStep.line_id == ProductionTaskLine.id)
                    .filter(DefectReplacementStep.replacement_id == case.id).order_by(ProductionTaskLine.id)],
            }
            for case in cases
        ],
    }


def launch_replacement(
    db: Session, report: ProductionTaskLineReport, source_id: int | None, quantity: int, user_id: int,
) -> None:
    report = db.query(ProductionTaskLineReport).filter_by(id=report.id).with_for_update().one()
    line = report.task_line
    context = report_replacements(db, report)
    if context["pooled"]:
        if not line.part_stage_id or quantity != context["remaining"] or quantity > sum(row["quantity"] for row in context["sources"]):
            raise HTTPException(422, "Запустите замену на весь оставшийся брак по отчёту")
        left = quantity
        for source in context["sources"]:
            used = min(left, int(source["quantity"]))
            _launch_for_source(db, report, source, used, user_id, shield_panel=True)
            left -= used
            if left == 0:
                break
        return
    if source_id is None:
        raise HTTPException(422, "Выберите исходную позицию заказа")

    existing = db.query(DefectReplacement).filter_by(report_id=report.id, order_line_id=source_id).first()
    if existing:
        if existing.quantity == quantity:
            return
        raise HTTPException(409, "По этой исходной позиции уже запущена замена")

    source = next((item for item in context["sources"] if item["id"] == source_id), None)
    if not line.part_stage_id or not source or quantity > min(source["quantity"], context["remaining"]):
        raise HTTPException(422, "Количество замены превышает брак или план исходной позиции")
    _launch_for_source(db, report, source, quantity, user_id)


def _launch_for_source(db: Session, report: ProductionTaskLineReport, source: dict, quantity: int, user_id: int, *, shield_panel: bool = False) -> None:
    line = report.task_line
    source_id = source["id"]
    order = db.get(ProductionOrder, line.task.production_order_id)
    chains = order_chains(db, order)
    stage = chains.stage_of.get(line.id)
    if stage is None:
        raise HTTPException(422, "Операция отсутствует в рабочем маршруте заказа")

    by_id = {original.id: original for original in chains.lines}
    if line.part_id is not None:
        # A blank, machined panel and laminated panel can have different
        # catalog IDs while belonging to the same physical path.
        parents = route_predecessors(chains, source_id)
        route = [line]
        seen = {line.id}
        while True:
            ids = {pid for pid in parents.get(route[-1].id, ()) if by_id[pid].part_id is not None}
            if not ids:
                break
            if len(ids) != 1 or ids & seen:
                raise HTTPException(409, "В маршруте детали есть параллельные операции. Уточните маршрут замены")
            previous_id = next(iter(ids))
            seen.add(previous_id)
            route.append(by_id[previous_id])
        route.reverse()
    else:
        predecessors = previous_order_line_sources(chains, line.id, {source_id})
        route = [candidate for candidate in chains.lines if candidate.id in predecessors
                 and (candidate_stage := chains.stage_of.get(candidate.id)) is not None
                 and (candidate_stage.part_id, candidate_stage.item_id) == (stage.part_id, stage.item_id)]
        route.append(line)
        route.sort(key=lambda row: chains.stage_of[row.id].sequence_order)
        if len({chains.stage_of[row.id].sequence_order for row in route}) != len(route):
            raise HTTPException(409, "Найдены параллельные операции. Уточните маршрут исходной позиции")

    from app.services.operation_roles import is_film
    from app.services.shield_sanding import skipped_sanding_lines
    # A rejected laminated panel needs a new input, not a second lamination task.
    return_input = shield_panel and is_film(stage) and len(route) > 1
    if return_input:
        skipped = skipped_sanding_lines(order)
        route = [r for r in route[:-1] if r.id not in skipped]
        if not route:
            raise HTTPException(409, "Нет рабочего этапа для выпуска заготовки перед ламинацией")

    allocations = source_allocations(db, chains.lines)
    downstream = {}
    for candidate in chains.lines:
        target = allocations.get(candidate.id, {}).get(source_id, 0)
        if target > 0 and line.id in previous_order_line_sources(chains, candidate.id, {source_id}):
            target_plan = allocate_source_quantities(
                float(candidate.quantity_pieces), allocations[candidate.id], precision=0,
            )[source_id]
            if target_plan > 0:
                downstream[candidate.id] = ceil(target_plan * quantity / source["quantity"])

    lock_lines(db, {line.id, *downstream})
    good = line_totals(db, {line.id}).get(line.id, (0, 0))[0]
    committed = origin_replacement_quantities(db, {line.id}).get(line.id, (0, 0))[0]
    if good + committed + quantity > float(line.quantity_pieces) + 1e-9:
        raise HTTPException(409, "Брак уже досдан обычным отчётом или количество превышает остаток по плану")
    replacement_order_id = db.query(ProductionTask.production_order_id).join(
        ProductionTaskLine, ProductionTaskLine.task_id == ProductionTask.id,
    ).join(DefectReplacement, DefectReplacement.final_line_id == ProductionTaskLine.id).filter(
        DefectReplacement.report_id == report.id, ProductionTask.production_order_id.is_not(None),
    ).limit(1).scalar()
    replacement_order = db.get(ProductionOrder, replacement_order_id) if replacement_order_id else None
    if replacement_order is None:
        replacement_order = ProductionOrder(
            name=f"Переделка брака · заказ №{order.id} · отчёт №{report.id}",
            status=ORDER_RELEASED, released_at=datetime.now(timezone.utc), created_by=user_id,
            kind="rework", release_settings={"rework_origin": {"order_id": order.id, "report_id": report.id, "task_id": line.task_id}}, note=f"Исходное задание №{line.task_id}",
        )
    from app.models.dictionaries import Part
    original_source = db.get(ProductionOrderLine, source_id)
    part = db.get(Part, line.part_id) if line.part_id else None
    replacement_source = ProductionOrderLine(
        order=replacement_order, item_id=part.item_id if part and part.item_id else original_source.item_id,
        quantity=quantity, invoice_no=original_source.invoice_no,
    )
    db.add(replacement_source)
    db.flush()
    new_lines = []
    for original in route:
        task = ProductionTask(
            name=f"Замена брака · заказ №{order.id} · задание №{line.task_id} · отчёт №{report.id}",
            production_order_id=replacement_order.id, area=original.task.area, lam_area=original.task.lam_area, site_snapshot=original.task.site_snapshot, created_by=user_id,
        )
        replacement_line = ProductionTaskLine(
            task=task, order_line_id=replacement_source.id, quantity_pieces=quantity, part_name=original.part_name,
            part_id=original.part_id, part_stage_id=original.part_stage_id,
            width_mm=original.width_mm, length_m=original.length_m, strip_width_mm=original.strip_width_mm,
            material_id=original.material_id, color_id=original.color_id, thickness_id=original.thickness_id,
            program=original.program, instruction=original.instruction, component_snapshot=original.component_snapshot,
            route_snapshot=original.route_snapshot, film_policy_snapshot=original.film_policy_snapshot,
            use_illiquid=original.use_illiquid, starts_part_after_blank=original.starts_part_after_blank,
        )
        db.add(replacement_line)
        new_lines.append(replacement_line)
    db.flush()
    if return_input:
        settings = dict(replacement_order.release_settings or {})
        settings["return_input_lines"] = [*settings.get("return_input_lines", []), new_lines[-1].id]
        replacement_order.release_settings = settings
        new_lines[-1].task.for_task_id = line.task_id
        # Mirror explicit sanding skips for the new line IDs.
        from app.services.shield_sanding import SETTINGS_KEY
        origin_settings = dict(order.release_settings or {})
        sanding = dict(origin_settings.get(SETTINGS_KEY) or {})
        jobs = dict(sanding.get("job_stages") or {})
        for original, new_line in zip(route, new_lines):
            if str(original.id) in jobs:
                jobs[str(new_line.id)] = jobs[str(original.id)]
        if jobs:
            order.release_settings = {**origin_settings, SETTINGS_KEY: {**sanding, "job_stages": jobs}}
    case = DefectReplacement(
        report_id=report.id, order_line_id=source_id, quantity=quantity, final_line_id=new_lines[-1].id,
    )
    db.add(case)
    db.flush()
    previous_line_id = None
    for replacement_line in new_lines:
        db.add(DefectReplacementStep(
            line_id=replacement_line.id, replacement_id=case.id, previous_line_id=previous_line_id,
        ))
        previous_line_id = replacement_line.id
    db.add_all(
        DefectReplacementHold(replacement_id=case.id, line_id=line_id, quantity=qty)
        for line_id, qty in downstream.items()
    )


def related_tasks(db: Session, line_ids: set[int]) -> tuple[int | None, list[int]]:
    if not line_ids:
        return None, []
    step = db.query(DefectReplacementStep).filter(DefectReplacementStep.line_id.in_(line_ids)).first()
    origin_task = None
    if step:
        case = db.get(DefectReplacement, step.replacement_id)
        origin_task = db.get(ProductionTaskLineReport, case.report_id).task_line.task_id
    report_ids = db.query(ProductionTaskLineReport.id).filter(ProductionTaskLineReport.task_line_id.in_(line_ids))
    tasks = db.query(ProductionTaskLine.task_id).join(
        DefectReplacementStep, DefectReplacementStep.line_id == ProductionTaskLine.id,
    ).join(DefectReplacement, DefectReplacement.id == DefectReplacementStep.replacement_id).filter(
        DefectReplacement.report_id.in_(report_ids),
    ).distinct().order_by(ProductionTaskLine.task_id)
    return origin_task, [task_id for (task_id,) in tasks]


def has_replacement_history(db: Session, line_ids: set[int]) -> bool:
    if not line_ids:
        return False
    origin_task, tasks = related_tasks(db, line_ids)
    return bool(origin_task or tasks or db.query(DefectReplacementHold.line_id).filter(
        DefectReplacementHold.line_id.in_(line_ids),
    ).first())


def replacement_credits(db: Session, ids: set[int]) -> dict[int, dict[int, float]]:
    if not ids:
        return {}
    report = ProductionTaskLineReport
    cases = db.query(report.task_line_id, DefectReplacement).join(
        DefectReplacement, DefectReplacement.report_id == report.id,
    ).filter(report.task_line_id.in_(ids)).all()
    totals = line_totals(db, {case.final_line_id for _, case in cases})
    inputs = input_return_lines(db, {case.final_line_id for _, case in cases})
    credits: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))
    for line_id, case in cases:
        if case.final_line_id in inputs:
            continue
        credits[line_id][case.order_line_id] += min(case.quantity, totals.get(case.final_line_id, (0, 0))[0])
    return {line_id: dict(by_source) for line_id, by_source in credits.items()}


def pending_origins_for_line(db: Session, line_id: int) -> dict[int, set[int]]:
    """Active replacements already explain missing pieces on this downstream line."""
    report = ProductionTaskLineReport
    cases = db.query(report.task_line_id, DefectReplacement).join(
        DefectReplacement, DefectReplacement.report_id == report.id,
    ).join(DefectReplacementHold, DefectReplacementHold.replacement_id == DefectReplacement.id).filter(
        DefectReplacementHold.line_id == line_id,
    ).all()
    totals = line_totals(db, {case.final_line_id for _, case in cases})
    origins: dict[int, set[int]] = defaultdict(set)
    for origin_id, case in cases:
        if totals.get(case.final_line_id, (0, 0))[0] < case.quantity:
            origins[origin_id].add(case.order_line_id)
    return dict(origins)


def defect_hub_rows(db: Session, order_id: int | None, can_view_task, *, related_task_id: int | None = None) -> list[dict]:
    """Defect reports with linked replacement steps and their actual returned output."""
    from app.models.dictionaries import PartStage
    from app.services.route_snapshot import stage_for_line

    report_model = ProductionTaskLineReport
    q = db.query(report_model, ProductionTaskLine, ProductionTask, ProductionOrder).join(
        ProductionTaskLine, report_model.task_line_id == ProductionTaskLine.id,
    ).join(ProductionTask, ProductionTaskLine.task_id == ProductionTask.id).join(
        ProductionOrder, ProductionOrder.id == ProductionTask.production_order_id,
    ).filter(report_model.counts_toward_line.is_(True), report_model.defect_pieces > 0)
    if order_id is not None:
        q = q.filter(ProductionOrder.id == order_id)
    if related_task_id is not None:
        from sqlalchemy import or_
        linked = db.query(DefectReplacement.report_id).join(
            DefectReplacementStep, DefectReplacementStep.replacement_id == DefectReplacement.id,
        ).join(ProductionTaskLine, ProductionTaskLine.id == DefectReplacementStep.line_id).filter(
            ProductionTaskLine.task_id == related_task_id,
        )
        q = q.filter(or_(ProductionTask.id == related_task_id, report_model.id.in_(linked)))
    origins = [(r, line, task, order) for r, line, task, order in
               q.order_by(report_model.reported_at.desc(), report_model.id.desc()).all() if can_view_task(task)]
    if not origins:
        return []
    cases = db.query(DefectReplacement).filter(
        DefectReplacement.report_id.in_({r.id for r, _, _, _ in origins}),
    ).order_by(DefectReplacement.id).all()
    cases_by_report = defaultdict(list)
    for case in cases:
        cases_by_report[case.report_id].append(case)
    steps = db.query(DefectReplacementStep, ProductionTaskLine, ProductionTask).join(
        ProductionTaskLine, ProductionTaskLine.id == DefectReplacementStep.line_id,
    ).join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id).filter(
        DefectReplacementStep.replacement_id.in_({case.id for case in cases}),
    ).order_by(ProductionTaskLine.id).all() if cases else []
    facts = line_totals(db, {line.id for _, line, _ in steps})
    stages = {stage.id: stage for stage in db.query(PartStage).filter(
        PartStage.id.in_({line.part_stage_id for _, line, _ in steps} |
                         {line.part_stage_id for _, line, _, _ in origins}),
    )}

    def operation(line, task):
        stage = stage_for_line(line, stages.get(line.part_stage_id))
        return stage.name if stage is not None else task.area

    steps_by_case = defaultdict(list)
    for step, line, task in steps:
        good, defects = facts.get(line.id, (0, 0))
        steps_by_case[step.replacement_id].append({
            "task_id": task.id, "line_id": line.id, "previous_line_id": step.previous_line_id,
            "order_id": task.production_order_id,
            "position": line.part_name or "", "area": task.area, "operation": operation(line, task),
            "plan": float(line.quantity_pieces), "good": good, "defects": defects,
        })

    source_ids = {case.order_line_id for case in cases}
    sources = {source.id: source for source in db.query(ProductionOrderLine).filter(
        ProductionOrderLine.id.in_(source_ids),
    )} if source_ids else {}

    result = []
    for report, line, task, order in origins:
        replacements = [{
            "id": case.id, "quantity": case.quantity,
            "order_id": next((step["order_id"] for step in steps_by_case[case.id]), None),
            "source_line_id": case.order_line_id,
            "invoice_no": sources[case.order_line_id].invoice_no if case.order_line_id in sources else None,
            "returned": min(case.quantity, facts.get(case.final_line_id, (0, 0))[0]),
            "steps": steps_by_case[case.id],
        } for case in cases_by_report[report.id]]
        launched = sum(case["quantity"] for case in replacements)
        result.append({
            "report_id": report.id, "order_id": order.id, "order_name": order.name,
            "task_id": task.id, "position": line.part_name or task.name or "",
            "area": task.area, "operation": operation(line, task), "reported_at": report.reported_at,
            "note": report.note, "quantity": float(report.defect_pieces), "launched": launched,
            "remaining": max(0, float(report.defect_pieces) - launched),
            "returned": sum(case["returned"] for case in replacements), "replacements": replacements,
        })
    return result
