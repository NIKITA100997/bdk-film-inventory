from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import production_report_stages as production
from app.schemas.production import ProductionTaskLineReportCreate


class _FakeSession:
    def __init__(self, line):
        self.line = line

    def get(self, model, line_id):
        return self.line if line_id == self.line.id else None


def test_later_stage_report_requires_actual_previous_stage_production(monkeypatch):
    line = SimpleNamespace(id=101)
    previous = SimpleNamespace(id=202, task_id=42, part_stage_id=None, part_name="Сборка каркаса")
    monkeypatch.setattr(
        production,
        "previous_stage_gaps",
        lambda db, current, good: [(previous, min(good, 7.0))],
    )
    payload = ProductionTaskLineReportCreate(good_pieces=7, defect_pieces=0)

    with pytest.raises(HTTPException) as exc:
        production.check_previous_stage_confirmation(_FakeSession(line), line.id, [payload])

    assert exc.value.status_code == 409
    assert "Сборка каркаса" in exc.value.detail
    assert "7 шт" in exc.value.detail


def test_legacy_confirmation_does_not_bypass_previous_stage_check(monkeypatch):
    line = SimpleNamespace(id=101)
    previous = SimpleNamespace(id=202, task_id=42, part_stage_id=None, part_name="Сборка каркаса")
    monkeypatch.setattr(production, "previous_stage_gaps", lambda *_: [(previous, 7)])
    payload = ProductionTaskLineReportCreate(good_pieces=0, defect_pieces=7, close_previous_stages=True)

    with pytest.raises(HTTPException) as exc:
        production.check_previous_stage_confirmation(_FakeSession(line), line.id, [payload])

    assert exc.value.status_code == 409
    assert "7 шт" in exc.value.detail


def test_non_production_payload_does_not_ask_to_close_previous_stage(monkeypatch):
    line = SimpleNamespace(id=101)

    def unexpected_query(*args):
        raise AssertionError("non-production payload must not inspect previous stages")

    monkeypatch.setattr(production, "previous_stage_gaps", unexpected_query)
    payload = ProductionTaskLineReportCreate(
        good_pieces=7,
        defect_pieces=0,
        counts_toward_line=False,
    )

    production.check_previous_stage_confirmation(_FakeSession(line), line.id, [payload])

def test_shared_routed_panel_pool_counts_prior_milling_and_ignores_invoice_split(monkeypatch):
    from types import SimpleNamespace
    from app.services import defect_replacements, planning
    from app.services.production_report_stages import _shared_part_pool_gaps

    def part(line_id, plan=40):
        return SimpleNamespace(id=line_id, part_id=line_id, quantity_pieces=plan,
                               is_closed=False, production_closed=False)

    saw, milling_a, milling_b, other_saw = part(1, 80), part(2), part(3), part(4, 80)
    chains = SimpleNamespace(
        lines=[saw, milling_a, milling_b, other_saw],
        task_of={2: SimpleNamespace(area="fabrika"), 3: SimpleNamespace(area="fabrika")},
        chains={(10, 2): [], (20, 3): []},
    )
    monkeypatch.setattr(planning, "route_predecessors",
                        lambda _, source: {2: {1}} if source == 10 else {3: {1}})
    totals = {1: (78, 0), 4: (80, 0)}
    monkeypatch.setattr(defect_replacements, "line_totals", lambda _, ids: {i: totals[i] for i in ids if i in totals})
    monkeypatch.setattr(defect_replacements, "replacement_credits", lambda *_: {})
    monkeypatch.setattr(defect_replacements, "pending_origins_for_line", lambda *_: {})

    assert _shared_part_pool_gaps(None, chains, milling_a, {10}, 40) == []
    totals[2] = (39, 1)
    assert _shared_part_pool_gaps(None, chains, milling_b, {20}, 40) == [(saw, 2)]
    totals[1] = (79, 0)
    assert _shared_part_pool_gaps(None, chains, milling_b, {20}, 40) == [(saw, 1)]
    totals[1] = (80, 0)
    assert _shared_part_pool_gaps(None, chains, milling_b, {20}, 40) == []
