"""Предпросмотр входных партий перед быстрым отчётом."""
from collections import defaultdict
from math import floor

from app.models.dictionaries import Part, PartStage
from app.models.production_orders import ProductionOrder
from app.services.area_tasks import _units_at_stage
from app.services.defect_replacements import (
    held_quantities, line_totals, origin_replacement_quantities, replacement_context, replacement_credits,
)
from app.services.pf_demand import check_foreign_reserve
from app.services.production_orders import component_input_units, operation_component_groups
from app.services.route_dependencies import route_links
from app.services.production_report_stages import describe_stage_gaps, previous_stage_gaps
from app.services.route_snapshot import frozen_stages, stage_for_line
from app.services.shield_sanding import untracked_sanding


def report_input_preview(db, lines):
    """Распределяет вход на выбранные строки в порядке сдачи. Не меняет партии."""
    ids = {line.id for line in lines}
    holds, totals, credits = held_quantities(db, ids), line_totals(db, ids), replacement_credits(db, ids)
    origin_holds = origin_replacement_quantities(db, ids)
    spent = defaultdict(float)
    spent_by_part = defaultdict(float)
    result = {}
    order_id_by_line = {line.id: replacement_context(db, line) for line in lines}
    orders = {order_id: db.get(ProductionOrder, order_id) for order_id in set(order_id_by_line.values()) if order_id}
    chains_by_order = {}
    links = route_links(
        db, [order for order in orders.values() if order is not None], ids,
        chains_by_order=chains_by_order,
    )
    predecessor_ids = {dep.line_id for link in links.values() for dep in link.previous}
    predecessor_facts = line_totals(db, predecessor_ids)
    predecessor_credits = replacement_credits(db, predecessor_ids)
    for line in lines:
        good, defects = totals.get(line.id, (0, 0))
        good += sum(credits.get(line.id, {}).values())
        hold = holds.get(line.id, 0)
        committed, outstanding = origin_holds.get(line.id, (0, 0))
        remaining = 0 if line.production_closed else max(
            0, float(line.quantity_pieces) - good - max(outstanding, defects + hold if hold else 0),
        )
        if committed and remaining <= 0:
            result[line.id] = dict(
                remaining=0, available=0, previous=[], previous_warning=False, tracks_input=False,
            )
            continue
        stage = db.get(PartStage, line.part_stage_id) if line.part_stage_id else None
        if stage is None or remaining <= 0:
            continue
        order_id = order_id_by_line[line.id]
        if order_id is None:
            continue
        order = orders[order_id]
        sand = untracked_sanding(order, line, stage)
        current = stage_for_line(line, stage)
        before = sand if sand and sand.sequence_order < current.sequence_order else None
        area = line.task.area
        pools = []
        untracked_components = False
        route = frozen_stages(line)
        if stage.part is not None:
            operations = route if route is not None else sorted(stage.part.stages, key=lambda st: st.sequence_order)
            idx = next((i for i, operation in enumerate(operations) if operation.id == stage.id), 0)
            if idx > 0 and not line.starts_part_after_blank and not (before and before.sequence_order == 1):
                own = _units_at_stage(db, stage, area, operations[idx] if route is not None else None)
                pools.append([(1, None, [(u.id, qty) for u, qty in own])])
        for group in operation_component_groups(db, stage, before.id if before else None, line.component_snapshot):
            options = []
            for comp in group:
                part = db.query(Part).filter(Part.item_id == comp.component_item_id).first()
                if part is None or float(comp.qty_per_unit) <= 0:
                    continue
                pool = component_input_units(db, part, area, comp.from_defect)
                if pool is not None:
                    options.append((
                        float(comp.qty_per_unit), None if comp.from_defect else part.id,
                        [(u.id, float(u.quantity_pieces)) for u in pool[0]],
                    ))
            if options:
                pools.append(options)
            elif any(db.query(Part.id).filter(Part.item_id == comp.component_item_id).first() for comp in group):
                untracked_components = True
        from app.services.legacy_lamination import links_lamination_output

        if links_lamination_output(order, line) and not pools:
            pools.append([(1, None, [])])
        previous = [
            dict(operation=dep.operation, site=dep.site, good=predecessor_facts.get(dep.line_id, (0, 0))[0]
                 + sum(predecessor_credits.get(dep.line_id, {}).values()))
            for dep in links[line.id].previous
        ] if line.id in links else []
        gaps = previous_stage_gaps(db, line, remaining, chains_by_order=chains_by_order)
        if not pools and not previous and not gaps and not committed:
            continue

        def allocate(quantity):
            usage, by_part = defaultdict(float), defaultdict(float)
            for options in pools:
                left = quantity
                for norm, part_id, units in options:
                    if left <= 1e-8:
                        break
                    available = sum(max(0, qty - spent[uid] - usage[uid]) for uid, qty in units)
                    take = min(available, left * norm)
                    if take <= 1e-8:
                        continue
                    if part_id is not None:
                        try:
                            check_foreign_reserve(db, part_id=part_id, quantity=take + spent_by_part[part_id] + by_part[part_id], task_id=line.task_id)
                        except ValueError:
                            return None
                        by_part[part_id] += take
                    left -= take / norm
                    for uid, qty in units:
                        n = min(take, max(0, qty - spent[uid] - usage[uid]))
                        usage[uid] += n
                        take -= n
                if left > 1e-8:
                    return None
            return usage, by_part

        # An untracked required component cannot confirm a complete kit.
        lo, hi = 0, 0 if untracked_components else floor(remaining + 1e-8)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if allocate(mid) is None:
                hi = mid - 1
            else:
                lo = mid
        usage, by_part = allocate(lo)
        for uid, qty in usage.items():
            spent[uid] += qty
        for part_id, qty in by_part.items():
            spent_by_part[part_id] += qty
        result[line.id] = dict(
            remaining=remaining, available=lo, previous=previous,
            previous_warning=bool(gaps),
            stage_shortages=describe_stage_gaps(db, gaps) if gaps else [],
            tracks_input=bool(pools) and not untracked_components,
        )
    return result
