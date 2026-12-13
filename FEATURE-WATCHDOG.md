# FEATURE-WATCHDOG

GitHub issues: #160.

## Goal
Restart unhealthy services once through the security task queue, act at 85% and 95% disk, and show admin-only problems on the Security and City pages.

## Current state
- Implemented the service state machine, disk threshold actions, shared Needs you view model, and security restart task.
- Added focused unit coverage; Docker and local package execution are unavailable in this environment.

## Test setup
- `.venv/bin/python -m pytest -q tests/test_phase8.py tests/test_phase9.py tests/test_phase9_pg.py`

## Key facts
- Unhealthy service checks are in `city/tester/health.py`; service restarts use the shared security task queue.
- Disk cleanup uses existing Docker prune commands and existing job/preview cleanup settings.
