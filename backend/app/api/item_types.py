"""Типы изделий и их свойства (единая модель, пункты 1–2).

Тип — внутри вида номенклатуры (ГП → «Щитовая дверь»); свойства типа —
характеристики позиции (число / текст / да-нет / список); у списка варианты
со своими параметрами (серия → толщина каркаса…). Значения — у позиции.
Удалить то, что уже где-то заполнено, нельзя: понятная ошибка вместо тихой
потери значений."""

import re

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.items import view_items
from app.core.security import require_permission
from app.db.session import get_db
from app.models.areas import Area
from app.models.dictionaries import Part
from app.models.items import (
    PROPERTY_VALUE_TYPES,
    Item,
    ItemKind,
    ItemProperty,
    ItemPropertyOption,
    ItemPropertyValue,
    ItemType,
    ItemTypeComponent,
    ItemTypeOperation,
)
from app.services import item_attrs
from app.services import type_rules
from app.services.expressions import ExpressionError, names_in, names_in_template

router = APIRouter(tags=["item-types"])

manage_types = require_permission("production_tasks.manage", "materials.manage")

_OPTION_FIELD_TYPES = ("number", "text")


class OptionField(BaseModel):
    code: str
    name: str
    value_type: str = "number"


class PropertyOptionIn(BaseModel):
    id: int | None = None
    value: str
    label: str | None = None  # подпись для показа; пусто — само значение
    params: dict[str, float | str | None] = {}
    is_active: bool = True


class PropertyOptionOut(PropertyOptionIn):
    id: int
    used: int = 0


class PropertyIn(BaseModel):
    name: str
    code: str | None = None
    value_type: str
    unit: str | None = None
    is_required: bool = False
    option_fields: list[OptionField] = []
    # роль (26.10): construction — задаёт позицию; execution — выбор в строке заказа
    role: str = "construction"
    operation: str | None = None  # на какой операции нужно (указание мастеру)


class PropertyOut(BaseModel):
    id: int
    code: str
    name: str
    value_type: str
    unit: str | None
    is_required: bool
    sort_order: int
    option_fields: list[OptionField]
    options: list[PropertyOptionOut]
    used: int
    role: str = "construction"
    operation: str | None = None


class ItemTypeIn(BaseModel):
    kind_code: str
    name: str


class ItemTypeUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None
    name_template: str | None = None
    # Код свойства-списка, задающего модель («серия»); "" — без моделей.
    model_property_code: str | None = None
    # Направление и стадия позиций типа; "" — снять.
    direction: str | None = None
    stage: str | None = None
    # Условие «типовой размер» (программа станка готовая); "" — не проверять.
    standard_condition: str | None = None


class OperationAreaRule(BaseModel):
    area: str
    condition: str = Field(min_length=1, max_length=500)


class TypeOperationIO(BaseModel):
    area_rules: list[OperationAreaRule] | None = None
    name: str
    area: str | None = None  # None — «общий запас» (только последняя операция)
    condition: str | None = None
    role: str | None = "keep"  # вид операции (services/operation_roles); keep — как было
    piece_rate_expr: str | None = "keep"  # сдельная расценка, ₽/шт — формула; keep — как было


class TypeComponentIO(BaseModel):
    name_template: str
    qty_expr: str = "1"
    condition: str | None = None
    width_expr: str | None = None
    length_expr: str | None = None
    strip_width_expr: str | None = None
    route_part_id: int | None = None
    operation_name: str | None = None
    # Компонент со своим типом: тип (вида «П/ф») и формулы его свойств.
    component_type_id: int | None = None
    component_values: dict[str, str] = {}


class ItemTypeOut(BaseModel):
    id: int
    kind_code: str
    kind_name: str
    name: str
    is_active: bool
    item_count: int
    model_count: int = 0
    name_template: str | None = None
    model_property_code: str | None = None
    direction: str | None = None
    stage: str | None = None
    standard_condition: str | None = None
    import_template: dict | None = None
    properties: list[PropertyOut]
    operations: list[TypeOperationIO] = []
    component_rules: list[TypeComponentIO] = []


def _slug(name: str) -> str:
    """Код свойства из названия — на него будут ссылаться правила состава
    («ширина + 10»), поэтому читаемый, по-русски можно."""
    code = re.sub(r"[^0-9a-zа-яё]+", "_", name.strip().lower()).strip("_")
    return code[:64] or "svoystvo"


def _property_out(db: Session, p: ItemProperty) -> PropertyOut:
    used_by_option = dict(
        db.query(ItemPropertyValue.option_id, func.count())
        .filter(ItemPropertyValue.property_id == p.id, ItemPropertyValue.option_id.isnot(None))
        .group_by(ItemPropertyValue.option_id)
        .all()
    )
    used = db.query(func.count()).select_from(ItemPropertyValue).filter(ItemPropertyValue.property_id == p.id).scalar()
    return PropertyOut(
        id=p.id, code=p.code, name=p.name, value_type=p.value_type, unit=p.unit, is_required=p.is_required,
        sort_order=p.sort_order, option_fields=[OptionField(**f) for f in (p.option_fields or [])],
        options=[
            PropertyOptionOut(
                id=o.id, value=o.value, label=o.label, params=o.params or {}, is_active=o.is_active,
                used=used_by_option.get(o.id, 0),
            )
            for o in p.options
        ],
        used=used or 0,
        role=p.role or "construction", operation=p.operation,
    )


def _type_out(db: Session, t: ItemType) -> ItemTypeOut:
    count = db.query(func.count(Item.id)).filter(Item.type_id == t.id, Item.is_model.is_(False)).scalar()
    models = db.query(func.count(Item.id)).filter(Item.type_id == t.id, Item.is_model.is_(True)).scalar()
    model_prop = next((p for p in t.properties if p.id == t.model_property_id), None)
    return ItemTypeOut(
        id=t.id, kind_code=t.kind.code, kind_name=t.kind.name, name=t.name, is_active=t.is_active,
        item_count=count or 0, model_count=models or 0, name_template=t.name_template,
        model_property_code=model_prop.code if model_prop else None,
        direction=t.direction, stage=t.stage, standard_condition=t.standard_condition, import_template=t.import_template,
        properties=[_property_out(db, p) for p in t.properties],
        operations=[
            TypeOperationIO(name=o.name, area=o.area, condition=o.condition, role=o.role,
                            piece_rate_expr=o.piece_rate_expr, area_rules=o.area_rules or [])
            for o in t.operations
        ],
        component_rules=[
            TypeComponentIO(
                name_template=r.name_template, qty_expr=r.qty_expr, condition=r.condition, width_expr=r.width_expr,
                length_expr=r.length_expr, strip_width_expr=r.strip_width_expr, route_part_id=r.route_part_id,
                operation_name=r.operation_name, component_type_id=r.component_type_id,
                component_values=dict(r.component_values or {}),
            )
            for r in t.component_rules
        ],
    )


def _get_type(db: Session, type_id: int) -> ItemType:
    t = db.get(ItemType, type_id)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Тип не найден")
    return t


def _get_property(db: Session, property_id: int) -> ItemProperty:
    p = db.get(ItemProperty, property_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Свойство не найдено")
    return p


def _validate_property(payload: PropertyIn) -> None:
    if payload.value_type not in PROPERTY_VALUE_TYPES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестный тип значения")
    if not payload.name.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Укажите название свойства")
    codes = [f.code.strip() for f in payload.option_fields]
    if len(set(codes)) != len(codes) or any(not c for c in codes):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Параметры вариантов: коды должны быть заполнены и не повторяться")
    if any(f.value_type not in _OPTION_FIELD_TYPES for f in payload.option_fields):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Параметр варианта — число или текст")


@router.get("/item-types", response_model=list[ItemTypeOut])
def list_item_types(
    kind: str | None = Query(default=None), db: Session = Depends(get_db), user=Depends(view_items)
) -> list[ItemTypeOut]:
    q = db.query(ItemType).join(ItemKind, ItemKind.id == ItemType.kind_id)
    if kind:
        q = q.filter(ItemKind.code == kind)
    return [_type_out(db, t) for t in q.order_by(ItemKind.sort_order, ItemType.sort_order, ItemType.name)]


@router.post("/item-types", response_model=ItemTypeOut, status_code=status.HTTP_201_CREATED)
def create_item_type(payload: ItemTypeIn, db: Session = Depends(get_db), user=Depends(manage_types)) -> ItemTypeOut:
    kind = db.query(ItemKind).filter(ItemKind.code == payload.kind_code).first()
    if kind is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Вид номенклатуры не найден")
    name = " ".join(payload.name.split())
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Укажите название типа")
    if db.query(ItemType.id).filter(ItemType.kind_id == kind.id, func.lower(ItemType.name) == name.lower()).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Такой тип уже есть")
    t = ItemType(kind_id=kind.id, name=name)
    db.add(t)
    db.commit()
    db.refresh(t)
    return _type_out(db, t)


@router.put("/item-types/{type_id}", response_model=ItemTypeOut)
def update_item_type(
    type_id: int, payload: ItemTypeUpdate, db: Session = Depends(get_db), user=Depends(manage_types)
) -> ItemTypeOut:
    t = _get_type(db, type_id)
    if payload.name is not None:
        name = " ".join(payload.name.split())
        if not name:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Укажите название типа")
        clash = db.query(ItemType.id).filter(
            ItemType.kind_id == t.kind_id, func.lower(ItemType.name) == name.lower(), ItemType.id != t.id
        ).first()
        if clash:
            raise HTTPException(status.HTTP_409_CONFLICT, "Такой тип уже есть")
        t.name = name
    if payload.is_active is not None:
        t.is_active = payload.is_active
    if payload.name_template is not None:
        tpl = " ".join(payload.name_template.split()) or None
        if tpl and len(tpl) > 1000:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Шаблон названия длиннее 1000 символов")
        if tpl:
            _check_template(t, tpl, "Название позиции")
        t.name_template = tpl
    if payload.standard_condition is not None:
        cond = " ".join(payload.standard_condition.split()) or None
        if cond:
            _check_expr(t, cond, "Типовой размер")
        t.standard_condition = cond
    if payload.direction is not None:
        if payload.direction and payload.direction not in item_attrs.DIRECTIONS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестное направление")
        t.direction = payload.direction or None
    if payload.stage is not None:
        if payload.stage and payload.stage not in item_attrs.STAGES:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестная стадия")
        if payload.stage and t.kind.code != "pf":
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Стадия — только у типов п/ф")
        t.stage = payload.stage or None
    if payload.model_property_code is not None:
        code = payload.model_property_code.strip()
        prop = next((p for p in t.properties if p.code == code), None) if code else None
        if code and (prop is None or prop.value_type != "list"):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Модель задаётся свойством-списком этого типа (например, «серия»)")
        if (prop.id if prop else None) != t.model_property_id:
            t.model_property_id = prop.id if prop else None
            db.flush()
            # Переразложить позиции типа по моделям.
            for item in db.query(Item).filter(Item.type_id == t.id, Item.is_model.is_(False)):
                type_rules.link_model(db, item)
    db.commit()
    return _type_out(db, t)


class ImportTemplateIn(BaseModel):
    # None — убрать шаблон (график этого типа не импортируется)
    template: dict | None = None


@router.put("/item-types/{type_id}/import-template", response_model=ItemTypeOut)
def set_import_template(
    type_id: int, payload: ImportTemplateIn, db: Session = Depends(get_db), user=Depends(manage_types)
) -> ItemTypeOut:
    """Шаблон импорта графика (services/import_template.py) — с проверкой
    против свойств типа: колонки, правила, варианты."""
    from app.services.import_template import validate

    t = _get_type(db, type_id)
    tpl = payload.template
    if tpl is not None:
        clean = {
            "columns": [
                {k: v for k, v in c.items() if k in ("title", "role", "code", "codes", "from_name") and v not in (None, "", False)}
                for c in tpl.get("columns") or []
            ],
            "defaults": [
                {k: v for k, v in d.items() if k in ("code", "from", "fallback") and v not in (None, "")}
                for d in tpl.get("defaults") or [] if d.get("code")
            ],
            "rules": [
                {k: v for k, v in r.items() if k in ("code", "source", "pattern", "capture", "value", "take") and v not in (None, "", False)}
                for r in tpl.get("rules") or [] if r.get("code") or r.get("pattern")
            ],
        }
        errors = validate(clean, t)
        if errors:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Шаблон импорта: " + "; ".join(errors[:5]))
        tpl = clean
    t.import_template = tpl
    db.commit()
    return _type_out(db, t)


class ImportTemplateTestIn(BaseModel):
    template: dict
    text: str


class ImportTemplateTestRow(BaseModel):
    line_no: int
    name: str
    values: dict[str, str]
    errors: list[str]


@router.post("/item-types/{type_id}/import-template/test", response_model=list[ImportTemplateTestRow])
def test_import_template(
    type_id: int, payload: ImportTemplateTestIn, db: Session = Depends(get_db), user=Depends(manage_types)
) -> list[ImportTemplateTestRow]:
    """Проверить шаблон на вставленных строках, ничего не сохраняя: какие
    свойства получит каждая строка."""
    from app.services.import_template import Template, validate
    from app.services.schedule_import import _values_for_row  # noqa: PLC2701

    t = _get_type(db, type_id)
    errors = validate(payload.template, t)
    if errors:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Шаблон импорта: " + "; ".join(errors[:5]))
    tpl = Template.of(payload.template)
    from app.services.import_template import parse_rows

    rows, parse_errors = parse_rows(payload.text, tpl)
    props = {p.id: p for p in t.properties}
    out = [ImportTemplateTestRow(line_no=0, name="", values={}, errors=[e]) for e in parse_errors]
    for r in rows[:200]:
        values, errs = _values_for_row(t, tpl, r, db)
        shown: dict[str, str] = {}
        for pid, v in values.items():
            p = props.get(pid)
            if p is None:
                continue
            if p.value_type == "list":
                o = next((o for o in p.options if o.id == v), None)
                shown[p.name] = (o.label or o.value) if o else str(v)
            elif p.value_type == "bool":
                shown[p.name] = "да" if v else "нет"
            elif p.value_type == "number":
                shown[p.name] = f"{float(v):g}"
            else:
                shown[p.name] = str(v or "")
        out.append(ImportTemplateTestRow(line_no=r.line_no, name=r.name_text, values=shown, errors=errs))
    db.rollback()  # подбор цвета мог завести синонимы — проверка ничего не сохраняет
    return out


@router.delete("/item-types/{type_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item_type(type_id: int, db: Session = Depends(get_db), user=Depends(manage_types)) -> None:
    t = _get_type(db, type_id)
    if db.query(Item.id).filter(Item.type_id == t.id).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "У типа есть позиции — уберите тип у них или отправьте тип в архив")
    db.delete(t)
    db.commit()


@router.post("/item-types/{type_id}/properties", response_model=PropertyOut, status_code=status.HTTP_201_CREATED)
def create_property(
    type_id: int, payload: PropertyIn, db: Session = Depends(get_db), user=Depends(manage_types)
) -> PropertyOut:
    t = _get_type(db, type_id)
    _validate_property(payload)
    code = _slug(payload.code or payload.name)
    if any(p.code == code for p in t.properties):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Свойство с кодом «{code}» уже есть у типа")
    p = ItemProperty(
        type_id=t.id, code=code, name=payload.name.strip(), value_type=payload.value_type,
        unit=(payload.unit or "").strip() or None, is_required=payload.is_required,
        sort_order=max((x.sort_order for x in t.properties), default=0) + 1,
        option_fields=[f.model_dump() for f in payload.option_fields] if payload.value_type == "list" else [],
        role=_role(payload.role), operation=(payload.operation or "").strip() or None,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return _property_out(db, p)


@router.put("/item-properties/{property_id}", response_model=PropertyOut)
def update_property(
    property_id: int, payload: PropertyIn, db: Session = Depends(get_db), user=Depends(manage_types)
) -> PropertyOut:
    p = _get_property(db, property_id)
    _validate_property(payload)
    used = db.query(ItemPropertyValue.item_id).filter(ItemPropertyValue.property_id == p.id).first() is not None
    if used and payload.value_type != p.value_type:
        raise HTTPException(status.HTTP_409_CONFLICT, "Свойство уже заполнено у позиций — тип значения менять нельзя")
    if payload.code and _slug(payload.code) != p.code:
        code = _slug(payload.code)
        if db.query(ItemProperty.id).filter(ItemProperty.type_id == p.type_id, ItemProperty.code == code).first():
            raise HTTPException(status.HTTP_409_CONFLICT, f"Свойство с кодом «{code}» уже есть у типа")
        p.code = code
    p.name = payload.name.strip()
    p.value_type = payload.value_type
    p.unit = (payload.unit or "").strip() or None
    p.is_required = payload.is_required
    p.option_fields = [f.model_dump() for f in payload.option_fields] if payload.value_type == "list" else []
    p.role, p.operation = _role(payload.role), (payload.operation or "").strip() or None
    db.commit()
    db.refresh(p)
    return _property_out(db, p)


def _role(v: str | None) -> str:
    return "execution" if v == "execution" else "construction"



@router.delete("/item-properties/{property_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_property(property_id: int, db: Session = Depends(get_db), user=Depends(manage_types)) -> None:
    p = _get_property(db, property_id)
    if db.query(ItemPropertyValue.item_id).filter(ItemPropertyValue.property_id == p.id).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Свойство уже заполнено у позиций — удалить нельзя")
    db.delete(p)
    db.commit()


@router.put("/item-properties/{property_id}/options", response_model=PropertyOut)
def replace_options(
    property_id: int, payload: list[PropertyOptionIn], db: Session = Depends(get_db), user=Depends(manage_types)
) -> PropertyOut:
    """Варианты списка целиком: правка на месте по id (значения у позиций
    ссылаются на вариант), новый — без id; убрать можно только вариант,
    который нигде не выбран."""
    p = _get_property(db, property_id)
    if p.value_type != "list":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Варианты — только у свойства-списка")
    field_codes = {f["code"] for f in (p.option_fields or [])}
    values = [" ".join(o.value.split()) for o in payload]
    if any(not v for v in values) or len({v.lower() for v in values}) != len(values):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Варианты должны быть заполнены и не повторяться")
    existing = {o.id: o for o in p.options}
    keep = {o.id for o in payload if o.id is not None}
    for oid, o in existing.items():
        if oid not in keep:
            if db.query(ItemPropertyValue.item_id).filter(ItemPropertyValue.option_id == oid).first():
                raise HTTPException(status.HTTP_409_CONFLICT, f"Вариант «{o.value}» выбран у позиций — уберите его там или отправьте в архив")
            p.options.remove(o)
            db.delete(o)
    db.flush()
    for i, (o, value) in enumerate(zip(payload, values), start=1):
        params = {k: v for k, v in (o.params or {}).items() if k in field_codes and v not in (None, "")}
        label = " ".join((o.label or "").split())[:128] or None
        if o.id is not None:
            opt = existing.get(o.id)
            if opt is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Вариант не найден")
            opt.value, opt.label, opt.params, opt.is_active, opt.sort_order = value, label, params, o.is_active, i
        else:
            p.options.append(ItemPropertyOption(value=value, label=label, params=params, is_active=o.is_active, sort_order=i))
    db.commit()
    db.refresh(p)
    return _property_out(db, p)


class ItemPropertiesOut(BaseModel):
    item_id: int
    kind_code: str
    type_id: int | None
    values: dict[int, float | str | bool | int | None]  # property_id → число/текст/да-нет/id варианта
    # Свойства сохранены, но правила типа не применились (не хватает данных).
    rules_errors: list[str] = []


class ItemPropertiesIn(BaseModel):
    type_id: int | None
    values: dict[int, float | str | bool | int | None] = Field(default_factory=dict)


def _read_values(db: Session, item: Item) -> dict[int, float | str | bool | int | None]:
    out: dict[int, float | str | bool | int | None] = {}
    props = {p.id: p for p in (item.type.properties if item.type else [])}
    for v in db.query(ItemPropertyValue).filter(ItemPropertyValue.item_id == item.id):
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


@router.get("/items/{item_id}/properties", response_model=ItemPropertiesOut)
def get_item_properties(item_id: int, db: Session = Depends(get_db), user=Depends(view_items)) -> ItemPropertiesOut:
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Позиция не найдена")
    return ItemPropertiesOut(item_id=item.id, kind_code=item.kind.code, type_id=item.type_id, values=_read_values(db, item))


@router.put("/items/{item_id}/properties", response_model=ItemPropertiesOut)
def set_item_properties(
    item_id: int, payload: ItemPropertiesIn, db: Session = Depends(get_db), user=Depends(manage_types)
) -> ItemPropertiesOut:
    """Тип позиции и значения его свойств целиком. Смена типа снимает
    значения свойств прежнего типа."""
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Позиция не найдена")
    if item.is_model:
        raise HTTPException(status.HTTP_409_CONFLICT, "Это модель — свойства задаются у её вариантов")
    new_type = _get_type(db, payload.type_id) if payload.type_id is not None else None
    if new_type is not None and new_type.kind_id != item.kind_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Тип относится к другому виду номенклатуры")
    db.query(ItemPropertyValue).filter(ItemPropertyValue.item_id == item.id).delete()
    item.type_id = new_type.id if new_type else None
    if new_type is not None:
        _write_values(db, item, new_type, payload.values)
    db.flush()
    db.refresh(item)
    rules_errors: list[str] = []
    if new_type is not None and (new_type.operations or new_type.component_rules or new_type.name_template):
        sp = db.begin_nested()
        res = type_rules.apply(db, item)
        if res.errors:
            sp.rollback()
            rules_errors = res.errors
        else:
            sp.commit()
    type_rules.link_model(db, item)
    db.commit()
    db.refresh(item)
    return ItemPropertiesOut(
        item_id=item.id, kind_code=item.kind.code, type_id=item.type_id, values=_read_values(db, item),
        rules_errors=rules_errors,
    )


def _write_values(db: Session, item: Item, new_type: ItemType, values: dict) -> None:
    """Записать значения свойств позиции по типу (старые значения уже сняты)."""
    missing = []
    for p in new_type.properties:
        raw = values.get(p.id)
        if raw is None or raw == "":
            if p.is_required:
                missing.append(p.name)
            continue
        v = ItemPropertyValue(item_id=item.id, property_id=p.id)
        try:
            if p.value_type == "number":
                v.value_number = float(raw)
            elif p.value_type == "text":
                v.value_text = str(raw).strip()[:255]
            elif p.value_type == "bool":
                v.value_bool = bool(raw)
            else:
                opt = db.get(ItemPropertyOption, int(raw))
                if opt is None or opt.property_id != p.id:
                    raise ValueError
                v.option_id = opt.id
        except (TypeError, ValueError) as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"«{p.name}»: неверное значение") from e
        db.add(v)
    if missing:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Заполните: " + ", ".join(missing))


def _check_names(t: ItemType, used: set[str], where: str) -> None:
    known = type_rules.property_codes(t)
    unknown = sorted(used - known)
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"{where}: нет свойства «{unknown[0]}» — коды свойств типа: {', '.join(sorted(known)) or 'нет свойств'}",
        )


def _check_expr(t: ItemType, expr: str | None, where: str) -> None:
    if not expr or not expr.strip():
        return
    try:
        _check_names(t, names_in(expr), where)
    except ExpressionError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{where}: {e}") from e


def _check_template(t: ItemType, tpl: str, where: str) -> None:
    try:
        _check_names(t, names_in_template(tpl), where)
    except ExpressionError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{where}: {e}") from e


@router.put("/item-types/{type_id}/operations", response_model=ItemTypeOut)
def set_type_operations(
    type_id: int, payload: list[TypeOperationIO], db: Session = Depends(get_db), user=Depends(manage_types)
) -> ItemTypeOut:
    """Операции маршрута типа по порядку, с условием (пусто — всегда)."""
    t = _get_type(db, type_id)
    areas = {a.code for a in db.query(Area)}
    names = [" ".join(o.name.split()) for o in payload]
    if any(not n for n in names) or len({n.lower() for n in names}) != len(names):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Названия операций должны быть заполнены и не повторяться")
    for i, (o, n) in enumerate(zip(payload, names)):
        if o.area is None:
            if i != len(payload) - 1:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    f"Операция «{n}»: без участка может быть только последняя («Готово» — общий запас)",
                )
        elif o.area not in areas:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Операция «{n}»: участок не найден")
        _check_expr(t, o.condition, f"Условие операции «{n}»")
        for rule in o.area_rules or []:
            if rule.area not in areas or not rule.condition.strip():
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Операция «{n}»: задайте участок и условие")
            _check_expr(t, rule.condition, f"Выбор участка операции «{n}»")
    from app.services.operation_roles import KEEP, clean_role

    old_roles = {o.name: o.role for o in t.operations}
    old_rates = {o.name: o.piece_rate_expr for o in t.operations}
    old_area_rules = {o.name: o.area_rules for o in t.operations}
    roles = []
    rates = []
    for o, n in zip(payload, names):
        try:
            roles.append(old_roles.get(n) if o.role == KEEP else clean_role(o.role))
        except ValueError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Операция «{n}»: {e}") from e
        expr = old_rates.get(n) if o.piece_rate_expr == KEEP else ((o.piece_rate_expr or "").strip() or None)
        if expr:
            _check_expr(t, expr, f"Расценка операции «{n}»")
        rates.append(expr)
    t.operations.clear()
    db.flush()
    for i, (o, n, role, rate) in enumerate(zip(payload, names, roles, rates), start=1):
        t.operations.append(
            ItemTypeOperation(
                sequence_order=i, name=n, area=o.area, condition=(o.condition or "").strip() or None, role=role,
                piece_rate_expr=rate,
                area_rules=old_area_rules.get(n) if o.area_rules is None else [r.model_dump() for r in o.area_rules],
            )
        )
    db.commit()
    db.refresh(t)
    return _type_out(db, t)


@router.put("/item-types/{type_id}/component-rules", response_model=ItemTypeOut)
def set_type_component_rules(
    type_id: int, payload: list[TypeComponentIO], db: Session = Depends(get_db), user=Depends(manage_types)
) -> ItemTypeOut:
    """Правила состава типа: компонент по шаблону названия, количество и
    размеры — формулами от свойств."""
    t = _get_type(db, type_id)
    pf_kind = db.query(ItemKind).filter(ItemKind.code == "pf").first()
    for r in payload:
        tpl = " ".join(r.name_template.split())
        child = db.get(ItemType, r.component_type_id) if r.component_type_id else None
        if r.component_type_id and child is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Тип компонента не найден")
        if not tpl and child is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Укажите шаблон названия компонента или его тип")
        where = f"Правило «{tpl or child.name}»"
        if child is not None:
            if child.id == t.id:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{where}: тип не может состоять из самого себя")
            if pf_kind is None or child.kind_id != pf_kind.id:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{where}: тип компонента — только вида «П/ф»")
            if not child.name_template:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{where}: у типа «{child.name}» не задан шаблон названия")
            child_codes = type_rules.property_codes(child)
            for code, expr in (r.component_values or {}).items():
                if code not in child_codes:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{where}: у «{child.name}» нет свойства «{code}»")
                _check_expr(t, expr, f"{where}, «{code}»")
        if tpl:
            _check_template(t, tpl, where)
        for expr in (r.qty_expr, r.condition, r.width_expr, r.length_expr, r.strip_width_expr):
            _check_expr(t, expr, where)
        op_name = (r.operation_name or "").strip()
        if op_name and op_name not in {o.name for o in t.operations}:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"{where}: операции «{op_name}» нет в маршруте типа — операции: {', '.join(o.name for o in t.operations) or 'нет'}",
            )
        if r.route_part_id is not None and db.get(Part, r.route_part_id) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{where}: деталь-образец маршрута не найдена")
    # Строки состава "по правилу" ссылаются на правило (rule_id) — при замене
    # правил ссылка обнуляется, состав пересчитается при следующем применении.
    t.component_rules.clear()
    db.flush()
    for i, r in enumerate(payload, start=1):
        t.component_rules.append(
            ItemTypeComponent(
                sort_order=i, name_template=" ".join(r.name_template.split()), qty_expr=(r.qty_expr or "1").strip(),
                condition=(r.condition or "").strip() or None, width_expr=(r.width_expr or "").strip() or None,
                length_expr=(r.length_expr or "").strip() or None,
                strip_width_expr=(r.strip_width_expr or "").strip() or None, route_part_id=r.route_part_id,
                operation_name=(r.operation_name or "").strip() or None, component_type_id=r.component_type_id,
                component_values={k: v.strip() for k, v in (r.component_values or {}).items() if v and v.strip()},
            )
        )
    db.commit()
    db.refresh(t)
    return _type_out(db, t)


class PlannedComponentOut(BaseModel):
    name: str
    qty: float
    width_mm: float | None
    length_mm: float | None
    strip_width_mm: float | None
    operation_name: str | None
    exists: bool


class RulesPreviewOut(BaseModel):
    name: str | None
    operations: list[TypeOperationIO]
    components: list[PlannedComponentOut]
    errors: list[str]
    existing_item_id: int | None = None
    existing_item_name: str | None = None


class RulesPreviewIn(BaseModel):
    item_id: int | None = None
    values: dict[int, float | str | bool | int | None] = Field(default_factory=dict)


def _preview_out(db: Session, res: type_rules.RulesResult, type_: ItemType | None = None) -> RulesPreviewOut:
    existing = None
    if res.name and type_ is not None:
        existing = db.query(Item).filter(Item.kind_id == type_.kind_id, func.lower(Item.name) == res.name.lower()).first()
    return RulesPreviewOut(
        name=res.name,
        operations=[TypeOperationIO(name=n, area=a, role=res.op_roles.get(n)) for n, a in res.operations],
        components=[
            PlannedComponentOut(
                name=c.name, qty=c.qty, width_mm=c.width_mm, length_mm=c.length_mm, strip_width_mm=c.strip_width_mm,
                operation_name=c.operation_name, exists=c.existing_item_id is not None,
            )
            for c in res.components
        ],
        errors=res.errors,
        existing_item_id=existing.id if existing else None,
        existing_item_name=existing.name if existing else None,
    )


@router.post("/item-types/{type_id}/preview", response_model=RulesPreviewOut)
def preview_type_rules(
    type_id: int, payload: RulesPreviewIn, db: Session = Depends(get_db), user=Depends(view_items)
) -> RulesPreviewOut:
    """Проверка правил без сохранения: на существующей позиции типа или на
    введённых значениях свойств."""
    t = _get_type(db, type_id)
    if payload.item_id is not None:
        item = db.get(Item, payload.item_id)
        if item is None or item.type_id != t.id:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Позиция не этого типа")
        values = type_rules.item_values(db, item)
    else:
        values = {int(k): v for k, v in payload.values.items()}
    return _preview_out(db, type_rules.compute(db, t, type_rules.context_from_values(db, t, values)), t)


class ApplyResultOut(BaseModel):
    applied: int
    errors: dict[str, list[str]]  # название позиции → ошибки


@router.post("/item-types/{type_id}/apply", response_model=ApplyResultOut)
def apply_type_rules(type_id: int, db: Session = Depends(get_db), user=Depends(manage_types)) -> ApplyResultOut:
    """Пересчитать техкарты всех позиций типа по правилам. Позиция с
    ошибками в данных не меняется (остальные — применяются)."""
    t = _get_type(db, type_id)
    applied, errors = 0, {}
    for item in db.query(Item).filter(Item.type_id == t.id, Item.is_model.is_(False)).order_by(Item.name):
        sp = db.begin_nested()
        res = type_rules.apply(db, item)
        if res.errors:
            sp.rollback()
            errors[item.name] = res.errors
        else:
            sp.commit()
            applied += 1
    db.commit()
    return ApplyResultOut(applied=applied, errors=errors)


class ItemCreateIn(BaseModel):
    type_id: int
    values: dict[int, float | str | bool | int | None] = Field(default_factory=dict)


class ItemCreateOut(BaseModel):
    item_id: int
    name: str
    created: bool


@router.post("/items/by-type", response_model=ItemCreateOut, status_code=status.HTTP_201_CREATED)
def create_item_by_type(payload: ItemCreateIn, db: Session = Depends(get_db), user=Depends(manage_types)) -> ItemCreateOut:
    """Позиция по типу (ГП «Щитовая дверь» и т.п.): название — по шаблону
    типа, техкарта — по его правилам. Такая позиция уже есть — вернуть её
    (одна позиция на сочетание свойств, как «отдельная позиция на размер»)."""
    t = _get_type(db, payload.type_id)
    values = {int(k): v for k, v in payload.values.items()}
    # Значения — через ту же проверку, что в карточке позиции (тип, варианты).
    for p in t.properties:
        raw = values.get(p.id)
        if raw in (None, ""):
            continue
        try:
            if p.value_type == "number":
                values[p.id] = float(raw)
            elif p.value_type == "bool":
                values[p.id] = bool(raw)
            elif p.value_type == "list":
                opt = db.get(ItemPropertyOption, int(raw))
                if opt is None or opt.property_id != p.id:
                    raise ValueError
                values[p.id] = opt.id
            else:
                values[p.id] = str(raw).strip()[:255]
        except (TypeError, ValueError) as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"«{p.name}»: неверное значение") from e
    item, created, errors = type_rules.ensure_item(db, t, values)
    if errors:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "; ".join(errors))
    db.commit()
    return ItemCreateOut(item_id=item.id, name=item.name, created=created)
