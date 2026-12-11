"""Bind a legacy lamination job to explicitly selected stages and input part."""
from app.models.dictionaries import Part, PartStage
from app.models.production import ProductionTaskLineReport
from app.services.route_snapshot import capture_line_route, stage_for_line
from app.services.shield_sanding import SETTINGS_KEY


def configure_legacy_lamination(db, *, order, milling, sanding, lamination, operation):
    """Configure pending rows of one order without changing the item catalog."""
    rows = (milling, sanding, lamination)
    if any(row.task.production_order_id != order.id for row in rows):
        raise ValueError("Строки должны относиться к одному производственному заказу")
    if db.query(ProductionTaskLineReport.id).filter(
        ProductionTaskLineReport.task_line_id.in_([row.id for row in rows])
    ).first():
        raise ValueError("Нельзя менять маршрут строк с отчётами")
    if lamination.part_stage_id is not None or lamination.route_snapshot is not None:
        raise ValueError("У строки ламинации уже зафиксирован маршрут")
    previous = stage_for_line(milling, db.get(PartStage, milling.part_stage_id))
    skipped = stage_for_line(sanding, db.get(PartStage, sanding.part_stage_id))
    input_part = db.get(Part, milling.part_id) if milling.part_id else None
    if (
        previous is None or skipped is None or input_part is None
        or milling.part_id != sanding.part_id or previous.part_id != skipped.part_id
        or skipped.area != "shlifovka_paneley" or skipped.sequence_order != previous.sequence_order + 1
        or operation.part_id != lamination.part_id or operation.area != lamination.task.area
        or operation.part_id == milling.part_id
        or operation.id != min(operation.part.stages, key=lambda stage: stage.sequence_order).id
    ):
        raise ValueError("Выбранные этапы не образуют маршрут заготовки и ламинированной панели")
    from app.services.task_line_sources import source_allocations

    sources = source_allocations(db, list(rows))
    if not all(set(sources.get(lamination.id, {})) & set(sources.get(row.id, {})) for row in rows[:2]):
        raise ValueError("Операции не связаны с одной позицией заказа")
    settings = dict((order.release_settings or {}).get(SETTINGS_KEY) or {})
    settings["inactive_lines"] = sorted({*settings.get("inactive_lines", ()), sanding.id})
    settings["job_stages"] = {**settings.get("job_stages", {}), str(milling.id): skipped.id}
    settings["linked_output_lines"] = sorted({*settings.get("linked_output_lines", ()), lamination.id})
    order.release_settings = {**(order.release_settings or {}), SETTINGS_KEY: settings}
    lamination.part_stage_id = operation.id
    lamination.component_snapshot = [{
        "component_item_id": input_part.item_id, "qty_per_unit": 1,
        "alt_group": None, "from_defect": False, "stage_id": operation.id,
    }]
    capture_line_route(db.connection(), lamination)
    db.flush()



def links_lamination_output(order, line):
    settings = ((order.release_settings or {}).get(SETTINGS_KEY) or {}) if order else {}
    return line.id in settings.get("linked_output_lines", ())
