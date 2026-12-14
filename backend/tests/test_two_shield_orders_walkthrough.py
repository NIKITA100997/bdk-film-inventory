"""Two-order shield-door walk-through against the dev PostgreSQL database."""
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.core.security import get_current_user
from app.db.session import SessionLocal, engine, get_db
from app.main import app
from app.models.areas import Area
from app.models.dictionaries import Part, PartStage
from app.models.items import Item, ItemComponent, ItemKind, ItemType
from app.models.part_units import PartUnit
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.production_orders import ORDER_RELEASED, ProductionOrder, ProductionOrderLine
from app.models.sites import Site
from app.models.users import User
from app.models.write_off_reasons import WriteOffReasonEntry
from app.services import materials


def test_two_shield_orders_share_panel_fifo_and_keep_door_shipments_separate(monkeypatch):
    if (engine.url.host, engine.url.database) != ("localhost", "bdk_film"):
        pytest.skip("Requires local dev PostgreSQL")
    with SessionLocal() as db:
        token = uuid4().hex[:10]
        user = db.query(User).filter_by(is_superuser=True).first()
        sites = db.query(Site).order_by(Site.id).limit(2).all()
        saw_area, lam_area = [
            Area(code=f"qa-{token}-{i}", name=f"QA site {token} {i}", site_id=site.id, requires_daily_plan=False)
            for i, site in enumerate(sites)
        ]
        kinds = {k.code: k.id for k in db.query(ItemKind)}
        types = {k: ItemType(name=f"QA {token} {k}", kind_id=kinds[k]) for k in ("material", "izdelie")}
        db.add_all([saw_area, lam_area, *types.values()])
        db.flush()
        raw = Item(name=f"QA MDF {token}", kind_id=kinds["material"], type_id=types["material"].id)
        door = Item(name=f"QA door {token}", kind_id=kinds["izdelie"], type_id=types["izdelie"].id, direction="shield")
        panel = Part(name=f"QA panel {token}", width_mm=810, length_m=2.01)
        reason = WriteOffReasonEntry(code=f"qa-{token}", name=f"QA defect {token}")
        db.add_all([raw, door, panel, reason])
        db.flush()
        db.get(Item, panel.item_id).direction = "shield"

        def stage(item_id, sequence, name, area, part=None):
            return PartStage(item_id=item_id, sequence_order=sequence, name=name, area=area.code,
                             code=f"qa-{token}-{item_id}-{sequence}", part_id=part.id if part else None)

        saw = stage(panel.item_id, 1, "Распил", saw_area, panel)
        laminate = stage(panel.item_id, 2, "Ламинация", lam_area, panel)
        glue = stage(door.id, 1, "Склейка щитов", lam_area)
        pack = stage(door.id, 2, "Упаковка", lam_area)
        db.add_all([saw, laminate, glue, pack])
        db.flush()
        db.add_all([
            ItemComponent(parent_item_id=panel.item_id, component_item_id=raw.id, qty_per_unit=2, stage_id=saw.id),
            ItemComponent(parent_item_id=door.id, component_item_id=panel.item_id, qty_per_unit=1, stage_id=glue.id),
        ])
        orders = {}
        for label in ("A", "B"):
            order = ProductionOrder(name=f"QA {token} {label}", status=ORDER_RELEASED, created_by=user.id)
            db.add(order)
            db.flush()
            source = ProductionOrderLine(order_id=order.id, item_id=door.id, quantity=2, invoice_no=f"{token}-{label}")
            db.add(source)
            db.flush()
            lines = {}
            for op in (saw, laminate, glue, pack):
                task = ProductionTask(area=op.area, production_order_id=order.id, created_by=user.id)
                db.add(task)
                db.flush()
                row = ProductionTaskLine(task_id=task.id, part_id=op.part_id, part_stage_id=op.id,
                                         order_line_id=source.id, part_name=op.name, width_mm=810,
                                         length_m=2.01, quantity_pieces=2)
                db.add(row)
                db.flush()
                lines[op.id] = row
            orders[label] = (order, source, lines)

        def session():
            with db.begin_nested():
                yield db

        monkeypatch.setattr(db, "commit", db.flush)
        monkeypatch.setitem(app.dependency_overrides, get_db, session)
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)

        client = TestClient(app)

        def ok(response):
            assert response.status_code in (200, 201), response.text
            return response.json()

        def submit(line, good, defect=0, *, confirmed=False):
            return client.post(f"/api/production-tasks/{line.task_id}/lines/{line.id}/reports/batch", json=[{
                "good_pieces": good, "defect_pieces": defect, "confirmed": confirmed,
                "defect_reason": reason.code if defect else None,
            }])

        def report(line, good, defect=0):
            return ok(submit(line, good, defect))[0]

        def journal(report):
            return ok(client.get(f"/api/production-reports/{report['id']}/movements"))

        def root(id_):
            lot = db.get(PartUnit, id_)
            while lot.parent_id:
                lot = db.get(PartUnit, lot.parent_id)
            return lot.id

        a, b = orders["A"][2], orders["B"][2]
        initial = ok(client.post("/api/production-report-input-preview", json=[a[glue.id].id]))
        entry = initial[str(a[glue.id].id)]
        assert entry["available"] == 0
        assert entry["tracks_input"] is True
        assert {row["operation"]: row["missing"] for row in entry["stage_shortages"]} == {
            "Распил": 2, "Ламинация": 2,
        }
        assert "QA panel" in entry["input_shortage"]
        initial_saw = ok(client.post("/api/production-report-input-preview", json=[a[saw.id].id]))
        assert initial_saw[str(a[saw.id].id)]["available"] == 0
        assert "QA MDF" in initial_saw[str(a[saw.id].id)]["input_shortage"]
        denied_glue = submit(a[glue.id], 2)
        assert denied_glue.status_code == 409, denied_glue.text
        detail = denied_glue.json()["detail"]
        assert "Распил" in detail and "Ламинация" in detail
        assert detail.count("— 2 шт.") == 2 and "4 шт." not in detail
        denied = submit(a[saw.id], 2)
        assert denied.status_code == 422 and "QA MDF" in denied.text
        assert db.query(PartUnit).filter_by(part_id=panel.id).count() == 0

        materials.manual_move(db, item=raw, kind="receipt", qty=6, user_id=user.id)
        request_ids = [a[saw.id].id, b[saw.id].id]
        shared = ok(client.post("/api/production-report-input-preview", json=request_ids))
        assert [shared[str(id_)]["available"] for id_ in request_ids] == [2, 1]
        assert materials.balances(db, [raw.id])[raw.id] == 6
        assert db.query(PartUnit).filter_by(part_id=panel.id).count() == 0
        materials.manual_move(db, item=raw, kind="receipt", qty=4, user_id=user.id)
        raw_lots = {}
        for label, lines in (("A", a), ("B", b)):
            trace = journal(report(lines[saw.id], 2))
            moved = next(m for m in trace["part_movements"] if m["from_area"] == saw_area.code)
            assert moved["to_area"] == lam_area.code
            assert [float(m["quantity"]) for m in trace["material_movements"]] == [-4]
            raw_lots[label] = root(moved["result_unit_id"])

        rejected = report(b[laminate.id], 1, 1)
        trace = journal(rejected)
        # Shared FIFO intentionally takes the older panel batch from A.
        assert {root(m["source_unit_id"]) for m in trace["part_movements"] if m["source_unit_id"]} == {raw_lots["A"]}
        assert trace["order_id"] == orders["B"][0].id
        assert any(float(m["quantity"]) == -1 for m in trace["part_movements"])
        assert {root(m["source_unit_id"]) for m in journal(report(a[laminate.id], 2))["part_movements"]
                if m["source_unit_id"]} == {raw_lots["B"]}

        path = f"/api/production-defects/{rejected['id']}/replacement"
        replacement = ok(client.post(path, json={"quantity": 1}))
        assert replacement["remaining"] == 0
        case = replacement["replacements"][0]
        rows = [db.get(ProductionTask, id_).lines[0] for id_ in case["task_ids"]]
        assert [r.part_stage_id for r in rows] == [saw.id, laminate.id]
        preview = ok(client.post("/api/production-report-input-preview", json=[b[glue.id].id]))
        assert preview[str(b[glue.id].id)]["available"] == 1
        denied = submit(b[glue.id], 2)
        assert denied.status_code == 409, denied.text

        redo_saw = journal(report(rows[0], 1))
        assert [float(m["quantity"]) for m in redo_saw["material_movements"]] == [-2]
        def returned():
            hub = ok(client.get("/api/production-defects", params={"order_id": orders["B"][0].id}))
            return next(row["returned"] for row in hub if row["report_id"] == rejected["id"])

        assert returned() == 0
        notifications = []
        from app.services import realtime

        monkeypatch.setattr(realtime, "publish_event", lambda topic, payload: notifications.append((topic, payload)))
        report(rows[1], 1)
        assert ("tasks", {"task_id": rows[1].task_id, "line_id": rows[1].id}) in notifications
        assert returned() == 1
        ready = ok(client.post("/api/production-report-input-preview", json=[b[glue.id].id, a[glue.id].id]))
        assert [ready[str(line.id)]["available"] for line in (b[glue.id], a[glue.id])] == [2, 2]

        packed_reports = {}
        for label, lines in (("B", b), ("A", a)):
            glued = journal(report(lines[glue.id], 2))
            order, source, _ = orders[label]
            assert glued["order_id"] == order.id
            assert sum(float(m["quantity"]) for m in glued["part_movements"]) == -2
            assert not glued["finished_goods"]
            packed = report(lines[pack.id], 2)
            packed_reports[label] = packed
            trace = journal(packed)
            assert len(trace["finished_goods"]) == 1
            assert trace["finished_goods"][0]["order_line_id"] == source.id
            assert float(trace["finished_goods"][0]["quantity"]) == 2
            ok(client.post("/api/finished-goods/shipments", json={
                "invoice_no": source.invoice_no, "lines": [
                    {"order_line_id": source.id, "site_id": sites[1].id, "qty": 2},
                ],
            }))

        for label, packed in packed_reports.items():
            fg = journal(packed)["finished_goods"]
            assert {m["order_line_id"] for m in fg} == {orders[label][1].id}
            assert sum(float(m["quantity"]) for m in fg) == 0
        assert materials.balances(db, [raw.id])[raw.id] == 0
        db.rollback()
