"""Монитор производства (08.10.2026) — как Excel «Монитор … запуск»: по всем
открытым заданиям участкам сразу — план, сделано, брак, остаток. Отдаёт
плоский список строк заданий; сводки «по участкам», «заказы × участки» и
лист участка собирает экран (одни и те же строки, разные срезы)."""

import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, selectinload

from app.core.security import require_permission
from app.db.session import get_db
from app.models.areas import Area
from app.models.customer_orders import CustomerOrder, CustomerOrderLine
from app.models.dictionaries import Color, Material, Part, Thickness
from app.models.items import Item, ItemType
from app.models.production import PlanSlot, ProductionTask, ProductionTaskLine, ProductionTaskLineReport
from app.models.production_orders import ORDER_RELEASED, ProductionOrder, ProductionOrderLine
from app.models.sites import Site
from app.schemas.production import RouteDependency
from app.services.route_dependencies import completed_preparation_quantity, route_links
from app.services.route_snapshot import operation_site, stage_for_line, task_site
from app.services.door_cols import door_cols
from app.services.item_attrs import effective_direction
from app.services.operation_sequence import area_operation_sequence
from app.services.task_line_sources import has_missing_order_source, source_allocations

router = APIRouter(prefix="/production-monitor", tags=["production-monitor"])
view = require_permission("production_tasks.manage", "production_tasks.view", "production_tasks.report", "reports.view")


class MonitorArea(BaseModel):
    code: str
    name: str
    site: str | None
    sort: int
    per_day: float | None  # мощность участка в день (если задана) — сколько дней на остаток


class MonitorCustomerOrder(BaseModel):
    id: int
    invoice_no: str | None
    customer: str | None


class MonitorOrder(BaseModel):
    id: int
    name: str
    ship_date: date | None
    kind: str
    has_lines: bool = True
    lines_count: int = 0
    directions: list[str] = Field(default_factory=list)
    customer_orders: list[MonitorCustomerOrder] = Field(default_factory=list)


class MonitorSource(BaseModel):
    order_line_id: int
    invoice_no: str | None
    series: str
    quantity_pieces: float
    item_name: str | None = None


class MonitorRow(BaseModel):
    task_line_id: int
    task_id: int
    area: str
    order_id: int | None  # пусто — задание цеха без заказа
    invoice_no: str | None
    position: str
    direction: str | None
    film: str | None
    program: str | None
    plan: float
    good: float
    blocked_pieces: int = 0
    rework_pending_pieces: float = 0
    replacement_good_by_source: dict[int, float] = Field(default_factory=dict)
    defect: float
    closed: bool  # мастер закрыл строку («всё сделано»)
    last_report: datetime | None
    date_from: date | None
    date_to: date | None
    group: str | None = None  # группа участка (08.10, services/line_groups.py)
    # строка заказа (13.10): раскрытие заказа по строкам с участками
    order_line_id: int | None = None
    line_qty: float | None = None
    series: str = ""
    size: str = ""
    part_size: str | None = None
    door_sizes: list[str] = Field(default_factory=list)
    lamination_area_name: str | None = None
    color: str = ""
    source: str = ""
    source_orders: list[MonitorSource] = Field(default_factory=list)
    source_missing: bool = False
    # выдача плёнки (16.10, как на доске выдачи): issued / covered — есть,
    # partial — частично, none — не выдана, site_stock — со склада Фабрики
    film_status: str | None = None
    film_need_m: float | None = None
    film_to_issue_m: float | None = None
    film_deficit_m: float = 0.0
    # монитор по заказам (21.10): операция маршрута и её порядок — столбцы;
    # деталь п/ф (part_id) или сама позиция заказа; быстрый отчёт из монитора —
    # участок без рулона и дневного плана, строка без плёнки и открыта
    operation: str | None = None
    op_seq: int | None = None
    route_dependencies: list[RouteDependency] | None = None
    operation_role: str | None = None
    route_terminal: bool | None = None
    prepared_pieces: float | None = None
    glue_available_pieces: float | None = None
    part_id: int | None = None
    task_name: str | None = None
    quick: bool = False
    launch_date: date | None = None
    # Parameter breakdown for quick reports & filters:
    mat_name: str | None = None
    color_name: str | None = None
    thickness_mm: float | None = None
    width_mm: float | None = None
    height_mm: float | None = None
    site: str | None = None


class MonitorOut(BaseModel):
    areas: list[MonitorArea]
    orders: list[MonitorOrder]
    rows: list[MonitorRow]
    directions: list[str] = Field(default_factory=list)


@router.get("", response_model=MonitorOut, dependencies=[Depends(view)])
def production_monitor(
    include_done: bool = False,
    db: Session = Depends(get_db),
    prep: bool = False,
    order_id: Annotated[list[int] | None, Query()] = None,
) -> MonitorOut:
    # include_done (20.10): и задания, закрытые целиком, — по запущенным
    # заказам и по заказам с отгрузкой за последние 30 дней; без заказа —
    # созданные за 30 дней. Иначе готовая строка пропадала из монитора.
    q = db.query(ProductionTaskLine, ProductionTask).join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id)
    if include_done:
        since = date.today() - timedelta(days=30)
        recent = (
            db.query(ProductionOrder.id)
            .filter(or_(ProductionOrder.status == ORDER_RELEASED, ProductionOrder.ship_date >= since))
        )
        q = q.filter(
            or_(
                ProductionTask.is_active.is_(True),
                ProductionTask.production_order_id.in_(recent),
                (ProductionTask.production_order_id.is_(None)) & (ProductionTask.created_at >= since),
            )
        )
    else:
        since = date.today() - timedelta(days=14)
        released_orders = db.query(ProductionOrder.id).filter(ProductionOrder.status == ORDER_RELEASED)
        order_tasks = ProductionTask.production_order_id.in_(released_orders)
        if not prep:
            order_tasks = order_tasks & ProductionTask.is_active.is_(True)
        q = q.filter(
            or_(
                order_tasks,
                (ProductionTask.production_order_id.is_(None)) & ProductionTask.is_active.is_(True)
                & (ProductionTask.created_at >= since),
            ),
        )
    lines = q.options(selectinload(ProductionTask.lines)).all()
    from app.services.shield_sanding import skipped_sanding_lines

    order_ids_in_tasks = {t.production_order_id for _, t in lines if t.production_order_id}
    orders_by_id = {
        order.id: order for order in db.query(ProductionOrder).filter(ProductionOrder.id.in_(order_ids_in_tasks))
    } if order_ids_in_tasks else {}
    skipped = {line_id for order in orders_by_id.values() for line_id in skipped_sanding_lines(order)}
    if skipped:
        lines = [(line, task) for line, task in lines if line.id not in skipped]
    ids = [ln.id for ln, _ in lines]
    from app.services.defect_replacements import held_quantities, origin_replacement_quantities, replacement_credits
    holds = held_quantities(db, set(ids))
    origin_holds = origin_replacement_quantities(db, set(ids))
    credits = replacement_credits(db, set(ids))
    agg: dict[int, tuple[float, float, datetime | None]] = {}
    slots: dict[int, list[date]] = defaultdict(list)
    if ids:
        for lid, g, d, last in (
            db.query(
                ProductionTaskLineReport.task_line_id,
                func.coalesce(func.sum(ProductionTaskLineReport.good_pieces), 0),
                func.coalesce(func.sum(ProductionTaskLineReport.defect_pieces), 0),
                func.max(ProductionTaskLineReport.reported_at),
            )
            .filter(ProductionTaskLineReport.task_line_id.in_(ids), ProductionTaskLineReport.counts_toward_line.is_(True))
            .group_by(ProductionTaskLineReport.task_line_id)
        ):
            agg[lid] = (float(g), float(d), last)
        for s in db.query(PlanSlot.task_line_id, PlanSlot.date).filter(PlanSlot.task_line_id.in_(ids)):
            slots[s.task_line_id].append(s.date)

    task_lines = [ln for ln, _ in lines]
    source_qty_by_line = source_allocations(db, task_lines)
    source_order_line_ids = {ol_id for source_qty in source_qty_by_line.values() for ol_id in source_qty}
    order_lines = {
        ol.id: ol
        for ol in db.query(ProductionOrderLine).filter(
            ProductionOrderLine.id.in_({ln.order_line_id for ln, _ in lines if ln.order_line_id} | source_order_line_ids or {-1})
        )
    }
    task_order_ids = {task.production_order_id for _, task in lines if task.production_order_id}
    orders_with_lines = {
        order_id for (order_id,) in db.query(ProductionOrderLine.order_id)
        .filter(ProductionOrderLine.order_id.in_(task_order_ids or {-1})).distinct().all()
    }
    parts = {p.id: p for p in db.query(Part).filter(Part.id.in_({ln.part_id for ln, _ in lines if ln.part_id}))}
    item_ids = {ol.item_id for ol in order_lines.values() if ol.item_id} | {p.item_id for p in parts.values() if p.item_id}
    items = {
        item.id: item
        for item in db.query(Item)
        .options(selectinload(Item.type).selectinload(ItemType.properties))
        .filter(Item.id.in_(item_ids))
    } if item_ids else {}
    types = {t.id: t for t in db.query(ItemType)}
    mats = {m.id: m.name for m in db.query(Material)}
    cols = {c.id: c.name for c in db.query(Color)}
    ths = {t.id: float(t.value_mm) for t in db.query(Thickness)}

    def direction(item_id: int | None) -> str | None:
        item = items.get(item_id) if item_id else None
        return effective_direction(item, types.get(item.type_id)) if item else None

    from app.models.dictionaries import PartStage
    from app.models.sites import Site

    area_by_code = {a.code: a for a in db.query(Area)}
    site_map = {s.id: s for s in db.query(Site)}
    stage_ids = {ln.part_stage_id for ln, _ in lines if ln.part_stage_id}
    stages = {st.id: st for st in db.query(PartStage).filter(PartStage.id.in_(stage_ids or {-1}))}
    launched = {o.id: o.released_at.date() if o.released_at else None for o in orders_by_id.values()}
    routed_ids = set()
    routed_order_ids = set()
    for ln, task in lines:
        ol = order_lines.get(ln.order_line_id)
        source_ids = source_qty_by_line.get(ln.id, {})
        source_items = (order_lines[source].item_id for source in source_ids if source in order_lines)
        if ln.route_snapshot and task.production_order_id and (
            (ol and direction(ol.item_id) == "shield") or any(direction(item_id) == "shield" for item_id in source_items)
        ):
            routed_ids.add(ln.id)
            routed_order_ids.add(task.production_order_id)
    routes = route_links(
        db, [orders_by_id[oid] for oid in sorted(routed_order_ids) if oid in orders_by_id],
        routed_ids, areas=area_by_code, sites=site_map,
    )
    glue_stock = {}
    if prep:
        from app.services.preparation_stock import available_preparation_stock

        glue_stock = available_preparation_stock(
            db, task_lines, routes, parts,
            {ln.id: min(float(ln.quantity_pieces), agg.get(ln.id, (0, 0, None))[0]
                        + sum(credits.get(ln.id, {}).values())) for ln in task_lines},
        )
    from app.services.plan_fact import line_film_deficit_pieces
    deficit_aggregates = line_film_deficit_pieces(db, [ln.id for ln, _ in lines])

    from app.services.type_rules import item_chars_by_id

    chars_by_id = item_chars_by_id(db, items)

    rows: list[MonitorRow] = []
    order_ids: set[int] = set()
    area_codes: set[str] = set()
    for ln, t in lines:
        ol = order_lines.get(ln.order_line_id) if ln.order_line_id else None
        source_orders = []
        door_sizes: set[str] = set()
        for source_order_line_id, source_qty in sorted(source_qty_by_line.get(ln.id, {}).items()):
            source_ol = order_lines.get(source_order_line_id)
            if source_ol is None:
                continue
            source_item = items.get(source_ol.item_id) if source_ol.item_id else None
            source_cols = door_cols(
                chars_by_id.get(source_ol.item_id, []),
                source_ol.source_text,
                source_item.name if source_item else None,
            )
            if source_cols.get("size"):
                door_sizes.add(source_cols["size"])
            source_orders.append({
                "order_line_id": source_ol.id,
                "invoice_no": source_ol.invoice_no,
                "series": source_cols.get("series", "") or (source_item.name if source_item else ""),
                "item_name": source_item.name if source_item else None,
                "quantity_pieces": round(source_qty, 2),
            })
        part = parts.get(ln.part_id) if ln.part_id else None
        position = ln.part_name or (items[ol.item_id].name if ol and ol.item_id in items else "") or (part.name if part else "")
        film = None
        if ln.material_id:
            film = f"{mats.get(ln.material_id, '')} {cols.get(ln.color_id, '')} {ths.get(ln.thickness_id, 0):g}".strip()
        from app.services.line_groups import line_group

        grp = line_group(
            db, ln, t.area, [] if ln.part_id else (chars_by_id.get(ol.item_id, []) if ol else []),
            material_names=mats, color_names=cols,
        )
        g, d, last = agg.get(ln.id, (0.0, 0.0, None))
        days = sorted(slots.get(ln.id, []))
        dc = door_cols(chars_by_id.get(ol.item_id, []), ol.source_text, items[ol.item_id].name if ol.item_id in items else None) if ol else {}
        stage_obj = stage_for_line(ln, stages.get(ln.part_stage_id))
        area_obj = area_by_code.get(t.area)
        if stage_obj:
            op_name = stage_obj.name
            op_sequence = stage_obj.sequence_order or 50
        elif t.area == "fabrika":
            p_name = (ln.part_name or "").lower()
            if any(k in p_name for k in ("добор", "коробк", "наличник", "планк", "притвор")):
                op_name = "Окутка доборов (Фабрика)"
            else:
                op_name = "Ламинация (Фабрика)"
        elif t.area == "uchastok_membranno_vakuumnykh_pressov":
            op_name = "Ламинация (прессы)"
        elif t.area == "skleyka_mdf_s_zagotovkoy":
            p_name = (ln.part_name or "").lower()
            if "распил" in p_name or "заготовк" in p_name:
                op_name = "Распил заготовок"
            else:
                op_name = area_obj.name if area_obj else t.area
        elif t.area == "frezerovka_laminirovannykh_paneley":
            op_name = "Фрезеровка ламинир."
        elif t.area in ("frezerovka", "frezerovka_paneley"):
            op_name = "Фрезеровка"
        elif t.area in ("shlifovka", "shlifovka_paneley"):
            op_name = "Шлифовка"
        elif t.area == "sborka_karkasov":
            op_name = "Сборка каркаса"
        elif t.area == "skleyka_shchitov":
            op_name = "Склейка щитов"
        elif t.area == "frezerovka_perimetra_shchitov":
            op_name = "Фрезеровка периметра"
        elif t.area == "kromka_shchitovykh_dverey":
            op_name = "Кромка"
        elif t.area == "frezerovka_pod_zamok":
            op_name = "Фрезеровка под замок"
        elif t.area == "sborka_shchitovykh_dverey":
            op_name = "Сборка"
        elif t.area == "upakovka_shchitovykh_dverey":
            op_name = "Упаковка"
        else:
            op_name = area_obj.name if area_obj else t.area
        if not stage_obj:
            op_sequence = area_operation_sequence(t.area, ln.part_name)

        is_quick = bool(
            t.is_active and not ln.is_closed
            and (
                ln.material_id is None
                or (stage_obj.role == "film" if ln.route_snapshot and stage_obj else (
                    "ламинац" in op_name.lower() or "окутк" in op_name.lower()
                ))
                or t.area in ("fabrika", "uchastok_membranno_vakuumnykh_pressov", "uchastok_laminatsii_naruzhnikh_tselnolistovykh_paneley_metallicheskikh_dverey", "tselnolistovye_dveri", "uchastok_laminatsii_obemnykh_filenok")
                or not (area_obj and area_obj.requires_roll_on_report)
            )
        )

        if dc.get("size"):
            door_sizes.add(dc["size"])
        part_size = None
        if part is not None:
            part_dims = re.search(r"\d+(?:[.,]\d+)?(?:\s*[хx×]\s*\d+(?:[.,]\d+)?){2}", position, re.I)
            if part_dims:
                part_size = re.sub(r"\s*[хx×]\s*", "×", part_dims.group(), flags=re.I)
            elif part.width_mm and part.length_m:
                part_size = f"{float(part.width_mm):g}×{float(part.length_m) * 1000:g}"
        lamination_site = task_site(t, area_by_code, site_map)[1] if t.lam_area else None
        row_size = dc.get("size", "")
        if not row_size:
            m_sz = re.search(r"(\d+(?:[.,]\d+)?\s*[хx]\s*\d+(?:\s*[хx]\s*\d+)?)", position)
            if m_sz:
                row_size = m_sz.group(1).replace(" ", "")
            elif getattr(ln, "width_mm", None) and getattr(ln, "length_m", None) and float(ln.length_m) > 0:
                row_size = f"{int(ln.width_mm)}х{int(float(ln.length_m) * 1000)}"

        row_color = dc.get("color", "")
        if not row_color:
            row_color = cols.get(ln.color_id, "") or ""
            if not row_color:
                m_c = re.search(r"\((?:ПЭТ|ПВХ|Полипропилен)?\s*([А-Яа-яЁёA-Za-z0-9\s\-]+?)(?:,|\))", position)
                if m_c:
                    row_color = m_c.group(1).strip()

        rows.append(
            MonitorRow(
                task_line_id=ln.id, task_id=t.id, area=t.area, order_id=t.production_order_id,
                invoice_no=ol.invoice_no if ol else ", ".join(sorted({src["invoice_no"] for src in source_orders if src["invoice_no"]})) or None, position=position,
                direction=direction(ol.item_id if ol else (part.item_id if part else None)),
                film=film, program=ln.program, plan=float(ln.quantity_pieces), good=g + sum(credits.get(ln.id, {}).values()), defect=d,
                replacement_good_by_source=credits.get(ln.id, {}),
                closed=bool(ln.production_closed), last_report=last, blocked_pieces=holds.get(ln.id, 0),
                rework_pending_pieces=origin_holds.get(ln.id, (0, 0))[1],
                date_from=days[0] if days else None, date_to=days[-1] if days else None,
                group=grp[1] if grp else None,
                order_line_id=ol.id if ol else None, line_qty=float(ol.quantity) if ol else None,
                series=dc.get("series", "") or ", ".join(sorted({src["series"] for src in source_orders if src["series"]})),
                size=row_size, part_size=part_size, door_sizes=sorted(door_sizes),
                lamination_area_name=lamination_site,
                color=row_color, source=dc.get("source", "") or position,
                source_orders=source_orders,
                source_missing=has_missing_order_source(
                    part_id=ln.part_id,
                    production_order_id=t.production_order_id,
                    source_orders=source_orders,
                    orders_with_lines=orders_with_lines,
                ),
                operation=op_name,
                op_seq=op_sequence,
                route_dependencies=routes[ln.id].previous if ln.id in routes else None,
                route_terminal=routes[ln.id].terminal if ln.id in routes else None,
                prepared_pieces=completed_preparation_quantity(
                    routes.get(ln.id), float(ln.quantity_pieces), g + sum(credits.get(ln.id, {}).values()),
                ),
                glue_available_pieces=glue_stock.get(ln.id),
                operation_role=stage_obj.role if stage_obj else None,
                part_id=ln.part_id, task_name=t.name,
                film_deficit_m=round(deficit_aggregates.get(ln.id, 0.0) * float(ln.length_m), 2) if ln.material_id and float(ln.length_m) > 0 else 0.0,
                quick=is_quick,
                launch_date=launched.get(t.production_order_id) if t.production_order_id else None,
                mat_name=mats.get(ln.material_id) if ln.material_id else None,
                color_name=cols.get(ln.color_id) if ln.color_id else None,
                thickness_mm=ths.get(ln.thickness_id) if ln.thickness_id else None,
                width_mm=float(ln.width_mm) if getattr(ln, "width_mm", None) else None,
                height_mm=round(float(ln.length_m) * 1000.0, 1) if getattr(ln, "length_m", None) and float(ln.length_m) > 0 else None,
                site=operation_site(t, area_by_code, site_map),
            )
        )
        area_codes.add(t.area)
        if t.production_order_id:
            order_ids.add(t.production_order_id)

    # выдача плёнки по строкам с плёнкой — та же логика, что у доски выдачи
    film_tasks = {t.id: t for ln, t in lines if ln.material_id is not None and not ln.is_closed}
    if film_tasks:
        from app.api.film_issue import film_line_states

        by_line = {r.task_line_id: r for r in rows}
        for _t, _out, ln, _lo, fs in film_line_states(db, list(film_tasks.values()), area_profiles=area_by_code):
            r = by_line.get(ln.id)
            if r is not None:
                r.film_status, r.film_need_m, r.film_to_issue_m = fs.status, fs.need_m, fs.to_issue_m

    # порядок участков — по ходу работ: планировщик ставит сроки назад от
    # отгрузки, так что раньше по плану = раньше по маршруту
    starts: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        if r.date_from:
            starts[r.area].append(r.date_from.toordinal())
    sites = {site_id: site.name for site_id, site in site_map.items()}
    found = [area for code, area in area_by_code.items() if code in area_codes]
    found.sort(key=lambda a: (sum(starts[a.code]) / len(starts[a.code]) if starts[a.code] else 10**9, a.name))
    from app.services.areas import area_capacities

    caps = area_capacities(db, with_fact=True)
    areas = [
        MonitorArea(
            code=a.code, name=a.name, site=sites.get(a.site_id) if a.site_id else None, sort=i,
            per_day=caps.get(a.code),
        )
        for i, a in enumerate(found)
    ]
    orders_with_lines = dict(
        db.query(ProductionOrderLine.order_id, func.count(ProductionOrderLine.id))
        .filter(ProductionOrderLine.order_id.in_(order_ids))
        .group_by(ProductionOrderLine.order_id)
        .all()
    ) if order_ids else {}

    customer_orders_by_production: dict[int, list[dict]] = defaultdict(list)
    if order_ids:
        linked_orders = (
            db.query(
                ProductionOrderLine.order_id,
                CustomerOrder.id,
                CustomerOrder.invoice_no,
                CustomerOrder.customer,
            )
            .join(CustomerOrderLine, ProductionOrderLine.customer_order_line_id == CustomerOrderLine.id)
            .join(CustomerOrder, CustomerOrder.id == CustomerOrderLine.order_id)
            .filter(ProductionOrderLine.order_id.in_(order_ids))
            .distinct()
            .order_by(ProductionOrderLine.order_id, CustomerOrder.id)
            .all()
        )
        for production_id, customer_id, invoice_no, customer in linked_orders:
            customer_orders_by_production[production_id].append(
                {"id": customer_id, "invoice_no": invoice_no, "customer": customer}
            )

    directions_by_order = defaultdict(set)
    for row in rows:
        directions_by_order[row.order_id].add(row.direction or "other")
    directions = sorted({direction for values in directions_by_order.values() for direction in values})

    orders = [
        MonitorOrder(
            id=o.id,
            name=o.name,
            ship_date=o.ship_date,
            kind=o.kind,
            has_lines=bool(orders_with_lines.get(o.id, 0) > 0),
            lines_count=orders_with_lines.get(o.id, 0),
            directions=sorted(directions_by_order[o.id]),
            customer_orders=customer_orders_by_production.get(o.id, []),
        )
        for o in db.query(ProductionOrder).filter(ProductionOrder.id.in_(order_ids)).order_by(ProductionOrder.ship_date, ProductionOrder.id)
    ] if order_ids else []
    # Build shared stock and issue allocations over the full monitoring scope.
    # The order filter only limits the rows sent to the browser.
    if order_id:
        selected = set(order_id)
        rows = [row for row in rows if row.order_id in selected]
    return MonitorOut(areas=areas, orders=orders, rows=rows, directions=directions)
