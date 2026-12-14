from types import SimpleNamespace

from app.services.pf_demand import foreign_reserve_limit


def test_foreign_reserve_is_not_subtracted_twice_after_its_owner_gets_stock():
    state = SimpleNamespace(
        stock={42: 3.0},
        demand={42: [SimpleNamespace(task_id=12, reserved=2.0)]},
    )
    assert foreign_reserve_limit(state, 42, 11)[:2] == (1.0, 2.0)
    assert foreign_reserve_limit(state, 42, 11, {12: 1.0})[:2] == (1.0, 1.0)
    assert foreign_reserve_limit(state, 42, 11, {12: 2.0})[:2] == (1.0, 0.0)
    assert foreign_reserve_limit(state, 42, 12, {11: 1.0})[:2] == (2.0, 0.0)


def test_preview_reserves_reuse_snapshot_but_posting_checks_fresh_stock(monkeypatch):
    import pytest
    from app.services import pf_demand

    state = SimpleNamespace(
        stock={42: 3.0, 43: 4.0},
        demand={42: [SimpleNamespace(task_id=12, reserved=2.0)],
                43: [SimpleNamespace(task_id=12, reserved=3.0)]},
    )
    calls = []

    def load(_db, part_ids, *, flush=False, snapshot=None):
        calls.append((part_ids, flush, snapshot))
        return None if part_ids == {44} else state

    monkeypatch.setattr(pf_demand, "load_part_reserve_state", load)
    db = SimpleNamespace(get=lambda *_: None)
    load_preview = pf_demand.preview_reserve_loader(db)
    for part_id in (44, 44, 42, 42, 43, 43):
        pf_demand.check_foreign_reserve(db, part_id=part_id, quantity=1, task_id=11, load_preview=load_preview)
    with pytest.raises(ValueError, match="2 шт в резерве"):
        pf_demand.check_foreign_reserve(db, part_id=42, quantity=2, task_id=11, load_preview=load_preview)
    assert calls == [({44}, False, None), ({42}, False, None), ({43}, False, state)]

    pf_demand.check_foreign_reserve(db, part_id=42, quantity=1, task_id=11)
    assert calls[-1] == ({42}, True, None)
