import re
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, joinedload

from app.core.constants import PART_UNIT_AUTO_WRITE_OFF_REASON_CODE
from app.core.security import get_current_user, get_permission_codes, require_permission
from app.db.session import get_db
from app.models.areas import Area
from app.models.sites import Site
from app.models.dictionaries import Color, Material, MaterialSku, Part, PartStage, Thickness
from app.models.units import MaterialUnit, UnitStatus
from app.models.part_units import PartUnit, PartUnitStatus
from app.models.production import (
    ProductionLine,
    ProductionTask,
    ProductionTaskLine,
    ProductionTaskLineAssignment,
    ProductionTaskLineSource,
    ProductionTaskLineReport,
    ProductModel,
    ProductModelPart,
)
from app.models.users import User
from app.schemas.production import (
    TaskCardOrderOut,
    TaskCardOut,
    JobCardOut,
    TaskCardReportOut,
    AreaOperationOut,
    OperationTaskCreate,
    BlankDemandLineOut,
    BlankPlanBlockOut,
    BlankPlanParsedLineOut,
    BlankPlanParseResultOut,
    BorrowableUnitOut,
    NaryadParsedLineOut,
    NaryadParseResultOut,
    NaryadResolveIn,
    ProductionLineCreate,
    ProductionLineOut,
    ProductionLineUpdate,
    ProductionTaskLineAssignmentCreate,
    ProductionTaskLineAssignmentOut,
    ProductionTaskLineIssuedUnitOut,
    ProductionTaskLineSpecUpdate,
    ProductionTaskLineOut,
    ProductionTaskLineReportCreate,
    ProductionTaskLineReportOut,
    ProductionTaskManualCreate,
    ProductionTaskOut,
    ProductModelCreate,
    ProductModelOut,
    ProductModelPartCreate,
    ProductModelPartOut,
    ProductModelUpdate,
)
from app.schemas.deletion_requests import DeleteResultOut
from app.services.components import sync_bom_components
from app.services.area_tasks import apply_report_to_part_units, validate_line_stage
from app.services.shield_sanding import skipped_sanding_lines, untracked_sanding
from app.services.film_check import film_warnings, is_lamis_film, is_pet_film, is_stoevaya_mk
from app.services.laminated import can_laminate, laminated_excess
from app.models.production import PlanSlot
from app.models.production_orders import ProductionOrder
from app.services.pf_demand import check_foreign_reserve
from app.services.production_orders import (
    OrderError,
    attach_tasks_to_order,
    complete_tasks,
    consume_components_at_operation,
    sync_task_order,
)
from app.services.deletion_requests import request_deletion
from app.services.dictionaries import find_or_create_employees, find_or_create_material_color_thickness, task_lines_with_progress
from app.services.blank_plan_import import enrich_blank_plan_blocks, parse_blank_plan_xlsx_bytes
from app.services.naryad_import import enrich_naryad_lines, parse_naryad_xls_bytes
from app.services.areas import cuts_film_on_site, resolve_task_site
from app.services.plan_fact import fetch_issued_length_by_task_line
from app.services.part_units import (
    advance_part_unit,
    consume_defect_fifo,
    consume_part_units_fifo,
    reserve_defect_for_recycle_fifo,
    settle_excess_part_unit_at_area,
    strip_film_defect_fifo,
    write_off_part_unit,
)
from app.services.production import (
    BlankDemandInputLine,
    BlankSupplyInputLine,
    GroupShortfallLine,
    aggregate_blank_demand,
    calc_default_strip_width,
    compute_remaining_length_m,
    compute_remaining_pieces,
    compute_shortfall_length_m,
    compute_unit_consumed_length_m,
    distribute_group_shortfall,
)
from app.services.width_analogs import equivalent_widths
from app.services.finished_goods import receive_from_report

router = APIRouter(tags=["production"])

# Пилот: окутка царговых (раздел про производственные задания) — модели
# продукции/BOM и сами задания заводит начальник цеха, та же по духу
# зона ответственности, что и orders.plan (строки потребности заказа).
manage_production = require_permission("production_tasks.manage")
# Отчёт о факте производства/браке (раздел про брак в производстве) —
# начальник участка (уже смотрит задания своего участка) или начальник
# цеха.
report_production = require_permission("production_tasks.manage", "production_tasks.report")
# Раздел про аудит прав — чтение заданий/линий/моделей раньше проверяло
# только валидный вход (get_current_user), без единого права: любой
# авторизованный (хоть продажник с sales_calculator.view) видел все задания
# всех участков напрямую через API, "видит только своё" было исключительно
# фильтром в браузере. production_tasks.view — единственное право без
# доступа к manage/report, поэтому для него дополнительно скопируем
# видимость до user.area прямо в запросе (см. _require_task_access ниже).
view_production = require_permission("production_tasks.manage", "production_tasks.report", "production_tasks.view")
# Модели продукции (BOM) — геометрия деталей без цвета/цены, ничего не
# раскрывает про реальные заказы/задания, поэтому продажнику (раздел про
# калькулятор заказа — расход плёнки на заказ по BOM модели) можно читать
# наравне с производством, в отличие от view_production выше.
view_product_models = require_permission(
    "production_tasks.manage", "production_tasks.report", "production_tasks.view", "sales_calculator.view"
)
# Список заданий отдельно ещё и от units.issue — склад читает те же задания
# на "Выдаче участку" (Issue.tsx), чтобы знать, что кроить/выдавать; складская
# роль по своей сути не привязана к одному участку производства (в отличие
# от production_tasks.report/.view), поэтому не сужается по user.area.
view_tasks = require_permission("production_tasks.manage", "production_tasks.report", "production_tasks.view", "units.issue")

def _can_see_all_areas(user: User) -> bool:
    from app.core.security import sees_all_areas

    return sees_all_areas(user)


def _require_own_area(user: User, area: str | None) -> None:
    """Создать задание можно только на свой участок, если нет права
    «Задания всех участков» (14.10)."""
    if not _can_see_all_areas(user) and area != user.area:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Задание можно поставить только на свой участок")


def _guard_task(db: Session, user: User, task_id: int) -> None:
    task = db.get(ProductionTask, task_id)
    if task is not None:
        _require_task_access(user, task)


def _require_task_access(user: User, task: ProductionTask) -> None:
    if _can_see_all_areas(user) or task.area == user.area:
        return
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")


def _require_task_view(db: Session, user: User, task: ProductionTask) -> None:
    """Просмотр задания: своё/любое (как _require_task_access) либо
    связанное с заданием своего участка — окутка ↔ её п/ф (мастеру окутки
    надо видеть, где его п/ф, мастеру п/ф — для какой окутки он делает).
    Только просмотр: отчёты и правки проверяют _require_task_access."""
    if _can_see_all_areas(user) or task.area == user.area:
        return
    if user.area:
        if task.for_task_id is not None:
            parent = db.get(ProductionTask, task.for_task_id)
            if parent is not None and parent.area == user.area:
                return
        if db.query(ProductionTask.id).filter(ProductionTask.for_task_id == task.id, ProductionTask.area == user.area).first():
            return
        from app.services.defect_replacements import related_tasks

        origin, replacements = related_tasks(db, {line.id for line in task.lines})
        related = ([origin] if origin is not None else []) + replacements
        if related and db.query(ProductionTask.id).filter(
            ProductionTask.id.in_(related), ProductionTask.area == user.area,
        ).first():
            return
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")


def _line_out(line: ProductionLine) -> ProductionLineOut:
    return ProductionLineOut.model_validate(line)


def _part_out(db: Session, part: ProductModelPart) -> ProductModelPartOut:
    sw = (
        float(part.strip_width_mm)
        if part.strip_width_mm is not None
        else calc_default_strip_width(part.part_name, float(part.width_mm))
    )
    return ProductModelPartOut(
        id=part.id,
        area=part.area,
        qty_per_unit=float(part.qty_per_unit),
        width_mm=float(part.width_mm),
        length_m=float(part.length_m),
        strip_width_mm=sw,
        part_name=part.part_name,
    )


def _model_out(db: Session, model: ProductModel) -> ProductModelOut:
    return ProductModelOut(
        id=model.id,
        name=model.name,
        area=model.area,
        is_active=model.is_active,
        is_trim=model.is_trim,
        parts=[_part_out(db, p) for p in model.parts],
    )


def _issued_unit_remaining_m(db: Session, u: MaterialUnit) -> float:
    cache = read_cache(db, "unit_remaining")
    if cache is not None and u.id in cache:
        return cache[u.id]
    v = round(max(0.0, float(u.length_m) - _unit_consumed_length_m(db, u.id)), 2)
    if cache is not None:
        cache[u.id] = v
    return v


def _preload_issued_unit_remaining(db: Session, units: list[MaterialUnit]) -> dict[int, float]:
    """Пакетно заполнить кэш текущего остатка для уже загруженных единиц."""
    cache = read_cache(db, "unit_remaining")
    unit_by_id = {u.id: u for u in units}
    missing = [uid for uid in unit_by_id if cache is None or uid not in cache]
    if missing:
        from app.services.plan_fact import fetch_consumed_length_by_unit_since_issue

        consumed = fetch_consumed_length_by_unit_since_issue(db, missing)
        values = {
            uid: round(max(0.0, float(unit_by_id[uid].length_m) - consumed.get(uid, 0.0)), 2)
            for uid in missing
        }
        if cache is not None:
            cache.update(values)
        else:
            return values
    return {uid: cache[uid] for uid in unit_by_id} if cache is not None else {}


def read_cache(db: Session, name: str) -> dict | None:
    """Кэш на время одного ЧИТАЮЩЕГО запроса (16.10: список заданий цеха
    делал ~28 тыс. запросов к базе — остаток одного рулона, аналоги ширин и
    «Ламис» считались заново для каждой строки). Включается только в
    списках (begin_read_cache), в запросах, которые пишут, — None."""
    store = db.info.get("read_cache")
    return None if store is None else store.setdefault(name, {})


def begin_read_cache(db: Session) -> None:
    db.info["read_cache"] = {}


def _read_cached_map(db: Session, name: str, ids: list[int], loader, default):
    """Кэшировать пакетные агрегаты между сериализацией нескольких задач."""
    cache = read_cache(db, name)
    if cache is None:
        return loader(ids)
    missing = list(dict.fromkeys(value for value in ids if value not in cache))
    if missing:
        cache.update(loader(missing))
        for value in missing:
            cache.setdefault(value, default() if callable(default) else default)
    return {value: cache[value] for value in ids}


def _line_effective_strip_width(line: ProductionTaskLine) -> float | None:
    if line.strip_width_mm is not None:
        return float(line.strip_width_mm)
    if not line.material_id:
        return None
    return calc_default_strip_width(line.part_name, float(line.width_mm))


def _line_item_chars(db: Session, line: ProductionTaskLine) -> list[dict]:
    if line.part_id:
        from app.models.dictionaries import Part
        from app.services.type_rules import item_chars_cached

        part = db.get(Part, line.part_id)
        mismatch = False
        if part:
            p_lower = (part.name or "").lower()
            l_lower = (line.part_name or "").lower()
            if ("каркас" in l_lower and "каркас" not in p_lower) or \
               ("панель" in l_lower and "панель" not in p_lower):
                mismatch = True

        if part and not mismatch and getattr(part, "item_id", None):
            return item_chars_cached(db, part.item_id)

        # При несовпадении или отсутствии детали ищем правильную по названию строки
        from app.models.items import match_part_id

        real_pid = match_part_id(db, line.part_name, line.width_mm, line.length_m)
        if real_pid:
            real_part = db.get(Part, real_pid)
            if real_part and getattr(real_part, "item_id", None):
                return item_chars_cached(db, real_part.item_id)

        if line.part_name:
            from app.services.line_groups import fallback_door_chars

            return fallback_door_chars(line.part_name, line.width_mm, line.length_m)
        return []
    if not line.order_line_id:
        if line.part_name:
            from app.services.line_groups import fallback_door_chars

            return fallback_door_chars(line.part_name, line.width_mm, line.length_m)
        return []
    from app.models.production_orders import ProductionOrderLine
    from app.services.type_rules import item_chars_cached

    ol = db.get(ProductionOrderLine, line.order_line_id)
    chars = []
    if ol is not None and ol.item_id:
        from app.models.items import Item

        it = db.get(Item, ol.item_id)
        is_door_line = any(w in (line.part_name or "").lower() for w in ["дверь", "полотно"])
        is_part_item = it and any(w in it.name.lower() for w in ["каркас", "стойка", "вставка", "панель", "брусок"])
        # Если строка — дверное полотно, а в позиции заказа привязана деталь каркаса/стойки — не подмешивать её свойства
        if not (is_door_line and is_part_item):
            chars = item_chars_cached(db, ol.item_id)
    if not chars and line.part_name:
        from app.services.line_groups import fallback_door_chars

        return fallback_door_chars(line.part_name, line.width_mm, line.length_m)
    return chars


def _task_line_out(
    db: Session,
    line: ProductionTaskLine,
    good: float,
    defect: float,
    assigned: float,
    assignment_report_aggs: dict[int, tuple[float, float]] | None = None,
    issued_length_m: float = 0.0,
    issued_units: list[MaterialUnit] | None = None,
    shortfall_length_m: float | None = None,
    borrowable_units: list[tuple[MaterialUnit, ProductionTaskLine]] | None = None,
    film_deficit_m: float = 0.0,
    area_strip_stock_m: float = 0.0,
    area_strip_count: int = 0,
) -> ProductionTaskLineOut:
    assignment_report_aggs = assignment_report_aggs or {}
    prod_line = db.get(ProductionLine, line.line_id) if line.line_id else None
    remaining_pieces = compute_remaining_pieces(float(line.quantity_pieces), good)
    # shortfall считается по группе ширины на уровне задания (_task_out) —
    # раздел про общий штрипс на детали одного задания; сюда приходит
    # готовым. Fallback на построчный расчёт — на случай прямого вызова.
    if shortfall_length_m is None:
        shortfall_length_m = compute_shortfall_length_m(
            float(line.quantity_pieces), float(line.length_m), defect, issued_length_m
        )
    sw = _line_effective_strip_width(line)
    chars = _line_item_chars(db, line)
    from app.services.line_groups import line_group

    group = line_group(db, line, line.task.area, chars) if line.task is not None else None

    # Эффективные размеры ширины/длины, если в БД сохранены 0.00
    eff_w = float(line.width_mm)
    eff_l = float(line.length_m)
    if eff_w <= 0 or eff_l <= 0:
        for c in chars:
            code = c.get("code")
            val_str = str(c.get("value", ""))
            if code == "ширина" and eff_w <= 0:
                m_w = re.search(r"(\d+(?:[.,]\d+)?)", val_str)
                if m_w:
                    eff_w = float(m_w.group(1).replace(",", "."))
            elif code == "высота" and eff_l <= 0:
                m_l = re.search(r"(\d+(?:[.,]\d+)?)", val_str)
                if m_l:
                    eff_l = float(m_l.group(1).replace(",", ".")) / 1000.0

    eff_th = float(db.get(Thickness, line.thickness_id).value_mm) if line.thickness_id else None
    raw_pname = line.part_name or ""
    is_door_or_leaf = any(w in raw_pname.lower() for w in ["дверь", "полотно"])
    m3d = re.search(r"(\d+(?:[.,]\d+)?)\s*[хxXХ*×]\s*(\d+(?:[.,]\d+)?)\s*[хxXХ*×]\s*(\d+(?:[.,]\d+)?)", raw_pname)
    if m3d and not is_door_or_leaf:
        # Явный 3D размер в названии детали: например "Каркас 22.5х710х2010" -> толщина 22.5 мм
        nums = [float(m3d.group(1).replace(",", ".")), float(m3d.group(2).replace(",", ".")), float(m3d.group(3).replace(",", "."))]
        nums.sort()
        eff_th = nums[0]
        if eff_w <= 0:
            eff_w = nums[1]
        if eff_l <= 0:
            eff_l = nums[2] / 1000.0
    elif eff_th is None and not is_door_or_leaf:
        for c in chars:
            if c.get("code") == "толщина":
                m_t = re.search(r"(\d+(?:[.,]\d+)?)", str(c.get("value", "")))
                if m_t:
                    eff_th = float(m_t.group(1).replace(",", "."))

    # Счета заказа (прямой счёт позиции заказа или агрегированные счета полуфабрикатов)
    inv_no = None
    src_invs: list[str] = []
    from app.models.production_orders import ProductionOrderLine
    if line.order_line_id:
        ol = db.get(ProductionOrderLine, line.order_line_id)
        if ol and ol.invoice_no and ol.invoice_no.strip():
            inv = ol.invoice_no.strip()
            inv_no = inv
            src_invs.append(inv)
    if hasattr(line, "sources") and line.sources:
        for src in line.sources:
            if src.order_line_id:
                src_ol = db.get(ProductionOrderLine, src.order_line_id)
                if src_ol and src_ol.invoice_no and src_ol.invoice_no.strip():
                    inv = src_ol.invoice_no.strip()
                    if inv not in src_invs:
                        src_invs.append(inv)
        if src_invs:
            inv_no = ", ".join(src_invs)

    return ProductionTaskLineOut(
        group_key=group[0] if group else None,
        group_label=group[1] if group else None,
        invoice_no=inv_no,
        source_invoices=src_invs,
        id=line.id,
        line_id=line.line_id,
        line_name=prod_line.name if prod_line else "—",
        material=db.get(Material, line.material_id).name if line.material_id else None,
        color=db.get(Color, line.color_id).name if line.color_id else None,
        thickness=eff_th,
        material_id=line.material_id,
        color_id=line.color_id,
        thickness_id=line.thickness_id,
        quantity_pieces=float(line.quantity_pieces),
        width_mm=eff_w,
        length_m=eff_l,
        strip_width_mm=sw,
        part_name=line.part_name,
        item_chars=chars,
        part_id=line.part_id,
        program=line.program,
        instruction=line.instruction,
        manual_changes=line.manual_changes or [],
        operation_name=db.get(PartStage, line.part_stage_id).name if line.part_stage_id else None,
        is_closed=line.is_closed,
        production_closed=line.production_closed,
        use_illiquid=bool(line.use_illiquid),
        produced_good_pieces=good,
        defect_pieces=defect,
        remaining_pieces=remaining_pieces,
        remaining_length_m=compute_remaining_length_m(float(line.length_m), remaining_pieces),
        shortfall_length_m=shortfall_length_m,
        assigned_pieces=assigned,
        unassigned_pieces=compute_remaining_pieces(float(line.quantity_pieces), assigned),
        assignments=[
            _assignment_out(db, a, *assignment_report_aggs.get(a.id, (0.0, 0.0, None))) for a in line.assignments
        ],
        planned_length_m=round(float(line.quantity_pieces) * float(line.length_m), 2),
        issued_length_m=issued_length_m,
        issued_units=[
            ProductionTaskLineIssuedUnitOut(
                id=u.id,
                width_mm=float(u.width_mm),
                length_m=float(u.length_m),
                material_sku_id=u.material_sku_id,
                parent_id=u.parent_id,
                is_strip=u.is_strip,
                status=u.status.value if hasattr(u.status, "value") else str(u.status),
                remaining_length_m=_issued_unit_remaining_m(db, u),
                area=u.area,
            )
            for u in (issued_units or [])
        ],
        borrowable_units=[
            BorrowableUnitOut(
                id=u.id,
                width_mm=float(u.width_mm),
                length_m=float(u.length_m),
                material_sku_id=u.material_sku_id,
                parent_id=u.parent_id,
                is_strip=u.is_strip,
                status=u.status.value if hasattr(u.status, "value") else str(u.status),
                remaining_length_m=_issued_unit_remaining_m(db, u),
                area=u.area,
                # Раздел про выдачу без строки (09.12): у такого штрипса
                # строки-источника нет — подпись «с какой детали» пустая.
                from_line_id=src_line.id if src_line is not None else None,
                from_part_name=src_line.part_name if src_line is not None else None,
            )
            for u, src_line in (borrowable_units or [])
        ],
        film_warnings=film_warnings(db, line),
        film_deficit_m=film_deficit_m,
        area_strip_stock_m=area_strip_stock_m,
        area_strip_count=area_strip_count,
    )


def _line_report_aggregates(db: Session, line_ids: list[int]) -> dict[int, tuple[float, float]]:
    """Σ good_pieces/defect_pieces по строке задания (раздел про брак в
    производстве) — один запрос на все строки задания, не N+1.

    Раздел про окутку в 2 захода — фильтр по counts_toward_line=True:
    промежуточный переход партии п/ф (деталь физически ещё не готова,
    см. create_task_line_report/advance_part_unit) не должен уменьшать
    "нужно ещё" по заданию участка, хотя расход рулона по нему уже
    учтён (compute_unit_consumed_length_m таких фильтров не знает —
    расход плёнки фиксируется независимо от готовности детали)."""
    if not line_ids:
        return {}
    def load(ids: list[int]) -> dict[int, tuple[float, float]]:
        rows = (
            db.query(
                ProductionTaskLineReport.task_line_id,
                func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0),
                func.coalesce(func.sum(ProductionTaskLineReport.defect_pieces), 0),
            )
            .filter(
                ProductionTaskLineReport.task_line_id.in_(ids),
                ProductionTaskLineReport.counts_toward_line.is_(True),
            )
            .group_by(ProductionTaskLineReport.task_line_id)
            .all()
        )
        return {row[0]: (float(row[1]), float(row[2])) for row in rows}

    return _read_cached_map(db, "line_reports", line_ids, load, lambda: (0.0, 0.0))


def _line_deficit_aggregates(db: Session, line_ids: list[int]) -> dict[int, float]:
    """Σ дефицитных штук (отчёты без рулона/штрипса) по строкам задания."""
    if not line_ids:
        return {}
    def load(ids: list[int]) -> dict[int, float]:
        rows = (
            db.query(
                ProductionTaskLineReport.task_line_id,
                func.coalesce(func.sum(ProductionTaskLineReport.good_pieces + ProductionTaskLineReport.defect_pieces), 0),
            )
            .filter(
                ProductionTaskLineReport.task_line_id.in_(ids),
                ProductionTaskLineReport.counts_toward_line.is_(True),
                ProductionTaskLineReport.material_unit_id.is_(None),
            )
            .group_by(ProductionTaskLineReport.task_line_id)
            .all()
        )
        return {row[0]: float(row[1]) for row in rows}

    return _read_cached_map(db, "line_deficits", line_ids, load, 0.0)


def _line_assignment_aggregates(db: Session, line_ids: list[int]) -> dict[int, float]:
    """Σ quantity_pieces по строке задания (раздел про распределение по
    линиям) — сколько уже расписано по линиям/дням, один запрос на все
    строки задания, не N+1."""
    if not line_ids:
        return {}
    def load(ids: list[int]) -> dict[int, float]:
        rows = (
            db.query(
                ProductionTaskLineAssignment.task_line_id,
                func.coalesce(func.sum(ProductionTaskLineAssignment.quantity_pieces), 0),
            )
            .filter(ProductionTaskLineAssignment.task_line_id.in_(ids))
            .group_by(ProductionTaskLineAssignment.task_line_id)
            .all()
        )
        return {row[0]: float(row[1]) for row in rows}

    return _read_cached_map(db, "line_assignments", line_ids, load, 0.0)


def _assignment_report_aggregates(
    db: Session, assignment_ids: list[int]
) -> dict[int, tuple[float, float, int | None]]:
    """Σ good_pieces/defect_pieces по конкретной записи распределения
    (раздел про брак по дням) — тот же батч-приём, что
    _line_report_aggregates, только группировка по assignment_id, не
    task_line_id, чтобы видеть факт/брак за конкретный день/линию.
    material_unit_id — раздел про цифровой аналог "Ежедневки": все отчёты
    одной подачи формы ссылаются на один и тот же рулон, поэтому
    max(...) здесь просто выбирает единственное непустое значение, а не
    агрегирует по смыслу.

    counts_toward_line=True — тот же фильтр, что и в
    _line_report_aggregates (раздел про окутку в 2 захода): сегодня
    assignment_id и part_unit_id на практике не пересекаются (участки с
    распределением по дням и участки с этапами п/ф — разные), но фильтр
    здесь на будущее, чтобы промежуточный переход не задваивал факт и
    для дневного распределения тоже."""
    if not assignment_ids:
        return {}
    def load(ids: list[int]) -> dict[int, tuple[float, float, int | None]]:
        rows = (
            db.query(
                ProductionTaskLineReport.assignment_id,
                func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0),
                func.coalesce(func.sum(ProductionTaskLineReport.defect_pieces), 0),
                func.max(ProductionTaskLineReport.material_unit_id),
            )
            .filter(
                ProductionTaskLineReport.assignment_id.in_(ids),
                ProductionTaskLineReport.counts_toward_line.is_(True),
            )
            .group_by(ProductionTaskLineReport.assignment_id)
            .all()
        )
        return {row[0]: (float(row[1]), float(row[2]), row[3]) for row in rows}

    return _read_cached_map(db, "assignment_reports", assignment_ids, load, lambda: (0.0, 0.0, None))


def _issued_length_by_task_line(db: Session, line_ids: list[int]) -> dict[int, float]:
    return _read_cached_map(
        db,
        "issued_length_by_line",
        line_ids,
        lambda ids: fetch_issued_length_by_task_line(db, ids),
        0.0,
    )


def _unit_consumed_length_m(db: Session, unit_id: int) -> float:
    """Раздел про цифровой аналог "Ежедневки" — сколько метров этого
    рулона уже израсходовано за ТЕКУЩУЮ выдачу, по всем отчётам с момента
    выдачи (не только за один день/строку задания). Отчёты прошлых выдач
    не считаются (08.10, штрипс №3264): длина рулона после прошлого
    возврата их расход уже учла."""
    from app.services.events import unit_issued_since

    since = unit_issued_since(db, unit_id)
    q = (
        db.query(
            ProductionTaskLineReport.good_pieces,
            ProductionTaskLineReport.defect_pieces,
            ProductionTaskLine.length_m,
            ProductionTaskLineReport.film_used_m,
        )
        .join(ProductionTaskLine, ProductionTaskLineReport.task_line_id == ProductionTaskLine.id)
        .filter(ProductionTaskLineReport.material_unit_id == unit_id)
    )
    if since is not None:
        q = q.filter(ProductionTaskLineReport.reported_at >= since)
    rows = q.all()
    return compute_unit_consumed_length_m(
        [(float(g), float(d), float(l), None if f is None else float(f)) for g, d, l, f in rows]
    )


def _line_issued_units_map(db: Session, line_ids: list[int]) -> dict[int, list[MaterialUnit]]:
    """Единицы под каждую строку задания (раздел про единый процесс
    возврата) — один запрос на все строки, не N+1; группировка в Python,
    как в остальных агрегатах выше. Статус включает не только
    Выдан_участку, но и В_перемещении (раздел про разбор задания единой
    таблицей — кусок, автоматически ушедший в хаб на перемещение к
    домашнему складу участка, не теряет production_task_line_id,
    auto_transfer_if_wrong_warehouse его не трогает — раньше просто
    отфильтровывался отсюда статусом и был не виден на этом экране до
    самой приёмки). MaterialUnitOut/ProductionTaskLineIssuedUnitOut
    несёт статус — фронт отличает "выдано" от "едет через хаб" от
    "на складе Фабрики, ждёт довыдачи" (тот же кусок, статус вернулся к
    На_хранении после приёмки на другом складе, но привязка к строке
    осталась)."""
    if not line_ids:
        return {}
    def load(ids: list[int]) -> dict[int, list[MaterialUnit]]:
        units = (
            db.query(MaterialUnit)
            .filter(
                MaterialUnit.production_task_line_id.in_(ids),
                # Возврат с area=None не показываем как всё ещё выданный;
                # принятое хабом с area остаётся доступно для довыдачи.
                or_(
                    MaterialUnit.status.in_([UnitStatus.VYDAN_UCHASTKU, UnitStatus.V_PEREMESHCHENII]),
                    and_(MaterialUnit.status == UnitStatus.NA_KHRANENII, MaterialUnit.area.isnot(None)),
                ),
            )
            .all()
        )
        result: dict[int, list[MaterialUnit]] = {}
        for unit in units:
            result.setdefault(unit.production_task_line_id, []).append(unit)
        return result

    return _read_cached_map(db, "issued_units_by_line", line_ids, load, list)


def _pool_unit_spec(unit: MaterialUnit, skus: dict[int, MaterialSku]) -> tuple[int | None, int | None, int | None]:
    """Спецификация плёнки штрипса: материал, цвет, толщина. Для штрипса,
    выданного без строки задания, берём её из самого штрипса (SKU), а не из
    строки — строки у него нет."""
    sku = skus.get(unit.material_sku_id)
    if sku is None:
        return (None, None, None)
    return (sku.material_id, sku.color_id, sku.thickness_id)


def _loose_unit_width_key(
    unit: MaterialUnit,
    open_lines,
    skus: dict[int, MaterialSku],
    over_mm: float,
    equiv,
    any_width: bool,
) -> float | None:
    """Канонический ключ группы ширины для остатка штрипса, выданного без
    строки задания: ближайшая по размеру ширина строки открытого задания
    участка, которой этот штрипс подходит (та же ширина, аналог или шире не
    больше чем на допуск — лишнее обрезают). None — ни одна строка не
    подходит, засчитывать остаток некуда."""
    spec = _pool_unit_spec(unit, skus)
    best: float | None = None
    for line in open_lines:
        if (line.material_id, line.color_id, line.thickness_id) != spec:
            continue
        sw = _line_effective_strip_width(line)
        if sw is None:
            continue
        sw = float(sw)
        if not strip_width_fits(float(unit.width_mm), sw, set(equiv(sw)), over_mm):
            continue
        if best is None or sw > best:
            best = sw
    if best is None:
        return None
    return 0.0 if any_width else min(equiv(best))


def _area_roll_pool(db: Session, area: str) -> dict:
    """Общий рулон участка: рулон стоит у станка и режется под всё, что идёт
    в этой плёнке, — не только под строку, на которую его выдали. Участок
    рулоны друг другу не передаёт (только через возврат на склад), поэтому
    пул — рулоны, физически находящиеся на участке, по строкам любых
    заданий участка (в т.ч. закрытых: остаток после задания не возвращают,
    если следующее задание в той же плёнке)."""
    active_lines = (
        db.query(ProductionTaskLine)
        .join(ProductionTask, ProductionTaskLine.task_id == ProductionTask.id)
        .filter(ProductionTask.area == area, ProductionTask.is_active.is_(True), ProductionTaskLine.material_id.isnot(None))
        .all()
    )
    rows = (
        db.query(MaterialUnit, ProductionTaskLine, ProductionTask.is_active)
        .join(ProductionTaskLine, MaterialUnit.production_task_line_id == ProductionTaskLine.id)
        .join(ProductionTask, ProductionTaskLine.task_id == ProductionTask.id)
        .filter(
            ProductionTask.area == area,
            or_(
                MaterialUnit.status == UnitStatus.VYDAN_UCHASTKU,
                and_(MaterialUnit.status == UnitStatus.NA_KHRANENII, MaterialUnit.area.isnot(None)),
            ),
        )
        .all()
    )
    # Раздел про выдачу без строки задания (09.12): штрипс, выданный на
    # участок без привязки к строке, — такой же кусок общего рулона участка.
    # Раньше он попадал в пул только через JOIN по production_task_line_id,
    # поэтому 229 из 312 штрипсов на участках (73 %) не покрывали потребность
    # и отвергались в отчёте («выдан без строки задания»). Для таких единиц
    # источник строки — None.
    loose_rows = (
        db.query(MaterialUnit)
        .filter(
            MaterialUnit.production_task_line_id.is_(None),
            MaterialUnit.area == area,
            or_(
                MaterialUnit.status == UnitStatus.VYDAN_UCHASTKU,
                and_(MaterialUnit.status == UnitStatus.NA_KHRANENII, MaterialUnit.area.isnot(None)),
            ),
        )
        .all()
    )
    all_units = [u for u, _src, _active in rows] + list(loose_rows)
    remaining_by_unit = _preload_issued_unit_remaining(db, all_units)
    units = []
    for u, src, src_active in rows:
        remaining = remaining_by_unit[u.id]
        if remaining > 0:
            units.append((u, src, bool(src_active), remaining))
    for u in loose_rows:
        remaining = remaining_by_unit[u.id]
        if remaining > 0:
            units.append((u, None, False, remaining))
    sku_ids = {u.material_sku_id for u in all_units}
    skus = (
        {s.id: s for s in db.query(MaterialSku).filter(MaterialSku.id.in_(sku_ids)).all()}
        if sku_ids
        else {}
    )
    ids = [l.id for l in active_lines]
    return {
        "active_lines": active_lines,
        "units": units,
        "skus": skus,
        "reports": _line_report_aggregates(db, ids),
        "issued": _issued_length_by_task_line(db, ids),
    }


def _film_label(db: Session, material_id: int | None, color_id: int | None, thickness_id: int | None) -> str:
    m, c, t = db.get(Material, material_id), db.get(Color, color_id), db.get(Thickness, thickness_id)
    return " ".join(x for x in (m.name if m else "", c.name if c else "", f"{float(t.value_mm):g} мм" if t else "") if x)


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
    unit_film = _film_label(db, sku.material_id, sku.color_id, sku.thickness_id)
    line_film = _film_label(db, line.material_id, line.color_id, line.thickness_id)
    src_line = db.get(ProductionTaskLine, unit.production_task_line_id)
    src_task = db.get(ProductionTask, src_line.task_id) if src_line is not None else None
    if src_task is None or src_task.area != db.get(ProductionTask, line.task_id).area:
        return f"Рулон {no} выдан другому участку"
    if (src_line.material_id, src_line.color_id, src_line.thickness_id) != (line.material_id, line.color_id, line.thickness_id):
        return f"Рулон {no} — {unit_film}, а строка «{line.part_name}» — {line_film}. Выберите строку этой плёнки или рулон {line_film}"
    sw = _line_effective_strip_width(line)
    return (
        f"Рулон {no} шириной {float(unit.width_mm):g} мм не подходит к штрипсу строки {sw:g} мм "
        f"(можно та же ширина, аналог или шире не больше чем на {_strip_over_mm(db):g} мм)"
    )


def _strip_over_mm(db: Session) -> float:
    """Допуск «штрипс шире нужного» для отчёта (Параметры расчётов, 15.10)."""
    from app.models.abc import CalcSettings

    s = db.get(CalcSettings, 1)
    return float(s.report_strip_over_mm) if s is not None and s.report_strip_over_mm is not None else 10.0


def strip_width_fits(unit_w: float, strip_w: float, equiv: set[float], over_mm: float) -> bool:
    """Рулон годится под строку: та же ширина или аналог, или шире нужного
    не больше чем на over_mm (лишнее обрезают; 15.10 — Филадельфия Крем 140
    под строку 135)."""
    return unit_w in equiv or (strip_w < unit_w <= strip_w + over_mm + 1e-6)


def _task_borrowable_and_shortfall(
    db: Session,
    task: ProductionTask,
    report_aggregates: dict[int, tuple[float, float]],
    issued_length_by_line: dict[int, float],
    issued_units_by_line: dict[int, list[MaterialUnit]],
    pool_cache: dict | None = None,
) -> tuple[dict[int, float], dict[int, list[tuple[MaterialUnit, ProductionTaskLine]]]]:
    """Общий рулон участка (см. _area_roll_pool): (1) нехватка плёнки — по
    группе «плёнка + ширина штрипса» сразу по всем открытым заданиям
    участка, остаток рулонов закрытых заданий идёт в зачёт; (2) какие рулоны
    участка можно указать в отчёте по строке (та же плёнка, подходящая
    ширина, метраж ещё есть), с какого бы задания они ни были выданы."""
    if pool_cache is not None and task.area in pool_cache:
        pool = pool_cache[task.area]
    else:
        pool = _area_roll_pool(db, task.area)
        if pool_cache is not None:
            pool_cache[task.area] = pool
    equiv_cache: dict[float, list[float]] = {}

    def equiv(sw: float) -> list[float]:
        if sw not in equiv_cache:
            equiv_cache[sw] = equivalent_widths(db, sw)
        return equiv_cache[sw]

    spec = lambda l: (l.material_id, l.color_id, l.thickness_id)  # noqa: E731
    # Плёнку режут на участке — рулон любой ширины, нехватка и общий рулон
    # считаются по плёнке без ширины штрипса.
    any_width = cuts_film_on_site(db, task.area)
    width_key_of = lambda l: 0.0 if any_width else min(equiv(_line_effective_strip_width(l)))  # noqa: E731
    # Допуск «штрипс шире нужного» — из Параметров расчётов (по умолчанию 10 мм).
    # Нужен и для подбора рулона к отчёту, и для остатка штрипса, выданного
    # без строки задания.
    over_mm = _strip_over_mm(db)
    reports = {**pool["reports"], **report_aggregates}
    issued = {**pool["issued"], **issued_length_by_line}

    # Нехватка плёночных строк одна для всего участка. Не пересчитывать
    # распределение общего рулона по всем заданиям при сериализации каждой
    # карточки списка: для активных заданий результат кэшируется по участку.
    group_shortfall_by_line: dict[int, float] = {}
    film_shortfall_key = ("film_shortfall", task.area)
    if task.is_active and pool_cache is not None and film_shortfall_key in pool_cache:
        group_shortfall_by_line.update(pool_cache[film_shortfall_key])
    elif task.is_active:
        by_spec: dict[tuple, dict[int, GroupShortfallLine]] = {}
        film_lines = {line.id: line for line in pool["active_lines"]}
        for line in film_lines.values():
            _good, defect = reports.get(line.id, (0.0, 0.0))
            by_spec.setdefault(spec(line), {})[line.id] = GroupShortfallLine(
                line_id=line.id,
                width_key=width_key_of(line),
                needed_length_m=(float(line.quantity_pieces) + defect) * float(line.length_m),
                issued_length_m=issued.get(line.id, 0.0),
                is_closed=line.is_closed,
            )
        for unit, source_line, source_active, remaining in pool["units"]:
            if source_line is None:
                # Штрипс, выданный без строки задания (09.12): его остаток
                # на участке засчитывается в потребность открытых строк той
                # же плёнки и ширины — так же, как остаток рулона закрытого
                # задания. Ширина берётся по ближайшей подходящей строке
                # (та же, аналог или шире не больше чем на допуск).
                key = _loose_unit_width_key(
                    unit, film_lines.values(), pool["skus"], over_mm, equiv, any_width
                )
                if key is None:
                    continue
                group = by_spec.setdefault(_pool_unit_spec(unit, pool["skus"]), {})
                pseudo_id = -unit.id
                previous = group.get(pseudo_id)
                group[pseudo_id] = GroupShortfallLine(
                    line_id=pseudo_id,
                    width_key=key,
                    needed_length_m=0.0,
                    issued_length_m=(previous.issued_length_m if previous else 0.0) + remaining,
                    is_closed=True,
                )
                continue
            if source_active or source_line.id in film_lines:
                continue
            group = by_spec.setdefault(spec(source_line), {})
            previous = group.get(source_line.id)
            group[source_line.id] = GroupShortfallLine(
                line_id=source_line.id,
                width_key=width_key_of(source_line),
                needed_length_m=0.0,
                issued_length_m=(previous.issued_length_m if previous else 0.0) + remaining,
                is_closed=True,
            )
        for group in by_spec.values():
            group_shortfall_by_line.update(distribute_group_shortfall(list(group.values())))
        if pool_cache is not None:
            pool_cache[film_shortfall_key] = dict(group_shortfall_by_line)

    # Не-плёночные строки не входят в общий плёночный пул; для них сохраняем
    # прежний расчёт внутри конкретного задания.
    task_nonfilm_lines = [line for line in task.lines if line.material_id is None]
    if task_nonfilm_lines:
        by_spec: dict[tuple, dict[int, GroupShortfallLine]] = {}
        for line in task_nonfilm_lines:
            _good, defect = report_aggregates.get(line.id, (0.0, 0.0))
            by_spec.setdefault(spec(line), {})[line.id] = GroupShortfallLine(
                line_id=line.id,
                width_key=width_key_of(line),
                needed_length_m=(float(line.quantity_pieces) + defect) * float(line.length_m),
                issued_length_m=issued_length_by_line.get(line.id, 0.0),
                is_closed=line.is_closed,
            )
        for group in by_spec.values():
            group_shortfall_by_line.update(distribute_group_shortfall(list(group.values())))

    if not task.is_active:
        # Архивная задача может не входить в пул активных строк участка.
        # Её сериализуем прежним полным расчётом, сохраняя архивный экран.
        by_spec = {}
        lines_all = {line.id: line for line in pool["active_lines"]}
        lines_all.update({line.id: line for line in task.lines})
        for line in lines_all.values():
            _good, defect = reports.get(line.id, (0.0, 0.0))
            by_spec.setdefault(spec(line), {})[line.id] = GroupShortfallLine(
                line_id=line.id,
                width_key=width_key_of(line),
                needed_length_m=(float(line.quantity_pieces) + defect) * float(line.length_m),
                issued_length_m=issued.get(line.id, 0.0),
                is_closed=line.is_closed,
            )
        for unit, source_line, source_active, remaining in pool["units"]:
            if source_line is None:
                key = _loose_unit_width_key(
                    unit, lines_all.values(), pool["skus"], over_mm, equiv, any_width
                )
                if key is None:
                    continue
                group = by_spec.setdefault(_pool_unit_spec(unit, pool["skus"]), {})
                pseudo_id = -unit.id
                previous = group.get(pseudo_id)
                group[pseudo_id] = GroupShortfallLine(
                    line_id=pseudo_id,
                    width_key=key,
                    needed_length_m=0.0,
                    issued_length_m=(previous.issued_length_m if previous else 0.0) + remaining,
                    is_closed=True,
                )
                continue
            if source_active or source_line.id in lines_all:
                continue
            group = by_spec.setdefault(spec(source_line), {})
            previous = group.get(source_line.id)
            group[source_line.id] = GroupShortfallLine(
                line_id=source_line.id,
                width_key=width_key_of(source_line),
                needed_length_m=0.0,
                issued_length_m=(previous.issued_length_m if previous else 0.0) + remaining,
                is_closed=True,
            )
        group_shortfall_by_line = {}
        for group in by_spec.values():
            group_shortfall_by_line.update(distribute_group_shortfall(list(group.values())))

    borrowable_by_line: dict[int, list[tuple[MaterialUnit, ProductionTaskLine | None]]] = {}
    for l in task.lines:
        if l.material_id is None:
            continue
        sw = _line_effective_strip_width(l)
        want_widths = set(equiv(sw))
        found: list[tuple[MaterialUnit, ProductionTaskLine | None]] = []
        for u, src, _a, _r in pool["units"]:
            # Раздел про выдачу без строки (09.12): штрипс без привязки к
            # строке — такой же кандидат для отчёта мастера, как штрипс чужой
            # строки участка; спецификация такого штрипса берётся из SKU.
            if src is None:
                src_spec = _pool_unit_spec(u, pool["skus"])
            else:
                if src.id == l.id:
                    continue
                src_spec = spec(src)
            if src_spec != spec(l):
                continue
            if not (any_width or strip_width_fits(float(u.width_mm), sw, want_widths, over_mm)):
                continue
            found.append((u, src))
        if found:
            borrowable_by_line[l.id] = found
    return {k: v for k, v in group_shortfall_by_line.items() if k in {l.id for l in task.lines}}, borrowable_by_line


def _keep_refs(db: Session, lines: list[ProductionTaskLine]) -> None:
    """Держать справочники строк в сессии на весь запрос. Сессия хранит
    объекты по слабым ссылкам: материал, цвет, этап, деталь после первой
    строки выбрасывались, и db.get шёл в базу на каждой строке — список
    заданий на проде делал ~10 000 запросов (28.10)."""
    from app.models.items import Item
    from app.models.production_orders import ProductionOrderLine

    keep = db.info.setdefault("keep_refs", {"objs": [], "done": set()})
    if "base" not in keep["done"]:
        keep["objs"] += [*db.query(Material), *db.query(Color), *db.query(Thickness)]
        keep["done"].add("base")

    def load(model, ids: set[int]) -> list:
        ids = {i for i in ids if i and (model.__name__, i) not in keep["done"]}
        if not ids:
            return []
        objs = db.query(model).filter(model.id.in_(ids)).all()
        keep["objs"] += objs
        keep["done"].update((model.__name__, i) for i in ids)
        return objs

    load(PartStage, {l.part_stage_id for l in lines})
    load(ProductionLine, {l.line_id for l in lines})
    parts = load(Part, {l.part_id for l in lines})
    load(Item, {p.item_id for p in parts})
    ol_ids = {l.order_line_id for l in lines if l.order_line_id}
    for l in lines:
        for s in getattr(l, "sources", []):
            if s.order_line_id:
                ol_ids.add(s.order_line_id)
    load(ProductionOrderLine, ol_ids)


def _keep_task_refs(db: Session, tasks: list[ProductionTask]) -> None:
    """Удерживать модели и заказы в identity map при сборке списка.

    _task_out обращается к ним для каждой карточки; сильные ссылки
    предотвращают повторные db.get после сериализации предыдущего задания.
    """
    keep = db.info.setdefault("keep_refs", {"objs": [], "done": set()})
    if "task_headers" in keep["done"]:
        return
    model_ids = {task.product_model_id for task in tasks if task.product_model_id is not None}
    order_ids = {task.production_order_id for task in tasks if task.production_order_id is not None}
    if model_ids:
        keep["objs"].extend(db.query(ProductModel).filter(ProductModel.id.in_(model_ids)).all())
    if order_ids:
        keep["objs"].extend(db.query(ProductionOrder).filter(ProductionOrder.id.in_(order_ids)).all())
    keep["done"].add("task_headers")


def _basket_lines_for_area(
    db: Session, area: str, pool_cache: dict | None
) -> dict[int, tuple[float, float]] | None:
    """Корзинный учёт (09.12.2026): (выдано, ещё выдать) по строкам участка.
    None — участок считается построчно, как раньше."""
    from app.services.film_baskets import area_basket_lines, basket_accounting_enabled

    if not basket_accounting_enabled(area):
        return None
    key = ("basket_lines", area)
    if pool_cache is not None and key in pool_cache:
        return pool_cache[key]
    result = area_basket_lines(db, area)
    if pool_cache is not None:
        pool_cache[key] = result
    return result


def _task_out(db: Session, task: ProductionTask, pool_cache: dict | None = None) -> ProductionTaskOut:
    _keep_refs(db, task.lines)
    model = db.get(ProductModel, task.product_model_id) if task.product_model_id else None
    order = db.get(ProductionOrder, task.production_order_id) if task.production_order_id else None
    line_ids = [l.id for l in task.lines]
    from app.services.defect_replacements import replacement_credits

    report_aggregates = _line_report_aggregates(db, line_ids)
    for line_id, by_source in replacement_credits(db, set(line_ids)).items():
        good, defect = report_aggregates.get(line_id, (0.0, 0.0))
        report_aggregates[line_id] = (good + sum(by_source.values()), defect)
    assignment_aggregates = _line_assignment_aggregates(db, line_ids)
    assignment_ids = [a.id for l in task.lines for a in l.assignments]
    assignment_report_aggs = _assignment_report_aggregates(db, assignment_ids)
    issued_length_by_line = _issued_length_by_task_line(db, line_ids)
    issued_units_by_line = _line_issued_units_map(db, line_ids)
    # Корзинный учёт (09.12.2026): на участках из BASKET_AREAS «выдано» и
    # «ещё выдать» считаются корзинами (участок + плёнка + ширина).
    basket_lines = _basket_lines_for_area(db, task.area, pool_cache)
    if basket_lines is not None:
        issued_length_by_line = {line_id: values[0] for line_id, values in basket_lines.items()}
    group_shortfall_by_line, borrowable_by_line = _task_borrowable_and_shortfall(
        db, task, report_aggregates, issued_length_by_line, issued_units_by_line, pool_cache
    )
    if basket_lines is not None:
        group_shortfall_by_line = {line_id: values[1] for line_id, values in basket_lines.items()}
    deficit_aggregates = _line_deficit_aggregates(db, line_ids)
    # Пул штрипсов на участке (погонаж/фабрика)
    area_stock_cache_key = ("area_stock", task.area)
    if pool_cache is not None and area_stock_cache_key in pool_cache:
        area_stock_map = pool_cache[area_stock_cache_key]
    else:
        area_units = (
            db.query(MaterialUnit)
            .options(joinedload(MaterialUnit.material_sku))
            .filter(
                MaterialUnit.area == task.area,
                MaterialUnit.status == UnitStatus.VYDAN_UCHASTKU,
            )
            .all()
        )
        remaining_by_unit = _preload_issued_unit_remaining(db, area_units)
        area_stock_map: dict[tuple, tuple[float, int]] = {}
        for u in area_units:
            rem = remaining_by_unit[u.id]
            if rem > 0:
                sku = u.material_sku
                key = (sku.material_id, sku.color_id, round(float(u.width_mm), 1))
                prev_m, prev_cnt = area_stock_map.get(key, (0.0, 0))
                area_stock_map[key] = (round(prev_m + rem, 2), prev_cnt + 1)
        if pool_cache is not None:
            pool_cache[area_stock_cache_key] = area_stock_map

    from app.services.width_analogs import equivalent_widths

    line_outs = []
    for l in task.lines:
        sw = _line_effective_strip_width(l)
        st_m = 0.0
        st_cnt = 0
        if l.material_id and l.color_id:
            equiv_ws = {round(w, 1) for w in equivalent_widths(db, sw)}
            for eq_w in equiv_ws:
                m, c = area_stock_map.get((l.material_id, l.color_id, eq_w), (0.0, 0))
                st_m += m
                st_cnt += c
        st_m = round(st_m, 2)
        def_pcs = deficit_aggregates.get(l.id, 0.0)
        def_m = round(def_pcs * float(l.length_m), 2) if l.material_id and float(l.length_m) > 0 else 0.0
        line_outs.append(
            _task_line_out(
                db,
                l,
                *report_aggregates.get(l.id, (0.0, 0.0)),
                assignment_aggregates.get(l.id, 0.0),
                assignment_report_aggs,
                issued_length_by_line.get(l.id, 0.0),
                issued_units_by_line.get(l.id, []),
                group_shortfall_by_line.get(l.id, 0.0),
                borrowable_by_line.get(l.id, []),
                film_deficit_m=def_m,
                area_strip_stock_m=st_m,
                area_strip_count=st_cnt,
            )
        )
    site_id, site_name = resolve_task_site(task.area, getattr(task, "lam_area", None), db=db)
    return ProductionTaskOut(
        id=task.id,
        product_model_id=task.product_model_id,
        product_model_name=model.name if model else None,
        name=task.name,
        area=task.area,
        quantity=task.quantity,
        external_order_ref=task.external_order_ref,
        for_task_id=task.for_task_id,
        production_order_id=task.production_order_id,
        production_order_name=order.name if order else None,
        production_order_ship_date=order.ship_date if order else None,
        created_by=task.created_by,
        created_at=task.created_at,
        is_active=task.is_active,
        lines=line_outs,
        planned_length_m=round(sum(l.planned_length_m for l in line_outs), 2),
        issued_length_m=round(sum(l.issued_length_m for l in line_outs), 2),
        # Раздел про сводку по заданию (штрипсы + % брака) — та же сумма
        # по строкам, что planned_length_m/issued_length_m выше, только
        # по факту произведённых/бракованных штук (per-line уже считает
        # produced_good_pieces/defect_pieces через _line_report_aggregates).
        produced_good_pieces=round(sum(l.produced_good_pieces for l in line_outs), 2),
        defect_pieces=round(sum(l.defect_pieces for l in line_outs), 2),
        lam_area=getattr(task, "lam_area", None),
        site_id=site_id,
        site_name=site_name,
    )


# --- Линии -------------------------------------------------------------


@router.get("/production-lines", response_model=list[ProductionLineOut])
def list_production_lines(db: Session = Depends(get_db), user: User = Depends(view_production)) -> list[ProductionLine]:
    return db.query(ProductionLine).order_by(ProductionLine.name).all()


@router.post("/production-lines", response_model=ProductionLineOut, status_code=status.HTTP_201_CREATED)
def create_production_line(
    payload: ProductionLineCreate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductionLine:
    if db.query(ProductionLine).filter(ProductionLine.name == payload.name).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Линия с таким названием уже есть")
    line = ProductionLine(name=payload.name, area=payload.area)
    db.add(line)
    db.commit()
    db.refresh(line)
    return line


@router.patch("/production-lines/{line_id}", response_model=ProductionLineOut)
def update_production_line(
    line_id: int, payload: ProductionLineUpdate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductionLine:
    line = db.get(ProductionLine, line_id)
    if line is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Линия не найдена")
    if payload.name is not None and payload.name != line.name:
        if db.query(ProductionLine).filter(ProductionLine.name == payload.name, ProductionLine.id != line_id).first():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Линия с таким названием уже есть")
        line.name = payload.name
    if payload.area is not None:
        line.area = payload.area
    if payload.is_active is not None:
        line.is_active = payload.is_active
    if payload.capacity_per_shift is not None:
        line.capacity_per_shift = payload.capacity_per_shift or None
    db.commit()
    db.refresh(line)
    return line


# --- Модели продукции ---------------------------------------------------


@router.get("/product-models", response_model=list[ProductModelOut])
def list_product_models(db: Session = Depends(get_db), user: User = Depends(view_product_models)) -> list[ProductModelOut]:
    models = db.query(ProductModel).options(joinedload(ProductModel.parts)).order_by(ProductModel.name).all()
    return [_model_out(db, m) for m in models]


@router.get("/product-models/{model_id}", response_model=ProductModelOut)
def get_product_model(model_id: int, db: Session = Depends(get_db), user: User = Depends(view_product_models)) -> ProductModelOut:
    model = db.get(ProductModel, model_id)
    if model is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Модель не найдена")
    return _model_out(db, model)


@router.post("/product-models", response_model=ProductModelOut, status_code=status.HTTP_201_CREATED)
def create_product_model(
    payload: ProductModelCreate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductModelOut:
    if db.query(ProductModel).filter(ProductModel.name == payload.name).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Модель с таким названием уже есть")
    model = ProductModel(name=payload.name, area=payload.area, is_trim=payload.is_trim)
    db.add(model)
    db.commit()
    db.refresh(model)
    return _model_out(db, model)


@router.patch("/product-models/{model_id}", response_model=ProductModelOut)
def update_product_model(
    model_id: int, payload: ProductModelUpdate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductModelOut:
    model = db.get(ProductModel, model_id)
    if model is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Модель не найдена")
    if payload.name is not None and payload.name != model.name:
        if db.query(ProductModel).filter(ProductModel.name == payload.name, ProductModel.id != model_id).first():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Модель с таким названием уже есть")
        model.name = payload.name
    if payload.is_active is not None:
        model.is_active = payload.is_active
    if payload.is_trim is not None:
        model.is_trim = payload.is_trim
    db.commit()
    db.refresh(model)
    return _model_out(db, model)


@router.post("/product-models/{model_id}/parts", response_model=ProductModelPartOut, status_code=status.HTTP_201_CREATED)
def add_product_model_part(
    model_id: int, payload: ProductModelPartCreate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductModelPartOut:
    model = db.get(ProductModel, model_id)
    if model is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Модель не найдена")
    sw = payload.strip_width_mm if payload.strip_width_mm is not None else calc_default_strip_width(payload.part_name, payload.width_mm)
    part = ProductModelPart(
        product_model_id=model_id,
        area=payload.area,
        qty_per_unit=payload.qty_per_unit,
        width_mm=payload.width_mm,
        length_m=payload.length_m,
        strip_width_mm=sw,
        part_name=payload.part_name,
    )
    db.add(part)
    db.flush()
    sync_bom_components(db, [model_id])
    db.commit()
    db.refresh(part)
    return _part_out(db, part)


@router.put("/product-models/{model_id}/parts/{part_id}", response_model=ProductModelPartOut)
def update_product_model_part(
    model_id: int, part_id: int, payload: ProductModelPartCreate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductModelPartOut:
    part = db.query(ProductModelPart).filter(ProductModelPart.id == part_id, ProductModelPart.product_model_id == model_id).first()
    if part is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Деталь не найдена")
    sw = payload.strip_width_mm if payload.strip_width_mm is not None else calc_default_strip_width(payload.part_name, payload.width_mm)
    part.area = payload.area
    part.qty_per_unit = payload.qty_per_unit
    part.width_mm = payload.width_mm
    part.length_m = payload.length_m
    part.strip_width_mm = sw
    part.part_name = payload.part_name
    db.flush()
    sync_bom_components(db, [model_id])
    db.commit()
    db.refresh(part)
    return _part_out(db, part)


@router.delete("/product-models/{model_id}/parts/{part_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product_model_part(
    model_id: int, part_id: int, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> None:
    part = db.query(ProductModelPart).filter(ProductModelPart.id == part_id, ProductModelPart.product_model_id == model_id).first()
    if part is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Деталь не найдена")
    db.delete(part)
    db.flush()
    sync_bom_components(db, [model_id])
    db.commit()


# --- Производственные задания -------------------------------------------


@router.get("/production-tasks", response_model=list[ProductionTaskOut])
def list_production_tasks(
    active_only: bool = Query(default=True),
    db: Session = Depends(get_db),
    user: User = Depends(view_tasks),
) -> list[ProductionTaskOut]:
    from sqlalchemy.orm import selectinload

    # распределения строк — одним запросом, а не по запросу на строку (16.10)
    query = db.query(ProductionTask).options(joinedload(ProductionTask.lines).selectinload(ProductionTaskLine.assignments))
    if active_only:
        query = query.filter(ProductionTask.is_active.is_(True))
    if not _can_see_all_areas(user):
        query = query.filter(ProductionTask.area == user.area)
    tasks = query.order_by(ProductionTask.created_at.desc()).all()
    begin_read_cache(db)
    # Подготовить общие агрегаты одним батчем перед сериализацией. Без этого
    # каждый вызов _task_out повторно сканировал отчёты и назначения своего
    # набора строк, хотя запрос списка содержит сразу все задания.
    all_lines = [line for task in tasks for line in task.lines]
    _keep_refs(db, all_lines)
    _keep_task_refs(db, tasks)
    all_line_ids = [line.id for line in all_lines]
    all_assignment_ids = [assignment.id for line in all_lines for assignment in line.assignments]
    _line_report_aggregates(db, all_line_ids)
    _line_deficit_aggregates(db, all_line_ids)
    _line_assignment_aggregates(db, all_line_ids)
    _assignment_report_aggregates(db, all_assignment_ids)
    _issued_length_by_task_line(db, all_line_ids)
    all_issued_units = _line_issued_units_map(db, all_line_ids)
    _preload_issued_unit_remaining(
        db, [unit for units in all_issued_units.values() for unit in units]
    )
    pool_cache: dict = {}
    return [_task_out(db, t, pool_cache) for t in tasks]


@router.get("/blanks-demand", response_model=list[BlankDemandLineOut])
def get_blanks_demand(
    db: Session = Depends(get_db), user: User = Depends(require_permission("units.issue"))
) -> list[BlankDemandLineOut]:
    """Раздел про «Заготовки» — сколько ещё нужно нарезать про запас, пока
    задания не расписаны по дням/линиям и за плёнкой ещё не пришли: считает
    потребность по ВСЕМ активным заданиям целиком (не только уже
    распределённым, как очередь «Выдача участку»), в сравнении с тем, что
    уже нарезано и лежит на складе никому не назначенным."""
    lines = (
        db.query(ProductionTaskLine)
        .join(ProductionTask, ProductionTaskLine.task_id == ProductionTask.id)
        .filter(ProductionTask.is_active.is_(True))
        .all()
    )
    line_ids = [l.id for l in lines]
    report_aggregates = _line_report_aggregates(db, line_ids)
    issued_length_by_line = _issued_length_by_task_line(db, line_ids)

    demand_lines = []
    for line in lines:
        if line.material_id is None:
            continue  # строка без плёнки
        good, defect = report_aggregates.get(line.id, (0.0, 0.0))
        issued = issued_length_by_line.get(line.id, 0.0)
        shortfall = compute_shortfall_length_m(float(line.quantity_pieces), float(line.length_m), defect, issued)
        if shortfall <= 0:
            continue
        sw = (
            float(line.strip_width_mm)
            if line.strip_width_mm is not None
            else calc_default_strip_width(line.part_name, float(line.width_mm))
        )
        demand_lines.append(BlankDemandInputLine(line.material_id, line.color_id, line.thickness_id, sw, shortfall))

    supply_rows = (
        db.query(MaterialSku.material_id, MaterialSku.color_id, MaterialSku.thickness_id, MaterialUnit.width_mm, MaterialUnit.length_m)
        .join(MaterialSku, MaterialUnit.material_sku_id == MaterialSku.id)
        .filter(MaterialUnit.status == UnitStatus.NA_KHRANENII, MaterialUnit.production_task_line_id.is_(None),
                MaterialUnit.marked_illiquid.is_(False))  # неликвид (23.10)
        .all()
    )
    supply_lines = [
        BlankSupplyInputLine(material_id, color_id, thickness_id, float(width_mm), float(length_m))
        for material_id, color_id, thickness_id, width_mm, length_m in supply_rows
    ]

    rows = aggregate_blank_demand(demand_lines, supply_lines)
    if not rows:
        return []

    material_ids = {r.material_id for r in rows}
    color_ids = {r.color_id for r in rows}
    thickness_ids = {r.thickness_id for r in rows}
    materials = {m.id: m.name for m in db.query(Material).filter(Material.id.in_(material_ids)).all()}
    colors = {c.id: c.name for c in db.query(Color).filter(Color.id.in_(color_ids)).all()}
    thicknesses = {t.id: float(t.value_mm) for t in db.query(Thickness).filter(Thickness.id.in_(thickness_ids)).all()}

    return [
        BlankDemandLineOut(
            material=materials[r.material_id],
            color=colors[r.color_id],
            thickness=thicknesses[r.thickness_id],
            width_mm=r.width_mm,
            needed_length_m=r.needed_length_m,
            on_hand_length_m=r.on_hand_length_m,
            deficit_length_m=r.deficit_length_m,
        )
        for r in rows
    ]


@router.post("/production-tasks/manual", response_model=ProductionTaskOut, status_code=status.HTTP_201_CREATED)
def create_production_task_manual(
    payload: ProductionTaskManualCreate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductionTaskOut:
    _require_own_area(user, payload.area)
    task = ProductionTask(
        product_model_id=payload.product_model_id,
        quantity=payload.quantity,
        name=payload.name,
        external_order_ref=payload.external_order_ref,
        area=payload.area,
        created_by=user.id,
    )
    db.add(task)
    db.flush()
    for line_payload in payload.lines:
        if line_payload.line_id is not None:
            line = db.get(ProductionLine, line_payload.line_id)
            if line is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Линия не найдена")
            if line.area != payload.area:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Линия принадлежит другому участку, чем задание"
                )
        if line_payload.thickness <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Для строки «{line_payload.part_name or line_payload.color}» необходимо указать толщину плёнки",
            )
        material, color, thickness = find_or_create_material_color_thickness(
            db, material=line_payload.material, color=line_payload.color, thickness=line_payload.thickness
        )
        from app.services.film_aliases import save_alias
        save_alias(db, line_payload.color, material.id, color.id, thickness.id, source="задание", user_id=user.id)
        sw = (
            line_payload.strip_width_mm
            if line_payload.strip_width_mm is not None
            else calc_default_strip_width(line_payload.part_name, line_payload.width_mm)
        )
        db.add(
            ProductionTaskLine(
                task_id=task.id,
                line_id=line_payload.line_id,
                material_id=material.id,
                color_id=color.id,
                thickness_id=thickness.id,
                quantity_pieces=line_payload.quantity_pieces,
                width_mm=line_payload.width_mm,
                length_m=line_payload.length_m,
                strip_width_mm=sw,
                part_name=line_payload.part_name,
            )
        )
    try:
        attach_tasks_to_order(
            db, [task], name=payload.name, user_id=user.id, order_id=payload.production_order_id, ship_date=payload.ship_date
        )
    except OrderError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    db.commit()
    db.refresh(task)
    return _task_out(db, task)


@router.get("/production-operations", response_model=list[AreaOperationOut])
def list_area_operations(
    area: str, db: Session = Depends(get_db), user: User = Depends(view_tasks)
) -> list[AreaOperationOut]:
    """Операции техкарт, выполняемые на участке, — этапы деталей п/ф, кроме
    последнего этапа многоэтапной детали (там она уже готова и расходуется
    следующим переделом)."""
    out = []
    for s in (
        db.query(PartStage)
        .join(Part, Part.id == PartStage.part_id)
        .filter(PartStage.area == area, Part.is_active.is_(True))
        .order_by(Part.name, PartStage.sequence_order)
    ):
        orders = sorted(x.sequence_order for x in s.part.stages)
        if len(orders) > 1 and s.sequence_order == orders[-1]:
            continue
        out.append(
            AreaOperationOut(
                part_stage_id=s.id, part_id=s.part_id, part_name=s.part.name, stage_name=s.name,
                is_first=s.sequence_order == orders[0],
            )
        )
    return out


@router.post("/production-tasks/operations", response_model=ProductionTaskOut, status_code=status.HTTP_201_CREATED)
def create_operation_task(
    payload: OperationTaskCreate, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductionTaskOut:
    """Задание без плёнки на любой участок (этап 3 единой модели) — то же
    «Задание цеха», строки ссылаются на операцию техкарты или просто
    называют работу. length_m = 0: расход плёнки на штуку."""
    area = db.get(Area, payload.area)
    if area is None or not area.is_active:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Участок не найден")
    _require_own_area(user, payload.area)
    task = ProductionTask(name=payload.name, area=payload.area, created_by=user.id)
    db.add(task)
    db.flush()
    for lp in payload.lines:
        if lp.part_stage_id is not None:
            try:
                stage = validate_line_stage(db, task_area=payload.area, part_stage_id=lp.part_stage_id)
            except ValueError as e:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
            db.add(
                ProductionTaskLine(
                    task_id=task.id, quantity_pieces=lp.quantity_pieces, part_stage_id=stage.id,
                    part_id=stage.part_id, part_name=stage.part.name,
                    width_mm=stage.part.width_mm or 0, length_m=0,
                )
            )
        elif lp.name and lp.name.strip():
            db.add(
                ProductionTaskLine(
                    task_id=task.id, quantity_pieces=lp.quantity_pieces, part_name=lp.name.strip(),
                    width_mm=0, length_m=0,
                )
            )
        else:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Строка: выберите операцию или впишите работу")
    try:
        attach_tasks_to_order(
            db, [task], name=payload.name, user_id=user.id, order_id=payload.production_order_id, ship_date=payload.ship_date
        )
    except OrderError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    db.commit()
    db.refresh(task)
    return _task_out(db, task)


@router.post("/production-tasks/parse-naryad", response_model=NaryadParseResultOut)
async def parse_naryad(
    file: UploadFile = File(...), db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> NaryadParseResultOut:
    """Раздел про загрузку наряд-заказа — разбирает печатную форму
    («Перечень деталей столярных изделий», раздел «РАСКЛАДКА») в строки
    задания. Только предпросмотр: ничего не создаёт и не пишет в БД —
    материал/цвет/толщину плёнки и участок пользователь выбирает на
    фронтенде (файл их не содержит), после чего строки уходят в тот же
    POST /production-tasks/manual, что и при ручном/BOM-создании.
    enrich_naryad_lines — соответствие деталям и точная ширина штрипса
    из справочника вместо грубой формулы, тот же принцип, что уже есть у
    плана заготовок (parse_blank_plan ниже)."""
    data = await file.read()
    try:
        result = parse_naryad_xls_bytes(data)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Не удалось прочитать файл — убедитесь, что это .xls (Excel 97-2003) и он не повреждён",
        )
    if not result.lines:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="В файле не найдено ни одной строки с деталями")
    result = enrich_naryad_lines(db, result)
    return NaryadParseResultOut(
        suggested_name=result.suggested_name,
        lines=[NaryadParsedLineOut(**l.__dict__) for l in result.lines],
        order_number=result.order_number,
    )


@router.post("/production-tasks/naryad-resolve", response_model=NaryadParsedLineOut)
def naryad_resolve_line(payload: NaryadResolveIn, db: Session = Depends(get_db), user: User = Depends(manage_production)) -> NaryadParsedLineOut:
    """Нераспознанная строка наряда (15.10): пользователь выбрал позицию —
    размеры берутся из неё, цвет — из скобок названия, как у остальных
    строк; соответствие «название из файла → позиция» запоминается
    синонимом (справочник соответствий), и в следующий раз строка
    распознается сама."""
    from app.models.items import Item
    from app.services.item_aliases import add_alias
    from app.services.naryad_import import (
        NaryadParseResult, ParsedNaryadLine, _last_top_level_paren_group, base_name, item_dims,
    )

    item = db.get(Item, payload.item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Позиция не найдена")
    dims = item_dims(db, item)
    if dims is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"У позиции «{item.name}» не заданы размеры — выберите позицию с размерами в названии или у детали",
        )
    if payload.remember:
        add_alias(db, item, base_name(payload.part_name), source="наряд", user_id=user.id)
        db.commit()
    width_mm, length_m, strip = dims
    line = ParsedNaryadLine(
        part_name=payload.part_name.strip(), width_mm=width_mm, length_m=length_m, quantity_pieces=payload.quantity_pieces,
        strip_width_mm=strip, color_raw=_last_top_level_paren_group(payload.part_name), suggested_item_id=item.id,
    )
    enriched = enrich_naryad_lines(db, NaryadParseResult(suggested_name="", lines=[line])).lines[0]
    return NaryadParsedLineOut(**enriched.__dict__)


@router.post("/production-tasks/parse-blank-plan", response_model=BlankPlanParseResultOut)
async def parse_blank_plan(
    file: UploadFile = File(...), db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> BlankPlanParseResultOut:
    """Раздел про импорт плана заготовок (Excel) — лист планирования
    окутки/раскроя на дату («Номенклатура/Цвет/.../Заказ»), в отличие от
    наряд-заказа даёт цвет отдельно у каждой строки, поэтому материал
    подбирается построчно уже здесь (services.blank_plan_import.enrich_blank_plan_blocks),
    не общим полем на фронтенде. Один файл может содержать несколько
    листов и несколько блоков на лист (бок о бок) — каждый блок отдаётся
    отдельно, задание создаётся на каждый по отдельности (тот же
    POST /production-tasks/manual, что и у остальных способов) — только
    предпросмотр, в БД ничего не пишет."""
    data = await file.read()
    try:
        blocks = parse_blank_plan_xlsx_bytes(data)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Не удалось прочитать файл — убедитесь, что это .xlsx и он не повреждён"
        )
    if not blocks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Не найдено ни одного блока со строками для производства (везде «Заказ» = 0 или пусто)",
        )
    enriched = enrich_blank_plan_blocks(db, blocks)
    return BlankPlanParseResultOut(
        blocks=[
            BlankPlanBlockOut(
                sheet_name=b.sheet_name,
                suggested_name=b.suggested_name,
                lines=[BlankPlanParsedLineOut(**l.__dict__) for l in b.lines],
            )
            for b in enriched
        ]
    )


# --- Брак в производстве -------------------------------------------------


def _get_task_line(db: Session, task_id: int, line_id: int) -> ProductionTaskLine:
    line = (
        db.query(ProductionTaskLine)
        .filter(ProductionTaskLine.id == line_id, ProductionTaskLine.task_id == task_id)
        .first()
    )
    if line is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Строка задания не найдена")
    return line


@router.get("/production-tasks/{task_id}/lines/{line_id}/reports", response_model=list[ProductionTaskLineReportOut])
def list_task_line_reports(
    task_id: int, line_id: int, db: Session = Depends(get_db), user: User = Depends(view_production)
) -> list[ProductionTaskLineReport]:
    line = _get_task_line(db, task_id, line_id)
    _require_task_access(user, line.task)
    return (
        db.query(ProductionTaskLineReport)
        .filter(ProductionTaskLineReport.task_line_id == line_id)
        .order_by(ProductionTaskLineReport.reported_at.desc())
        .all()
    )


class DefectReplacementIn(BaseModel):
    source_id: int = Field(gt=0)
    quantity: int = Field(gt=0, strict=True)


def _get_defect_report(db: Session, user: User, report_id: int) -> ProductionTaskLineReport:
    report = db.get(ProductionTaskLineReport, report_id)
    if report is None or not report.counts_toward_line or float(report.defect_pieces) <= 0:
        raise HTTPException(404, "Производственный отчёт о браке не найден")
    _require_task_view(db, user, report.task_line.task)
    return report


@router.get("/production-defects/{report_id}/replacement")
def get_defect_replacement(
    report_id: int, db: Session = Depends(get_db), user: User = Depends(view_tasks),
) -> dict:
    from app.services.defect_replacements import report_replacements

    return report_replacements(db, _get_defect_report(db, user, report_id))


@router.post("/production-defects/{report_id}/replacement")
def create_defect_replacement(
    report_id: int, payload: DefectReplacementIn,
    db: Session = Depends(get_db), user: User = Depends(manage_production),
) -> dict:
    from app.services.defect_replacements import launch_replacement, report_replacements

    report = _get_defect_report(db, user, report_id)
    _require_task_access(user, report.task_line.task)
    launch_replacement(db, report, payload.source_id, payload.quantity, user.id)
    db.flush()
    result = report_replacements(db, report)
    db.commit()
    return result


def _build_operation_report(
    line: ProductionTaskLine,
    payload: ProductionTaskLineReportCreate,
    db: Session,
    user: User,
) -> list[ProductionTaskLineReport]:
    """Отчёт по строке с операцией техкарты (этап 3 единой модели — задание
    на любой участок): партии детали двигаются по её маршруту так же, как в
    бывших «Заданиях участкам» — первая операция рождает партию, средняя
    переводит дальше по FIFO, брак списывается с партий этой операции. Рулон
    не нужен. Без commit — как и весь _build_task_line_report."""
    if payload.material_unit_id is not None:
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
    input_stage = sanding if sanding and sanding.sequence_order < stage.sequence_order else None
    output_skip_id = sanding.id if sanding and input_stage is None else None
    if payload.counts_toward_line:
        try:
            # Партии самой позиции — если это деталь п/ф (у изделия своих
            # партий пока нет, только счёт штук).
            if stage.part is not None:
                apply_report_to_part_units(
                    db, stage=stage, area=line.task.area, good_pieces=payload.good_pieces,
                    defect_pieces=payload.defect_pieces, defect_reason=payload.defect_reason, note=payload.note,
                    user_id=user.id, occurred_at=datetime.now(timezone.utc),
                    starts_part_after_blank=line.starts_part_after_blank or bool(input_stage and input_stage.sequence_order == 1),
                    skip_stage_id=output_skip_id,
                )
            # Комплектующие, которые по составу расходуются на этой операции
            # (единая модель, п.4): и на годные, и на брак.
            consume_components_at_operation(
                db, stage=stage, area=line.task.area, quantity=payload.good_pieces + payload.defect_pieces,
                user_id=user.id, task_id=line.task_id, task_line_id=line.id,
                input_stage_id=input_stage.id if input_stage else None,
                component_snapshot=line.component_snapshot,
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e)) from e
    report = ProductionTaskLineReport(
        task_line_id=line.id,
        assignment_id=payload.assignment_id,
        good_pieces=payload.good_pieces,
        defect_pieces=payload.defect_pieces,
        defect_reason=payload.defect_reason,
        note=payload.note,
        reported_by=user.id,
        counts_toward_line=payload.counts_toward_line,
        kind=payload.kind,
    )
    db.add(report)
    db.flush()
    # последняя операция изделия (упаковка) — на склад готовой продукции (06.10)
    receive_from_report(db, line=line, stage=stage, report=report, user_id=user.id)
    return [report]


def _build_task_line_report(
    task_id: int,
    line_id: int,
    payload: ProductionTaskLineReportCreate,
    db: Session,
    user: User,
) -> list[ProductionTaskLineReport]:
    """Собрать (и добавить в сессию через db.add_all, БЕЗ db.commit) строки
    отчёта для одного payload — раздел про атомарное сохранение пачки
    отчётов одним запросом (см. create_task_line_reports_batch): раньше
    "Задания цеха"/"Ежедневка" слали несколько независимых HTTP-запросов
    одним Promise.all на один клик "Сохранить" (основной good_pieces +
    по одной записи на каждую причину брака + по одной на каждый
    доп. рулон/остаток) — если ОДИН из них падал (чаще всего "недостаточно
    партий п/ф" на основном good_pieces), остальные уже успевали
    закоммититься по отдельности, а форма это никак не отслеживала:
    повторный клик "Сохранить" переслал ВСЕ вызовы заново, задваивая уже
    прошедшие (реальный случай — брак 15 шт списался 8 раз как 120, потому
    что 7 из 8 попыток были именно такими повторами). Здесь — та же логика
    построения строк отчёта, что раньше жила прямо в create_task_line_report,
    вынесена в общую функцию без собственного commit, чтобы вызывающий код
    мог собрать НЕСКОЛЬКО payload'ов одного клика в одну транзакцию и
    закоммитить (или откатить) их разом."""
    line = _get_task_line(db, task_id, line_id)
    _require_task_access(user, line.task)  # отчёт — только по своему участку (14.10)
    if payload.counts_toward_line and payload.kind is None:
        from app.services.defect_replacements import check_capacity

        check_capacity(db, line, float(payload.good_pieces + payload.defect_pieces))

    area = db.get(Area, line.task.area)
    requires_daily_plan = area is None or area.requires_daily_plan
    from app.core.security import get_permission_codes
    is_manager = user.is_superuser or ("production_tasks.manage" in get_permission_codes(user))
    if payload.assignment_id is not None:
        assignment = db.get(ProductionTaskLineAssignment, payload.assignment_id)
        if assignment is None or assignment.task_line_id != line_id:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Распределение не найдено для этой строки задания")
    elif (
        requires_daily_plan
        and not is_manager
        and (area is not None and area.requires_roll_on_report)
        and db.query(PlanSlot.id).filter(PlanSlot.task_line_id == line.id).first() is None
    ):
        # Строка в планировщике уже разложена по дням — план и есть распределение.
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Для этого участка отчёт должен быть привязан к распределению по дням")
    if line.part_stage_id is not None:
        return _build_operation_report(line, payload, db, user)
    if payload.material_unit_id is not None:
        unit = db.get(MaterialUnit, payload.material_unit_id)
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
            if unit.production_task_line_id == line_id:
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
                        cuts_film_on_site(db, task_area)
                        or strip_width_fits(
                            float(unit.width_mm), _line_effective_strip_width(line),
                            set(equivalent_widths(db, _line_effective_strip_width(line))), _strip_over_mm(db),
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
                        cuts_film_on_site(db, src_task.area)
                        or strip_width_fits(
                            float(unit.width_mm), _line_effective_strip_width(line),
                            set(equivalent_widths(db, _line_effective_strip_width(line))), _strip_over_mm(db),
                        )
                    )
                )
        if not (status_ok and line_ok):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=_roll_mismatch_reason(db, unit, line))
    elif area is not None and area.requires_roll_on_report and line.material_id is not None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Для этого участка отчёт должен быть привязан к рулону")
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
        # Обычный путь (без п/ф-этапов, либо отчёт без good_pieces вовсе)
        if (
            payload.material_unit_id is None
            and line.material_id is not None
            and float(line.length_m) > 0
            and (payload.good_pieces > 0 or payload.defect_pieces > 0)
        ):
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
    db.add_all(reports)
    db.flush()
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


@router.post(
    "/production-tasks/{task_id}/lines/{line_id}/reports",
    response_model=ProductionTaskLineReportOut,
    status_code=status.HTTP_201_CREATED,
)
def create_task_line_report(
    task_id: int,
    line_id: int,
    payload: ProductionTaskLineReportCreate,
    db: Session = Depends(get_db),
    user: User = Depends(report_production),
) -> ProductionTaskLineReport:
    """Отчёт о факте производства (раздел про брак в производстве) — не
    мутирует ProductionTaskLine.quantity_pieces (неизменная цель),
    накопительный журнал, остаток считается на лету при сборке
    ProductionTaskOut (см. _line_report_aggregates) — так остаток
    "видит" сумму по нескольким отчётам (например, за разные смены).
    Обычно привязан к конкретной записи распределения (раздел про брак по
    дням) — мастер отчитывается за конкретный день/линию, не за строку
    задания в целом. Исключение — участок с Area.requires_daily_plan=False
    (раздел про отключение распределения по дням): там распределений и не
    предполагается, отчёт принимается без assignment_id."""
    _check_report_sanity(db, line_id, [payload], user)
    _check_previous_stage_confirmation(db, line_id, [payload])
    reports = _build_task_line_report(task_id, line_id, payload, db, user)
    _stamp_report_line(db, task_id, payload, reports)
    _stamp_report_film(payload, reports)
    db.flush()
    if payload.close_previous_stages and float(payload.good_pieces or 0) > 0:
        _close_previous_stages(db, line_id, float(payload.good_pieces), user)
    _close_used_up(db, payload, user)
    from app.services.part_units import close_exhausted

    close_exhausted(db, [r.part_unit_id for r in reports], user.id)  # пустые партии — закрыть (19.10)
    db.commit()
    for r in reports:
        db.refresh(r)
    from app.services.realtime import publish_event

    publish_event("tasks", {"task_id": task_id, "line_id": line_id})
    return reports[-1]


def _line_op_seq(db: Session, line: ProductionTaskLine, area: str | None) -> int:
    if line.part_stage_id:
        stage = db.get(PartStage, line.part_stage_id)
        if stage is not None:
            return int(stage.sequence_order or 0)
    from app.services.operation_sequence import area_operation_sequence

    return area_operation_sequence(area or "", line.part_name)


def _close_previous_stages(
    db: Session, line_id: int, good_pieces: float, user: User
) -> None:
    """Дозакрывает предыдущие незакрытые этапы той же исходной строки заказа."""
    line = db.get(ProductionTaskLine, line_id)
    if not line or good_pieces <= 0:
        return
    from app.services.defect_replacements import check_capacity, replacement_credits

    gaps = _previous_stage_gaps(db, line, good_pieces)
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
                    note="Автозакрытие при отметке последующего этапа",
                )
            )
            if reported_good + missing + sum(credits.get(prev_line.id, {}).values()) >= target_qty:
                prev_line.is_closed = True


def _previous_stage_gaps(
    db: Session, line: ProductionTaskLine, good_pieces: float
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

    routed_sources = None
    if task.production_order_id and line.part_stage_id:
        from app.services.planning import order_chains, previous_order_line_sources

        order = db.get(ProductionOrder, task.production_order_id)
        if order is not None:
            routed_sources = previous_order_line_sources(order_chains(db, order), line.id, order_line_ids)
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


def _check_previous_stage_confirmation(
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
    gaps = _previous_stage_gaps(db, line, good)
    _raise_previous_stage_confirmation({previous.id: (previous, missing) for previous, missing in gaps})


def _task_previous_stage_gaps(db: Session, lines: list[ProductionTaskLine]) -> dict[int, tuple[ProductionTaskLine, float]]:
    gaps: dict[int, tuple[ProductionTaskLine, float]] = {}
    for line in lines:
        for previous, missing in _previous_stage_gaps(db, line, float(line.quantity_pieces or 0)):
            old = gaps.get(previous.id)
            gaps[previous.id] = (previous, max(old[1] if old else 0.0, missing))
    return gaps


def _raise_previous_stage_confirmation(gaps: dict[int, tuple[ProductionTaskLine, float]]) -> None:
    if not gaps:
        return
    names = sorted({line.part_name or "этап участка" for line, _ in gaps.values()})
    preview = ", ".join(names[:4]) + (f" и ещё {len(names) - 4}" if len(names) > 4 else "")
    total = sum(missing for _, missing in gaps.values())
    raise HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "confirm": "close_previous_stages",
            "message": f"Есть незакрытые предыдущие этапы ({preview}). Закрыть их автоматически на {total:g} шт вместе с закрытием? Подтвердите только если детали фактически изготовлены.",
        },
    )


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


@router.post(
    "/production-tasks/{task_id}/lines/{line_id}/reports/batch",
    response_model=list[ProductionTaskLineReportOut],
    status_code=status.HTTP_201_CREATED,
)
def create_task_line_reports_batch(
    task_id: int,
    line_id: int,
    payloads: list[ProductionTaskLineReportCreate],
    db: Session = Depends(get_db),
    user: User = Depends(report_production),
) -> list[ProductionTaskLineReport]:
    """Один клик "Сохранить отчёт" в "Заданиях цеха"/"Ежедневке" почти
    всегда означает НЕСКОЛЬКО payload'ов сразу на одну строку (основной
    good_pieces + по одной записи на каждую причину брака + по одной на
    каждый доп. рулон/остаток) — раньше фронт слал их отдельными
    независимыми запросами (Promise.all), и если ОДИН из них падал
    (обычно "недостаточно партий п/ф" на основном good_pieces), остальные
    уже успевали закоммититься по отдельности за секунду до этого — форма
    об этом не знала и просто показывала общую ошибку. Повторный клик
    "Сохранить" пересылал ВСЕ payload'ы заново, задваивая уже прошедшие
    (реальный случай — 15 шт брака списались 8 раз как 120, потому что 7
    из 8 попыток были именно такими повторами частично успешного пакета).

    Здесь — вся пачка одной транзакцией: если ХОТЯ БЫ ОДИН payload падает,
    ничего не коммитится вообще (db.commit() только один раз, в самом
    конце) — исходная строка просто остаётся как была, повторный клик
    безопасен."""
    _check_report_sanity(db, line_id, payloads, user)
    _check_previous_stage_confirmation(db, line_id, payloads)
    _adjust_primary_film_for_extra_rolls(db, line_id, payloads)
    reports: list[ProductionTaskLineReport] = []
    for payload in payloads:
        built = _build_task_line_report(task_id, line_id, payload, db, user)
        _stamp_report_line(db, task_id, payload, built)
        _stamp_report_film(payload, built)
        reports.extend(built)
        db.flush()
        if payload.close_previous_stages and float(payload.good_pieces or 0) > 0:
            _close_previous_stages(db, line_id, float(payload.good_pieces), user)
        _close_used_up(db, payload, user)
    from app.services.part_units import close_exhausted

    close_exhausted(db, [r.part_unit_id for r in reports], user.id)  # пустые партии — закрыть (19.10)
    db.commit()
    for r in reports:
        db.refresh(r)
    return reports


# --- Распределение по линиям ---------------------------------------------


def _assignment_out(
    db: Session,
    a: ProductionTaskLineAssignment,
    produced_good_pieces: float = 0.0,
    defect_pieces: float = 0.0,
    material_unit_id: int | None = None,
) -> ProductionTaskLineAssignmentOut:
    line = db.get(ProductionLine, a.line_id)
    issued_length_m = None
    remaining_length_m = None
    if material_unit_id is not None:
        unit = db.get(MaterialUnit, material_unit_id)
        if unit is not None:
            issued_length_m = float(unit.length_m)
            remaining_length_m = round(
                max(0.0, issued_length_m - _unit_consumed_length_m(db, unit.id)), 2
            )
    return ProductionTaskLineAssignmentOut(
        id=a.id,
        line_id=a.line_id,
        line_name=line.name if line else "—",
        date=a.date,
        employee_names=a.employee_names,
        quantity_pieces=float(a.quantity_pieces),
        created_by=a.created_by,
        created_at=a.created_at,
        produced_good_pieces=produced_good_pieces,
        defect_pieces=defect_pieces,
        material_unit_id=material_unit_id,
        issued_length_m=issued_length_m,
        remaining_length_m=remaining_length_m,
    )


@router.get(
    "/production-tasks/{task_id}/lines/{line_id}/assignments", response_model=list[ProductionTaskLineAssignmentOut]
)
def list_task_line_assignments(
    task_id: int, line_id: int, db: Session = Depends(get_db), user: User = Depends(view_production)
) -> list[ProductionTaskLineAssignmentOut]:
    line = _get_task_line(db, task_id, line_id)
    _require_task_access(user, line.task)
    assignments = (
        db.query(ProductionTaskLineAssignment)
        .filter(ProductionTaskLineAssignment.task_line_id == line_id)
        .order_by(ProductionTaskLineAssignment.date.desc(), ProductionTaskLineAssignment.created_at.desc())
        .all()
    )
    report_aggs = _assignment_report_aggregates(db, [a.id for a in assignments])
    return [_assignment_out(db, a, *report_aggs.get(a.id, (0.0, 0.0, None))) for a in assignments]


@router.post(
    "/production-tasks/{task_id}/lines/{line_id}/assignments",
    response_model=ProductionTaskLineAssignmentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_task_line_assignment(
    task_id: int,
    line_id: int,
    payload: ProductionTaskLineAssignmentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(report_production),
) -> ProductionTaskLineAssignmentOut:
    """Раздел про распределение по линиям — начальник участка расписывает
    строку задания по линиям/дням/сотрудникам отдельным шагом после того,
    как задание уже поставлено на участок (не мутирует саму строку задания,
    накопительный журнал — тот же приём, что ProductionTaskLineReport)."""
    _guard_task(db, user, task_id)  # только свой участок без «Задания всех участков» (14.10)
    task_line = _get_task_line(db, task_id, line_id)
    line = db.get(ProductionLine, payload.line_id)
    if line is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Линия не найдена")
    task = db.get(ProductionTask, task_line.task_id)
    if line.area != task.area:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Линия принадлежит другому участку, чем задание"
        )
    assigned_so_far = float(
        db.query(func.coalesce(func.sum(ProductionTaskLineAssignment.quantity_pieces), 0))
        .filter(ProductionTaskLineAssignment.task_line_id == line_id)
        .scalar()
    )
    if assigned_so_far + payload.quantity_pieces > float(task_line.quantity_pieces):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Распределено уже {assigned_so_far:g} из {float(task_line.quantity_pieces):g} шт. — "
                f"нельзя добавить ещё {payload.quantity_pieces:g}"
            ),
        )
    # День работы задаётся в планировщике: если строка там стоит,
    # распределять можно только на её дни (объединение экранов, 29.09).
    plan_days = sorted({d for (d,) in db.query(PlanSlot.date).filter(PlanSlot.task_line_id == line_id)})
    if plan_days and payload.date not in plan_days:
        days = ", ".join(d.strftime("%d.%m") for d in plan_days)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"В планировщике строка стоит на {days}. Другой день — перенесите строку в планировщике.",
        )
    find_or_create_employees(db, payload.employee_names.split(","))
    assignment = ProductionTaskLineAssignment(
        task_line_id=line_id,
        line_id=payload.line_id,
        date=payload.date,
        employee_names=payload.employee_names,
        quantity_pieces=payload.quantity_pieces,
        created_by=user.id,
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    return _assignment_out(db, assignment)


@router.get("/production-tasks/{task_id}", response_model=ProductionTaskOut)
def get_production_task(task_id: int, db: Session = Depends(get_db), user: User = Depends(view_tasks)) -> ProductionTaskOut:
    task = db.get(ProductionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")
    _require_task_view(db, user, task)
    return _task_out(db, task)


@router.get("/production-tasks/{task_id}/card", response_model=TaskCardOut)
def get_task_card(task_id: int, db: Session = Depends(get_db), user: User = Depends(view_tasks)) -> TaskCardOut:
    """Карточка задания: заказ, связанные задания и история отчётов.
    Связанные показываются и мастеру другого участка — окутке нужно видеть,
    готов ли её п/ф, а п/ф — для какой окутки он делается."""
    from app.models.write_off_reasons import WriteOffReasonEntry

    task = db.get(ProductionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")
    _require_task_view(db, user, task)
    order = db.get(ProductionOrder, task.production_order_id) if task.production_order_id else None
    for_task = db.get(ProductionTask, task.for_task_id) if task.for_task_id else None
    pf_tasks = db.query(ProductionTask).filter(ProductionTask.for_task_id == task.id).order_by(ProductionTask.id).all()
    lines = {ln.id: ln for ln in task.lines}
    stage_ids = {ln.part_stage_id for ln in task.lines if ln.part_stage_id}
    stage_names = {st.id: st.name for st in db.query(PartStage).filter(PartStage.id.in_(stage_ids))} if stage_ids else {}
    ops = {ln.id: stage_names.get(ln.part_stage_id) for ln in task.lines}
    reasons = {r.code: r.name for r in db.query(WriteOffReasonEntry)}
    reps = (
        db.query(ProductionTaskLineReport, User.full_name)
        .outerjoin(User, User.id == ProductionTaskLineReport.reported_by)
        .filter(ProductionTaskLineReport.task_line_id.in_(list(lines) or [0]))
        .order_by(ProductionTaskLineReport.reported_at.desc(), ProductionTaskLineReport.id.desc())
        .limit(300)
        .all()
    )
    from app.services.defect_replacements import related_tasks

    origin_task, replacement_tasks = related_tasks(db, set(lines))

    return TaskCardOut(
        replacement_origin_task_id=origin_task, replacement_task_ids=replacement_tasks,
        order=TaskCardOrderOut(id=order.id, name=order.name, status=order.status, ship_date=order.ship_date) if order else None,
        for_task=_task_out(db, for_task) if for_task else None,
        pf_tasks=[_task_out(db, t) for t in pf_tasks],
        reports=[
            TaskCardReportOut(
                id=r.id, reported_at=r.reported_at, user_name=name, part_name=lines[r.task_line_id].part_name,
                operation_name=ops.get(r.task_line_id), good_pieces=float(r.good_pieces), defect_pieces=float(r.defect_pieces),
                defect_reason_name=reasons.get(r.defect_reason, r.defect_reason) if r.defect_reason else None,
                material_unit_id=r.material_unit_id, note=r.note,
            )
            for r, name in reps
        ],
    )


@router.get("/production-tasks/{task_id}/job-card", response_model=JobCardOut)
def get_task_job_card(
    task_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(view_tasks),
) -> JobCardOut:
    """Сменный наряд-задание / маршрутная карта на станок (Job Card).
    Включает шапку, QR-код, сводку сырья и детализацию по деталям для планшета и печати А4.
    """
    from app.services.job_card import build_job_card

    task = db.get(ProductionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")
    _require_task_view(db, user, task)
    task_out = _task_out(db, task)
    return build_job_card(db, task, task_out)


@router.patch("/production-tasks/{task_id}/lines/{line_id}", response_model=ProductionTaskOut)
def update_task_line_spec(
    task_id: int,
    line_id: int,
    payload: ProductionTaskLineSpecUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(manage_production),
) -> ProductionTaskOut:
    """Правка размера/штрипса/материала уже в созданном задании (пока
    размеры ещё тестируются и не всегда хватает нужной номенклатуры) —
    раньше единственный способ поправить их был через справочник деталей
    (sync_part_to_task_lines) или через "исправление" прямо на резке
    (override_strip_width/override_material в units.py); здесь то же
    самое, но явно, из самого задания, без похода в другой экран."""
    _guard_task(db, user, task_id)  # только свой участок без «Задания всех участков» (14.10)
    line = db.get(ProductionTaskLine, line_id)
    if line is None or line.task_id != task_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Строка задания не найдена")
    if line.id in task_lines_with_progress(db, [line.id]):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="По этой строке уже была резка, отчёт о выпуске или распределение по линии — менять размер/материал задним числом небезопасно",
        )
    if payload.width_mm is not None:
        line.width_mm = payload.width_mm
    if payload.length_m is not None:
        line.length_m = payload.length_m
    if "strip_width_mm" in payload.model_fields_set:
        line.strip_width_mm = payload.strip_width_mm
    if payload.sku_id is not None:
        sku = db.get(MaterialSku, payload.sku_id)
        if sku is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Позиция номенклатуры не найдена")
        line.material_id = sku.material_id
        line.color_id = sku.color_id
        line.thickness_id = sku.thickness_id
    db.commit()
    task = db.get(ProductionTask, task_id)
    return _task_out(db, task)


class LineIlliquidIn(BaseModel):
    value: bool


@router.patch("/production-tasks/{task_id}/lines/{line_id}/illiquid", response_model=ProductionTaskOut)
def set_line_illiquid(
    task_id: int,
    line_id: int,
    payload: LineIlliquidIn,
    db: Session = Depends(get_db),
    user: User = Depends(manage_production),
) -> ProductionTaskOut:
    """Строка «из неликвида» (23.10): подбор, резерв и донор — только рулоны с
    пометкой неликвид; снять — обратно на обычные рулоны. Резерв строки
    перекладывается сразу (если резерв включён)."""
    from app.services import film_reserve

    _guard_task(db, user, task_id)
    line = db.get(ProductionTaskLine, line_id)
    if line is None or line.task_id != task_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Строка задания не найдена")
    if line.material_id is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="У строки нет плёнки")
    if bool(line.use_illiquid) != payload.value:
        line.use_illiquid = payload.value
        db.flush()
        if film_reserve.enabled(db):
            film_reserve.release_lines(db, [line.id], user.id, "строка переведена " + ("на неликвид" if payload.value else "на обычные рулоны"))
            db.flush()
            film_reserve.reserve_lines(db, [line], user.id)
    db.commit()
    return _task_out(db, db.get(ProductionTask, task_id))


def delete_production_task_impl(db: Session, task: ProductionTask) -> None:
    """Раздел про удаление сущностей — общая guarded-логика, вызывается и
    прямым DELETE суперпользователя, и одобрением заявки на удаление
    (api/deletion_requests.py). Единицы, реально выданные по строкам
    этого задания, — если по заданию уже была движуха, его не удаляют, а
    оставляют как есть (задание либо ещё пустое, либо часть истории
    склада — архивировать такое тоже можно, см. is_active)."""
    line_ids = [l.id for l in task.lines]
    from app.services.defect_replacements import has_replacement_history

    if has_replacement_history(db, set(line_ids)):
        raise HTTPException(409, "Задание связано с заменой брака и должно остаться в истории")
    has_units = (
        bool(line_ids) and db.query(MaterialUnit.id).filter(MaterialUnit.production_task_line_id.in_(line_ids)).first() is not None
    )
    if has_units:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Нельзя удалить задание — по нему уже выдавалась плёнка. Такое задание остаётся в истории склада.",
        )
    order_id = task.production_order_id
    from app.services import film_reserve

    film_reserve.release_task(db, task, None, "задание удалено")
    db.delete(task)
    sync_task_order(db, order_id)


@router.delete("/production-tasks/{task_id}", response_model=DeleteResultOut)
def delete_production_task(
    task_id: int, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> DeleteResultOut:
    _guard_task(db, user, task_id)  # только свой участок без «Задания всех участков» (14.10)
    task = db.get(ProductionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")
    if not user.is_superuser:
        label = f"Задание №{task.id} — {task.name or (db.get(ProductModel, task.product_model_id).name if task.product_model_id else 'без названия')}"
        request_deletion(db, entity_type="production_task", entity_id=task.id, entity_label=label, requested_by=user.id)
        db.commit()
        return DeleteResultOut(deleted=False, requested=True)
    delete_production_task_impl(db, task)
    db.commit()
    return DeleteResultOut(deleted=True, requested=False)


@router.patch("/production-tasks/{task_id}/archive", response_model=ProductionTaskOut)
def archive_production_task(
    task_id: int, is_active: bool, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductionTaskOut:
    _guard_task(db, user, task_id)  # только свой участок без «Задания всех участков» (14.10)
    task = db.get(ProductionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")
    if not is_active:
        from app.services.defect_replacements import check_capacity

        for line in task.lines:
            check_capacity(db, line, 0, close=True)
    task.is_active = is_active
    if not is_active:
        from app.services import film_reserve

        film_reserve.release_task(db, task, user.id, "задание в архиве")
    sync_task_order(db, task.production_order_id)
    db.commit()
    db.refresh(task)
    return _task_out(db, task)


@router.post("/production-tasks/{task_id}/complete", response_model=ProductionTaskOut)
def complete_production_task(
    task_id: int,
    close_previous_stages: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(manage_production),
) -> ProductionTaskOut:
    """«Закрыть: всё сделано» для одного задания (см. complete_tasks):
    остаток строк засчитывается без рулона, задание в архив."""
    _guard_task(db, user, task_id)  # только свой участок без «Задания всех участков» (14.10)
    task = db.get(ProductionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")
    if not close_previous_stages:
        _raise_previous_stage_confirmation(_task_previous_stage_gaps(db, task.lines))
    complete_tasks(db, [task], user.id)
    if close_previous_stages:
        for line in task.lines:
            _close_previous_stages(db, line.id, float(line.quantity_pieces or 0), user)
    from app.services import film_reserve

    film_reserve.release_task(db, task, user.id, "задание закрыто")
    sync_task_order(db, task.production_order_id)
    db.commit()
    db.refresh(task)
    return _task_out(db, task)


class CompleteLineIn(BaseModel):
    line_id: int
    done_pieces: float = Field(ge=0)  # сделано всего по строке
    close: bool = True


class CompleteLinesIn(BaseModel):
    lines: list[CompleteLineIn] = Field(min_length=1)
    close_previous_stages: bool = False


@router.post("/production-tasks/{task_id}/complete-lines", response_model=ProductionTaskOut)
def complete_production_task_lines(
    task_id: int, payload: CompleteLinesIn, db: Session = Depends(get_db), user: User = Depends(manage_production)
) -> ProductionTaskOut:
    """«Закрыть по позициям» (15.10): у каждой строки — сколько сделано всего;
    недостающее засчитывается без рулона, как «всё сделано» (плёнку и п/ф не
    трогает), строка закрывается. Закрыты все строки — задание в архив."""
    from app.services import film_reserve
    from app.services.production_orders import close_line_done

    _guard_task(db, user, task_id)
    task = db.get(ProductionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Задание не найдено")
    by_id = {l.id: l for l in task.lines}
    if not payload.close_previous_stages:
        previous_gaps: dict[int, tuple[ProductionTaskLine, float]] = {}
        for item in payload.lines:
            line = by_id.get(item.line_id)
            if line is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Строка {item.line_id} не из этого задания")
            if item.close:
                for previous, missing in _previous_stage_gaps(db, line, item.done_pieces):
                    old = previous_gaps.get(previous.id)
                    previous_gaps[previous.id] = (previous, max(old[1] if old else 0.0, missing))
        _raise_previous_stage_confirmation(previous_gaps)
    for item in payload.lines:
        line = by_id.get(item.line_id)
        if line is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Строка {item.line_id} не из этого задания")
        close_line_done(db, line, item.done_pieces, user.id, close=item.close)
        if item.close and payload.close_previous_stages:
            db.flush()
            _close_previous_stages(db, line.id, item.done_pieces, user)
        if item.close:
            film_reserve.release_lines(db, [line.id], user.id, "строка закрыта")
    if all(l.is_closed for l in task.lines):
        task.is_active = False
        film_reserve.release_task(db, task, user.id, "задание закрыто")
    db.flush()
    sync_task_order(db, task.production_order_id)
    db.commit()
    db.refresh(task)
    return _task_out(db, task)


@router.patch("/production-tasks/{task_id}/lines/{line_id}/close", response_model=ProductionTaskOut)
def close_task_line(
    task_id: int,
    line_id: int,
    is_closed: bool,
    db: Session = Depends(get_db),
    user: User = Depends(manage_production),
) -> ProductionTaskOut:
    """Закрыть/переоткрыть ОДНУ строку задания по выдаче (раздел про
    закрытие строки задания по выдаче) — та же механика, что
    archive_production_task выше, но не для всего задания целиком: часто
    в одном задании соседствуют строки, которые реально ещё идут, и
    строки, по которым всё уже физически улажено (выдано, возвращено,
    списано) заднем числом, пока отчёты только дозаводятся. Флаг не
    трогает shortfall_length_m/remaining_pieces/отчёты — это ручное
    решение поверх них, скрывающее строку из Issue.tsx (не из
    TasksTab.tsx — там она остаётся видна с пометкой)."""
    _guard_task(db, user, task_id)  # только свой участок без «Задания всех участков» (14.10)
    line = db.get(ProductionTaskLine, line_id)
    if line is None or line.task_id != task_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Строка задания не найдена")
    line.is_closed = is_closed
    if is_closed:
        from app.services import film_reserve

        film_reserve.release_lines(db, [line.id], user.id, "строка закрыта по выдаче")
    db.commit()
    task = db.get(ProductionTask, task_id)
    return _task_out(db, task)


@router.patch("/production-tasks/{task_id}/lines/{line_id}/close-production", response_model=ProductionTaskOut)
def close_production_line(
    task_id: int,
    line_id: int,
    production_closed: bool,
    db: Session = Depends(get_db),
    user: User = Depends(report_production),
) -> ProductionTaskOut:
    """Явно завершить/возобновить работу по строке в ПРОИЗВОДСТВЕ.
    Закрыть может и мастер своего участка (из быстрого отчёта, 01.10),
    вернуть закрытую в работу — только управляющий заданиями.
    (раздел про автоматический уход строк из очереди «Выдачи» + явное
    завершение) — независимая ось от close_task_line/is_closed выше
    (тот про выдачу/остаток рулона): этот флаг про то, что строку
    больше не предлагают для новых отчётов о производстве (TasksTab.tsx
    "Отчитаться о производстве"/"Распределить по дням",
    MasterQuickReportPanel.tsx). Отчёт о производстве обычно подаётся
    по дням (сегодня 30 шт, завтра ещё) — значит, саму возможность
    отчитаться нельзя блокировать автоматически по remaining_pieces
    (план могут пересмотреть в бо́льшую сторону уже после того, как
    изначальный был выполнен) — только этим ручным флагом, который
    сам никогда не выставляется автоматически."""
    line = db.get(ProductionTaskLine, line_id)
    if line is None or line.task_id != task_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Строка задания не найдена")
    _require_task_access(user, db.get(ProductionTask, task_id))
    if not production_closed and not (user.is_superuser or "production_tasks.manage" in get_permission_codes(user)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Вернуть строку в работу может начальник цеха")
    if production_closed:
        from app.services.defect_replacements import check_capacity

        check_capacity(db, line, 0, close=True)
    line.production_closed = production_closed
    db.commit()
    task = db.get(ProductionTask, task_id)
    return _task_out(db, task)


@router.delete("/product-models/{model_id}")
def delete_product_model(
    model_id: int, db: Session = Depends(get_db), user: User = Depends(manage_production)
):
    model = db.get(ProductModel, model_id)
    if model is not None:
        db.delete(model)
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class SmartBatchingApplyIn(BaseModel):
    area: str
    line_ids: list[int]


@router.get("/smart-batching-preview")
def get_smart_batching_preview(
    area: str,
    target_date: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("production_tasks.manage", "production_tasks.view", "production_tasks.report")),
) -> dict:
    """Предпросмотр умной оптимизации очередей заданий (Smart Batching): группировка по декорам и ширинам."""
    from app.services.smart_batching import plan_smart_batching

    result = plan_smart_batching(db, area=area, target_date=target_date)
    return result.to_dict()


@router.post("/smart-batching-apply")
def apply_smart_batching_endpoint(
    payload: SmartBatchingApplyIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("production_tasks.manage")),
) -> dict:
    """Применение оптимизированной последовательности очередей заданий."""
    from app.services.smart_batching import apply_smart_batching

    return apply_smart_batching(
        db,
        area=payload.area,
        optimized_line_ids=payload.line_ids,
        user_id=user.id,
    )

class StripPoolAdjustIn(BaseModel):
    area: str
    material_id: int
    color_id: int
    thickness_id: int | None = None
    target_width_mm: float
    actual_meters: float
    note: str | None = None


class StripPoolAdjustOut(BaseModel):
    ok: bool
    area: str
    target_width_mm: float
    previous_meters: float
    actual_meters: float
    delta_meters: float
    active_units_count: int


@router.post("/production-tasks/strip-pool/adjust", response_model=StripPoolAdjustOut)
def adjust_strip_pool_endpoint(
    payload: StripPoolAdjustIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("production_tasks.manage", "production_tasks.report", "part_units.manage")),
):
    """Экспресс-инвентаризация пула штрипсов на участке (сверка и фиксация фактического остатка в метрах)."""
    from app.services.film_pool import adjust_strip_pool_stock

    try:
        res = adjust_strip_pool_stock(
            db,
            area=payload.area,
            material_id=payload.material_id,
            color_id=payload.color_id,
            thickness_id=payload.thickness_id,
            target_width_mm=payload.target_width_mm,
            actual_meters=payload.actual_meters,
            user_id=user.id,
            note=payload.note,
        )
        db.commit()
        return res
    except ValueError as e:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e))

