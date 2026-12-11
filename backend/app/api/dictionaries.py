import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.security import get_current_user, require_permission
from app.db.session import get_db
from app.models.cutting_operations import CuttingOperation
from app.models.dictionaries import (
    Color,
    Employee,
    Manufacturer,
    Material,
    MaterialSku,
    Part,
    PartStage,
    SkuAnalog,
    Thickness,
)
from app.models.area_supply import AreaRequest, REQ_OPEN
from app.models.events import MaterialEvent
from app.models.film_aliases import FilmAlias
from app.models.items import Item, ItemComponent
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.purchasing import PurchaseRequest
from app.models.units import MaterialUnit, UnitStatus
from app.schemas.deletion_requests import DeleteResultOut
from app.schemas.dictionaries import (
    AnalogEntryOut,
    ColorOut,
    DictEntryUpdate,
    DuplicateCandidateOut,
    EmployeeOut,
    ManufacturerOut,
    MaterialOut,
    MaterialSkuCreate,
    MaterialSkuMergeRequest,
    MaterialSkuMergeResult,
    MaterialSkuOut,
    MaterialSkuUpdate,
    NameCreate,
    PartCreate,
    PartOut,
    PartStageCreate,
    PartUpdate,
    SkuAnalogCreate,
    SkuWithAnalogsOut,
    ThicknessCreate,
    ThicknessOut,
    ThicknessUpdate,
)
from app.services.analogs import (
    analog_sku_of,
    create_analog_link,
    get_stale_threshold_days,
    list_analog_links,
    sku_stale_days,
    sku_stock_m2,
)
from app.services.deletion_requests import request_deletion
from app.services.routes import RouteInUseError, RouteStep, apply_route
from app.services.dict_admin import find_fuzzy_duplicates
from app.services.dictionaries import (
    color_in_use,
    find_or_create_sku,
    manufacturer_in_use,
    material_in_use,
    sync_part_to_task_lines,
    thickness_in_use,
)
from app.services.film_textures import apply_texture_to_sku, search_texture_candidates

router = APIRouter(tags=["dictionaries"])

manage_dicts = require_permission("materials.manage")

_PHOTO_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def _create_name_entry(db: Session, model, payload: NameCreate):
    """Раздел про добавление значений в справочники напрямую — до этого
    материал/цвет/производитель заводились только неявно (find_or_create
    при вводе где-то ещё, например при приёмке); этот путь для случая,
    когда нужное значение хочется завести заранее, не выходя со
    "Справочников" ради формы приёмки/позиции."""
    obj = model(name=payload.name, is_active=True)
    db.add(obj)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Такое значение уже есть в справочнике")
    db.refresh(obj)
    return obj


def _update_name_entry(db: Session, model, entry_id: int, payload: DictEntryUpdate):
    obj = db.get(model, entry_id)
    if obj is None:
        raise HTTPException(404, "Значение справочника не найдено")
    if payload.name is not None:
        obj.name = payload.name
    if payload.is_active is not None:
        obj.is_active = payload.is_active
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Такое значение уже есть в справочнике")
    db.refresh(obj)
    return obj


def _duplicates_for(db: Session, model) -> list:
    entries = [(e.id, e.name) for e in db.query(model).all()]
    return find_fuzzy_duplicates(entries)


def _sku_count(db: Session, column, value_id: int) -> int:
    """Раздел про счётчики в справочнике — сколько позиций номенклатуры
    (MaterialSku) сейчас используют это значение материала/цвета/
    толщины/производителя, рядом с уже существующим in_use (та проверка
    смотрит ещё несколько таблиц ради безопасности удаления — здесь
    только позиции, ровно то, что спросил пользователь)."""
    return db.query(func.count(MaterialSku.id)).filter(column == value_id).scalar() or 0


@router.get("/materials", response_model=list[MaterialOut])
def list_materials(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[Material]:
    return db.query(Material).filter(Material.is_active).order_by(Material.name).all()


@router.get("/materials/all", response_model=list[MaterialOut])
def list_all_materials(db: Session = Depends(get_db), user=Depends(manage_dicts)) -> list[MaterialOut]:
    return [
        MaterialOut(
            id=m.id, name=m.name, is_active=m.is_active, in_use=material_in_use(db, m.id),
            sku_count=_sku_count(db, MaterialSku.material_id, m.id),
        )
        for m in db.query(Material).order_by(Material.name).all()
    ]


@router.get("/materials/duplicates", response_model=list[DuplicateCandidateOut])
def material_duplicates(db: Session = Depends(get_db), user=Depends(manage_dicts)):
    return _duplicates_for(db, Material)


@router.post("/materials", response_model=MaterialOut, status_code=status.HTTP_201_CREATED)
def create_material(payload: NameCreate, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> Material:
    return _create_name_entry(db, Material, payload)


@router.patch("/materials/{material_id}", response_model=MaterialOut)
def update_material(
    material_id: int, payload: DictEntryUpdate, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> Material:
    return _update_name_entry(db, Material, material_id, payload)


@router.delete("/materials/{material_id}", response_model=DeleteResultOut)
def delete_material(material_id: int, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> DeleteResultOut:
    """Настоящее удаление (не архив, как у MaterialSku) — раздел про чистку
    неиспользуемых записей справочника. Лёгкая справочная запись без своей
    истории событий, поэтому без ветки "заявка на удаление" для не-
    суперпользователей — уже гейтится materials.manage, как и PATCH."""
    obj = db.get(Material, material_id)
    if obj is None:
        raise HTTPException(404, "Материал не найден")
    if material_in_use(db, material_id):
        raise HTTPException(409, "Нельзя удалить — используется в позициях номенклатуры/правилах/заданиях/заявках")
    db.delete(obj)
    db.commit()
    return DeleteResultOut(deleted=True, requested=False)


@router.get("/colors", response_model=list[ColorOut])
def list_colors(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[Color]:
    return db.query(Color).filter(Color.is_active).order_by(Color.name).all()


@router.get("/colors/all", response_model=list[ColorOut])
def list_all_colors(db: Session = Depends(get_db), user=Depends(manage_dicts)) -> list[ColorOut]:
    return [
        ColorOut(
            id=c.id, name=c.name, is_active=c.is_active, in_use=color_in_use(db, c.id),
            sku_count=_sku_count(db, MaterialSku.color_id, c.id), collection=c.collection,
        )
        for c in db.query(Color).order_by(Color.name).all()
    ]


class SetCollectionIn(BaseModel):
    color_ids: list[int]
    collection: str | None = None  # пусто — убрать из коллекции


@router.post("/colors/set-collection")
def set_colors_collection(payload: SetCollectionIn, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> dict:
    """Массово отнести декоры к коллекции («Ламис») или убрать из неё."""
    name = (payload.collection or "").strip() or None
    colors = db.query(Color).filter(Color.id.in_(payload.color_ids)).all() if payload.color_ids else []
    for c in colors:
        c.collection = name
    db.commit()
    return {"updated": len(colors)}


@router.get("/colors/duplicates", response_model=list[DuplicateCandidateOut])
def color_duplicates(db: Session = Depends(get_db), user=Depends(manage_dicts)):
    return _duplicates_for(db, Color)


@router.post("/colors", response_model=ColorOut, status_code=status.HTTP_201_CREATED)
def create_color(payload: NameCreate, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> Color:
    return _create_name_entry(db, Color, payload)


@router.patch("/colors/{color_id}", response_model=ColorOut)
def update_color(
    color_id: int, payload: DictEntryUpdate, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> Color:
    return _update_name_entry(db, Color, color_id, payload)


@router.delete("/colors/{color_id}", response_model=DeleteResultOut)
def delete_color(color_id: int, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> DeleteResultOut:
    obj = db.get(Color, color_id)
    if obj is None:
        raise HTTPException(404, "Цвет не найден")
    if color_in_use(db, color_id):
        raise HTTPException(409, "Нельзя удалить — используется в позициях номенклатуры/правилах/заданиях/заявках")
    db.delete(obj)
    db.commit()
    return DeleteResultOut(deleted=True, requested=False)


@router.get("/thicknesses", response_model=list[ThicknessOut])
def list_thicknesses(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[Thickness]:
    return db.query(Thickness).filter(Thickness.is_active).order_by(Thickness.value_mm).all()


@router.get("/thicknesses/all", response_model=list[ThicknessOut])
def list_all_thicknesses(db: Session = Depends(get_db), user=Depends(manage_dicts)) -> list[ThicknessOut]:
    return [
        ThicknessOut(
            id=t.id, value_mm=t.value_mm, is_active=t.is_active, in_use=thickness_in_use(db, t.id),
            sku_count=_sku_count(db, MaterialSku.thickness_id, t.id),
        )
        for t in db.query(Thickness).order_by(Thickness.value_mm).all()
    ]


@router.post("/thicknesses", response_model=ThicknessOut, status_code=status.HTTP_201_CREATED)
def create_thickness(payload: ThicknessCreate, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> Thickness:
    obj = Thickness(value_mm=payload.value_mm, is_active=True)
    db.add(obj)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Такое значение уже есть в справочнике")
    db.refresh(obj)
    return obj


@router.patch("/thicknesses/{thickness_id}", response_model=ThicknessOut)
def update_thickness(
    thickness_id: int, payload: ThicknessUpdate, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> Thickness:
    obj = db.get(Thickness, thickness_id)
    if obj is None:
        raise HTTPException(404, "Значение справочника не найдено")
    if payload.value_mm is not None:
        obj.value_mm = payload.value_mm
    if payload.is_active is not None:
        obj.is_active = payload.is_active
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Такое значение уже есть в справочнике")
    db.refresh(obj)
    return obj


@router.delete("/thicknesses/{thickness_id}", response_model=DeleteResultOut)
def delete_thickness(thickness_id: int, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> DeleteResultOut:
    obj = db.get(Thickness, thickness_id)
    if obj is None:
        raise HTTPException(404, "Значение справочника не найдено")
    if thickness_in_use(db, thickness_id):
        raise HTTPException(409, "Нельзя удалить — используется в позициях номенклатуры/правилах/заданиях/заявках")
    db.delete(obj)
    db.commit()
    return DeleteResultOut(deleted=True, requested=False)


@router.get("/manufacturers", response_model=list[ManufacturerOut])
def list_manufacturers(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[Manufacturer]:
    return db.query(Manufacturer).filter(Manufacturer.is_active).order_by(Manufacturer.name).all()


@router.get("/manufacturers/all", response_model=list[ManufacturerOut])
def list_all_manufacturers(db: Session = Depends(get_db), user=Depends(manage_dicts)) -> list[ManufacturerOut]:
    return [
        ManufacturerOut(
            id=m.id, name=m.name, is_active=m.is_active, in_use=manufacturer_in_use(db, m.id),
            sku_count=_sku_count(db, MaterialSku.manufacturer_id, m.id),
        )
        for m in db.query(Manufacturer).order_by(Manufacturer.name).all()
    ]


@router.get("/manufacturers/duplicates", response_model=list[DuplicateCandidateOut])
def manufacturer_duplicates(db: Session = Depends(get_db), user=Depends(manage_dicts)):
    return _duplicates_for(db, Manufacturer)


@router.post("/manufacturers", response_model=ManufacturerOut, status_code=status.HTTP_201_CREATED)
def create_manufacturer(payload: NameCreate, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> Manufacturer:
    return _create_name_entry(db, Manufacturer, payload)


@router.patch("/manufacturers/{manufacturer_id}", response_model=ManufacturerOut)
def update_manufacturer(
    manufacturer_id: int, payload: DictEntryUpdate, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> Manufacturer:
    return _update_name_entry(db, Manufacturer, manufacturer_id, payload)


@router.delete("/manufacturers/{manufacturer_id}", response_model=DeleteResultOut)
def delete_manufacturer(manufacturer_id: int, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> DeleteResultOut:
    obj = db.get(Manufacturer, manufacturer_id)
    if obj is None:
        raise HTTPException(404, "Производитель не найден")
    if manufacturer_in_use(db, manufacturer_id):
        raise HTTPException(409, "Нельзя удалить — используется в позициях номенклатуры/правилах")
    db.delete(obj)
    db.commit()
    return DeleteResultOut(deleted=True, requested=False)


@router.get("/employees", response_model=list[EmployeeOut])
def list_employees(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[Employee]:
    return db.query(Employee).filter(Employee.is_active).order_by(Employee.name).all()


@router.get("/employees/all", response_model=list[EmployeeOut])
def list_all_employees(db: Session = Depends(get_db), user=Depends(manage_dicts)) -> list[Employee]:
    return db.query(Employee).order_by(Employee.name).all()


@router.get("/employees/duplicates", response_model=list[DuplicateCandidateOut])
def employee_duplicates(db: Session = Depends(get_db), user=Depends(manage_dicts)):
    return _duplicates_for(db, Employee)


@router.post("/employees", response_model=EmployeeOut, status_code=status.HTTP_201_CREATED)
def create_employee(payload: NameCreate, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> Employee:
    return _create_name_entry(db, Employee, payload)


@router.patch("/employees/{employee_id}", response_model=EmployeeOut)
def update_employee(
    employee_id: int, payload: DictEntryUpdate, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> Employee:
    return _update_name_entry(db, Employee, employee_id, payload)


# Справочник деталей (раздел про выбор детали в задание) — гейтится
# production_tasks.manage, не materials.manage: логически относится к
# производству/BOM, тем же правом уже гейтится "Модели продукции" в
# навигации. Бесхитростный CRUD не через _create_name_entry/_update_name_entry
# — у Part числовые поля сверх имени, генерик рассчитан только на name.
manage_parts = require_permission("production_tasks.manage")


def _with_stage(db: Session, parts: list[Part]) -> list[Part]:
    """Стадия позиции детали (в плёнке / без плёнки / заготовка) — для
    выбора детали: мастер п/ф не должен спутать деталь с деталью в плёнке."""
    from app.models.items import Item, ItemType
    from app.services.item_attrs import effective_stage

    item_ids = {p.item_id for p in parts if p.item_id}
    items = {i.id: i for i in db.query(Item).filter(Item.id.in_(item_ids))} if item_ids else {}
    types = {t.id: t for t in db.query(ItemType)}
    for p in parts:
        it = items.get(p.item_id)
        p.stage = effective_stage(it, types.get(it.type_id)) if it is not None else None
    return parts


@router.get("/parts", response_model=list[PartOut])
def list_parts(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[Part]:
    return _with_stage(db, db.query(Part).filter(Part.is_active).order_by(Part.name).all())


@router.get("/parts/all", response_model=list[PartOut])
def list_all_parts(db: Session = Depends(get_db), user=Depends(manage_parts)) -> list[Part]:
    return _with_stage(db, db.query(Part).order_by(Part.name).all())


@router.get("/parts/duplicates", response_model=list[DuplicateCandidateOut])
def part_duplicates(db: Session = Depends(get_db), user=Depends(manage_parts)):
    import re

    # дубль — только при тех же числах (размеры, серия, толщина): «В-9 … 610»
    # и «В-19 … 610», «… 610х2010» и «… 710х2010» — разные детали, не дубли
    nums = lambda s: sorted(re.findall(r"\d+(?:[.,]\d+)?", s.replace(",", ".")))  # noqa: E731
    # и те же слова — расхождение только в уточнениях вида плёнки: «(Дуб
    # пацифик горизонт)» = «(ПВХ Дуб Пацифик горизонт)»; «Е-10…» ≠ «В-10…»,
    # «ПЭТ Белый» ≠ «ПЭТ Бежевый»
    noise = {"пвх", "пэт", "2д", "3д", "пп", "полипропилен", "плёнка", "пленка"}

    def same_words(a: str, b: str) -> bool:
        def words(s: str) -> set[str]:
            return set(re.findall(r"[a-zа-я0-9]+(?:-[a-zа-я0-9]+)*", s.lower().replace("ё", "е")))

        return (words(a) ^ words(b)) <= noise

    parts = {p.id: p for p in db.query(Part).filter(Part.is_active.is_(True))}
    out = []
    for d in find_fuzzy_duplicates([(p.id, p.name) for p in parts.values()]):
        row = dict(d) if isinstance(d, dict) else dict(d.__dict__)
        if nums(row["a_name"]) != nums(row["b_name"]) or not same_words(row["a_name"], row["b_name"]):
            continue
        row["a_item_id"], row["b_item_id"] = parts[row["a_id"]].item_id, parts[row["b_id"]].item_id
        out.append(row)
    return out


@router.post("/parts", response_model=PartOut, status_code=status.HTTP_201_CREATED)
def create_part(payload: PartCreate, db: Session = Depends(get_db), user=Depends(manage_parts)) -> Part:
    obj = Part(
        name=payload.name,
        width_mm=payload.width_mm,
        length_m=payload.length_m,
        strip_width_mm=payload.strip_width_mm,
        area=payload.area,
        default_material_sku_id=payload.default_material_sku_id,
        min_stock_pieces=payload.min_stock_pieces,
        min_batch_pieces=payload.min_batch_pieces,
    )
    db.add(obj)
    try:
        db.flush()
        if obj.item is not None:
            obj.item.min_stock, obj.item.min_batch = payload.min_stock_pieces, payload.min_batch_pieces
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Деталь с таким названием уже есть в справочнике")
    db.refresh(obj)
    return obj


@router.patch("/parts/{part_id}", response_model=PartOut)
def update_part(part_id: int, payload: PartUpdate, db: Session = Depends(get_db), user=Depends(manage_parts)) -> Part:
    obj = db.get(Part, part_id)
    if obj is None:
        raise HTTPException(404, "Деталь не найдена")
    previous_name = obj.name
    if payload.name is not None:
        obj.name = payload.name
    if payload.width_mm is not None:
        obj.width_mm = payload.width_mm
    if payload.length_m is not None:
        obj.length_m = payload.length_m
    if payload.strip_width_mm is not None:
        obj.strip_width_mm = payload.strip_width_mm
    if "area" in payload.model_fields_set:
        # В отличие от полей выше — area можно осознанно очистить обратно
        # в "общая для всех участков" (null), поэтому здесь смотрим, было
        # ли поле явно передано в запросе, а не просто "не null".
        obj.area = payload.area
    if "default_material_sku_id" in payload.model_fields_set:
        # Тот же приём — открепить плёнку обратно (null = "подбирать по
        # тексту цвета из файла, как раньше") такое же осознанное действие,
        # как и очистка area.
        obj.default_material_sku_id = payload.default_material_sku_id
    for field in ("min_stock_pieces", "min_batch_pieces"):
        if field in payload.model_fields_set:
            setattr(obj, field, getattr(payload, field))
            # нормативы живут у позиции номенклатуры (08.10) — держим вместе
            if obj.item is not None:
                setattr(obj.item, "min_stock" if field == "min_stock_pieces" else "min_batch", getattr(payload, field))
    if payload.is_active is not None:
        obj.is_active = payload.is_active
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Деталь с таким названием уже есть в справочнике")
    db.refresh(obj)
    # Раздел про правку детали "на лету" — см. sync_part_to_task_lines:
    # тянем новые размеры сразу в ещё нетронутые строки уже созданных
    # активных заданий, не дожидаясь следующей загрузки/пересоздания.
    synced = sync_part_to_task_lines(db, obj, previous_name)
    if synced:
        db.commit()
    obj.synced_task_lines = len(synced)
    return obj


@router.put("/parts/{part_id}/stages", response_model=PartOut)
def update_part_stages(
    part_id: int, payload: list[PartStageCreate], db: Session = Depends(get_db), user=Depends(manage_parts)
) -> Part:
    """Заменить маршрут детали (порядок в списке = sequence_order). Этапы
    правятся на месте — партии и история остаются на своих этапах, см.
    services/routes.py."""
    obj = db.get(Part, part_id)
    if obj is None:
        raise HTTPException(404, "Деталь не найдена")
    try:
        apply_route(db, obj, [RouteStep(code=s.code, name=s.name, area=s.area, role=s.role, piece_rate=s.piece_rate, film_report_mode=s.film_report_mode, film_stock_source=s.film_stock_source) for s in payload])
    except RouteInUseError as e:
        db.rollback()
        raise HTTPException(409, str(e)) from e
    db.commit()
    db.refresh(obj)
    return obj


class BulkStagesIn(BaseModel):
    part_ids: list[int]
    stages: list[PartStageCreate]


class BulkStagesOut(BaseModel):
    updated: int


@router.put("/parts/stages/bulk", response_model=BulkStagesOut)
def update_parts_stages_bulk(
    payload: BulkStagesIn, db: Session = Depends(get_db), user=Depends(manage_parts)
) -> BulkStagesOut:
    """Массовая смена маршрута — одной транзакцией: применилось ко всем
    отмеченным деталям или ни к одной (с названием мешающей детали)."""
    parts = db.query(Part).filter(Part.id.in_(payload.part_ids)).all()
    if len(parts) != len(set(payload.part_ids)):
        raise HTTPException(404, "Часть деталей не найдена")
    steps = [RouteStep(code=s.code, name=s.name, area=s.area, role=s.role, piece_rate=s.piece_rate, film_report_mode=s.film_report_mode, film_stock_source=s.film_stock_source) for s in payload.stages]
    try:
        for part in parts:
            apply_route(db, part, steps)
    except RouteInUseError as e:
        db.rollback()
        raise HTTPException(409, str(e)) from e
    db.commit()
    return BulkStagesOut(updated=len(parts))


@router.post("/material-skus", response_model=MaterialSkuOut, status_code=status.HTTP_201_CREATED)
def create_material_sku(
    payload: MaterialSkuCreate,
    db: Session = Depends(get_db),
    user=Depends(require_permission("units.receive", "materials.manage")),
) -> MaterialSku:
    """Голая позиция без физической единицы (8.5 раздел бэклога доработок)
    — завести номенклатуру заранее, до фактической поставки."""
    sku = find_or_create_sku(
        db, material=payload.material, color=payload.color, thickness=payload.thickness, manufacturer=payload.manufacturer
    )
    if payload.supplier_code is not None:
        sku.supplier_code = payload.supplier_code
    if payload.native_width_mm is not None:
        sku.native_width_mm = payload.native_width_mm
    db.commit()
    db.refresh(sku)
    return sku


def _skus_query(db: Session):
    return db.query(MaterialSku).options(
        joinedload(MaterialSku.material),
        joinedload(MaterialSku.color),
        joinedload(MaterialSku.thickness),
        joinedload(MaterialSku.manufacturer),
    )


@router.get("/material-skus", response_model=list[MaterialSkuOut])
def list_material_skus(
    in_stock_only: bool = False, db: Session = Depends(get_db), user=Depends(get_current_user)
) -> list[MaterialSku]:
    """in_stock_only (раздел про нулевые позиции при выдаче) — сужает до
    позиций, у которых реально есть остаток "На хранении" прямо сейчас;
    без этого в ручном подборе на выдаче можно было выбрать позицию, у
    которой физически нечего выдавать."""
    query = _skus_query(db).filter(MaterialSku.is_active)
    if in_stock_only:
        in_stock_ids = db.query(MaterialUnit.material_sku_id).filter(MaterialUnit.status == UnitStatus.NA_KHRANENII).distinct()
        query = query.filter(MaterialSku.id.in_(in_stock_ids))
    return query.all()


@router.get("/material-skus/all", response_model=list[MaterialSkuOut])
def list_all_material_skus(db: Session = Depends(get_db), user=Depends(get_current_user)) -> list[MaterialSku]:
    """Номенклатура целиком, включая архивные (1 раздел бэклога доработок,
    пояснение по разделу 6 — это и есть каталог позиций, справочники
    материала/цвета/толщины/производителя — только его 4 составляющих)."""
    return _skus_query(db).all()


@router.patch("/material-skus/{sku_id}", response_model=MaterialSkuOut)
def update_material_sku(
    sku_id: int, payload: MaterialSkuUpdate, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> MaterialSku:
    sku = db.get(MaterialSku, sku_id)
    if sku is None:
        raise HTTPException(404, "Позиция не найдена")
    if payload.supplier_code is not None:
        sku.supplier_code = payload.supplier_code
    if payload.native_width_mm is not None:
        sku.native_width_mm = payload.native_width_mm
    if payload.is_active is not None:
        sku.is_active = payload.is_active
        if sku.is_active:
            from app.services.door_colors import sync_film_colors

            db.flush()
            sync_film_colors(db)  # вернули плёнку в учёт — вернётся и в цвета изделий
    db.commit()
    db.refresh(sku)
    return _skus_query(db).filter(MaterialSku.id == sku_id).first()


def delete_material_sku_impl(db: Session, sku: MaterialSku) -> None:
    """Раздел про удаление сущностей — позицию с историей (единицы,
    аналоги, журнал движений) удалить нельзя, только в архив: удаление
    физически стёрло бы часть учёта плёнки, а не просто убрало
    неиспользуемую карточку."""
    has_history = (
        db.query(MaterialUnit.id).filter(MaterialUnit.material_sku_id == sku.id).first() is not None
        or db.query(SkuAnalog.id).filter((SkuAnalog.sku_id == sku.id) | (SkuAnalog.analog_sku_id == sku.id)).first() is not None
        or db.query(MaterialEvent.event_id).filter(MaterialEvent.material_sku_id == sku.id).first() is not None
    )
    if has_history:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Нельзя удалить — есть история (единицы, аналоги или журнал движений). Отправьте в архив."
        )
    db.delete(sku)


@router.delete("/material-skus/{sku_id}", response_model=DeleteResultOut)
def delete_material_sku(sku_id: int, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> DeleteResultOut:
    sku = _skus_query(db).filter(MaterialSku.id == sku_id).first()
    if sku is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Позиция не найдена")
    if not user.is_superuser:
        label = f"{sku.material.name}, {sku.color.name}, {float(sku.thickness.value_mm)} мм, {sku.manufacturer.name}"
        request_deletion(db, entity_type="material_sku", entity_id=sku.id, entity_label=label, requested_by=user.id)
        db.commit()
        return DeleteResultOut(deleted=False, requested=True)
    delete_material_sku_impl(db, sku)
    db.commit()
    return DeleteResultOut(deleted=True, requested=False)


@router.post("/material-skus/{sku_id}/merge", response_model=MaterialSkuMergeResult)
def merge_material_sku(
    sku_id: int, payload: MaterialSkuMergeRequest, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> MaterialSkuMergeResult:
    """Объединение двух позиций номенклатуры, оказавшихся дублями одной и
    той же плёнки (см. MaterialSkuMergeRequest) — та же ручная процедура,
    что в этой сессии делалась точечными SQL-скриптами, теперь как функция
    приложения. Переносим остатки (MaterialUnit), журнал движений
    (MaterialEvent), ссылки деталей и BOM, алиасы плёнки, открытые заявки
    и незакрытые строки активных заданий на оставшуюся позицию; сам
    Item объединяемой SKU архивируется. Связи "аналог" (SkuAnalog) —
    аккуратно: если после переноса пара стала самоссылкой или дублирует уже
    существующую связь оставшейся позиции — просто убираем такую лишнюю
    запись, а не пытаемся создать невозможную/повторную. Объединяемая
    позиция уходит в архив (is_active=False), не удаляется — как и везде в
    проекте, где есть история (см. delete_material_sku_impl рядом)."""
    if payload.into_sku_id == sku_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Нельзя объединить позицию саму с собой")
    loser = _get_sku_or_404(db, sku_id)
    survivor = _get_sku_or_404(db, payload.into_sku_id)
    if not loser.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, "Объединяемая позиция уже в архиве")
    if not survivor.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, "Целевая позиция находится в архиве")
    if loser.material_id != survivor.material_id:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Объединять можно только позиции одного материала",
        )

    moved_units = db.query(MaterialUnit).filter(MaterialUnit.material_sku_id == loser.id).update(
        {"material_sku_id": survivor.id}, synchronize_session=False
    )
    moved_events = db.query(MaterialEvent).filter(MaterialEvent.material_sku_id == loser.id).update(
        {"material_sku_id": survivor.id}, synchronize_session=False
    )
    db.query(CuttingOperation).filter(CuttingOperation.donor_material_sku_id == loser.id).update(
        {"donor_material_sku_id": survivor.id}, synchronize_session=False
    )

    moved_parts = db.query(Part).filter(Part.default_material_sku_id == loser.id).update(
        {"default_material_sku_id": survivor.id}, synchronize_session=False
    )

    old_group = (loser.material_id, loser.color_id, loser.thickness_id)
    new_group = (survivor.material_id, survivor.color_id, survivor.thickness_id)
    updated_aliases = db.query(FilmAlias).filter(
        FilmAlias.material_id == loser.material_id,
        FilmAlias.color_id == loser.color_id,
        FilmAlias.thickness_id == loser.thickness_id,
    ).update(
        {"material_id": survivor.material_id, "color_id": survivor.color_id,
         "thickness_id": survivor.thickness_id},
        synchronize_session=False,
    )

    updated_open_requests = 0
    if old_group != new_group:
        updated_open_requests = db.query(PurchaseRequest).filter(
            PurchaseRequest.status == "open",
            PurchaseRequest.item_id.is_(None),
            PurchaseRequest.material_id == loser.material_id,
            PurchaseRequest.color_id == loser.color_id,
            PurchaseRequest.thickness_id == loser.thickness_id,
        ).update(
            {"material_id": survivor.material_id, "color_id": survivor.color_id,
             "thickness_id": survivor.thickness_id},
            synchronize_session=False,
        )

    updated_area_requests = 0
    if loser.item_id and survivor.item_id and loser.item_id != survivor.item_id:
        updated_area_requests = db.query(AreaRequest).filter(
            AreaRequest.item_id == loser.item_id,
            AreaRequest.status.in_(REQ_OPEN),
        ).update({"item_id": survivor.item_id}, synchronize_session=False)

    updated_task_lines = 0
    if old_group != new_group:
        active_lines = (
            db.query(ProductionTaskLine)
            .join(ProductionTask, ProductionTask.id == ProductionTaskLine.task_id)
            .filter(
                ProductionTask.is_active.is_(True),
                ProductionTaskLine.is_closed.is_(False),
                ProductionTaskLine.production_closed.is_(False),
                ProductionTaskLine.material_id == loser.material_id,
                ProductionTaskLine.color_id == loser.color_id,
                ProductionTaskLine.thickness_id == loser.thickness_id,
            )
            .all()
        )
        change_note = f"Плёнка {loser.display_name} → {survivor.display_name} (объединение номенклатуры)"
        for line in active_lines:
            line.material_id = survivor.material_id
            line.color_id = survivor.color_id
            line.thickness_id = survivor.thickness_id
            line.manual_changes = [*(line.manual_changes or []), change_note]
        updated_task_lines = len(active_lines)

    updated_bom_components = 0
    if loser.item_id and survivor.item_id and loser.item_id != survivor.item_id:
        updated_bom_components = db.query(ItemComponent).filter(
            ItemComponent.component_item_id == loser.item_id
        ).update({"component_item_id": survivor.item_id}, synchronize_session=False)
        archived_item = db.query(Item).filter(Item.id == loser.item_id, Item.is_active.is_(True)).update(
            {"is_active": False}, synchronize_session=False
        )
    else:
        archived_item = 0

    for link in db.query(SkuAnalog).filter((SkuAnalog.sku_id == loser.id) | (SkuAnalog.analog_sku_id == loser.id)).all():
        new_sku_id = survivor.id if link.sku_id == loser.id else link.sku_id
        new_analog_id = survivor.id if link.analog_sku_id == loser.id else link.analog_sku_id
        if new_sku_id == new_analog_id:
            db.delete(link)
            continue
        duplicate = (
            db.query(SkuAnalog.id)
            .filter(SkuAnalog.sku_id == new_sku_id, SkuAnalog.analog_sku_id == new_analog_id, SkuAnalog.id != link.id)
            .first()
        )
        if duplicate:
            db.delete(link)
        else:
            link.sku_id = new_sku_id
            link.analog_sku_id = new_analog_id
    db.flush()

    loser.is_active = False
    db.commit()
    db.refresh(survivor)
    return MaterialSkuMergeResult(
        survivor=_skus_query(db).filter(MaterialSku.id == survivor.id).first(),
        moved_units=moved_units,
        moved_events=moved_events,
        moved_parts=moved_parts,
        updated_active_task_lines=updated_task_lines,
        updated_bom_components=updated_bom_components,
        archived_items=archived_item,
        updated_aliases=updated_aliases,
        updated_open_requests=updated_open_requests,
        updated_area_requests=updated_area_requests,
    )


def _get_sku_or_404(db: Session, sku_id: int) -> MaterialSku:
    sku = _skus_query(db).filter(MaterialSku.id == sku_id).first()
    if sku is None:
        raise HTTPException(404, "Позиция не найдена")
    return sku


def _analog_entry(db: Session, link: SkuAnalog, sku_id: int, stale_threshold_days: int) -> AnalogEntryOut:
    other = analog_sku_of(link, sku_id)
    stale_days = sku_stale_days(db, other.id, stale_threshold_days)
    return AnalogEntryOut(
        link_id=link.id,
        sku=other,
        note=link.note,
        stock_m2=sku_stock_m2(db, other.id),
        is_illiquid=stale_days is not None,
        stale_days=stale_days,
    )


@router.get("/material-skus/{sku_id}/analogs", response_model=SkuWithAnalogsOut)
def get_sku_analogs(sku_id: int, db: Session = Depends(get_db), user=Depends(get_current_user)) -> SkuWithAnalogsOut:
    """Аналоги позиции с готовым сигналом неликвида (8 раздел обратной связи)
    — использует калькулятор продажника и админка номенклатуры."""
    sku = _get_sku_or_404(db, sku_id)
    threshold = get_stale_threshold_days(db)
    links = list_analog_links(db, sku_id)
    return SkuWithAnalogsOut(
        sku=sku,
        stock_m2=sku_stock_m2(db, sku_id),
        analogs=[_analog_entry(db, link, sku_id, threshold) for link in links],
    )


@router.post("/material-skus/{sku_id}/analogs", response_model=AnalogEntryOut, status_code=status.HTTP_201_CREATED)
def add_sku_analog(
    sku_id: int, payload: SkuAnalogCreate, db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> AnalogEntryOut:
    if payload.analog_sku_id == sku_id:
        raise HTTPException(400, "Позиция не может быть аналогом самой себе")
    _get_sku_or_404(db, sku_id)
    _get_sku_or_404(db, payload.analog_sku_id)
    link = create_analog_link(db, sku_id=sku_id, analog_sku_id=payload.analog_sku_id, note=payload.note)
    threshold = get_stale_threshold_days(db)
    return _analog_entry(db, link, sku_id, threshold)


@router.delete("/material-skus/{sku_id}/analogs/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_sku_analog(sku_id: int, link_id: int, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> None:
    link = db.get(SkuAnalog, link_id)
    if link is None or sku_id not in (link.sku_id, link.analog_sku_id):
        raise HTTPException(404, "Связь не найдена")
    db.delete(link)
    db.commit()


@router.post("/material-skus/{sku_id}/photo", response_model=MaterialSkuOut)
async def upload_sku_photo(
    sku_id: int, file: UploadFile = File(...), db: Session = Depends(get_db), user=Depends(manage_dicts)
) -> MaterialSku:
    """Фото плёнки на диске сервера (8 раздел обратной связи) — отдаётся
    статикой из main.py по /uploads, во внешнем хранилище нужды нет."""
    sku = db.get(MaterialSku, sku_id)
    if sku is None:
        raise HTTPException(404, "Позиция не найдена")
    ext = _PHOTO_EXTENSIONS.get(file.content_type)
    if ext is None:
        raise HTTPException(400, "Допустимы только изображения JPEG/PNG/WebP")

    upload_root = Path(settings.upload_dir) / "skus"
    upload_root.mkdir(parents=True, exist_ok=True)
    if sku.photo_path:
        (Path(settings.upload_dir) / sku.photo_path).unlink(missing_ok=True)

    relative_path = f"skus/{sku_id}_{uuid.uuid4().hex}{ext}"
    contents = await file.read()
    (Path(settings.upload_dir) / relative_path).write_bytes(contents)

    sku.photo_path = relative_path
    db.commit()
    db.refresh(sku)
    return _skus_query(db).filter(MaterialSku.id == sku_id).first()


@router.delete("/material-skus/{sku_id}/photo", response_model=MaterialSkuOut)
def delete_sku_photo(sku_id: int, db: Session = Depends(get_db), user=Depends(manage_dicts)) -> MaterialSku:
    sku = db.get(MaterialSku, sku_id)
    if sku is None:
        raise HTTPException(404, "Позиция не найдена")
    if sku.photo_path:
        (Path(settings.upload_dir) / sku.photo_path).unlink(missing_ok=True)
        sku.photo_path = None
        db.commit()
        db.refresh(sku)
    return _skus_query(db).filter(MaterialSku.id == sku_id).first()


class TextureCandidateOut(BaseModel):
    id: str
    title: str
    subtitle: str | None = None
    texture_type: str
    source_label: str
    preview_url: str
    data_base64: str | None = None
    image_url: str | None = None


class ApplyTextureRequest(BaseModel):
    image_base64: str | None = None
    image_url: str | None = None


@router.get("/material-skus/{sku_id}/texture-candidates", response_model=list[TextureCandidateOut])
def get_texture_candidates(
    sku_id: int,
    query: str | None = None,
    texture_type: str = "all",
    db: Session = Depends(get_db),
    user=Depends(manage_dicts),
) -> list[TextureCandidateOut]:
    """Возвращает список образцов текстур (гладкие soft-touch и каталожные)."""
    sku = _skus_query(db).filter(MaterialSku.id == sku_id).first()
    if sku is None:
        raise HTTPException(404, "Позиция не найдена")
    return [TextureCandidateOut(**c) for c in search_texture_candidates(sku, query=query, texture_type=texture_type)]


@router.post("/material-skus/{sku_id}/apply-texture", response_model=MaterialSkuOut)
def apply_sku_texture_endpoint(
    sku_id: int,
    payload: ApplyTextureRequest,
    db: Session = Depends(get_db),
    user=Depends(manage_dicts),
) -> MaterialSku:
    """Применяет выбранный образец текстуры (base64 или url) к карточке плёнки."""
    sku = db.get(MaterialSku, sku_id)
    if sku is None:
        raise HTTPException(404, "Позиция не найдена")
    try:
        apply_texture_to_sku(
            sku,
            upload_dir=Path(settings.upload_dir),
            image_base64=payload.image_base64,
            image_url=payload.image_url,
        )
        db.commit()
        db.refresh(sku)
        return _skus_query(db).filter(MaterialSku.id == sku_id).first()
    except Exception as e:
        raise HTTPException(400, f"Не удалось применить текстуру: {e}")

