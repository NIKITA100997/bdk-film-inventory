"""Корзинный учёт плёнки на участке (09.12.2026).

Правило владельца: «выдано» = выдачи минус возвраты, расход по отчётам
мастера спрос не возвращает, новое задание подхватывает уже выданное.
Пилот — окутка царговых; остальные участки считаются построчно.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.db.session import SessionLocal
from app.models.dictionaries import Color, Manufacturer, Material, MaterialSku, Thickness
from app.models.events import EventType, MaterialEvent
from app.models.production import ProductionTask, ProductionTaskLine, ProductionTaskLineReport
from app.models.units import MaterialUnit, UnitStatus
from app.models.users import User

AREA = "okutka_tsargovykh"
FILM = "ПВХ Корзина Тест"
COLOR = "Белый Корзина Тест"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def basket_data():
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
            mfr = Manufacturer(name="Завод Корзина Тест", is_active=True)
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
            name="Задание Корзина Тест",
            area=AREA,
            quantity=100,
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
            quantity_pieces=100,
            width_mm=100.0,
            length_m=2.0,
            strip_width_mm=100.0,
            part_name="Добор Корзина",
        )
        db.add(line)
        db.flush()

        yield {"db": db, "user": user, "task": task, "line": line, "sku": sku}
    finally:
        db.rollback()
        db.close()


def _add_line(d, pieces=50.0, is_closed=False, part_name="Добор Корзина 2"):
    line = ProductionTaskLine(
        task_id=d["task"].id,
        material_id=d["line"].material_id,
        color_id=d["line"].color_id,
        thickness_id=d["line"].thickness_id,
        quantity_pieces=pieces,
        width_mm=100.0,
        length_m=2.0,
        strip_width_mm=100.0,
        part_name=part_name,
        is_closed=is_closed,
    )
    d["db"].add(line)
    d["db"].flush()
    return line


def _issue(d, length_m=100.0, line=None):
    """Штрипс, выданный на участок, с событием выдачи."""
    db = d["db"]
    unit = MaterialUnit(
        upd_number="UPD-BASKET-TEST",
        pallet_number="PAL-BASKET",
        material_sku_id=d["sku"].id,
        width_mm=100.0,
        length_m=length_m,
        status=UnitStatus.VYDAN_UCHASTKU,
        area=AREA,
        is_strip=True,
        production_task_line_id=line.id if line is not None else None,
    )
    db.add(unit)
    db.flush()
    db.add(
        MaterialEvent(
            unit_id=unit.id,
            material_sku_id=unit.material_sku_id,
            event_type=EventType.VYDACHA_UCHASTKU,
            area=AREA,
            user_id=d["user"].id,
            width_mm=unit.width_mm,
            quantity_delta_m=-float(length_m),
            production_task_line_id=unit.production_task_line_id,
            timestamp=NOW,
        )
    )
    db.flush()
    return unit


def _report(d, unit, line, good=0.0, defect=0.0):
    report = ProductionTaskLineReport(
        task_line_id=line.id,
        material_unit_id=unit.id,
        good_pieces=good,
        defect_pieces=defect,
        reported_by=d["user"].id,
        reported_at=NOW + timedelta(hours=1),
    )
    d["db"].add(report)
    d["db"].flush()
    return report


def _return(d, unit, back_m):
    """Возврат на склад — как в units.return_unit: area снимается до записи события."""
    db = d["db"]
    old = float(unit.length_m)
    unit.length_m = back_m
    unit.status = UnitStatus.NA_KHRANENII
    unit.area = None
    db.add(
        MaterialEvent(
            unit_id=unit.id,
            material_sku_id=unit.material_sku_id,
            event_type=EventType.VOZVRAT,
            area=None,
            user_id=d["user"].id,
            width_mm=unit.width_mm,
            from_length=old,
            to_length=back_m,
            quantity_delta_m=back_m - old,
            production_task_line_id=unit.production_task_line_id,
            timestamp=NOW + timedelta(hours=2),
        )
    )
    db.flush()


def _write_off(d, unit):
    """Списание с участка без возврата и без отчёта."""
    db = d["db"]
    unit.status = UnitStatus.SPISAN
    unit.area = None
    db.add(
        MaterialEvent(
            unit_id=unit.id,
            material_sku_id=unit.material_sku_id,
            event_type=EventType.SPISANIE,
            area=None,
            user_id=d["user"].id,
            width_mm=unit.width_mm,
            quantity_delta_m=-float(unit.length_m),
            production_task_line_id=unit.production_task_line_id,
            timestamp=NOW + timedelta(hours=2),
        )
    )
    db.flush()


def _basket(d):
    from app.services.film_baskets import area_baskets

    for basket in area_baskets(d["db"], AREA):
        if any(line.line_id == d["line"].id for line in basket.lines):
            return basket
    raise AssertionError("корзина со строкой теста не найдена")


def test_basket_accounting_only_on_pilot_area():
    from app.services.film_baskets import basket_accounting_enabled

    assert basket_accounting_enabled(AREA) is True
    assert basket_accounting_enabled("fabrika") is False
    assert basket_accounting_enabled(None) is False


def test_unit_on_area_counts_as_issued(basket_data):
    d = basket_data
    _issue(d, length_m=100.0, line=d["line"])

    basket = _basket(d)
    assert basket.need_m == 200.0  # 100 шт × 2 м
    assert basket.issued_m == 100.0
    assert basket.consumed_m == 0.0
    assert basket.on_area_m == 100.0
    assert basket.to_issue_m == 100.0


def test_consumption_does_not_reopen_demand(basket_data):
    """Расход по отчётам спрос не возвращает: довыдача не растёт."""
    d = basket_data
    unit = _issue(d, length_m=100.0, line=d["line"])
    _report(d, unit, d["line"], good=30.0)  # 30 шт × 2 м = 60 м

    basket = _basket(d)
    assert basket.issued_m == 100.0
    assert basket.consumed_m == 60.0
    assert basket.on_area_m == 40.0
    assert basket.to_issue_m == 100.0


def test_return_is_subtracted_from_issued(basket_data):
    """Выдано = выдачи минус возвраты: возврат снова открывает довыдачу."""
    d = basket_data
    unit = _issue(d, length_m=100.0, line=d["line"])
    _return(d, unit, back_m=40.0)

    basket = _basket(d)
    assert basket.issued_m == 60.0
    assert basket.on_area_m == 0.0
    assert basket.consumed_m == 0.0
    assert basket.to_issue_m == 200.0  # отчётов нет — покрывать нечем


def test_return_keeps_part_covered_by_reports(basket_data):
    d = basket_data
    unit = _issue(d, length_m=100.0, line=d["line"])
    _report(d, unit, d["line"], good=30.0)  # 60 м по отчёту
    _return(d, unit, back_m=40.0)

    basket = _basket(d)
    assert basket.issued_m == 60.0
    assert basket.consumed_m == 60.0
    assert basket.consumed_outside_m == 0.0
    assert basket.to_issue_m == 140.0  # 200 − 60, покрытых отчётом


def test_return_without_lengths_counts_as_full(basket_data):
    """Возврат без метража: считаем, что вернулся весь остаток."""
    d = basket_data
    db = d["db"]
    unit = _issue(d, length_m=100.0, line=d["line"])
    unit.status = UnitStatus.NA_KHRANENII
    unit.area = None
    db.add(
        MaterialEvent(
            unit_id=unit.id,
            material_sku_id=unit.material_sku_id,
            event_type=EventType.VOZVRAT,
            area=None,
            user_id=d["user"].id,
            width_mm=unit.width_mm,
            quantity_delta_m=0,
            production_task_line_id=unit.production_task_line_id,
            timestamp=NOW + timedelta(hours=2),
        )
    )
    db.flush()

    basket = _basket(d)
    assert basket.issued_m == 0.0
    assert basket.to_issue_m == 200.0


def test_new_line_picks_up_already_issued_film(basket_data):
    """Новое задание подхватывает плёнку, выданную без строки."""
    d = basket_data
    d["line"].quantity_pieces = 50.0  # 100 м
    d["db"].flush()
    _issue(d, length_m=100.0)  # выдано вообще без строки задания
    second = _add_line(d, pieces=50.0)  # ещё 100 м

    basket = _basket(d)
    assert basket.need_m == 200.0
    assert basket.issued_m == 100.0
    assert basket.to_issue_m == 100.0
    shortfalls = {line.line_id: line.shortfall_m for line in basket.lines}
    assert round(sum(shortfalls.values()), 2) == 100.0
    assert shortfalls[second.id] == 50.0


def test_consumption_on_closed_line_is_outside_demand(basket_data):
    """Расход по закрытой строке уже ушёл на чужую потребность."""
    d = basket_data
    unit = _issue(d, length_m=100.0, line=d["line"])
    closed = _add_line(d, pieces=10.0, is_closed=True)
    _report(d, unit, closed, good=15.0)  # 30 м

    basket = _basket(d)
    assert basket.consumed_m == 30.0
    assert basket.consumed_outside_m == 30.0
    assert basket.to_issue_m == 130.0  # 200 − (100 − 30)


def test_written_off_unit_without_reports_covers_nothing(basket_data):
    """Списали без отчёта — спрос открытых строк это не покрывает."""
    d = basket_data
    unit = _issue(d, length_m=100.0, line=d["line"])
    _write_off(d, unit)

    basket = _basket(d)
    assert basket.issued_m == 100.0
    assert basket.consumed_outside_m == 100.0
    assert basket.to_issue_m == 200.0


def test_journal_shows_issue_consume_return(basket_data):
    from app.services.film_baskets import basket_journal

    d = basket_data
    unit = _issue(d, length_m=100.0, line=d["line"])
    _report(d, unit, d["line"], good=30.0)
    _return(d, unit, back_m=40.0)

    entries = basket_journal(d["db"], _basket(d))
    assert [e["kind"] for e in entries] == ["return", "consume", "issue"]  # от новых к старым
    assert [e["m"] for e in entries] == [40.0, 60.0, 100.0]


def test_area_baskets_endpoint(basket_data):
    from app.api.film_issue import film_issue_area_baskets

    d = basket_data
    _issue(d, length_m=100.0, line=d["line"])

    out = film_issue_area_baskets(area=AREA, db=d["db"], user=d["user"])
    assert out.enabled is True
    mine = next(b for b in out.baskets if any(line.line_id == d["line"].id for line in b.lines))
    assert mine.need_m == 200.0
    assert mine.issued_m == 100.0
    assert mine.to_issue_m == 100.0
    assert mine.units[0].gross_issued_m == 100.0
    assert mine.units[0].returned_m == 0.0
    assert mine.lines[0].task_id == d["task"].id


def test_basket_deficit_requires_explicit_uncovered_report(basket_data):
    from app.api.film_issue import film_issue_area_baskets

    d = basket_data
    line = d["line"]
    deficit = ProductionTaskLineReport(
        task_line_id=line.id, good_pieces=3, defect_pieces=1,
        reported_by=d["user"].id, note="Дефицит плёнки: 8.0 м",
    )
    normal = ProductionTaskLineReport(task_line_id=line.id, good_pieces=2, reported_by=d["user"].id)
    d["db"].add_all([deficit, normal])
    d["db"].flush()

    def current_basket():
        out = film_issue_area_baskets(area=AREA, db=d["db"], user=d["user"])
        return next(b for b in out.baskets if any(row.line_id == line.id for row in b.lines))

    basket = current_basket()
    assert basket.units == []
    assert basket.deficit_m == basket.lines[0].deficit_m == 8.0

    deficit.material_unit_id = _issue(d, length_m=20, line=line).id
    d["db"].flush()
    basket = current_basket()
    assert basket.deficit_m == basket.lines[0].deficit_m == 0.0


def test_area_baskets_endpoint_disabled_for_other_area(basket_data):
    from app.api.film_issue import film_issue_area_baskets

    out = film_issue_area_baskets(area="fabrika", db=basket_data["db"], user=basket_data["user"])
    assert out.enabled is False
    assert out.baskets == []


def test_journal_endpoint(basket_data):
    from app.api.film_issue import film_issue_area_basket_journal

    d = basket_data
    unit = _issue(d, length_m=100.0, line=d["line"])
    _report(d, unit, d["line"], good=30.0)
    _return(d, unit, back_m=40.0)
    basket = _basket(d)

    entries = film_issue_area_basket_journal(
        area=AREA,
        material_id=basket.spec[0],
        color_id=basket.spec[1],
        thickness_id=basket.spec[2],
        width_key=basket.width_key,
        db=d["db"],
        user=d["user"],
    )
    assert [e.kind for e in entries] == ["return", "consume", "issue"]
    assert entries[0].m == 40.0
    assert entries[0].task_id == d["task"].id
