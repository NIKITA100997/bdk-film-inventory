"""Выпуск и расход плёнки Фабрики за период по плёнке и ширине."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.models.cutting_operations import CuttingOperation
from app.models.dictionaries import MaterialSku
from app.models.events import EventType, MaterialEvent
from app.models.production import (
    AUTO_CLOSE_PREVIOUS_NOTE, REPORT_CLOSE, ProductionTask, ProductionTaskLine, ProductionTaskLineReport,
)
from app.services.film_pool import WAREHOUSE_FIFO_NOTE
from app.services.production import calc_default_strip_width, report_film_m
from app.services.production_orders import COMPLETE_NOTE
from app.services.warehouses import area_home_warehouse_id, resolve_warehouse_id
from app.services.width_analogs import equivalent_widths


@dataclass
class FactoryProductionReport:
    good_pieces: float
    defect_pieces: float
    counts_toward_line: bool
    note: str | None
    defect_reason: str | None


@dataclass
class FactoryFilmEntry:
    kind: str
    id: int
    at: datetime
    unit_id: int | None
    task_id: int | None = None
    part_name: str | None = None
    report: FactoryProductionReport | None = None
    good_pieces: float = 0
    defect_pieces: float = 0
    normative_m: float = 0
    used_m: float = 0
    deficit_m: float = 0


@dataclass
class FactoryFilmFact:
    material_id: int
    color_id: int
    thickness_id: int | None
    width_mm: float
    good_pieces: float = 0.0
    defect_pieces: float = 0.0
    normative_m: float = 0.0
    fifo_m: float = 0.0
    manual_m: float = 0.0
    deficit_m: float = 0.0
    entries: list[FactoryFilmEntry] | None = None


def factory_film_fact(
    db: Session, day: date, day_to: date | None = None, *,
    detail_key: tuple[int, int, int | None, float] | None = None,
) -> list[FactoryFilmFact]:
    tz = ZoneInfo("Europe/Moscow")
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine((day_to or day) + timedelta(days=1), time.min, tzinfo=tz)
    baskets: dict[tuple, FactoryFilmFact] = {}
    widths: dict[float, float] = {}

    def basket(material_id: int, color_id: int, thickness_id: int | None, width: float) -> FactoryFilmFact | None:
        if width not in widths:
            widths[width] = min(equivalent_widths(db, width))
        key = (material_id, color_id, thickness_id, widths[width])
        if detail_key is not None and detail_key != key:
            return None
        if key not in baskets:
            baskets[key] = FactoryFilmFact(*key, entries=[] if detail_key is not None else None)
        return baskets[key]

    reports = (
        db.query(ProductionTaskLineReport, ProductionTaskLine)
        .join(ProductionTaskLine, ProductionTaskLine.id == ProductionTaskLineReport.task_line_id)
        .join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id)
        .filter(
            ProductionTask.area == "fabrika",
            ProductionTaskLine.material_id.is_not(None),
            ProductionTaskLine.color_id.is_not(None),
            ProductionTaskLineReport.reported_at >= start,
            ProductionTaskLineReport.reported_at < end,
        )
    )
    if detail_key is not None:
        material_id, color_id, thickness_id, _ = detail_key
        reports = reports.filter(
            ProductionTaskLine.material_id == material_id,
            ProductionTaskLine.color_id == color_id,
            ProductionTaskLine.thickness_id == thickness_id,
        )
    for report, line in reports:
        # Administrative completion updates the task status without recording shop output.
        if report.kind == REPORT_CLOSE or report.note in (COMPLETE_NOTE, AUTO_CLOSE_PREVIOUS_NOTE):
            continue
        width = float(line.strip_width_mm) if line.strip_width_mm is not None else calc_default_strip_width(
            line.part_name, float(line.width_mm)
        )
        row = basket(line.material_id, line.color_id, line.thickness_id, width)
        if row is None:
            continue
        good, defect, length = float(report.good_pieces), float(report.defect_pieces), float(line.length_m)
        normative = (good + defect) * length if report.counts_toward_line else 0.0
        fifo = deficit = 0.0
        if line.part_stage_id is None or (line.film_policy_snapshot or {}).get("mode") in ("fifo", "selected_unit"):
            if "дефицит плёнки:" in (report.note or "").casefold():
                if report.material_unit_id is None:
                    deficit = normative
            elif report.material_unit_id is not None:
                fifo = report_film_m(good, defect, length, report.film_used_m)
        if report.counts_toward_line:
            row.good_pieces += good
            row.defect_pieces += defect
        row.normative_m += normative
        row.deficit_m += deficit
        row.fifo_m += fifo
        if row.entries is not None and (report.counts_toward_line or fifo):
            row.entries.append(FactoryFilmEntry(
                kind="report", id=report.id, at=report.reported_at, unit_id=report.material_unit_id,
                task_id=line.task_id, part_name=line.part_name,
                report=FactoryProductionReport(
                    good_pieces=good, defect_pieces=defect, counts_toward_line=report.counts_toward_line,
                    note=report.note, defect_reason=report.defect_reason,
                ),
                good_pieces=good if report.counts_toward_line else 0,
                defect_pieces=defect if report.counts_toward_line else 0,
                normative_m=normative, used_m=fifo, deficit_m=deficit,
            ))

    warehouse_id = area_home_warehouse_id(db, "fabrika")
    warehouse_by_cell: dict[str, int | None] = {}
    source_cell = func.coalesce(CuttingOperation.donor_location_code_before, MaterialEvent.from_cell)
    cuts = (
        db.query(MaterialEvent.event_id, MaterialEvent.timestamp, MaterialEvent.unit_id,
                 MaterialEvent.area, source_cell,
                 MaterialEvent.width_mm, MaterialEvent.quantity_delta_m,
                 MaterialSku.material_id, MaterialSku.color_id, MaterialSku.thickness_id)
        .join(MaterialSku, MaterialSku.id == MaterialEvent.material_sku_id)
        .outerjoin(CuttingOperation, CuttingOperation.id == MaterialEvent.cutting_operation_id)
        .filter(
            or_(
                MaterialEvent.area == "fabrika",
                and_(MaterialEvent.area.is_(None), source_cell.is_not(None)),
            ),
            MaterialEvent.event_type == EventType.RASKROY,
            MaterialEvent.quantity_delta_m < 0,
            MaterialEvent.timestamp >= start,
            MaterialEvent.timestamp < end,
            # У FIFO с домашнего склада уже есть отчёт, это движение тех же метров.
            or_(MaterialEvent.write_off_note.is_(None), MaterialEvent.write_off_note != WAREHOUSE_FIFO_NOTE),
        )
    )
    if detail_key is not None:
        material_id, color_id, thickness_id, _ = detail_key
        cuts = cuts.filter(
            MaterialSku.material_id == material_id,
            MaterialSku.color_id == color_id,
            MaterialSku.thickness_id == thickness_id,
        )
    for event_id, at, unit_id, area, cell, width, delta, material_id, color_id, thickness_id in cuts:
        if area is None:
            if cell not in warehouse_by_cell:
                warehouse_by_cell[cell] = resolve_warehouse_id(db, cell)
            if warehouse_id is None or warehouse_by_cell[cell] != warehouse_id:
                continue
        row = basket(material_id, color_id, thickness_id, float(width))
        if row is None:
            continue
        used = -float(delta)
        row.manual_m += used
        if row.entries is not None:
            row.entries.append(FactoryFilmEntry(kind="cut", id=event_id, at=at, unit_id=unit_id, used_m=used))

    return sorted(baskets.values(), key=lambda row: (row.material_id, row.color_id, row.thickness_id or 0, row.width_mm))
