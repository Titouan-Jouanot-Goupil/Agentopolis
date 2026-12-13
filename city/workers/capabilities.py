"""Pure capability recommendation rules based on finished job records."""

from __future__ import annotations


def recommendation(runs: int, accepted: int, first_try: int, failed: int,
                   has_capability: bool) -> str | None:
    """Return a badge key, or None when a worker has no history for a missing capability."""
    if runs == 0:
        return "not_enough" if has_capability else None
    if runs < 3:
        return "not_enough"

    acceptance = accepted / runs
    first_try_acceptance = first_try / runs
    failure_rate = failed / runs
    if first_try_acceptance >= 0.70 and failure_rate <= 0.20:
        return "keep" if has_capability else "add"
    if acceptance < 0.40 or failure_rate >= 0.50:
        return "remove"
    return "watch"
