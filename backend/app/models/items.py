import re
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint, event, false, func
from sqlalchemy.orm import Mapped, Session, attributes, mapped_column, relationship

from app.db.base import Base


class ItemKind(Base):
    """Вид номенклатуры (раздел про единую номенклатуру) — плёнка, п/ф,
    изделие…: в чём учитывается позиция и ведётся ли она партиями. Как «Вид
    номенклатуры»/«Категория» в 1С: новый вид — строка справочника, а не
    новая таблица и новый экран под каждую задачу."""

    __tablename__ = "item_kinds"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    unit: Mapped[str] = mapped_column(String(16))
    lot_tracking: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class ItemGroup(Base):
    """Группа номенклатуры — папка, как «Группа номенклатуры» в 1С: П/ф →
    МК → Стоевые… Вложенность любая (parent_id), внутри одного вида. Только
    для навигации и отборов: тип изделия (свойства, правила) — отдельно."""

    __tablename__ = "item_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind_id: Mapped[int] = mapped_column(ForeignKey("item_kinds.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("item_groups.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class Item(Base):
    """Номенклатура — одна запись на любую позицию, независимо от вида.

    На первом этапе перехода это общий «хаб»: позиции плёнки, детали п/ф и
    модели продукции остаются в своих таблицах и ссылаются сюда (item_id),
    старые экраны работают как раньше. Название в списке берётся из
    исходной таблицы (там оно правится), name здесь — снимок на момент
    создания и запасной вариант для будущих видов без своей таблицы.
    code_1c — под будущее сопоставление с 1С:УНФ, пока пустое."""

    __tablename__ = "items"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind_id: Mapped[int] = mapped_column(ForeignKey("item_kinds.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    code_1c: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Тип изделия внутри вида (ГП → «Щитовая дверь»…): задаёт набор свойств
    # позиции. NULL — тип не назначен (плёнка, п/ф пока без типов).
    type_id: Mapped[int | None] = mapped_column(ForeignKey("item_types.id"), nullable=True, index=True)
    # Группа (папка) номенклатуры — для навигации, как группы в 1С; NULL —
    # вне групп. На учёт и правила не влияет.
    group_id: Mapped[int | None] = mapped_column(ForeignKey("item_groups.id"), nullable=True, index=True)
    # Модель и варианты (как номенклатура и характеристики в 1С): модель —
    # серия («Щитовая дверь В-9»), вариант — сочетание размера, цвета… со
    # своей техкартой по правилам типа. is_model — это сама модель (правила
    # к ней не применяются, в заказы не берётся); model_id — у варианта.
    # Своя единица позиции (у материалов: клей — кг, кромка — м.п., стекло —
    # м²…); пусто — единица вида.
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_model: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    model_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"), nullable=True, index=True)
    # Если декор ПЭТ — какой идёт на деталь: "3d"; пусто — 2Д (основа).
    pet_type: Mapped[str | None] = mapped_column(String(2), nullable=True)
    # Признаки (services/item_attrs.py): пусто — как у типа / по правилу.
    direction: Mapped[str | None] = mapped_column(String(16), nullable=True)
    stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    make_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Программы фрезеровки панелей двери, заданные вручную (20.10): одна —
    # обе стороны, две — сторона 1 и 2; при запуске главнее автоподбора.
    milling_programs: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Условная единица цены позиции (05.10, models/prices.py): валюта и
    # единица, в которых заводится цена (вручную, из 1С, по УПД). Пусто —
    # рубли и единица позиции (у плёнки — м²).
    price_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    price_unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Нормативы запаса (08.10, services/normatives.py) — одинаково для
    # любого вида, в единице позиции (плёнка — м²): мин. остаток, мин.
    # партия и кратность партии. Пусто — не задано.
    min_stock: Mapped[float | None] = mapped_column(Numeric(14, 3), nullable=True)
    min_batch: Mapped[float | None] = mapped_column(Numeric(14, 3), nullable=True)
    batch_multiple: Mapped[float | None] = mapped_column(Numeric(14, 3), nullable=True)
    # Дни запаса (14.10, services/consumption.py): задаются вручную; мин.
    # остаток = средний расход за рабочий день × дни запаса.
    reserve_days: Mapped[float | None] = mapped_column(Numeric(6, 1), nullable=True)
    # Фото позиции (14.10; у плёнки — своё, material_skus.photo_path),
    # относительно UPLOAD_DIR, отдаётся статикой /api/uploads.
    photo_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Деталь в плёнке («деталь · декор», services/laminated.py): от какой
    # детали без плёнки и в каком декоре (материал + цвет плёнки).
    base_item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"), nullable=True, index=True)
    decor_material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"), nullable=True)
    decor_color_id: Mapped[int | None] = mapped_column(ForeignKey("colors.id"), nullable=True)

    kind: Mapped[ItemKind] = relationship()
    type: Mapped["ItemType | None"] = relationship()
    # Маршрут позиции (пункт 3). У детали п/ф те же строки видны и как
    # Part.stages — меняются через один из них за раз (services/routes.py).
    stages: Mapped[list["PartStage"]] = relationship(  # noqa: F821
        "PartStage", back_populates="item", order_by="PartStage.sequence_order", cascade="all, delete-orphan"
    )


class ItemComponent(Base):
    """Строка состава позиции (единая модель, пункт 3): компонент и сколько
    его на 1 шт, необязательно — на какой операции маршрута расходуется.
    source: "bom" (из BOM модели, держится синхронно), "manual", "rule"
    (по правилам типа). См. services/components.py."""

    __tablename__ = "item_components"

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    component_item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True)
    qty_per_unit: Mapped[float] = mapped_column(Numeric(12, 4))
    stage_id: Mapped[int | None] = mapped_column(ForeignKey("part_stages.id", ondelete="SET NULL"), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="manual")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("item_type_components.id", ondelete="SET NULL"), nullable=True)
    # Альтернативы: строки с одним alt_group — «или» (берётся любая по
    # порядку, можно добрать из нескольких). from_defect — только из брака
    # этой детали, отложенного в переработку (В_переработку).
    alt_group: Mapped[int | None] = mapped_column(Integer, nullable=True)
    from_defect: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class ItemType(Base):
    """Тип изделия внутри вида номенклатуры (единая модель, пункт 1) —
    «Щитовая дверь», «Царговая дверь», «Металлическая дверь» внутри ГП.
    Новый тип — строка справочника с настройками (свойства, позже —
    маршрут и правила состава), а не новая таблица и новый экран."""

    __tablename__ = "item_types"
    __table_args__ = (UniqueConstraint("kind_id", "name", name="uq_item_types_kind_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind_id: Mapped[int] = mapped_column(ForeignKey("item_kinds.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Шаблон названия позиции этого типа по её свойствам:
    # «Дверь щитовая {серия} {ширина}х{высота}» (services/expressions.py).
    name_template: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Свойство-список, которое задаёт модель («серия»): позиции типа с одним
    # вариантом этого свойства — варианты одной модели. NULL — без моделей.
    model_property_id: Mapped[int | None] = mapped_column(
        ForeignKey("item_properties.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    # Направление и стадия позиций этого типа (services/item_attrs.py).
    direction: Mapped[str | None] = mapped_column(String(16), nullable=True)
    stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Типовое изделие (03.10, вместо зашитых 600–900 × 2000): условие по
    # свойствам, при котором программа станка готовая. Не выполнено и
    # программа в строке не указана — раскладка запуска предупреждает,
    # что программу делает конструктор. Пусто — не проверять.
    standard_condition: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Шаблон импорта графика (03.10, services/import_template.py): колонки и
    # правила «текст наименования → свойство». Пусто — график этого типа не
    # импортируется.
    import_template: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    kind: Mapped[ItemKind] = relationship()
    properties: Mapped[list["ItemProperty"]] = relationship(
        back_populates="type", order_by="ItemProperty.sort_order", cascade="all, delete-orphan",
        foreign_keys="ItemProperty.type_id",
    )
    operations: Mapped[list["ItemTypeOperation"]] = relationship(
        order_by="ItemTypeOperation.sequence_order", cascade="all, delete-orphan"
    )
    component_rules: Mapped[list["ItemTypeComponent"]] = relationship(
        order_by="ItemTypeComponent.sort_order", cascade="all, delete-orphan",
        foreign_keys="ItemTypeComponent.type_id",
    )


class ItemTypeOperation(Base):
    """Операция маршрута типа изделия с условием (пункт 3): у позиции типа
    маршрут собирается из операций, чьё условие верно на её свойствах —
    «Кромка» только при серия.кромка == "abs", «Фрезеровка под замок» —
    только при замке."""

    __tablename__ = "item_type_operations"

    id: Mapped[int] = mapped_column(primary_key=True)
    type_id: Mapped[int] = mapped_column(ForeignKey("item_types.id", ondelete="CASCADE"), index=True)
    sequence_order: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(255))
    # NULL — «общий запас»: у детали последняя операция без участка, партии
    # списываются на следующую операцию с любого участка (production_orders).
    area: Mapped[str | None] = mapped_column(ForeignKey("areas.code"), nullable=True)
    condition: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Вид операции — переходит в операцию маршрута позиции (PartStage.role).
    role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Сдельная расценка операции, ₽ за штуку — формулой от свойств позиции
    # («ширина * высота / 1000000 * 45»); пусто — расценка участка.
    piece_rate_expr: Mapped[str | None] = mapped_column(String(255), nullable=True)
    area_rules: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)


class ItemTypeComponent(Base):
    """Правило состава типа изделия (пункт 3): компонент по формулам от
    свойств позиции. Название — шаблон («Каркас {ширина+10}х{высота+10}х
    {серия.толщина_каркаса}»); позиция п/ф с таким названием находится или
    заводится сама (решение 24.09: отдельная позиция на размер) — с
    размерами по формулам (мм) и маршрутом как у детали-образца.
    operation_name — на какой операции маршрута изделия расходуется."""

    __tablename__ = "item_type_components"

    id: Mapped[int] = mapped_column(primary_key=True)
    type_id: Mapped[int] = mapped_column(ForeignKey("item_types.id", ondelete="CASCADE"), index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    name_template: Mapped[str] = mapped_column(String(255))
    qty_expr: Mapped[str] = mapped_column(String(255), default="1")
    condition: Mapped[str | None] = mapped_column(String(500), nullable=True)
    width_expr: Mapped[str | None] = mapped_column(String(255), nullable=True)
    length_expr: Mapped[str | None] = mapped_column(String(255), nullable=True)
    strip_width_expr: Mapped[str | None] = mapped_column(String(255), nullable=True)
    route_part_id: Mapped[int | None] = mapped_column(ForeignKey("parts.id", ondelete="SET NULL"), nullable=True)
    operation_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Компонент со своим типом (многоуровневая номенклатура: дверь → цветная
    # панель → сырая панель): тип компонента и значения его свойств —
    # формулами от свойств родителя {код свойства компонента: формула}.
    # Тогда название, маршрут и состав компонента — по правилам его типа.
    component_type_id: Mapped[int | None] = mapped_column(ForeignKey("item_types.id", ondelete="SET NULL"), nullable=True)
    component_values: Mapped[dict] = mapped_column(JSON, default=dict)


PROPERTY_VALUE_TYPES = ("number", "text", "bool", "list")


class ItemProperty(Base):
    """Свойство (характеристика) типа изделия (единая модель, пункт 2) —
    «Ширина, мм», «Серия», «Кромка»… value_type: number / text / bool / list.

    У свойства-списка варианты могут нести свои параметры: option_fields —
    описание полей [{"code", "name", "value_type"}], значения — в
    ItemPropertyOption.params. Так серия щитовой двери хранит толщину
    каркаса/панели и кромку, и правила состава смогут на них ссылаться."""

    __tablename__ = "item_properties"
    __table_args__ = (UniqueConstraint("type_id", "code", name="uq_item_properties_type_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    type_id: Mapped[int] = mapped_column(ForeignKey("item_types.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(128))
    value_type: Mapped[str] = mapped_column(String(16))
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_required: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    option_fields: Mapped[list] = mapped_column(JSON, default=list)
    # Роль (26.10): "construction" — задаёт позицию (маршрут, состав, название);
    # "execution" — исполнение (цвет кромки, тип стекла…): позицию не плодит,
    # хранится в строке заказа, указанием мастеру на операции `operation`.
    role: Mapped[str] = mapped_column(String(16), default="construction", server_default="construction")
    operation: Mapped[str | None] = mapped_column(String(255), nullable=True)

    type: Mapped[ItemType] = relationship(back_populates="properties", foreign_keys=[type_id])
    options: Mapped[list["ItemPropertyOption"]] = relationship(
        back_populates="property", order_by="ItemPropertyOption.sort_order", cascade="all, delete-orphan"
    )


class ItemPropertyOption(Base):
    """Вариант свойства-списка («В-10» у серии) и значения его параметров."""

    __tablename__ = "item_property_options"
    __table_args__ = (UniqueConstraint("property_id", "value", name="uq_item_property_options_value"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("item_properties.id", ondelete="CASCADE"), index=True)
    value: Mapped[str] = mapped_column(String(128))
    # Подпись для показа (03.10): значение — служебное, на него завязаны
    # условия правил (кромка == "aluminum"), а людям — «алюминий».
    label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    property: Mapped[ItemProperty] = relationship(back_populates="options")


class ItemPropertyValue(Base):
    """Значение свойства у позиции номенклатуры. Заполнено одно поле — по
    типу свойства (list — option_id)."""

    __tablename__ = "item_property_values"

    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("item_properties.id", ondelete="CASCADE"), primary_key=True)
    value_number: Mapped[float | None] = mapped_column(Numeric(14, 4), nullable=True)
    value_text: Mapped[str | None] = mapped_column(String(255), nullable=True)
    value_bool: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    option_id: Mapped[int | None] = mapped_column(ForeignKey("item_property_options.id"), nullable=True)


KIND_FILM = "plenka"
KIND_PF = "pf"
KIND_PRODUCT = "izdelie"


MOVE_RECEIPT = "receipt"  # приход
MOVE_CONSUMPTION = "consumption"  # расход в производство по отчёту операции
MOVE_WRITEOFF = "writeoff"  # списание (брак, потери)
MOVE_ADJUST = "adjust"  # инвентаризация: подгонка под факт
MOVE_KINDS = (MOVE_RECEIPT, MOVE_CONSUMPTION, MOVE_WRITEOFF, MOVE_ADJUST)


class MaterialMove(Base):
    """Движение материала (вид «Материал»: МДФ, клей, кромка, пенопласт…) —
    без партий и мест: остаток — сумма движений по позиции, одним числом
    на склад (решение 28.09). Расход по отчёту операции пишется всегда, даже
    в минус: производство не встаёт, если приход не успели провести."""

    __tablename__ = "material_moves"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    qty: Mapped[float] = mapped_column(Numeric(14, 4))  # со знаком: приход +, расход −
    # Учёт по сумме (08.10, services/lot_cost.py): цена единицы, ₽, и сумма
    # со знаком. Приход — по цене позиции на дату; расход, списание и
    # инвентаризация — по средней цене остатка. Пусто — цены нет.
    price_rub: Mapped[float | None] = mapped_column(Numeric(14, 4), nullable=True)
    amount_rub: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    task_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_task_lines.id", ondelete="SET NULL"), nullable=True, index=True
    )
    doc: Mapped[str | None] = mapped_column(String(64), nullable=True)  # УПД / накладная
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


def item_unit(item: "Item") -> str:
    return item.unit or item.kind.unit


def normalize_name(name: str) -> str:
    """Та же нормализация, что у sync_part_to_task_lines: регистр, пробелы
    по краям, ё/е."""
    return name.strip().lower().replace("ё", "е")


_SIZE_IN_NAME = re.compile(r"\d+([.,]\d+)?\s*[хxХX×*]\s*\d+")


def fmt_num(v: float) -> str:
    return f"{float(v):g}"


def size_part_name(part_name: str, width_mm: float, length_m: float) -> str:
    """Название позиции на размер (решение 24.09: отдельная позиция на
    размер): «Поперечная (МежКомн) 110х404». Если размер уже в названии
    (как в 1С: «Добор телескоп 10*100*2070») — как есть."""
    name = " ".join(part_name.split())
    if _SIZE_IN_NAME.search(name):
        return name
    return f"{name} {fmt_num(width_mm)}х{fmt_num(round(float(length_m) * 1000, 1))}"


def sku_item_name(material: str, color: str, thickness_mm: float, manufacturer: str) -> str:
    return f"{material}, {color}, {float(thickness_mm):g} мм, {manufacturer}"


def strip_decor(name: str) -> str:
    """«Добор телескоп 10х100х2070 (ПЭТ Бежевый (cream silk))» → «Добор
    телескоп 10х100х2070»: у строки задания с плёнкой последняя скобка —
    декор (он и так есть в плёнке строки), деталь — без неё."""
    name = name.rstrip()
    if not name.endswith(")"):
        return name
    depth = 0
    for i in range(len(name) - 1, -1, -1):
        if name[i] == ")":
            depth += 1
        elif name[i] == "(":
            depth -= 1
            if depth == 0:
                base = name[:i].rstrip()
                return base or name
    return name


class ItemAnalog(Base):
    """Аналог позиции (14.10; у плёнки — свои sku_analogs): ручная пара «чем
    можно заменить», связь в обе стороны, хранится один раз."""

    __tablename__ = "item_analogs"
    __table_args__ = (UniqueConstraint("item_id", "analog_item_id", name="uq_item_analog_pair"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    analog_item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ItemAlias(Base):
    """Другое название позиции (14.10, для любого вида; раньше — только у
    деталей, part_aliases): текст из нарядов, графиков, счетов и прайсов 1С,
    который не совпадает с названием («Наличник телескоп 8х70х2150» ↔
    «Наличник 8х70х2150 телескоп»). Заводится вручную в карточке позиции или
    сам при ручной связке строк — дальше такой текст узнаётся везде, где
    позиция ищется по тексту. alias — нормализованный (normalize_name)."""

    __tablename__ = "item_aliases"

    id: Mapped[int] = mapped_column(primary_key=True)
    alias: Mapped[str] = mapped_column(String(255), unique=True)
    text: Mapped[str] = mapped_column(String(255))  # как написано в источнике
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)  # откуда: «вручную», «связка строк», «1С»
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def match_part_id(
    session: Session, part_name: str, width_mm: float | None, length_m: float | None, has_film: bool = False
) -> int | None:
    """Деталь по названию строки; не нашлось — позиция на этот размер под
    общим названием («Поперечная (МежКомн)» 110×404 → «… 110х404»). У строки
    с плёнкой — ещё и без декора в скобках (погонаж «… (Бьянко)»), и по
    другим названиям детали (item_aliases)."""
    from app.models.dictionaries import Part

    names = [part_name]
    if has_film:
        base = strip_decor(part_name)
        if base != part_name:
            names.append(base)
    keys: list[str] = []
    for n in names:
        keys.append(normalize_name(n))
        if width_mm is not None and length_m is not None:
            keys.append(normalize_name(size_part_name(n, width_mm, length_m)))
    keys = list(dict.fromkeys(keys))
    for key in keys:
        part_id = (
            session.query(Part.id)
            .filter(func.replace(func.lower(func.trim(Part.name)), "ё", "е") == key)
            .order_by(Part.id)
            .limit(1)
            .scalar()
        )
        if part_id is not None:
            return part_id
    alias = (
        session.query(Part.id)
        .join(ItemAlias, ItemAlias.item_id == Part.item_id)
        .filter(ItemAlias.alias.in_(keys))
        .order_by(ItemAlias.id)
        .first()
    )
    return alias[0] if alias else None


@event.listens_for(Session, "before_flush")
def _link_items_and_parts(session: Session, flush_context, instances) -> None:
    """Единая точка связей номенклатуры — ловит ЛЮБОЙ путь создания/правки
    (справочники, загрузка нарядов и планов, запуск щитовых), а не только
    ручные экраны:
      • новая позиция плёнки / деталь / модель продукции получает запись
        номенклатуры своего вида;
      • строка BOM модели и строка задания цеха получают ссылку на деталь по
        названию, если ссылки нет или название поменяли (переименование
        самой детали ссылку не рвёт — поэтому и нужна ссылка вместо текста)."""
    from app.models.dictionaries import Color, Manufacturer, Material, MaterialSku, Part, PartStage, Thickness
    from app.models.production import ProductionTaskLine, ProductModel, ProductModelPart

    kinds: dict[str, int] | None = None

    def kind_id(code: str) -> int | None:
        nonlocal kinds
        if kinds is None:
            kinds = {k.code: k.id for k in session.query(ItemKind)}
        return kinds.get(code)

    with session.no_autoflush:
        for obj in list(session.new):
            if isinstance(obj, Part) and obj.item_id is None and obj.item is None:
                kid = kind_id(KIND_PF)
                if kid:
                    obj.item = Item(kind_id=kid, name=obj.name)
            elif isinstance(obj, ProductModel) and obj.item_id is None and obj.item is None:
                kid = kind_id(KIND_PRODUCT)
                if kid:
                    obj.item = Item(kind_id=kid, name=obj.name)
            elif isinstance(obj, MaterialSku) and obj.item_id is None and obj.item is None:
                kid = kind_id(KIND_FILM)
                if kid:
                    material = obj.material or session.get(Material, obj.material_id)
                    color = obj.color or session.get(Color, obj.color_id)
                    thickness = obj.thickness or session.get(Thickness, obj.thickness_id)
                    manufacturer = obj.manufacturer or session.get(Manufacturer, obj.manufacturer_id)
                    name = sku_item_name(material.name, color.name, thickness.value_mm, manufacturer.name)
                    obj.item = Item(kind_id=kid, name=name)

        # Этап, добавленный к детали, — операция её позиции номенклатуры.
        for obj in list(session.new):
            if isinstance(obj, PartStage) and obj.item_id is None:
                part = obj.part or (session.get(Part, obj.part_id) if obj.part_id else None)
                if part is not None:
                    obj.item = part.item or session.get(Item, part.item_id)

        for obj in list(session.deleted):
            if isinstance(obj, (Part, ProductModel, MaterialSku)) and obj.item_id is not None:
                item = session.get(Item, obj.item_id)
                if item is not None:
                    session.delete(item)

        for obj in list(session.new) + list(session.dirty):
            if not isinstance(obj, (ProductModelPart, ProductionTaskLine)) or not obj.part_name:
                continue
            renamed = attributes.get_history(obj, "part_name").has_changes() and obj not in session.new
            if obj.part_id is not None and not renamed:
                continue
            has_film = isinstance(obj, ProductionTaskLine) and obj.color_id is not None
            part_id = match_part_id(session, obj.part_name, obj.width_mm, obj.length_m, has_film)
            if part_id is not None or renamed:
                obj.part_id = part_id
