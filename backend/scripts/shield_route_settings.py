"""Install editable Factory routing and frame cutting settings for shield doors."""
from app.models.items import ItemProperty, ItemType

FACTORY = "распил_на_фабрике"
FORCED = "обработка_на_фабрике"
CUT = "толщина_распила"
PET = '("ПЭТ" in цвет or "пэт" in цвет)'
OVERRIDE = f'(параметр(серия, "{FORCED}", 0) > 0)'


def configure_shield_routes(db, factory_saw, factory_milling):
    types = {t.name: t for t in db.query(ItemType)}
    door = types["Щитовая дверь"]
    blank = types["Заготовка МДФ"]
    laminated = types["Панель щитовая ламинированная"]
    milled = types["Панель щитовая фрезерованная"]
    patterned = types["Панель щитовая с узором"]
    frame = types["Каркас щитовой двери"]
    series = next(p for p in door.properties if p.id == door.model_property_id)
    for code, name, value_type in [
        (FORCED, "Распил и фрезеровка панелей на Фабрике (1 — да, 0 — нет)", "number"),
        (CUT, "Толщина распила каркаса, мм (0 — стандартный припуск)", "number"),
    ]:
        if not any(f["code"] == code for f in series.option_fields or []):
            series.option_fields = [*(series.option_fields or []), dict(code=code, name=name, value_type=value_type)]
    for option in series.options:
        params = dict(option.params or {})
        params.setdefault(FORCED, int(option.value == "А-10"))
        params.setdefault(CUT, 31 if option.value == "Н-1 ВО" else 0)
        option.params = params

    def prop(type_, code, label, value_type, suffix):
        if not any(p.code == code for p in type_.properties):
            type_.properties.append(ItemProperty(code=code, name=label, value_type=value_type,
                                                  is_required=False, sort_order=len(type_.properties)))
            type_.name_template += suffix

    for type_ in (blank, laminated, milled, patterned):
        prop(type_, FACTORY, "Распил на Фабрике", "bool", '{ " · распил на Фабрике" if распил_на_фабрике else ""}')
    for type_ in (milled, patterned):
        prop(type_, FORCED, "Фрезеровка на Фабрике", "bool", '{ " · фрезеровка на Фабрике" if обработка_на_фабрике else ""}')
    prop(frame, CUT, "Толщина распила, мм", "text",
         '{ " · распил " + текст(толщина_распила) + " мм" if толщина_распила else ""}')
    db.flush()

    for type_, operation, condition, area in [
        (blank, "Распил", FACTORY, factory_saw),
        (milled, "Фрезеровка", FORCED, factory_milling),
    ]:
        op = next(o for o in type_.operations if o.name == operation)
        if not any(r["condition"] == condition for r in op.area_rules or []):
            op.area_rules = [dict(condition=condition, area=area), *(op.area_rules or [])]

    for rule in door.component_rules:
        if rule.component_type_id == frame.id:
            rule.component_values = {**rule.component_values, CUT: f'текст(параметр(серия, "{CUT}", 0)) if параметр(серия, "{CUT}", 0) else ""'}
        elif rule.component_type_id == laminated.id:
            if OVERRIDE not in (rule.condition or ""):
                rule.condition = f"({rule.condition}) and not {OVERRIDE}"
            rule.component_values = {**rule.component_values, FACTORY: f"{PET} and not до_ламинации"}
        elif rule.component_type_id == patterned.id:
            if OVERRIDE not in (rule.condition or ""):
                rule.condition = f"({rule.condition}) or {OVERRIDE}"
            rule.component_values = {**rule.component_values, FACTORY: f"({rule.component_values['пэт']}) or {OVERRIDE}", FORCED: OVERRIDE}

    for type_ in (laminated, milled, patterned):
        for rule in type_.component_rules:
            if rule.component_type_id in {blank.id, laminated.id, milled.id}:
                values = {**rule.component_values, FACTORY: FACTORY}
                if rule.component_type_id == milled.id:
                    values[FORCED] = FORCED
                rule.component_values = values

    marker = '{ " · распил " + текст(толщина_распила) + " мм" if толщина_распила else ""}'
    for rule in frame.component_rules:
        if marker not in rule.name_template:
            rule.name_template += marker
