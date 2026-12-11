import pytest
from app.db.session import SessionLocal
from app.models.areas import Area
from app.models.dictionaries import Part, PartStage
from app.models.items import Item, ItemComponent, ItemKind, ItemType
from app.models.part_units import PartUnit, PartUnitEvent, PartUnitStatus
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.production_orders import ProductionOrder
from app.services.report_input_preview import report_input_preview
from app.models.users import User
from app.services.production_orders import consume_components_at_operation


def test_cross_area_lamination_consumption():
    db = SessionLocal()
    try:
        user = db.query(User).first()
        if not user:
            user = User(username="test_user_cross", full_name="Test User", hashed_password="x", is_active=True)
            db.add(user)
            db.flush()

        # Areas
        press_area = db.query(Area).filter(Area.code == "uchastok_membranno_vakuumnykh_pressov").first()
        if not press_area:
            press_area = Area(code="uchastok_membranno_vakuumnykh_pressov", name="Прессы", is_active=True)
            db.add(press_area)

        fabrika_area = db.query(Area).filter(Area.code == "fabrika").first()
        if not fabrika_area:
            fabrika_area = Area(code="fabrika", name="Фабрика", is_active=True)
            db.add(fabrika_area)
        db.flush()

        # Kinds & Types
        kind_pf = db.query(ItemKind).filter(ItemKind.code == "pf").first()
        if not kind_pf:
            kind_pf = ItemKind(code="pf", name="Полуфабрикат")
            db.add(kind_pf)
            db.flush()

        itype = db.query(ItemType).filter(ItemType.kind_id == kind_pf.id).first()
        if not itype:
            itype = ItemType(kind_id=kind_pf.id, name="Тестовый тип панелей")
            db.add(itype)
            db.flush()

        # Component part (Milled panel)
        comp_item = Item(kind_id=kind_pf.id, type_id=itype.id, name="Тест Панель фрезерованная")
        db.add(comp_item)
        db.flush()

        comp_part = Part(item_id=comp_item.id, name="Тест Панель фрезерованная", width_mm=710.0, length_m=2.01, is_active=True)
        db.add(comp_part)
        db.flush()

        stage_ready = PartStage(
            part_id=comp_part.id,
            name="Готова к ламинации",
            code="gotova_k_laminatsii",
            sequence_order=3,
            area="uchastok_membranno_vakuumnykh_pressov",
        )
        db.add(stage_ready)
        db.flush()

        # PartUnit at stage_ready on press area
        unit = PartUnit(
            part_id=comp_part.id,
            stage_id=stage_ready.id,
            quantity_pieces=80,
            status=PartUnitStatus.VYDAN_UCHASTKU,
            area="uchastok_membranno_vakuumnykh_pressov",
            created_by=user.id,
        )
        db.add(unit)
        db.flush()

        # Parent item (Laminated panel) with lamination stage on fabrika
        parent_item = Item(kind_id=kind_pf.id, type_id=itype.id, name="Тест Панель ламинированная (Аляска)")
        db.add(parent_item)
        db.flush()

        parent_part = Part(item_id=parent_item.id, name="Тест Панель ламинированная", width_mm=710.0, length_m=2.01, is_active=True)
        db.add(parent_part)
        db.flush()

        parent_stage = PartStage(
            item_id=parent_item.id,
            part_id=parent_part.id,
            name="Ламинация",
            code="laminatsiya",
            sequence_order=1,
            area="fabrika",
        )
        db.add(parent_stage)
        db.flush()

        # Component rule
        comp_rule = ItemComponent(
            parent_item_id=parent_item.id,
            component_item_id=comp_item.id,
            qty_per_unit=1.0,
            stage_id=parent_stage.id,
        )
        db.add(comp_rule)
        db.flush()

        order = ProductionOrder(name="QA 563", created_by=user.id)
        db.add(order)
        db.flush()
        task = ProductionTask(name="QA lamination", area="fabrika", production_order_id=order.id, created_by=user.id)
        db.add(task)
        db.flush()
        rows = [
            ProductionTaskLine(task=task, part_id=parent_part.id, part_stage_id=parent_stage.id,
                               quantity_pieces=40, width_mm=710, length_m=2.01, part_name=parent_part.name)
            for _ in range(2)
        ]
        db.add_all(rows)
        db.flush()

        # 40 in the order plan, only 30 physically left after prior reports.
        consume_components_at_operation(db, stage=parent_stage, area="fabrika", quantity=50, user_id=user.id)
        preview = report_input_preview(db, rows)
        assert preview[rows[0].id]["available"] == 30
        assert preview[rows[1].id]["available"] == 0
        assert preview[rows[0].id]["remaining"] == 40
        db.refresh(unit)
        assert float(unit.quantity_pieces) == 30

        with pytest.raises(ValueError, match="30"):
            consume_components_at_operation(db, stage=parent_stage, area="fabrika", quantity=40, user_id=user.id)
        [(written_unit, qty)] = consume_components_at_operation(
            db, stage=parent_stage, area="fabrika", quantity=30, user_id=user.id,
            task_id=task.id, task_line_id=rows[0].id,
        )
        assert qty == 30
        assert db.query(PartUnitEvent).filter_by(
            part_unit_id=written_unit.id, production_task_line_id=rows[0].id, quantity_delta=-30,
        ).count() == 1

    finally:
        db.rollback()
        db.close()
