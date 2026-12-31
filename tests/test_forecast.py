"""When a waiting job can start (city/forecast.py): one case per rule of the claim loop."""

from asyncio import run
from datetime import UTC, datetime, timedelta

import jinja2
import pytest

from city import audits, forecast
from city.web import i18n
from city.web.localtime import fmt_dt

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)          # a Tuesday
AUDIT = audits.normalize({"enabled": True, "days": ["wed"], "time": "20:00"})
OFF = audits.normalize({})


def worker(slug, *, enabled=True, status="idle", wake=None, check=False, caps=("code",), rank=50, running=0, **config):
    return {"slug": slug, "name": slug.title(), "status": status, "capabilities": list(caps), "max_running": 1,
            "running": running, "available_at": wake or NOW - timedelta(days=1), "wake_check": check,
            "config": {"enabled": enabled, "rank": rank, **config}}


def ask(*workers, cap="code", audit=OFF, last=None, **kw):
    return forecast.forecast(cap, list(workers), NOW, audit, last, **kw)


def test_a_free_worker_takes_it_now_the_lowest_rank_first():
    f = ask(worker("strong", rank=90, save_for=["hard"]), worker("weak", rank=30))
    assert (f["state"], f["worker"]) == ("now", "Weak")


def test_a_worker_that_saves_itself_still_takes_it_when_no_weaker_one_is_free():
    f = ask(worker("strong", rank=90, save_for=["hard"]), worker("weak", rank=30, status="sleeping", wake=NOW + timedelta(days=2)))
    assert (f["state"], f["worker"]) == ("now", "Strong")


def test_a_busy_worker_is_not_free():
    assert ask(worker("a", status="working", running=1))["state"] == "busy"


def test_everybody_asleep_the_first_reset_wins():
    f = ask(worker("late", status="sleeping", wake=NOW + timedelta(days=5)),
            worker("soon", status="sleeping", wake=NOW + timedelta(days=2)))
    assert (f["state"], f["worker"], f["at"]) == ("later", "Soon", NOW + timedelta(days=2))
    assert f["check"] is None


def test_a_next_check_is_never_given_as_the_return():
    checking = worker("copilot", status="sleeping", wake=NOW + timedelta(hours=2), check=True)
    alone = ask(checking)
    assert (alone["state"], alone["at"], alone["check"]["worker"]) == ("check", None, "Copilot")
    both = ask(checking, worker("codex", status="sleeping", wake=NOW + timedelta(days=2)))
    assert (both["state"], both["worker"], both["check"]["worker"]) == ("later", "Codex", "Copilot")


@pytest.mark.parametrize("out", [{"enabled": False}, {"status": "disabled"}, {"status": "error"}, {"status": "locked"},
                                 {"caps": ("cheap",)}])
def test_who_can_never_take_it(out):
    assert ask(worker("a", **out))["state"] == "never"


def test_an_audit_worker_waits_for_its_day():
    claude = worker("claude", only_during="audit")
    f = ask(claude, audit=AUDIT)
    assert (f["state"], f["at"]) == ("later", datetime(2026, 12, 23, 20, 0, tzinfo=UTC))
    assert ask(claude, audit=OFF)["state"] == "never"
    assert ask(claude, audit=AUDIT, last="2026-12-22")["state"] == "now"            # its audit has started today
    asleep = worker("claude", only_during="audit", status="sleeping", wake=datetime(2026, 12, 24, 3, tzinfo=UTC))
    assert ask(asleep, audit=AUDIT)["at"] == datetime(2026, 12, 30, 20, 0, tzinfo=UTC)
    # Members' questions do not wait for an audit day.
    assert ask(claude, audit=AUDIT, kind="chat")["state"] == "now"


class Records:
    def __init__(self, workers, jobs=()):
        self.workers, self.jobs = workers, {j["id"]: j for j in jobs}

    async def workers_list(self, include_removed=True):
        return self.workers

    async def state_get(self, _key):
        return None

    async def job_get(self, job_id):
        return self.jobs.get(job_id)


def test_dependencies_and_a_stopped_project_are_said():
    records = Records([worker("a")], [{"id": 1, "status": "accepted"}, {"id": 2, "status": "in_review"}])
    job = {"id": 3, "status": "ready", "capability": "code", "depends_on": [1, 2, 9]}
    f = run(forecast.for_job(records, job, {"status": "active"}))
    assert f["waits_for"] == [2, 9] and not f["project_stopped"]
    assert run(forecast.for_job(records, job, {"status": "paused"}))["project_stopped"]
    assert run(forecast.for_job(records, {**job, "status": "accepted"}, None)) is None


def test_the_jobs_page_only_names_what_nobody_can_take():
    records = Records([worker("a", caps=("cheap",))])
    jobs = [{"status": s, "capability": c, "kind": k} for s, c, k in (
        ("ready", "code", "work"), ("retry", "code", "idea"), ("ready", "cheap", "work"), ("accepted", "hard", "work"),
        ("ready", "research", "chat"))]
    lines = run(forecast.for_queue(records, jobs))
    assert [(x["capability"], x["jobs"], x["state"]) for x in lines] == [("code", 2, "never")]


@pytest.mark.parametrize("language,texts", [
    ("en", ["Nobody can take this before <strong>2026-12-24 12:00 UTC</strong>: Codex.", "Next check:", "No enabled worker"]),
    ("fr", ["Personne ne peut la prendre avant <strong>2026-12-24 12:00 UTC</strong> : Codex.",
            "Prochaine vérification :", "Aucun worker activé"])])
def test_the_words_in_both_languages(monkeypatch, language, texts):
    from city.web.app import HERE

    monkeypatch.setattr(i18n, "current", lambda: language)
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(HERE / "templates"), autoescape=True)
    i18n.install(env)
    env.filters["dt"] = fmt_dt
    env.globals["base_path"] = "/city"
    show = env.get_template("partials/forecast.html").render
    later = ask(worker("codex", status="sleeping", wake=NOW + timedelta(days=2)))
    check = ask(worker("copilot", status="sleeping", wake=NOW + timedelta(hours=2), check=True))
    for f, text in zip((later, check, ask()), texts, strict=True):
        assert text in show(f={**f, "capability": "code"})
    assert "/city/workers/capabilities" in show(f={**ask(), "capability": "code"})
