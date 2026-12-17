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

def test_cutting_lots_preserve_destination_and_fifo():
    from types import SimpleNamespace as N
    from app.services.production_orders import preferred_component_lots
    state = N(supply_owners={188254:5397, 188296:5402, 188292:5404},
              demand={231:[N(task_id=5397, reserved=4), N(task_id=5404, reserved=2)]})
    lots = [N(production_task_line_id=i) for i in (188254, None, 188296, 188292, 188296)]
    ordered = preferred_component_lots(lots, state, 231, 5402)
    assert [id(u) for u in ordered] == [id(lots[i]) for i in (2, 4, 1, 0, 3)]
    assert preferred_component_lots(lots, state, 231, 5397)[0] is lots[0]
    assert preferred_component_lots(lots, state, 231, 5404)[0] is lots[3]
    assert preferred_component_lots(lots, None, 231, 5404) == lots


def test_preview_counts_other_task_allocation_only_once():
    import pytest
    from app.services.pf_demand import check_foreign_reserve
    state = SimpleNamespace(stock={231: 6}, demand={231: [
        SimpleNamespace(task_id=5404, reserved=2), SimpleNamespace(task_id=5397, reserved=4),
    ]})
    db = SimpleNamespace(get=lambda *_: None)
    for task, qty, other, other_qty in ((5404, 2, 5397, 4), (5397, 4, 5404, 2)):
        for used in (0, 1, other_qty):
            check_foreign_reserve(db, part_id=231, quantity=qty, task_id=task,
                                  load_preview=lambda _: state, allocated={other: used})
        with pytest.raises(ValueError):
            check_foreign_reserve(db, part_id=231, quantity=qty+1, task_id=task,
                                  load_preview=lambda _: state, allocated={other: 1})
