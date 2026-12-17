from app.api.production_orders import _replacement_chain


def test_rework_uses_links_instead_of_task_number():
    assert _replacement_chain(3, {3: 5, 4: None, 5: 4}) == [4, 5, 3]
    assert _replacement_chain(3, {3: None}) == [3]


def test_do_not_invent_steps_for_broken_links():
    assert not _replacement_chain(3, {3: 5})
    assert not _replacement_chain(3, {3: 5, 5: 3})
    assert not _replacement_chain(3, {3: None, 4: None})
