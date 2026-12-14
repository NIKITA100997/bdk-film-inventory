"""Подтверждение и закрытие предшественников производственного отчёта."""

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.dictionaries import PartStage
from app.models.production import (
    AUTO_CLOSE_PREVIOUS_NOTE,
    ProductionTask,
    ProductionTaskLine,
    ProductionTaskLineReport,
    ProductionTaskLineSource,
)
from app.models.users import User
from app.schemas.production import ProductionTaskLineReportCreate
from app.services.route_snapshot import operation_site, stage_for_line
from app.models.production_orders import ProductionOrder


def _line_op_seq(db: Session, line: ProductionTaskLine, area: str | None) -> int:
    if line.part_stage_id:
        stage = stage_for_line(line, db.get(PartStage, line.part_stage_id))
        if stage is not None:
            return int(stage.sequence_order or 0)
    from app.services.operation_sequence import area_operation_sequence

    return area_operation_sequence(area or "", line.part_name)


def close_previous_stages(
    db: Session, line_id: int, good_pieces: float, user: User
) -> None:
    """Дозакрывает предыдущие незакрытые этапы той же исходной строки заказа."""
    line = db.get(ProductionTaskLine, line_id)
    if not line or good_pieces <= 0:
        return
    from app.services.defect_replacements import check_capacity, replacement_credits

    gaps = previous_stage_gaps(db, line, good_pieces)
    credits = replacement_credits(db, {previous.id for previous, _ in gaps})
    for prev_line, missing in gaps:
        reported_good = float(
            db.query(func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0.0))
            .filter(
                ProductionTaskLineReport.task_line_id == prev_line.id,
                ProductionTaskLineReport.counts_toward_line.is_(True),
            )
            .scalar()
            or 0.0
        )
        target_qty = float(prev_line.quantity_pieces or 0.0)
        if missing > 0:
            check_capacity(db, prev_line, missing, synthetic=True)

            db.add(
                ProductionTaskLineReport(
                    task_line_id=prev_line.id,
                    good_pieces=missing,
                    defect_pieces=0.0,
                    reported_by=user.id,
                    counts_toward_line=True,
                    note=AUTO_CLOSE_PREVIOUS_NOTE,
                )
            )
            if reported_good + missing + sum(credits.get(prev_line.id, {}).values()) >= target_qty:
                prev_line.is_closed = True


def _shared_part_pool_gaps(db, chains, line, source_ids, requested) -> list[tuple[ProductionTaskLine, float]] | None:
    """A single routed component feeds its immediate successors before shield assembly."""
    from app.services.defect_replacements import line_totals, pending_origins_for_line, replacement_credits
    from app.services.planning import route_predecessors

    if line.part_id is None or chains.task_of[line.id].area == "skleyka_shchitov":
        return None
    graphs = [route_predecessors(chains, source_id) for source_id in source_ids]
    direct = set().union(*(graph.get(line.id, set()) for graph in graphs))
    if len(direct) != 1:
        return None
    previous_id = next(iter(direct))
    rows = {row.id: row for row in chains.lines}
    previous = rows[previous_id]
    if previous.part_id is None:
        return None
    if previous_id in pending_origins_for_line(db, line.id):
        return []  # Replacement holds control availability separately.
    # Find every sibling using this physical pool, including siblings on other invoices.
    successors = {
        candidate for key in {key[0] for key in chains.chains}
        for candidate, predecessors in route_predecessors(chains, key).items()
        if previous_id in predecessors
    }
    totals = line_totals(db, {previous_id, *successors})
    produced = totals.get(previous_id, (0, 0))[0]
    produced += sum(replacement_credits(db, {previous_id}).get(previous_id, {}).values())
    consumed = sum(sum(totals.get(candidate, (0, 0))) for candidate in successors)
    missing = _pool_shortfall(requested, produced, consumed)
    if (previous.is_closed or previous.production_closed) or missing <= 0:
        return []
    remaining = max(0.0, float(previous.quantity_pieces) - produced)
    return [(previous, min(remaining, missing))] if remaining > 0 else []


def _pool_shortfall(requested: float, produced: float, consumed: float) -> float:
    from math import ceil

    return float(max(0, ceil(requested - (produced - consumed) - 1e-9)))


def previous_stage_gaps(
    db: Session, line: ProductionTaskLine, good_pieces: float, *, chains_by_order=None,
) -> list[tuple[ProductionTaskLine, float]]:
    """Возвращает незакрытые количества предшествующих строк.

    Источники ищутся и по прямой ссылке, и по долям агрегированной строки
    задания участка (`ProductionTaskLineSource`).
    """
    if good_pieces <= 0:
        return []
    task = db.get(ProductionTask, line.task_id)
    if task is None:
        return []
    current_seq = _line_op_seq(db, line, task.area)
    if current_seq <= 0:
        return []

    current_sources = {
        int(order_line_id): float(quantity or 0)
        for order_line_id, quantity in db.query(
            ProductionTaskLineSource.order_line_id,
            ProductionTaskLineSource.quantity_pieces,
        )
        .filter(ProductionTaskLineSource.task_line_id == line.id)
        .all()
    }
    if not current_sources and line.order_line_id:
        current_sources[int(line.order_line_id)] = float(line.quantity_pieces or 0)
    order_line_ids = set(current_sources)
    if not order_line_ids:
        return []

    from app.services.shield_sanding import skipped_sanding_lines

    skipped = skipped_sanding_lines(db.get(ProductionOrder, task.production_order_id)) if task.production_order_id else set()
    routed_sources = None
    if task.production_order_id and line.part_stage_id:
        from app.services.planning import order_chains, previous_order_line_sources

        order = db.get(ProductionOrder, task.production_order_id)
        if order is not None:
            if chains_by_order is None:
                chains = order_chains(db, order)
            else:
                if order.id not in chains_by_order:
                    chains_by_order[order.id] = order_chains(db, order)
                chains = chains_by_order[order.id]
            if line.id in chains.stage_of:
                pooled = _shared_part_pool_gaps(db, chains, line, order_line_ids, good_pieces)
                if pooled is not None:
                    return pooled
            routed_sources = previous_order_line_sources(chains, line.id, order_line_ids)
            if not routed_sources:
                return []


    source_line_ids = db.query(ProductionTaskLineSource.task_line_id).filter(
        ProductionTaskLineSource.order_line_id.in_(order_line_ids)
    )
    prev_lines = (
        db.query(ProductionTaskLine)
        .filter(
            ProductionTaskLine.id != line.id,
            ProductionTaskLine.is_closed.is_(False),
            ProductionTaskLine.production_closed.is_(False),
            or_(
                ProductionTaskLine.order_line_id.in_(order_line_ids),
                ProductionTaskLine.id.in_(source_line_ids),
            ),
        )
        .all()
    )
    from app.services.defect_replacements import pending_origins_for_line, replacement_credits

    pending_origins = pending_origins_for_line(db, line.id)
    credits = replacement_credits(db, {previous.id for previous in prev_lines})
    out: list[tuple[ProductionTaskLine, float]] = []
    from app.services.task_line_sources import allocate_source_quantities

    # Источники объединённой строки хранятся с долями, а отчёт закрывает целые детали.
    requested_by_source = allocate_source_quantities(good_pieces, current_sources, precision=0)
    if not requested_by_source:
        return []

    for prev_line in prev_lines:
        if prev_line.id in skipped:
            continue
        prev_task = db.get(ProductionTask, prev_line.task_id)
        prev_seq = _line_op_seq(db, prev_line, prev_task.area if prev_task else None)
        if routed_sources is not None:
            if prev_line.id not in routed_sources:
                continue
        elif prev_seq <= 0 or prev_seq >= current_seq:
            continue
        prev_sources = {
            int(order_line_id): float(quantity or 0)
            for order_line_id, quantity in db.query(
                ProductionTaskLineSource.order_line_id,
                ProductionTaskLineSource.quantity_pieces,
            )
            .filter(ProductionTaskLineSource.task_line_id == prev_line.id)
            .all()
        }
        if not prev_sources and prev_line.order_line_id:
            prev_sources[int(prev_line.order_line_id)] = float(prev_line.quantity_pieces or 0)
        shared_sources = order_line_ids.intersection(prev_sources)
        if routed_sources is not None:
            shared_sources.intersection_update(routed_sources[prev_line.id])
        # Это количество уже удерживается до выпуска замены. Для доступных
        # деталей не нужно синтетически закрывать исходный отчёт.
        shared_sources.difference_update(pending_origins.get(prev_line.id, ()))
        if not shared_sources:
            continue
        reported_good = float(
            db.query(func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0.0))
            .filter(
                ProductionTaskLineReport.task_line_id == prev_line.id,
                ProductionTaskLineReport.counts_toward_line.is_(True),
            )
            .scalar()
            or 0.0
        )
        remaining = max(0.0, float(prev_line.quantity_pieces or 0) - reported_good)
        missing_by_source = allocate_source_quantities(remaining, prev_sources, precision=0)
        missing = sum(
            min(
                requested_by_source.get(source_id, 0),
                max(0, missing_by_source.get(source_id, 0) - credits.get(prev_line.id, {}).get(source_id, 0)),
            )
            for source_id in shared_sources
        )
        if missing > 1e-9:
            out.append((prev_line, missing))
    return out


def check_previous_stage_confirmation(
    db: Session, line_id: int, payloads: list[ProductionTaskLineReportCreate]
) -> None:
    """Ask before a later-stage report fills unfinished earlier stages."""
    if any(payload.close_previous_stages for payload in payloads):
        return
    line = db.get(ProductionTaskLine, line_id)
    if line is None:
        return
    good = sum(
        float(payload.good_pieces or 0)
        for payload in payloads
        if payload.counts_toward_line and payload.kind is None
    )
    if good <= 0:
        return
    gaps = previous_stage_gaps(db, line, good)
    raise_previous_stage_confirmation({previous.id: (previous, missing) for previous, missing in gaps})


def task_previous_stage_gaps(db: Session, lines: list[ProductionTaskLine]) -> dict[int, tuple[ProductionTaskLine, float]]:
    gaps: dict[int, tuple[ProductionTaskLine, float]] = {}
    for line in lines:
        for previous, missing in previous_stage_gaps(db, line, float(line.quantity_pieces or 0)):
            old = gaps.get(previous.id)
            gaps[previous.id] = (previous, max(old[1] if old else 0.0, missing))
    return gaps


def raise_previous_stage_confirmation(gaps: dict[int, tuple[ProductionTaskLine, float]]) -> None:
    if not gaps:
        return
    names = set()
    for line, _ in gaps.values():
        stage = stage_for_line(line, None)
        label = line.part_name or "этап участка"
        names.add(f"{label} · {stage.name}" if stage else label)
    names = sorted(names)
    preview = ", ".join(names[:4]) + (f" и ещё {len(names) - 4}" if len(names) > 4 else "")
    total = sum(missing for _, missing in gaps.values())
    raise HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "confirm": "close_previous_stages",
            "message": f"Есть незакрытые предыдущие этапы ({preview}). Закрыть их автоматически на {total:g} шт вместе с закрытием? Подтвердите только если детали фактически изготовлены.",
        },
    )


def describe_stage_gaps(db: Session, gaps):
    details = []
    for line, missing in gaps:
        stage = stage_for_line(line, db.get(PartStage, line.part_stage_id) if line.part_stage_id else None)
        task = db.get(ProductionTask, line.task_id)
        details.append(dict(
            line_id=line.id,
            operation=stage.name if stage else (line.part_name or "Этап участка"),
            site=(operation_site(task, db=db) or None) if task else None,
            position=line.part_name,
            missing=missing,
        ))
    return details
