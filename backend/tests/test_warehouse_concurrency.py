"""Concurrent warehouse operations on committed fixtures in a disposable dev schema."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.models  # register metadata
from app.api import finished_goods as fg
from app.db.base import Base
from app.db.session import engine
from app.models.areas import Area
from app.models.dictionaries import Part, PartStage
from app.models.finished_goods import FgMove, FG_RECEIPT
from app.models.items import Item, ItemComponent, ItemKind, ItemType
from app.models.part_units import PartUnit, PartUnitEvent, PartUnitStatus
from app.models.production import ProductionTask, ProductionTaskLine, ProductionTaskLineReport
from app.models.production_orders import ProductionOrder, ProductionOrderLine, ORDER_RELEASED
from app.models.users import User
from app.models.write_off_reasons import WriteOffReasonEntry
from app.services import part_units as pf
from app.services import materials, production_orders, production_reports
from app.schemas.production import ProductionTaskLineReportCreate


@pytest.fixture
def warehouse():
    if (engine.dialect.name, engine.url.host, engine.url.database) != ("postgresql", "localhost", "bdk_film"):
        pytest.skip("Requires local development PostgreSQL")
    schema = "qa_race_" + uuid4().hex
    with engine.begin() as conn:
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        Base.metadata.create_all(conn, checkfirst=False)

    isolated = create_engine(engine.url, connect_args={"options": f"-c search_path={schema}"})

    def session():
        return Session(isolated, autoflush=False, expire_on_commit=False)

    try:
        with session() as db:
            user = User(username="qa", password_hash="unused", full_name="QA", is_superuser=True)
            kind = ItemKind(code="izdelie", name="QA item", unit="pcs")
            db.add_all([WriteOffReasonEntry(code="QA", name="QA"), user, kind, ItemKind(code="pf", name="QA part", unit="pcs")])
            db.flush()
            category = ItemType(name="QA", kind_id=kind.id)
            db.add(category)
            db.flush()
            item = Item(name="QA door", kind_id=kind.id, type_id=category.id)
            order = ProductionOrder(name="QA", status=ORDER_RELEASED, created_by=user.id)
            part = Part(name="QA panel", width_mm=810, length_m=2.01)
            db.add_all([item, order, part])
            db.flush()
            line = ProductionOrderLine(order_id=order.id, item_id=item.id, quantity=10, invoice_no="QA")
            stage = PartStage(name="QA", code="qa", part_id=part.id, item_id=part.item_id, sequence_order=1)
            db.add_all([line, stage])
            db.flush()
            lot = PartUnit(part_id=part.id, stage_id=stage.id, quantity_pieces=10,
                           status=PartUnitStatus.NA_KHRANENII, created_by=user.id)
            db.add_all([lot, FgMove(item_id=item.id, order_line_id=line.id, qty=10, kind=FG_RECEIPT, user_id=user.id)])
            db.commit()
            yield session, (user.id, item.id, line.id, part.id, lot.id)
    finally:
        isolated.dispose()
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')


def parallel(monkeypatch, module, name, operation):
    reached, release, rival_started = Event(), Event(), Event()
    original = getattr(module, name)

    def pause(*args, **kwargs):
        value = original(*args, **kwargs)
        if current_thread().name.startswith("first") and not reached.is_set():
            reached.set()
            assert release.wait(10)
        return value

    def rival():
        rival_started.set()
        return operation()

    monkeypatch.setattr(module, name, pause)
    with ThreadPoolExecutor(1, thread_name_prefix="first") as first, ThreadPoolExecutor(1) as second:
        a = first.submit(operation)
        try:
            assert reached.wait(10), a.result(timeout=1)
            b = second.submit(rival)
            assert rival_started.wait(10)
            # Without serialization the competing operation can commit while
            # the first still holds the stale remainder. With it, it must wait.
            try:
                b.result(timeout=1)
            except TimeoutError:
                pass
        finally:
            release.set()
        return a.result(timeout=10), b.result(timeout=10)


def test_parallel_shipments_keep_stock_nonnegative(warehouse, monkeypatch):
    session, (user, item, line, _, _) = warehouse

    def ship():
        with session() as db:
            try:
                fg.ship(fg.ShipmentIn(invoice_no="QA", lines=[fg.ShipLineIn(order_line_id=line, qty=6)]),
                        db, db.get(User, user))
            except HTTPException as exc:
                return exc.status_code
            return 201

    outcomes = parallel(monkeypatch, fg, "balances", ship)
    with session() as db:
        balance = fg.balances(db, item_ids=[item])[0].qty
    assert (sorted(outcomes), balance) == ([201, 409], 4)


def test_parallel_pf_writeoff_conserves_pieces(warehouse, monkeypatch):
    session, (user, _, _, part, lot) = warehouse

    def write_off():
        with session() as db:
            try:
                pf.write_off_part_fifo(db, part_id=part, quantity_pieces=6, reason="QA", user_id=user)
            except ValueError:
                return False
            db.commit()
            return True

    outcomes = parallel(monkeypatch, pf, "reported_good_pieces_by_unit", write_off)
    with session() as db:
        remainder = float(db.get(PartUnit, lot).quantity_pieces)
        children = sum(float(u.quantity_pieces) for u in db.query(PartUnit).filter_by(parent_id=lot))
    assert (sum(outcomes), remainder, children) == (1, 4, 6)


def test_parallel_return_and_cancel_credit_once(warehouse, monkeypatch):
    session, (user, item, line, _, _) = warehouse
    with session() as db:
        shipment = fg.ship(fg.ShipmentIn(invoice_no="QA", lines=[fg.ShipLineIn(order_line_id=line, qty=6)]),
                           db, db.get(User, user))

    def amend():
        with session() as db:
            actor = db.get(User, user)
            if current_thread().name.startswith("first"):
                fg.return_from_customer(shipment.id, fg.ReturnIn(
                    reason="QA", lines=[fg.ReturnLineIn(order_line_id=line, qty=6)],
                ), db, actor)
                return "returned"
            fg.cancel_shipment(shipment.id, db, actor)
            return "cancelled"

    assert parallel(monkeypatch, fg, "_returned_by_line", amend) == ("returned", "cancelled")
    with session() as db:
        assert fg.balances(db, item_ids=[item])[0].qty == 10


def test_reject_duplicate_fg_count_rows(warehouse):
    session, (user, item, line, _, _) = warehouse
    with session() as db:
        row = fg.CountLineIn(item_id=item, order_line_id=line, actual_qty=7)
        with pytest.raises(HTTPException) as error:
            fg.count_fg(fg.CountIn(doc="QA", lines=[row, row]), db, db.get(User, user))
        assert error.value.status_code == 422
        assert fg.balances(db, item_ids=[item])[0].qty == 10


@pytest.mark.parametrize(("raw_name", "expected_balance"), [("QA Foam", -6), ("QA МДФ Беларусь", 0)])
def test_admin_close_and_report_with_untracked_material(warehouse, raw_name, expected_balance):
    session, (user, item, line, part, lot) = warehouse
    with session() as db:
        area = Area(code="qa", name="QA", requires_daily_plan=False)
        raw_kind = ItemKind(code="material", name="QA raw", unit="m2")
        db.add_all([area, raw_kind])
        db.flush()
        raw_type = ItemType(name="QA MDF", kind_id=raw_kind.id)
        db.add(raw_type)
        db.flush()
        raw = Item(name=raw_name, type_id=raw_type.id, kind_id=raw_kind.id)
        stage = PartStage(name="QA packing", code="pack", item_id=item, sequence_order=1, area=area.code)
        task = ProductionTask(area=area.code, created_by=user)
        db.add_all([raw, stage, task])
        db.flush()
        db.add(ItemComponent(parent_item_id=item, component_item_id=raw.id, stage_id=stage.id, qty_per_unit=2))
        part_row = db.get(Part, part)
        db.add(ItemComponent(parent_item_id=item, component_item_id=part_row.item_id, stage_id=stage.id, qty_per_unit=1))
        task_line = ProductionTaskLine(task=task, part_stage_id=stage.id, order_line_id=line,
                                       part_name=stage.name, width_mm=810, length_m=2.01, quantity_pieces=5)
        db.add(task_line)
        db.flush()

        # Administrative close retains only the already existing stock.
        production_orders.administratively_close_line(db, task_line)
        db.flush()
        assert task_line.is_closed and task_line.production_closed
        assert db.query(ProductionTaskLineReport).count() == 0
        assert db.query(FgMove).count() == 1
        assert db.query(PartUnitEvent).count() == 0
        def report():
            return production_reports.record_task_line_reports(
                db, task.id, task_line.id,
                [ProductionTaskLineReportCreate(good_pieces=3, defect_pieces=0)], db.get(User, user),
            )

        with pytest.raises(HTTPException, match="Этап закрыт"):
            report()
        task_line.is_closed = task_line.production_closed = False
        db.flush()

        # Raw material is not stocked, but a missing PF lot must still block.
        db.delete(db.get(PartUnit, lot))
        db.flush()
        with pytest.raises(HTTPException, match="QA panel") as err:
            report()
        assert err.value.status_code == 422
        assert materials.balances(db, [raw.id])[raw.id] == 0
        assert db.query(ProductionTaskLineReport).count() == 0
        assert db.query(PartUnitEvent).count() == 0
        assert db.query(FgMove).count() == 1

        pf_stage = db.query(PartStage).filter_by(part_id=part).one()
        db.add(PartUnit(part_id=part, stage_id=pf_stage.id, quantity_pieces=3,
                        status=PartUnitStatus.NA_KHRANENII, created_by=user))
        db.add(WriteOffReasonEntry(code=production_orders.PART_UNIT_AUTO_WRITE_OFF_REASON_CODE, name="Production"))
        db.flush()
        [produced] = report()
        assert float(produced.good_pieces) == 3
        assert materials.balances(db, [raw.id])[raw.id] == expected_balance
        assert db.query(FgMove).filter_by(report_id=produced.id).one().qty == 3
        assert db.query(PartUnitEvent).count() == 1


def test_untracked_bom_alternatives_follow_component_order(warehouse):
    session, (user, item, _, _, _) = warehouse
    with session() as db:
        kind = ItemKind(code="material", name="QA raw", unit="m2")
        db.add(kind)
        db.flush()
        category = ItemType(name="QA sheets", kind_id=kind.id)
        db.add(category)
        db.flush()
        first, second = (Item(name=name, type_id=category.id, kind_id=kind.id) for name in ("QA A", "QA B"))
        stage = PartStage(name="QA packing", code="pack", item_id=item, sequence_order=1)
        db.add_all([first, second, stage])
        db.flush()
        db.add_all([
            ItemComponent(parent_item_id=item, component_item_id=first.id, stage_id=stage.id,
                          qty_per_unit=2, alt_group=1, sort_order=1),
            ItemComponent(parent_item_id=item, component_item_id=second.id, stage_id=stage.id,
                          qty_per_unit=3, alt_group=1, sort_order=2),
            ItemComponent(parent_item_id=item, component_item_id=first.id, stage_id=stage.id,
                          qty_per_unit=1, sort_order=3),
        ])
        materials.manual_move(db, item=first, kind="receipt", qty=2, user_id=user)
        materials.manual_move(db, item=second, kind="receipt", qty=3, user_id=user)

        production_orders.consume_components_at_operation(db, stage=stage, area="qa", quantity=2, user_id=user)
        assert materials.balances(db, [first.id, second.id]) == {first.id: -4, second.id: 3}


def test_close_selected_line_via_api_without_movements(warehouse, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.production import manage_production
    from app.db.session import get_db
    from app.main import app
    from app.models.items import MaterialMove

    session, (user_id, _, order_line_id, part_id, lot_id) = warehouse
    with session() as db:
        area = Area(code="qa-close", name="QA close", requires_daily_plan=False)
        db.add(area)
        db.flush()
        task = ProductionTask(area=area.code, created_by=user_id)
        db.add(task)
        db.flush()
        rows = [
            ProductionTaskLine(
                task=task, part_id=part_id, order_line_id=order_line_id,
                part_name=name, width_mm=810, length_m=2.01, quantity_pieces=10,
            )
            for name in ("QA selected", "QA remaining")
        ]
        db.add_all(rows)
        db.commit()
        task_id, selected_id, remaining_id = task.id, rows[0].id, rows[1].id

    def isolated_db():
        with session() as db:
            yield db

    with session() as db:
        actor = db.get(User, user_id)
        monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
        monkeypatch.setitem(app.dependency_overrides, manage_production, lambda: actor)

        client = TestClient(app)
        url = f"/api/production-tasks/{task_id}/complete-lines"
        rejected = client.post(
            url,
            json={"lines": [
                {"line_id": selected_id, "close": True},
                {"line_id": remaining_id, "close": True, "done_pieces": 10},
            ]},
        )
        assert rejected.status_code == 422, rejected.text
        assert not db.get(ProductionTaskLine, selected_id).is_closed
        assert not db.get(ProductionTaskLine, remaining_id).is_closed
        db.expire_all()

        response = client.post(url, json={"lines": [{"line_id": selected_id, "close": True}]})
        assert response.status_code == 200, response.text
        assert response.json()["is_active"] is True

        selected = db.get(ProductionTaskLine, selected_id)
        remaining = db.get(ProductionTaskLine, remaining_id)
        assert selected.is_closed and selected.production_closed
        assert not remaining.is_closed and not remaining.production_closed

        archived = client.post(url, json={"lines": [{"line_id": remaining_id, "close": True}]})
        assert archived.status_code == 200, archived.text
        assert archived.json()["is_active"] is False
        db.refresh(remaining)
        assert remaining.is_closed and remaining.production_closed
        assert db.query(ProductionTaskLineReport).count() == 0
        assert db.query(PartUnitEvent).count() == 0
        assert db.query(MaterialMove).count() == 0
        assert db.query(FgMove).count() == 1
        assert float(db.get(PartUnit, lot_id).quantity_pieces) == 10


def test_glue_ignores_foam_balance_but_limits_shared_panels(warehouse, monkeypatch):
    from app.services import report_input_preview as preview_service

    report_input_preview = preview_service.report_input_preview

    session, (user_id, item_id, order_line_id, panel_id, lot_id) = warehouse
    with session() as db:
        area = Area(code="skleyka_shchitov", name="QA glue", requires_daily_plan=False)
        raw_kind = ItemKind(code="material", name="QA material", unit="m2")
        db.add_all([area, raw_kind])
        db.flush()
        raw_type = ItemType(name="QA materials", kind_id=raw_kind.id)
        db.add(raw_type)
        db.flush()
        foam = Item(name="QA foam 23 mm", kind_id=raw_kind.id, type_id=raw_type.id)
        stage = PartStage(name="QA glue", code="qa-glue", item_id=item_id, area=area.code, sequence_order=1)
        task = ProductionTask(area=area.code, created_by=user_id)
        db.add_all([foam, stage, task])
        db.flush()
        line = ProductionTaskLine(
            task=task, part_stage_id=stage.id, order_line_id=order_line_id, part_name="QA 563 / 187877",
            width_mm=800, length_m=2, quantity_pieces=20,
        )
        panel = db.get(Part, panel_id)
        db.add_all([
            line,
            ItemComponent(parent_item_id=item_id, component_item_id=panel.item_id, stage_id=stage.id, qty_per_unit=2),
            ItemComponent(parent_item_id=item_id, component_item_id=foam.id, stage_id=stage.id, qty_per_unit=0.57),
            ItemComponent(parent_item_id=item_id, component_item_id=foam.id, stage_id=stage.id, qty_per_unit=0.475),
        ])
        db.flush()

        preview = report_input_preview(db, [line])[line.id]
        assert preview["remaining"] == 20 and preview["available"] == 5
        assert len(preview["input_shortages"]) == 1
        assert any("QA panel" in reason and "40" in reason for reason in preview["input_shortages"])
        assert float(db.get(PartUnit, lot_id).quantity_pieces) == 10
        assert materials.balances(db, [foam.id])[foam.id] == 0
        assert db.query(ProductionTaskLineReport).count() == 0

        line.quantity_pieces = 3
        second = ProductionTaskLine(
            task=task, part_stage_id=stage.id, order_line_id=order_line_id, part_name="QA 563 second",
            width_mm=800, length_m=2, quantity_pieces=20,
        )
        db.add(second)
        db.flush()

        read_lots = preview_service.component_lot_input
        reads = []

        def count_lot_load(db, item_id, area, from_defect):
            reads.append((item_id, area, from_defect))
            return read_lots(db, item_id, area, from_defect)

        monkeypatch.setattr(preview_service, "component_lot_input", count_lot_load)
        shared = report_input_preview(db, [line, second])
        assert reads == [(panel.item_id, area.code, False)]
        assert [shared[row.id]["available"] for row in (line, second)] == [3, 2]
        assert not shared[line.id]["input_shortages"]
        assert len(shared[second.id]["input_shortages"]) == 1
        assert "QA panel" in shared[second.id]["input_shortages"][0]
        assert float(db.get(PartUnit, lot_id).quantity_pieces) == 10
        assert materials.balances(db, [foam.id])[foam.id] == 0
        assert db.query(ProductionTaskLineReport).count() == 0

        db.add(WriteOffReasonEntry(code=production_orders.PART_UNIT_AUTO_WRITE_OFF_REASON_CODE, name="Production"))
        db.flush()
        production_orders.consume_components_at_operation(
            db, stage=stage, area=area.code, quantity=3, user_id=user_id, task_id=task.id,
        )
        assert materials.balances(db, [foam.id])[foam.id] == pytest.approx(-3 * (0.57 + 0.475))
        assert float(db.get(PartUnit, lot_id).quantity_pieces) == 4


def test_mdf_north_receipt_weekly_balance_and_partial_purchase(warehouse, monkeypatch):
    from datetime import date

    from app.api import mdf_north as mdf

    monday = date(2026, 12, 14)
    sunday = date(2026, 12, 20)
    monkeypatch.setattr(mdf, "today", lambda: sunday)
    session, (user_id, *_rest) = warehouse
    with session() as db:
        user = db.get(User, user_id)
        raw_kind = ItemKind(code="material", name="Materials", unit="m2")
        db.add(raw_kind)
        db.flush()
        raw = Item(name="МДФ 6 мм Беларусь", kind_id=raw_kind.id)
        db.add(raw)
        db.flush()
        position = mdf.add_position(mdf.PositionIn(
            item_id=raw.id, width_mm=1830, length_mm=2440,
        ), db, user)["id"]
        request = mdf.add_request(mdf.RequestIn(
            position_id=position, quantity=20, need_by=sunday,
        ), db, user)["id"]

        def post(kind, quantity, day, request_id=None):
            return mdf.add_move(mdf.MoveIn(
                kind=kind, day=day, lines=[mdf.LineIn(position_id=position, quantity=quantity, request_id=request_id)],
            ), db, user)

        post("receipt", 12, monday, request)
        assert mdf.requests(db, user)[0]["status"] == "open"
        assert mdf.requests(db, user)[0]["received"] == 12
        post("receipt", 8, sunday, request)
        assert mdf.requests(db, user)[0]["status"] == "closed"
        post("issue", 7, sunday)
        assert mdf.stock(db, user)[0]["balance"] == 13
        with pytest.raises(HTTPException) as problem:
            post("issue", 14, sunday)
        assert problem.value.status_code == 409
        db.rollback()
        result = mdf.report(monday, sunday, None, db, user)
        assert [(row["used"], row["days"], row["average"]) for row in result["weeks"]] == [(7, 7, 1)]
        issue = next(row for row in result["moves"] if row["kind"] == "issue")
        mdf.reverse_move(issue["id"], mdf.ReverseIn(reason="QA"), db, user)
        assert mdf.stock(db, user)[0]["balance"] == 20
        assert mdf.report(monday, sunday, None, db, user)["weeks"][0]["used"] == 0


@pytest.mark.parametrize(("name", "manual", "expected"), [
    ("МДФ 6 мм Беларусь", None, 6),
    ("МДФ 8 мм Kastamonu", None, 8),
    ("МДФ без толщины", 10, 10),
    ("МДФ без толщины", None, None),
])
def test_mdf_position_uses_thickness_from_catalog(warehouse, name, manual, expected):
    from app.api import mdf_north as mdf
    from app.models.mdf_north import MdfPosition

    session, (user_id, *_rest) = warehouse
    with session() as db:
        user = db.get(User, user_id)
        kind = ItemKind(code="material", name="Materials", unit="m2")
        db.add(kind)
        db.flush()
        item = Item(name=name, kind_id=kind.id)
        db.add(item)
        db.flush()
        payload = mdf.PositionIn(item_id=item.id, width_mm=1830, length_mm=2440, thickness_mm=manual)
        if expected is None:
            with pytest.raises(HTTPException) as error:
                mdf.add_position(payload, db, user)
            assert error.value.status_code == 422
        else:
            position = mdf.add_position(payload, db, user)
            assert db.get(MdfPosition, position["id"]).thickness_mm == expected
