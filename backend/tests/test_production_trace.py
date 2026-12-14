from collections import defaultdict
from uuid import uuid4

from app.api.finished_goods import ReturnIn, ReturnLineIn, ShipLineIn, ShipmentIn, TransferIn, return_from_customer, ship, transfer
from app.api.production import production_report_movements
from app.db.session import SessionLocal
from app.models.areas import Area
from app.models.dictionaries import Part, PartStage
from app.models.items import Item, ItemComponent, ItemKind, ItemType
from app.models.part_units import PartEventType, PartUnit
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.production_orders import ORDER_RELEASED, ProductionOrder, ProductionOrderLine
from app.models.sites import Site
from app.models.users import User
from app.schemas.production import ProductionTaskLineReportCreate
from app.services import materials
from app.services.part_units import issue_part_unit, place_part_unit, return_part_unit
from app.services.production_reports import record_task_line_reports


def test_report_trace_from_material_to_finished_goods_and_back_to_stock(monkeypatch):
    with SessionLocal() as db:
        token = uuid4().hex[:10]
        user = db.query(User).filter_by(is_superuser=True).first()
        site_a, site_b = db.query(Site).order_by(Site.id).limit(2).all()
        a = Area(code=f"qa-a-{token}", name="QA заготовка", site_id=site_a.id, requires_daily_plan=False)
        b = Area(code=f"qa-b-{token}", name="QA выпуск", site_id=site_b.id, requires_daily_plan=False)
        kinds = {kind.code: kind.id for kind in db.query(ItemKind)}
        types = {}
        for kind in ("material", "izdelie"):
            row = ItemType(name=f"QA {token} {kind}", kind_id=kinds[kind])
            db.add(row)
            types[kind] = row
        db.add_all([a, b])
        db.flush()
        raw = Item(name=f"QA MDF {token}", kind_id=kinds["material"], type_id=types["material"].id)
        item = Item(name=f"QA дверь {token}", kind_id=kinds["izdelie"], type_id=types["izdelie"].id)
        part = Part(name=f"QA панель {token}", width_mm=810, length_m=2.01)
        db.add_all([raw, item, part])
        db.flush()
        saw = PartStage(name="QA Распил", code=f"saw-{token}", part_id=part.id, item_id=part.item_id, sequence_order=1, area=a.code)
        ready = PartStage(name="Готово", code=f"ready-{token}", part_id=part.id, item_id=part.item_id, sequence_order=2, area=b.code)
        packing = PartStage(name="QA Упаковка", code=f"pack-{token}", item_id=item.id, sequence_order=1, area=b.code)
        order = ProductionOrder(name=f"QA {token}", status=ORDER_RELEASED, created_by=user.id)
        db.add_all([saw, ready, packing, order])
        db.flush()
        order_row = ProductionOrderLine(order_id=order.id, item_id=item.id, quantity=2, invoice_no=token)
        db.add_all([
            order_row,
            ItemComponent(parent_item_id=part.item_id, component_item_id=raw.id, qty_per_unit=2, stage_id=saw.id),
            ItemComponent(parent_item_id=item.id, component_item_id=part.item_id, qty_per_unit=1, stage_id=packing.id),
        ])
        db.flush()

        def line(stage, quantity):
            task = ProductionTask(area=stage.area, production_order_id=order.id, created_by=user.id)
            db.add(task)
            db.flush()
            result = ProductionTaskLine(
                task=task, part_id=stage.part_id, part_stage_id=stage.id, order_line_id=order_row.id,
                part_name=stage.name, width_mm=810, length_m=2.01, quantity_pieces=quantity,
            )
            db.add(result)
            db.flush()
            return result

        saw_line, pack_line = line(saw, 3), line(packing, 2)

        def report(line, good):
            [result] = record_task_line_reports(
                db, line.task_id, line.id, [ProductionTaskLineReportCreate(good_pieces=good, defect_pieces=0)], user,
            )
            db.flush()
            return result

        materials.manual_move(db, item=raw, kind="receipt", qty=6, user_id=user.id)
        sawn = report(saw_line, 3)
        trace = production_report_movements(sawn.id, db, user)
        assert (trace["order_id"], trace["task_id"], trace["task_line_id"], trace["area"]) == (
            order.id, saw_line.task_id, saw_line.id, a.code,
        )
        assert [(m["item_id"], float(m["quantity"])) for m in trace["material_movements"]] == [(raw.id, -6)]
        moved = next(m for m in trace["part_movements"] if m["kind"] == PartEventType.PEREKHOD_ETAPA.value)
        assert (moved["from_area"], moved["to_area"]) == (a.code, b.code)
        root = db.get(PartUnit, moved["result_unit_id"])
        return_part_unit(db, unit=root, actual_quantity_pieces=3, user_id=user.id)
        place_part_unit(db, unit=root, location_code="QA-01", user_id=user.id)
        issued = issue_part_unit(db, unit=root, quantity_pieces=2, user_id=user.id)
        db.flush()
        assert issued.parent_id == root.id and float(root.quantity_pieces) == 1

        packed = report(pack_line, 2)
        trace = production_report_movements(packed.id, db, user)
        assert trace["related_report_ids"] == [sawn.id]
        movements = trace["part_movements"]
        assert {m["source_unit_id"] for m in movements} == {root.id, issued.id}
        assert sum(float(m["quantity"]) for m in movements) == -2
        assert all(m["task_line_id"] == pack_line.id for m in movements)
        source_cells = {m["source_unit_id"]: m["from_cell"] for m in movements}
        assert source_cells == {root.id: "QA-01", issued.id: None}
        child = next(m["result_unit_id"] for m in movements if m["source_unit_id"] == issued.id)
        assert db.get(PartUnit, child).parent_id == issued.id
        history = {m["kind"]: m for m in trace["part_history"]}
        assert history[PartEventType.VOZVRAT.value]["from_area"] == b.code
        assert history[PartEventType.VOZVRAT.value]["moved_pieces"] == 3
        assert history[PartEventType.VYDACHA_UCHASTKU.value]["source_unit_id"] == root.id
        assert history[PartEventType.VYDACHA_UCHASTKU.value]["result_unit_id"] == issued.id
        assert history[PartEventType.RAZMESHCHENIE.value]["to_cell"] == "QA-01"
        assert [(m["kind"], float(m["quantity"]), m["site_id"]) for m in trace["finished_goods"]] == [
            ("receipt", 2, site_b.id),
        ]

        # Проход через реальные обработчики склада без фиксации тестовых данных.
        monkeypatch.setattr(db, "commit", db.flush)
        transfer(TransferIn(item_id=item.id, order_line_id=order_row.id,
                            from_site_id=site_b.id, to_site_id=site_a.id, qty=2), db, user)
        shipped = ship(ShipmentIn(invoice_no=token, lines=[
            ShipLineIn(order_line_id=order_row.id, site_id=site_a.id, qty=2),
        ]), db, user)
        return_from_customer(shipped.id, ReturnIn(site_id=site_a.id, reason="QA возврат", lines=[
            ReturnLineIn(order_line_id=order_row.id, qty=1),
        ]), db, user)

        trace = production_report_movements(packed.id, db, user)
        totals = defaultdict(float)
        for m in trace["finished_goods"]:
            totals[m["site_id"]] += float(m["quantity"])
        assert dict(totals) == {site_b.id: 0, site_a.id: 1}
        transfers = [m for m in trace["finished_goods"] if m["kind"] == "transfer"]
        assert len(transfers) == 2 and transfers[0]["transfer_key"] == transfers[1]["transfer_key"]
        assert transfers[0]["transfer_key"] and not any(m["from_report"] for m in transfers)
        assert [(m["shipment_id"], float(m["quantity"])) for m in trace["finished_goods"] if m["kind"] == "return"] == [(shipped.id, 1)]
        db.rollback()
