"""Движения полуфабрикатов и строки выпуска по затронутым партиям."""

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.constants import PART_UNIT_AUTO_WRITE_OFF_REASON_CODE
from app.models.dictionaries import Color, Material, Part
from app.models.part_units import PartUnit, PartUnitStatus
from app.models.production import ProductionTaskLine, ProductionTaskLineReport
from app.models.users import User
from app.schemas.production import ProductionTaskLineReportCreate
from app.services.film_check import is_lamis_film, is_pet_film, is_stoevaya_mk
from app.services.laminated import can_laminate, laminated_excess
from app.services.pf_demand import check_foreign_reserve
from app.services.part_units import (
    advance_part_unit,
    consume_defect_fifo,
    consume_part_units_fifo,
    reserve_defect_for_recycle_fifo,
    settle_excess_part_unit_at_area,
    strip_film_defect_fifo,
    write_off_part_unit,
)


def build_part_reports(
    db: Session, line: ProductionTaskLine, payload: ProductionTaskLineReportCreate,
    user: User,
) -> list[ProductionTaskLineReport] | None:
    """Провести движения ПФ. None означает, что выпуск нужно записать обычным отчётом."""
    line_id = line.id
    # Раздел про физический учёт деталей (пилот: окутка царговых) —
    # необязательно (в отличие от рулона выше): не у каждой детали ещё
    # настроены этапы, участок продолжает работать без партии, пока цех не
    # донастроит справочник. Раздел про связь этапов с участками — партия
    # переезжает между РАЗНЫМИ заданиями по мере продвижения по этапам (у
    # каждого участка своё), её production_task_line_id так и остаётся
    # указывать на задание, где она родилась; годной для отчёта партия
    # считается по физическому месту — она должна быть выдана ИМЕННО этому
    # участку (тому же, что и у строки задания), не обязательно этой строке.
    # Раздел про ревизию путей п/ф — part_unit_id клиента оставлен только
    # для обратной совместимости (деталь без настроенных этапов/прямой
    # вызов API в обход текущего фронта, тот же приём, что уже есть для
    # good_pieces ниже): текущий интерфейс партию для брака больше не
    # предлагает выбирать вручную вовсе — деталь на участке одна, брак
    # списывается по FIFO так же, как приходуются готовые (см.
    # consume_defect_fifo).
    part_unit = None
    if payload.part_unit_id is not None:
        part_unit = db.get(PartUnit, payload.part_unit_id)
        if (
            part_unit is None
            or part_unit.area != line.task.area
            or part_unit.status != PartUnitStatus.VYDAN_UCHASTKU
        ):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Партия п/ф не найдена среди выданных этому участку")
    if payload.defect_pieces > 0 and not payload.defect_reason:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Укажите причину брака")

    # Раздел про учёт п/ф по FIFO — для готовых деталей партия больше не
    # выбирается вручную: если у детали настроены этапы, расходуем от
    # самой старой партии по дате изготовления (consume_part_units_fifo),
    # part_unit_id клиента для good_pieces игнорируется. Брак — по-прежнему
    # вручную (part_unit выше, уже проверенный). fifo_results — одна
    # запись на каждую тронутую партию (обычно одна, несколько — если
    # одной не хватило на весь good_pieces); каждая становится своей
    # строкой ProductionTaskLineReport ниже.
    #
    # has_part_unit_stock — этапы у детали настроены в справочнике много
    # где (массовая настройка на все детали разом), но реально партии
    # п/ф через "Учёт п/ф" заводят не по каждой: если для этой детали на
    # этом участке НЕТ вообще ни одной партии, это значит физический
    # учёт п/ф тут ещё не ведётся (не "партии кончились") — считаем как
    # деталь без этапов, отчёт обычный, без FIFO. Если хотя бы одна
    # партия есть, но её не хватает на весь good_pieces — это уже
    # настоящая нехватка, ошибка оправдана.
    # Раздел про единую номенклатуру — по ссылке, а не по тексту названия;
    # запасной вариант по названию — для строк, где ссылки ещё нет.
    part = db.get(Part, line.part_id) if line.part_id else None
    if part is None and line.part_name:
        part = db.query(Part).filter(Part.name == line.part_name).first()
    # Строка без плёнки и без операции (упаковка и т.п.) — просто счёт штук,
    # партии п/ф двигает только строка с операцией техкарты (выше).
    has_part_unit_stock = (
        line.material_id is not None
        and part is not None
        and part.stages
        and db.query(PartUnit.id)
        .filter(PartUnit.part_id == part.id, PartUnit.area == line.task.area, PartUnit.status == PartUnitStatus.VYDAN_UCHASTKU)
        .first()
        is not None
    )
    # Раздел про общий штрипс/доп. рулон на ту же строку — синтетический
    # good_pieces такого отчёта (counts_toward_line=false) НЕ означает
    # "стало на столько-то готовых деталей больше" — это подгонка под
    # указанный вручную остаток конкретного рулона в метрах, те же самые
    # детали уже засчитаны основным отчётом. Без этой проверки FIFO
    # расходовал бы партию п/ф ЕЩЁ РАЗ на те же самые физические детали
    # (задвоение расхода партии вплоть до "недостаточно партий").
    fifo_results: list[tuple[PartUnit, bool, float]] = []
    # Партии «после снятия плёнки» (пометка «Ламис») — только в строки с
    # плёнкой «Ламис» (всё, кроме ПЭТ и полипропилена, 14.10), и там первыми; у строки без плёнки — как раньше.
    # Для ПЭТ-плёнок — мягкий приоритет партий с пометкой ПЭТ, для стандартных плёнок — стандартных партий.
    lamis_ok: bool | None = None
    is_pet: bool | None = None
    if line.color_id is not None or line.material_id is not None:
        mat = db.get(Material, line.material_id) if line.material_id else None
        col = db.get(Color, line.color_id) if line.color_id else None
        if col is not None:
            lamis_ok = is_lamis_film(mat, col)
        if part and is_stoevaya_mk(part.name):
            is_pet = is_pet_film(mat.name if mat else None, col.name if col else None)
    if payload.defect_pieces > 0 and payload.defect_disposition == "snyat" and not has_part_unit_stock:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Снять плёнку можно у детали, которая учитывается партиями на участке — здесь брак только списать",
        )
    # Резерв п/ф под другие задания цеха не расходуется (годные и брак).
    if has_part_unit_stock and payload.counts_toward_line:
        try:
            check_foreign_reserve(
                db, part_id=part.id, quantity=payload.good_pieces + payload.defect_pieces, task_id=line.task_id
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    if payload.good_pieces > 0 and has_part_unit_stock and payload.counts_toward_line:
        try:
            fifo_results = consume_part_units_fifo(
                db, part_id=part.id, area=line.task.area, quantity_pieces=payload.good_pieces, user_id=user.id,
                lamis_ok=lamis_ok, is_pet=is_pet,
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    elif payload.good_pieces > 0 and part_unit is not None and payload.counts_toward_line:
        # Совместимость: явный part_unit_id для готовых деталей у детали
        # без настроенных этапов (или прямой вызов API в обход текущего
        # фронта) — раньше это был единственный путь, оставляем рабочим.
        try:
            _, is_final = advance_part_unit(db, unit=part_unit, quantity_pieces=payload.good_pieces, user_id=user.id)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
        fifo_results = [(part_unit, is_final, payload.good_pieces)]

    # Раздел про списание готовых п/ф по плану строки задания — партия,
    # дошедшая до последнего этапа (is_final), раньше молча оставалась
    # висеть Выдан_участку навсегда (advance_part_unit не меняет статус
    # на терминальном переходе — см. его докстрину). Теперь: ровно план
    # строки (line.quantity_pieces) авто-списывается системной причиной
    # (партия физически ушла под это задание), а всё сверх плана
    # переводится в обычный доступный остаток (На_хранении, не
    # размещено, но участок НЕ сбрасывается — см. settle_excess_part_
    # unit_at_area: участок и есть склад для готовых п/ф).
    #
    # Раздел про порядок обработки внутри ОДНОГО payload'а — этот блок
    # обязан идти СРАЗУ после расхода "хороших", до обработки брака ниже:
    # тронутые тут партии (списанные/переведённые в На_хранении) должны
    # выпасть из кандидатов на брак ДО того, как consume_defect_fifo/
    # reserve_defect_for_recycle_fifo сделают свой собственный запрос (там
    # фильтр по статусу VYDAN_UCHASTKU) — иначе брак может выбрать ТУ ЖЕ
    # партию, которую уже полностью списал этот блок, и получить "Партия
    # уже списана" на объекте, который здесь уже мутировали.
    #
    # processed_fifo_results заменяет fifo_results для построения строк
    # отчёта ниже — партия, которую эта проводка разделила на списанную и
    # излишек, должна дать ДВЕ строки ProductionTaskLineReport (по одной
    # на каждый реально затронутый part_unit_id, тот же приём, что уже
    # используется для defect_fifo_results/нескольких партий одного
    # прихода). Если строить одну строку на исходный pu.id со старым
    # taken — reported_good_pieces_by_unit для этого id разошлась бы с
    # его новым (уменьшённым) quantity_pieces и сломала бы будущий FIFO
    # по этой же партии (появилась бы отрицательная "свободная" величина).
    #
    # already_counted — сколько по этой строке уже засчитано ДО этого
    # payload (та же агрегация, что использует сводка строки задания,
    # см. _task_line_out/_line_reports_agg выше), running растёт по мере
    # обработки каждой затронутой партии этого же payload.
    processed_fifo_results: list[tuple[PartUnit, bool, float]] = []
    # Партии-излишки этого отчёта (ушли «на хранение» сверх плана строки).
    # Строка отчёта за излишек — это ВЫПУСК этой партии, а не её расход:
    # к партии она не привязывается (part_unit_id = None, связь — в
    # заметке), иначе reported_good_pieces_by_unit вычитал бы её и излишек
    # выглядел бы израсходованным (доступно 0 — ошибка до 25.09).
    excess_unit_ids: set[int] = set()
    # Строка с плёнкой по детали без плёнки: излишек уходит в «деталь · декор».
    to_laminated = bool(line.material_id and line.color_id and payload.counts_toward_line and can_laminate(db, part))
    if fifo_results:
        already_counted = float(
            db.query(func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0))
            .filter(
                ProductionTaskLineReport.task_line_id == line_id,
                ProductionTaskLineReport.counts_toward_line.is_(True),
            )
            .scalar()
        )
        running = already_counted
        plan = float(line.quantity_pieces)
        for pu, is_final, taken in fifo_results:
            if not is_final:
                processed_fifo_results.append((pu, is_final, taken))
                continue
            budget = max(0.0, plan - running)
            write_off_amount = min(taken, budget)
            excess_amount = taken - write_off_amount
            running += taken
            if write_off_amount > 0:
                wo_unit = write_off_part_unit(
                    db,
                    unit=pu,
                    quantity_pieces=write_off_amount,
                    reason=PART_UNIT_AUTO_WRITE_OFF_REASON_CODE,
                    user_id=user.id,
                    note=f"Автосписание по строке задания №{line_id}",
                )
                processed_fifo_results.append((wo_unit, True, write_off_amount))
            if excess_amount > 0 and to_laminated:
                # Окутанный излишек — в остаток позицией «деталь · декор»,
                # а не той же деталью без цвета (services/laminated.py).
                lam_unit = laminated_excess(
                    db, base_part=part, material_id=line.material_id, color_id=line.color_id, area=line.task.area,
                    quantity_pieces=excess_amount, user_id=user.id, task_line_id=line_id, bare_unit=pu,
                )
                processed_fifo_results.append((lam_unit, True, excess_amount))
                excess_unit_ids.add(lam_unit.id)
            elif excess_amount > 0:
                settle_excess_part_unit_at_area(db, unit=pu, user_id=user.id)
                processed_fifo_results.append((pu, True, excess_amount))
                excess_unit_ids.add(pu.id)
    elif to_laminated and payload.good_pieces > 0:
        # Деталь без плёнки партиями тут не учитывается (погонаж и т.п.) —
        # излишек сверх плана строки рождается сразу партией «деталь · декор».
        already = float(
            db.query(func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0))
            .filter(ProductionTaskLineReport.task_line_id == line_id, ProductionTaskLineReport.counts_toward_line.is_(True))
            .scalar()
        )
        plan = float(line.quantity_pieces)
        excess = max(0.0, already + payload.good_pieces - plan) - max(0.0, already - plan)
        if excess > 0:
            laminated_excess(
                db, base_part=part, material_id=line.material_id, color_id=line.color_id, area=line.task.area,
                quantity_pieces=excess, user_id=user.id, task_line_id=line_id,
            )

    # Раздел про строки отчёта для "хороших" — собираются и добавляются в
    # сессию ЗДЕСЬ, сразу после расхода "хороших" и ДО обработки брака
    # ниже (не вместе со строками брака в конце, как раньше) по двум
    # причинам разом:
    #   1) Раздел про autoflush=False (app/db/session.py) — без явного
    #      flush ниже запрос consume_defect_fifo/reserve_defect_for_
    #      recycle_fifo увидел бы в БД ЕЩЁ старый статус Выдан_участку у
    #      партии, которую только что списал/перевёл в На_хранении блок
    #      выше (сам SQL-запрос идёт мимо identity map) и повторно выбрал
    #      бы её кандидатом — ValueError "Партия уже списана" на объекте,
    #      уже мутированном в памяти этим же циклом (реальный случай на
    #      проде, воспроизведён и исправлен).
    #   2) Более общая и более старая гонка (существовала ДО этой правки,
    #      независимо от неё): reported_good_pieces_by_unit (см.
    #      consume_defect_fifo/consume_part_units_fifo, services/part_
    #      units.py) считает "уже отчитанное" по СТРОКАМ ProductionTaskLine
    #      Report в БД — если строки good_pieces не вставлены и не
    #      сброшены ДО того, как FIFO брака сделает свой запрос "сколько
    #      свободно" по той же самой партии, где good ЦЕЛИКОМ (полное
    #      совпадение, advance_part_unit намеренно не уменьшает quantity_
    #      pieces на терминальном переходе) забрал уже ВСЁ — брак увидит
    #      партию как полностью свободную ЕЩЁ РАЗ и по-настоящему заберёт
    #      с неё лишнее (не ошибка, а тихая порча остатка). Обнаружено по
    #      факту на прод-данных (партии №505/№653 — carry-over расхождение
    #      quantity_pieces с суммой good по отчётам на 1 и 5 шт
    #      соответственно, из периода ДО всех правок этой сессии).
    good_reports: list[ProductionTaskLineReport] = [
        ProductionTaskLineReport(
            task_line_id=line_id,
            assignment_id=payload.assignment_id,
            material_unit_id=payload.material_unit_id,
            part_unit_id=None if pu.id in excess_unit_ids else pu.id,
            good_pieces=taken,
            defect_pieces=0,
            note=f"излишек сверх плана → партия №{pu.id}" if pu.id in excess_unit_ids else None,
            reported_by=user.id,
            counts_toward_line=is_final,
        )
        for pu, is_final, taken in processed_fifo_results
    ]
    if good_reports:
        db.add_all(good_reports)
        db.flush()

    # Раздел про ревизию путей п/ф — брак списывается по FIFO так же, как
    # приходуются готовые детали выше (было: партию для брака выбирал
    # вручную мастер — деталь физически на участке одна, выбор был лишним
    # шагом; не выбрал — брак вообще не списывался с п/ф).
    defect_fifo_results: list[tuple[PartUnit, float]] = []
    if payload.defect_pieces > 0 and has_part_unit_stock:
        # Раздел про переработку брака — "pererabotka" резервирует брак
        # (статус В_переработку) вместо необратимого списания; забрать
        # резерв в готовую деталь можно позже отдельным действием
        # "Переработать в деталь". Обе ветки — тот же FIFO по
        # manufactured_at, отличается только конечный статус партии.
        # «snyat» — плёнку сняли: деталь остаётся на окутке с пометкой «Ламис».
        consume_fn = {
            "pererabotka": reserve_defect_for_recycle_fifo,
            "snyat": strip_film_defect_fifo,
        }.get(payload.defect_disposition, consume_defect_fifo)
        try:
            defect_fifo_results = consume_fn(
                db,
                part_id=part.id,
                area=line.task.area,
                quantity_pieces=payload.defect_pieces,
                user_id=user.id,
                reason=payload.defect_reason,
                note=payload.note,
                lamis_ok=lamis_ok,
                is_pet=is_pet,
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    elif part_unit is not None and payload.defect_pieces > 0:
        # Совместимость: явный part_unit_id у детали без настроенных
        # этапов (или прямой вызов API в обход текущего фронта).
        try:
            write_off_part_unit(
                db,
                unit=part_unit,
                quantity_pieces=payload.defect_pieces,
                reason=payload.defect_reason,
                user_id=user.id,
                note=payload.note,
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
        defect_fifo_results = [(part_unit, payload.defect_pieces)]

    # Раздел про окутку в 2 захода — good_pieces с part_unit считается
    # "готовым" для остатка СТРОКИ ЗАДАНИЯ (counts_toward_line) только
    # если партия дошла до последнего этапа (is_final). Промежуточный
    # переход (деталь физически ещё не готова) двигает партию по этапам
    # и по-прежнему учитывается в расходе рулона (compute_unit_consumed_
    # length_m и has_report в return_unit не фильтруют по
    # counts_toward_line), но не уменьшает "нужно ещё" по заданию.
    reports: list[ProductionTaskLineReport] = list(good_reports)
    if fifo_results or defect_fifo_results:
        # Раздел про ревизию путей п/ф — одна строка ProductionTaskLineReport
        # на каждую затронутую списанием партию (обычно одна, несколько —
        # если брака больше, чем в самой старой партии, см. consume_defect_
        # fifo), а не одна строка на весь payload.defect_pieces сразу.
        for pu, taken in defect_fifo_results:
            reports.append(
                ProductionTaskLineReport(
                    task_line_id=line_id,
                    assignment_id=payload.assignment_id,
                    material_unit_id=payload.material_unit_id,
                    part_unit_id=pu.id,
                    good_pieces=0,
                    defect_pieces=taken,
                    defect_reason=payload.defect_reason,
                    note=payload.note,
                    reported_by=user.id,
                    counts_toward_line=True,
                )
            )
    else:
        return None
    db.add_all(reports)
    db.flush()
    return reports
