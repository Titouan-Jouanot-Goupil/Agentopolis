from city.workers.capabilities import recommendation


def test_recommendation_needs_three_finished_jobs():
    assert recommendation(0, 0, 0, 0, False) is None
    assert recommendation(0, 0, 0, 0, True) == "not_enough"
    assert recommendation(2, 2, 2, 0, False) == "not_enough"
    assert recommendation(3, 3, 3, 0, False) == "add"


def test_recommendation_keeps_or_adds_for_strong_first_try_results():
    assert recommendation(10, 8, 7, 2, True) == "keep"
    assert recommendation(10, 8, 7, 2, False) == "add"


def test_recommendation_removes_for_low_acceptance_or_high_failures():
    assert recommendation(10, 3, 3, 0, True) == "remove"
    assert recommendation(10, 6, 3, 5, False) == "remove"


def test_recommendation_watches_mixed_results():
    assert recommendation(10, 5, 5, 1, True) == "watch"
    assert recommendation(10, 4, 4, 0, False) == "watch"
