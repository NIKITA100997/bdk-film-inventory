"""Проверки складских единиц, общие для размещения, выдачи и раскроя."""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from app.core.constants import WIDTH_TOLERANCE_MM
from app.models.areas import Area
from app.models.dictionaries import MaterialSku
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.units import MaterialUnit
from app.services.placement import rule_matches, rules_for_location
from app.services.production import calc_default_strip_width
from app.services.width_analogs import equivalent_widths


def validate_matches_task_line(
    db: Session,
    task_line_id: int,
    sku: MaterialSku,
    width_mm: float,
    *,
    allow_strip_width_override: bool = False,
    allow_material_override: bool = False,
    linking_issued_unit: bool = False,
) -> None:
    """Строгое соответствие плёнки строке задания (раздел про строгую
    выдачу) — склад не может выдать не ту номенклатуру/ширину, что
    требует конкретная строка задания, даже если оператор вручную поменял
    поля после автоподстановки на фронте. И ширина, и материал — пока идёт
    тестирование размеров и не хватает нужной номенклатуры на складе,
    разрешаем поправить прямо здесь (allow_strip_width_override/
    allow_material_override, из override_strip_width/override_material на
    запросе + права production_tasks.manage у вызывающего) вместо отказа:
    запоминаем исправление в самой строке задания, чтобы следующая
    выдача/резка по этой же строке не упёрлась в то же расхождение снова —
    см. sync_part_to_task_lines для похожего сценария со стороны
    справочника деталей."""
    line = db.get(ProductionTaskLine, task_line_id)
    if line is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Строка задания не найдена")
    if line.material_id is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Строка задания без плёнки — рулон на неё не выдаётся")
    different_material = (sku.material_id, sku.color_id) != (line.material_id, line.color_id)
    different_thickness = sku.thickness_id != line.thickness_id
    if different_material or (different_thickness and not linking_issued_unit):
        if not allow_material_override:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Плёнка не соответствует материалу строки задания")
        line.material_id = sku.material_id
        line.color_id = sku.color_id
        line.thickness_id = sku.thickness_id
    expected_w = (
        float(line.strip_width_mm)
        if line.strip_width_mm is not None
        else calc_default_strip_width(line.part_name, float(line.width_mm))
    )
    # Раздел про аналоги ширин при выдаче — ширина из той же вручную
    # заведённой группы аналогов (290/285/287мм и т.п.) принимается как
    # соответствие БЕЗ allow_strip_width_override и БЕЗ мутации
    # line.strip_width_mm: в отличие от настоящего override (админ говорит
    # "теперь у этой строки другая ширина навсегда"), аналог — разовая
    # взаимозаменяемая замена, официальная ширина строки не меняется.
    #
    # Раздел про допуск по ширине штрипса — тем же способом (без override
    # и без мутации line.strip_width_mm) принимается любое расхождение в
    # пределах ±WIDTH_TOLERANCE_MM, не только явно заведённый аналог:
    # живой случай — привязку задним числом не давало сделать из-за пары
    # мм расхождения, для которой аналог никто не заводил.
    task = db.get(ProductionTask, line.task_id)
    area = db.get(Area, task.area) if task and task.area else None
    configured = area.film_issue_width_tolerance_mm if area else None
    tolerance = float(configured) if configured is not None else WIDTH_TOLERANCE_MM
    if linking_issued_unit:
        tolerance = max(tolerance, 15.0)
    if area and area.film_cut_on_site:
        # плёнку режут на участке — выдаётся рулон любой ширины, но не уже детали
        if width_mm + tolerance < float(line.width_mm or 0):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Рулон уже детали: деталь {float(line.width_mm):g} мм, рулон {width_mm:g} мм",
            )
        return
    if (
        abs(width_mm - expected_w) > tolerance
        and width_mm not in equivalent_widths(db, expected_w)
    ):
        if not allow_strip_width_override:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ширина не соответствует строке задания: нужно {expected_w} мм, запрошено {width_mm} мм",
            )
        line.strip_width_mm = width_mm


def validate_zone_rule(db: Session, location_code: str | None, sku: MaterialSku) -> None:
    """Правило зонирования на конкретном адресе — не только подсказка для
    автоподбора, но и ограничение при явном вводе адреса руками (раздел
    про начальные остатки — до этой проверки можно было поставить любую
    плёнку на полку, закреплённую правилом за другой). Полки без единого
    правила остаются открытой зоной — ограничение только там, где правило
    реально задано и ни одно не подходит."""
    if not location_code:
        return
    rules = rules_for_location(db, location_code)
    if rules and not any(rule_matches(r, sku) for r in rules):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Полка {location_code} закреплена правилом зонирования за другой плёнкой",
        )


def get_storable_unit(db: Session, unit_id: int, *, for_update: bool = True) -> MaterialUnit:
    q = db.query(MaterialUnit).filter(MaterialUnit.id == unit_id)
    if for_update:
        q = q.with_for_update()
    unit = q.first()
    if unit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Единица не найдена")
    return unit
