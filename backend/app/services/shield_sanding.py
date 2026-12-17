"""Untracked sanding in a launched order, with explicit links to its job rows."""

from app.models.dictionaries import PartStage
from app.models.production_orders import ORDER_DRAFT, ProductionOrder
from app.models.items import Item
from app.models.production import ProductionTaskLine

SETTINGS_KEY = "untracked_sanding"
WITHOUT_SANDING_REPORT = "untracked_shield_sanding"
PANEL_TYPES = {"Панель щитовая фрезерованная", "Панель щитовая ламинированная"}


def uses_untracked_sanding(order: ProductionOrder) -> bool:
    return order.status == ORDER_DRAFT or bool((order.release_settings or {}).get(WITHOUT_SANDING_REPORT))


def sanding_successors(item: Item | None) -> dict[int, PartStage]:
    if item is None or item.type is None or item.type.name not in PANEL_TYPES:
        return {}
    stages = sorted(item.stages, key=lambda stage: stage.sequence_order)
    return {
        stage.id: successor
        for stage, successor in zip(stages, stages[1:])
        if stage.area == "shlifovka_paneley" and stage.name == "Шлифовка"
    }


def _settings(order: ProductionOrder | None) -> dict:
    return ((order.release_settings or {}).get(SETTINGS_KEY) or {}) if order else {}


def skipped_sanding_lines(order: ProductionOrder | None) -> set[int]:
    return set(_settings(order).get("inactive_lines", ()))


def untracked_sanding(
    order: ProductionOrder | None, line: ProductionTaskLine, stage: PartStage
) -> PartStage | None:
    sanding_id = _settings(order).get("job_stages", {}).get(str(line.id))
    from app.services.route_snapshot import frozen_stages

    route = frozen_stages(line)
    if route is not None:
        current = next((operation for operation in route if operation.id == stage.id), None)
        if current is None or not current.part_id or (sanding_id is None and not line.route_snapshot["shield_panel"]):
            return None
        allow_implicit = order and (order.release_settings or {}).get(WITHOUT_SANDING_REPORT)
        return next((
            op for op in route
            if (op.id == sanding_id or (sanding_id is None and allow_implicit))
            and op.area == "shlifovka_paneley" and op.name == "Шлифовка"
            and abs(op.sequence_order - current.sequence_order) == 1
            and (sanding_id is not None or any(successor.sequence_order > op.sequence_order for successor in route))
        ), None)

    part = stage.part
    if not part or not part.item or not part.item.type or part.item.type.name not in PANEL_TYPES:
        return None
    if sanding_id is None and order and (order.release_settings or {}).get(WITHOUT_SANDING_REPORT):
        sanding_id = next((s.id for s in part.stages if s.id in sanding_successors(part.item)
                           and abs(s.sequence_order - stage.sequence_order) == 1), None)
    if sanding_id is None:
        return None
    return next((
        s for s in part.stages
        if s.id == sanding_id and s.area == "shlifovka_paneley"
        and s.name == "Шлифовка" and abs(s.sequence_order - stage.sequence_order) == 1
    ), None)


def sanding_input_stage(order: ProductionOrder | None, line: ProductionTaskLine, stage: PartStage) -> PartStage | None:
    sanding = untracked_sanding(order, line, stage)
    from app.services.route_snapshot import stage_for_line

    current = stage_for_line(line, stage)
    return sanding if sanding and current and sanding.sequence_order < current.sequence_order else None


def redirected_sanding_supply(order: ProductionOrder | None, line: ProductionTaskLine) -> int | None:
    return _settings(order).get("supply_tasks", {}).get(str(line.id))


def resolve_sanding_consumer(line, item_id, rows, settings, sources):
    """Only redirect a complete, unambiguous supply across an explicitly skipped operation."""
    inactive = set(settings.get("inactive_lines", ()))
    outputs = set(settings.get("linked_output_lines", ())) - inactive
    targets = set()
    for source in sources.get(line.id, ()):
        matching = [r for r in rows if source in sources.get(r.id, ()) and any(
            c.get("component_item_id") == item_id and c.get("stage_id") == r.part_stage_id
            for c in (r.component_snapshot or ())
        )]
        old = [r for r in matching if r.task_id == line.task.for_task_id]
        if not old or any(r.id not in inactive for r in old):
            return None
        parts = {r.part_id for r in old}
        candidates = {r.task_id for r in matching if r.id in outputs and r.part_id in parts}
        if len(candidates) != 1:
            return None
        targets.update(candidates)
    return next(iter(targets)) if len(targets) == 1 else None


def sanding_supply_targets(db, orders, lines):
    from collections import defaultdict
    from app.models.dictionaries import Part
    from app.models.production import ProductionTask
    from app.models.production import ProductionTaskLineSource as Source

    pending = [l for l in lines if l.task.for_task_id and l.part_id
               and _settings(orders.get(l.task.production_order_id)).get("inactive_lines")
               and not redirected_sanding_supply(orders.get(l.task.production_order_id), l)]
    if not pending:
        return {}
    task_ids = {l.task.for_task_id for l in pending}
    output_ids = {i for oid in {l.task.production_order_id for l in pending}
                  for i in _settings(orders[oid]).get("linked_output_lines", ())}
    rows = defaultdict(list)
    related = db.query(ProductionTaskLine, ProductionTask.production_order_id).join(
        ProductionTask, ProductionTask.id == ProductionTaskLine.task_id
    ).filter((ProductionTaskLine.task_id.in_(task_ids)) | (ProductionTaskLine.id.in_(output_ids))).all()
    for row, oid in related:
        rows[oid].append(row)
    items = dict(db.query(Part.id, Part.item_id).filter(Part.id.in_({l.part_id for l in pending})).all())
    by_id = {r.id: r for r in pending + [r for r, _ in related]}
    sources = defaultdict(set)
    for lid, oid in db.query(Source.task_line_id, Source.order_line_id).filter(Source.task_line_id.in_(list(by_id))):
        sources[lid].add(oid)
    for lid, row in by_id.items():
        if row.order_line_id and not sources[lid]:
            sources[lid].add(row.order_line_id)
    return {l.id: resolve_sanding_consumer(
        l, items[l.part_id], rows[l.task.production_order_id], _settings(orders[l.task.production_order_id]), sources
    ) for l in pending if items.get(l.part_id)}
