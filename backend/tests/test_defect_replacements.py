import pytest
from fastapi import HTTPException

from app.services.production_reports import build_task_line_report
from app.services.production_report_stages import previous_stage_gaps
from app.schemas.production import ProductionTaskLineReportCreate
from app.services.production_orders import administratively_close_line
from app.db.session import SessionLocal
from app.models.dictionaries import PartStage
from app.models.items import Item
from app.models.production import ProductionTask, ProductionTaskLine, ProductionTaskLineReport
from app.models.production_orders import ProductionOrder, ProductionOrderLine
from app.models.users import User
from app.services.defect_replacements import (
    check_capacity,
    held_quantities,
    launch_replacement,
    related_tasks,
    replacement_credits,
    report_replacements,
)


def test_replacement_is_linked_and_releases_held_quantity_as_good_parts_are_reported():
    with SessionLocal() as db:
        user = db.query(User).filter(User.is_superuser.is_(True)).first()
        item = db.query(Item).first()
        order = ProductionOrder(name="Проверка замены", created_by=user.id)
        db.add(order)
        db.flush()
        source = ProductionOrderLine(order_id=order.id, item_id=item.id, quantity=10)
        db.add(source)
        db.flush()

        originals = []
        for sequence, area in enumerate(("fabrika", "fabrika", "fabrika"), start=1):
            stage = PartStage(
                item_id=item.id, sequence_order=sequence + 1000,
                code=f"qa-replace-{order.id}-{sequence}", name="Операция", area=area,
            )
            db.add(stage)
            db.flush()
            task = ProductionTask(area=area, production_order_id=order.id, created_by=user.id)
            line = ProductionTaskLine(
                task=task, part_stage_id=stage.id, order_line_id=source.id,
                part_name="Панель", width_mm=810, length_m=2.01, quantity_pieces=10,
            )
            db.add(line)
            originals.append(line)
        db.flush()
        _, defective, downstream = originals
        report = ProductionTaskLineReport(
            task_line_id=defective.id, good_pieces=7, defect_pieces=3, reported_by=user.id,
        )
        db.add(report)
        db.flush()

        launch_replacement(db, report, source.id, 3, user.id)
        db.flush()
        launch_replacement(db, report, source.id, 3, user.id)
        state = report_replacements(db, report)
        assert state["remaining"] == 0
        assert len(state["replacements"]) == 1
        first_task, final_task = state["replacements"][0]["task_ids"]
        assert related_tasks(db, {defective.id}) == (None, [first_task, final_task])
        first = db.get(ProductionTask, first_task).lines[0]
        final = db.get(ProductionTask, final_task).lines[0]
        assert related_tasks(db, {final.id}) == (defective.task_id, [])
        assert held_quantities(db, {downstream.id}) == {downstream.id: 3}
        check_capacity(db, downstream, 7)
        with pytest.raises(HTTPException, match="Ожидается замена"):
            check_capacity(db, downstream, 8)
        with pytest.raises(HTTPException, match="Ожидается замена"):
            build_task_line_report(
                downstream.task_id, downstream.id,
                ProductionTaskLineReportCreate(good_pieces=8, defect_pieces=0), db, user,
            )
        with pytest.raises(HTTPException, match="Ожидается замена"):
            administratively_close_line(db, downstream)
        with pytest.raises(HTTPException, match="доступно 0"):
            check_capacity(db, final, 1)
        with pytest.raises(HTTPException, match="фактический выпуск"):
            check_capacity(db, first, 3, synthetic=True)

        db.add(ProductionTaskLineReport(task_line_id=first.id, good_pieces=3, defect_pieces=0, reported_by=user.id))
        db.flush()
        check_capacity(db, final, 2)
        db.add(ProductionTaskLineReport(task_line_id=final.id, good_pieces=2, defect_pieces=0, reported_by=user.id))
        db.flush()
        assert held_quantities(db, {downstream.id}) == {downstream.id: 1}
        with pytest.raises(HTTPException, match="Ожидается замена"):
            check_capacity(db, downstream, 0, close=True)

        db.add(ProductionTaskLineReport(task_line_id=final.id, good_pieces=1, defect_pieces=0, reported_by=user.id))
        db.flush()
        check_capacity(db, downstream, 10)
        assert replacement_credits(db, {defective.id}) == {defective.id: {source.id: 3}}
        assert defective.id not in {row.id for row, _ in previous_stage_gaps(db, downstream, 10)}
        assert downstream.quantity_pieces == 10
        db.rollback()


@pytest.mark.parametrize("film_role", [True, False])
def test_replacement_report_flow_moves_panels_and_updates_monitor(monkeypatch, film_role):
    from uuid import uuid4

    from starlette.testclient import TestClient

    from app.core.security import get_current_user
    from app.db.session import get_db
    from app.main import app
    from app.models.dictionaries import Part
    from app.models.part_units import PartUnit, PartUnitStatus
    from app.models.production_orders import ORDER_RELEASED
    from app.models.write_off_reasons import WriteOffReasonEntry

    with SessionLocal() as db:
        user = db.query(User).filter(User.is_superuser.is_(True)).first()
        reason = db.query(WriteOffReasonEntry).filter(
            WriteOffReasonEntry.is_active.is_(True),
            WriteOffReasonEntry.category.in_(("production", "general", "parts")),
        ).first()
        token = uuid4().hex[:8]
        part = Part(name=f"Тестовая панель 6х810х2010 {token}", width_mm=810, length_m=2.01)
        db.add(part)
        db.flush()
        db.get(Item, part.item_id).direction = "shield"
        order = ProductionOrder(name=f"Тест замены {token}", status=ORDER_RELEASED, created_by=user.id)
        db.add(order)
        db.flush()
        source = ProductionOrderLine(order_id=order.id, item_id=part.item_id, quantity=10)
        db.add(source)
        db.flush()

        stages = []
        original_lines = []
        area = "uchastok_membranno_vakuumnykh_pressov"
        for seq, label in enumerate(("Подготовка", "Ламинация (прессы)", "Фрезеровка после ламинации"), 1):
            stage = PartStage(part_id=part.id, item_id=part.item_id, sequence_order=seq,
                              code=f"qa-{token}-{seq}", name=label, area=area, role="film" if film_role and seq == 2 else None)
            task = ProductionTask(area=area, production_order_id=order.id, created_by=user.id)
            db.add_all([stage, task])
            db.flush()
            line = ProductionTaskLine(task_id=task.id, part_id=part.id, part_stage_id=stage.id,
                                      order_line_id=source.id, part_name=part.name,
                                      width_mm=810, length_m=2.01, quantity_pieces=10)
            db.add(line)
            stages.append(stage)
            original_lines.append(line)
        db.flush()
        prep, lamination, downstream = original_lines

        def session():
            with db.begin_nested():
                yield db

        monkeypatch.setattr(db, "commit", db.flush)
        monkeypatch.setitem(app.dependency_overrides, get_db, session)
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
        client = TestClient(app)

        def send(line, good, defect=0, *, confirmed=False):
            return client.post(
                f"/api/production-tasks/{line.task_id}/lines/{line.id}/reports/batch",
                json=[{"good_pieces": good, "defect_pieces": defect,
                       "defect_reason": reason.code if defect else None, "confirmed": confirmed}],
            )

        def monitor_row(line):
            response = client.get("/api/production-monitor")
            assert response.status_code == 200, response.text
            return next(row for row in response.json()["rows"] if row["task_line_id"] == line.id)

        def success(response):
            assert response.status_code in (200, 201), response.text
            return response.json()

        success(send(prep, 10))
        rejected = success(send(lamination, 7, 3))[0]
        assert rejected["defect_pieces"] == 3
        path = f"/api/production-defects/{rejected['id']}/replacement"
        assert success(client.get(path))["remaining"] == 3
        with db.begin_nested() as alternative:
            success(send(prep, 3, confirmed=True))
            success(send(lamination, 3, confirmed=True))
            already_filled = client.post(path, json={"source_id": source.id, "quantity": 3})
            assert already_filled.status_code == 409, already_filled.text
            alternative.rollback()
        replacement = success(client.post(path, json={"source_id": source.id, "quantity": 3}))
        assert replacement["remaining"] == 0
        if film_role:
            from app.services.defect_replacements import replacement_credits
            first, = replacement["replacements"][0]["task_ids"]
            blank = db.get(ProductionTask, first).lines[0]
            assert blank.part_stage_id == prep.part_stage_id
            assert send(lamination, 3, confirmed=True).status_code >= 400
            success(send(blank, 3))
            assert not replacement_credits(db, {lamination.id})
            preview = success(client.post("/api/production-report-input-preview", json=[lamination.id]))
            assert preview[str(lamination.id)]["available"] == 3, preview
            success(send(lamination, 3, confirmed=True))
            assert send(lamination, 1, confirmed=True).status_code >= 400
            assert monitor_row(lamination)["good"] == 10
            db.rollback()
            return
        first, final = replacement["replacements"][0]["task_ids"]
        def hub_row():
            defects = success(client.get("/api/production-defects", params={"order_id": order.id}))
            return next(row for row in defects if row["report_id"] == rejected["id"])

        hub = hub_row()
        assert (hub["order_id"], hub["quantity"], hub["launched"], hub["returned"]) == (order.id, 3, 3, 0)
        assert [step["task_id"] for step in hub["replacements"][0]["steps"]] == [first, final]
        assert [step["operation"] for step in hub["replacements"][0]["steps"]] == ["Подготовка", "Ламинация (прессы)"]
        rework_id = hub["replacements"][0]["order_id"]
        assert rework_id != order.id
        rework = success(client.get(f"/api/production-orders/{rework_id}"))
        assert rework["kind"] == "rework"
        assert rework["rework_origin"] == {
            "order_id": order.id, "report_id": rejected["id"], "task_id": lamination.task_id,
        }
        assert set(rework["task_ids"]) == {first, final}
        for step in hub["replacements"][0]["steps"]:
            assert monitor_row(db.get(ProductionTaskLine, step["line_id"]))["order_id"] == rework_id
        task_route = success(client.get("/api/production-defects", params={"task_id": final}))
        step_rows = task_route[0]["replacements"][0]["steps"]
        assert [step["task_id"] for step in step_rows] == [first, final]
        assert step_rows[1]["previous_line_id"] == step_rows[0]["line_id"]
        assert task_route[0]["replacements"][0]["source_line_id"] == source.id
        first_line = db.get(ProductionTask, first).lines[0]
        final_line = db.get(ProductionTask, final).lines[0]
        assert success(client.get(f"/api/production-tasks/{lamination.task_id}/card"))["replacement_task_ids"] == [first, final]
        assert success(client.get(f"/api/production-tasks/{final}/card"))["replacement_origin_task_id"] == lamination.task_id
        assert monitor_row(downstream)["blocked_pieces"] == 3
        assert monitor_row(lamination)["rework_pending_pieces"] == 3
        source_preview = success(client.post("/api/production-report-input-preview", json=[lamination.id]))
        assert source_preview[str(lamination.id)]["available"] == 0
        denied_ordinary = send(lamination, 3, confirmed=True)
        assert denied_ordinary.status_code == 409, denied_ordinary.text
        assert monitor_row(lamination)["good"] == 7

        denied = send(downstream, 8)
        assert denied.status_code == 409, denied.text
        assert "Ожидается замена брака: 3 шт" in denied.json()["detail"]
        denied_close = client.post(f"/api/production-tasks/{downstream.task_id}/complete?close_previous_stages=true")
        assert denied_close.status_code == 409, denied_close.text

        success(send(first_line, 3))
        success(send(final_line, 2))
        assert monitor_row(downstream)["blocked_pieces"] == 1
        assert monitor_row(lamination)["good"] == 9
        assert monitor_row(lamination)["rework_pending_pieces"] == 1
        assert send(lamination, 1).status_code == 409
        assert monitor_row(lamination)["prepared_pieces"] == 0
        assert monitor_row(downstream)["prepared_pieces"] == 0
        rollback = client.post("/api/production-quick-reports", json=[
            {"task_id": downstream.task_id, "line_id": downstream.id,
             "report": {"good_pieces": 1, "defect_pieces": 0}},
            {"task_id": prep.task_id, "line_id": prep.id,
             "report": {"good_pieces": 20, "defect_pieces": 0}},
        ])
        assert rollback.status_code >= 400, rollback.text
        assert monitor_row(downstream)["good"] == 0
        assert hub_row()["returned"] == 2
        available = sum(float(unit.quantity_pieces) for unit in db.query(PartUnit).filter_by(
            part_id=part.id, stage_id=stages[-1].id, status=PartUnitStatus.VYDAN_UCHASTKU,
        ))
        assert available == 9
        preview = success(client.post("/api/production-report-input-preview", json=[downstream.id]))
        assert preview[str(downstream.id)]["available"] == 9
        success(send(downstream, 9))
        assert monitor_row(downstream)["blocked_pieces"] == 1
        success(send(final_line, 1))
        assert monitor_row(downstream)["blocked_pieces"] == 0
        assert monitor_row(lamination)["good"] == 10
        assert hub_row()["returned"] == 3
        assert send(lamination, 1).status_code == 409
        success(send(downstream, 1))
        assert monitor_row(downstream)["good"] == 10
        assert monitor_row(downstream)["prepared_pieces"] == 10
        def preparation_row():
            response = success(client.get("/api/production-monitor?prep=true"))
            return next(row for row in response["rows"] if row["task_line_id"] == downstream.id)

        assert preparation_row()["glue_available_pieces"] == 10
        from app.services.part_units import write_off_part_unit

        stock = db.query(PartUnit).filter_by(
            part_id=part.id, stage_id=stages[-1].id, status=PartUnitStatus.VYDAN_UCHASTKU,
        ).all()
        assert sum(float(lot.quantity_pieces) for lot in stock) == 10
        for lot in stock:
            write_off_part_unit(db, unit=lot, quantity_pieces=float(lot.quantity_pieces),
                                reason=reason.code, user_id=user.id)
        db.flush()
        row = preparation_row()
        assert row["glue_available_pieces"] == 0
        assert row["prepared_pieces"] == row["good"] == 10
        db.rollback()


def test_shield_panel_defect_launches_without_an_invoice_selection():
    from app.models.dictionaries import Part
    from app.models.production import ProductionTaskLineSource
    from uuid import uuid4

    with SessionLocal() as db:
        user = db.query(User).filter(User.is_superuser.is_(True)).first()
        token = uuid4().hex[:8]
        part = Part(name=f"Panel {token}", width_mm=810, length_m=2.01)
        db.add(part)
        db.flush()
        item = db.get(Item, part.item_id)
        item.direction = "shield"
        order = ProductionOrder(name=f"Shield {token}", created_by=user.id)
        db.add(order)
        db.flush()
        sources = [ProductionOrderLine(order_id=order.id, item_id=item.id, quantity=2, invoice_no=str(i))
                   for i in (1, 2)]
        db.add_all(sources)
        db.flush()

        def original(area, sequence, part_id):
            stage = PartStage(part_id=part_id, item_id=item.id, sequence_order=sequence,
                              code=f"qa-pool-{token}-{sequence}", name="Operation", area=area)
            task = ProductionTask(area=area, production_order_id=order.id, created_by=user.id)
            db.add_all([stage, task])
            db.flush()
            line = ProductionTaskLine(task_id=task.id, part_stage_id=stage.id, part_id=part_id,
                                      part_name=part.name, width_mm=810, length_m=2.01, quantity_pieces=4)
            db.add(line)
            db.flush()
            db.add_all(ProductionTaskLineSource(task_line_id=line.id, order_line_id=source.id, quantity_pieces=2)
                       for source in sources)
            report = ProductionTaskLineReport(task_line_id=line.id, good_pieces=1, defect_pieces=3, reported_by=user.id)
            db.add(report)
            db.flush()
            return report

        pooled = original("fabrika", 1, part.id)
        glued = original("skleyka_shchitov", 2, None)
        assert report_replacements(db, pooled)["pooled"] is True
        assert report_replacements(db, glued)["pooled"] is False
        with pytest.raises(HTTPException, match="Выберите исходную"):
            launch_replacement(db, glued, None, 3, user.id)
        launch_replacement(db, pooled, None, 3, user.id)
        db.flush()
        state = report_replacements(db, pooled)
        assert state["remaining"] == 0
        assert [case["quantity"] for case in state["replacements"]] == [2, 1]
        db.rollback()
