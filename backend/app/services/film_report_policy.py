from enum import Enum

from sqlalchemy import select

from app.models.areas import Area
from app.models.dictionaries import PartStage
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.sites import Site
from app.schemas.production import ProductionTaskLineReportCreate


class FilmReportMode(Enum):
    SELECTED_UNIT = "selected_unit"
    FIFO = "fifo"
    SEPARATE_CUT = "separate_cut"
    TECH_STAGE = "tech_stage"
    NO_FILM = "no_film"


def load_line_film_policy(executor, line: ProductionTaskLine) -> dict:
    """Определить правила операции и участка в момент создания строки."""
    columns = (
        Area.film_report_mode, Area.film_stage_mode, Area.film_stock_source,
        Area.requires_roll_on_report, Area.film_cut_on_site, Site.warehouse_id,
    )
    profile = executor.execute(
        select(*columns)
        .select_from(ProductionTask)
        .join(Area, Area.code == ProductionTask.area)
        .outerjoin(Site, Site.id == Area.site_id)
        .where(ProductionTask.id == line.task_id)
    ).one()
    stage = (
        executor.execute(
            select(PartStage.film_report_mode, PartStage.film_stock_source)
            .where(PartStage.id == line.part_stage_id)
        ).one_or_none()
        if line.part_stage_id is not None else None
    )
    if line.part_stage_id is not None:
        mode = (stage.film_report_mode if stage else None) or profile.film_stage_mode
        source = (stage.film_stock_source if stage else None) or (
            profile.film_stock_source if mode == "fifo" else "area"
        )
    else:
        mode = profile.film_report_mode or ("selected_unit" if profile.requires_roll_on_report else "fifo")
        source = profile.film_stock_source
    return {
        "mode": mode,
        "stock_source": source,
        "warehouse_id": profile.warehouse_id if source == "area_and_home" else None,
        "cut_on_site": bool(profile.film_cut_on_site),
    }


def line_film_policy(db, line: ProductionTaskLine) -> dict:
    return line.film_policy_snapshot if line.film_policy_snapshot is not None else load_line_film_policy(db, line)


def film_report_mode(policy: dict, line: ProductionTaskLine, report: ProductionTaskLineReportCreate) -> FilmReportMode:
    """Выбрать способ учёта до создания отчёта и движений."""
    mode = FilmReportMode(policy["mode"])
    if mode in (FilmReportMode.SEPARATE_CUT, FilmReportMode.TECH_STAGE):
        return mode
    if report.material_unit_id is not None:
        return FilmReportMode.SELECTED_UNIT
    if line.material_id is None:
        return FilmReportMode.NO_FILM
    if mode is FilmReportMode.SELECTED_UNIT:
        return mode
    if float(line.length_m) > 0 and (report.good_pieces > 0 or report.defect_pieces > 0):
        return mode
    return FilmReportMode.NO_FILM
