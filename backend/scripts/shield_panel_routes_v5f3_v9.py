"""Исправление техкарт В-5/Ф3 и В-9. Без --apply выполняется пробный пересчёт с откатом."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.models  # noqa: E402,F401
from app.db.session import SessionLocal  # noqa: E402
from app.models.items import Item, ItemComponent, ItemPropertyValue, ItemType  # noqa: E402
from app.models.dictionaries import Part  # noqa: E402
from app.models.production_orders import ProductionOrder  # noqa: E402
from app.services import type_rules  # noqa: E402
from app.services.operation_roles import is_film, needs_program  # noqa: E402
from app.services.planning import order_pf_needs  # noqa: E402
from app.services.routes import _stage_in_use  # noqa: E402


def update(db):
    door = db.query(ItemType).filter_by(name="Щитовая дверь").one()
    smooth = db.query(ItemType).filter_by(name="Панель щитовая ламинированная").one()
    patterned = db.query(ItemType).filter_by(name="Панель щитовая с узором").one()
    rules = {r.component_type_id: r for r in door.component_rules if r.component_type_id in (smooth.id, patterned.id)}
    pattern = rules[patterned.id]
    series_condition = '(серия == "В-5/Ф3" or серия == "В-9")'
    if series_condition not in (pattern.condition or ""):
        old = pattern.condition
        if old != "молдинг or стекло" or rules[smooth.id].condition != "not молдинг and not стекло":
            raise RuntimeError("Условия изготовления панелей изменились. Требуется сверка.")
        pattern.condition = f"({old}) or {series_condition}"
        rules[smooth.id].condition = f"not ({pattern.condition})"
        values = dict(pattern.component_values or {})
        values["пэт"] = f'({values["пэт"]}) and серия != "В-9"'
        pattern.component_values = values
        db.flush()

    prop = next(p for p in door.properties if p.id == door.model_property_id)
    ids = [o.id for o in prop.options if o.value in {"В-5/Ф3", "В-9"}]
    items = (db.query(Item).join(ItemPropertyValue, ItemPropertyValue.item_id == Item.id)
             .filter(Item.type_id == door.id, Item.is_active.is_(True), Item.is_model.is_(False),
                     ItemPropertyValue.property_id == prop.id, ItemPropertyValue.option_id.in_(ids))
             .order_by(Item.id).all())
    updated = []
    blocked = []
    for item in items:
        vals = type_rules.item_values(db, item)
        ctx = type_rules.context_from_values(db, door, vals)
        wanted = type_rules.compute(db, door, ctx)
        if wanted.errors:
            raise RuntimeError(f"#{item.id}: {wanted.errors}")
        panel = next(c for c in wanted.components if c.child_type_id == patterned.id)
        existing = db.get(Item, panel.existing_item_id) if panel.existing_item_id else None
        current_panel = db.query(ItemComponent).filter_by(
            parent_item_id=item.id, component_item_id=panel.existing_item_id, rule_id=pattern.id,
        ).first() if existing else None
        same_values = existing and type_rules.item_values(db, existing) == panel.child_values
        if current_panel and same_values and any(s.area for s in existing.stages):
            continue
        # Не переписываем историю операций двери и изменяемой общей панели.
        protected = list(item.stages) + (list(existing.stages) if existing and not same_values else [])
        if any(_stage_in_use(db, s.id) for s in protected):
            blocked.append(item.id)
            continue
        result = type_rules.apply(db, item, reuse_configured_components=True)
        if result.errors:
            raise RuntimeError(f"#{item.id}: {result.errors}")
        updated.append(item.id)
    return updated, blocked


def verify_order(db, order_id):
    order = db.get(ProductionOrder, order_id)
    if order is None or order.status != "draft":
        raise RuntimeError(f"Для проверки нужен черновик заказа №{order_id}")
    needs = order_pf_needs(db, order)
    for series in ("В-5/Ф3", "В-9"):
        lines = {
            line.id for line in order.lines
            if any(c["code"] == "серия" and c["value"] == series
                   for c in type_rules.item_chars(db, db.get(Item, line.item_id)))
        }
        if not lines:
            raise RuntimeError(f"В заказе №{order_id} нет серии {series}")
        milled = set()
        panel_qty = 0
        for need in needs:
            if need.order_line_id not in lines:
                continue
            part = db.get(Part, need.part_id)
            milling = [s for s in part.stages if needs_program(s)]
            if milling:
                milled.add(need.order_line_id)
                panel_qty += need.quantity
                if any(s.area == "frezerovka_laminirovannykh_paneley" for s in milling):
                    raise RuntimeError(f"#{need.order_line_id}: фрезеровка ламинированной панели")
                if series == "В-9":
                    consumer = db.get(Part, need.consumer_part_id) if need.consumer_part_id else None
                    if consumer is None or not any(is_film(s) for s in consumer.stages):
                        raise RuntimeError(f"#{need.order_line_id}: нет ламинации после фрезеровки")
        if lines != milled:
            raise RuntimeError(f"Нет фрезеровки: {sorted(lines - milled)}")
        print(f"{series}: {len(lines)} order lines, {panel_qty:g} panels to mill")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--verify-order", type=int)
    args = parser.parse_args()
    with SessionLocal() as db:
        updated, blocked = update(db)
        if args.verify_order:
            verify_order(db, args.verify_order)
        print(f"updated={updated} blocked={blocked}")
        if args.apply:
            db.commit()
        else:
            db.rollback()
