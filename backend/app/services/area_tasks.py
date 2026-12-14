"""П/ф-сторона отчёта по строке-операции задания (этап 3 единой модели —
задание на любой участок; раньше — отдельные «Задания участкам»).

Отчёт по строке, привязанной к этапу детали п/ф, двигает партии этой детали
на участке задания:
  • первый этап детали — работа рождает партию: хорошие штуки минтятся на
    этом этапе и сразу переводятся на следующий (если он есть);
  • средний этап — хорошие штуки партий, лежащих на этом этапе и участке,
    переводятся дальше по FIFO (от самой старой по дате изготовления);
  • брак на среднем этапе списывается с тех же партий; на первом этапе брак
    только считается — такие штуки в учёт п/ф ещё не попадали.
Последний (не первый) этап детали в задание участку не берётся — там деталь
уже готова и расходуется заданием следующего передела.

Кандидаты ищутся строго по этапу, не только по участку: у детали коробки
Склейка МДФ и Фрезеровка стоят на одном участке подряд, и без условия по
этапу брак мог бы списаться с только что переведённой дальше партии."""

from datetime import datetime

from sqlalchemy.orm import Session

from app.models.dictionaries import PartStage
from app.models.part_units import PartUnit, PartUnitStatus
from app.services.route_snapshot import RouteStage
from app.services.part_units import (
    advance_part_unit,
    mint_part_unit,
    reported_good_pieces_by_unit,
    write_off_part_unit,
)


def _ordered_stages(stage: PartStage) -> list[PartStage]:
    return sorted(stage.part.stages, key=lambda s: s.sequence_order)


def validate_line_stage(db: Session, *, task_area: str, part_stage_id: int) -> PartStage:
    stage = db.get(PartStage, part_stage_id)
    if stage is None:
        raise ValueError("Этап детали не найден")
    if stage.part is None:
        raise ValueError(f"«{stage.name}» — операция изделия, а не детали п/ф: она попадёт в задание из заказа на производство")
    if stage.area != task_area:
        raise ValueError(f"Этап «{stage.name}» детали «{stage.part.name}» выполняется на другом участке")
    stages = _ordered_stages(stage)
    if len(stages) > 1 and stage.id == stages[-1].id:
        raise ValueError(
            f"«{stage.name}» — последний этап детали «{stage.part.name}»: там она уже готова, "
            "в задание участку берутся этапы, на которых деталь делается"
        )
    return stage


def _units_at_stage(db: Session, stage: PartStage, area: str, route_stage: RouteStage | None, *, lock: bool = False) -> list[tuple[PartUnit, float]]:
    # Операция на другой площадке, чем у этапа по маршруту (ламинация панелей
    # крупной партией — окутка на Фабрике вместо прессов): партии этапа
    # лежат на участке этапа — их и берём, физически их туда и везут.
    areas = {area, route_stage.area if route_stage else stage.area} - {None}
    query = (
        db.query(PartUnit)
        .filter(
            PartUnit.part_id == stage.part_id,
            PartUnit.stage_id == stage.id,
            PartUnit.area.in_(areas),
            PartUnit.status == PartUnitStatus.VYDAN_UCHASTKU,
        )
    )
    if lock:
        from app.services.part_units import lock_part_lots

        db.flush()
        candidates = lock_part_lots(query)
    else:
        candidates = query.order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc()).all()
    reported = reported_good_pieces_by_unit(db, [c.id for c in candidates])
    return [(c, float(c.quantity_pieces) - reported.get(c.id, 0.0)) for c in candidates]


def _take_fifo(db: Session, stage: PartStage, area: str, quantity: float, what: str, route_stage: RouteStage | None) -> list[tuple[PartUnit, float]]:
    units = _units_at_stage(db, stage, area, route_stage, lock=True)
    return plan_stage_inputs(units, stage, quantity, what)


def plan_stage_inputs(units, stage: PartStage, quantity: float, what: str):
    units = [(unit, free) for unit, free in units if free > 0]
    available = sum(free for _, free in units)
    if available + 1e-9 < quantity:
        raise ValueError(
            f"Не хватает партий «{stage.part.name}» на этапе «{stage.name}» для {what}: "
            f"на участке {available:g} шт, нужно {quantity:g} шт"
        )
    taken: list[tuple[PartUnit, float]] = []
    remaining = quantity
    for unit, free in units:
        if remaining <= 0:
            break
        take = min(remaining, free)
        taken.append((unit, take))
        remaining -= take
    return taken


def apply_report_to_part_units(
    db: Session,
    *,
    stage: PartStage,
    area: str,
    good_pieces: float,
    defect_pieces: float,
    defect_reason: str | None,
    note: str | None,
    user_id: int,
    occurred_at: datetime,
    starts_part_after_blank: bool = False,
    skip_stage_id: int | None = None,
    route: list[RouteStage] | None = None,
    task_line_id: int | None = None,
    source_lots: list[tuple[PartUnit, float]] | None = None,
) -> None:
    """Одна транзакция вызывающего кода; сессия с autoflush=False, поэтому
    flush после каждой фазы — иначе брак не увидел бы, что хорошие уже ушли."""
    stages = route if route is not None else _ordered_stages(stage)
    idx = next(i for i, s in enumerate(stages) if s.id == stage.id)
    route_stage = stages[idx] if route is not None else None
    is_first = idx == 0 or starts_part_after_blank
    has_next = idx + 1 < len(stages)

    if good_pieces > 0:
        if is_first:
            lots = source_lots if source_lots is not None else [(None, good_pieces)]
            if abs(sum(qty for _, qty in lots) - good_pieces) > 1e-8:
                raise ValueError("Количество исходных партий не совпадает с выпуском")
            for source, quantity in lots:
                unit = mint_part_unit(
                    db, part=stage.part, quantity_pieces=quantity, user_id=user_id,
                    stage_id=stage.id, manufactured_at=occurred_at.date(), note=note, route=route,
                    production_task_line_id=task_line_id, source_unit=source,
                )
                db.flush()
                if has_next:
                    advance_part_unit(db, unit=unit, quantity_pieces=quantity, user_id=user_id, occurred_at=occurred_at, skip_stage_id=skip_stage_id, route=route, task_line_id=task_line_id)
        else:
            for unit, take in _take_fifo(db, stage, area, good_pieces, "хороших", route_stage):
                advance_part_unit(db, unit=unit, quantity_pieces=take, user_id=user_id, occurred_at=occurred_at, skip_stage_id=skip_stage_id, route=route, task_line_id=task_line_id)
        db.flush()

    if defect_pieces > 0 and not is_first:
        for unit, take in _take_fifo(db, stage, area, defect_pieces, "брака", route_stage):
            write_off_part_unit(
                db, unit=unit, quantity_pieces=take, reason=defect_reason, user_id=user_id,
                note=note, occurred_at=occurred_at, task_line_id=task_line_id,
            )
        db.flush()
