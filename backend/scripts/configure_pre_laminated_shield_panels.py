"""Set editable shield-door rules for variants made from prelaminated MDF."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.models  # noqa: E402,F401
from app.db.session import SessionLocal  # noqa: E402
from app.models.items import (  # noqa: E402
    Item, ItemComponent, ItemProperty, ItemPropertyValue, ItemType, ItemTypeComponent, ItemTypeOperation,
)
from app.services import type_rules  # noqa: E402
from app.services.routes import _stage_in_use  # noqa: E402
from scripts.configure_factory_panel_areas import configure_factory_panel_areas  # noqa: E402
from scripts.shield_route_settings import FACTORY, configure_shield_routes  # noqa: E402

SERIES_PARAMS = {
    "Н-1 НО": {"толщина_панели": 6, "материал_листа": "Ламинированный МДФ 6 мм"},
    "Н-1 ВО": {"толщина_панели": 6, "толщина_каркаса": 29.5, "материал_листа": "Ламинированный МДФ 6 мм"},
}
INPUT = 'параметр(серия, "материал_листа", "нет") != "нет"'
PANEL_TYPE = "Панель из ламинированного листа"
SHEET = "Ламинированный МДФ 6 мм"


def configure(db):
    configure_shield_routes(db, *configure_factory_panel_areas(db))
    door = db.query(ItemType).filter_by(name="Щитовая дверь").one()
    blank = db.query(ItemType).filter_by(name="Заготовка МДФ").one()
    source = db.query(Item).filter_by(name=SHEET, is_active=True).one()
    if source.kind.code != "material" or (source.unit or source.kind.unit) != "м²":
        raise RuntimeError("Листовой материал должен учитываться в м²")
    saw = next(o for o in blank.operations if o.name == "Распил")
    finished = next(o for o in blank.operations if o.area is None)
    series = next(p for p in door.properties if p.id == door.model_property_id)
    if not any(f["code"] == "материал_листа" for f in series.option_fields or []):
        series.option_fields = [*(series.option_fields or []), {
            "code": "материал_листа", "name": "Готовый ламинированный лист (нет — обычный маршрут)", "value_type": "text",
        }]
    ids = []
    for o in series.options:
        params = dict(o.params or {})
        params.setdefault("материал_листа", "нет")
        if o.value in SERIES_PARAMS:
            params.update(SERIES_PARAMS[o.value])
            ids.append(o.id)
        o.params = params
    if len(ids) != len(SERIES_PARAMS):
        raise RuntimeError("В справочнике не найдены обе серии Н-1")
    panel = db.query(ItemType).filter_by(name=PANEL_TYPE).one_or_none()
    if panel is None:
        panel = ItemType(kind_id=blank.kind_id, name=PANEL_TYPE, direction=blank.direction,
                         name_template="Панель из ламинированного МДФ {толщина}х{ширина}х{высота} ({цвет}; {материал_листа})")
        db.add(panel)
        for i, (code, label, kind) in enumerate([
            ("толщина", "Толщина, мм", "number"), ("ширина", "Ширина, мм", "number"),
            ("высота", "Высота, мм", "number"), ("цвет", "Покрытие", "text"),
            ("материал_листа", "Входной лист", "text"),
        ]):
            panel.properties.append(ItemProperty(code=code, name=label, value_type=kind, is_required=True, sort_order=i))
        panel.operations.extend([
            ItemTypeOperation(sequence_order=1, name=saw.name, area=saw.area),
            ItemTypeOperation(sequence_order=2, name=finished.name, area=None),
        ])
        panel.component_rules.append(ItemTypeComponent(
            sort_order=0, name_template="{материал_листа}", qty_expr="ширина * высота / 1000000",
            operation_name=saw.name,
        ))
        db.flush()
    for rule in door.component_rules:
        child = db.get(ItemType, rule.component_type_id) if rule.component_type_id else None
        if child and child.name in {"Панель щитовая ламинированная", "Панель щитовая с узором"} and INPUT not in (rule.condition or ""):
            rule.condition = f"({rule.condition or 'да'}) and not ({INPUT})"
    if not any(r.component_type_id == panel.id for r in door.component_rules):
        door.component_rules.append(ItemTypeComponent(
            sort_order=max(r.sort_order for r in door.component_rules) + 1,
            name_template="", qty_expr="2", condition=INPUT, operation_name="Склейка щитов",
            width_expr="ширина + 10", length_expr="высота + 10",
            component_type_id=panel.id, component_values={
                "толщина": "серия.толщина_панели", "ширина": "ширина + 10", "высота": "высота + 10",
                "цвет": "цвет", "материал_листа": "серия.материал_листа",
            },
        ))
    db.flush()
    variants = (db.query(Item).join(ItemPropertyValue)
                .filter(Item.type_id == door.id, Item.is_active.is_(True), Item.is_model.is_(False),
                        ItemPropertyValue.property_id == series.id).all())
    updated, protected = [], []
    for item in variants:
        values = type_rules.item_values(db, item)
        prelaminated = values.get(series.id) in ids
        if not prelaminated:
            context = type_rules.context_from_values(db, door, values)
            planned = type_rules.compute(db, door, context)
            if not any((component.child_values or {}).get(prop.id) for component in planned.components
                       if component.child_type_id
                       for prop in db.get(ItemType, component.child_type_id).properties
                       if prop.code == FACTORY):
                continue
        if any(_stage_in_use(db, st.id) for st in item.stages):
            protected.append(item.id)
            continue
        res = type_rules.apply(db, item, reuse_configured_components=True)
        if res.errors:
            raise RuntimeError(f"#{item.id}: {res.errors}")
        if not prelaminated:
            continue
        parts = [db.get(Item, c.component_item_id) for c in db.query(ItemComponent).filter_by(parent_item_id=item.id)]
        panels = [p for p in parts if p.type_id == panel.id]
        if len(panels) != 1 or [s.name for s in panels[0].stages] != [saw.name, finished.name]:
            raise RuntimeError(f"#{item.id}: не получился маршрут распила из готового листа")
        updated.append(item.id)
    return updated, protected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with SessionLocal() as db:
        updated, protected = configure(db)
        print(f"updated={updated}; existing_history={protected}")
        if args.apply:
            db.commit()
