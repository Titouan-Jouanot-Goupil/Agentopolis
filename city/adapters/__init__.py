"""Adapters: the city's code inside a job container.

An adapter reads /logs/job.json, runs its CLI on the job's workspace (/work,
a git repository on the job's own branch), logs every step to
/logs/progress.log at no token cost, commits what the CLI left, and writes
/logs/report.json and /logs/REPORT.md. Standard library only, so it fits in
any worker image.
"""
