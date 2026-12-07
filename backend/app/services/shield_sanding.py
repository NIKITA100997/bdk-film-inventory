"""Untracked sanding in a launched order, with explicit links to its job rows."""

from app.models.dictionaries import PartStage
from app.models.production_orders import ProductionOrder
from app.models.production import ProductionTaskLine

SETTINGS_KEY = "untracked_sanding"
PANEL_TYPES = {"Панель щитовая фрезерованная", "Панель щитовая ламинированная"}


def _settings(order: ProductionOrder | None) -> dict:
    return ((order.release_settings or {}).get(SETTINGS_KEY) or {}) if order else {}


def skipped_sanding_lines(order: ProductionOrder | None) -> set[int]:
    return set(_settings(order).get("inactive_lines", ()))


def untracked_sanding(
    order: ProductionOrder | None, line: ProductionTaskLine, stage: PartStage
) -> PartStage | None:
    sanding_id = _settings(order).get("job_stages", {}).get(str(line.id))
    part = stage.part
    if not sanding_id or not part or not part.item or not part.item.type or part.item.type.name not in PANEL_TYPES:
        return None
    return next((
        s for s in part.stages
        if s.id == sanding_id and s.area == "shlifovka_paneley"
        and s.name == "Шлифовка" and abs(s.sequence_order - stage.sequence_order) == 1
    ), None)


def sanding_input_stage(order: ProductionOrder | None, line: ProductionTaskLine, stage: PartStage) -> PartStage | None:
    sanding = untracked_sanding(order, line, stage)
    return sanding if sanding and sanding.sequence_order < stage.sequence_order else None


def redirected_sanding_supply(order: ProductionOrder | None, line: ProductionTaskLine) -> int | None:
    return _settings(order).get("supply_tasks", {}).get(str(line.id))
