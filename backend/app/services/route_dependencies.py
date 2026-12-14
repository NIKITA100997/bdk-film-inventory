from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models.production_orders import ProductionOrder
from app.schemas.production import RouteDependency
from app.services.planning import order_chains, route_predecessors
from app.services.route_snapshot import operation_site


@dataclass(frozen=True)
class RouteLinks:
    previous: list[RouteDependency]
    terminal: bool


def route_links(
    db: Session, orders: list[ProductionOrder], line_ids: set[int], *, areas=None, sites=None, chains_by_order=None,
) -> dict[int, RouteLinks]:
    """Прямые предшественники строки по тем же связям, что использует отчёт."""
    result: dict[int, RouteLinks] = {}
    for order in orders:
        if chains_by_order is None:
            chains = order_chains(db, order)
        else:
            if order.id not in chains_by_order:
                chains_by_order[order.id] = order_chains(db, order)
            chains = chains_by_order[order.id]
        selected = {line.id for line in chains.lines if line.id in line_ids}
        by_line: dict[int, set[int]] = defaultdict(set)
        nonterminal = set()
        for chain in chains.chains.values():
            stages = [(line.id, chains.stage_of[line.id].sequence_order) for line in chain if line.id in chains.stage_of]
            if stages:
                last = max(seq for _, seq in stages)
                nonterminal.update(line_id for line_id, seq in stages if seq < last)
        for source_id in {key[0] for key in chains.chains if key[0] is not None}:
            for line_id, previous in route_predecessors(chains, source_id).items():
                # A component consumed by another component is still in production.
                # Consumption by the final item ends the component route.
                consumer = chains.stage_of.get(line_id)
                if consumer is not None:
                    nonterminal.update(
                        prev for prev in previous
                        if (chains.stage_of[prev].part_id is None) == (consumer.part_id is None)
                    )
                if line_id in selected:
                    by_line[line_id].update(previous)
        for line_id in selected:
            dependencies = [
                RouteDependency(
                    line_id=previous,
                    operation=chains.stage_of[previous].name,
                    site=operation_site(chains.task_of[previous], areas, sites, db=db),
                    sequence=chains.stage_of[previous].sequence_order,
                )
                for previous in by_line[line_id]
            ]
            result[line_id] = RouteLinks(
                previous=sorted(dependencies, key=lambda dep: (dep.sequence, dep.line_id)),
                terminal=line_id not in nonterminal,
            )
    return result


def completed_preparation_quantity(link: RouteLinks | None, plan: float, good: float) -> float | None:
    """Фактический выход последнего этапа подготовки одной строки."""
    if link is None:
        return None
    return min(max(0.0, good), plan) if link.terminal else 0.0
