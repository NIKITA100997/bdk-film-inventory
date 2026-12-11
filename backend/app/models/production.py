"""Производственные задания (пилот: окутка царговых). Три отдельных
момента выбора: BOM (ProductModelPart) фиксирует только физическую форму
детали и участок; при создании задания выбирается номенклатура плёнки
(SKU) — material_id/color_id/thickness_id появляются только на
ProductionTaskLine; распределение по конкретным линиям/дням/сотрудникам —
отдельный шаг начальника участка поверх уже созданного задания
(ProductionTaskLineAssignment)."""

from datetime import date, datetime

from sqlalchemy import event, JSON, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.db.base import Base
from app.models.items import Item  # noqa: F401 — для relationship("Item")


class ProductionLine(Base):
    __tablename__ = "production_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)  # "Поперечная-1", "Продольная-2"
    area: Mapped[str] = mapped_column(ForeignKey("areas.code"))
    is_active: Mapped[bool] = mapped_column(default=True)
    # Мощность линии, шт за смену (09.10, аудит по станкам). Мощность
    # участка — сумма активных линий с заданной мощностью (services/areas.py).
    capacity_per_shift: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)


class ProductModel(Base):
    __tablename__ = "product_models"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)  # "Дверь царговая, Прованс"
    area: Mapped[str] = mapped_column(ForeignKey("areas.code"))
    is_active: Mapped[bool] = mapped_column(default=True)
    # Раздел про калькулятор заказа — погонаж (короб/наличник/добор/плинтус
    # и т.п.) заведён в этой же таблице как обычная "модель" с одной
    # BOM-строкой, но это не дверное полотно, а сопутствующий комплект,
    # который можно добавить к дверной строке заказа. Число BOM-строк не
    # годится как признак (у щитовых дверей тоже всего одна строка), нужен
    # явный флаг; по умолчанию False, чтобы не переклассифицировать заодно
    # и щитовые двери.
    is_trim: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Раздел про единую номенклатуру — запись вида «Изделие».
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"), nullable=True, unique=True)

    item: Mapped["Item | None"] = relationship()
    parts: Mapped[list["ProductModelPart"]] = relationship(back_populates="product_model", cascade="all, delete-orphan")


class ProductModelPart(Base):
    """Строка BOM — физическая форма детали (сколько штук на изделие,
    какого размера кусок плёнки на неё) и участок, где её делают. Ни
    материал/цвет плёнки, ни конкретная линия здесь не фиксируются — это
    решается заново при создании конкретного задания (материал/цвет —
    выбором номенклатуры) и при распределении по линиям (начальник
    участка, по дням) соответственно, BOM про них не знает."""

    __tablename__ = "product_model_parts"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_model_id: Mapped[int] = mapped_column(ForeignKey("product_models.id"))
    area: Mapped[str] = mapped_column(ForeignKey("areas.code"))

    qty_per_unit: Mapped[float] = mapped_column(Numeric(10, 2))
    width_mm: Mapped[float] = mapped_column(Numeric(10, 2))
    length_m: Mapped[float] = mapped_column(Numeric(12, 3))
    strip_width_mm: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    part_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Раздел про единую номенклатуру — ссылка на деталь вместо связи по
    # тексту part_name (ставится сама по названию, см. app/models/items.py;
    # переименование детали её не рвёт). part_name остаётся для отображения.
    part_id: Mapped[int | None] = mapped_column(ForeignKey("parts.id"), nullable=True, index=True)

    product_model: Mapped[ProductModel] = relationship(back_populates="parts")


class ProductionTask(Base):
    """product_model_id/quantity — заполнены при создании из BOM модели;
    оба nullable — при ручном создании (пока не все модели описаны в BOM,
    строки задаются напрямую) модели и единой "штучности" нет, у каждой
    строки своё количество. name — ярлык ручного задания взамен имени
    модели. area — хранится прямо на задании (не только через модель),
    чтобы фильтр "начальник участка видит только своё" был единообразным
    для обоих способов создания."""

    __tablename__ = "production_tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_model_id: Mapped[int | None] = mapped_column(ForeignKey("product_models.id"), nullable=True)
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)  # "500 дверей" — пусто у ручных заданий
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)  # ярлык ручного задания
    # Номер заказа из наряда — отдельно от name (там он остаётся частью
    # человекочитаемого ярлыка "Заказ №8842 — ..."), нужен для поиска/
    # группировки заданий по одному заказу и как точка стыковки с 1С.
    external_order_ref: Mapped[int | None] = mapped_column(Integer, nullable=True)
    area: Mapped[str] = mapped_column(ForeignKey("areas.code"))
    # Задание участку из заказа на производство (единая модель, пункт 4).
    production_order_id: Mapped[int | None] = mapped_column(ForeignKey("production_orders.id"), nullable=True, index=True)
    # Задание на производство п/ф под конкретное задание цеха (окутка):
    # сделанное по нему идёт в резерв того задания (services/pf_demand.py).
    for_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Для какой ламинации (20.10): распил, фрезеровка, шлифовка панелей —
    # отдельными заданиями и ведомостями под ламинацию на Фабрике и на
    # Северном; код участка ламинации, пусто — не панель под ламинацию.
    site_snapshot: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    lam_area: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Раздел про удаление сущностей — задание с историей выдачи нельзя
    # удалить (см. delete_production_task_impl в api/production.py), но
    # можно скрыть из рабочих списков.
    is_active: Mapped[bool] = mapped_column(default=True, index=True)

    lines: Mapped[list["ProductionTaskLine"]] = relationship(back_populates="task", cascade="all, delete-orphan")
    # Раздел про этикетку с назначением после резки — чтобы получить
    # название модели без отдельного запроса (api/production.py уже делает
    # это вручную через db.get, здесь нужно то же самое из lazy-контекста
    # печати этикетки, где явного db-запроса нет).
    product_model: Mapped["ProductModel | None"] = relationship()


class ProductionTaskLine(Base):
    """Строка задания — то, что видит начальник участка, сразу с
    конкретной номенклатурой плёнки (material/color/thickness выбраны при
    создании задания, не берутся из BOM). line_id — NULL при создании:
    задание ставится начальником цеха на участок (ProductionTask.area),
    без привязки к конкретной линии/станку; линию, дни и людей распределяет
    начальник участка отдельно (см. ProductionTaskLineAssignment) — сама
    цель (quantity_pieces) не пересчитывается и не мутируется впоследствии;
    факт производства/брака — отдельный накопительный журнал (см.
    ProductionTaskLineReport), остаток считается на лету, а не хранится
    здесь."""

    __tablename__ = "production_task_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("production_tasks.id"), index=True)
    line_id: Mapped[int | None] = mapped_column(ForeignKey("production_lines.id"), nullable=True)

    # Раздел про одно задание на любой участок (этап 3 единой модели) —
    # плёнка у строки необязательна: NULL у всех трёх = строка без плёнки
    # (сборка каркаса, склейка щитов и т.п.). У такой строки length_m = 0 —
    # расход плёнки на штуку, поэтому вся плёночная арифметика (нехватка,
    # резерв, заготовки, расход рулона) сама даёт ноль.
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"), nullable=True)
    color_id: Mapped[int | None] = mapped_column(ForeignKey("colors.id"), nullable=True)
    thickness_id: Mapped[int | None] = mapped_column(ForeignKey("thicknesses.id"), nullable=True)

    quantity_pieces: Mapped[float] = mapped_column(Numeric(12, 2))
    # Раздел про размер детали — ширина/длина куска плёнки НА ОДНУ деталь
    # (не на всю строку); склад видит их на "Выдаче участку", чтобы знать,
    # какого размера штрипс резать/выдавать под эту строку задания.
    width_mm: Mapped[float] = mapped_column(Numeric(10, 2))
    length_m: Mapped[float] = mapped_column(Numeric(12, 3))
    strip_width_mm: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    # Название детали (раздел про распределение по линиям) — "Стоевая",
    # "Поперечная" и т.п., чтобы строки задания различались не только по
    # цифрам размера; переносится из ProductModelPart.part_name при
    # создании из BOM, необязательно при ручном вводе.
    part_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Раздел про единую номенклатуру — ссылка на деталь вместо связи по
    # тексту part_name (ставится сама по названию, см. app/models/items.py;
    # переименование детали её не рвёт). part_name остаётся для отображения.
    part_id: Mapped[int | None] = mapped_column(ForeignKey("parts.id"), nullable=True, index=True)
    # Операция техкарты (этап детали), которую выполняет строка — отчёт по
    # строке без плёнки двигает партии этой детали по её маршруту.
    part_stage_id: Mapped[int | None] = mapped_column(ForeignKey("part_stages.id"), nullable=True)
    # Состав на момент запуска. NULL — строка без зафиксированной техкарты.
    route_snapshot: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    film_policy_snapshot: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    component_snapshot: Mapped[list[dict] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Строка заказа на производство, из которой родилась строка задания.
    order_line_id: Mapped[int | None] = mapped_column(ForeignKey("production_order_lines.id"), nullable=True, index=True)

    # Раздел про закрытие строки задания по выдаче — та же механика, что
    # ProductionTask.is_active выше, но на уровень строки: ручной флаг
    # "по этой строке выдача закрыта, больше ничего не ожидается", а не
    # производная от shortfall_length_m/remaining_pieces/отчётов (те
    # реальные цифры не трогаем — оставляем как исторический факт, даже
    # неполный/недостоверный). Скрывает строку из операционных списков
    # (Issue.tsx), не из административных (TasksTab.tsx показывает её
    # всегда, с пометкой).
    is_closed: Mapped[bool] = mapped_column(default=False, server_default="false")

    # Раздел про явное завершение работы по строке в ПРОИЗВОДСТВЕ —
    # независимый от is_closed ручной флаг (та же механика, отдельная
    # ось): is_closed — про выдачу/остаток рулона, этот — про то, что
    # строку больше не предлагают для новых отчётов о производстве
    # (TasksTab.tsx/MasterQuickReportPanel.tsx). Не зависит от
    # remaining_pieces — рост quantity_pieces (план пересмотрели в
    # бо́льшую сторону) НЕ переоткрывает автоматически, только вручную.
    production_closed: Mapped[bool] = mapped_column(default=False, server_default="false")
    # «из неликвида» (23.10): под строку подбираются только рулоны с пометкой неликвид
    use_illiquid: Mapped[bool] = mapped_column(default=False, server_default="false")

    # Ручная правка при запуске (02.10): программа станка (фрезеровка),
    # указание мастеру и что поменяли против расчёта — «Кол-во 2 → 4 · Иванов».
    program: Mapped[str | None] = mapped_column(String(128), nullable=True)
    instruction: Mapped[str | None] = mapped_column(String(255), nullable=True)
    manual_changes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Маршрут при запуске начинается со следующей операции после готовой заготовки.
    starts_part_after_blank: Mapped[bool] = mapped_column(default=False, server_default="false")

    task: Mapped[ProductionTask] = relationship(back_populates="lines")
    reports: Mapped[list["ProductionTaskLineReport"]] = relationship(
        back_populates="task_line", cascade="all, delete-orphan"
    )
    assignments: Mapped[list["ProductionTaskLineAssignment"]] = relationship(
        back_populates="task_line", cascade="all, delete-orphan"
    )
    sources: Mapped[list["ProductionTaskLineSource"]] = relationship(
        back_populates="task_line", cascade="all, delete-orphan"
    )


@event.listens_for(ProductionTask, "before_insert")
def snapshot_task_sites(_mapper, connection, task: ProductionTask) -> None:
    from app.services.route_snapshot import capture_task_sites

    capture_task_sites(connection, task)


@event.listens_for(ProductionTaskLine, "before_insert")
def snapshot_task_line_film_policy(_mapper, connection, line: ProductionTaskLine) -> None:
    from app.services.route_snapshot import capture_line_route

    capture_line_route(connection, line)
    if line.film_policy_snapshot is None:
        from app.services.film_report_policy import load_line_film_policy

        line.film_policy_snapshot = load_line_film_policy(connection, line)


class ProductionTaskLineSource(Base):
    """Позиция заказа и её доля в агрегированной строке задания участка."""

    __tablename__ = "production_task_line_sources"
    __table_args__ = (UniqueConstraint("task_line_id", "order_line_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    task_line_id: Mapped[int] = mapped_column(
        ForeignKey("production_task_lines.id", ondelete="CASCADE"), index=True
    )
    order_line_id: Mapped[int] = mapped_column(
        ForeignKey("production_order_lines.id"), index=True
    )
    quantity_pieces: Mapped[float] = mapped_column(Numeric(12, 2))

    task_line: Mapped[ProductionTaskLine] = relationship(back_populates="sources")
    order_line: Mapped["ProductionOrderLine"] = relationship()


class ProductionTaskLineReport(Base):
    """Отчёт о факте производства по строке задания (раздел про брак в
    производстве) — брак обнаруживается уже в процессе окутки, на уровне
    готовых деталей, не привязан к конкретному рулону. Накопительный
    журнал, а не мутация ProductionTaskLine.quantity_pieces (тот же приём,
    что MaterialEvent для остатков) — переживает несколько отчётов по
    одной строке (например, за разные смены), не теряет историю кто и
    когда отчитался. Остаток = quantity_pieces - Σ good_pieces (см.
    api/production.py — агрегируется на лету, не хранится)."""

    __tablename__ = "production_task_line_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_line_id: Mapped[int] = mapped_column(ForeignKey("production_task_lines.id"), index=True)
    # Привязка к конкретной записи распределения (раздел про брак по дням)
    # — с этой доработки отчёт всегда за конкретный день/линию/смену, не
    # размазан по всей строке задания. Nullable — отчёты, заведённые до
    # этой доработки, остаются без привязки, задним числом не проставляем.
    # ondelete=SET NULL — удаление задания каскадно удаляет и его
    # assignments (см. ProductionTaskLine.assignments ниже); без этого
    # удаление задания с уже отчитанным браком падало нарушением внешнего
    # ключа вместо каскада.
    assignment_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_task_line_assignments.id", ondelete="SET NULL"), nullable=True
    )
    # Из какого конкретного рулона резали (раздел про цифровой аналог
    # бумажной "Ежедневки" — «№ штрипса») — nullable, обязательность по
    # участку проверяется в api/production.py (пилот: только окутка
    # царговых), а не на уровне модели. ondelete=SET NULL — тот же приём,
    # что assignment_id выше: списание/возврат рулона не должно уносить
    # за собой уже поданный отчёт.
    material_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("material_units.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Какая партия п/ф укутывалась (раздел про физический учёт деталей,
    # пилот: окутка царговых) — good_pieces из этого отчёта переводит
    # ровно столько же штук партии на следующий этап (services/
    # part_units.py::advance_part_unit), defect_pieces — списывает их же
    # (write_off_part_unit). Nullable — как material_unit_id выше, участок
    # без настроенных этапов у детали продолжает работать без партии.
    part_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("part_units.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Линия участка (06.10, «Ежедневка» по линиям): из распределения по дням
    # или выбранная мастером в отчёте; NULL — участок без линий / не выбрана.
    line_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_lines.id", ondelete="SET NULL"), nullable=True, index=True
    )

    good_pieces: Mapped[float] = mapped_column(Numeric(12, 2))
    defect_pieces: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    defect_reason: Mapped[str | None] = mapped_column(ForeignKey("write_off_reasons.code"), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Фактический расход плёнки, м (06.10, прессы: мастер вводит штуки и
    # метры). Пусто — расход по норме: длина детали × (годные + брак).
    film_used_m: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    # Себестоимость отчёта, ₽ (08.10, services/lot_cost.py): плёнка + материалы
    # + комплектующие п/ф + работа (сдельно); cost_parts — разбивка и чего
    # не хватило для расчёта. Пусто — не считалась (старые отчёты).
    cost_rub: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    cost_parts: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Раздел про окутку в 2 захода — засчитывается ли good_pieces/
    # defect_pieces этого отчёта в остаток СТРОКИ ЗАДАНИЯ участка
    # (produced_good_pieces/remaining_pieces, api/production.py::
    # line_report_totals). False проставляется только когда
    # part_unit_id указан, good_pieces > 0 и advance_part_unit довёл
    # партию до ПРОМЕЖУТОЧНОГО этапа (деталь физически ещё не готова) —
    # во всех остальных случаях (нет part_unit_id, брак, либо партия
    # дошла до последнего этапа) остаётся True, как раньше. Расход
    # рулона (_unit_consumed_length_m) и проверка "есть ли отчёт" при
    # возврате (return_unit) на это поле не смотрят — расход плёнки
    # фиксируется независимо от готовности детали.
    counts_toward_line: Mapped[bool] = mapped_column(default=True, server_default="true")
    # Вид служебной записи (03.10, раньше узнавали по тексту примечания):
    #   close     — строку закрыли «сделано полностью» без отчёта;
    #   recon     — расход рулона досчитан при возврате;
    #   remainder — доп. рулон / остаток указан вручную (штуки синтетические).
    # NULL — обычный отчёт мастера.
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)

    reported_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)

    task_line: Mapped[ProductionTaskLine] = relationship(back_populates="reports")


REPORT_CLOSE = "close"
AUTO_CLOSE_PREVIOUS_NOTE = "Автозакрытие при отметке последующего этапа"
REPORT_RECON = "recon"
REPORT_REMAINDER = "remainder"


class ProductionTaskLineAssignment(Base):
    """Распределение строки задания по линиям/дням (раздел про
    распределение по линиям) — отдельный шаг начальника участка поверх уже
    поставленного задания: когда, на какой линии, какими силами и сколько
    штук берётся в работу. Накопительный список, как и отчёты о браке —
    несколько записей на одну строку задания (разные дни/линии), сумма
    quantity_pieces по ним — это "уже распределено" (см. api/production.py,
    агрегируется на лету)."""

    __tablename__ = "production_task_line_assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_line_id: Mapped[int] = mapped_column(ForeignKey("production_task_lines.id"), index=True)
    line_id: Mapped[int] = mapped_column(ForeignKey("production_lines.id"))

    date: Mapped[date] = mapped_column(Date, index=True)
    # Свободный текст, не FK на users — цеховые рабочие на линии обычно без
    # логина в систему (см. обсуждение раздела про распределение).
    employee_names: Mapped[str] = mapped_column(String(255))
    quantity_pieces: Mapped[float] = mapped_column(Numeric(12, 2))

    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    task_line: Mapped[ProductionTaskLine] = relationship(back_populates="assignments")


class PlanSlot(Base):
    """План производства (29.09): сколько штук строки задания делать в какой
    день. Расчёт сроков заказа ставит по слоту на строку (auto=True) назад
    от отгрузки; планировщик переносит и делит их по дням (auto=False —
    ручная правка, пересчёт её не трогает)."""

    __tablename__ = "production_plan_slots"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_line_id: Mapped[int] = mapped_column(
        ForeignKey("production_task_lines.id", ondelete="CASCADE"), index=True
    )
    date: Mapped[date] = mapped_column(Date, index=True)
    quantity: Mapped[float] = mapped_column(Numeric(12, 2))
    auto: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class DefectReplacement(Base):
    __tablename__ = "defect_replacements"
    __table_args__ = (UniqueConstraint("report_id", "order_line_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("production_task_line_reports.id"))
    order_line_id: Mapped[int] = mapped_column(ForeignKey("production_order_lines.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    final_line_id: Mapped[int] = mapped_column(ForeignKey("production_task_lines.id"), unique=True)


class DefectReplacementStep(Base):
    __tablename__ = "defect_replacement_steps"

    line_id: Mapped[int] = mapped_column(ForeignKey("production_task_lines.id"), primary_key=True)
    replacement_id: Mapped[int] = mapped_column(ForeignKey("defect_replacements.id", ondelete="CASCADE"), index=True)
    previous_line_id: Mapped[int | None] = mapped_column(ForeignKey("production_task_lines.id"))


class DefectReplacementHold(Base):
    __tablename__ = "defect_replacement_holds"

    replacement_id: Mapped[int] = mapped_column(ForeignKey("defect_replacements.id", ondelete="CASCADE"), primary_key=True)
    line_id: Mapped[int] = mapped_column(ForeignKey("production_task_lines.id"), primary_key=True, index=True)
    quantity: Mapped[int] = mapped_column(Integer)
