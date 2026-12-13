from city.workers.capabilities import recommendation


def test_recommendation_needs_three_finished_jobs():
    assert recommendation(0, 0, 0, 0, False) == (None, False)
    assert recommendation(0, 0, 0, 0, True) == ("not_enough", False)
    assert recommendation(2, 2, 2, 0, False) == ("not_enough", False)
    assert recommendation(3, 3, 3, 0, False) == ("add", False)


def test_recommendation_keeps_or_adds_for_strong_first_try_results():
    assert recommendation(10, 8, 7, 2, True) == ("keep", False)
    assert recommendation(10, 8, 7, 2, False) == ("add", False)


def test_recommendation_removes_for_low_acceptance_or_high_failures():
    assert recommendation(10, 3, 3, 0, True) == ("remove", False)
    assert recommendation(10, 6, 3, 5, False) == ("remove", False)


def test_recommendation_watches_mixed_results():
    assert recommendation(10, 5, 5, 1, True) == ("watch", False)
    assert recommendation(10, 4, 4, 0, False) == ("watch", False)


def test_slow_comparison_requires_three_runs_and_two_workers():
    speed = {"median_minutes": 30, "capability_median_minutes": 10, "timed_runs": 3, "workers_with_data": 2}
    assert recommendation(3, 3, 3, 0, True, **speed) == ("watch", True)
    assert recommendation(2, 2, 2, 0, True, **speed) == ("not_enough", False)
    assert recommendation(3, 3, 3, 0, True, **(speed | {"workers_with_data": 1})) == ("keep", False)
    assert recommendation(3, 3, 3, 0, True,
                          **(speed | {"median_minutes": 20})) == ("keep", False)


def test_four_times_capability_median_recommends_removal_and_accuracy_still_wins():
    speed = {"median_minutes": 41, "capability_median_minutes": 10, "timed_runs": 3, "workers_with_data": 2}
    assert recommendation(3, 3, 3, 0, True, **speed) == ("remove_too_slow", True)
    assert recommendation(3, 3, 3, 0, True,
                          **(speed | {"median_minutes": 40})) == ("watch", True)
    assert recommendation(10, 3, 3, 0, True, median_minutes=30, capability_median_minutes=10,
                          timed_runs=10, workers_with_data=2) == ("remove", True)


def test_job_time_limit_recommends_too_slow_without_other_workers():
    assert recommendation(3, 3, 3, 0, True, median_minutes=48.1, timed_runs=3,
                          job_minutes=60) == ("remove_too_slow", False)
    assert recommendation(3, 3, 3, 0, True, median_minutes=48, timed_runs=3,
                          job_minutes=60) == ("keep", False)
