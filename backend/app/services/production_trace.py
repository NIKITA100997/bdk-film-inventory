"""Собирает и читает связи между отчётом и первичными движениями."""
from collections import defaultdict
from contextlib import contextmanager

from app.models.events import MaterialEvent
from app.models.finished_goods import FgMove
from app.models.items import MaterialMove
from app.models.part_units import PartUnit, PartUnitEvent
from app.models.production_trace import ProductionReportContext, ProductionReportMovement
from app.models.units import MaterialUnit

_CAPTURE = "production_report_movements"


@contextmanager
def collect_movements(db):
    if _CAPTURE in db.info:
        raise RuntimeError("Вложенный сбор движений производственного отчёта")
    buffer = []
    db.info[_CAPTURE] = buffer
    try:
        yield buffer
    finally:
        db.info.pop(_CAPTURE, None)


def capture_movement(db, event):
    buffer = db.info.get(_CAPTURE)
    if buffer is not None:
        buffer.append(event)


def attach_movements(db, reports, movements):
    if not reports:
        return
    from app.models.production import DefectReplacement, DefectReplacementStep, ProductionTaskLineSource
    from app.services.defect_replacements import replacement_context

    db.flush()
    line = reports[0].task_line
    order_id = replacement_context(db, line)
    source_ids = {source for (source,) in db.query(ProductionTaskLineSource.order_line_id).filter_by(task_line_id=line.id)}
    case = db.query(DefectReplacement.order_line_id).join(
        DefectReplacementStep, DefectReplacementStep.replacement_id == DefectReplacement.id,
    ).filter(DefectReplacementStep.line_id == line.id).scalar() if line.task.production_order_id is None else None
    if case is not None:
        source_ids.add(case)
    if line.order_line_id is not None:
        source_ids.add(line.order_line_id)
    db.add_all(ProductionReportContext(
        report_id=report.id, task_id=line.task_id, task_line_id=line.id, operation_id=line.part_stage_id,
        area=line.task.area, order_id=order_id, order_line_id=line.order_line_id, order_line_ids=sorted(source_ids),
    ) for report in reports)
    by_unit = defaultdict(list)
    for report in reports:
        if report.material_unit_id is not None:
            by_unit[report.material_unit_id].append(report)
    for event in movements:
        if isinstance(event, MaterialEvent):
            field = "film_event_id"
            related = by_unit.get(event.unit_id) or reports
        elif isinstance(event, PartUnitEvent):
            field = "part_event_id"
            related = reports
        else:
            field = "material_move_id"
            related = reports
        db.add_all(ProductionReportMovement(report_id=r.id, **{field: event.event_id if isinstance(event, MaterialEvent) else event.id}) for r in related)


def _part_entry(event, *, from_report):
    return {
        "id": event.id, "kind": event.event_type.value, "occurred_at": event.occurred_at,
        "quantity": event.quantity_delta, "moved_pieces": event.moved_pieces, "source_unit_id": event.source_part_unit_id,
        "result_unit_id": event.related_part_unit_id or event.part_unit_id,
        "event_unit_id": event.part_unit_id,
        "from_area": event.from_area, "to_area": event.to_area, "area": event.area,
        "from_stage_id": event.from_stage_id, "to_stage_id": event.to_stage_id,
        "from_cell": event.from_cell, "to_cell": event.to_cell, "task_line_id": event.production_task_line_id,
        "from_report": from_report,
    }


def report_trace(db, report):
    from app.services.defect_replacements import replacement_context
    from app.models.areas import Area
    from app.models.sites import Site

    from app.models.production_orders import ProductionOrder
    from app.models.production import DefectReplacementStep
    from app.services.route_dependencies import route_links

    line = report.task_line
    context = db.get(ProductionReportContext, report.id)
    order_id = context.order_id if context else replacement_context(db, line)
    area_code = context.area if context else line.task.area
    links = db.query(ProductionReportMovement).filter_by(report_id=report.id).all()
    part_ids = {link.part_event_id for link in links if link.part_event_id}
    film_ids = {link.film_event_id for link in links if link.film_event_id}
    mat_ids = {link.material_move_id for link in links if link.material_move_id}
    parts = db.query(PartUnitEvent).filter(PartUnitEvent.id.in_(part_ids)).all() if part_ids else []
    film = db.query(MaterialEvent, MaterialUnit.parent_id).join(MaterialUnit, MaterialUnit.id == MaterialEvent.unit_id).filter(
        MaterialEvent.event_id.in_(film_ids),
    ).order_by(MaterialEvent.event_id).all() if film_ids else []
    materials = db.query(MaterialMove).filter(MaterialMove.id.in_(mat_ids)).order_by(MaterialMove.id).all() if mat_ids else []
    # У материалов без партий есть движение по номенклатуре, у готовых
    # изделий — движение по строке заказа и площадке. Партию не выдумываем.
    fg = db.query(FgMove).filter(FgMove.report_id == report.id).order_by(FgMove.id).all()
    stock_scope = {(move.item_id, move.order_line_id) for move in fg}
    later_fg = []
    for item_id, order_line_id in stock_scope:
        later_fg.extend(db.query(FgMove).filter(
            FgMove.item_id == item_id, FgMove.order_line_id == order_line_id,
            FgMove.occurred_at >= min(move.occurred_at for move in fg),
            FgMove.kind != "receipt",
        ).order_by(FgMove.id).limit(100).all())
    unit_ids = {
        uid for event in parts
        for uid in (event.part_unit_id, event.source_part_unit_id, event.related_part_unit_id) if uid is not None
    }
    ancestor_ids = set(unit_ids)
    frontier = unit_ids
    while frontier:
        parents = {parent for (parent,) in db.query(PartUnit.parent_id).filter(
            PartUnit.id.in_(frontier), PartUnit.parent_id.isnot(None),
        )}
        frontier = parents - ancestor_ids
        ancestor_ids.update(frontier)
    # История партии включает перемещения, совершённые без отчёта. Такие
    # события показаны отдельно от проведённых именно этим отчётом.
    from app.models.production import ProductionTaskLineReport
    from app.models.part_units import PartEventType
    from app.models.events import EventType
    context_kinds = (
        PartEventType.VYDACHA_UCHASTKU, PartEventType.VOZVRAT, PartEventType.PEREKHOD_ETAPA, PartEventType.RAZMESHCHENIE,
    )
    history = db.query(PartUnitEvent).filter(
        PartUnitEvent.part_unit_id.in_(ancestor_ids), PartUnitEvent.id.notin_(part_ids),
        PartUnitEvent.event_type.in_(context_kinds),
    ).order_by(PartUnitEvent.occurred_at.desc(), PartUnitEvent.id.desc()).limit(100).all() if ancestor_ids else []
    related_ids = [
        report_id for (report_id,) in db.query(ProductionReportMovement.report_id).join(
            PartUnitEvent, PartUnitEvent.id == ProductionReportMovement.part_event_id,
        ).join(ProductionTaskLineReport, ProductionTaskLineReport.id == ProductionReportMovement.report_id).filter(
            PartUnitEvent.part_unit_id.in_(ancestor_ids),
            ProductionTaskLineReport.id < report.id,
        ).distinct().order_by(ProductionReportMovement.report_id.desc()).limit(25)
    ] if ancestor_ids else []
    order = db.get(ProductionOrder, order_id) if order_id else None
    route = route_links(db, [order], {line.id}).get(line.id) if order is not None else None
    predecessor_ids = {dep.line_id for dep in route.previous} if route else set()
    if not predecessor_ids:
        step = db.get(DefectReplacementStep, line.id)
        if step and step.previous_line_id:
            predecessor_ids.add(step.previous_line_id)
    route_report_ids = [
        rid for (rid,) in db.query(ProductionTaskLineReport.id).filter(
            ProductionTaskLineReport.task_line_id.in_(predecessor_ids),
            ProductionTaskLineReport.id < report.id, ProductionTaskLineReport.id.notin_(related_ids),
            ProductionTaskLineReport.counts_toward_line.is_(True),
        ).order_by(ProductionTaskLineReport.id.desc()).limit(25)
    ] if predecessor_ids else []
    film_units = {e.unit_id for e, _ in film}
    if report.material_unit_id:
        film_units.add(report.material_unit_id)
    film_history = db.query(MaterialEvent).filter(
        MaterialEvent.unit_id.in_(film_units), MaterialEvent.event_id.notin_(film_ids),
        MaterialEvent.event_type.in_([EventType.VYDACHA_UCHASTKU, EventType.VOZVRAT,
                                    EventType.PEREMESHCHENIE_NACHATO, EventType.PEREMESHCHENIE_PRINYATO]),
    ).order_by(MaterialEvent.timestamp.desc(), MaterialEvent.event_id.desc()).limit(100).all() if film_units else []
    area_codes = {area_code} | {
        area for event in [*parts, *history]
        for area in (event.area, event.from_area, event.to_area) if area
    }
    area_names = dict(db.query(Area.code, Area.name).filter(Area.code.in_(area_codes)).all())
    site_ids = {move.site_id for move in [*fg, *later_fg] if move.site_id is not None}
    site_names = dict(db.query(Site.id, Site.name).filter(Site.id.in_(site_ids)).all()) if site_ids else {}
    return {
        "area_names": area_names, "site_names": site_names,
        "film_report_unit_id": report.material_unit_id,
        "film_report_used_m": report.film_used_m,
        "film_history": [
            {"id": e.event_id, "unit_id": e.unit_id, "kind": e.event_type.value, "quantity_m": e.quantity_delta_m,
             "from_cell": e.from_cell, "to_cell": e.to_cell, "area": e.area, "occurred_at": e.timestamp, "to_length": e.to_length}
            for e in reversed(film_history)
        ],
        "related_report_ids": related_ids, "route_report_ids": route_report_ids,
        "report_id": report.id, "task_id": line.task_id, "task_line_id": line.id,
        "order_id": order_id, "order_line_id": context.order_line_id if context else line.order_line_id,
        "order_line_ids": context.order_line_ids if context else [],
        "area": area_code, "operation_id": context.operation_id if context else line.part_stage_id,
        "part_movements": [_part_entry(e, from_report=True) for e in sorted(parts, key=lambda e: e.id)],
        "part_history": [_part_entry(e, from_report=False) for e in reversed(history)],
        "film_movements": [
            {"id": e.event_id, "unit_id": e.unit_id, "parent_unit_id": parent_id, "kind": e.event_type.value,
             "quantity_m": e.quantity_delta_m, "area": e.area, "occurred_at": e.timestamp,
             "from_cell": e.from_cell, "to_cell": e.to_cell}
            for e, parent_id in film
        ],
        "material_movements": [
            {"id": m.id, "item_id": m.item_id, "kind": m.kind, "quantity": m.qty, "occurred_at": m.occurred_at}
            for m in materials
        ],
        "finished_goods": [
            {"id": m.id, "item_id": m.item_id, "kind": m.kind, "quantity": m.qty, "site_id": m.site_id,
             "order_line_id": m.order_line_id, "shipment_id": m.shipment_id,
             "transfer_key": m.transfer_key, "occurred_at": m.occurred_at, "from_report": m.report_id == report.id}
            for m in [*fg, *later_fg]
        ],
    }
