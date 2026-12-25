"""The morning summary of the last 24 hours: nightly run, self-deploy and publish,
patch runs, backups, tests, findings and disk. The security service builds it once
a day after SUMMARY_UTC, keeps it in city_state "nightly_summary" (the Security
page's "Last night" box) and sends it to the phones."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

STATE_KEY = "nightly_summary"
SUMMARY_UTC = "09:30"          # after the weekly tests (attack 06:00 ... review 09:00 UTC)


def _when(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def due(now: datetime, last: dict | None) -> bool:
    hh, mm = (int(x) for x in SUMMARY_UTC.split(":"))
    return now >= now.replace(hour=hh, minute=mm, second=0, microsecond=0) and \
        (last or {}).get("date") != now.date().isoformat()


Said = tuple[list[str], list[str]]        # (what happened, what went wrong)


def _nightly(now: datetime, nightly: dict) -> Said:
    if nightly.get("date") == now.date().isoformat() and nightly.get("finished"):
        return [f"Nightly run finished at {str(nightly['finished'])[11:16]} UTC."], []
    return [], ["The nightly run did not finish today (a reboot or a crash during it?)."]


def _self_deploy(since: datetime, d: dict) -> Said:
    at = _when(d.get("at"))
    if d.get("failed") and d.get("result") not in ("ok", "nothing"):
        return [], [f"Self-deploy failed at {str(d['failed'])[:10]}; the city went back to the previous commit."]
    if at and at >= since:
        return [f"Self-deploy: {d.get('result')} ({str(d.get('deployed') or '')[:10]})."], []
    return ["Self-deploy: nothing new to deploy."], []


def _self_publish(since: datetime, p: dict) -> Said:
    if p.get("error"):
        return [], [f"Publish to GitHub failed: {str(p['error'])[:160]}"]
    if p.get("commit") and _recent(p.get("at"), since):
        return [f"Pull request for release {str(p['commit'])[:10]} ready to merge: {p.get('link') or 'see GitHub'}."], []
    return [], []


def _patch_runs(since: datetime, runs: list[dict]) -> Said:
    lines, problems = [], []
    for r in runs:
        if _recent(r.get("started_at"), since):
            fine = r.get("result") in ("ok", "nothing", None, "running")
            (lines if fine else problems).append(f"Patch run #{r.get('id')}: {r.get('result')}.")
    return lines, problems


def _scans(now: datetime, scans: list[dict] | None) -> Said:
    if scans is None:
        return [], []
    good = next((_when(s.get("finished_at")) for s in scans if s.get("result") in ("ok", "partial")), None)
    if good is None or good < now - timedelta(hours=48):
        return [], ["No vulnerability scan has worked in the last 48 hours: see the Security page."]
    return [], []


def _backups(since: datetime, backups: list[dict]) -> Said:
    if any(b.get("result") == "ok" and _recent(b.get("at"), since) for b in backups):
        return ["Backup made."], []
    return [], ["No good backup in the last 24 hours."]


def _tests(since: datetime, tests: list[dict]) -> Said:
    done = [t for t in tests if _recent(t.get("started_at"), since) and t.get("finished_at")]
    failed = sorted({t.get("kind") for t in done if t.get("result") == "failed"
                     and not (t.get("summary") or {}).get("interrupted")})
    kinds = sorted({t.get("kind") for t in done})
    return ([f"Tests run: {', '.join(kinds)}."] if kinds else [],
            ["Failed tests: " + ", ".join(failed) + "."] if failed else [])


def _findings(findings: dict) -> Said:
    serious = [f"{findings[k]} {k}" for k in ("critical", "high") if findings.get(k)]
    return [], ["Open findings: " + ", ".join(serious) + "."] if serious else []


def _disk(pct: float | None) -> Said:
    text = [] if pct is None else [f"Disk {pct:.0f}% full."]
    return ([], text) if (pct or 0) >= 85 else (text, [])


def _recent(value, since: datetime) -> bool:
    """A row without a date counts: better one line too many than a problem left out."""
    return (_when(value) or since) >= since


def build(now: datetime, *, nightly: dict | None, self_deploy: dict | None, self_publish: dict | None,
          self_project: str, patch_runs: list[dict], backups: list[dict], tests: list[dict],
          findings: dict, disk_pct: float | None, scans: list[dict] | None = None) -> dict:
    """{"date", "at", "ok", "lines", "problems"}: lines say what happened, problems what went wrong."""
    since = now - timedelta(hours=24)
    said = [_nightly(now, nightly or {})]
    if self_project:
        said += [_self_deploy(since, self_deploy or {}), _self_publish(since, self_publish or {})]
    said += [_patch_runs(since, patch_runs), _scans(now, scans), _backups(since, backups), _tests(since, tests),
             _findings(findings or {}), _disk(disk_pct)]
    lines = [line for good, _ in said for line in good]
    problems = [problem for _, bad in said for problem in bad]
    return {"date": now.date().isoformat(), "at": now.isoformat(), "ok": not problems,
            "lines": lines, "problems": problems}


def push_text(summary: dict) -> tuple[str, str]:
    if summary["ok"]:
        return "Last night: all good", " ".join(summary["lines"])[:300]
    n = len(summary["problems"])
    return f"Last night: {n} problem{'s' if n > 1 else ''}", " ".join(summary["problems"])[:300]
