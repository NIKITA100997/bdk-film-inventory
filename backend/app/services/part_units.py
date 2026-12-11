from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.dictionaries import Part, PartStage
from app.models.part_units import PartEventType, PartUnit, PartUnitEvent, PartUnitStatus
from app.models.production import ProductionTaskLineReport


def record_part_event(
    db: Session,
    *,
    unit: PartUnit,
    event_type: PartEventType,
    user_id: int,
    quantity_delta: float = 0,
    from_stage_id: int | None = None,
    to_stage_id: int | None = None,
    from_cell: str | None = None,
    to_cell: str | None = None,
    write_off_reason: str | None = None,
    write_off_note: str | None = None,
    occurred_at: datetime | None = None,
    note: str | None = None,
    related_part_unit_id: int | None = None,
    consumer_line_id: int | None = None,
    source_unit_id: int | None = None,
    from_area: str | None = None,
    to_area: str | None = None,
    moved_pieces: float | None = None,
) -> PartUnitEvent:
    """Единая точка записи в журнал партий (зеркалит services/events.py::
    record_event) — вызывается только отсюда, не роутерами напрямую."""
    event = PartUnitEvent(
        part_unit_id=unit.id,
        event_type=event_type,
        quantity_delta=quantity_delta,
        from_stage_id=from_stage_id,
        to_stage_id=to_stage_id,
        from_cell=from_cell,
        to_cell=to_cell,
        area=unit.area,
        source_part_unit_id=source_unit_id,
        moved_pieces=moved_pieces,
        from_area=from_area,
        to_area=to_area,
        production_task_line_id=consumer_line_id if consumer_line_id is not None else unit.production_task_line_id,
        write_off_reason=write_off_reason,
        write_off_note=write_off_note,
        user_id=user_id,
        note=note,
        related_part_unit_id=related_part_unit_id,
        **({"occurred_at": occurred_at} if occurred_at is not None else {}),
    )
    db.add(event)
    from app.services.production_trace import capture_movement

    capture_movement(db, event)
    return event


def place_part_unit(
    db: Session, *, unit: PartUnit, location_code: str, user_id: int, occurred_at: datetime | None = None
) -> PartUnit:
    """Разместить партию на полку стеллажа п/ф (раздел про адресное
    хранение). В отличие от плёнки (склад/участок всегда разные физические
    места, `place_unit`/MaterialUnit держат их взаимоисключающими) —
    у п/ф на последнем этапе (окутка и т.п.) участок И ЕСТЬ склад: партия
    хранится прямо на участке (запас, из которого мастер расходует по
    отчётам) и одновременно должна быть видна на карте стеллажей. Поэтому
    `area`+`location_code` у п/ф намеренно совместимы; запрещено только
    для уже списанной партии (SPISAN) — размещать больше нечего."""
    if unit.status == PartUnitStatus.SPISAN:
        raise ValueError("Партия уже списана — разместить нечего")
    from_cell = unit.location_code
    unit.location_code = location_code
    record_part_event(
        db,
        unit=unit,
        event_type=PartEventType.RAZMESHCHENIE,
        user_id=user_id,
        from_cell=from_cell,
        to_cell=location_code, source_unit_id=unit.id, from_area=unit.area, to_area=unit.area,
        occurred_at=occurred_at,
    )
    return unit


def mint_part_unit(
    db: Session,
    *,
    part: Part,
    quantity_pieces: float,
    user_id: int,
    production_task_line_id: int | None = None,
    note: str | None = None,
    stage_id: int | None = None,
    manufactured_at: date | None = None,
    film_restriction: str | None = None,
    source_unit: PartUnit | None = None,
    route: list[RouteStage] | None = None,
) -> PartUnit:
    """Регистрация факта нарезки партии (начальник цеха) — по умолчанию
    рождается на первом этапе детали (sequence_order=1). Деталь без
    настроенных этапов ещё не готова к физическому учёту — явная ошибка
    вместо тихого создания партии без этапа.

    `stage_id` — раздел про регистрацию задним числом: партия физически
    уже прошла часть маршрута (например, уже склеена и отфрезерована) и
    заводится в систему только сейчас — стартовым этапом становится он,
    а не обязательно первый. Явная ошибка, если этап не из списка этапов
    ЭТОЙ детали (а не просто существует у какой-то другой).

    `manufactured_at` — раздел про учёт п/ф по FIFO: дата, по которой
    партия расходуется (не дата записи в систему) — тот же приём
    "задним числом", что и у stage_id; None — сегодня.

    Раздел про "зачем кнопка выдать участку, если физически деталь уже
    на участке" — партия считается выданной участку АВТОМАТИЧЕСКИ, если
    у стартового этапа настроен участок (обычно так и есть — см. докстринг
    place_part_unit: участок и есть физическое место, где деталь реально
    лежит с момента изготовления, отдельного шага "выдать" для этого не
    нужно). Явного выбора "на хранении / выдано" больше нет — статус
    целиком выводится из наличия участка у этапа; отдельного пути
    "зарегистрировать, но не выдавать" сознательно нет (см. issue_part_
    unit/эндпоинт /issue — удалены за ненадобностью)."""
    stages = route if route is not None else part.stages
    if not stages:
        raise ValueError(f"У детали «{part.name}» не настроены этапы — добавьте их в справочнике «Деталь»")
    if stage_id is not None:
        start_stage = next((s for s in stages if s.id == stage_id), None)
        if start_stage is None:
            raise ValueError(f"Этап не найден среди этапов детали «{part.name}»")
    else:
        start_stage = stages[0]
    issued = bool(start_stage.area)
    unit = PartUnit(
        part_id=part.id,
        parent_id=source_unit.id if source_unit else None,
        quantity_pieces=quantity_pieces,
        stage_id=start_stage.id,
        manufactured_at=manufactured_at if manufactured_at is not None else date.today(),
        status=PartUnitStatus.VYDAN_UCHASTKU if issued else PartUnitStatus.NA_KHRANENII,
        area=start_stage.area,
        production_task_line_id=production_task_line_id,
        note=note,
        film_restriction=film_restriction,
        created_by=user_id,
    )
    db.add(unit)
    db.flush()
    record_part_event(
        db,
        unit=unit,
        event_type=PartEventType.PROIZVODSTVO,
        user_id=user_id,
        quantity_delta=quantity_pieces,
        to_stage_id=start_stage.id,
        source_unit_id=source_unit.id if source_unit else None,
        from_area=source_unit.area if source_unit else None,
        to_area=start_stage.area if source_unit else None,
        note=note,
    )
    if issued:
        # Раздел про ревизию путей п/ф — quantity_delta здесь раньше
        # молча оставался 0 (значение по умолчанию), в отличие от
        # зеркального MaterialEvent.VYDACHA_UCHASTKU у плёнки, который
        # всегда несёт -length. Любой будущий отчёт "выпуск/расход",
        # считающий по сумме событий, получил бы для п/ф ноль вместо
        # реальной выданной величины.
        record_part_event(
            db, unit=unit, event_type=PartEventType.VYDACHA_UCHASTKU, user_id=user_id,
            quantity_delta=quantity_pieces,
        )
    return unit


def issue_part_unit(
    db: Session, *, unit: PartUnit, user_id: int, quantity_pieces: float | None = None,
    occurred_at: datetime | None = None,
) -> PartUnit:
    """«Передать на участок» (25.09): партия «На хранении» (например,
    возвращённая на склад) уходит на участок своего этапа и становится
    доступна его отчётам. Часть партии — отделяется новой партией. С полки
    стеллажа партия при этом снимается."""
    if unit.status != PartUnitStatus.NA_KHRANENII:
        raise ValueError("Передать на участок можно только партию «На хранении»")
    area = unit.stage.area if unit.stage else None
    if not area:
        raise ValueError(f"У этапа «{unit.stage.name}» не указан участок — передавать некуда")
    qty = float(unit.quantity_pieces) if quantity_pieces is None else quantity_pieces
    if qty > float(unit.quantity_pieces) + 1e-9:
        raise ValueError(f"В партии {float(unit.quantity_pieces):g} шт — передать {qty:g} нельзя")
    from_cell = unit.location_code
    target = _split_or_reuse(db, unit, qty)
    target.status = PartUnitStatus.VYDAN_UCHASTKU
    target.area = area
    target.location_code = None
    record_part_event(
        db, unit=target, event_type=PartEventType.VYDACHA_UCHASTKU, user_id=user_id, quantity_delta=qty,
        from_cell=from_cell, occurred_at=occurred_at, source_unit_id=unit.id, to_area=area,
    )
    return target


def _split_or_reuse(db: Session, unit: PartUnit, quantity_pieces: float) -> PartUnit:
    """Партия целиком — мутируем её саму; частично — уменьшаем исходную и
    создаём новую с parent_id=unit.id на затребованное количество (тот же
    приём дробления лота, что у MaterialUnit при частичной резке/выдаче).
    Возвращает единицу, которую вызывающий код дальше переводит на новый
    этап/списывает."""
    quantity_pieces = float(quantity_pieces)
    available = float(unit.quantity_pieces)
    if quantity_pieces > available + 1e-9:
        part_name = unit.part.name if unit.part else f"ПФ №{unit.part_id}"
        raise ValueError(
            f"«{part_name}»: в партии числится {available:g} шт, попытка списать {quantity_pieces:g} шт. "
            f"Выполните инвентаризацию или оприходование"
        )
    if quantity_pieces == available:
        return unit
    unit.quantity_pieces = available - quantity_pieces
    child = PartUnit(
        parent_id=unit.id,
        part_id=unit.part_id,
        quantity_pieces=quantity_pieces,
        stage_id=unit.stage_id,
        status=unit.status,
        area=unit.area,
        production_task_line_id=unit.production_task_line_id,
        film_restriction=unit.film_restriction,
        unit_cost_rub=unit.unit_cost_rub,
        created_by=unit.created_by,
        # Раздел про учёт п/ф по FIFO — дата изготовления переезжает с
        # родителем, не сбрасывается на "сегодня": иначе после первого же
        # частичного расхода партия теряла бы свою настоящую очередь.
        manufactured_at=unit.manufactured_at,
    )
    db.add(child)
    db.flush()
    return child


def advance_part_unit(
    db: Session, *, unit: PartUnit, quantity_pieces: float, user_id: int, occurred_at: datetime | None = None,
    skip_stage_id: int | None = None,
    route: list[RouteStage] | None = None,
    task_line_id: int | None = None,
) -> tuple[PartUnit, bool]:
    """Перевод N штук партии на следующий этап её детали (раздел про
    цифровой аналог "Ежедневки" — вызывается из create_task_line_report
    при good_pieces > 0, участок сам этап не выбирает).

    Раздел про связь этапов с участками — партия физически переезжает на
    участок СЛЕДУЮЩЕГО этапа (`next_stage.area`), не остаётся числиться
    за прежним: иначе она не появилась бы в пикере "Партия п/ф" отчёта
    нового участка. Статус остаётся Выдан_участку — это тот же самый
    физический переезд, что раньше был отдельной ручной "выдачей".

    Если следующего этапа нет — партия УЖЕ на последнем этапе своего
    маршрута (обычно это финальная обработка вроде окутки) или её этап
    пропал из справочника при перенастройке — в обоих случаях это конец
    пути, не ошибка: место и этап партии не меняются, репорт просто
    фиксируется отдельным событием "Завершение", участок может отчитаться
    ещё раз по той же партии сколько угодно раз.

    Возвращает (партия, is_final) — раздел про окутку в 2 захода:
    is_final=True только когда переход именно ЗАВЕРШАЮЩИЙ (следующего
    этапа нет). Вызывающий код (create_task_line_report) использует это,
    чтобы НЕ засчитывать промежуточный проход (деталь ещё не готова
    физически) в остаток строки задания участка — см.
    ProductionTaskLineReport.counts_toward_line."""
    if unit.status != PartUnitStatus.VYDAN_UCHASTKU:
        raise ValueError("Перевести на следующий этап можно только партию, выданную участку")
    if route is not None:
        stage = next((candidate for candidate in route if candidate.id == unit.stage_id), None)
        next_stage = next((candidate for candidate in route
                           if stage and candidate.sequence_order == stage.sequence_order + 1), None)
    else:
        next_stage = db.query(PartStage).filter(
            PartStage.part_id == unit.part_id, PartStage.sequence_order == unit.stage.sequence_order + 1,
        ).first()
    skipped_stage = None
    if skip_stage_id is not None and next_stage is not None and next_stage.id == skip_stage_id:
        skipped_stage = next_stage
        if route is not None:
            next_stage = next((s for s in route if s.sequence_order == skipped_stage.sequence_order + 1), None)
            if next_stage is None:
                raise ValueError("Следующий этап отсутствует в версии маршрута")
        else:
            next_stage = db.query(PartStage).filter_by(
                part_id=unit.part_id, sequence_order=skipped_stage.sequence_order + 1,
            ).one()
    if next_stage is None:
        target = _split_or_reuse(db, unit, quantity_pieces)
        record_part_event(
            db,
            unit=target,
            event_type=PartEventType.ZAVERSHENIE,
            user_id=user_id,
            quantity_delta=quantity_pieces,
            from_stage_id=target.stage_id,
            occurred_at=occurred_at,
            consumer_line_id=task_line_id, source_unit_id=unit.id, from_area=unit.area, to_area=target.area,
        )
        return target, True
    from_stage_id, from_area = unit.stage_id, unit.area
    target = _split_or_reuse(db, unit, quantity_pieces)
    target.stage_id = next_stage.id
    target.area = next_stage.area
    record_part_event(
        db,
        unit=target,
        event_type=PartEventType.PEREKHOD_ETAPA,
        user_id=user_id,
        quantity_delta=quantity_pieces,
        from_stage_id=from_stage_id,
        to_stage_id=next_stage.id,
        consumer_line_id=task_line_id, source_unit_id=unit.id, from_area=from_area, to_area=target.area,
        occurred_at=occurred_at,
        note=f"Без отдельного отчёта: {skipped_stage.name}" if skipped_stage else None,
    )
    return target, False


# Брак окутки «снять плёнку» (см. strip_film_defect_fifo): деталь остаётся на
# окутке с пометкой «Ламис» — переклеить её можно только декором этой
# коллекции. Такие партии идут только в строки с декором «Ламис» (и там —
# первыми), в обычный декор FIFO их не берёт.
LAMIS_RESTRICTION = "lamis"
LAMIS_COLLECTION = "ламис"
PET_RESTRICTION = "pet"


def _fifo_candidates(
    db: Session, *, part_id: int, area: str, lamis_ok: bool | None = None, is_pet: bool | None = None
) -> tuple[list[PartUnit], float]:
    """Партии детали на участке (выданные) по FIFO. lamis_ok=None — все;
    False — без партий «Ламис» (их количество — вторым значением, для понятной ошибки);
    True — сначала «Ламис», потом остальные.
    is_pet=None — порядок изготовления сохраняется;
    is_pet=True — мягкий приоритет: сначала партии с пометкой ПЭТ, затем стандартные;
    is_pet=False — мягкий приоритет: сначала стандартные партии (без пометки ПЭТ), затем ПЭТ (сберегая ПЭТ под ПЭТ-задания)."""
    units = (
        db.query(PartUnit)
        .filter(PartUnit.part_id == part_id, PartUnit.area == area, PartUnit.status == PartUnitStatus.VYDAN_UCHASTKU)
        .order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc())
        .all()
    )
    if lamis_ok is None:
        pool = units
        held = 0.0
    else:
        lamis = [u for u in units if u.film_restriction == LAMIS_RESTRICTION]
        other = [u for u in units if u.film_restriction != LAMIS_RESTRICTION]
        if lamis_ok:
            pool = lamis + other
            held = 0.0
        else:
            pool = other
            held = sum(float(u.quantity_pieces) for u in lamis)

    if is_pet is not None:
        pet_units = [u for u in pool if u.film_restriction == PET_RESTRICTION]
        std_units = [u for u in pool if u.film_restriction != PET_RESTRICTION]
        if is_pet:
            pool = pet_units + std_units
        else:
            pool = std_units + pet_units

    return pool, held


def _held_note(held: float) -> str:
    return f" (ещё {held:g} шт после снятия плёнки — на них только декор коллекции «Ламис»)" if held > 0 else ""


def strip_film_defect_fifo(
    db: Session,
    *,
    part_id: int,
    area: str,
    quantity_pieces: float,
    user_id: int,
    reason: str,
    note: str | None = None,
    lamis_ok: bool | None = None,
    is_pet: bool | None = None,
) -> list[tuple[PartUnit, float]]:
    """Брак окутки → «снять плёнку»: N бракованных штук остаются на участке
    той же деталью на том же этапе (Окутка), но с пометкой «Ламис». Снимать
    можно сколько угодно раз, пока деталь цела — пометка просто остаётся."""
    candidates, held = _fifo_candidates(db, part_id=part_id, area=area, lamis_ok=lamis_ok, is_pet=is_pet)
    reported_by_unit = reported_good_pieces_by_unit(db, [c.id for c in candidates])
    free_by_id = {c.id: float(c.quantity_pieces) - reported_by_unit.get(c.id, 0.0) for c in candidates}
    available = sum(v for v in free_by_id.values() if v > 0)
    if available < quantity_pieces:
        part_name = candidates[0].part.name if candidates else db.get(Part, part_id).name
        raise ValueError(
            f"Недостаточно партий детали «{part_name}» на участке, чтобы снять плёнку — доступно {available} шт, "
            f"нужно {quantity_pieces} шт" + _held_note(held)
        )
    results: list[tuple[PartUnit, float]] = []
    remaining = quantity_pieces
    for candidate in candidates:
        if remaining <= 0:
            break
        free = free_by_id[candidate.id]
        if free <= 0:
            continue
        take = min(remaining, free)
        target = _split_or_reuse(db, candidate, take)
        target.film_restriction = LAMIS_RESTRICTION
        record_part_event(
            db,
            unit=target,
            event_type=PartEventType.SNYATIE_PLENKI,
            user_id=user_id, source_unit_id=candidate.id, from_area=candidate.area, to_area=target.area, moved_pieces=take,
            quantity_delta=0,
            from_stage_id=target.stage_id,
            write_off_reason=reason,
            write_off_note=note,
            note="Плёнка снята — переклеить только декором коллекции «Ламис»" + (f". {note}" if note else ""),
        )
        results.append((target, take))
        remaining -= take
    return results



def consume_part_units_fifo(
    db: Session, *, part_id: int, area: str, quantity_pieces: float, user_id: int,
    lamis_ok: bool | None = None, is_pet: bool | None = None,
) -> list[tuple[PartUnit, bool, float]]:
    """Оприходовать N готовых штук партий детали part_id, выданных этому
    участку — от самой старой по manufactured_at (раздел про учёт п/ф по
    FIFO: мастер больше не выбирает партию вручную для готовых деталей,
    "какую именно" решает дата изготовления, не номер). Не привязано к
    конкретному этапу партии — на одном участке могут одновременно лежать
    партии на разных этапах (например, окутка в 2 захода: "сторона 1" и
    "сторона 2" сразу) — цель FIFO именно "не давать залёживаться самому
    старому", не "все партии на одном шаге"; advance_part_unit сам
    переводит каждую партию на её СОБСТВЕННЫЙ следующий этап.

    Возвращает список (партия, is_final, взято_шт) — одна запись на
    каждую тронутую партию (обычно одна, несколько — если одной не
    хватило). Вызывающий код (create_task_line_report) создаёт свою
    строку ProductionTaskLineReport на каждую. ValueError, если по всем
    партиям суммарно не хватает — ничего не изменяется (откат снаружи).

    Раздел про "остаток" партии на последнем этапе — advance_part_unit,
    когда переводимое количество равно ВСЕЙ текущей quantity_pieces
    партии (частый случай: партию завели и в тот же день полностью
    отчитались), не уменьшает quantity_pieces и не меняет статус (тот же
    объект просто помечается событием "Завершение" — так и задумано,
    "участок может отчитаться ещё раз по той же партии", см. advance_
    part_unit) — то есть partия физически исчерпана, но выглядит как
    доступная снова, если проверять только quantity_pieces. Здесь
    остаток на партию считается за вычетом уже проведённых по НЕЙ ЖЕ
    good_pieces-отчётов (reported_good_pieces_by_unit) — тот же приём,
    что и остаток рулона (compute_unit_consumed_length_m) — иначе
    автоматический FIFO рано или поздно повторно "нашёл" бы уже
    полностью отчитанную партию и задвоил бы её штуки."""
    candidates, held = _fifo_candidates(db, part_id=part_id, area=area, lamis_ok=lamis_ok, is_pet=is_pet)
    reported_by_unit = reported_good_pieces_by_unit(db, [c.id for c in candidates])
    free_by_id = {c.id: float(c.quantity_pieces) - reported_by_unit.get(c.id, 0.0) for c in candidates}
    available = sum(v for v in free_by_id.values() if v > 0)
    if available < quantity_pieces:
        part_name = candidates[0].part.name if candidates else db.get(Part, part_id).name
        raise ValueError(
            f"Недостаточно партий детали «{part_name}» на участке — доступно {available} шт, нужно {quantity_pieces} шт" + _held_note(held)
        )
    results: list[tuple[PartUnit, bool, float]] = []
    remaining = quantity_pieces
    for candidate in candidates:
        if remaining <= 0:
            break
        free = free_by_id[candidate.id]
        if free <= 0:
            continue
        take = min(remaining, free)
        target, is_final = advance_part_unit(db, unit=candidate, quantity_pieces=take, user_id=user_id)
        results.append((target, is_final, take))
        remaining -= take
    return results


def consume_defect_fifo(
    db: Session, *, part_id: int, area: str, quantity_pieces: float, user_id: int, reason: str, note: str | None = None,
    lamis_ok: bool | None = None, is_pet: bool | None = None,
) -> list[tuple[PartUnit, float]]:
    """Списать N бракованных штук партий детали part_id, выданных этому
    участку — от самой старой по manufactured_at, тот же принцип FIFO, что
    и у consume_part_units_fifo для готовых деталей (раздел про ревизию
    путей п/ф: раньше партию для брака выбирали вручную — деталь физически
    на участке одна, выбор был лишним шагом, а без него брак вообще не
    списывался с п/ф). Та же поправка на "уже отчитанное"
    (reported_good_pieces_by_unit), что у consume_part_units_fifo — партия,
    уже полностью взятая в good_pieces (но не разделившаяся физически, см.
    docstring там), не должна выглядеть доступной для списания брака.

    В отличие от consume_part_units_fifo, write_off_part_unit сам переводит
    затронутую партию в статус Списан — уже списанная партия сама выпадает
    из кандидатов на следующий раз, никакой отдельной поправки на "уже
    списанное" не нужно.

    Возвращает список (партия, взято_шт) — одна запись на каждую
    затронутую партию. ValueError, если суммарно не хватает — ничего не
    меняется (откат снаружи)."""
    candidates, held = _fifo_candidates(db, part_id=part_id, area=area, lamis_ok=lamis_ok, is_pet=is_pet)
    reported_by_unit = reported_good_pieces_by_unit(db, [c.id for c in candidates])
    free_by_id = {c.id: float(c.quantity_pieces) - reported_by_unit.get(c.id, 0.0) for c in candidates}
    available = sum(v for v in free_by_id.values() if v > 0)
    if available < quantity_pieces:
        part_name = candidates[0].part.name if candidates else db.get(Part, part_id).name
        raise ValueError(
            f"Недостаточно партий детали «{part_name}» на участке для списания брака — доступно {available} шт, нужно {quantity_pieces} шт" + _held_note(held)
        )
    results: list[tuple[PartUnit, float]] = []
    remaining = quantity_pieces
    for candidate in candidates:
        if remaining <= 0:
            break
        free = free_by_id[candidate.id]
        if free <= 0:
            continue
        take = min(remaining, free)
        write_off_part_unit(db, unit=candidate, quantity_pieces=take, reason=reason, user_id=user_id, note=note)
        results.append((candidate, take))
        remaining -= take
    return results


def reserve_part_unit_for_recycle(
    db: Session, *, unit: PartUnit, quantity_pieces: float, reason: str, user_id: int, note: str | None = None
) -> PartUnit:
    """Зарезервировать N штук партии под переработку в другую деталь —
    раздел про переработку брака: та же механика дробления, что у
    write_off_part_unit, но новый статус V_PERERABOTKU (резерв, партия
    физически остаётся на месте — обычно на окутке), не SPISAN
    (окончательная потеря). Забрать резерв в готовую деталь — отдельное
    действие recycle_part_units_fifo ниже."""
    if unit.status == PartUnitStatus.SPISAN:
        raise ValueError("Партия уже списана")
    from_stage_id = unit.stage_id
    target = _split_or_reuse(db, unit, quantity_pieces)
    target.status = PartUnitStatus.V_PERERABOTKU
    record_part_event(
        db,
        unit=target,
        event_type=PartEventType.V_PERERABOTKU,
        user_id=user_id, source_unit_id=unit.id, from_area=unit.area, to_area=target.area,
        quantity_delta=-quantity_pieces,
        from_stage_id=from_stage_id,
        write_off_reason=reason,
        write_off_note=note,
        note=note,
    )
    return target


def reserve_defect_for_recycle_fifo(
    db: Session, *, part_id: int, area: str, quantity_pieces: float, user_id: int, reason: str, note: str | None = None,
    lamis_ok: bool | None = None, is_pet: bool | None = None,
) -> list[tuple[PartUnit, float]]:
    """Зарезервировать N бракованных штук партий детали part_id под
    переработку — альтернатива consume_defect_fifo для случая "В
    переработку" вместо "Списать насовсем" (раздел про переработку
    брака): тот же FIFO по manufactured_at и та же поправка на уже
    отчитанное (reported_good_pieces_by_unit), только вместо
    write_off_part_unit — reserve_part_unit_for_recycle (статус
    V_PERERABOTKU, не SPISAN)."""
    candidates, held = _fifo_candidates(db, part_id=part_id, area=area, lamis_ok=lamis_ok, is_pet=is_pet)
    reported_by_unit = reported_good_pieces_by_unit(db, [c.id for c in candidates])
    free_by_id = {c.id: float(c.quantity_pieces) - reported_by_unit.get(c.id, 0.0) for c in candidates}
    available = sum(v for v in free_by_id.values() if v > 0)
    if available < quantity_pieces:
        part_name = candidates[0].part.name if candidates else db.get(Part, part_id).name
        raise ValueError(
            f"Недостаточно партий детали «{part_name}» на участке для переработки — доступно {available} шт, нужно {quantity_pieces} шт" + _held_note(held)
        )
    results: list[tuple[PartUnit, float]] = []
    remaining = quantity_pieces
    for candidate in candidates:
        if remaining <= 0:
            break
        free = free_by_id[candidate.id]
        if free <= 0:
            continue
        take = min(remaining, free)
        reserved = reserve_part_unit_for_recycle(db, unit=candidate, quantity_pieces=take, reason=reason, user_id=user_id, note=note)
        results.append((reserved, take))
        remaining -= take
    return results


def recycle_part_units_fifo(
    db: Session,
    *,
    source_part_id: int,
    area: str,
    quantity_pieces: float,
    target_part_id: int,
    user_id: int,
    note: str | None = None,
) -> PartUnit:
    """"Переработать в деталь" — действие про переработку брака: забрать
    резерв (V_PERERABOTKU) детали source_part_id по FIFO и заминтить
    новую партию ДРУГОЙ детали (target_part_id) сразу на её этапе
    «Окутка» (пользователь подтвердил: материал физически остаётся на
    окутке и сразу пускается в неё же, минуя склейку/фрезеровку) —
    новая партия рождается сразу Выдан_участку на участке этого этапа,
    готовая к работе, как любая другая партия на окутке.

    Резерв никогда не участвует в good/defect-отчётах (в отличие от
    обычного Выдан_участку), поэтому поправка на "уже отчитанное" здесь
    не нужна — доступно ровно quantity_pieces партий-источников.

    Каждая затронутая партия-источник переходит в Списан (материал в
    этой форме исчерпан) с событием "Переработка" (quantity_delta
    отрицательный, related_part_unit_id → новая партия) — обратная
    ссылка на источники видна в note новой партии текстом (номера +
    количество), не отдельным полем: одна партия может родиться сразу
    из нескольких источников."""
    if source_part_id == target_part_id:
        raise ValueError("Переработка в ту же деталь не имеет смысла")
    target_part = db.get(Part, target_part_id)
    if target_part is None:
        raise ValueError("Целевая деталь не найдена")
    from app.services.operation_roles import film_stage

    okutka_stage = film_stage(target_part.stages)
    if okutka_stage is None:
        raise ValueError(f"У детали «{target_part.name}» нет операции с плёнкой — переработка в неё недоступна")
    if not okutka_stage.area:
        raise ValueError(f"У операции «{okutka_stage.name}» детали «{target_part.name}» не указан участок — настройте маршрут детали")

    candidates = (
        db.query(PartUnit)
        .filter(PartUnit.part_id == source_part_id, PartUnit.area == area, PartUnit.status == PartUnitStatus.V_PERERABOTKU)
        .order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc())
        .all()
    )
    available = sum(float(c.quantity_pieces) for c in candidates)
    if available < quantity_pieces:
        part_name = candidates[0].part.name if candidates else db.get(Part, source_part_id).name
        raise ValueError(
            f"Недостаточно резерва в переработке детали «{part_name}» — доступно {available} шт, нужно {quantity_pieces} шт"
        )

    new_unit = PartUnit(
        part_id=target_part.id,
        quantity_pieces=quantity_pieces,
        stage_id=okutka_stage.id,
        manufactured_at=date.today(),
        status=PartUnitStatus.VYDAN_UCHASTKU,
        area=okutka_stage.area,
        note=note,
        created_by=user_id,
    )
    db.add(new_unit)
    db.flush()

    remaining = quantity_pieces
    source_labels: list[str] = []
    for candidate in candidates:
        if remaining <= 0:
            break
        take = min(remaining, float(candidate.quantity_pieces))
        target = _split_or_reuse(db, candidate, take)
        target.status = PartUnitStatus.SPISAN
        record_part_event(
            db,
            unit=target,
            event_type=PartEventType.PERERABOTKA,
            user_id=user_id,
            quantity_delta=-take,
            related_part_unit_id=new_unit.id, source_unit_id=candidate.id, from_area=candidate.area, to_area=new_unit.area,
            note=note,
        )
        source_labels.append(f"№{target.id} ({take} шт)")
        remaining -= take

    source_note = f"Из резерва переработки: {', '.join(source_labels)}"
    record_part_event(
        db,
        unit=new_unit,
        event_type=PartEventType.PERERABOTKA,
        user_id=user_id,
        quantity_delta=quantity_pieces,
        to_stage_id=okutka_stage.id,
        note=f"{note} — {source_note}" if note else source_note,
    )
    return new_unit


def reported_good_pieces_by_unit(db: Session, unit_ids: list[int]) -> dict[int, float]:
    """Σ good_pieces уже поданных отчётов по каждой партии — раздел про
    учёт п/ф по FIFO, см. docstring consume_part_units_fifo."""
    if not unit_ids:
        return {}
    rows = (
        db.query(ProductionTaskLineReport.part_unit_id, func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0))
        .filter(ProductionTaskLineReport.part_unit_id.in_(unit_ids))
        .group_by(ProductionTaskLineReport.part_unit_id)
        .all()
    )
    return {row[0]: float(row[1]) for row in rows}


def close_exhausted(db: Session, unit_ids, user_id: int) -> int:
    """Пустые партии закрываются сами (19.10): количество 0 или всё уже
    отчитано по отчётам (свободно 0) — статус «Списан», событие
    «Завершение» без количества. Раньше такие партии навсегда висели
    «Выдан участку» с нулём. Возвращает, сколько закрыто."""
    ids = [i for i in set(unit_ids or []) if i]
    if not ids:
        return 0
    db.flush()
    units = db.query(PartUnit).filter(PartUnit.id.in_(ids), PartUnit.status != PartUnitStatus.SPISAN).all()
    reported = reported_good_pieces_by_unit(db, [u.id for u in units])
    closed = 0
    for u in units:
        if u.status == PartUnitStatus.V_PERERABOTKU:
            continue  # резерв под переработку закрывает переработка
        if float(u.quantity_pieces) - reported.get(u.id, 0.0) <= 1e-6:
            u.status = PartUnitStatus.SPISAN
            record_part_event(db, unit=u, event_type=PartEventType.ZAVERSHENIE, user_id=user_id, quantity_delta=0,
                              note="партия израсходована — закрыта автоматически")
            closed += 1
    return closed


def write_off_part_unit(
    db: Session,
    *,
    unit: PartUnit,
    quantity_pieces: float,
    reason: str,
    user_id: int,
    note: str | None = None,
    occurred_at: datetime | None = None,
    task_line_id: int | None = None,
) -> PartUnit:
    if unit.status == PartUnitStatus.SPISAN:
        raise ValueError("Партия уже списана")
    from_stage_id = unit.stage_id
    target = _split_or_reuse(db, unit, quantity_pieces)
    target.status = PartUnitStatus.SPISAN
    record_part_event(
        db,
        unit=target,
        event_type=PartEventType.SPISANIE,
        user_id=user_id,
        quantity_delta=-quantity_pieces,
        from_stage_id=from_stage_id,
        write_off_reason=reason,
        write_off_note=note,
        note=note,
        consumer_line_id=task_line_id, source_unit_id=unit.id, from_area=unit.area,
        occurred_at=occurred_at,
    )
    return target


def return_part_unit(
    db: Session, *, unit: PartUnit, actual_quantity_pieces: float, user_id: int, occurred_at: datetime | None = None
) -> PartUnit:
    """Вернуть партию на склад п/ф, не использовав (или использовав лишь
    частично) — раздел про ревизию путей п/ф: зеркалит `return_unit` у
    плёнки (api/units.py). Статус → На_хранении, area очищается; этап
    (`stage_id`) и место в маршруте НЕ откатываются — партия просто
    физически вернулась, её прогресс по этапам это не отменяет (в
    отличие от advance_part_unit, который двигает её вперёд).

    `actual_quantity_pieces` — сколько реально возвращается (как
    `actual_length_m` у плёнки): может быть меньше `quantity_pieces`,
    если часть физически ушла в дело без отдельного отчёта — разница
    просто фиксируется событием, как есть, без попытки досчитать расход
    (в отличие от `return_unit`, у которого для этого есть отдельная
    привязка к строке задания через ProductionTaskLineReport).

    Верхняя граница — не сырое `quantity_pieces`, а доступное за
    вычетом уже отчитанного (`reported_good_pieces_by_unit`, тот же
    приём, что и в consume_part_units_fifo): партия на последнем этапе,
    уже полностью взятая в отчёт, не уменьшает quantity_pieces (см.
    advance_part_unit) и выглядела бы "доступной" для возврата снова,
    хотя физически возвращать уже нечего."""
    if unit.status != PartUnitStatus.VYDAN_UCHASTKU:
        raise ValueError("Вернуть на склад можно только партию, выданную участку")
    old_quantity = float(unit.quantity_pieces)
    reported = reported_good_pieces_by_unit(db, [unit.id]).get(unit.id, 0.0)
    available = max(0.0, old_quantity - reported)
    if actual_quantity_pieces > available:
        raise ValueError(f"Доступно к возврату {available} шт — вернуть больше нельзя")
    from_area = unit.area
    unit.quantity_pieces = actual_quantity_pieces
    unit.status = PartUnitStatus.NA_KHRANENII
    unit.area = None
    record_part_event(
        db,
        unit=unit,
        event_type=PartEventType.VOZVRAT,
        user_id=user_id,
        quantity_delta=actual_quantity_pieces - old_quantity,
        source_unit_id=unit.id, from_area=from_area, moved_pieces=actual_quantity_pieces,
        occurred_at=occurred_at,
    )
    return unit


def settle_excess_part_unit_at_area(
    db: Session, *, unit: PartUnit, user_id: int, occurred_at: datetime | None = None
) -> PartUnit:
    """Излишек сверх плана строки задания на финальном этапе (окутка и
    т.п.) — раздел про списание готовых п/ф по плану строки задания (см.
    _build_task_line_report): становится обычным доступным остатком
    (На_хранении), но, В ОТЛИЧИЕ от return_part_unit, `area` НЕ
    очищается — для п/ф на последнем этапе участок И ЕСТЬ склад (см.
    докстринг place_part_unit), а не площадка, с которой физически
    возвращаются на настоящий склад. Очистка area здесь сделала бы
    остаток невидимым в разбивке "по участкам" (Остатки п/ф) именно там,
    где он физически лежит."""
    if unit.status != PartUnitStatus.VYDAN_UCHASTKU:
        raise ValueError("Перевести в остаток можно только партию, выданную участку")
    unit.status = PartUnitStatus.NA_KHRANENII
    record_part_event(
        db,
        unit=unit,
        event_type=PartEventType.VOZVRAT,
        user_id=user_id,
        quantity_delta=0,
        occurred_at=occurred_at,
    )
    return unit


def adjust_part_unit(
    db: Session,
    *,
    unit: PartUnit,
    actual_quantity_pieces: float,
    reason: str,
    user_id: int,
    note: str | None = None,
    film_restriction: str | None = None,
    clear_film_restriction: bool = False,
    occurred_at: datetime | None = None,
) -> PartUnit:
    """Формальная корректировка quantity_pieces — раздел про ревизию
    путей плёнки/п/ф: вместо правки истории напрямую в БД (так в этой же
    сессии чинили штрипсы 2115/2324/партии строки «Багет Б-2/М» —
    scp-скрипт, ручной UPDATE, удаление на проде вручную) — поднадзорное
    действие, которое ВСЕГДА добавляет событие, никогда не переписывает
    и не удаляет прошлое. Не завязана на статус — корректировать можно и
    На_хранении, и Выдан_участку, причина обязательна (для аудита, кто и
    почему поправил цифру).

    film_restriction/clear_film_restriction — раздел про совместимость с
    плёнкой: пометку на партии ("ламис"/"с кромкой" и т.п.) можно
    проставить или снять заодно с корректировкой количества, тем же
    событием — clear_film_restriction нужен отдельным флагом, иначе
    "не передали поле" и "явно снять пометку" неразличимы (None в обоих
    случаях)."""
    old_quantity = float(unit.quantity_pieces)
    unit.quantity_pieces = actual_quantity_pieces
    restriction_note = ""
    if clear_film_restriction and unit.film_restriction is not None:
        restriction_note = " (пометка плёнки снята)"
        unit.film_restriction = None
    elif film_restriction is not None and film_restriction != unit.film_restriction:
        restriction_note = f" (пометка плёнки: {film_restriction})"
        unit.film_restriction = film_restriction
    record_part_event(
        db,
        unit=unit,
        event_type=PartEventType.KORREKTIROVKA,
        user_id=user_id,
        quantity_delta=actual_quantity_pieces - old_quantity,
        note=(reason if not note else f"{reason} — {note}") + restriction_note,
        occurred_at=occurred_at,
    )
    close_exhausted(db, [unit.id], user_id)  # скорректировали до нуля — партия закрыта (19.10)
    return unit


def regrade_part_unit(db: Session, *, unit: PartUnit, part_id: int, user_id: int, reason: str, stage_id: int | None = None) -> PartUnit:
    """Пересорт партии п/ф (14.10): партию завели не той деталью — сменить
    деталь, этап — тот же по порядку (или по названию, или выбранный).
    Партия, по которой уже были отчёты, не пересортируется: история
    отчётов осталась бы про другую деталь."""
    if unit.status == PartUnitStatus.SPISAN:
        raise ValueError("Партия списана")
    if not (reason or "").strip():
        raise ValueError("Укажите причину пересорта")
    if part_id == unit.part_id:
        raise ValueError("Деталь та же")
    target = db.get(Part, part_id)
    if target is None:
        raise ValueError("Деталь не найдена")
    if reported_good_pieces_by_unit(db, [unit.id]).get(unit.id) or db.query(ProductionTaskLineReport.id).filter(
        ProductionTaskLineReport.part_unit_id == unit.id
    ).first():
        raise ValueError("По партии уже есть отчёты — пересорт сломает историю; спишите её и заведите заново нужной деталью")
    stages = db.query(PartStage).filter(PartStage.part_id == part_id).order_by(PartStage.sequence_order).all()
    if not stages:
        raise ValueError(f"У детали «{target.name}» нет этапов")
    if stage_id is not None:
        new_stage = next((s for s in stages if s.id == stage_id), None)
        if new_stage is None:
            raise ValueError("Этап не этой детали")
    else:
        cur = unit.stage
        new_stage = next((s for s in stages if s.sequence_order == cur.sequence_order), None) or next(
            (s for s in stages if s.name.strip().lower() == cur.name.strip().lower()), None
        )
        if new_stage is None:
            raise ValueError(f"У детали «{target.name}» нет этапа «{cur.name}» — выберите этап")
    old_name, old_stage = unit.part.name, unit.stage_id
    unit.part_id, unit.stage_id = target.id, new_stage.id
    if unit.production_task_line_id is not None:
        from app.models.production import ProductionTaskLine

        line = db.get(ProductionTaskLine, unit.production_task_line_id)
        if line is not None and line.part_id not in (None, target.id):
            unit.production_task_line_id = None  # метка задания была про другую деталь
    db.flush()
    db.refresh(unit)
    record_part_event(
        db, unit=unit, event_type=PartEventType.KORREKTIROVKA, user_id=user_id, quantity_delta=0,
        from_stage_id=old_stage, to_stage_id=new_stage.id, note=f"Пересорт: {old_name} → {target.name}. {reason.strip()}"[:255],
    )
    return unit


def write_off_part_fifo(
    db: Session,
    *,
    part_id: int,
    quantity_pieces: float,
    reason: str,
    user_id: int,
    area: str | None = None,
    stage_id: int | None = None,
    note: str | None = None,
    occurred_at: datetime | None = None,
) -> list[PartUnit]:
    """Списать N шт детали одним действием (27.10) — с партий по FIFO (старые
    первыми), а не каждую партию отдельно. Охват — по желанию участок и этап.
    Свободно у партии — количество минус отчитанное. Не хватает — ошибка,
    ничего не списывается."""
    db.flush()
    q = db.query(PartUnit).filter(
        PartUnit.part_id == part_id,
        PartUnit.status.in_([PartUnitStatus.NA_KHRANENII, PartUnitStatus.VYDAN_UCHASTKU]),
    )
    if area is not None:
        q = q.filter(PartUnit.area == area)
    if stage_id is not None:
        q = q.filter(PartUnit.stage_id == stage_id)
    units = q.order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc()).all()
    reported = reported_good_pieces_by_unit(db, [u.id for u in units])
    free = {u.id: round(float(u.quantity_pieces) - reported.get(u.id, 0.0), 2) for u in units}
    total = round(sum(max(0.0, v) for v in free.values()), 2)
    if quantity_pieces > total + 1e-9:
        part = db.get(Part, part_id)
        part_name = part.name if part else f"ПФ №{part_id}"
        raise ValueError(
            f"«{part_name}»: на складе числится {total:g} шт, попытка списать {quantity_pieces:g} шт. "
            f"Выполните инвентаризацию или оприходование"
        )
    left, out = float(quantity_pieces), []
    for u in units:
        if left <= 1e-9:
            break
        take = round(min(free[u.id], left), 2)
        if take <= 0:
            continue
        out.append(write_off_part_unit(db, unit=u, quantity_pieces=take, reason=reason, user_id=user_id, note=note, occurred_at=occurred_at))
        db.flush()
        left = round(left - take, 2)
    return out


def write_off_fifo_at_area(db: Session, *, part_id: int, area: str, quantity_pieces: float, user_id: int, note: str) -> float:
    """Списать готовые детали с участка по FIFO (21.10): строку закрыли «всё
    сделано» без отчёта — детали на неё физически ушли, а партии висели на
    участке (остаток п/ф раздувался). Свободно у партии — количество минус
    уже отчитанное. Возвращает, сколько списано (не больше, чем есть)."""
    from app.core.constants import PART_UNIT_AUTO_WRITE_OFF_REASON_CODE

    db.flush()
    units = (
        db.query(PartUnit)
        .filter(PartUnit.part_id == part_id, PartUnit.area == area, PartUnit.status == PartUnitStatus.VYDAN_UCHASTKU)
        .order_by(PartUnit.created_at, PartUnit.id)
        .all()
    )
    reported = reported_good_pieces_by_unit(db, [u.id for u in units])
    left, done = float(quantity_pieces), 0.0
    for u in units:
        if left <= 1e-9:
            break
        free = round(float(u.quantity_pieces) - reported.get(u.id, 0.0), 2)
        take = round(min(free, left), 2)
        if take <= 0:
            continue
        write_off_part_unit(db, unit=u, quantity_pieces=take, reason=PART_UNIT_AUTO_WRITE_OFF_REASON_CODE, user_id=user_id, note=note)
        db.flush()
        left -= take
        done += take
    return round(done, 2)


def transfer_part_units_to_area(
    db: Session,
    *,
    part_id: int,
    quantity_pieces: float,
    target_area: str,
    user_id: int,
    occurred_at: datetime | None = None,
    note: str | None = None,
) -> list[PartUnit]:
    """Переместить N шт деталей со склада (На_хранении) или участка ПФ на целевой участок цеха по FIFO."""
    db.flush()
    # 1. Сначала берём партии со склада (На_хранении) без привязки к участку или с других участков
    q_storage = (
        db.query(PartUnit)
        .filter(
            PartUnit.part_id == part_id,
            PartUnit.status == PartUnitStatus.NA_KHRANENII,
            or_(PartUnit.area.is_(None), PartUnit.area != target_area),
        )
        .order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc())
        .all()
    )
    # 2. Если на центральном складе не хватает, берём партии на хранении целевого участка
    q_storage_target = (
        db.query(PartUnit)
        .filter(
            PartUnit.part_id == part_id,
            PartUnit.status == PartUnitStatus.NA_KHRANENII,
            PartUnit.area == target_area,
        )
        .order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc())
        .all()
    )
    # 3. Берём партии с участков производства ПФ и других участков (где area != target_area)
    q_other = (
        db.query(PartUnit)
        .filter(
            PartUnit.part_id == part_id,
            PartUnit.status == PartUnitStatus.VYDAN_UCHASTKU,
            PartUnit.area != target_area,
        )
        .order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc())
        .all()
    )
    # 4. Если требуется подтвердить/оформить выдачу партий, переведённых на этап целевого участка
    # (например, переведённых с участка склейки/производства ПФ через advance_part_unit)
    q_same_area = (
        db.query(PartUnit)
        .filter(
            PartUnit.part_id == part_id,
            PartUnit.status == PartUnitStatus.VYDAN_UCHASTKU,
            PartUnit.area == target_area,
        )
        .order_by(PartUnit.manufactured_at.asc(), PartUnit.id.asc())
        .all()
    )
    candidate_units = q_storage + q_storage_target + q_other + q_same_area
    reported = reported_good_pieces_by_unit(db, [u.id for u in candidate_units])
    free = {u.id: round(float(u.quantity_pieces) - reported.get(u.id, 0.0), 2) for u in candidate_units}
    total_avail = round(sum(max(0.0, v) for v in free.values()), 2)
    part = db.get(Part, part_id)
    if quantity_pieces > total_avail + 1e-9:
        part_name = part.name if part else f"ПФ №{part_id}"
        raise ValueError(
            f"«{part_name}»: доступно для перемещения только {total_avail:g} шт, "
            f"попытка передать на участок {quantity_pieces:g} шт. "
            f"Сначала оприходуйте (выпустите) недостающие детали."
        )
    matching_stage = (
        next((s for s in sorted(part.stages, key=lambda x: x.sequence_order) if s.area == target_area), None)
        if part and part.stages
        else None
    )
    left, out = float(quantity_pieces), []
    for u in candidate_units:
        if left <= 1e-9:
            break
        take = round(min(free[u.id], left), 2)
        if take <= 0:
            continue
        from_cell, from_area, from_stage_id = u.location_code, u.area, u.stage_id
        target = _split_or_reuse(db, u, take)
        target.status = PartUnitStatus.VYDAN_UCHASTKU
        target.area = target_area
        target.location_code = None
        if matching_stage:
            target.stage_id = matching_stage.id
        if note:
            target.note = f"{target.note or ''} {note}".strip()
        record_part_event(
            db,
            unit=target,
            event_type=PartEventType.VYDACHA_UCHASTKU,
            user_id=user_id,
            quantity_delta=take,
            from_cell=from_cell, from_area=from_area, to_area=target_area, source_unit_id=u.id,
            from_stage_id=from_stage_id, to_stage_id=target.stage_id,
            occurred_at=occurred_at or datetime.now(),
        )
        out.append(target)
        db.flush()
        left = round(left - take, 2)
    return out


def produce_part_units_quick(
    db: Session,
    *,
    part_id: int,
    quantity_pieces: float,
    user_id: int,
    stage_id: int | None = None,
    transfer_to_area: str | None = None,
    note: str | None = None,
    manufactured_at: date | None = None,
    film_restriction: str | None = None,
) -> PartUnit:
    """Быстрый выпуск партии полуфабрикатов мастером с опциональным моментальным перемещением на участок."""
    part = db.get(Part, part_id)
    if part is None:
        raise ValueError(f"Деталь #{part_id} не найдена")
    unit = mint_part_unit(
        db,
        part=part,
        quantity_pieces=quantity_pieces,
        user_id=user_id,
        stage_id=stage_id,
        note=note or "Выпуск полуфабрикатов",
        manufactured_at=manufactured_at or date.today(),
        film_restriction=film_restriction,
    )
    if transfer_to_area:
        unit.status = PartUnitStatus.VYDAN_UCHASTKU
        unit.area = transfer_to_area
        unit.location_code = None
        record_part_event(
            db,
            unit=unit,
            event_type=PartEventType.VYDACHA_UCHASTKU,
            user_id=user_id,
            quantity_delta=quantity_pieces,
            occurred_at=datetime.now(),
        )
        db.flush()
    else:
        unit.status = PartUnitStatus.NA_KHRANENII
        unit.area = None
        db.flush()
    return unit
