"""Read-only allocation using the same BOM and stage inputs as reporting."""
from collections import defaultdict
from decimal import Decimal
from functools import cache, partial
from math import floor

from fastapi import HTTPException

from app.models.areas import Area
from app.models.dictionaries import PartStage
from app.models.sites import Site
from app.models.production_orders import ProductionOrder
from app.services.area_tasks import _units_at_stage, plan_stage_inputs
from app.services.defect_replacements import (
    check_capacity, held_quantities, line_totals, origin_replacement_quantities,
    replacement_context, replacement_credits,
)
from app.services.pf_demand import preview_reserve_loader
from app.services.production_orders import component_lot_input, component_planner
from app.services.production_report_stages import describe_stage_gaps, previous_stage_gaps
from app.services.route_dependencies import route_links
from app.services.route_snapshot import frozen_stages, stage_for_line
from app.services.shield_sanding import untracked_sanding


def report_input_preview(db, lines):
    """Allocate shared inputs in request order without persisting any changes."""
    if not lines:
        return {}
    areas = {area.code: area for area in db.query(Area)}
    sites = {site.id: site for site in db.query(Site)}
    preview_lots = cache(partial(component_lot_input, db))
    stage_lots = cache(partial(_units_at_stage, db))
    preview_reserves = preview_reserve_loader(db)
    ids = {line.id for line in lines}
    holds, totals, credits = held_quantities(db, ids), line_totals(db, ids), replacement_credits(db, ids)
    origin_holds = origin_replacement_quantities(db, ids)
    spent_lots = defaultdict(Decimal)
    spent_parts = defaultdict(lambda: defaultdict(float))
    result = {}
    chains_by_order = {}
    order_by_line = {line.id: replacement_context(db, line) for line in lines}
    orders = {id_: db.get(ProductionOrder, id_) for id_ in set(order_by_line.values()) if id_}
    links = route_links(
        db, [order for order in orders.values() if order is not None], ids,
        areas=areas, sites=sites, chains_by_order=chains_by_order,
    )
    predecessor_ids = {dep.line_id for link in links.values() for dep in link.previous}
    predecessor_facts = line_totals(db, predecessor_ids)
    predecessor_credits = replacement_credits(db, predecessor_ids)

    for line in lines:
        good, defects = totals.get(line.id, (0, 0))
        good += sum(credits.get(line.id, {}).values())
        hold = holds.get(line.id, 0)
        _, outstanding = origin_holds.get(line.id, (0, 0))
        remaining = 0 if line.production_closed else max(
            0, float(line.quantity_pieces) - good - max(outstanding, defects + hold if hold else 0),
        )
        previous = [
            dict(operation=dep.operation, site=dep.site, good=predecessor_facts.get(dep.line_id, (0, 0))[0]
                 + sum(predecessor_credits.get(dep.line_id, {}).values()))
            for dep in links[line.id].previous
        ] if line.id in links else []
        row = dict(remaining=remaining, available=0, previous=previous, previous_warning=False,
                   tracks_input=False, stage_shortages=[], input_shortage=None, input_shortages=[])
        result[line.id] = row
        if remaining <= 0:
            if line.production_closed:
                row["input_shortage"] = "Этап закрыт. Возобновите его перед сдачей выпуска."
            elif outstanding or hold:
                row["input_shortage"] = f"Ожидается замена брака: {max(outstanding, hold):g} шт."
            continue

        stage = db.get(PartStage, line.part_stage_id) if line.part_stage_id else None
        order = orders.get(order_by_line[line.id])
        gaps = previous_stage_gaps(db, line, remaining, chains_by_order=chains_by_order)
        row["stage_shortages"] = describe_stage_gaps(db, gaps, areas=areas, sites=sites)
        row["previous_warning"] = bool(gaps)
        own = None
        allocate_components = None
        if stage is not None:
            sanding = untracked_sanding(order, line, stage)
            current = stage_for_line(line, stage)
            before = sanding if sanding and sanding.sequence_order < current.sequence_order else None
            route = frozen_stages(line)
            if stage.part is not None:
                operations = route if route is not None else sorted(stage.part.stages, key=lambda st: st.sequence_order)
                idx = next((i for i, operation in enumerate(operations) if operation.id == stage.id), 0)
                if idx > 0 and not line.starts_part_after_blank and not (before and before.sequence_order == 1):
                    own = stage_lots(stage, line.task.area, operations[idx] if route is not None else None)
            try:
                _, has_bom, allocate_components = component_planner(
                    db, stage=stage, area=line.task.area, task_id=line.task_id,
                    input_stage_id=before.id if before else None, component_snapshot=line.component_snapshot,
                    preview_lots=preview_lots, preview_reserves=preview_reserves,
                )
            except ValueError as error:
                row.update(tracks_input=True, input_shortage=str(error))
                continue
            row["tracks_input"] = has_bom or own is not None

        def allocate(quantity):
            check_capacity(db, line, quantity, lock=False)
            _, lots, parts = (
                allocate_components(quantity, used_lots=spent_lots, used_parts=spent_parts)
                if allocate_components else ({}, [], {})
            )
            use_lots = defaultdict(Decimal)
            for _, unit, needed in lots:
                use_lots[unit.id] += needed
            if own is not None:
                inputs = ((unit, free - float(spent_lots[unit.id] + use_lots[unit.id])) for unit, free in own)
                for unit, take in plan_stage_inputs(inputs, stage, quantity, "отчёта"):
                    use_lots[unit.id] += Decimal(str(take))
            return use_lots, parts

        def try_quantity(quantity):
            try:
                plan = allocate(quantity)
            except (ValueError, HTTPException):
                return None
            if gaps and (quantity == remaining or previous_stage_gaps(db, line, quantity, chains_by_order=chains_by_order)):
                return None
            return plan

        # The quick report allocates whole panels/doors on tracked routes.
        limit = floor(remaining + 1e-8) if stage is not None else remaining
        lo, hi = 0, limit
        plan = try_quantity(limit) if limit > 0 else None
        if plan is not None:
            lo = limit
        elif stage is not None and limit > 1:
            plan = try_quantity(1)
            if plan is not None:
                lo = 1
                hi -= 1
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    candidate = try_quantity(mid)
                    if candidate is None:
                        hi = mid - 1
                    else:
                        lo, plan = mid, candidate
        row["available"] = lo
        if lo < limit:
            try:
                allocate(limit)
            except ValueError as error:
                row["input_shortage"] = str(error)
            except HTTPException as error:
                row["input_shortage"] = str(error.detail)
        if lo < limit and allocate_components is not None:
            shortages: list[str] = row["input_shortages"]
            allocate_components(
                limit, used_lots=spent_lots, used_parts=spent_parts, shortages=shortages,
            )
        if plan is not None:
            lots, parts = plan
            for unit_id, qty in lots.items():
                spent_lots[unit_id] += qty
            for part_id, qty in parts.items():
                spent_parts[part_id][line.task_id] += qty
    return result
