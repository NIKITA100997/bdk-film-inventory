"""Выдача плёнки без привязки к строке задания (09.12).

Штрипс, выданный на участок без строки, — такой же кусок общего рулона
участка, как штрипс чужой строки: он попадает в пул участка, засчитывается
в потребность открытых строк той же плёнки и ширины и может быть указан
мастером в отчёте. Раньше он в пул не попадал вовсе (JOIN по строке), поэтому
на проде 229 из 312 штрипсов на участках (73 %) не покрывали потребность и
отвергались в отчёте.
"""
import pytest

from app.db.session import SessionLocal
from app.models.dictionaries import Color, Manufacturer, Material, MaterialSku, Thickness
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.units import MaterialUnit, UnitStatus
from app.models.users import User

AREA = "fabrika"
FILM = "ПВХ Плёнка Без Строки Тест"
COLOR = "Белый Плёнка Без Строки Тест"


@pytest.fixture
def loose_data():
    db = SessionLocal()
    try:
        mat = db.query(Material).filter(Material.name == FILM).first()
        if not mat:
            mat = Material(name=FILM, is_active=True)
            db.add(mat)
            db.flush()

        col = db.query(Color).filter(Color.name == COLOR).first()
        if not col:
            col = Color(name=COLOR, is_active=True)
            db.add(col)
            db.flush()

        th = db.query(Thickness).filter(Thickness.value_mm == 0.18).first()
        if not th:
            th = Thickness(value_mm=0.18, is_active=True)
            db.add(th)
            db.flush()

        mfr = db.query(Manufacturer).first()
        if not mfr:
            mfr = Manufacturer(name="Завод Плёнка Без Строки Тест", is_active=True)
            db.add(mfr)
            db.flush()

        sku = (
            db.query(MaterialSku)
            .filter(
                MaterialSku.material_id == mat.id,
                MaterialSku.color_id == col.id,
                MaterialSku.thickness_id == th.id,
                MaterialSku.manufacturer_id == mfr.id,
            )
            .first()
        )
        if not sku:
            sku = MaterialSku(
                material_id=mat.id,
                color_id=col.id,
                thickness_id=th.id,
                manufacturer_id=mfr.id,
            )
            db.add(sku)
            db.flush()

        user = db.query(User).filter(User.is_superuser.is_(True)).first() or db.query(User).first()

        task = ProductionTask(
            name="Задание Плёнка Без Строки Тест",
            area=AREA,
            quantity=10,
            created_by=user.id,
            is_active=True,
        )
        db.add(task)
        db.flush()

        line = ProductionTaskLine(
            task_id=task.id,
            material_id=mat.id,
            color_id=col.id,
            thickness_id=th.id,
            quantity_pieces=10,
            width_mm=100.0,
            length_m=2.0,
            strip_width_mm=221.0,
            part_name="Добор 10",
        )
        db.add(line)
        db.flush()

        # Старые активные штрипсы на участке убираем, чтобы тест не зависел
        # от данных других прогонов.
        db.query(MaterialUnit).filter(
            MaterialUnit.area == AREA,
            MaterialUnit.status == UnitStatus.VYDAN_UCHASTKU,
        ).update({MaterialUnit.status: UnitStatus.SPISAN}, synchronize_session=False)
        db.flush()

        yield {
            "db": db,
            "user": user,
            "task": task,
            "line": line,
            "sku": sku,
        }
    finally:
        db.rollback()
        db.close()


def _make_loose_strip(d, width_mm=221.0, length_m=100.0):
    """Штрипс, выданный на участок без привязки к строке задания."""
    db = d["db"]
    strip = MaterialUnit(
        upd_number="UPD-LOOSE-%d" % width_mm,
        pallet_number="PAL-LOOSE",
        material_sku_id=d["sku"].id,
        width_mm=width_mm,
        length_m=length_m,
        status=UnitStatus.VYDAN_UCHASTKU,
        area=AREA,
        is_strip=True,
    )
    db.add(strip)
    db.flush()
    return strip


def test_loose_unit_enters_area_pool(loose_data):
    """Штрипс без строки попадает в общий рулон участка."""
    from app.services.film_pool import area_roll_pool

    d = loose_data
    strip = _make_loose_strip(d)

    pool = area_roll_pool(d["db"], AREA)
    sources = {u.id: src for u, src, _a, _r in pool["units"]}
    assert strip.id in sources
    assert sources[strip.id] is None


def test_loose_unit_preview_matches_pool_after_reissue(loose_data):
    from datetime import datetime, timedelta, timezone

    from app.services.plan_fact import film_remaining_m
    from app.api.units import return_preview
    from app.models.events import EventType
    from app.models.production import ProductionTaskLineReport
    from app.services.events import record_event

    d = loose_data
    db = d["db"]
    unit = _make_loose_strip(d, length_m=50)
    now = datetime.now(timezone.utc)
    report = dict(task_line_id=d["line"].id, material_unit_id=unit.id, reported_by=d["user"].id)
    record_event(db, unit=unit, event_type=EventType.VYDACHA_UCHASTKU, user_id=d["user"].id, occurred_at=now)
    db.add_all([
        ProductionTaskLineReport(**report, good_pieces=5, film_used_m=40, reported_at=now - timedelta(days=1)),
        ProductionTaskLineReport(**report, good_pieces=2, film_used_m=7.25, reported_at=now + timedelta(seconds=1)),
    ])
    db.flush()
    preview = return_preview(unit.id, db, d["user"])
    assert preview.expected_return_length_m == film_remaining_m(db, unit) == 42.75
    assert preview.good_pieces == 2


def test_loose_unit_covers_line_demand(loose_data):
    """Остаток штрипса без строки засчитывается в потребность открытой строки."""
    from app.api.film_issue import _area_shortfalls
    from app.services.film_pool import area_roll_pool

    d = loose_data
    line = d["line"]

    pool = area_roll_pool(d["db"], AREA)
    before = _area_shortfalls(d["db"], AREA, pool)
    assert before.get(line.id) == 20.0  # 10 шт × 2 м

    _make_loose_strip(d, length_m=100.0)

    pool = area_roll_pool(d["db"], AREA)
    after = _area_shortfalls(d["db"], AREA, pool)
    assert after.get(line.id) == 0.0


def test_loose_unit_is_borrowable_for_line(loose_data):
    """Штрипс без строки предлагается мастеру как рулон для отчёта."""
    from app.api.production import _task_borrowable_and_shortfall

    d = loose_data
    strip = _make_loose_strip(d)

    _shortfall, borrowable = _task_borrowable_and_shortfall(
        d["db"], d["task"], {}, {}, {}, None
    )
    pairs = borrowable.get(d["line"].id, [])
    ids = [u.id for u, _src in pairs]
    assert strip.id in ids
    assert all(src is None for u, src in pairs if u.id == strip.id)


@pytest.mark.parametrize("area", [AREA, "okutka_tsargovykh"])
def test_loose_unit_accepted_in_report(loose_data, area):
    """Отчёт мастера может сослаться на штрипс, выданный без строки."""
    from app.services.production_reports import build_task_line_report
    from app.schemas.production import ProductionTaskLineReportCreate

    d = loose_data
    strip = _make_loose_strip(d, length_m=50.0)
    d["task"].area = strip.area = area
    d["db"].flush()

    payload = ProductionTaskLineReportCreate(
        material_unit_id=strip.id,
        good_pieces=5.0,
        defect_pieces=0.0,
        counts_toward_line=True,
    )
    reports = build_task_line_report(d["task"].id, d["line"].id, payload, d["db"], d["user"])
    assert reports
    assert reports[0].material_unit_id == strip.id
    assert reports[0].good_pieces == 5.0


def test_report_rejects_loose_unit_of_another_area(loose_data):
    """Штрипс без строки с другого участка в отчёт не подходит."""
    from app.services.production_reports import build_task_line_report
    from app.schemas.production import ProductionTaskLineReportCreate
    from fastapi import HTTPException

    d = loose_data
    strip = _make_loose_strip(d)
    strip.area = "okutka_tsargovykh"
    d["db"].flush()

    payload = ProductionTaskLineReportCreate(
        material_unit_id=strip.id,
        good_pieces=5.0,
        defect_pieces=0.0,
        counts_toward_line=True,
    )
    with pytest.raises(HTTPException) as err:
        build_task_line_report(d["task"].id, d["line"].id, payload, d["db"], d["user"])
    assert err.value.status_code == 422


def test_report_rejects_loose_unit_of_another_film(loose_data):
    """Штрипс без строки другой плёнки в отчёт не подходит."""
    from app.services.production_reports import build_task_line_report
    from app.schemas.production import ProductionTaskLineReportCreate
    from fastapi import HTTPException
    from app.models.dictionaries import Material, MaterialSku

    d = loose_data
    db = d["db"]
    other_mat = db.query(Material).filter(Material.name == "ПВХ Другая Плёнка Тест").first()
    if not other_mat:
        other_mat = Material(name="ПВХ Другая Плёнка Тест", is_active=True)
        db.add(other_mat)
        db.flush()
    other_sku = (
        db.query(MaterialSku)
        .filter(
            MaterialSku.material_id == other_mat.id,
            MaterialSku.color_id == d["line"].color_id,
            MaterialSku.thickness_id == d["line"].thickness_id,
        )
        .first()
    )
    if not other_sku:
        other_sku = MaterialSku(
            material_id=other_mat.id,
            color_id=d["line"].color_id,
            thickness_id=d["line"].thickness_id,
            manufacturer_id=d["sku"].manufacturer_id,
        )
        db.add(other_sku)
        db.flush()

    strip = MaterialUnit(
        upd_number="UPD-LOOSE-OTHER",
        pallet_number="PAL-LOOSE",
        material_sku_id=other_sku.id,
        width_mm=221.0,
        length_m=50.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area=AREA,
        is_strip=True,
    )
    db.add(strip)
    db.flush()

    payload = ProductionTaskLineReportCreate(
        material_unit_id=strip.id,
        good_pieces=5.0,
        defect_pieces=0.0,
        counts_toward_line=True,
    )
    with pytest.raises(HTTPException) as err:
        build_task_line_report(d["task"].id, d["line"].id, payload, d["db"], d["user"])
    assert err.value.status_code == 422
