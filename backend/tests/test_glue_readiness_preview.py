from uuid import uuid4

from app.db.session import SessionLocal
from app.models.dictionaries import Part, PartStage
from app.models.part_units import PartUnit, PartUnitStatus
from app.models.production import ProductionTask, ProductionTaskLine, ProductionTaskLineReport
from app.models.production_orders import ProductionOrder, ProductionOrderLine
from app.models.users import User
from app.services.report_input_preview import report_input_preview


def test_glue_preview_requires_panel_batch_and_identifies_missing_operation():
    with SessionLocal() as db:
        user = db.query(User).filter(User.is_superuser.is_(True)).first()
        suffix = uuid4().hex[:8]
        press = "uchastok_membranno_vakuumnykh_pressov"
        glue = "skleyka_shchitov"

        def add(record):
            db.add(record)
            db.flush()
            return record

        panel = add(Part(name=f"QA panel {suffix}", width_mm=810, length_m=2.01))
        order = add(ProductionOrder(name=f"QA glue {suffix}", status="released", created_by=user.id))
        source = add(ProductionOrderLine(order_id=order.id, item_id=panel.item_id, quantity=20))

        def stage(sequence, name, area, part_id):
            return add(PartStage(item_id=panel.item_id, part_id=part_id, sequence_order=sequence,
                                 name=name, code=f"qa-{suffix}-{sequence}", area=area))

        lamination = stage(1, "Lamination", press, panel.id)
        storage = stage(2, "Ready for glue", glue, panel.id)
        assembly = stage(3, "Glue", glue, None)

        def task_line(operation, part_id, snapshot):
            task = add(ProductionTask(area=operation.area, production_order_id=order.id, created_by=user.id))
            return add(ProductionTaskLine(task_id=task.id, part_id=part_id, part_stage_id=operation.id,
                                          order_line_id=source.id, part_name=panel.name if part_id else "QA Glue",
                                          quantity_pieces=20, width_mm=810, length_m=2.01,
                                          component_snapshot=snapshot))

        producer = task_line(lamination, panel.id, [])
        consumer = task_line(assembly, None, [
            dict(component_item_id=panel.item_id, qty_per_unit=1, stage_id=assembly.id,
                 alt_group=None, from_defect=False),
        ])

        def preview():
            return report_input_preview(db, [consumer])[consumer.id]

        absent = preview()
        assert absent["available"] == 0
        assert [(gap["line_id"], gap["operation"], gap["missing"]) for gap in absent["stage_shortages"]] == [
            (producer.id, lamination.name, 20),
        ]

        add(ProductionTaskLineReport(task_line_id=producer.id, good_pieces=20, defect_pieces=0, reported_by=user.id))
        assert preview()["available"] == 0

        add(PartUnit(part_id=panel.id, stage_id=storage.id, quantity_pieces=20,
                     status=PartUnitStatus.VYDAN_UCHASTKU, area=glue,
                     production_task_line_id=producer.id, created_by=user.id))
        available = preview()
        assert available["tracks_input"]
        assert available["available"] == 20
        assert available["stage_shortages"] == []
        db.rollback()
