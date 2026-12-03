"""Текущий баланс штрипсов и движение за период по месту на дату события."""
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.areas import Area
from app.models.dictionaries import Color, Material, MaterialSku
from app.models.events import EventType as Kind, MaterialEvent as Event
from app.models.film_reserve import FilmReservation, RES_ACTIVE
from app.models.production import ProductionTask, ProductionTaskLine as Line, ProductionTaskLineReport as Report
from app.models.sites import Site
from app.models.storage import Warehouse
from app.models.units import MaterialUnit as Unit, UnitStatus
from app.services.plan_fact import fetch_consumed_length_by_unit_since_issue
from app.services.warehouses import rack_warehouse_names, resolve_warehouse_name

MSK = timezone(timedelta(hours=3))
UNKNOWN = "Место не установлено"
# Ошибочно закрытая инвентаризация от 24.08.2026. Журнал сохраняется для аудита.
VALID_EVENT = or_(Event.inventory_session_id.is_(None), Event.inventory_session_id != 2)


def area_locations(db):
    return {code: (name, warehouse) for code, name, warehouse in
            db.query(Area.code, Area.name, Warehouse.name).outerjoin(Site, Site.id == Area.site_id)
            .outerjoin(Warehouse, Warehouse.id == Site.warehouse_id)}


def stock(db: Session):
    racks, areas = rack_warehouse_names(db), area_locations(db)
    units = (db.query(Unit, Material.name, Color.name, Line.task_id, Line.is_closed,
                      Line.production_closed, ProductionTask.is_active)
             .join(MaterialSku, MaterialSku.id == Unit.material_sku_id)
             .join(Material, Material.id == MaterialSku.material_id).join(Color, Color.id == MaterialSku.color_id)
             .outerjoin(Line, Line.id == Unit.production_task_line_id)
             .outerjoin(ProductionTask, ProductionTask.id == Line.task_id)
             .filter(Unit.is_strip.is_(True), Unit.status != UnitStatus.SPISAN).order_by(Unit.id).all())
    issued = [u.id for u, *_ in units if u.status == UnitStatus.VYDAN_UCHASTKU]
    used = fetch_consumed_length_by_unit_since_issue(db, issued)
    ids = select(Unit.id).where(Unit.is_strip.is_(True), Unit.status != UnitStatus.SPISAN)
    moves = dict(db.query(Event.unit_id, func.max(Event.timestamp)).filter(
        Event.unit_id.in_(ids), VALID_EVENT, Event.event_type.notin_([
            Kind.DONOR_PREDLOZHEN, Kind.INVENTARIZATSIYA_NEDOSTACHA, Kind.INVENTARIZATSIYA_PODTVERZHDENO,
            Kind.INVENTARIZATSIYA_NEDOSTACHA_OSTAVLENO, Kind.PRIVYAZKA_K_ZAKAZU, Kind.SNYATIE_PRIVYAZKI])
    ).group_by(Event.unit_id).all())
    reports = dict(db.query(Report.material_unit_id, func.max(Report.reported_at)).filter(
        Report.material_unit_id.in_(ids)).group_by(Report.material_unit_id).all())
    reserved = dict(db.query(FilmReservation.unit_id, func.sum(FilmReservation.length_m)).filter(
        FilmReservation.status == RES_ACTIVE).group_by(FilmReservation.unit_id).all())
    rows = []
    for u, material, color, task, closed, done, active in units:
        issued_here = u.status == UnitStatus.VYDAN_UCHASTKU
        area, home = areas.get(u.area, (u.area, None))
        warehouse = home if issued_here else resolve_warehouse_name(racks, u.location_code)
        remaining = round(max(0, float(u.length_m) - used.get(u.id, 0)), 3)
        location = (area if issued_here else u.location_code) or u.status.value.replace("_", " ")
        reserve = float(reserved.get(u.id, 0))
        action = "Подбирать по плёнке и ширине"
        if issued_here and not remaining:
            action = "Проверить остаток и закрыть выдачу"
        elif task and (closed or done or not active):
            action = "Сверить остаток закрытого задания"
        elif not issued_here and (area or not u.location_code):
            action = "Уточнить адрес и участок"
        elif u.marked_illiquid:
            action = "Проверить пригодность неликвида"
        elif reserve:
            action = "Уточнить заказ перед выдачей"
        elif issued_here:
            action = "Сверить у мастера" if not task else "Учитывать расход по бирке"
        elif location.startswith(("Перемотка-", "Приёмка")):
            action = "Подтвердить фактическое место хранения"
        rows.append(dict(id=u.id, film=f"{material} · {color}", width=float(u.width_mm), scope=warehouse or UNKNOWN,
                         place=location, area=area, issued=issued_here, status=u.status.value.replace("_", " "),
                         remaining=remaining, reserved=reserve, task=task, moved=moves.get(u.id),
                         reported=reports.get(u.id), action=action))
    return rows


def movements(db: Session, first: date, last: date):
    start = datetime.combine(first, time.min, MSK)
    stop = datetime.combine(last + timedelta(days=1), time.min, MSK)
    racks, areas = rack_warehouse_names(db), area_locations(db)
    period_ids = select(Event.unit_id).where(Event.timestamp >= start, Event.timestamp < stop, VALID_EVENT)
    # Для операций без адреса восстанавливаем место по предыдущим записям этой бирки.
    history = (db.query(Event, Material.name, Color.name)
               .join(Unit, Unit.id == Event.unit_id).join(MaterialSku, MaterialSku.id == Event.material_sku_id)
               .join(Material, Material.id == MaterialSku.material_id).join(Color, Color.id == MaterialSku.color_id)
               .filter(Unit.is_strip.is_(True), Event.unit_id.in_(period_ids), Event.timestamp < stop, VALID_EVENT)
               .order_by(Event.unit_id, Event.timestamp, Event.event_id).yield_per(1000))
    previous_id = None
    prior_scope = prior_place = None
    rows = []
    for e, material, color in history:
        if e.unit_id != previous_id:
            prior_scope = prior_place = None
            previous_id = e.unit_id
        kind = e.event_type
        area, area_scope = areas.get(e.area, (e.area, None))
        src, dst = e.from_cell, e.to_cell
        from_scope = resolve_warehouse_name(racks, src) if src else prior_scope
        to_scope = resolve_warehouse_name(racks, dst)
        place = src or prior_place or dst
        scope = from_scope or to_scope or area_scope
        if kind in (Kind.PEREMESHCHENIE_PRINYATO, Kind.VOZVRAT, Kind.PRIHOD) and dst:
            place, scope = dst, to_scope
        if kind == Kind.VYDACHA_UCHASTKU:
            prior_scope, prior_place = area_scope, area
        elif kind == Kind.PEREMESHCHENIE_NACHATO:
            prior_scope, prior_place = None, None
        elif dst or kind in (Kind.VOZVRAT, Kind.PEREMESHCHENIE_PRINYATO):
            prior_scope, prior_place = to_scope, dst
        timestamp = e.timestamp if e.timestamp.tzinfo else e.timestamp.replace(tzinfo=timezone.utc)
        if timestamp < start:
            continue
        label = kind.value.replace("_", " ")
        manual = kind == Kind.RASKROY and e.cutting_operation_id is None
        full = manual and e.to_length == 0
        if manual:
            label = "Ручной расход до нуля" if full else "Ручной расход части"
        elif kind == Kind.SPISANIE:
            label = "Отход резки" if e.cutting_operation_id or e.write_off_reason == "cutting_waste" else "Списание по причине"
        conflict = bool(area and area_scope != scope and scope and kind in (Kind.RASKROY, Kind.SPISANIE))
        rows.append(dict(key=e.event_id, id=e.unit_id, film=f"{material} · {color}", width=float(e.width_mm),
                         at=timestamp, scope=scope or UNKNOWN, place=place or area or UNKNOWN, area=area,
                         source=src, destination=dst, operation=label, reason=e.write_off_reason,
                         before=e.from_length, after=e.to_length, manual=manual, full=full, conflict=conflict,
                         meters=round(max(0, -float(e.quantity_delta_m)), 3) if manual or kind == Kind.SPISANIE else None))
    return sorted(rows, key=lambda r: (r["at"], r["key"]), reverse=True)
