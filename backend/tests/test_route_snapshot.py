from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.production import _task_out
from app.api.production_monitor import production_monitor

from app.db.session import SessionLocal
from app.models.areas import Area
from app.models.dictionaries import Part
from app.models.items import Item, ItemComponent, ItemKind, ItemType
from app.models.production import ProductionTask, ProductionTaskLine
from app.models.production_orders import ProductionOrder, ProductionOrderLine
from app.models.sites import Site
from app.models.users import User
from app.services.job_card import build_job_card
from app.services.planning import order_chains, order_edges
from app.services.production_orders import release_order
from app.services.production_report_stages import check_previous_stage_confirmation
from app.services.task_print import print_sheets
from app.schemas.production import ProductionTaskLineReportCreate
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
        shield = ItemType(name=f"QA shield {token}", kind_id=kind.id, direction="shield")
        db.add(shield)
        db.flush()
        item = Item(name=f"QA route {token}", kind_id=kind.id, type_id=shield.id)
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

        def surfaces(current, predecessor, prerequisite, predecessor_label, prerequisite_label, site_name):
            monitor = production_monitor(db=db, prep=True)
            row = next(row for row in monitor.rows if row.task_line_id == current.id)
            task = db.get(ProductionTask, current.task_id)
            sheets = print_sheets(db, [task])
            sheet = next(sheet for sheet in sheets if any(r["task_line_id"] == current.id for r in sheet["rows"]))
            printed = next(r for r in sheet["rows"] if r["task_line_id"] == current.id)
            assert row.operation == sheet["operation"]
            assert row.op_seq == sheet["operation_sequence"]
            assert row.site == sheet["site"] == site_name
            assert row.route_dependencies[0].site == task_site(db.get(ProductionTask, predecessor.task_id))[1]
            assert {dep.line_id: dep.operation for dep in row.route_dependencies} == {predecessor.id: predecessor_label}
            predecessor_row = next(row for row in monitor.rows if row.task_line_id == predecessor.id)
            assert {dep.line_id: dep.operation for dep in predecessor_row.route_dependencies} == {
                prerequisite.id: prerequisite_label,
            }
            assert printed["route_dependencies"] == [vars(dep) for dep in row.route_dependencies]
            job_card = build_job_card(db, task, _task_out(db, task))
            job_line = next(line for line in job_card.lines if line.id == current.id)
            assert job_card.site == row.site
            assert job_line.operation_name == row.operation
            assert job_line.route_dependencies == row.route_dependencies
            assert row.route_terminal is True
            assert predecessor_row.route_terminal is False
            with pytest.raises(HTTPException) as error:
                check_previous_stage_confirmation(db, current.id, [ProductionTaskLineReportCreate(good_pieces=1, defect_pieces=0)])
            assert error.value.status_code == 409
            assert predecessor_label in error.value.detail["message"]
            return row.operation

        assert surfaces(old_last, old_first, old_part, "First", "Part", site_b.name) == "Last"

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
        assert surfaces(old_last, old_first, old_part, "First", "Part", site_b.name) == "Last"
        assert surfaces(new_first, new_last, new_part, "Last renamed", "Part", site_b.name) == "First renamed"


def test_component_consumed_by_another_component_is_not_ready_to_glue(monkeypatch):
    from types import SimpleNamespace
    from app.services import route_dependencies

    stages = {
        10: SimpleNamespace(part_id=101, sequence_order=10, name="Saw"),
        20: SimpleNamespace(part_id=102, sequence_order=20, name="Lamination"),
        25: SimpleNamespace(part_id=102, sequence_order=25, name="Milling after lamination"),
        30: SimpleNamespace(part_id=None, sequence_order=30, name="Glue"),
    }
    rows = {i: SimpleNamespace(id=i) for i in stages}
    chains = SimpleNamespace(lines=list(rows.values()), stage_of=stages, task_of=rows,
                             chains={(1, 101): [rows[10]], (1, 102): [rows[20], rows[25]], (1, None): [rows[30]]})
    monkeypatch.setattr(route_dependencies, "order_chains", lambda *_: chains)
    monkeypatch.setattr(route_dependencies, "route_predecessors", lambda *_: {20: {10}, 25: {20}, 30: {25}})
    monkeypatch.setattr(route_dependencies, "operation_site", lambda *_, **__: "North")

    result = route_dependencies.route_links(None, [object()], set(rows))
    assert result[10].terminal is False
    assert result[20].terminal is False
    assert result[25].terminal is True
    assert route_dependencies.completed_preparation_quantity(result[20], 80, 80) == 0
    assert route_dependencies.completed_preparation_quantity(result[25], 80, 0) == 0
    assert route_dependencies.completed_preparation_quantity(result[25], 80, 85) == 80
    assert result[30].terminal is True
    assert [parent.line_id for parent in result[20].previous] == [10]
