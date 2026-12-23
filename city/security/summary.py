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


def build(now: datetime, *, nightly: dict | None, self_deploy: dict | None, self_publish: dict | None,
          self_project: str, patch_runs: list[dict], backups: list[dict], tests: list[dict],
          findings: dict, disk_pct: float | None, scans: list[dict] | None = None) -> dict:
    """{"date", "at", "ok", "lines", "problems"}: lines say what happened, problems what went wrong."""
    since = now - timedelta(hours=24)
    lines: list[str] = []
    problems: list[str] = []
    n = nightly or {}
    if n.get("date") == now.date().isoformat() and n.get("finished"):
        lines.append(f"Nightly run finished at {str(n['finished'])[11:16]} UTC.")
    else:
        problems.append("The nightly run did not finish today (a reboot or a crash during it?).")
    if self_project:
        d = self_deploy or {}
        at = _when(d.get("at"))
        if d.get("failed") and d.get("result") not in ("ok", "nothing"):
            problems.append(f"Self-deploy failed at {str(d['failed'])[:10]}; the city went back to the previous commit.")
        elif at and at >= since:
            lines.append(f"Self-deploy: {d.get('result')} ({str(d.get('deployed') or '')[:10]}).")
        else:
            lines.append("Self-deploy: nothing new to deploy.")
        p = self_publish or {}
        if p.get("error"):
            problems.append(f"Publish to GitHub failed: {str(p['error'])[:160]}")
        elif p.get("commit") and (_when(p.get("at")) or since) >= since:
            lines.append(f"Pull request for release {str(p['commit'])[:10]} ready to merge: {p.get('link') or 'see GitHub'}.")
    runs = [r for r in patch_runs if (_when(r.get("started_at")) or since) >= since]
    for r in runs:
        result = r.get("result")
        text = f"Patch run #{r.get('id')}: {result}."
        (lines if result in ("ok", "nothing", None, "running") else problems).append(text)
    if scans is not None:
        good = next((_when(s.get("finished_at")) for s in scans if s.get("result") in ("ok", "partial")), None)
        if good is None or good < now - timedelta(hours=48):
            problems.append("No vulnerability scan has worked in the last 48 hours: see the Security page.")
    recent = [b for b in backups if (_when(b.get("at")) or since) >= since]
    if any(b.get("result") == "ok" for b in recent):
        lines.append("Backup made.")
    else:
        problems.append("No good backup in the last 24 hours.")
    done = [t for t in tests if (_when(t.get("started_at")) or since) >= since and t.get("finished_at")]
    failed = sorted({t.get("kind") for t in done if t.get("result") == "failed"
                     and not (t.get("summary") or {}).get("interrupted")})
    counted = {t.get("kind") for t in done}
    if failed:
        problems.append("Failed tests: " + ", ".join(failed) + ".")
    if counted:
        lines.append(f"Tests run: {', '.join(sorted(counted))}.")
    open_findings = {k: v for k, v in (findings or {}).items() if v and k in ("critical", "high")}
    if open_findings:
        problems.append("Open findings: " + ", ".join(f"{v} {k}" for k, v in sorted(open_findings.items())) + ".")
    if disk_pct is not None:
        (problems if disk_pct >= 85 else lines).append(f"Disk {disk_pct:.0f}% full.")
    return {"date": now.date().isoformat(), "at": now.isoformat(), "ok": not problems,
            "lines": lines, "problems": problems}


def push_text(summary: dict) -> tuple[str, str]:
    if summary["ok"]:
        return "Last night: all good", " ".join(summary["lines"])[:300]
    n = len(summary["problems"])
    return f"Last night: {n} problem{'s' if n > 1 else ''}", " ".join(summary["problems"])[:300]
