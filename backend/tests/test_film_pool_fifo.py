import pytest
from datetime import date
from app.db.session import SessionLocal
from app.models.dictionaries import Color, Manufacturer, Material, MaterialSku, Thickness
from app.models.production import (
    ProductionLine,
    ProductionTask,
    ProductionTaskLine,
    ProductionTaskLineAssignment,
    ProductionTaskLineReport,
)
from app.models.units import MaterialUnit, UnitStatus
from app.models.users import User
from app.services.film_pool import adjust_strip_pool_stock, consume_film_strips_fifo, get_area_strip_stock


@pytest.fixture
def setup_pogonazh_data():
    connection = SessionLocal.kw['bind'].connect()
    transaction = connection.begin()
    db = SessionLocal(bind=connection, join_transaction_mode="create_savepoint")
    try:
        mat = db.query(Material).filter(Material.name == "ПВХ Погонаж Тест").first()
        if not mat:
            mat = Material(name="ПВХ Погонаж Тест", is_active=True)
            db.add(mat)
            db.flush()

        col = db.query(Color).filter(Color.name == "Белый Погонаж Тест").first()
        if not col:
            col = Color(name="Белый Погонаж Тест", is_active=True)
            db.add(col)
            db.flush()

        th = db.query(Thickness).first()
        if not th:
            th = Thickness(value_mm=0.18, is_active=True)
            db.add(th)
            db.flush()

        mfr = db.query(Manufacturer).first()
        if not mfr:
            mfr = Manufacturer(name="Завод Погонаж Тест", is_active=True)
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

        user = db.query(User).first()
        if not user:
            user = User(
                username="master_pogonazh",
                full_name="Мастер Погонажа",
                role_id="master",
                is_active=True,
            )
            db.add(user)
            db.flush()

        task = ProductionTask(
            name="Задание Добор Тест 100",
            area="fabrika",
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
            length_m=2.0,  # 2 метра на одну штуку
            strip_width_mm=221.0,  # точная ширина штрипса 221 мм
            part_name="Добор 100",
        )
        db.add(line)
        db.flush()

        # Списываем старые активные штрипсы на участке, чтобы тесты не влияли друг на друга
        db.query(MaterialUnit).filter(
            MaterialUnit.area == "fabrika",
            MaterialUnit.status == UnitStatus.VYDAN_UCHASTKU,
        ).update({MaterialUnit.status: UnitStatus.SPISAN}, synchronize_session=False)
        db.flush()

        yield {
            "db": db,
            "material": mat,
            "color": col,
            "thickness": th,
            "sku": sku,
            "user": user,
            "task": task,
            "line": line,
        }
    finally:
        db.close()
        transaction.rollback()
        connection.close()


def test_home_warehouse_issue_follows_profile_after_site_rename(setup_pogonazh_data):
    from app.api.film_issue import film_line_states
    from app.models.areas import Area
    from app.models.sites import Site

    db, task, line = (setup_pogonazh_data[key] for key in ("db", "task", "line"))
    profile = db.get(Area, task.area)
    assert profile.film_issue_from_home
    site = db.get(Site, profile.site_id)
    assert site is not None

    def issue():
        return next(state for _, _, row, _, state in film_line_states(db, [task]) if row.id == line.id)

    assert issue().status == "site_stock"
    assert issue().to_issue_m == pytest.approx(200.0)
    site.name = f"{site.name} (QA)"
    db.flush()
    assert issue().status == "site_stock"
    assert issue().to_issue_m == pytest.approx(200.0)

    profile.film_issue_from_home = False
    db.flush()
    assert issue().status != "site_stock"


def test_factory_warehouse_fifo_and_operator_cut_are_separate(setup_pogonazh_data, monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from fastapi import HTTPException

    from app.api.film_issue import film_issue_factory_fact, film_issue_factory_fact_details
    from app.services.production_reports import build_task_line_report
    from app.services.plan_fact import line_film_deficit_pieces
    from app.api.units import cut_unit, execute_cutting_recipe, return_preview
    from app.models.areas import Area
    from app.models.dictionaries import PartStage
    from app.models.events import EventType, MaterialEvent
    from app.models.production import AUTO_CLOSE_PREVIOUS_NOTE, REPORT_CLOSE
    from app.models.sites import Site
    from app.models.storage import Rack, RackType, Warehouse
    from app.schemas.production import ProductionTaskLineReportCreate
    from app.schemas.units import CutRequest, CuttingDestination, CuttingRecipeRequest, CuttingWidthSpec
    from app.services.production_orders import COMPLETE_NOTE
    from app.services.width_analogs import equivalent_widths

    d = setup_pogonazh_data
    db, line, sku = (d[key] for key in ("db", "line", "sku"))
    user = db.query(User).filter(User.is_superuser.is_(True)).first()
    if user is None:
        user = d["user"]
        user.is_superuser = True
    warehouse = Warehouse(name="Проверка домашнего склада FIFO")
    db.add(warehouse)
    db.flush()
    site = Site(name="Проверка площадки FIFO", warehouse_id=warehouse.id)
    db.add(site)
    db.flush()
    factory = db.get(Area, "fabrika")
    factory.site_id = site.id
    db.flush()
    original = line
    line = ProductionTaskLine(
        task_id=original.task_id, material_id=original.material_id, color_id=original.color_id,
        thickness_id=original.thickness_id, quantity_pieces=original.quantity_pieces,
        width_mm=original.width_mm, length_m=original.length_m, strip_width_mm=original.strip_width_mm,
    )
    db.add(line)
    db.flush()
    assert line.film_policy_snapshot["warehouse_id"] == warehouse.id
    factory.site_id = None
    factory.film_stock_source = "area"
    factory.film_report_mode = "selected_unit"
    db.flush()
    assert line.film_policy_snapshot["stock_source"] == "area_and_home"
    assert line.film_policy_snapshot["mode"] == "fifo"
    db.add(Rack(code="TEST-FIFO-HOME", warehouse_id=warehouse.id, type=RackType.STRIP, shelf_count=5))
    shelf = MaterialUnit(
        upd_number="FIFO-ADDR", pallet_number="FIFO", material_sku_id=sku.id, width_mm=221,
        length_m=50, location_code="TEST-FIFO-HOME-01", status=UnitStatus.NA_KHRANENII, is_strip=True,
    )
    unplaced = MaterialUnit(
        upd_number="FIFO-NO-ADDR", pallet_number="FIFO", material_sku_id=sku.id, width_mm=221,
        length_m=50, status=UnitStatus.NA_KHRANENII, is_strip=True,
    )
    db.add_all([shelf, unplaced])
    db.flush()
    day = datetime.now(ZoneInfo("Europe/Moscow")).date()
    width = min(equivalent_widths(db, 221))

    def values(start=day, stop=None):
        rows = film_issue_factory_fact(start, db, user, day_to=stop)
        return next(
            ((r.good_pieces, r.normative_m, r.fifo_m, r.manual_m) for r in rows
             if (r.material_id, r.color_id, r.thickness_id, r.width_mm)
             == (sku.material_id, sku.color_id, sku.thickness_id, width)),
            (0.0, 0.0, 0.0, 0.0),
        )

    from app.api.production import create_task_line_reports_batch
    from app.services import production_reports

    valid_report = ProductionTaskLineReportCreate(good_pieces=5, defect_pieces=0)
    invalid_report = ProductionTaskLineReportCreate(good_pieces=0, defect_pieces=1)

    def observe_batch(task_id, line_id, payload, db, user):
        if payload is invalid_report:
            assert float(shelf.length_m) == 40
            assert db.query(MaterialEvent).filter_by(unit_id=shelf.id, event_type=EventType.RASKROY).count() == 1
            assert db.query(ProductionTaskLineReport).filter_by(task_line_id=line.id).count() == 1
        return build_task_line_report(task_id, line_id, payload, db, user)

    with monkeypatch.context() as patch:
        patch.setattr(production_reports, "build_task_line_report", observe_batch)
        with pytest.raises(HTTPException) as rejected_batch:
            create_task_line_reports_batch(line.task_id, line.id, [valid_report, invalid_report], db, user)
        assert rejected_batch.value.status_code == 422

    assert float(shelf.length_m) == 50
    assert not db.query(MaterialEvent).filter_by(unit_id=shelf.id, event_type=EventType.RASKROY).count()
    assert not db.query(ProductionTaskLineReport).filter_by(task_line_id=line.id).count()

    before = values()
    yesterday = day - timedelta(days=1)
    before_period = values(yesterday, day)
    payload = ProductionTaskLineReportCreate(good_pieces=5, defect_pieces=0)
    reports = build_task_line_report(line.task_id, line.id, payload, db, user)
    db.flush()
    assert sum(float(report.good_pieces) for report in reports) == 5
    assert float(shelf.length_m) == 40
    assert return_preview(shelf.id, db, user).expected_return_length_m == 40
    assert float(unplaced.length_m) == 50

    existing_stages = db.query(PartStage).filter_by(item_id=sku.item_id).all()
    next_order = max((stage.sequence_order for stage in existing_stages), default=0) + 1
    stage = PartStage(item_id=sku.item_id, sequence_order=next_order, code="test-factory", name="Тест Фабрика", area="fabrika")
    db.add(stage)
    db.flush()
    operation_line = ProductionTaskLine(
        task_id=line.task_id, material_id=line.material_id, color_id=line.color_id, thickness_id=line.thickness_id,
        quantity_pieces=line.quantity_pieces, width_mm=line.width_mm, length_m=line.length_m,
        strip_width_mm=line.strip_width_mm, part_stage_id=stage.id,
    )
    db.add(operation_line)
    db.flush()
    with pytest.raises(HTTPException) as rejected:
        build_task_line_report(
            line.task_id, operation_line.id, payload.model_copy(update={"film_used_m": 3}), db, user
        )
    assert rejected.value.status_code == 422
    assert float(shelf.length_m) == 40
    reports = build_task_line_report(line.task_id, operation_line.id, payload, db, user)
    assert operation_line.film_policy_snapshot["mode"] == "separate_cut"
    stage.film_report_mode = "fifo"
    stage.film_stock_source = "area_and_home"
    factory.site_id = site.id
    db.flush()
    assert operation_line.film_policy_snapshot["mode"] == "separate_cut"
    new_operation_line = ProductionTaskLine(
        task_id=line.task_id, part_stage_id=stage.id, material_id=line.material_id, color_id=line.color_id,
        thickness_id=line.thickness_id, quantity_pieces=line.quantity_pieces, width_mm=line.width_mm,
        length_m=line.length_m, strip_width_mm=line.strip_width_mm,
    )
    db.add(new_operation_line)
    db.flush()
    assert new_operation_line.film_policy_snapshot["mode"] == "fifo"
    assert new_operation_line.film_policy_snapshot["stock_source"] == "area_and_home"
    assert new_operation_line.film_policy_snapshot["warehouse_id"] == warehouse.id
    assert reports[0].material_unit_id is None
    assert line_film_deficit_pieces(db, [operation_line.id]).get(operation_line.id, 0) == 0
    assert float(shelf.length_m) == 40
    from app.models.cutting_operations import CuttingOperation
    from app.services import warehouse_cutting

    original_split = warehouse_cutting.split_lengthwise_multi
    headers = db.query(CuttingOperation).filter_by(donor_unit_id=shelf.id)
    movements = db.query(MaterialEvent).filter_by(unit_id=shelf.id, event_type=EventType.RASKROY)
    header_count, movement_count = headers.count(), movements.count()

    def inspect_before_rejected_split(donor, widths):
        db.flush()
        assert float(donor.length_m) == 33
        assert donor.location_code == "TEST-FIFO-HOME-02"
        assert headers.count() == header_count + 1
        assert movements.count() == movement_count + 1
        return original_split(donor, widths)

    monkeypatch.setattr(db, "commit", db.flush)
    with monkeypatch.context() as patch:
        patch.setattr(warehouse_cutting, "split_lengthwise_multi", inspect_before_rejected_split)
        with pytest.raises(HTTPException) as rejected_cut:
            execute_cutting_recipe(
                CuttingRecipeRequest(
                    donor_unit_id=shelf.id, length_precut_m=7,
                    length_destination=CuttingDestination(kind="discard", location_code="TEST-FIFO-HOME-02"),
                    width_cuts=[CuttingWidthSpec(width_mm=500, destination=CuttingDestination(kind="keep"))],
                ),
                db,
                user,
            )
        assert rejected_cut.value.status_code == 422
    assert float(shelf.length_m) == 40
    assert shelf.location_code == "TEST-FIFO-HOME-01"
    assert headers.count() == header_count
    assert movements.count() == movement_count

    execute_cutting_recipe(
        CuttingRecipeRequest(
            donor_unit_id=shelf.id, length_precut_m=7,
            length_destination=CuttingDestination(kind="discard", location_code="TEST-FIFO-HOME-02"),
        ),
        db,
        user,
    )
    events = db.query(MaterialEvent).filter_by(unit_id=shelf.id, event_type=EventType.RASKROY).order_by(MaterialEvent.event_id).all()
    assert [(float(e.quantity_delta_m), e.area, e.production_task_line_id) for e in events] == [
        (-10, "fabrika", line.id), (-7, "fabrika", None),
    ]
    assert float(shelf.length_m) == 33
    assert shelf.location_code == "TEST-FIFO-HOME-02"
    assert (events[-1].from_cell, events[-1].to_cell) == ("TEST-FIFO-HOME-01", "TEST-FIFO-HOME-02")
    def fact_delta():
        return tuple(round(after - initial, 2) for after, initial in zip(values(), before))

    administrative_reports = [
        ProductionTaskLineReport(
            task_line_id=operation_line.id, good_pieces=100, defect_pieces=0,
            reported_by=user.id, kind=kind, note=note,
        )
        for kind, note in ((REPORT_CLOSE, None), (None, COMPLETE_NOTE), (None, AUTO_CLOSE_PREVIOUS_NOTE))
    ]
    db.add_all(administrative_reports)
    db.flush()
    assert fact_delta() == (10, 20, 10, 7)
    # Старый раскрой без area восстанавливается по адресу в заголовке операции.
    events[-1].area = None
    db.flush()
    assert fact_delta() == (10, 20, 10, 7)

    events[-1].timestamp -= timedelta(days=1)
    db.flush()
    assert fact_delta() == (10, 20, 10, 0)
    assert tuple(round(after - initial, 2) for after, initial in zip(values(yesterday, day), before_period)) == (
        10, 20, 10, 7,
    )

    entries = film_issue_factory_fact_details(
        yesterday, sku.material_id, sku.color_id, width, db, user,
        thickness_id=sku.thickness_id, day_to=day,
    )
    for_unit = {(entry.kind, entry.id): entry.used_m for entry in entries if entry.unit_id == shelf.id}
    assert sorted(for_unit.values()) == [7, 10]
    assert ("cut", events[0].event_id) not in for_unit
    assert ("cut", events[1].event_id) in for_unit
    assert {entry.id for entry in entries if entry.kind == "report"}.isdisjoint(
        report.id for report in administrative_reports
    )
    assert any(entry.kind == "report" and entry.id == reports[0].id and entry.used_m == 0 for entry in entries)

    issued = MaterialUnit(
        upd_number="QA-RETURN-HOME", pallet_number="FIFO", material_sku_id=sku.id, width_mm=221,
        length_m=20, status=UnitStatus.VYDAN_UCHASTKU, area="fabrika", is_strip=True,
    )
    db.add(issued)
    db.flush()
    assert return_preview(issued.id, db, user).home_warehouse_id == warehouse.id
    assert return_preview(shelf.id, db, user).home_warehouse_id is None

    cut_unit(shelf.id, CutRequest(cut_length_m=3, remainder_location="TEST-FIFO-HOME-03"), db, user)
    direct_cut = db.query(MaterialEvent).filter_by(unit_id=shelf.id, event_type=EventType.RASKROY).order_by(
        MaterialEvent.event_id.desc()
    ).first()
    assert (direct_cut.from_cell, direct_cut.to_cell, direct_cut.area) == (
        "TEST-FIFO-HOME-02", "TEST-FIFO-HOME-03", "fabrika",
    )
    direct_cut.area = None
    db.flush()
    assert fact_delta() == (10, 20, 10, 3)
    # An address for the remainder only cannot identify the originating warehouse.
    direct_cut.from_cell = None
    db.flush()
    assert fact_delta() == (10, 20, 10, 0)

    operation_report = build_task_line_report(
        line.task_id, new_operation_line.id, payload.model_copy(update={"good_pieces": 1}), db, user
    )
    assert operation_report[0].material_unit_id == shelf.id
    assert float(shelf.length_m) == 28
    assert fact_delta() == (11, 22, 12, 0)


def test_film_strip_multi_rollover_fifo(setup_pogonazh_data):
    """Штрипс #1 (50м) + Штрипс #2 (100м). Нужно 120м (60 шт х 2м).
    Штрипс #1 должен списаться в 0 (SPISAN, 25 шт),
    Штрипс #2 должен покрыть остаток 70м (35 шт) и остаться с 30м."""
    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    line = d["line"]
    user = d["user"]

    strip1 = MaterialUnit(
        upd_number="UPD-POG-1",
        pallet_number="PAL-1",
        material_sku_id=sku.id,
        width_mm=221.0,
        length_m=50.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area="fabrika",
        is_strip=True,
    )
    strip2 = MaterialUnit(
        upd_number="UPD-POG-2",
        pallet_number="PAL-2",
        material_sku_id=sku.id,
        width_mm=221.0,
        length_m=100.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area="fabrika",
        is_strip=True,
    )
    db_session = db
    db_session.add_all([strip1, strip2])
    db_session.flush()

    stock_m, count = get_area_strip_stock(db_session, "fabrika", line)
    assert stock_m == 150.0
    assert count == 2

    allocs = consume_film_strips_fifo(
        db_session,
        line=line,
        area="fabrika",
        good_pieces=60,
        defect_pieces=0,
        user_id=user.id,
    )

    assert len(allocs) == 2
    assert allocs[0].material_unit_id == strip1.id
    assert allocs[0].good_pieces == 25.0
    assert allocs[0].meters == 50.0
    assert not allocs[0].is_deficit

    assert allocs[1].material_unit_id == strip2.id
    assert allocs[1].good_pieces == 35.0
    assert allocs[1].meters == 70.0
    assert not allocs[1].is_deficit

    assert strip1.status == UnitStatus.SPISAN
    assert strip2.status == UnitStatus.VYDAN_UCHASTKU


def test_film_strip_deficit_insufficient_stock(setup_pogonazh_data):
    """Штрипс #1 (30м). Нужно 50м (25 шт х 2м).
    30м списываются со штрипса #1 (15 шт, SPISAN),
    а 20м (10 шт) фиксируются как дефицит без 422 ошибки."""
    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    line = d["line"]
    user = d["user"]

    strip1 = MaterialUnit(
        upd_number="UPD-POG-DEF-1",
        pallet_number="PAL-1",
        material_sku_id=sku.id,
        width_mm=221.0,
        length_m=30.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area="fabrika",
        is_strip=True,
    )
    db_session = db
    db_session.add(strip1)
    db_session.flush()

    allocs = consume_film_strips_fifo(
        db_session,
        line=line,
        area="fabrika",
        good_pieces=25,
        defect_pieces=0,
        user_id=user.id,
    )

    assert len(allocs) == 2
    assert allocs[0].material_unit_id == strip1.id
    assert allocs[0].good_pieces == 15.0
    assert allocs[0].meters == 30.0
    assert not allocs[0].is_deficit
    assert strip1.status == UnitStatus.SPISAN

    assert allocs[1].material_unit_id is None
    assert allocs[1].good_pieces == 10.0
    assert allocs[1].meters == 20.0
    assert allocs[1].is_deficit


def test_film_strip_zero_stock_deficit(setup_pogonazh_data):
    """На участке 0 штрипсов. Списание 10 шт (20м) проходит как дефицит."""
    d = setup_pogonazh_data
    db = d["db"]
    line = d["line"]
    user = d["user"]

    allocs = consume_film_strips_fifo(
        db,
        line=line,
        area="fabrika",
        good_pieces=10,
        defect_pieces=0,
        user_id=user.id,
    )

    assert len(allocs) == 1
    assert allocs[0].material_unit_id is None
    assert allocs[0].good_pieces == 10.0
    assert allocs[0].meters == 20.0
    assert allocs[0].is_deficit


def test_film_strip_exact_width_matching(setup_pogonazh_data):
    """Штрипс 300мм на участке не должен списываться под строку с шириной 221мм."""
    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    line = d["line"]
    user = d["user"]

    strip_wrong_width = MaterialUnit(
        upd_number="UPD-POG-300",
        pallet_number="PAL-300",
        material_sku_id=sku.id,
        width_mm=300.0,
        length_m=100.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area="fabrika",
        is_strip=True,
    )
    db.add(strip_wrong_width)
    db.flush()

    allocs = consume_film_strips_fifo(
        db,
        line=line,
        area="fabrika",
        good_pieces=10,
        defect_pieces=0,
        user_id=user.id,
    )

    assert len(allocs) == 1
    assert allocs[0].is_deficit
    assert strip_wrong_width.status == UnitStatus.VYDAN_UCHASTKU


def test_report_endpoint_fifo_integration(setup_pogonazh_data):
    """Проверка полного сквозного отчёта через build_task_line_report."""
    from app.services.production_reports import build_task_line_report
    from app.services.plan_fact import line_film_deficit_pieces
    from app.schemas.production import ProductionTaskLineReportCreate

    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    line = d["line"]
    task = d["task"]
    user = d["user"]

    pline = db.query(ProductionLine).filter(ProductionLine.area == "fabrika").first()
    if not pline:
        pline = ProductionLine(area="fabrika", name="Линия Тест Фабрика", is_active=True)
        db.add(pline)
        db.flush()

    # Добавляем распределение по дням для строки задания
    assignment = ProductionTaskLineAssignment(
        task_line_id=line.id,
        line_id=pline.id,
        date=date.today(),
        quantity_pieces=100,
        employee_names="Оператор Тест",
        created_by=user.id,
    )
    db.add(assignment)
    db.flush()

    strip = MaterialUnit(
        upd_number="UPD-INT-1",
        pallet_number="PAL-INT-1",
        material_sku_id=sku.id,
        width_mm=221.0,
        length_m=30.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area="fabrika",
        is_strip=True,
    )
    db.add(strip)
    db.flush()

    # Мастер шлёт отчёт на 20 шт (40м плёнки), material_unit_id=None
    payload = ProductionTaskLineReportCreate(
        assignment_id=assignment.id,
        material_unit_id=None,
        good_pieces=20.0,
        defect_pieces=0.0,
        counts_toward_line=True,
    )
    reports = build_task_line_report(task.id, line.id, payload, db, user)

    # 15 шт (30м) со штрипса + 5 шт (10м) дефицита
    assert len(reports) == 2
    assert reports[0].material_unit_id == strip.id
    assert reports[0].good_pieces == 15.0

    assert reports[1].material_unit_id is None
    assert reports[1].good_pieces == 5.0
    assert "Дефицит плёнки: 10.0 м" in (reports[1].note or "")

    # Проверяем агрегат дефицита
    deficits = line_film_deficit_pieces(db, [line.id])
    assert deficits.get(line.id) == 5.0

def test_film_strip_analog_width_matching(setup_pogonazh_data):
    """Проверка списания штрипса из пула по группе аналогов ширины (220мм вместо 221мм)."""
    from app.models.width_analogs import WidthAnalogGroup, WidthAnalogMember

    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    line = d["line"]  # strip_width_mm = 221.0
    user = d["user"]

    # Удаляем старые тестовые группы с этими ширинами, если были
    existing_members = db.query(WidthAnalogMember).filter(WidthAnalogMember.width_mm.in_([220.0, 221.0])).all()
    for m in existing_members:
        db.delete(m)
    db.flush()

    grp = WidthAnalogGroup(note="Тест 220-221")
    db.add(grp)
    db.flush()
    db.add(WidthAnalogMember(group_id=grp.id, width_mm=220.0))
    db.add(WidthAnalogMember(group_id=grp.id, width_mm=221.0))
    db.flush()

    # Очищаем кэш эквивалентных ширин в db.info, если есть
    if "read_cache" in db.info and "equiv_widths" in db.info["read_cache"]:
        db.info["read_cache"]["equiv_widths"].clear()

    from app.models.dictionaries import Color
    col_analog = Color(name="Уникальный Цвет Аналог", is_active=True)
    db.add(col_analog)
    db.flush()
    sku_analog = MaterialSku(material_id=d["material"].id, color_id=col_analog.id, thickness_id=d["thickness"].id, manufacturer_id=sku.manufacturer_id)
    db.add(sku_analog)
    db.flush()
    line.color_id = col_analog.id

    strip_analog = MaterialUnit(
        upd_number="UPD-ANALOG-1",
        pallet_number="PAL-ANALOG-1",
        material_sku_id=sku_analog.id,
        width_mm=220.0,
        length_m=50.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area="fabrika",
        is_strip=True,
    )
    db.add(strip_analog)
    db.flush()

    allocations = consume_film_strips_fifo(
        db,
        line=line,
        area="fabrika",
        good_pieces=10.0,
        defect_pieces=0.0,
        user_id=user.id,
    )

    from app.services.film_pool import get_area_matching_strips
    candidates = get_area_matching_strips(
        db,
        area="fabrika",
        material_id=line.material_id,
        color_id=line.color_id,
        thickness_id=line.thickness_id,
        target_width_mm=221.0,
    )
    assert any(c.id == strip_analog.id for c in candidates)

    assert len(allocations) == 1
    assert allocations[0].material_unit_id == strip_analog.id
    assert allocations[0].meters == 20.0
    assert allocations[0].is_deficit is False
    assert strip_analog.status == UnitStatus.VYDAN_UCHASTKU

def test_strip_pool_adjust_surplus_and_shortage(setup_pogonazh_data):
    """Тест локальной экспресс-инвентаризации пула: оприходование излишка и списание недостачи."""
    from app.services.film_pool import adjust_strip_pool_stock

    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    user = d["user"]

    # 1. Сверка при пустом пуле: мастер указывает, что у станка лежит 100м
    res1 = adjust_strip_pool_stock(
        db,
        area="fabrika",
        material_id=sku.material_id,
        color_id=sku.color_id,
        thickness_id=sku.thickness_id,
        target_width_mm=221.0,
        actual_meters=100.0,
        user_id=user.id,
        note="Нашлась пачка штрипса",
    )
    assert res1["ok"] is True
    assert res1["previous_meters"] == 0.0
    assert res1["actual_meters"] == 100.0
    assert res1["delta_meters"] == 100.0
    assert res1["active_units_count"] == 1

    # 2. Мастер уточняет, что фактически осталось 60м (недостача -40м)
    res2 = adjust_strip_pool_stock(
        db,
        area="fabrika",
        material_id=sku.material_id,
        color_id=sku.color_id,
        thickness_id=sku.thickness_id,
        target_width_mm=221.0,
        actual_meters=60.0,
        user_id=user.id,
        note="Замер рулеткой",
    )
    assert res2["ok"] is True
    assert res2["previous_meters"] == 100.0
    assert res2["actual_meters"] == 60.0
    assert res2["delta_meters"] == -40.0

    # 3. Полное списание в 0 (штрипсы кончились)
    res3 = adjust_strip_pool_stock(
        db,
        area="fabrika",
        material_id=sku.material_id,
        color_id=sku.color_id,
        thickness_id=sku.thickness_id,
        target_width_mm=221.0,
        actual_meters=0.0,
        user_id=user.id,
    )
    assert res3["ok"] is True
    assert res3["previous_meters"] == 60.0
    assert res3["actual_meters"] == 0.0
    assert res3["delta_meters"] == -60.0
    assert res3["active_units_count"] == 0


def test_batch_issue_rejects_units_from_another_warehouse(setup_pogonazh_data, monkeypatch):
    from fastapi import HTTPException

    from app.api.units import batch_issue_to_area
    from app.models.storage import Rack, RackType, Warehouse
    from app.schemas.units import BatchIssueToAreaRequest

    d = setup_pogonazh_data
    db = d["db"]
    origin = Warehouse(name="QA Северный для пачки")
    target = Warehouse(name="QA Фабрика для пачки")
    db.add_all([origin, target])
    db.flush()
    db.add_all([
        Rack(code="QA-BATCH-ORIGIN", warehouse_id=origin.id, type=RackType.STRIP, shelf_count=2),
        Rack(code="QA-BATCH-TARGET", warehouse_id=target.id, type=RackType.STRIP, shelf_count=2),
    ])
    from_origin, from_target = [
        MaterialUnit(
            upd_number="QA-BATCH", pallet_number="QA-BATCH", material_sku_id=d["sku"].id,
            width_mm=221, length_m=20, status=UnitStatus.NA_KHRANENII, is_strip=True,
            location_code=cell,
        )
        for cell in ("QA-BATCH-ORIGIN-01", "QA-BATCH-TARGET-01")
    ]
    db.add_all([from_origin, from_target])
    db.flush()
    monkeypatch.setattr(db, "commit", db.flush)

    mixed = BatchIssueToAreaRequest(
        area="fabrika", unit_ids=[from_origin.id, from_target.id], source_warehouse_id=origin.id,
    )
    with pytest.raises(HTTPException) as rejected:
        batch_issue_to_area(mixed, db, d["user"])
    assert rejected.value.status_code == 409
    assert from_origin.status == from_target.status == UnitStatus.NA_KHRANENII
    assert from_origin.location_code == "QA-BATCH-ORIGIN-01"

    valid = mixed.model_copy(update={"unit_ids": [from_origin.id]})
    result = batch_issue_to_area(valid, db, d["user"])
    assert result.unit_ids == [from_origin.id]
    assert from_origin.status == UnitStatus.VYDAN_UCHASTKU
    assert from_target.status == UnitStatus.NA_KHRANENII


def test_batch_issue_to_area(setup_pogonazh_data):
    """Тест массового перемещения (выдачи) пачки штрипсов со склада на участок Фабрика."""
    from unittest.mock import MagicMock
    from starlette.testclient import TestClient
    from app.core.security import get_current_user
    from app.main import app

    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    user = d["user"]

    u1 = MaterialUnit(
        upd_number="UPD-BATCH-1",
        pallet_number="PAL-BATCH",
        material_sku_id=sku.id,
        width_mm=220.0,
        length_m=100.0,
        status=UnitStatus.NA_KHRANENII,
        location_code="СЕВ-01",
        is_strip=True,
    )
    u2 = MaterialUnit(
        upd_number="UPD-BATCH-2",
        pallet_number="PAL-BATCH",
        material_sku_id=sku.id,
        width_mm=220.0,
        length_m=120.0,
        status=UnitStatus.NA_KHRANENII,
        location_code="СЕВ-02",
        is_strip=True,
    )
    db.add_all([u1, u2])
    db.flush()

    mock_user = MagicMock(spec=User)
    mock_user.id = user.id
    mock_user.is_superuser = True
    mock_user.permissions = ["units.issue", "production_tasks.manage"]

    from app.db.session import get_db
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    try:
        res = client.post(
            "/api/units/batch-issue-to-area",
            json={
                "unit_ids": [u1.id, u2.id],
                "area": "fabrika",
                "note": "Пакетная отправка Северный -> Фабрика",
            },
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["ok"] is True
        assert data["issued_count"] == 2
        assert data["total_meters"] == 220.0
        assert data["area"] == "fabrika"

        db.refresh(u1)
        db.refresh(u2)
        assert u1.status == UnitStatus.VYDAN_UCHASTKU
        assert u1.area == "fabrika"
        assert u1.location_code is None
        assert u2.status == UnitStatus.VYDAN_UCHASTKU
        assert u2.area == "fabrika"
    finally:
        app.dependency_overrides.clear()

def test_strip_pool_adjust_api_endpoint(setup_pogonazh_data):
    """Тест эндпоинта POST /api/production/strip-pool/adjust."""
    from unittest.mock import MagicMock
    from starlette.testclient import TestClient
    from app.core.security import get_current_user
    from app.db.session import get_db
    from app.main import app

    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    user = d["user"]

    mock_user = MagicMock(spec=User)
    mock_user.id = user.id
    mock_user.is_superuser = True
    mock_user.permissions = ["production_tasks.manage"]

    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    try:
        res = client.post(
            "/api/production-tasks/strip-pool/adjust",
            json={
                "area": "fabrika",
                "material_id": sku.material_id,
                "color_id": sku.color_id,
                "thickness_id": sku.thickness_id,
                "target_width_mm": 221.0,
                "actual_meters": 75.0,
                "note": "API тест сверки",
            },
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["ok"] is True
        assert data["actual_meters"] == 75.0
    finally:
        app.dependency_overrides.clear()


def test_strip_pool_adjust_clears_overdraft_deficit(setup_pogonazh_data):
    """Сверка остатка пула штрипсов автоматически покрывает и обнуляет дефицит (овердрафт)."""
    from app.models.production import ProductionTaskLineReport
    from app.services.plan_fact import line_film_deficit_pieces

    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    line = d["line"]
    user = d["user"]

    # 1. Генерируем списание в дефицит (на участке 0 штрипсов)
    allocs = consume_film_strips_fifo(
        db,
        line=line,
        area="fabrika",
        good_pieces=5,
        defect_pieces=0,
        user_id=user.id,
    )
    assert len(allocs) == 1
    assert allocs[0].is_deficit is True
    assert allocs[0].material_unit_id is None

    rep = ProductionTaskLineReport(
        task_line_id=line.id,
        material_unit_id=allocs[0].material_unit_id,
        good_pieces=allocs[0].good_pieces,
        defect_pieces=allocs[0].defect_pieces,
        counts_toward_line=True,
        reported_by=user.id,
        note=f"Дефицит плёнки: {allocs[0].meters:.1f} м (нет штрипса на участке)",
    )
    db.add(rep)
    db.flush()

    # До сверки: дефицит 5 шт
    def_before = line_film_deficit_pieces(db, [line.id]).get(line.id, 0.0)
    assert def_before == 5.0

    # 2. Мастер выполняет экспресс-инвентаризацию пула: фактически 50 метров
    res = adjust_strip_pool_stock(
        db,
        area="fabrika",
        material_id=sku.material_id,
        color_id=sku.color_id,
        thickness_id=sku.thickness_id,
        target_width_mm=221.0,
        actual_meters=50.0,
        user_id=user.id,
        note="Сверка пула мастером",
    )
    assert res["ok"] is True
    # Из фактических 50 м вычтен ранее накопленный расход (5 деталей × 2 м).
    assert res["actual_meters"] == 40.0

    # 3. После сверки: дефицит обнулён (0 шт), отчёт привязан к оприходованному юниту
    def_after = line_film_deficit_pieces(db, [line.id]).get(line.id, 0.0)
    assert def_after == 0.0

    db.refresh(rep)
    assert rep.material_unit_id is not None
    assert "Покрыто сверкой пула" in rep.note or "Покрыто инвентаризацией" in rep.note


def test_film_issue_mobile_queue_serialization(setup_pogonazh_data):
    """Очередь выдачи плёнки сериализуется без ошибок даже при наличии выданных рулонов и назначений."""
    from datetime import date
    from app.api.film_issue import film_issue_mobile_queue
    from app.models.production import ProductionLine, ProductionTaskLineAssignment
    from app.models.units import MaterialUnit, UnitStatus

    d = setup_pogonazh_data
    db = d["db"]
    task = d["task"]
    line = d["line"]
    user = d["user"]

    # Создаём и привязываем выданный рулон к строке
    u1 = MaterialUnit(
        upd_number="TEST-UPD-1",
        pallet_number="TEST-PALLET-1",
        material_sku_id=d["sku"].id,
        width_mm=221.0,
        length_m=100.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area=task.area,
        is_strip=True,
        production_task_line_id=line.id,
    )
    db.add(u1)
    db.flush()

    # Создаём производственную линию и назначение
    pline = ProductionLine(area="fabrika", name="Линия 1")
    db.add(pline)
    db.flush()

    assign = ProductionTaskLineAssignment(
        task_line_id=line.id,
        line_id=pline.id,
        date=date.today(),
        employee_names="Иванов И.И.",
        quantity_pieces=10.0,
        created_by=user.id,
    )
    db.add(assign)
    db.flush()

    # Вызываем эндпоинт
    queue = film_issue_mobile_queue(db, user)
    assert len(queue) >= 1
    found_task = next((t for t in queue if t.id == task.id), None)
    assert found_task is not None
    assert len(found_task.lines) >= 1
    found_line = next((l for l in found_task.lines if l.id == line.id), None)
    assert found_line is not None
    assert len(found_line.issued_units) >= 1
    assert found_line.issued_units[0].id == u1.id
    assert len(found_line.assignments) >= 1
    assert found_line.assignments[0].id == assign.id


def test_fifo_consumption_for_cut_on_site_area(setup_pogonazh_data):
    """Участок с ручной резкой (film_cut_on_site): рулон полной ширины (например, 1400мм)
    списывается по FIFO для деталей любой ширины без требования точного штрипса."""
    d = setup_pogonazh_data
    db = d["db"]
    sku = d["sku"]
    user = d["user"]
    line = d["line"]

    # Создаём участок с флагом film_cut_on_site
    from app.models.areas import Area
    press_area = Area(code="press_manual", name="Пресс / Ручная резка", is_active=True, film_cut_on_site=True)
    db.merge(press_area)
    task = ProductionTask(name="Тест резки на участке", area="press_manual", quantity=100, created_by=user.id)
    db.add(task)
    db.flush()
    line = ProductionTaskLine(
        task_id=task.id, material_id=line.material_id, color_id=line.color_id,
        thickness_id=line.thickness_id, quantity_pieces=line.quantity_pieces,
        width_mm=line.width_mm, length_m=line.length_m, strip_width_mm=line.strip_width_mm,
    )
    db.add(line)
    db.flush()
    assert line.film_policy_snapshot["cut_on_site"] is True

    # Рулон полной ширины 1400 мм на этом участке
    wide_roll = MaterialUnit(
        material_sku_id=sku.id,
        upd_number="UPD-PRESS-1",
        pallet_number="PALLET-PRESS-1",
        length_m=50.0,
        width_mm=1400.0,
        status=UnitStatus.VYDAN_UCHASTKU,
        area="press_manual",
    )
    db.add(wide_roll)
    db.flush()

    # Списываем 10 деталей длиной 2м (потребность 20м)
    allocs = consume_film_strips_fifo(
        db,
        line=line,
        area="press_manual",
        good_pieces=10,
        defect_pieces=0,
        user_id=user.id,
    )
    assert len(allocs) == 1
    assert allocs[0].material_unit_id == wide_roll.id
    assert allocs[0].meters == 20.0
    assert allocs[0].is_deficit is False


