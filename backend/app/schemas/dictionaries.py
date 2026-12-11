from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class MaterialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    is_active: bool
    in_use: bool = False
    # Раздел про счётчики в справочнике — сколько позиций номенклатуры
    # (MaterialSku) сейчас используют это значение; отдельно от in_use
    # (та проверка перед удалением смотрит ещё MacroZoneRule/
    # WidthAbcClass/ProductionTaskLine/PurchaseRequest) — sku_count=0 не
    # означает in_use=false.
    sku_count: int = 0


class ColorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    is_active: bool
    in_use: bool = False
    # Раздел про счётчики в справочнике — сколько позиций номенклатуры
    # (MaterialSku) сейчас используют это значение; отдельно от in_use
    # (та проверка перед удалением смотрит ещё MacroZoneRule/
    # WidthAbcClass/ProductionTaskLine/PurchaseRequest) — sku_count=0 не
    # означает in_use=false.
    sku_count: int = 0
    collection: str | None = None


class ThicknessOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    value_mm: float
    is_active: bool
    in_use: bool = False
    # Раздел про счётчики в справочнике — сколько позиций номенклатуры
    # (MaterialSku) сейчас используют это значение; отдельно от in_use
    # (та проверка перед удалением смотрит ещё MacroZoneRule/
    # WidthAbcClass/ProductionTaskLine/PurchaseRequest) — sku_count=0 не
    # означает in_use=false.
    sku_count: int = 0


class ManufacturerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    is_active: bool
    in_use: bool = False
    # Раздел про счётчики в справочнике — сколько позиций номенклатуры
    # (MaterialSku) сейчас используют это значение; отдельно от in_use
    # (та проверка перед удалением смотрит ещё MacroZoneRule/
    # WidthAbcClass/ProductionTaskLine/PurchaseRequest) — sku_count=0 не
    # означает in_use=false.
    sku_count: int = 0


class EmployeeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    is_active: bool


class PartStageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    sequence_order: int
    code: str
    name: str
    area: str | None
    role: str | None = None
    piece_rate: float | None = None
    film_report_mode: str | None = None
    film_stock_source: str | None = None


class PartStageCreate(BaseModel):
    """Одна строка этапа при замене всего списка целиком (раздел про
    физический учёт деталей) — id не передаётся, сервер пересобирает
    список с нуля, sequence_order берётся из порядка в списке. `area` —
    раздел про связь этапов с участками: участок, где физически
    выполняется этот этап (тот же справочник Area) — выдача участку при
    работе с партией этого этапа выводится отсюда, не выбирается вручную."""

    code: str
    name: str
    area: str | None = None
    role: str | None = "keep"  # вид операции (services/operation_roles); keep — не менять
    piece_rate: float | str | None = "keep"  # сдельная расценка, ₽/шт; keep — не менять
    film_report_mode: Literal["keep", "tech_stage", "separate_cut", "selected_unit", "fifo"] | None = "keep"
    film_stock_source: Literal["keep", "area", "area_and_home"] | None = "keep"


class PartOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    item_id: int | None = None  # позиция номенклатуры (синонимы при загрузке из файла)
    name: str
    width_mm: float
    length_m: float
    strip_width_mm: float | None
    area: str | None
    is_active: bool
    # Раздел про закрепление плёнки за деталью — не указано (None) означает
    # "подбирать по тексту цвета из файла, как раньше"; фронт уже держит
    # список позиций номенклатуры для формы, поэтому здесь просто id, без
    # вложенного объекта (MaterialSkuOut определён ниже по файлу).
    default_material_sku_id: int | None = None
    min_stock_pieces: float | None = None
    min_batch_pieces: float | None = None
    # Стадия позиции (03.10): blank / bare / laminated / stripped — чтобы при
    # оприходовании партии отделить детали в плёнке от деталей без плёнки.
    stage: str | None = None
    # Раздел про правку детали "на лету" — сколько строк ещё нетронутых
    # (без резки/отчёта/распределения) активных заданий подтянули новые
    # размеры прямо в момент этого сохранения (не сохраняется в БД, только
    # для тоста на фронте — см. sync_part_to_task_lines).
    synced_task_lines: int = 0
    # Раздел про физический учёт деталей (пилот: окутка царговых) — свой
    # список этапов у этой детали, пусто = физический учёт для неё ещё не
    # настроен (PartUnit для неё завести нельзя, см. mint_part_unit).
    stages: list[PartStageOut] = []


class PartCreate(BaseModel):
    name: str
    width_mm: float = Field(gt=0)
    length_m: float = Field(gt=0)
    strip_width_mm: float | None = Field(default=None, gt=0)
    area: str | None = None
    default_material_sku_id: int | None = None
    min_stock_pieces: float | None = Field(default=None, ge=0)
    min_batch_pieces: float | None = Field(default=None, gt=0)


class PartUpdate(BaseModel):
    name: str | None = None
    width_mm: float | None = Field(default=None, gt=0)
    length_m: float | None = Field(default=None, gt=0)
    strip_width_mm: float | None = Field(default=None, gt=0)
    area: str | None = None
    is_active: bool | None = None
    default_material_sku_id: int | None = None
    min_stock_pieces: float | None = Field(default=None, ge=0)
    min_batch_pieces: float | None = Field(default=None, gt=0)


class MaterialSkuOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    material: MaterialOut
    color: ColorOut
    thickness: ThicknessOut
    manufacturer: ManufacturerOut
    supplier_code: str | None
    native_width_mm: float | None
    photo_path: str | None
    is_active: bool


class NameCreate(BaseModel):
    name: str


class ThicknessCreate(BaseModel):
    value_mm: float


class MaterialSkuCreate(BaseModel):
    material: str
    color: str
    thickness: float
    manufacturer: str
    supplier_code: str | None = None
    native_width_mm: float | None = None


class MaterialSkuUpdate(BaseModel):
    supplier_code: str | None = None
    native_width_mm: float | None = None
    is_active: bool | None = None


class MaterialSkuMergeRequest(BaseModel):
    """Раздел про объединение дублей номенклатуры (реальные случаи этой
    сессии — "Орех"/"Грецкий Орех", "Бьянко"/"Бьянко TF53": одна и та же
    плёнка заведена дважды под разными названиями). into_sku_id — какая из
    двух остаётся действующей; объединяемая (id из пути запроса) уходит в
    архив после переноса остатков/истории на неё."""

    into_sku_id: int


class MaterialSkuMergeResult(BaseModel):
    survivor: MaterialSkuOut
    moved_units: int
    moved_events: int
    moved_parts: int = 0
    updated_active_task_lines: int = 0
    updated_bom_components: int = 0
    archived_items: int = 0
    updated_aliases: int = 0
    updated_open_requests: int = 0
    updated_area_requests: int = 0


class DictEntryUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None


class ThicknessUpdate(BaseModel):
    value_mm: float | None = None
    is_active: bool | None = None


class DuplicateCandidateOut(BaseModel):
    a_id: int
    a_name: str
    b_id: int
    b_name: str
    score: float
    # у деталей — их позиции номенклатуры: «Слить B в A» (14.10)
    a_item_id: int | None = None
    b_item_id: int | None = None


class SkuAnalogCreate(BaseModel):
    analog_sku_id: int
    note: str | None = None


class AnalogEntryOut(BaseModel):
    """Одна строка аналога с готовым сигналом неликвида — калькулятору
    продажника и админке номенклатуры не нужно считать это самим (8 раздел
    обратной связи)."""

    link_id: int
    sku: MaterialSkuOut
    note: str | None
    stock_m2: float
    is_illiquid: bool
    stale_days: int | None


class SkuWithAnalogsOut(BaseModel):
    sku: MaterialSkuOut
    stock_m2: float
    analogs: list[AnalogEntryOut]
