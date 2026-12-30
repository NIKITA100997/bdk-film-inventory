from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.customer_orders import CO_CANCELLED, CustomerOrder
from app.models.integrations import AppSetting
from app.models.items import Item, ItemType
from app.services.item_attrs import effective_direction

KEY = "sales_shipping_capacity"
ARCHIVE_KEY = "sales_shipping_archived_orders"
DIRECTIONS = ("tsarg", "shield", "trim")
DEFAULT_LIMITS = {"tsarg": None, "shield": 300, "trim": None}


def archived_order_ids(db: Session) -> set[int]:
    row = db.get(AppSetting, ARCHIVE_KEY)
    return set(row.value) if row and isinstance(row.value, list) else set()


def lock_schedule(db: Session) -> None:
    # Capacity is shared across orders, including orders owned by different managers.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.pg_advisory_xact_lock(83100242)))


def settings(db: Session):
    row = db.get(AppSetting, KEY)
    value = row.value if row and isinstance(row.value, dict) else {}
    return row, {
        "defaults": DEFAULT_LIMITS | value.get("defaults", {}),
        "days": {day: dict(limits) for day, limits in value.get("days", {}).items()},
    }


def item_directions(db: Session, item_ids: set[int]) -> dict[int, str | None]:
    return {
        item.id: effective_direction(item, item_type)
        for item, item_type in db.query(Item, ItemType)
        .outerjoin(ItemType, Item.type_id == ItemType.id)
        .filter(Item.id.in_(item_ids))
    }


def usage(db: Session, first: date, last: date, exclude: tuple[int, str] | None = None):
    start, end = first.isoformat(), last.isoformat()
    totals: dict[str, dict[str, Decimal]] = {}
    orders = db.query(CustomerOrder).filter(
        CustomerOrder.status != CO_CANCELLED, CustomerOrder.shipping_slots.is_not(None),
        CustomerOrder.id.not_in(archived_order_ids(db)),
    ).all()
    for order in orders:
        slots = [slot for slot in order.shipping_slots or [] if start <= slot["day"] <= end]
        if not slots:
            continue
        inferred = None
        if any(not slot.get("direction") for slot in slots):
            directions = item_directions(db, {line.item_id for line in order.lines})
            kinds = {directions.get(line.item_id) for line in order.lines}
            if len(kinds) == 1:
                inferred = next(iter(kinds))
        for slot in slots:
            if exclude == (order.id, slot["id"]):
                continue
            kind = slot.get("direction") or inferred
            if kind in DIRECTIONS:
                day = totals.setdefault(slot["day"], {})
                day[kind] = day.get(kind, Decimal(0)) + Decimal(slot["quantity"])
    return totals
