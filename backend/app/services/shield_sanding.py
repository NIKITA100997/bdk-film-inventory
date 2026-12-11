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
