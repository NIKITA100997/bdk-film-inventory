"""Actual terminal semi-finished stock shown in shield preparation."""
from collections import defaultdict

from app.models.part_units import PartUnit, PartUnitStatus
from app.services.part_units import reported_good_pieces_by_unit
from app.services.pf_demand import foreign_reserve_limit, load_part_reserve_state
from app.services.route_snapshot import frozen_stages


def available_preparation_stock(db, lines, links, parts, produced):
    """Allocate the same terminal stock at most once across preparation rows."""
    pairs = {}
    result = {}
    consumers = defaultdict(set)
    for line in lines:
        link = links.get(line.id)
        if line.task.area == "skleyka_shchitov" and link:
            for dependency in link.previous:
                consumers[dependency.line_id].add(line.task_id)
    for line in lines:
        link = links.get(line.id)
        part = parts.get(line.part_id)
        if link is None or part is None:
            continue
        result[line.id] = 0.0
        if not link.terminal:
            continue
        route = frozen_stages(line) or part.stages
        terminal = max(route, key=lambda stage: stage.sequence_order, default=None)
        if terminal:
            pairs[line.id] = (part.id, terminal.id)
    if not pairs:
        return result

    part_ids = {pid for pid, _ in pairs.values()}
    stage_ids = {sid for _, sid in pairs.values()}
    lots = db.query(PartUnit).filter(
        PartUnit.part_id.in_(part_ids), PartUnit.stage_id.in_(stage_ids),
        PartUnit.status.in_((PartUnitStatus.NA_KHRANENII, PartUnitStatus.VYDAN_UCHASTKU)),
        PartUnit.quantity_pieces > 0,
    ).all()
    already_reported = reported_good_pieces_by_unit(db, [lot.id for lot in lots])
    balances = defaultdict(float)
    for lot in lots:
        balances[lot.part_id, lot.stage_id] += max(0, float(lot.quantity_pieces) - already_reported.get(lot.id, 0))
    if not balances:
        return result

    state = load_part_reserve_state(db, {pid for pid, _ in balances})
    allocated = defaultdict(lambda: defaultdict(float))
    # Allocate ahead of unlinked rows to the task that owns the reserve.
    def sort_key(line_id):
        pid = pairs[line_id][0]
        owners = consumers[line_id]
        has_own = state and any(s.task_id in owners and s.reserved > 0 for s in state.demand.get(pid, ()))
        return (not has_own, line_id)

    for line_id in sorted(pairs, key=sort_key):
        key = pairs[line_id]
        pid = key[0]
        available = balances[key]
        owners = consumers[line_id]
        owner = next(iter(owners)) if len(owners) == 1 else None
        if state:
            # A shared preparation row cannot count another task's reserve as free.
            free, foreign, _ = foreign_reserve_limit(state, pid, owner, allocated[pid])
            if foreign > 0:
                available = min(available, free)
        take = min(max(0, produced.get(line_id, 0)), available)
        result[line_id] = take
        balances[key] -= take
        allocated[pid][owner] += take
    return result
