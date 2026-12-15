"""Правила типа изделия → техкарта позиции (единая модель, пункт 3).

По свойствам позиции:
  • название — по шаблону типа (только у позиций без своей таблицы;
    деталь п/ф и модель изделия называются в своих справочниках);
  • маршрут — операции типа, чьё условие верно;
  • состав "rule" — по правилам состава: позиция п/ф с названием по
    шаблону находится или заводится сама (с размерами по формулам и
    маршрутом как у детали-образца).
compute() ничего не пишет (проверка перед сохранением), apply() пишет всё
разом; при ошибке в данных не меняется ничего."""

from dataclasses import dataclass, field

from collections import defaultdict
from collections.abc import Iterable, Mapping

from sqlalchemy import func
from sqlalchemy.orm import Session, contains_eager, joinedload

from app.models.dictionaries import Part
from app.models.items import (
    KIND_PF,
    Item,
    ItemComponent,
    ItemPropertyOption,
    ItemPropertyValue,
    ItemType,
    normalize_name,
)
from app.services.expressions import (
    ExpressionError,
    OptionRef,
    evaluate_condition,
    evaluate_number,
    render_template,
)
from app.services.routes import RouteInUseError, RouteStep, apply_route


@dataclass
class PlannedComponent:
    rule_id: int
    name: str
    qty: float
    width_mm: float | None
    length_mm: float | None
    strip_width_mm: float | None
    operation_name: str | None
    existing_part_id: int | None
    existing_item_id: int | None
    # Компонент со своим типом: тип и значения его свойств (property_id → значение).
    child_type_id: int | None = None
    child_values: dict | None = None
    # Материала нет в номенклатуре (19.10): заведётся при создании позиции —
    # по образцу соседнего материала («МДФ 32 мм» — как «МДФ 30 мм»).
    create_material: bool = False


@dataclass
class RulesResult:
    name: str | None = None
    operations: list[tuple[str, str]] = field(default_factory=list)  # (название, участок)
    op_roles: dict[str, str | None] = field(default_factory=dict)  # название → вид операции
    op_rates: dict[str, float | None] = field(default_factory=dict)  # название → расценка, ₽/шт
    components: list[PlannedComponent] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # что заведётся само (новый материал)


def context_from_values(db: Session, type_: ItemType, values: dict[int, object]) -> dict:
    """Свойства → переменные формул: код свойства → число / текст / да-нет /
    вариант списка (OptionRef с параметрами)."""
    ctx: dict = {}
    for p in type_.properties:
        raw = values.get(p.id)
        if (raw is None or raw == "") and p.value_type == "bool":
            ctx[p.code] = False  # неотмеченный флажок — «нет», а не «не заполнено»
        elif (raw is None or raw == "") and p.value_type == "text" and not p.is_required:
            ctx[p.code] = ""  # необязательный текст пуст — «нет» (стекло без вида и т.п.)
        elif raw is None or raw == "":
            ctx[p.code] = None
        elif p.value_type == "list":
            opt = db.get(ItemPropertyOption, int(raw))
            ctx[p.code] = OptionRef(opt.value, dict(opt.params or {})) if opt else None
        elif p.value_type == "number":
            ctx[p.code] = float(raw)
        elif p.value_type == "bool":
            ctx[p.code] = bool(raw)
        else:
            ctx[p.code] = str(raw)
    return ctx


def item_values(
    db: Session, item: Item, *, property_values: Iterable[ItemPropertyValue] | None = None,
) -> dict[int, object]:
    out: dict[int, object] = {}
    props = {p.id: p for p in (item.type.properties if item.type else [])}
    if property_values is None:
        property_values = db.query(ItemPropertyValue).filter(ItemPropertyValue.item_id == item.id)
    for v in property_values:
        p = props.get(v.property_id)
        if p is None:
            continue
        out[p.id] = {
            "number": float(v.value_number) if v.value_number is not None else None,
            "text": v.value_text,
            "bool": v.value_bool,
            "list": v.option_id,
        }[p.value_type]
    return out


def _construction_signature(type_: ItemType, values: dict[int, object]) -> tuple:
    """Стабильный ключ конструкции позиции; свойства исполнения не участвуют."""
    signature = []
    for prop in type_.properties:
        if (prop.role or "construction") == "execution":
            continue
        raw = values.get(prop.id)
        if prop.value_type == "bool":
            value = bool(raw)
        elif raw in (None, ""):
            value = None
        elif prop.value_type == "number":
            # В БД числа свойств хранятся с точностью Numeric(14, 4).
            value = round(float(raw), 4)
        elif prop.value_type == "list":
            value = int(raw)
        else:
            value = " ".join(str(raw).split()).casefold()
        signature.append((prop.id, value))
    return tuple(signature)


def construction_item_index(db: Session, type_: ItemType) -> dict[tuple, list[Item]]:
    """Индекс вариантов по конструкции; пригоден для массовой проверки строк импорта."""
    from collections import defaultdict

    candidates = (
        db.query(Item)
        .filter(
            Item.kind_id == type_.kind_id,
            Item.type_id == type_.id,
            Item.is_model.is_(False),
        )
        .all()
    )
    if not candidates:
        return {}
    item_ids = [item.id for item in candidates]
    stored: dict[int, dict[int, object]] = defaultdict(dict)
    for row in db.query(ItemPropertyValue).filter(ItemPropertyValue.item_id.in_(item_ids)).all():
        prop = next((p for p in type_.properties if p.id == row.property_id), None)
        if prop is None:
            continue
        stored[row.item_id][row.property_id] = {
            "number": float(row.value_number) if row.value_number is not None else None,
            "text": row.value_text,
            "bool": row.value_bool,
            "list": row.option_id,
        }[prop.value_type]
    index: dict[tuple, list[Item]] = defaultdict(list)
    for item in candidates:
        index[_construction_signature(type_, stored[item.id])].append(item)
    return dict(index)


def find_items_by_values(
    db: Session, type_: ItemType, values: dict[int, object], *, index: dict[tuple, list[Item]] | None = None
) -> list[Item]:
    """Находит варианты той же конструкции, даже если их старое имя включает
    свойства исполнения (например, цвет кромки). Возвращает все совпадения,
    чтобы вызывающий код не выбирал неоднозначный вариант молча."""
    item_index = index if index is not None else construction_item_index(db, type_)
    return item_index.get(_construction_signature(type_, values), [])


def material_sibling(db: Session, name: str) -> Item | None:
    """Образец для нового материала: материал с тем же первым словом и
    ближайшим числом в названии («МДФ 32 мм» → «МДФ 30 мм»)."""
    import re

    from app.models.items import ItemKind

    kind = db.query(ItemKind).filter(ItemKind.code == "material").first()
    word = (name.split() or [""])[0]
    if kind is None or not word:
        return None
    sibs = db.query(Item).filter(Item.kind_id == kind.id, Item.is_model.is_(False), Item.name.ilike(word + " %")).all()
    if not sibs:
        return None
    num = lambda s: float(m.group(0).replace(",", ".")) if (m := re.search(r"\d+([.,]\d+)?", s)) else 0.0  # noqa: E731
    target = num(name)
    return min(sibs, key=lambda i: (not i.is_active, abs(num(i.name) - target), i.id))


def new_material(db: Session, name: str) -> Item:
    """Завести материал по образцу соседнего (вид, единица, группа, направление)."""
    from app.models.items import ItemKind

    sib = material_sibling(db, name)
    kind_id = sib.kind_id if sib else db.query(ItemKind).filter(ItemKind.code == "material").one().id
    item = Item(
        kind_id=kind_id, name=" ".join(name.split()), is_active=True,
        unit=sib.unit if sib else None, group_id=sib.group_id if sib else None, direction=sib.direction if sib else None,
    )
    db.add(item)
    db.flush()
    return item


def _find_part(db: Session, name: str) -> Part | None:
    key = normalize_name(name)
    return (
        db.query(Part)
        .filter((Part.name == name) | (func.replace(func.lower(func.trim(Part.name)), "ё", "е") == key))
        .order_by(Part.id)
        .first()
    )


def _child_values(db: Session, child_type: ItemType, exprs: dict, ctx: dict) -> dict[int, object]:
    """Значения свойств компонента по формулам от свойств родителя."""
    from app.services.expressions import evaluate

    out: dict[int, object] = {}
    props = {p.code: p for p in child_type.properties}
    for code, expr in (exprs or {}).items():
        p = props.get(code)
        if p is None or not str(expr).strip():
            continue
        v = evaluate(str(expr), ctx)
        if p.value_type == "list":
            text = v.value if isinstance(v, OptionRef) else str(v)
            opt = next((o for o in p.options if o.value.strip().lower() == text.strip().lower()), None)
            if opt is None:
                raise ExpressionError(f"У «{child_type.name}» в списке «{p.name}» нет варианта «{text}»")
            out[p.id] = opt.id
        elif p.value_type == "number":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ExpressionError(f"«{p.name}» у «{child_type.name}» — число, а формула дала «{v}»")
            out[p.id] = float(v)
        elif p.value_type == "bool":
            out[p.id] = bool(v)
        else:
            out[p.id] = str(v)
    return out


def compute(db: Session, type_: ItemType, ctx: dict) -> RulesResult:
    res = RulesResult()
    if type_.name_template:
        try:
            res.name = render_template(type_.name_template, ctx)
        except ExpressionError as e:
            res.errors.append(f"Название: {e}")
    for op in type_.operations:
        try:
            if evaluate_condition(op.condition, ctx):
                area = op.area
                for rule in op.area_rules or []:
                    if evaluate_condition(rule["condition"], ctx):
                        area = rule["area"]
                        break
                res.operations.append((op.name, area))
                res.op_roles[op.name] = op.role
                res.op_rates[op.name] = round(evaluate_number(op.piece_rate_expr, ctx), 4) if op.piece_rate_expr else None
        except ExpressionError as e:
            res.errors.append(f"Операция «{op.name}»: {e}")
    for rule in type_.component_rules:
        child_type = None
        try:
            if not evaluate_condition(rule.condition, ctx):
                continue
            child_type = db.get(ItemType, rule.component_type_id) if rule.component_type_id else None
            child_values = None
            if child_type is not None:
                # Компонент со своим типом — название по шаблону ЕГО типа.
                child_values = _child_values(db, child_type, rule.component_values or {}, ctx)
                if not child_type.name_template:
                    raise ExpressionError(f"у типа «{child_type.name}» не задан шаблон названия")
                name = render_template(child_type.name_template, context_from_values(db, child_type, child_values))
            else:
                name = render_template(rule.name_template, ctx)
            qty = evaluate_number(rule.qty_expr or "1", ctx)
            width = evaluate_number(rule.width_expr, ctx) if rule.width_expr else None
            length = evaluate_number(rule.length_expr, ctx) if rule.length_expr else None
            strip = evaluate_number(rule.strip_width_expr, ctx) if rule.strip_width_expr else None
        except ExpressionError as e:
            res.errors.append(f"Состав «{rule.name_template or (child_type.name if child_type else '')}»: {e}")
            continue
        if qty <= 0:
            continue
        if rule.operation_name and rule.operation_name not in {n for n, _ in res.operations}:
            # Иначе расход молча ушёл бы на первую операцию.
            res.errors.append(
                f"Состав «{name}»: расходуется на операции «{rule.operation_name}», а её нет в маршруте этой позиции "
                "(условие операции не выполнено) — поправьте условие правила или операции"
            )
            continue
        part = _find_part(db, name)
        existing_item = None
        if part is None:
            existing_item = db.query(Item).filter((Item.name == name) | (func.lower(Item.name) == name.lower())).first()
        res.components.append(
            PlannedComponent(
                rule_id=rule.id, name=name, qty=qty, width_mm=width, length_mm=length, strip_width_mm=strip,
                operation_name=rule.operation_name, existing_part_id=part.id if part else None,
                existing_item_id=part.item_id if part else (existing_item.id if existing_item else None),
                child_type_id=child_type.id if child_type else None, child_values=child_values,
            )
        )
        if part is None and existing_item is None and (width is None or length is None):
            variants = [i.name for i in db.query(Item).filter(Item.is_model.is_(False), Item.is_active.is_(True), Item.name.ilike(name + " %")).limit(4)]
            if child_type is None and variants:
                # «МДФ 8 мм» нет, но есть «МДФ 8 мм Беларусь» / «… Kastamonu» —
                # новый не заводим (был бы дубль), правилу нужно уточнение
                res.errors.append(f"«{name}»: такого материала нет, есть {', '.join('«' + v + '»' for v in variants)} — укажите в правиле, какой")
            elif child_type is None and material_sibling(db, name) is not None:
                # материал (лист, плита — одним числом): заводится по образцу
                res.components[-1].create_material = True
                res.notes.append(f"новый материал «{name}» — заведётся")
            else:
                res.errors.append(f"«{name}»: такой позиции нет, а размеры для её создания в правиле не заданы")
    return res


def _set_values(db: Session, item: Item, type_: ItemType, values: dict[int, object]) -> None:
    item.type_id = type_.id
    db.query(ItemPropertyValue).filter(ItemPropertyValue.item_id == item.id).delete()
    props = {p.id: p for p in type_.properties}
    for pid, raw in values.items():
        p = props[pid]
        v = ItemPropertyValue(item_id=item.id, property_id=pid)
        if p.value_type == "number":
            v.value_number = raw
        elif p.value_type == "bool":
            v.value_bool = raw
        elif p.value_type == "list":
            v.option_id = raw
        else:
            v.value_text = raw
        db.add(v)
    db.flush()
    db.refresh(item)


def _reuse_configured_component(db: Session, child: Item, child_type: ItemType, values: dict[int, object]) -> bool:
    return (
        child.is_active
        and child.type_id == child_type.id
        and bool(child.stages)
        and item_values(db, child) == values
    )


def apply(db: Session, item: Item, _depth: int = 0, *, reuse_configured_components: bool = False) -> RulesResult:
    """Применить правила типа позиции (без commit). При ошибках в данных
    самой позиции — ничего не пишет и возвращает их; ошибки компонентов со
    своим типом тоже возвращаются — вызывающий код откатывает всё
    (везде применение идёт в savepoint или с rollback)."""
    if _depth > 5:
        return RulesResult(errors=["Слишком глубокая вложенность типов компонентов — проверьте, нет ли цикла"])
    type_ = item.type
    if type_ is None:
        return RulesResult()
    ctx = context_from_values(db, type_, item_values(db, item))
    res = compute(db, type_, ctx)
    if res.errors:
        return res
    has_rules = bool(type_.operations or type_.component_rules)

    # Название — только у позиции без своей таблицы.
    part_owner = db.query(Part).filter(Part.item_id == item.id).first()
    from app.models.production import ProductModel

    own_table = part_owner is not None or db.query(ProductModel.id).filter(ProductModel.item_id == item.id).first()
    if res.name and not own_table:
        item.name = res.name

    if has_rules:
        conditional_areas = {op.name for op in type_.operations if op.area_rules}
        if conditional_areas:
            from app.services.routes import _stage_in_use

            target_areas = dict(res.operations)
            for stage in (part_owner or item).stages:
                if (stage.name in conditional_areas and stage.name in target_areas
                        and stage.area != target_areas[stage.name] and _stage_in_use(db, stage.id)):
                    res.errors.append(f"«{stage.name}»: участок нельзя изменить в этой техкарте, по этапу уже есть задания или партии")
                    return res
        # Маршрут: code = название операции — ключ сопоставления, партии и
        # история остаются на своих операциях (services/routes.py).
        try:
            apply_route(
                db, part_owner or item,
                [RouteStep(code=n, name=n, area=a, role=res.op_roles.get(n), piece_rate=res.op_rates.get(n)) for n, a in res.operations],
            )
        except RouteInUseError as e:
            # Партии/история на этапе, которого по правилам больше нет, — как
            # ошибка данных: вызывающий код откатит savepoint.
            res.errors.append(str(e))
            return res
        db.flush()
        stage_by_name = {s.name: s.id for s in item.stages}

        db.query(ItemComponent).filter(ItemComponent.parent_item_id == item.id, ItemComponent.source == "rule").delete()
        for i, c in enumerate(res.components, start=1):
            comp_item_id = c.existing_item_id
            if comp_item_id is None:
                # Два правила с одним названием — позиция заводится один раз.
                again = _find_part(db, c.name)
                comp_item_id = again.item_id if again else None
            if comp_item_id is None and c.create_material:
                again = db.query(Item).filter((Item.name == c.name) | (func.lower(Item.name) == c.name.lower())).first()
                comp_item_id = (again or new_material(db, c.name)).id
            if comp_item_id is None:
                rule = next(r for r in type_.component_rules if r.id == c.rule_id)
                part = Part(
                    name=c.name, width_mm=c.width_mm, length_m=round(c.length_mm / 1000, 3),
                    strip_width_mm=c.strip_width_mm, is_active=True,
                )
                db.add(part)
                db.flush()
                if rule.route_part_id:
                    template = db.get(Part, rule.route_part_id)
                    if template is not None:
                        # Новая деталь — этапов ещё нет, убирать нечего.
                        apply_route(db, part, [RouteStep(code=s.code, name=s.name, area=s.area, role=s.role, piece_rate=s.piece_rate) for s in template.stages], preserve_in_use=True)
                        part.area = template.area
                db.flush()
                comp_item_id = part.item_id
            if c.child_type_id is not None:
                # Компонент со своим типом: тип, значения свойств и его
                # собственные правила (маршрут, состав) — вглубь.
                child = db.get(Item, comp_item_id)
                child_type = db.get(ItemType, c.child_type_id)
                values = c.child_values or {}
                # Импорт привязывает готовую деталь с теми же параметрами.
                # Её маршрут может содержать этапы действующих партий.
                if not (reuse_configured_components and _reuse_configured_component(db, child, child_type, values)):
                    _set_values(db, child, child_type, values)
                    guess_group(db, child)
                    sub = apply(db, child, _depth + 1, reuse_configured_components=reuse_configured_components)
                    if sub.errors:
                        res.errors.extend(f"«{c.name}»: {e}" for e in sub.errors)
                        return res
                    pin_film(db, child)
            db.add(
                ItemComponent(
                    parent_item_id=item.id, component_item_id=comp_item_id, qty_per_unit=c.qty,
                    stage_id=stage_by_name.get(c.operation_name) if c.operation_name else None,
                    source="rule", rule_id=c.rule_id, sort_order=1000 + i,
                )
            )
        db.flush()
    return res


COLOR_CODE = "цвет"
FILM_MATERIAL = "материал_плёнки"
FILM_COLOR = "цвет_плёнки"
FILM_THICKNESS = "толщина_плёнки"  # мм; пусто — любая толщина этой плёнки


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("ё", "е").split())


def film_candidates(db: Session, color_value: str):
    """Позиции плёнки для коммерческого цвета («ПЭТ Бежевый (cream silk)»):
    по привязке варианта цвета (материал и цвет плёнки). Материал «ПЭТ» —
    любой ПЭТ (2Д/3Д решается у детали)."""
    from app.models.dictionaries import Color, Material, MaterialSku
    from app.models.items import ItemProperty

    import re

    opts = [o for o in db.query(ItemPropertyOption).join(ItemProperty).filter(ItemProperty.code == COLOR_CODE) if (o.params or {}).get(FILM_COLOR)]
    opt = next((o for o in opts if _norm(o.value) == _norm(color_value)), None)
    if opt is None:
        # «ПЭТ Бежевый (cream silk)» — пояснение в скобках, плёнка та же,
        # что у «ПЭТ Бежевый» (15.10: 9 панелей щитовых без плёнки)
        bare = re.sub(r"\s*\([^()]*\)\s*$", "", color_value)
        if bare != color_value:
            opt = next((o for o in opts if _norm(o.value) == _norm(bare)), None)
    if opt is None:
        return []
    material, color = str(opt.params.get(FILM_MATERIAL) or ""), str(opt.params[FILM_COLOR])
    thickness = opt.params.get(FILM_THICKNESS)
    skus = (
        db.query(MaterialSku)
        .join(Color, Color.id == MaterialSku.color_id)
        .join(Material, Material.id == MaterialSku.material_id)
        .options(contains_eager(MaterialSku.color), contains_eager(MaterialSku.material), joinedload(MaterialSku.thickness))
        .filter(MaterialSku.is_active.is_(True))
        .all()
    )  # цвет, материал, толщина — тем же запросом (14.10: было по запросу на позицию)
    return [
        s
        for s in skus
        if _norm(s.color.name) == _norm(color)
        and (not material or _norm(s.material.name) == _norm(material) or _norm(s.material.name).startswith(_norm(material) + " "))
        and (thickness in (None, "") or abs(float(s.thickness.value_mm) - float(thickness)) < 1e-6)
    ]


def item_values_color(db: Session, item: Item) -> str | None:
    """Цвет позиции подписью (у списка — значение варианта)."""
    prop = next((p for p in item.type.properties if p.code == COLOR_CODE), None) if item.type else None
    if prop is None:
        return None
    raw = item_values(db, item).get(prop.id)
    if prop.value_type == "list":
        return db.get(ItemPropertyOption, raw).value if raw else None
    return str(raw) if raw else None


def pin_film(db: Session, item: Item) -> None:
    """Детали п/ф с цветом — закрепить плёнку, если по цвету она одна
    (Эмалит белый → ПВХ Эмалит Белый 0.18). Несколько (ПЭТ 2Д/3Д, разная
    толщина) — не трогаем: выбирается у детали. Уже закреплённую — не
    меняем."""
    part = db.query(Part).filter(Part.item_id == item.id).first()
    if part is None or part.default_material_sku_id is not None or item.type is None:
        return
    value = item_values_color(db, item)
    if not value:
        return
    cands = film_candidates(db, value)
    if len(cands) == 1:
        part.default_material_sku_id = cands[0].id


def link_model(db: Session, item: Item) -> Item | None:
    """Вариант → его модель («Щитовая дверь В-9»): по значению свойства,
    задающего модель у типа. Модели нет — заводится (без commit). У типа
    без моделей или у позиции без этого значения — ссылка снимается."""
    type_ = item.type
    prop = next((p for p in type_.properties if p.id == type_.model_property_id), None) if type_ else None
    value = (
        db.query(ItemPropertyValue)
        .filter(ItemPropertyValue.item_id == item.id, ItemPropertyValue.property_id == prop.id)
        .first()
        if prop is not None and not item.is_model
        else None
    )
    if value is None or value.option_id is None:
        item.model_id = None
        return None
    model = (
        db.query(Item)
        .join(ItemPropertyValue, ItemPropertyValue.item_id == Item.id)
        .filter(
            Item.is_model.is_(True), Item.type_id == type_.id,
            ItemPropertyValue.property_id == prop.id, ItemPropertyValue.option_id == value.option_id,
        )
        .first()
    )
    if model is None:
        opt = db.get(ItemPropertyOption, value.option_id)
        model = Item(kind_id=item.kind_id, name=f"{type_.name} {opt.value}"[:255], type_id=type_.id, is_model=True)
        db.add(model)
        db.flush()
        db.add(ItemPropertyValue(item_id=model.id, property_id=prop.id, option_id=opt.id))
        db.flush()
    item.model_id = model.id
    return model


def guess_group(db: Session, item: Item) -> None:
    """Группа новой позиции без группы — как у позиций того же типа с теми же
    вариантами свойств-списков (линия «МК» → «МК / Детали»): самая частая
    среди них. Не нашлось — остаётся без группы."""
    if item.group_id is not None or item.type is None:
        return
    # вариант модели — в папку своей модели (14.10: «Серия В → В-13»)
    model = db.get(Item, item.model_id) if item.model_id else None
    if model is not None and model.group_id is not None:
        item.group_id = model.group_id
        return
    lists = [p.id for p in item.type.properties if p.value_type == "list"]
    mine = {
        v.property_id: v.option_id
        for v in db.query(ItemPropertyValue).filter(ItemPropertyValue.item_id == item.id, ItemPropertyValue.property_id.in_(lists))
    }
    q = db.query(Item.group_id, func.count(Item.id)).filter(
        Item.type_id == item.type_id, Item.id != item.id, Item.group_id.isnot(None), Item.is_model.is_(False)
    )
    for pid, oid in mine.items():
        q = q.filter(Item.id.in_(
            db.query(ItemPropertyValue.item_id).filter(ItemPropertyValue.property_id == pid, ItemPropertyValue.option_id == oid)
        ))
    best = q.group_by(Item.group_id).order_by(func.count(Item.id).desc()).first()
    if best is not None:
        item.group_id = best[0]


def property_codes(type_: ItemType) -> set[str]:
    return {p.code for p in type_.properties}


def list_param_codes(type_: ItemType) -> dict[str, set[str]]:
    return {p.code: {f["code"] for f in (p.option_fields or [])} for p in type_.properties if p.value_type == "list"}



def ensure_item(
    db: Session, type_: ItemType, values: dict[int, object], *, force_new: bool = False,
    reuse_configured_components: bool = False,
) -> tuple[Item | None, bool, list[str]]:
    """Позиция по типу и значениям свойств (без commit): название — по
    шаблону типа, техкарта — по его правилам. Такая позиция уже есть —
    вернуть её (одна позиция на сочетание свойств). Возвращает (позиция,
    создана ли, ошибки); при ошибках позиция None и ничего не записано —
    внутри savepoint."""
    from sqlalchemy import func as _func

    if not type_.name_template:
        return None, False, ["У типа не задан шаблон названия позиции"]
    # исполнение (26.10) — в строке заказа, позицию не задаёт
    execution = {p.id for p in type_.properties if (p.role or "construction") == "execution"}
    values = {pid: v for pid, v in values.items() if pid not in execution}
    missing = [
        p.name for p in type_.properties
        if p.is_required and p.id not in execution and p.value_type != "bool" and values.get(p.id) in (None, "")
    ]
    if missing:
        return None, False, ["Не заполнено: " + ", ".join(missing)]
    res = compute(db, type_, context_from_values(db, type_, values))
    if res.errors:
        return None, False, res.errors
    existing = db.query(Item).filter(Item.kind_id == type_.kind_id, (Item.name == res.name) | (_func.lower(Item.name) == res.name.lower())).first()
    if existing is not None:
        if existing.type_id not in (None, type_.id):
            other = db.get(ItemType, existing.type_id)
            return None, False, [
                f"«{existing.name}» уже есть, но это позиция типа «{other.name if other else existing.type_id}» — "
                "добавьте в шаблон названия то, что их различает"
            ]
        return existing, False, []
    matches = find_items_by_values(db, type_, values)
    if len(matches) == 1 and not force_new:
        return matches[0], False, []
    if len(matches) > 1 and not force_new:
        names = "; ".join(item.name for item in matches[:5])
        suffix = " …" if len(matches) > 5 else ""
        return None, False, [
            f"Для этой конструкции найдено несколько существующих позиций: {names}{suffix}. "
            "Выберите позицию вручную или уточните номенклатуру."
        ]
    sp = db.begin_nested()
    if type_.kind.code == KIND_PF:
        # П/ф ведётся партиями через деталь (Part) — заводим её, позиция
        # номенклатуры появится сама. Ширина/длина — из свойств (мм); крой
        # плёнки (длина с припуском, штрипс) правится в «Деталях п/ф».
        ctx = context_from_values(db, type_, values)
        width = ctx.get("ширина")
        length = ctx.get("длина") if ctx.get("длина") is not None else ctx.get("высота")
        part = Part(
            name=res.name, width_mm=float(width or 0), length_m=round(float(length or 0) / 1000, 3), is_active=True,
        )
        db.add(part)
        db.flush()
        item = part.item
        item.type_id = type_.id
    else:
        item = Item(kind_id=type_.kind_id, name=res.name, type_id=type_.id)
        db.add(item)
    db.flush()
    _set_values(db, item, type_, {pid: v for pid, v in values.items() if v not in (None, "")})
    applied = apply(db, item, reuse_configured_components=reuse_configured_components)
    if applied.errors:
        sp.rollback()
        return None, False, applied.errors
    link_model(db, item)
    guess_group(db, item)
    db.flush()
    sp.commit()
    return item, True, []




def item_chars(
    db: Session,
    item: Item,
    *,
    property_values: Iterable[ItemPropertyValue] | None = None,
    options: Mapping[int, ItemPropertyOption] | None = None,
) -> list[dict]:
    """Характеристики позиции для показа колонками/тегами (раскладка запуска,
    строки заказа): [{code, name, value}] по порядку свойств типа; пустые и
    «нет» пропускаются, «да» — название свойства."""
    if item is None or item.type is None:
        return []
    vals = item_values(db, item, property_values=property_values)
    out = []
    for p in sorted(item.type.properties, key=lambda p: (p.sort_order or 0, p.id)):
        v = vals.get(p.id)
        if v in (None, "", False):
            continue
        if p.value_type == "list":
            opt = db.get(ItemPropertyOption, v) if options is None else options.get(v)
            text = (opt.label or opt.value) if opt else None
        elif p.value_type == "bool":
            text = "да"
        elif p.value_type == "number":
            text = f"{float(v):g}" + (f" {p.unit}" if p.unit else "")
        else:
            text = str(v)
        if text:
            out.append({"code": p.code, "name": p.name, "value": text})
    return out


def item_chars_by_id(db: Session, items: Mapping[int, Item]) -> dict[int, list[dict]]:
    if not items:
        return {}

    values_by_item = defaultdict(list)
    option_ids = set()
    for value in db.query(ItemPropertyValue).filter(ItemPropertyValue.item_id.in_(items)):
        values_by_item[value.item_id].append(value)
        if value.option_id is not None:
            option_ids.add(value.option_id)
    options = {
        option.id: option
        for option in db.query(ItemPropertyOption).filter(ItemPropertyOption.id.in_(option_ids))
    } if option_ids else {}
    return {
        item_id: item_chars(db, item, property_values=values_by_item[item_id], options=options)
        for item_id, item in items.items()
    }


def item_chars_cached(db: Session, item_id: int | None) -> list[dict]:
    """item_chars с кэшем на сессию (один запрос — одна сессия)."""
    if not item_id:
        return []
    cache = db.info.setdefault("item_chars", {})
    if item_id not in cache:
        cache[item_id] = item_chars(db, db.get(Item, item_id))
    return cache[item_id]
