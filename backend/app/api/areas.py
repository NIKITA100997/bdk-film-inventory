"""Администрирование участков (раздел про адаптацию под планшет — "нужно
добавить администрирование участков, какие есть и т.п."). Тот же логист,
что управляет пользователями/ролями (`users.manage`), управляет и этим —
участки такая же орг-структура администрирования, отдельного права не
заводим — но только на изменение. Список участков (GET) нужен любому
аутентифицированному пользователю (раздел про выдачу без задания —
оператор склада без users.manage не видел ни одного участка в селекте
выдачи, потому что раньше GET был за тем же правом, что и запись)."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user, require_permission
from app.db.session import get_db
from app.models.areas import Area
from app.models.sites import Site
from app.schemas.areas import AreaCreate, AreaOut, AreaUpdate
from app.services.areas import unique_area_code

router = APIRouter(tags=["areas"])

manage_areas = require_permission("users.manage")


@router.get("/areas", response_model=list[AreaOut])
def list_areas(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[Area]:
    return db.query(Area).order_by(Area.name).all()


def _validate_site_id(db: Session, site_id: int | None) -> None:
    if site_id is not None and db.get(Site, site_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Площадка не найдена")


@router.post("/areas", response_model=AreaOut, status_code=status.HTTP_201_CREATED)
def create_area(payload: AreaCreate, db: Session = Depends(get_db), user=Depends(manage_areas)) -> Area:
    if db.query(Area).filter(Area.name == payload.name).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Участок с таким названием уже есть")
    _validate_site_id(db, payload.site_id)
    area = Area(
        code=unique_area_code(db, payload.name),
        name=payload.name,
        is_active=True,
        site_id=payload.site_id,
        film_report_mode=payload.film_report_mode,
        film_stage_mode=payload.film_stage_mode,
        film_stock_source=payload.film_stock_source,
        film_issue_from_home=payload.film_issue_from_home,
        film_basket_accounting=payload.film_basket_accounting,
        film_issue_width_tolerance_mm=payload.film_issue_width_tolerance_mm,
        film_return_requires_report=payload.film_return_requires_report,
        requires_daily_plan=payload.requires_daily_plan,
        requires_roll_on_report=payload.requires_roll_on_report,
        master_profile=payload.master_profile,
        group_by_attribute=payload.group_by_attribute,
        show_dimensions=payload.show_dimensions,
        show_cnc_program=payload.show_cnc_program,
        show_edge_specs=payload.show_edge_specs,
        has_pusk_pieces=payload.has_pusk_pieces,
    )
    db.add(area)
    db.commit()
    db.refresh(area)
    return area


@router.patch("/areas/{code}", response_model=AreaOut)
def update_area(code: str, payload: AreaUpdate, db: Session = Depends(get_db), user=Depends(manage_areas)) -> Area:
    area = db.get(Area, code)
    if area is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Участок не найден")
    if payload.name is not None:
        if db.query(Area).filter(Area.name == payload.name, Area.code != code).first():
            raise HTTPException(status.HTTP_409_CONFLICT, "Участок с таким названием уже есть")
        area.name = payload.name
    if payload.is_active is not None:
        area.is_active = payload.is_active
    if payload.site_id is not None:
        _validate_site_id(db, payload.site_id)
        area.site_id = payload.site_id
    if payload.requires_daily_plan is not None:
        area.requires_daily_plan = payload.requires_daily_plan
    if payload.requires_roll_on_report is not None:
        area.requires_roll_on_report = payload.requires_roll_on_report
    if "film_report_mode" in payload.model_fields_set:
        area.film_report_mode = payload.film_report_mode
    if payload.film_stage_mode is not None:
        area.film_stage_mode = payload.film_stage_mode
    if payload.film_stock_source is not None:
        area.film_stock_source = payload.film_stock_source
    if payload.film_issue_from_home is not None:
        area.film_issue_from_home = payload.film_issue_from_home
    if payload.film_basket_accounting is not None:
        area.film_basket_accounting = payload.film_basket_accounting
    if "film_issue_width_tolerance_mm" in payload.model_fields_set:
        area.film_issue_width_tolerance_mm = payload.film_issue_width_tolerance_mm
    if "film_return_requires_report" in payload.model_fields_set:
        area.film_return_requires_report = payload.film_return_requires_report
    if payload.film_cut_on_site is not None:
        area.film_cut_on_site = payload.film_cut_on_site
    if payload.lead_days is not None:
        if not 0 <= payload.lead_days <= 30:
            raise HTTPException(status_code=422, detail="Срок операции — от 0 до 30 рабочих дней")
        area.lead_days = payload.lead_days
    if payload.capacity_per_shift is not None:
        if payload.capacity_per_shift < 0:
            raise HTTPException(status_code=422, detail="Мощность — не меньше нуля")
        area.capacity_per_shift = payload.capacity_per_shift or None
    if payload.shifts_per_day is not None:
        if not 1 <= payload.shifts_per_day <= 4:
            raise HTTPException(status_code=422, detail="Смен в день — от 1 до 4")
        area.shifts_per_day = payload.shifts_per_day
    if payload.film_allowance_mm is not None:
        if not 0 <= payload.film_allowance_mm <= 200:
            raise HTTPException(status_code=422, detail="Припуск плёнки — от 0 до 200 мм")
        area.film_allowance_mm = payload.film_allowance_mm or None
    if payload.big_batch_area is not None:
        if payload.big_batch_area and payload.big_batch_area == code:
            raise HTTPException(status_code=422, detail="Крупные партии — на другой участок, не на этот же")
        if payload.big_batch_area and db.get(Area, payload.big_batch_area) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Участок для крупных партий не найден")
        area.big_batch_area = payload.big_batch_area or None
    if payload.big_batch_min_pieces is not None:
        if payload.big_batch_min_pieces < 0:
            raise HTTPException(status_code=422, detail="Порог крупной партии — не меньше нуля")
        area.big_batch_min_pieces = payload.big_batch_min_pieces or None
    if payload.close_without_reports is not None:
        area.close_without_reports = payload.close_without_reports
    if payload.film_no_return is not None:
        area.film_no_return = payload.film_no_return
    if payload.film_issue_point is not None:
        area.film_issue_point = payload.film_issue_point
    if payload.group_props is not None:
        area.group_props = [c.strip() for c in payload.group_props if c and c.strip()] or None
    if payload.pay_mode is not None:
        if payload.pay_mode not in ("", "piece", "shift"):
            raise HTTPException(status_code=422, detail="Вид оплаты — сдельно или за смену")
        area.pay_mode = payload.pay_mode or None
    for f in ("piece_rate", "shift_rate", "shift_headcount"):
        v = getattr(payload, f)
        if v is not None:
            if v < 0:
                raise HTTPException(status_code=422, detail="Ставки и численность — не меньше нуля")
            setattr(area, f, v or None)
    for f in ("master_profile", "group_by_attribute", "show_dimensions", "show_cnc_program", "show_edge_specs", "has_pusk_pieces"):
        v = getattr(payload, f)
        if v is not None:
            setattr(area, f, v)
    db.commit()
    db.refresh(area)
    return area
