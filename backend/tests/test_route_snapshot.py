from uuid import uuid4

from app.db.session import SessionLocal
from app.models.areas import Area
from app.models.dictionaries import Part
from app.models.items import Item, ItemComponent, ItemKind
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.production_orders import ProductionOrder, ProductionOrderLine
from app.models.sites import Site
from app.models.users import User
from app.services.planning import order_chains, order_edges
from app.services.production_orders import release_order
from app.services.route_snapshot import route_version, stage_for_line, task_site
from app.services.routes import RouteStep, apply_route


def test_release_freezes_operation_order_component_dependencies_and_site():
    with SessionLocal() as db:
        token = uuid4().hex[:8]
        user = db.query(User).first()
        kind = db.query(ItemKind).filter_by(code="izdelie").one()
        site_a, site_b = db.query(Site).order_by(Site.id).limit(2).all()
        area_a = Area(code=f"qa-{token}-a", name=f"QA {token} A", site_id=site_a.id)
        area_b = Area(code=f"qa-{token}-b", name=f"QA {token} B", site_id=site_b.id)
        item = Item(name=f"QA route {token}", kind_id=kind.id)
        part = Part(name=f"QA part {token}", width_mm=100, length_m=2)
        db.add_all([area_a, area_b, item, part])
        db.flush()

        apply_route(db, item, [
            RouteStep("first", "First", area_a.code),
            RouteStep("last", "Last", area_b.code),
        ])
        apply_route(db, part, [RouteStep("part", "Part", area_b.code)])
        db.flush()
        first, last = sorted(item.stages, key=lambda stage: stage.sequence_order)
        component = ItemComponent(
            parent_item_id=item.id, component_item_id=part.item_id, qty_per_unit=1, stage_id=first.id,
        )
        db.add(component)

        def launch(suffix):
            order = ProductionOrder(name=f"QA {token} {suffix}", created_by=user.id)
            order.lines.append(ProductionOrderLine(item_id=item.id, quantity=5))
            db.add(order)
            db.flush()
            tasks = release_order(db, order, user.id)
            from app.models.production import ProductionTaskLine
            part_line = ProductionTaskLine(
                part_id=part.id, part_stage_id=part.stages[0].id, order_line_id=order.lines[0].id,
                part_name=part.name, quantity_pieces=5, width_mm=100, length_m=2,
            )
            next(task for task in tasks if task.area == area_b.code).lines.append(part_line)
            db.flush()
            lines = {line.part_stage_id: line for task in tasks for line in task.lines}
            return order, lines[first.id], lines[last.id], part_line

        old_order, old_first, old_last, old_part = launch("before")
        old_version = route_version(old_first)
        assert old_version and old_version == route_version(old_last)

        apply_route(db, item, [
            RouteStep("last", "Last renamed", area_a.code),
            RouteStep("first", "First renamed", area_b.code),
        ])
        area_a.site_id = site_b.id
        component.stage_id = last.id
        db.flush()

        new_order, new_first, new_last, new_part = launch("after")
        db.expire_all()
        assert set(order_edges(order_chains(db, old_order))) == {
            (old_first.id, old_last.id), (old_part.id, old_first.id),
        }
        assert set(order_edges(order_chains(db, new_order))) == {
            (new_last.id, new_first.id), (new_part.id, new_last.id),
        }
        assert stage_for_line(old_first, first).name == "First"
        assert stage_for_line(old_first, first).area == area_a.code
        assert stage_for_line(new_first, first).name == "First renamed"
        assert stage_for_line(new_first, first).area == area_b.code
        assert task_site(db.get(ProductionTask, old_first.task_id))[0] == site_a.id
        assert task_site(db.get(ProductionTask, new_last.task_id))[0] == site_b.id
        assert route_version(old_first) == old_version
        assert route_version(new_first) != old_version
