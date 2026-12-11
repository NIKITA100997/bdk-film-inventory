from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


FilmReportSetting = Literal["selected_unit", "fifo"]
FilmStageSetting = Literal["tech_stage", "separate_cut", "selected_unit", "fifo"]
FilmStockSource = Literal["area", "area_and_home"]


class AreaFilmHandling(BaseModel):
    film_issue_from_home: bool = False
    film_basket_accounting: bool = False
    film_issue_width_tolerance_mm: float | None = Field(default=None, ge=0, le=99999999.99)
    film_return_requires_report: bool | None = None


class AreaOut(AreaFilmHandling):
    model_config = ConfigDict(from_attributes=True)
    code: str
    name: str
    is_active: bool
    # Раздел про площадки — id площадки (Северный/Фабрика), если участок к
    # ней привязан; сам домашний склад площадки фронт берёт из /sites, не
    # дублируем здесь.
    site_id: int | None = None
    film_report_mode: FilmReportSetting | None = None
    film_stage_mode: FilmStageSetting = "tech_stage"
    film_stock_source: FilmStockSource = "area"
    # Раздел про отключение распределения по дням — False у участков,
    # которые планируются просто "на участок", без разбивки по дням.
    requires_daily_plan: bool = True
    # Отчёт по строке с плёнкой — только с рулоном; возврат рулона — только
    # после отчёта.
    requires_roll_on_report: bool = False
    # Плёнку режут на участке — выдаётся рулон целиком, ширина не проверяется.
    film_cut_on_site: bool = False
    # Планирование: сколько рабочих дней занимает операция участка.
    lead_days: int = 1
    # Мощность (задел): штук в смену и смен в день; пусто — не задана.
    capacity_per_shift: float | None = None
    shifts_per_day: int = 1
    # Припуск плёнки к ширине детали, мм; крупные партии — на другой участок.
    film_allowance_mm: float | None = None
    big_batch_area: str | None = None
    big_batch_min_pieces: float | None = None
    # По строкам не отчитываются — задание закрывают целиком.
    close_without_reports: bool = False
    # Остатки плёнки не возвращаются — рулон отмечают «израсходован».
    film_no_return: bool = False
    # Здесь режут и выдают плёнку — линии участка = станки резки.
    film_issue_point: bool = False
    # Объединять строки заданий по признакам позиции (коды свойств), 08.10.
    group_props: list[str] | None = None
    # Оплата работ: piece — сдельно (₽ за шт), shift — за смену (₽ на
    # человека × людей в смене); пусто — не считается.
    pay_mode: str | None = None
    piece_rate: float | None = None
    shift_rate: float | None = None
    shift_headcount: float | None = None
    master_profile: str | None = "auto"
    group_by_attribute: str | None = "auto"
    show_dimensions: bool = True
    show_cnc_program: bool = False
    show_edge_specs: bool = False
    has_pusk_pieces: bool = False


class AreaCreate(AreaFilmHandling):
    name: str
    site_id: int | None = None
    film_report_mode: FilmReportSetting | None = None
    film_stage_mode: FilmStageSetting = "tech_stage"
    film_stock_source: FilmStockSource = "area"
    requires_daily_plan: bool = True
    requires_roll_on_report: bool = False
    master_profile: str | None = "auto"
    group_by_attribute: str | None = "auto"
    show_dimensions: bool = True
    show_cnc_program: bool = False
    show_edge_specs: bool = False
    has_pusk_pieces: bool = False


class AreaUpdate(AreaFilmHandling):
    film_issue_from_home: bool | None = None
    film_basket_accounting: bool | None = None
    film_report_mode: FilmReportSetting | None = None
    film_stage_mode: FilmStageSetting | None = None
    film_stock_source: FilmStockSource | None = None
    name: str | None = None
    is_active: bool | None = None
    site_id: int | None = None
    requires_daily_plan: bool | None = None
    requires_roll_on_report: bool | None = None
    film_cut_on_site: bool | None = None
    lead_days: int | None = None
    # 0 — снять мощность (не задана).
    capacity_per_shift: float | None = None
    shifts_per_day: int | None = None
    # 0 — без припуска.
    film_allowance_mm: float | None = None
    # "" — не предлагать другой участок для крупных партий.
    big_batch_area: str | None = None
    big_batch_min_pieces: float | None = None
    close_without_reports: bool | None = None
    film_no_return: bool | None = None
    film_issue_point: bool | None = None
    # [] — без группировки.
    group_props: list[str] | None = None
    # "" — снять вид оплаты; 0 — снять ставку.
    pay_mode: str | None = None
    piece_rate: float | None = None
    shift_rate: float | None = None
    shift_headcount: float | None = None
    master_profile: str | None = None
    group_by_attribute: str | None = None
    show_dimensions: bool | None = None
    show_cnc_program: bool | None = None
    show_edge_specs: bool | None = None
    has_pusk_pieces: bool | None = None
