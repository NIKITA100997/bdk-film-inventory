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


def test_later_stage_report_asks_before_filling_previous_stage(monkeypatch):
    line = SimpleNamespace(id=101)
    previous = SimpleNamespace(id=202, part_name="Сборка каркаса")
    monkeypatch.setattr(
        production,
        "previous_stage_gaps",
        lambda db, current, good: [(previous, min(good, 7.0))],
    )
    payload = ProductionTaskLineReportCreate(good_pieces=7, defect_pieces=0)

    with pytest.raises(HTTPException) as exc:
        production.check_previous_stage_confirmation(_FakeSession(line), line.id, [payload])

    assert exc.value.status_code == 409
    assert exc.value.detail["confirm"] == "close_previous_stages"
    assert "Сборка каркаса" in exc.value.detail["message"]
    assert "7 шт" in exc.value.detail["message"]


def test_confirmed_previous_stage_close_skips_second_prompt(monkeypatch):
    line = SimpleNamespace(id=101)

    def unexpected_query(*args):
        raise AssertionError("confirmed report must not ask again")

    monkeypatch.setattr(production, "previous_stage_gaps", unexpected_query)
    payload = ProductionTaskLineReportCreate(
        good_pieces=7,
        defect_pieces=0,
        close_previous_stages=True,
    )

    production.check_previous_stage_confirmation(_FakeSession(line), line.id, [payload])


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
