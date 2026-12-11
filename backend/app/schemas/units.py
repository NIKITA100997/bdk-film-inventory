from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from app.core.price_visibility import hide

from app.models.events import EventType
from app.models.units import UnitStatus
from app.schemas.common import OccurredAt
from app.schemas.dictionaries import MaterialSkuOut


class ReceiveRequest(BaseModel):
    upd_number: str
    pallet_number: str
    material: str
    color: str
    thickness: float
    manufacturer: str = "Не указан"
    width_mm: float = Field(gt=0, le=5000)
    length_m: float = Field(gt=0, le=50000)
    quantity: int = Field(gt=0, le=200)
    location_code: str | None = None
    # склад приёмки (19.10): без ячейки рулон встаёт на место по умолчанию этого склада
    warehouse_id: int | None = None
    is_strip: bool = False
    marked_illiquid: bool = False  # неликвид (23.10 / ручная постановка)
    occurred_at: OccurredAt = None
    # Цена по УПД (05.10) — необязательно: за м² (или за «м» рулона) в
    # валюте; попадает в историю цен позиции плёнки с номером УПД.
    price: float | None = Field(default=None, ge=0)
    price_currency: str | None = None
    price_unit: str | None = None


class MaterialUnitOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    parent_id: int | None
    upd_number: str
    pallet_number: str
    material_sku: MaterialSkuOut
    width_mm: float
    length_m: float
    is_strip: bool
    marked_illiquid: bool = False  # неликвид (23.10)
    status: UnitStatus
    area: str | None
    location_code: str | None
    production_task_line_id: int | None
    legacy_task_note: str | None = None
    created_at: datetime
    updated_at: datetime
    # Раздел про остатки по конкретному складу — не прямое поле в БД (см.
    # search_units в api/units.py), заполняется только там, где реально
    # разрешается; в остальных ответах остаётся None.
    warehouse_name: str | None = None
    # Цена м² в рублях и откуда (08.10, services/lot_cost.py).
    price_per_m2: float | None = None
    price_source: str | None = None

    @computed_field
    @property
    def area_m2(self) -> float:
        return round(float(self.width_mm) * float(self.length_m) / 1000, 3)

    @computed_field
    @property
    def value_rub(self) -> float | None:
        """Сколько рублей в рулоне сейчас."""
        if self.price_per_m2 is None:
            return None
        return round(float(self.width_mm) * float(self.length_m) / 1000 * float(self.price_per_m2), 2)

    # цены — только с правом «Просмотр цен» (14.10, core/price_visibility.py)
    @field_serializer("price_per_m2", "price_source", "value_rub")
    def _hide_prices(self, v):
        return hide(v)


class ReceiptUnitOut(BaseModel):
    """Одна строка приёмки (раздел про историю приёмок) — ширина/длина/
    ячейка здесь СНИМОК события "Приход" на момент приёмки, а не живое
    состояние единицы: донора могли успеть порезать позже, и его текущая
    width_mm уже не совпадала бы с тем, что реально ввели при приёмке —
    для проверки правильности внесения важно именно исходное значение.
    current_status/current_width_mm — тут же, для контекста ("этот рулон
    уже разрезан/выдан", не потерялся)."""

    unit_id: int
    material: str
    color: str
    thickness: float
    manufacturer: str
    width_mm: float
    length_m: float
    location_code: str | None
    current_status: str
    current_width_mm: float


class ReceiptSessionOut(BaseModel):
    upd_number: str
    pallet_number: str
    received_at: datetime
    received_by: str
    warehouse_name: str | None
    unit_count: int
    total_area_m2: float
    units: list[ReceiptUnitOut]


class WriteOffRequest(BaseModel):
    """reason — code причины из write_off_reasons (раздел про
    администрирование причин). Системные причины (is_system=True,
    например "Отход при раскрое" — выставляется только автоматически
    при раскрое, split_unit) вручную через это тело недоступны, проверка
    в api/units.py::write_off (нужен доступ к БД, не делается на уровне
    схемы)."""

    reason: str
    note: str | None = None
    occurred_at: OccurredAt = None


class RestoreWriteOffRequest(BaseModel):
    """Отмена ошибочного списания (восстановление единицы на хранение).
    Возвращает рулон/штрипс в статус На_хранении, выставляет фактическую длину
    и ячейку склада, логирует поднадзорное событие KORREKTIROVKA."""

    actual_length_m: float = Field(gt=0, description="Фактическая длина для восстановления")
    location_code: str | None = Field(None, description="Ячейка склада")
    note: str | None = Field(None, description="Пояснение причины отмены списания")
    occurred_at: OccurredAt = None


class PlaceRequest(BaseModel):
    location_code: str
    occurred_at: OccurredAt = None


class UnitBulkEditRequest(BaseModel):
    """Массовая правка выбранных единиц в «Остатках» (по физическим
    единицам) — одной транзакцией, всё или ничего. Не заданное поле не
    трогается. Права — как у одиночных действий: тип — units.correct
    (корректировка с причиной и событием), номенклатура — materials.manage,
    место — units.place (только Принят/На хранении)."""

    unit_ids: list[int] = Field(min_length=1)
    is_strip: bool | None = None
    material: str | None = None
    color: str | None = None
    thickness: float | None = None
    manufacturer: str | None = None
    location_code: str | None = None
    # неликвид (23.10): True — пометить, False — снять (units.correct или materials.manage)
    illiquid: bool | None = None
    reason: str | None = None
    occurred_at: datetime | None = None


class UnitBulkEditOut(BaseModel):
    updated: int


class ReassignSkuRequest(BaseModel):
    """Исправление ошибки ввода (раздел про карточку материала) — сменить
    номенклатуру уже существующей единицы, когда при вводе (например,
    начальных остатков) выбрали не тот материал/цвет/толщину/
    производителя. Единица физически никуда не переезжает, id и история
    движений сохраняются."""

    material: str
    color: str
    thickness: float
    manufacturer: str
    reason: str | None = None  # пересорт с причиной — в журнал рулона (14.10)


class IssueRequest(BaseModel):
    material: str
    color: str
    thickness: float
    manufacturer: str
    width_mm: float = Field(gt=0, le=5000)
    length_m: float = Field(gt=0, le=50000)
    area: str
    production_task_line_id: int | None = None
    occurred_at: OccurredAt = None


class BatchIssueToAreaRequest(BaseModel):
    unit_ids: list[int]
    area: str
    source_warehouse_id: int | None = Field(default=None, gt=0)
    occurred_at: OccurredAt = None
    note: str | None = None


class BatchIssueToAreaResult(BaseModel):
    ok: bool
    issued_count: int
    total_meters: float
    area: str
    unit_ids: list[int]


class IssueDirectRequest(BaseModel):
    """Выдача конкретной единицы напрямую (3 раздел обратной связи) —
    оператор выбирает готовый рулон/штрипс из списка "в наличии" вместо
    поиска по атрибутам+ширине."""

    area: str
    production_task_line_id: int | None = None
    occurred_at: OccurredAt = None
    # Раздел про замену плёнки/правку штрипса на выдаче — та же
    # семантика, что у CuttingWidthSpec ниже: расхождение с ProductionTaskLine
    # примется как исправление и запомнится в строке только при наличии
    # права production_tasks.manage, иначе по-прежнему 409.
    override_strip_width: bool = False
    override_material: bool = False
    # Перемещение на склад площадки, где плёнки уже хватает (home_stock_guard) —
    # только руководитель/администратор и только с комментарием.
    override_reason: str | None = None


class LinkTaskLineRequest(BaseModel):
    """Привязать УЖЕ выданную/возвращённую единицу к строке задания задним
    числом (раздел про сверку рулонов на окутке) — в отличие от
    IssueDirectRequest, статус единицы не меняется, только тег для
    прослеживаемости. Передача production_task_line_id = None отвязывает единицу."""

    production_task_line_id: int | None = None
    override_strip_width: bool = False
    override_material: bool = False


class LegacyTaskNoteRequest(BaseModel):
    """Пометить единицу как относящуюся к старому бумажному заданию,
    которого нет в системе (раздел про сверку рулонов на окутке).
    Пустая строка/None — снять пометку."""

    note: str | None = None


class ReconciliationRowOut(BaseModel):
    """Одна строка панели сверки рулонов (раздел про сверку рулонов на
    окутке) — единица плюс, если есть, привязанная строка задания и итоги
    отчётов по ней. Один плоский снимок вместо трёх походов по вкладкам."""

    unit_id: int
    width_mm: float
    length_m: float
    status: UnitStatus
    area: str | None
    location_code: str | None
    legacy_task_note: str | None

    task_line_id: int | None = None
    task_area: str | None = None
    task_label: str | None = None  # "Заказ №8842 — Стоевая, Дуб коньячный"
    task_quantity_pieces: float | None = None
    task_length_m: float | None = None

    reports_count: int = 0
    good_pieces_sum: float = 0.0
    defect_pieces_sum: float = 0.0
    history_reports_count: int = 0
    history_good_pieces_sum: float = 0.0
    estimated_remaining_m: float | None = None


class DonorSuggestion(BaseModel):
    """Рекомендация "донор-штрипс" (2.9 п.2 ТЗ) — не выполняется
    автоматически, только предлагается; оператор режет вручную через
    /units/{id}/split и подтверждает выдачу отдельным запросом."""

    unit_id: int
    width_mm: float
    length_m: float
    width_class: str
    recommended_cut_mm: float
    waste_mm: float
    days_in_storage: int = 0
    # Раздел про площадки — на каком складе физически лежит донор, чтобы
    # фронт мог предупредить, если он не совпадает с домашним складом
    # площадки участка (см. MaterialUnitOut.warehouse_name).
    warehouse_name: str | None = None


class IssueResult(BaseModel):
    outcome: str  # "issued" | "donor_suggested" | "not_found"
    unit: MaterialUnitOut | None = None
    donor: DonorSuggestion | None = None
    # Раздел про выдачу мимо хаба — на своём (домашнем) складе площадки
    # ничего не нашлось, но на другом складе подходящий остаток есть:
    # подсказать переместить через хаб, а не сразу заявку на закупку.
    elsewhere_warehouse_name: str | None = None


class CuttingPlanRequest(BaseModel):
    """Раздел про план резки на несколько разных штрипсов одной плёнки —
    needed_widths_mm обычно приходит из группы "одна плёнка на N заданий"
    на экране выдачи (каждая ширина — своя строка задания на сегодня).
    needed_lengths_m — по индексу с needed_widths_mm (раздел про разбор
    задания единой таблицей) — нужна, чтобы отличить точное совпадение
    остатка на складе (хватает и по ширине, и по длине) от того, что
    реально нужно резать; без длины эндпоинт не может понять, что
    щирина уже "закрыта" остатком, которого физически не хватит."""

    material: str
    color: str
    thickness: float
    manufacturer: str
    needed_widths_mm: list[float] = Field(min_length=1)
    needed_lengths_m: list[float] = Field(min_length=1)
    # Раздел про разбор задания единой таблицей — участок группы (все
    # строки группы всегда с одного участка, groupQueueRows группирует по
    # area|material|color|thickness), чтобы точное совпадение и подбор
    # донора искали в первую очередь на домашнем складе участка, как и
    # /units/issue, а не по всей системе. Опционально — старое поведение
    # (без ограничения по складу) сохраняется, если не передан.
    area: str | None = None
    # строки группы «из неликвида» (23.10): подбирать только рулоны с пометкой неликвид
    illiquid: bool = False


class CuttingPlanStockMatch(BaseModel):
    """Раздел про разбор задания единой таблицей — потребность из
    needed_widths_mm/needed_lengths_m, которую можно закрыть точным
    совпадением со склада (та же проверка, что делает /units/issue),
    без какой-либо резки; исключается из подбора донора ниже, чтобы
    подсказка "резать" не включала то, что уже есть готовым штрипсом."""

    index: int
    unit_id: int
    width_mm: float
    length_m: float
    # Общий штрипс участка: один штрипс на несколько потребностей одной
    # ширины (хватает по длине на всех) — выдаётся один раз, остальные
    # строки берут его как общий рулон участка.
    shared: bool = False
    location_code: str | None = None


class CuttingPlanDonorOut(BaseModel):
    unit_id: int
    width_mm: float
    length_m: float
    days_in_storage: int


class CuttingPlanOut(BaseModel):
    donor: CuttingPlanDonorOut | None
    covered_widths_mm: list[float]
    uncovered_widths_mm: list[float]
    waste_mm: float
    # Индексы needed_widths_mm, которые донор покрывает (раздел про
    # исполнение плана) — при повторяющихся ширинах в запросе (два
    # задания просят одну и ту же ширину) значения covered_widths_mm
    # неоднозначны, индексы позволяют однозначно сопоставить обратно с
    # исходными строками задания на фронте. Индексы всегда относятся к
    # ИСХОДНОМУ needed_widths_mm, даже если часть потребностей ушла в
    # stock_matches и не участвовала в подборе донора.
    covered_indices: list[int]
    stock_matches: list[CuttingPlanStockMatch] = []


class BatchCuttingPlanItem(BaseModel):
    group_key: str
    material: str
    color: str
    thickness: float
    # Производитель обязателен — как в CuttingPlanRequest: эндпоинт собирает из
    # позиции CuttingPlanRequest, и при None падал с 500 вместо 422 (07.12.2026).
    manufacturer: str
    needed_widths_mm: list[float]
    needed_lengths_m: list[float]
    # Участок группы — код участка строкой (см. CuttingPlanRequest.area и
    # AreaValue во фронтенде); тип ProductionArea здесь не определён и не
    # импортирован, из-за чего модель не достраивалась и эндпоинт отдавал 500.
    area: str | None = None
    illiquid: bool = False


class BatchCuttingPlanRequest(BaseModel):
    items: list[BatchCuttingPlanItem]


class BatchCuttingPlanResponse(BaseModel):
    plans: dict[str, CuttingPlanOut]


class CutRequest(BaseModel):
    cut_length_m: float = Field(gt=0, le=50000)
    remainder_location: str | None = None
    occurred_at: OccurredAt = None


class CuttingDestination(BaseModel):
    """Куда девается один отрезанный кусок (раздел про единую форму резки)
    — "keep" (остаётся на складе, опционально сразу с ячейкой), "issue"
    (сразу выдаётся участку/строке задания), "discard" (списывается на
    месте без своей единицы — только для отреза по длине, кусок ширины
    донора никогда не бывает "сразу отход", для этого его просто не
    режут), "transfer" (раздел про перемещение между складами — сразу в
    хаб на другой склад вместо места на своём)."""

    kind: Literal["keep", "issue", "discard", "transfer"]
    location_code: str | None = None
    area: str | None = None
    production_task_line_id: int | None = None
    to_warehouse_id: int | None = None


class CuttingWidthSpec(BaseModel):
    width_mm: float = Field(gt=0)
    destination: CuttingDestination
    actual_length_m: float | None = None
    # Раздел про правку штрипса прямо на выдаче (пока идёт тестирование
    # размеров) — по умолчанию ширина куска должна СТРОГО совпадать с
    # ожидаемой шириной строки задания (см. _validate_matches_task_line в
    # api/units.py); этот флаг просит вместо отказа принять введённую
    # ширину как исправление и запомнить её в строке задания — фактически
    # применяется только если у пользователя есть право production_tasks.
    # manage, иначе несовпадение по-прежнему блокируется.
    override_strip_width: bool = False
    # Раздел про замену плёнки на выдаче — донор может быть другой
    # номенклатурой, чем указано в строке задания (например, точной сейчас
    # нет на складе); при наличии права production_tasks.manage расхождение
    # примется и запомнится в строке вместо отказа.
    override_material: bool = False


class CuttingRecipeRequest(BaseModel):
    """Единая резка донора (раздел про объединение резки в одну форму) —
    опциональный отрез по длине на всю ширину донора, затем ноль и более
    кусков по ширине из остатка. Заменяет /split, /split-length,
    /issue-donor-atomic, /cutting-plan/execute одним атомарным запросом,
    с автосписанием остатка донора тоньше порога полезной ширины в конце
    (донор — общая логика с donor_remainder_write_off_m, ранее
    применявшаяся только в execute_cutting_plan)."""

    donor_unit_id: int
    length_precut_m: float | None = Field(default=None, gt=0)
    length_destination: CuttingDestination | None = None
    width_cuts: list[CuttingWidthSpec] = Field(default_factory=list)
    occurred_at: OccurredAt = None
    # Станок резки (15.10) — линия участка выдачи плёнки; пусто — не указан.
    line_id: int | None = None


class CuttingRecipeResultPiece(BaseModel):
    unit: MaterialUnitOut
    discrepancy_flagged: bool = False


class CuttingRecipeResponse(BaseModel):
    length_result: CuttingRecipeResultPiece | None
    width_results: list[CuttingRecipeResultPiece]
    donor_remainder: MaterialUnitOut


class CuttingOperationPieceOut(BaseModel):
    """Один кусок, рождённый резкой (раздел про историю резок) —
    destination_kind не хранится отдельно, выводится из текущего
    статуса/наличия ячейки: удобно для отображения в журнале, не для логики
    отмены (там своя, более строгая проверка — services/cutting_undo.py)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    width_mm: float
    length_m: float
    status: UnitStatus
    area: str | None
    location_code: str | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def destination_kind(self) -> str:
        if self.status == UnitStatus.V_PEREMESHCHENII:
            return "transfer"
        if self.status == UnitStatus.VYDAN_UCHASTKU:
            return "issue"
        return "keep"


class CuttingOperationOut(BaseModel):
    """Строка журнала «История резки» (раздел про отмену резки и историю в
    «Заготовках») — can_undo/cannot_undo_reason предпосчитаны сервером через
    services/cutting_undo.check_undo_eligibility, той же функцией, что
    вызывает и сам эндпоинт отмены — фронту не нужно гадать самому."""

    id: int
    donor_unit_id: int
    donor_material_sku: MaterialSkuOut
    donor_width_before_mm: float
    donor_length_before_m: float
    donor_status_before: str
    donor_width_after_mm: float
    donor_length_after_m: float
    donor_status_after: str
    donor_auto_written_off: bool
    length_precut_m: float | None
    occurred_at: datetime
    created_at: datetime
    user_id: int
    user_name: str
    undone_at: datetime | None
    undone_by: int | None
    undone_by_name: str | None
    resulting_pieces: list[CuttingOperationPieceOut]
    can_undo: bool
    cannot_undo_reason: str | None


class ReturnRequest(BaseModel):
    actual_length_m: float = Field(ge=0, le=50000)
    occurred_at: OccurredAt = None
    # Раздел про сверку рулонов на окутке — "вернуть и сразу списать остаток"
    # одним действием вместо два похода в карточку единицы (возврат, потом
    # отдельно списание). Оба поля вместе или ни одного — валидируется в
    # api/units.py::return_unit, как и системность причины у write_off_unit.
    write_off_reason: str | None = None
    write_off_note: str | None = None


class UnitAdjustRequest(BaseModel):
    """Формальная корректировка length_m — раздел про ревизию путей
    плёнки/п/ф: поднадзорное действие вместо правки истории напрямую в
    БД, причина обязательна.

    is_strip — раздел про рулон/штрипс: автоматическая классификация
    (ширина/история резов и списаний, см. units.py) верна почти всегда,
    но ручной override остаётся нужен на редкие случаи, которые она не
    предвидит. None — не трогать текущее значение."""

    actual_length_m: float = Field(ge=0, le=50000)
    reason: str
    note: str | None = None
    occurred_at: OccurredAt = None
    is_strip: bool | None = None
    # Раздел про ручную правку ширины штрипса — раньше единственный
    # способ поправить width_mm был ручной UPDATE на проде (см. историю
    # штрипсов №2115/№2324); теперь то же поднадзорное действие, что и
    # длина/тип. None — не трогать текущее значение.
    width_mm: float | None = Field(default=None, gt=0)


class ReturnPreviewOut(BaseModel):
    """Подсказка перед возвратом (раздел про возврат остатка) — сколько
    плёнки должно остаться по расчёту (выдано минус хорошие и брак),
    прежде чем оператор физически обмерит и введёт фактическую длину.
    Склад возврата определяется по площадке участка."""

    expected_return_length_m: float | None
    home_warehouse_id: int | None = None
    good_pieces: float
    defect_pieces: float


class UnitEventOut(BaseModel):
    """История единицы для карточки единицы (2.1 раздел бэклога доработок)
    — "кто и когда с ней что делал"."""

    model_config = ConfigDict(from_attributes=True)
    event_id: int
    event_type: EventType | str
    timestamp: datetime
    user_id: int | None = None
    from_length: float | None = None
    to_length: float | None = None
    from_cell: str | None = None
    to_cell: str | None = None
    quantity_delta_m: float
    comment: str | None = None
    amount_rub: float | None = None  # сумма движения, ₽ (08.10)
    write_off_reason: str | None
    write_off_note: str | None
    expected_length_m: float | None
