"""Проведение производственных отчётов внутри транзакции вызывающего кода."""

from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.security import sees_all_areas
from app.models.areas import Area
from app.models.dictionaries import PartStage
from app.models.units import MaterialUnit, UnitStatus
from app.models.production import (
    PlanSlot,
    ProductionLine,
    ProductionTask,
    ProductionTaskLine,
    ProductionTaskLineAssignment,
    ProductionTaskLineReport,
)
from app.models.users import User
from app.schemas.production import ProductionTaskLineReportCreate
from app.services.area_tasks import apply_report_to_part_units
from app.services.dictionaries import film_label
from app.services.shield_sanding import skipped_sanding_lines, untracked_sanding
from app.models.production_orders import ProductionOrder
from app.services.production_orders import consume_components_at_operation
from app.services.film_report_policy import FilmReportMode, film_report_mode, line_film_policy
from app.services.width_analogs import effective_strip_width, equivalent_widths, report_strip_over_mm, strip_width_fits
from app.services.finished_goods import receive_from_report
from app.services.part_units import close_exhausted
from app.services.production_report_parts import build_part_reports
from app.services.route_snapshot import frozen_stages, stage_for_line
from app.services.production_report_stages import check_previous_stage_confirmation


def require_task_access(user: User, task: ProductionTask) -> None:
    if sees_all_areas(user) or task.area == user.area:
        return
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")


def get_task_line(db: Session, task_id: int, line_id: int) -> ProductionTaskLine:
    line = (
        db.query(ProductionTaskLine)
        .filter(ProductionTaskLine.id == line_id, ProductionTaskLine.task_id == task_id)
        .first()
    )
    if line is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Строка задания не найдена")
    return line


def _roll_mismatch_reason(db: Session, unit: MaterialUnit | None, line: ProductionTaskLine) -> str:
    """Почему рулон не годится для отчёта по строке (15.10: раньше всегда
    «не найден среди выданных», и мастер не понимал, что выбрал рулон другой
    плёнки или строку другого цвета)."""

    if unit is None:
        return "Рулон не найден"
    no = f"ПЛ-{unit.id}"
    if unit.status not in (UnitStatus.VYDAN_UCHASTKU, UnitStatus.NA_KHRANENII):
        return f"Рулон {no} не на участке (статус: {unit.status.value.replace('_', ' ').lower()})"
    if unit.production_task_line_id is None:
        return (
            f"Рулон {no} выдан на участок без строки задания — он подходит, если лежит "
            f"на этом участке, та же плёнка и подходящая ширина"
        )
    sku = unit.material_sku
    unit_film = film_label(db, sku.material_id, sku.color_id, sku.thickness_id)
    line_film = film_label(db, line.material_id, line.color_id, line.thickness_id)
    src_line = db.get(ProductionTaskLine, unit.production_task_line_id)
    src_task = db.get(ProductionTask, src_line.task_id) if src_line is not None else None
    if src_task is None or src_task.area != db.get(ProductionTask, line.task_id).area:
        return f"Рулон {no} выдан другому участку"
    if (src_line.material_id, src_line.color_id, src_line.thickness_id) != (line.material_id, line.color_id, line.thickness_id):
        return f"Рулон {no} — {unit_film}, а строка «{line.part_name}» — {line_film}. Выберите строку этой плёнки или рулон {line_film}"
    sw = effective_strip_width(line)
    return (
        f"Рулон {no} шириной {float(unit.width_mm):g} мм не подходит к штрипсу строки {sw:g} мм "
        f"(можно та же ширина, аналог или шире не больше чем на {report_strip_over_mm(db):g} мм)"
    )


def _validate_selected_film_unit(
    db: Session, line: ProductionTaskLine, unit_id: int, *, cut_on_site: bool
) -> None:
    unit = db.get(MaterialUnit, unit_id)
    # Раздел про сверку рулонов на окутке — допускаем ещё и На_хранении
    # (не только Выдан_участку): пилот "Ежедневки" запущен позже, чем
    # часть рулонов успели вернуть, поэтому отчёт по ним заводится
    # задним числом уже после физического возврата (см. панель
    # "Сверка рулонов"). Раньше это падало 422 "рулон не найден среди
    # выданных" — рулон-то физически давно на складе, отчёт всё равно
    # нужно занести.
    status_ok = unit is not None and unit.status in (UnitStatus.VYDAN_UCHASTKU, UnitStatus.NA_KHRANENII)
    # Общий рулон участка — рулон, выданный ДРУГОЙ строке любого
    # задания ЭТОГО ЖЕ участка, годится, если это та же плёнка и
    # взаимозаменяемая ширина штрипса (equivalent_widths). Мастер решает,
    # хватает ли метража. Признака "новый" у рулона нет — работает и с
    # рулонами, выданными до этой доработки.
    line_ok = False
    if unit is not None and status_ok:
        if unit.production_task_line_id == line.id:
            line_ok = True
        elif unit.production_task_line_id is None:
            # Раздел про выдачу без строки (09.12): штрипс, выданный на
            # участок без привязки к строке, — такой же кусок общего
            # рулона участка, как чужой штрипс. Подходит, если физически
            # на этом участке, та же плёнка и подходящая ширина.
            task_area = line.task.area
            sku = unit.material_sku
            line_ok = (
                unit.area == task_area
                and sku is not None
                and (sku.material_id, sku.color_id, sku.thickness_id)
                == (line.material_id, line.color_id, line.thickness_id)
                and (
                    cut_on_site
                    or strip_width_fits(
                        float(unit.width_mm), effective_strip_width(line),
                        set(equivalent_widths(db, effective_strip_width(line))), report_strip_over_mm(db),
                    )
                )
            )
        elif unit.production_task_line_id is not None:
            src_line = db.get(ProductionTaskLine, unit.production_task_line_id)
            src_task = db.get(ProductionTask, src_line.task_id) if src_line is not None else None
            line_ok = (
                src_line is not None
                and src_task is not None
                # Общий рулон участка: любое задание того же участка.
                and src_task.area == db.get(ProductionTask, line.task_id).area
                and (src_line.material_id, src_line.color_id, src_line.thickness_id)
                == (line.material_id, line.color_id, line.thickness_id)
                and (
                    cut_on_site
                    or strip_width_fits(
                        float(unit.width_mm), effective_strip_width(line),
                        set(equivalent_widths(db, effective_strip_width(line))), report_strip_over_mm(db),
                    )
                )
            )
    if not (status_ok and line_ok):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=_roll_mismatch_reason(db, unit, line))


def _build_operation_report(
    line: ProductionTaskLine,
    payload: ProductionTaskLineReportCreate,
    db: Session,
    user: User,
    *,
    film_mode: FilmReportMode = FilmReportMode.TECH_STAGE,
) -> list[ProductionTaskLineReport]:
    """Отчёт по строке с операцией техкарты (этап 3 единой модели — задание
    на любой участок): партии детали двигаются по её маршруту так же, как в
    бывших «Заданиях участкам» — первая операция рождает партию, средняя
    переводит дальше по FIFO, брак списывается с партий этой операции. Рулон
    не нужен. Без commit — как и весь build_task_line_report."""
    if payload.material_unit_id is not None and film_mode is not FilmReportMode.SELECTED_UNIT:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="У строки без плёнки рулон не указывается")
    if payload.defect_pieces > 0 and not payload.defect_reason:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Укажите причину брака")
    if payload.defect_pieces > 0 and payload.defect_disposition in ("pererabotka", "snyat"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Переработка брака и снятие плёнки — только на окутке, здесь брак списывается",
        )
    stage = db.get(PartStage, line.part_stage_id)
    if stage is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Операция строки не найдена")
    from app.services.defect_replacements import replacement_context

    order_id = replacement_context(db, line)
    order = db.get(ProductionOrder, order_id) if order_id else None
    if line.id in skipped_sanding_lines(order):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Шлифовка в этом запуске выполняется без отдельного отчёта")
    sanding = untracked_sanding(order, line, stage)
    current_stage = stage_for_line(line, stage)
    input_stage = sanding if sanding and sanding.sequence_order < current_stage.sequence_order else None
    output_skip_id = sanding.id if sanding and input_stage is None else None
    if payload.counts_toward_line:
        try:
            def consume():
                # Комплектующие, которые по составу расходуются на этой операции
                # (единая модель, п.4): и на годные, и на брак.
                return consume_components_at_operation(
                    db, stage=stage, area=line.task.area, quantity=payload.good_pieces + payload.defect_pieces,
                    user_id=user.id, task_id=line.task_id, task_line_id=line.id,
                    input_stage_id=input_stage.id if input_stage else None,
                    component_snapshot=line.component_snapshot,
                )
            from app.services.legacy_lamination import links_lamination_output
            from app.services.production_orders import operation_component_groups

            linked = links_lamination_output(order, line)
            groups = operation_component_groups(db, stage, input_stage.id if input_stage else None, line.component_snapshot)
            single_input = (
                len(groups) == 1 and len(groups[0]) == 1
                and float(groups[0][0].qty_per_unit) == 1
                and not groups[0][0].from_defect
            )
            source_lots = None
            input_part = None
            if single_input and stage.part is not None:
                from app.models.dictionaries import Part
                input_part = db.query(Part).filter_by(item_id=groups[0][0].component_item_id).first()
            operations = frozen_stages(line) or stage.part.stages if stage.part is not None else ()
            creates_new_part = bool(operations) and (
                stage.id == min(operations, key=lambda operation: operation.sequence_order).id
                or line.starts_part_after_blank or bool(input_stage and input_stage.sequence_order == 1)
            )
            trace_conversion = bool(input_part and input_part.id != stage.part_id and creates_new_part)
            if linked and not trace_conversion:
                raise ValueError("Для ламинации нужна одна исходная заготовка на панель")
            if not trace_conversion:
                consume()
            if trace_conversion:
                from app.models.part_units import PartUnit
                db.query(PartUnit.id).filter_by(part_id=input_part.id).order_by(PartUnit.id).with_for_update().all()
                consumed = consume()
                if linked and abs(sum(qty for _, qty in consumed) - float(payload.good_pieces + payload.defect_pieces)) > 1e-8:
                    raise ValueError("Недостаточно партий заготовок для ламинации")
                source_lots = [] if consumed else None
                remaining = float(payload.good_pieces)
                for unit, quantity in consumed:
                    good = min(quantity, remaining)
                    if good > 0:
                        source_lots.append((unit, good))
                        remaining -= good
            # Партии самой позиции — если это деталь п/ф (у изделия своих
            # партий пока нет, только счёт штук).
            if stage.part is not None:
                apply_report_to_part_units(
                    db, stage=stage, area=line.task.area, good_pieces=payload.good_pieces,
                    defect_pieces=payload.defect_pieces, defect_reason=payload.defect_reason, note=payload.note,
                    user_id=user.id, occurred_at=datetime.now(timezone.utc),
                    starts_part_after_blank=line.starts_part_after_blank or bool(input_stage and input_stage.sequence_order == 1),
                    skip_stage_id=output_skip_id,
                    route=frozen_stages(line), task_line_id=line.id, source_lots=source_lots,
                )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    from app.services.film_pool import FilmStripAllocation, consume_film_strips_fifo

    allocations = (
        consume_film_strips_fifo(
            db, line=line, area=line.task.area, good_pieces=payload.good_pieces,
            defect_pieces=payload.defect_pieces, user_id=user.id, film_used_m=payload.film_used_m,
        )
        if film_mode is FilmReportMode.FIFO else [
            FilmStripAllocation(payload.material_unit_id, payload.good_pieces, payload.defect_pieces, 0.0)
        ]
    )
    reports = []
    for allocation in allocations:
        note = payload.note
        if allocation.is_deficit:
            deficit_note = f"Дефицит плёнки: {allocation.meters:.1f} м (нет штрипса на участке)"
            note = f"{deficit_note}; {note}" if note else deficit_note
        reports.append(ProductionTaskLineReport(
            task_line_id=line.id,
            assignment_id=payload.assignment_id,
            material_unit_id=allocation.material_unit_id,
            good_pieces=allocation.good_pieces,
            defect_pieces=allocation.defect_pieces,
            defect_reason=payload.defect_reason,
            note=note,
            reported_by=user.id,
            counts_toward_line=payload.counts_toward_line,
            kind=payload.kind,
        ))
    db.add_all(reports)
    db.flush()
    for report in reports:
        receive_from_report(db, line=line, stage=stage, report=report, user_id=user.id)
    return reports


def build_task_line_report(
    task_id: int,
    line_id: int,
    payload: ProductionTaskLineReportCreate,
    db: Session,
    user: User,
) -> list[ProductionTaskLineReport]:
    """Провести одну запись отчёта в транзакции вызывающего кода."""
    line = get_task_line(db, task_id, line_id)
    require_task_access(user, line.task)  # отчёт — только по своему участку (14.10)
    if payload.kind == "remainder" and payload.counts_toward_line:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Остаток плёнки нельзя засчитать как выпуск")
    if payload.counts_toward_line and payload.kind is None:
        from app.services.defect_replacements import check_capacity

        check_capacity(db, line, float(payload.good_pieces + payload.defect_pieces))
        closed = db.query(ProductionTaskLine.production_closed).filter_by(id=line.id).scalar()
        if closed:
            raise HTTPException(status.HTTP_409_CONFLICT, "Этап закрыт. Возобновите его перед сдачей выпуска.")

    area = db.get(Area, line.task.area)
    requires_daily_plan = area is None or area.requires_daily_plan
    film_policy = line_film_policy(db, line)
    film_mode = film_report_mode(film_policy, line, payload)
    from app.core.security import get_permission_codes
    is_manager = user.is_superuser or ("production_tasks.manage" in get_permission_codes(user))
    if payload.assignment_id is not None:
        assignment = db.get(ProductionTaskLineAssignment, payload.assignment_id)
        if assignment is None or assignment.task_line_id != line_id:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Распределение не найдено для этой строки задания")
    elif (
        requires_daily_plan
        and not is_manager
        and film_policy["mode"] == FilmReportMode.SELECTED_UNIT.value
        and db.query(PlanSlot.id).filter(PlanSlot.task_line_id == line.id).first() is None
    ):
        # Строка в планировщике уже разложена по дням — план и есть распределение.
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Для этого участка отчёт должен быть привязан к распределению по дням")
    if film_mode in (FilmReportMode.TECH_STAGE, FilmReportMode.SEPARATE_CUT):
        if film_mode is FilmReportMode.SEPARATE_CUT and payload.film_used_m:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "По этой операции расход плёнки оформляется раскроем на складе")
        return _build_operation_report(line, payload, db, user)
    if payload.material_unit_id is not None:
        _validate_selected_film_unit(db, line, payload.material_unit_id, cut_on_site=film_policy["cut_on_site"])
    elif film_mode is FilmReportMode.SELECTED_UNIT:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Для этого участка отчёт должен быть привязан к рулону")
    if line.part_stage_id is not None:
        return _build_operation_report(line, payload, db, user, film_mode=film_mode)
    return _build_regular_report(db, line, payload, user, film_mode)


def _build_regular_report(
    db: Session, line: ProductionTaskLine, payload: ProductionTaskLineReportCreate,
    user: User, film_mode: FilmReportMode,
) -> list[ProductionTaskLineReport]:
    part_reports = build_part_reports(db, line, payload, user)
    if part_reports is not None:
        return part_reports
    reports = _build_film_reports(db, line, payload, user, film_mode)
    db.add_all(reports)
    db.flush()
    return reports


def _build_film_reports(
    db: Session, line: ProductionTaskLine, payload: ProductionTaskLineReportCreate,
    user: User, film_mode: FilmReportMode,
) -> list[ProductionTaskLineReport]:
    line_id = line.id
    reports: list[ProductionTaskLineReport] = []
    if film_mode is FilmReportMode.FIFO:
        from app.services.film_pool import consume_film_strips_fifo

        strip_allocs = consume_film_strips_fifo(
            db,
            line=line,
            area=line.task.area,
            good_pieces=payload.good_pieces,
            defect_pieces=payload.defect_pieces,
            user_id=user.id,
            film_used_m=payload.film_used_m,
        )
        for alloc in strip_allocs:
            if alloc.good_pieces > 0:
                note_parts = []
                if alloc.is_deficit:
                    note_parts.append(f"Дефицит плёнки: {alloc.meters:.1f} м (нет штрипса на участке)")
                if payload.note:
                    note_parts.append(payload.note)
                reports.append(
                    ProductionTaskLineReport(
                        task_line_id=line_id,
                        assignment_id=payload.assignment_id,
                        material_unit_id=alloc.material_unit_id,
                        part_unit_id=payload.part_unit_id,
                        good_pieces=alloc.good_pieces,
                        defect_pieces=0,
                        defect_reason=None,
                        note="; ".join(note_parts) or None,
                        reported_by=user.id,
                        counts_toward_line=payload.counts_toward_line,
                        kind=payload.kind,
                    )
                )
            if alloc.defect_pieces > 0:
                note_parts = []
                if alloc.is_deficit:
                    note_parts.append(f"Дефицит плёнки: {alloc.meters:.1f} м (нет штрипса на участке)")
                if payload.note:
                    note_parts.append(payload.note)
                reports.append(
                    ProductionTaskLineReport(
                        task_line_id=line_id,
                        assignment_id=payload.assignment_id,
                        material_unit_id=alloc.material_unit_id,
                        part_unit_id=payload.part_unit_id,
                        good_pieces=0,
                        defect_pieces=alloc.defect_pieces,
                        defect_reason=payload.defect_reason,
                        note="; ".join(note_parts) or None,
                        reported_by=user.id,
                        counts_toward_line=payload.counts_toward_line,
                        kind=payload.kind,
                    )
                )
    else:
        reports.append(
            ProductionTaskLineReport(
                task_line_id=line_id,
                assignment_id=payload.assignment_id,
                material_unit_id=payload.material_unit_id,
                part_unit_id=payload.part_unit_id,
                good_pieces=payload.good_pieces,
                defect_pieces=payload.defect_pieces,
                defect_reason=payload.defect_reason,
                note=payload.note,
                reported_by=user.id,
                counts_toward_line=payload.counts_toward_line,
                kind=payload.kind,
            )
        )
    return reports


def _stamp_report_line(
    db: Session, task_id: int, payload: ProductionTaskLineReportCreate, reports: list[ProductionTaskLineReport]
) -> None:
    """Линия отчёта (06.10, «Ежедневка» по линиям): выбранная мастером
    (должна быть линией участка задания) или из записи распределения."""
    line_id = payload.line_id
    if line_id is not None:
        task = db.get(ProductionTask, task_id)
        pl = db.get(ProductionLine, line_id)
        if pl is None or task is None or pl.area != task.area:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Линия не относится к участку задания")
    elif payload.assignment_id is not None:
        a = db.get(ProductionTaskLineAssignment, payload.assignment_id)
        line_id = a.line_id if a else None
    if line_id is None:
        return
    for r in reports:
        r.line_id = line_id


def _stamp_report_film(payload: ProductionTaskLineReportCreate, reports: list[ProductionTaskLineReport]) -> None:
    """Фактический расход плёнки (06.10, прессы): payload мог разложиться
    на несколько строк отчёта (FIFO по партиям) — метры делим по штукам."""
    if payload.film_used_m is None or not reports:
        return
    pieces = [float(r.good_pieces or 0) + float(r.defect_pieces or 0) for r in reports]
    total = sum(pieces)
    left = round(float(payload.film_used_m), 2)
    for i, r in enumerate(reports):
        if i == len(reports) - 1:
            share = left
        else:
            share = round(float(payload.film_used_m) * pieces[i] / total, 2) if total else 0.0
            left = round(left - share, 2)
        r.film_used_m = share


OVER_PLAN_SHARE = 0.10  # сверх плана больше чем на 10 % — переспросить
REPEAT_WINDOW_S = 120  # тот же отчёт за 2 минуты — переспросить


def _check_report_sanity(db: Session, line_id: int, payloads: list[ProductionTaskLineReportCreate], user: User) -> None:
    """Защита от ошибок ввода (19.10): сдано заметно больше плана или тот же
    отчёт повторён за пару минут — 409 с вопросом; фронт переспрашивает и
    шлёт снова с confirmed=True. Повтор того же нажатия (ключ операции)
    сюда не доходит — его отдаёт middleware."""
    from datetime import datetime, timedelta, timezone

    if any(p.confirmed for p in payloads):
        return
    line = db.get(ProductionTaskLine, line_id)
    if line is None:
        return
    real = [p for p in payloads if p.counts_toward_line and p.kind is None]
    new_good = sum(float(p.good_pieces) for p in real)
    plan = float(line.quantity_pieces)
    if new_good > 0 and plan > 0:
        done = float(
            db.query(func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0))
            .filter(ProductionTaskLineReport.task_line_id == line_id, ProductionTaskLineReport.counts_toward_line.is_(True))
            .scalar()
        )
        total = done + new_good
        if total > plan * (1 + OVER_PLAN_SHARE) + 1e-6:
            raise HTTPException(status.HTTP_409_CONFLICT, detail={
                "confirm": "over_plan",
                "message": f"«{line.part_name or 'строка'}»: план {plan:g} шт, уже сдано {done:g}, с этим отчётом будет {total:g} — "
                           f"больше плана на {round((total / plan - 1) * 100)} %. Сохранить?",
            })
    since = datetime.now(timezone.utc) - timedelta(seconds=REPEAT_WINDOW_S)
    recent = (
        db.query(ProductionTaskLineReport)
        .filter(ProductionTaskLineReport.task_line_id == line_id, ProductionTaskLineReport.reported_by == user.id,
                ProductionTaskLineReport.reported_at >= since)
        .all()
    )
    sig = lambda g, d, r: (round(float(g), 3), round(float(d), 3), r or "")  # noqa: E731
    have = [sig(r.good_pieces, r.defect_pieces, r.defect_reason) for r in recent]
    want = [sig(p.good_pieces, p.defect_pieces, p.defect_reason) for p in real if float(p.good_pieces) + float(p.defect_pieces) > 0]
    if want and all(w in have for w in want):
        last = max(r.reported_at for r in recent)
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "confirm": "repeat",
            "message": f"«{line.part_name or 'строка'}»: такой же отчёт ({', '.join(f'{g:g} годн.' + (f', брак {d:g}' if d else '') for g, d, _ in want)}) "
                       f"уже сохранён в {last.astimezone().strftime('%H:%M')}. Это ещё один?",
        })


def _close_used_up(db: Session, payload: ProductionTaskLineReportCreate, user: User) -> None:
    """Доп. рулон, израсходованный в ноль (09.10): раскрой до нуля — расход,
    не брак (как «израсходован» на Фабрике и прессах), штрипс уходит с
    участка без возврата на склад."""
    if payload.kind != "remainder" or not payload.used_up or payload.material_unit_id is None:
        return
    from app.services.events import record_event
    from app.services.splitting import cut_to_length

    unit = db.get(MaterialUnit, payload.material_unit_id)
    if unit is None or unit.status != UnitStatus.VYDAN_UCHASTKU or float(unit.length_m) <= 0:
        return
    outcome = cut_to_length(unit, float(unit.length_m))
    unit.length_m = outcome.parent_length_m
    unit.status = outcome.parent_status
    record_event(
        db, unit=unit, event_type=outcome.parent_event.event_type, user_id=user.id,
        quantity_delta_m=outcome.parent_event.quantity_delta_m,
        from_length=outcome.parent_event.from_length, to_length=outcome.parent_event.to_length,
    )


def _adjust_primary_film_for_extra_rolls(
    db: Session, line_id: int, payloads: list[ProductionTaskLineReportCreate]
) -> None:
    """Если в пачке есть доп. рулон (kind='remainder') и основной рулон без явного film_used_m,
    автоматически вычитаем метраж доп. рулона из расхода основного рулона, чтобы плёнка
    не списывалась дважды."""
    remainder_payloads = [p for p in payloads if p.kind == "remainder" and p.material_unit_id is not None]
    if not remainder_payloads:
        return
    line = db.get(ProductionTaskLine, line_id)
    if not line or not line.length_m or float(line.length_m) <= 0:
        return

    extra_m = sum(
        (float(p.good_pieces or 0) + float(p.defect_pieces or 0)) * float(line.length_m)
        if p.film_used_m is None else float(p.film_used_m)
        for p in remainder_payloads
    )
    if extra_m <= 0:
        return

    primary_payloads = [
        p for p in payloads
        if p.kind != "remainder" and p.material_unit_id is not None
        and (float(p.good_pieces or 0) > 0 or float(p.defect_pieces or 0) > 0)
    ]
    if not primary_payloads:
        return

    if any(p.film_used_m is not None for p in primary_payloads):
        return

    total_pieces = sum(float(p.good_pieces or 0) + float(p.defect_pieces or 0) for p in primary_payloads)
    total_norm_m = total_pieces * float(line.length_m)
    primary_film_m = max(0.0, round(total_norm_m - extra_m, 2))

    for i, p in enumerate(primary_payloads):
        p.film_used_m = primary_film_m if i == 0 else 0.0


def record_task_line_reports(
    db: Session, task_id: int, line_id: int, payloads: list[ProductionTaskLineReportCreate],
    user: User, *, adjust_extra_rolls: bool = False,
) -> list[ProductionTaskLineReport]:
    """Провести пачку целиком. Внешняя транзакция принадлежит вызывающему коду."""
    _check_report_sanity(db, line_id, payloads, user)
    check_previous_stage_confirmation(db, line_id, payloads)
    from app.services.production_trace import attach_movements, collect_movements

    reports: list[ProductionTaskLineReport] = []
    with db.begin_nested():
        if adjust_extra_rolls:
            _adjust_primary_film_for_extra_rolls(db, line_id, payloads)
        for payload in payloads:
            with collect_movements(db) as movements:
                built = build_task_line_report(task_id, line_id, payload, db, user)
                _stamp_report_line(db, task_id, payload, built)
                _stamp_report_film(payload, built)
                db.flush()
                _close_used_up(db, payload, user)
            attach_movements(db, built, movements)
            reports.extend(built)
        close_exhausted(db, [report.part_unit_id for report in reports], user.id)
    return reports
