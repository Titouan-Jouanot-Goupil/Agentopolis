"""Pure capability recommendation rules based on finished job records."""

from __future__ import annotations


def recommendation(runs: int, accepted: int, first_try: int, failed: int, has_capability: bool, *,
                   median_minutes: float | None = None, capability_median_minutes: float | None = None,
                   timed_runs: int = 0, workers_with_data: int = 0,
                   job_minutes: float = 60) -> tuple[str | None, bool]:
    """Return the recommendation badge and whether the cell is slow."""
    if runs == 0:
        badge = "not_enough" if has_capability else None
    elif runs < 3:
        badge = "not_enough"
    else:
        acceptance = accepted / runs
        first_try_acceptance = first_try / runs
        failure_rate = failed / runs
        if first_try_acceptance >= 0.70 and failure_rate <= 0.20:
            badge = "keep" if has_capability else "add"
        elif acceptance < 0.40 or failure_rate >= 0.50:
            badge = "remove"
        else:
            badge = "watch"

    enough_timing_data = runs >= 3 and timed_runs >= 3 and median_minutes is not None
    if not enough_timing_data:
        return badge, False

    slow = False
    too_slow = median_minutes > job_minutes * 0.80
    if (workers_with_data >= 2 and capability_median_minutes is not None
            and capability_median_minutes > 0):
        slow = median_minutes > capability_median_minutes * 2
        too_slow |= median_minutes > capability_median_minutes * 4
    if too_slow:
        return "remove_too_slow", slow
    if slow and badge in ("keep", "add"):
        badge = "watch"
    return badge, slow
