from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ProductionLineCreate(BaseModel):
    name: str
    area: str


class ProductionLineUpdate(BaseModel):
    name: str | None = None
    area: str | None = None
    is_active: bool | None = None
    # 0 — сбросить
    capacity_per_shift: float | None = Field(default=None, ge=0)


class ProductionLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    area: str
    is_active: bool
    capacity_per_shift: float | None = None


class ProductModelCreate(BaseModel):
    name: str
    area: str
    is_trim: bool = False


class ProductModelUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None
    is_trim: bool | None = None


class ProductModelPartCreate(BaseModel):
    area: str
    qty_per_unit: float = Field(gt=0, le=100000)
    width_mm: float = Field(gt=0, le=5000)
    length_m: float = Field(gt=0, le=50000)
    strip_width_mm: float | None = None
    part_name: str | None = None


class ProductModelPartOut(BaseModel):
    id: int
    area: str
    qty_per_unit: float
    width_mm: float
    length_m: float
    strip_width_mm: float | None = None
    part_name: str | None


class ProductModelOut(BaseModel):
    id: int
    name: str
    area: str
    is_active: bool
    is_trim: bool
    parts: list[ProductModelPartOut] = []


class ProductionTaskLineManualCreate(BaseModel):
    line_id: int | None = None
    material: str
    color: str
    thickness: float
    quantity_pieces: float = Field(gt=0, le=100000)
    width_mm: float = Field(gt=0, le=5000)
    length_m: float = Field(gt=0, le=50000)
    strip_width_mm: float | None = None
    part_name: str | None = None


class SkuCandidateOut(BaseModel):
    sku_id: int
    label: str


class NaryadParsedLineOut(BaseModel):
    part_name: str
    width_mm: float
    length_m: float
    quantity_pieces: float
    # Раздел про короб МДФ (наряд-заказ, погонаж) — ширина полосы ПВХ
    # зависит от двух чисел профиля (ширина+глубина), которые есть только
    # в тексте названия при разборе; для остальных типов деталей — берётся
    # из найденного совпадения в справочнике (см. suggested_part_id), а
    # если совпадения нет — None, ширина плёнки досчитывается стандартно
    # при создании строки задания (calc_default_strip_width).
    strip_width_mm: float | None = None
    # Раздел про соответствие деталям (services.naryad_import.enrich_naryad_lines)
    # — id найденной в справочнике детали при уверенном совпадении по
    # категории+размерам; None, если совпадения не нашлось.
    suggested_part_id: int | None = None
    # Раздел про доборный погонаж со своим цветом на строку — та же
    # построчная подсказка материала, что и у плана заготовок
    # (BlankPlanParsedLineOut ниже), только источник цвета другой (скобки
    # в названии, а не отдельная колонка); None у РАСКЛАДКИ.
    color_raw: str | None = None
    suggested_sku_id: int | None = None
    material: str | None = None
    thickness: float | None = None
    sku_candidates: list[SkuCandidateOut] = []
    # Раздел про закрепление плёнки за деталью — True, если material/
    # suggested_sku_id пришли от Part.default_material_sku_id, а не от
    # подбора по тексту цвета/скобок.
    material_locked: bool = False
    # ПЭТ 2Д/3Д выбран по признаку детали — текст цвета был неоднозначен.
    pet_auto: bool = False
    # Раздел про проверку остатка при загрузке задания — суммарный остаток
    # (м², любой производитель) по материалу+цвету+толщине подобранной
    # позиции; None — материал не подобрался вовсе.
    stock_area_m2: float | None = None
    # 15.10: строка не распознана (нет размеров, нет соответствия) — красная,
    # пользователь выбирает позицию; suggested_item_id — найдена по синониму.
    unrecognized: bool = False
    suggested_item_id: int | None = None


class NaryadResolveIn(BaseModel):
    """Сопоставить строку файла с позицией номенклатуры (15.10)."""

    part_name: str = Field(min_length=1, max_length=255)
    quantity_pieces: float = Field(gt=0)
    item_id: int
    remember: bool = True  # запомнить соответствие синонимом позиции


class NaryadParseResultOut(BaseModel):
    """Раздел про загрузку наряд-заказа — только форма деталей, без
    плёнки: материал/цвет/толщину и участок пользователь выбирает
    отдельно на фронтенде, тем же полем, что и для строк из BOM
    (ProductionTaskLineManualCreate.material/color/thickness)."""

    suggested_name: str
    lines: list[NaryadParsedLineOut]
    # Тот же номер, что уже вклеен в suggested_name текстом — отдельным
    # полем, чтобы форма создания задания могла предзаполнить структурное
    # поле, а не только текстовый ярлык.
    order_number: int | None = None


class BlankPlanParsedLineOut(BaseModel):
    """Раздел про импорт плана заготовок (Excel) — в отличие от
    NaryadParsedLineOut, здесь цвет свой у каждой строки (не общий на всё
    задание), поэтому подбор материала/детали делается построчно ещё на
    сервере (services.blank_plan_import.enrich_blank_plan_blocks) — если
    получилось однозначно, поля уже заполнены подсказкой, которую можно
    поправить на фронтенде; если нет — пустые, и фронтенд не даст создать
    задание, пока оператор не заполнит их вручную. sku_candidates — раздел
    обратной связи: несколько похожих по сочетанию материал+цвет позиций,
    когда однозначно подобрать не вышло, чтобы оператор выбрал одним
    кликом, а не искал заново с нуля."""

    part_name: str
    suggested_part_id: int | None = None
    width_mm: float | None = None
    length_m: float | None = None
    strip_width_mm: float | None = None
    color_raw: str
    suggested_sku_id: int | None = None
    material: str | None = None
    thickness: float | None = None
    quantity_pieces: float
    sku_candidates: list[SkuCandidateOut] = []
    # Раздел про закрепление плёнки за деталью — см. одноимённое поле у
    # NaryadParsedLineOut выше.
    material_locked: bool = False
    pet_auto: bool = False
    # Раздел про проверку остатка при загрузке задания — см. одноимённое
    # поле у NaryadParsedLineOut выше.
    stock_area_m2: float | None = None


class BlankPlanBlockOut(BaseModel):
    sheet_name: str
    suggested_name: str
    lines: list[BlankPlanParsedLineOut]


class BlankPlanParseResultOut(BaseModel):
    blocks: list[BlankPlanBlockOut]


class ProductionTaskManualCreate(BaseModel):
    name: str
    area: str
    product_model_id: int | None = None
    quantity: int | None = None
    external_order_ref: int | None = None
    # Заказ на производство, в который добавить задание; пусто — новый заказ.
    production_order_id: int | None = None
    # Срок нового заказа (к какому дню сделать) — обязателен без production_order_id.
    ship_date: date | None = None
    lines: list[ProductionTaskLineManualCreate] = Field(min_length=1)


class ProductionTaskLineReportCreate(BaseModel):
    # Раздел про брак по дням — отчёт обычно за конкретную запись
    # распределения (день/линия/сотрудники), не за строку задания целиком.
    # Раздел про отключение распределения по дням — для участка с
    # Area.requires_daily_plan=False допускается None (эндпоинт это
    # проверяет сам, см. create_task_line_report); для обычного участка
    # по-прежнему обязателен.
    assignment_id: int | None = None
    # Линия участка, на которой сделано (06.10, «Ежедневка» по линиям) —
    # мастер выбирает свою один раз; при распределении по дням берётся оттуда.
    line_id: int | None = None
    # Раздел про цифровой аналог "Ежедневки" (пилот: окутка царговых) —
    # из какого рулона резали; эндпоинт требует его для участков, где
    # включён этот учёт, для остальных остаётся необязательным.
    material_unit_id: int | None = None
    # Раздел про физический учёт деталей (пилот: окутка царговых) — какая
    # партия п/ф укутывалась; необязательно даже для этого участка (не у
    # каждой детали ещё настроены этапы, см. create_task_line_report).
    part_unit_id: int | None = None
    good_pieces: float = Field(ge=0, le=100000)
    defect_pieces: float = Field(ge=0, le=100000)
    defect_reason: str | None = None
    # Раздел про переработку брака — по умолчанию списывается насовсем
    # ("spisat"), как раньше; "pererabotka" резервирует брак (статус
    # В_переработку) вместо необратимого списания, забрать в готовую
    # деталь можно позже действием "Переработать в деталь"
    # (POST /part-units/recycle). Значимо только при FIFO-пути
    # (has_part_unit_stock — см. create_task_line_report), для детали без
    # физического учёта резерва нет смысла — там как обычно списывается.
    # "snyat" — плёнку сняли: деталь остаётся на окутке с пометкой «Ламис»
    # (переклеить только декором этой коллекции), тоже только при FIFO-пути.
    defect_disposition: str = "spisat"
    note: str | None = None
    # Раздел про доп. рулон на ту же строку (двусторонние детали — один и
    # тот же комплект деталей физически расходует НЕСКОЛЬКО рулонов
    # одновременно, не разные штуки на каждый). У такого отчёта
    # good_pieces — не реальный факт производства, а синтетическая
    # величина, подобранная под указанный вручную остаток именно ЭТОГО
    # рулона (см. MasterQuickReportPanel.tsx/ReportModal.tsx) — засчитывать
    # её в план строки ЕЩЁ РАЗ было бы задвоением (основной отчёт уже
    # засчитал эти же детали). По умолчанию True — как раньше для всех
    # обычных отчётов; сервер игнорирует это поле на пути с part_unit/FIFO
    # (там своя, автоматическая логика по этапам, см. create_task_line_report).
    counts_toward_line: bool = True
    # Вид записи: "remainder" — доп. рулон / остаток указан вручную (штуки
    # подобраны под остаток рулона). Остальные виды ставит сервер.
    kind: Literal["remainder"] | None = None
    # Доп. рулон израсходован в ноль (09.10): при нескольких штрипсах на
    # строку остаток обычно на одном, остальные уходят в ноль — такой
    # штрипс закрывается сразу («израсходован»), возврата на склад не ждёт.
    used_up: bool = False
    # Фактический расход плёнки, м (прессы). Пусто — по норме.
    film_used_m: float | None = Field(default=None, ge=0)
    # Подтверждено человеком (19.10): сверх плана больше чем на 10 % или
    # повтор того же отчёта за 2 минуты — сервер без этого флага переспросит.
    confirmed: bool = False
    # Автоматически дозакрыть предыдущие незакрытые этапы по той же строке заказа.
    close_previous_stages: bool = False


class ProductionTaskLineReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    assignment_id: int | None
    material_unit_id: int | None
    part_unit_id: int | None
    good_pieces: float
    defect_pieces: float
    defect_reason: str | None
    note: str | None
    reported_by: int
    reported_at: datetime
    # Раздел про окутку в 2 захода — False означает "промежуточный этап,
    # деталь физически ещё не готова" (см. модель ProductionTaskLineReport).
    counts_toward_line: bool = True
    kind: str | None = None
    film_used_m: float | None = None


class ProductionTaskLineAssignmentCreate(BaseModel):
    line_id: int
    date: date
    employee_names: str = Field(min_length=1)
    quantity_pieces: float = Field(gt=0)


class ProductionTaskLineAssignmentOut(BaseModel):
    id: int
    line_id: int
    line_name: str
    date: date
    employee_names: str
    quantity_pieces: float
    created_by: int
    created_at: datetime
    # Агрегаты по ProductionTaskLineReport, отфильтрованным по этой
    # конкретной записи распределения (раздел про брак по дням) — именно
    # это позволяет видеть факт/брак за конкретный день, а не за всю
    # строку задания.
    produced_good_pieces: float = 0.0
    defect_pieces: float = 0.0
    # Раздел про цифровой аналог "Ежедневки" — рулон, из которого резали
    # в рамках этой записи распределения (день/линия), и его метраж на
    # момент выдачи/сейчас. None — если по этой записи ещё не отчитались
    # ни разу с указанием рулона (участок либо не пилотирует эту фичу,
    # либо отчёт ещё не подан).
    material_unit_id: int | None = None
    issued_length_m: float | None = None
    remaining_length_m: float | None = None


class ProductionTaskLineSpecUpdate(BaseModel):
    """Правка размера/материала уже созданной строки задания (пока идёт
    тестирование размеров и не всегда хватает нужной номенклатуры) —
    width_mm/length_m нельзя очистить (не nullable на модели),
    strip_width_mm можно вернуть в null — обратно на "авто" по
    calc_default_strip_width, поэтому у него отдельная семантика "передано
    ли поле вообще" через model_fields_set в самом эндпоинте. sku_id —
    смена материала/цвета/толщины разом на существующую позицию
    номенклатуры (эндпоинт сам берёт material_id/color_id/thickness_id из
    неё) — та же идея, что override_material на резке/выдаче
    (units.py::_validate_matches_task_line), только явно, из самого
    задания, без похода в другой экран."""

    width_mm: float | None = Field(default=None, gt=0)
    length_m: float | None = Field(default=None, gt=0)
    strip_width_mm: float | None = Field(default=None, gt=0)
    sku_id: int | None = None


class ProductionTaskLineIssuedUnitOut(BaseModel):
    """Единица (рулон/штрипс) под эту строку задания — раздел про единый
    процесс возврата: отсюда кнопка «Вернуть на склад» прямо в задании,
    без похода в «Остатки» на поиск конкретной единицы.

    status (раздел про разбор задания единой таблицей) различает три
    реальных состояния одного и того же куска: "Выдан_участку" — физически
    у участка; "В_перемещении" — уже решено выдать, но едет через хаб на
    другой склад (домашний склад участка — например, "Фабрика"); "На_
    хранении" — хаб уже принял, кусок лежит на складе назначения, но ещё
    не довыдан участку локально там (production_task_line_id остаётся,
    хотя формально это снова просто остаток на складе)."""

    id: int
    width_mm: float
    length_m: float
    material_sku_id: int
    parent_id: int | None
    is_strip: bool
    status: str
    # Раздел про цифровой аналог "Ежедневки" без распределения по дням —
    # сколько метров этого конкретного рулона совокупно осталось (length_m
    # выше — это выданное, неизменное с момента выдачи количество; здесь —
    # за вычетом всех отчётов, что уже ссылались на этот рулон).
    remaining_length_m: float
    # Раздел про автоматический уход строки из очереди "Выдачи" —
    # различает реальный возврат (return_unit явно очищает area) от
    # "На_хранении, но ждёт довыдачи участку" после приёмки на хабе
    # (receive_transfer_line area не трогает) — обе ситуации иначе
    # неотличимы по одному только status.
    area: str | None


class BorrowableUnitOut(ProductionTaskLineIssuedUnitOut):
    """Раздел про общий штрипс на детали одного задания — рулон, выданный
    ДРУГОЙ строке того же задания, но с такой же шириной штрипса и той же
    плёнкой: мастер может списать его в отчёте по ЭТОЙ строке, если
    метража хватает, не возвращая на склад и не перевыдавая. Считается на
    лету из текущих MaterialUnit (миграции нет — работает и с рулонами,
    выданными до этой доработки). from_line_id/from_part_name — чтобы
    пикер подписал, с какой детали рулон."""

    from_line_id: int | None
    from_part_name: str | None


class ProductionTaskLineOut(BaseModel):
    route_version: str | None = None
    film_report_mode: str | None = None
    id: int
    line_id: int | None
    line_name: str
    # None у строки без плёнки (этап 3 — задание на любой участок).
    material: str | None
    color: str | None
    thickness: float | None
    part_thickness: float | None = None
    material_id: int | None = None
    color_id: int | None = None
    thickness_id: int | None = None
    quantity_pieces: float
    width_mm: float
    length_m: float
    strip_width_mm: float | None = None
    part_name: str | None
    # Характеристики изделия строки (серия, размер, цвет, кромка…) — у строк
    # по строке заказа без детали п/ф; у п/ф пусто (название и так короткое).
    item_chars: list[dict] = []
    # Группа строки на участке (08.10, services/line_groups.py): строки с
    # одинаковыми признаками позиции, которые задал участок. Пусто — участок
    # не группирует.
    group_key: str | None = None
    group_label: str | None = None
    # Счёт / номер счёта заказа (1084-ЛД, 1090 и т.д.)
    invoice_no: str | None = None
    source_invoices: list[str] = []
    # Деталь п/ф строки (None у изделия — двери и т.п.): отличает задание на
    # п/ф от задания на изделия, у которых тоже есть операции техкарты.
    part_id: int | None = None
    # Ручная правка при запуске: программа станка, указание мастеру, что поменяли.
    program: str | None = None
    instruction: str | None = None
    manual_changes: list[str] = []
    # Операция техкарты строки без плёнки (название этапа детали), иначе None.
    operation_name: str | None = None
    # Раздел про закрытие строки задания по выдаче — ручной флаг "выдача
    # закрыта", не производная величина (см. models/production.py).
    is_closed: bool = False
    # Раздел про явное завершение работы по строке в ПРОИЗВОДСТВЕ —
    # независимый от is_closed ручной флаг: строку можно закрыть по
    # выдаче, а по производству она ещё продолжается, и наоборот. Не
    # зависит от remaining_pieces — рост quantity_pieces (план
    # пересмотрели) не переоткрывает автоматически.
    production_closed: bool = False
    # «из неликвида» (23.10): под строку берутся только рулоны с пометкой неликвид
    use_illiquid: bool = False
    # Агрегаты по ProductionTaskLineReport (раздел про брак в
    # производстве) — quantity_pieces сама не мутируется, остаток считается
    # на лету из накопительного журнала отчётов.
    produced_good_pieces: float
    defect_pieces: float
    remaining_pieces: float
    remaining_length_m: float
    # Раздел про очередь «потребности» на выдаче участку — сколько ещё
    # реально нужно довыдать плёнки (по нехватке выданного, не по голому
    # остатку штук); 0, если выдано достаточно, даже когда remaining_pieces
    # ещё не обнулился (производство просто не отчиталось).
    shortfall_length_m: float
    # Агрегаты по ProductionTaskLineAssignment (раздел про распределение по
    # линиям) — сколько из quantity_pieces уже расписано по линиям/дням.
    assigned_pieces: float
    unassigned_pieces: float
    assignments: list[ProductionTaskLineAssignmentOut] = []
    # Раздел про план/факт по расходу плёнки — сколько метров плёнки
    # положено по количеству деталей (quantity_pieces × length_m), план
    # не мутируется, задаётся один раз при создании строки задания.
    planned_length_m: float = 0.0
    # Раздел "Выдано по заданиям" на экране "Выдача участку" — сколько
    # метров плёнки реально выдано складом под эту строку (журнал
    # Выдача_участку), независимо от того, что с этим потом стало. Это же
    # число — «факт» в плане/факте: warehouse-driven, не зависит от того,
    # отчитался ли цех о производстве бумажно (на практике не используется).
    issued_length_m: float = 0.0
    # Раздел про единый процесс возврата — какие конкретно единицы сейчас
    # выданы под эту строку и могут быть возвращены прямо отсюда (обычно
    # 0 или 1, но не мутируется в записи — участок мог получать довыдачи).
    issued_units: list[ProductionTaskLineIssuedUnitOut] = []
    # Раздел про общий штрипс на детали одного задания — рулоны, выданные
    # ДРУГИМ строкам того же задания с такой же шириной штрипса и той же
    # плёнкой; мастер может списать их в отчёте по этой строке (если
    # метража хватает), не возвращая на склад. Пусто, если ширина
    # уникальна в задании или соседям ничего не выдано.
    borrowable_units: list[BorrowableUnitOut] = []
    # Предупреждения о плёнке (services/film_check.py): ПЭТ 2Д/3Д, «Ламис».
    film_warnings: list[str] = []
    film_deficit_m: float = 0.0
    area_strip_stock_m: float = 0.0
    area_strip_count: int = 0


class ProductionTaskOut(BaseModel):
    id: int
    product_model_id: int | None
    product_model_name: str | None
    name: str | None
    area: str
    quantity: int | None
    external_order_ref: int | None
    created_by: int
    created_at: datetime
    is_active: bool
    lines: list[ProductionTaskLineOut]
    # Задание п/ф под другое задание цеха (services/pf_demand.py).
    for_task_id: int | None = None
    # Заказ на производство, в который входит задание.
    production_order_id: int | None = None
    production_order_name: str | None = None
    production_order_ship_date: date | None = None
    # Раздел про план/факт по расходу плёнки — сумма planned_length_m/
    # issued_length_m по всем строкам задания, чтобы видеть прогресс по
    # заданию в целом, не только по каждой строке отдельно.
    planned_length_m: float = 0.0
    issued_length_m: float = 0.0
    # Раздел про сводку по заданию (штрипсы + % брака) — сумма
    # produced_good_pieces/defect_pieces по всем строкам задания.
    produced_good_pieces: float = 0.0
    defect_pieces: float = 0.0
    lam_area: str | None = None
    site_id: int | None = None
    site_name: str | None = None


class TaskCardOrderOut(BaseModel):
    id: int
    name: str
    status: str
    ship_date: date | None = None


class TaskCardReportOut(BaseModel):
    id: int
    reported_at: datetime
    user_name: str | None
    part_name: str | None
    operation_name: str | None
    good_pieces: float
    defect_pieces: float
    defect_reason_name: str | None
    material_unit_id: int | None
    note: str | None


class TaskCardOut(BaseModel):
    """Карточка задания участка: заказ, связанные задания (окутка ↔ её п/ф)
    и история отчётов — одним запросом."""

    order: TaskCardOrderOut | None
    # Задание, под которое делается это (для п/ф), и задания п/ф под это.
    for_task: ProductionTaskOut | None
    pf_tasks: list[ProductionTaskOut]
    replacement_origin_task_id: int | None = None
    replacement_task_ids: list[int] = Field(default_factory=list)
    reports: list[TaskCardReportOut]


class BlankDemandLineOut(BaseModel):
    """Раздел про «Заготовки» — сколько плёнки этой позиции и ширины ещё
    нужно по ВСЕМ активным заданиям (не только уже распределённым по
    дням/линиям, в отличие от очереди «Выдача участку») в сравнении с тем,
    сколько уже нарезано и лежит на складе никому не назначенным
    (production_task_line_id IS NULL)."""

    material: str
    color: str
    thickness: float
    width_mm: float
    needed_length_m: float
    on_hand_length_m: float
    deficit_length_m: float


class OperationLineCreate(BaseModel):
    """Строка задания без плёнки (этап 3 — задание на любой участок):
    операция техкарты (этап детали на этом участке) — отчёт двигает партии
    детали; либо просто название работы (упаковка и т.п.) — счёт штук."""

    part_stage_id: int | None = None
    name: str | None = None
    quantity_pieces: float = Field(gt=0)


class OperationTaskCreate(BaseModel):
    name: str
    area: str
    production_order_id: int | None = None
    ship_date: date | None = None
    lines: list[OperationLineCreate] = Field(min_length=1)


class AreaOperationOut(BaseModel):
    part_stage_id: int
    part_id: int
    part_name: str
    stage_name: str
    is_first: bool


class JobCardMaterialOut(BaseModel):
    material: str | None = None
    color: str | None = None
    thickness: float | None = None
    strip_width_mm: float | None = None
    planned_meters: float = 0.0
    issued_meters: float = 0.0
    rolls_assigned: list[str] = []


@dataclass(frozen=True)
class RouteDependency:
    line_id: int
    operation: str
    site: str
    sequence: int


class JobCardLineOut(BaseModel):
    id: int
    line_id: int | None = None
    line_name: str | None = None
    part_name: str | None = None
    operation_name: str | None = None
    route_dependencies: list[RouteDependency] = Field(default_factory=list)
    dimensions: str
    length_mm: float
    width_mm: float
    thickness_mm: float | None = None
    strip_width_mm: float | None = None
    material_label: str | None = None
    program: str | None = None
    instruction: str | None = None
    edge_type: str | None = None
    edge_color: str | None = None
    edge_sides: int | None = None
    quantity_pieces: float
    produced_good_pieces: float = 0.0
    defect_pieces: float = 0.0
    remaining_pieces: float = 0.0
    production_closed: bool = False


class JobCardRelatedTaskOut(BaseModel):
    id: int
    name: str | None = None
    area: str
    area_name: str | None = None
    quantity: int | None = None
    is_ready: bool = False


class JobCardOut(BaseModel):
    task_id: int
    task_name: str | None = None
    area_code: str
    area_name: str
    site: str | None = None
    created_at: datetime
    deadline_date: date | None = None
    order_id: int | None = None
    order_name: str | None = None
    order_note: str | None = None
    external_order_ref: int | None = None
    total_quantity: float
    total_produced_good: float
    total_defects: float
    total_remaining: float
    completion_percent: float
    primary_line_name: str | None = None
    qr_code_value: str
    materials: list[JobCardMaterialOut] = []
    lines: list[JobCardLineOut] = []
    pf_tasks: list[JobCardRelatedTaskOut] = []
    for_task: JobCardRelatedTaskOut | None = None
