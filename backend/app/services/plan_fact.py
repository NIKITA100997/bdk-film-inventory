"""Агрегация факта расхода плёнки по журналу событий (по образцу
splitting.py — чистые функции без побочных эффектов)."""

from __future__ import annotations

from sqlalchemy import func, or_
from sqlalchemy.orm import Session


def fetch_issued_length_by_task_line(db: Session, task_line_ids: list[int]) -> dict[int, float]:
    """Сколько метров плёнки реально выдано под каждую строку задания
    (раздел "Выдано по заданиям" на экране "Выдача участку") — сумма
    Выдача_участку событий журнала, один запрос на все строки задания, не
    N+1. Возврат/списание сюда не подмешиваются — это отдельный вопрос
    "сколько осталось", не "сколько выдавалось"."""
    if not task_line_ids:
        return {}

    from app.models.events import EventType, MaterialEvent

    rows = (
        db.query(MaterialEvent.production_task_line_id, func.sum(func.abs(MaterialEvent.quantity_delta_m)))
        .filter(
            MaterialEvent.production_task_line_id.in_(task_line_ids),
            MaterialEvent.event_type == EventType.VYDACHA_UCHASTKU,
        )
        .group_by(MaterialEvent.production_task_line_id)
        .all()
    )
    return {task_line_id: float(total) for task_line_id, total in rows}


def fetch_event_totals_by_unit(db: Session, unit_ids: list[int], event_type) -> dict[int, float]:
    """Σ|quantity_delta_m| по каждой единице для одного типа события —
    раздел про ревизию путей плёнки: переиспользуется для "сколько
    всего выдавалось"/"сколько всего списано" по конкретному рулону, а
    не по всей строке задания (та функция — fetch_issued_length_by_task_line
    выше — суммирует по СТРОКЕ, эта — по ЕДИНИЦЕ; рулон может пережить
    несколько выдач/строк за свою жизнь)."""
    if not unit_ids:
        return {}
    from app.models.events import MaterialEvent

    rows = (
        db.query(MaterialEvent.unit_id, func.sum(func.abs(MaterialEvent.quantity_delta_m)))
        .filter(MaterialEvent.unit_id.in_(unit_ids), MaterialEvent.event_type == event_type)
        .group_by(MaterialEvent.unit_id)
        .all()
    )
    return {unit_id: float(total) for unit_id, total in rows}


def fetch_consumed_length_by_unit(db: Session, unit_ids: list[int]) -> dict[int, float]:
    """Расход по отчётам (Σ(good+defect)×length_m строки, группировка по
    material_unit_id) — батч-версия _unit_consumed_length_m
    (api/production.py) для отчётов по многим рулонам разом, не по
    одному за раз. Та же арифметика (compute_unit_consumed_length_m),
    просто без похода в БД на каждый unit_id."""
    if not unit_ids:
        return {}
    from app.models.production import ProductionTaskLine, ProductionTaskLineReport
    from app.services.production import compute_unit_consumed_length_m

    rows = (
        db.query(
            ProductionTaskLineReport.material_unit_id,
            ProductionTaskLineReport.good_pieces,
            ProductionTaskLineReport.defect_pieces,
            ProductionTaskLine.length_m,
            ProductionTaskLineReport.film_used_m,
        )
        .join(ProductionTaskLine, ProductionTaskLineReport.task_line_id == ProductionTaskLine.id)
        .filter(ProductionTaskLineReport.material_unit_id.in_(unit_ids))
        .all()
    )
    by_unit: dict[int, list[tuple]] = {}
    for unit_id, good, defect, length_m, used in rows:
        by_unit.setdefault(unit_id, []).append(
            (float(good or 0), float(defect or 0), float(length_m), None if used is None else float(used))
        )
    return {uid: compute_unit_consumed_length_m(reps) for uid, reps in by_unit.items()}


def fetch_consumed_length_by_unit_since_issue(db: Session, unit_ids: list[int]) -> dict[int, float]:
    """Расход плёнки по отчётам текущей выдачи."""
    return _sum_cycle_reports(film_report_rows_since_issue(db, unit_ids))


def film_report_rows_since_issue(db: Session, unit_ids: list[int]):
    if not unit_ids:
        return []

    from app.models.events import EventType, MaterialEvent
    from app.models.production import ProductionTaskLine, ProductionTaskLineReport

    last_issued = (
        db.query(
            MaterialEvent.unit_id.label("unit_id"),
            func.max(MaterialEvent.timestamp).label("issued_at"),
        )
        .filter(
            MaterialEvent.unit_id.in_(unit_ids),
            MaterialEvent.event_type == EventType.VYDACHA_UCHASTKU,
        )
        .group_by(MaterialEvent.unit_id)
        .subquery()
    )
    return (
        db.query(
            ProductionTaskLineReport.material_unit_id,
            ProductionTaskLineReport.good_pieces,
            ProductionTaskLineReport.defect_pieces,
            ProductionTaskLine.length_m,
            ProductionTaskLineReport.film_used_m,
        )
        .join(ProductionTaskLine, ProductionTaskLineReport.task_line_id == ProductionTaskLine.id)
        .outerjoin(last_issued, last_issued.c.unit_id == ProductionTaskLineReport.material_unit_id)
        .filter(
            ProductionTaskLineReport.material_unit_id.in_(unit_ids),
            or_(
                last_issued.c.issued_at.is_(None),
                ProductionTaskLineReport.reported_at >= last_issued.c.issued_at,
            ),
        )
        .all()
    )


def _sum_cycle_reports(rows) -> dict[int, float]:
    from app.services.production import compute_unit_consumed_length_m

    by_unit: dict[int, list[tuple]] = {}
    for unit_id, good, defect, length_m, used in rows:
        by_unit.setdefault(unit_id, []).append(
            (float(good or 0), float(defect or 0), float(length_m), None if used is None else float(used))
        )
    return {uid: compute_unit_consumed_length_m(reps) for uid, reps in by_unit.items()}

def film_remaining_by_unit(db: Session, units, *, report_rows=None) -> dict[int, float]:
    """У складского остатка метраж уже проведён. У выдачи вычитаем отчёты текущего цикла."""
    from app.models.units import UnitStatus

    issued_ids = {unit.id for unit in units if unit.status == UnitStatus.VYDAN_UCHASTKU}
    used = (
        _sum_cycle_reports(report_rows) if report_rows is not None
        else fetch_consumed_length_by_unit_since_issue(db, list(issued_ids))
    )
    return {
        unit.id: 0.0 if unit.status == UnitStatus.SPISAN else round(max(
            0.0, float(unit.length_m) - (used.get(unit.id, 0.0) if unit.id in issued_ids else 0.0)
        ), 2)
        for unit in units
    }
