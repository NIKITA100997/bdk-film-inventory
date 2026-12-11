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
