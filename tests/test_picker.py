"""Which worker may take which job: city/dispatcher/picker.py, without a database or Docker."""

from datetime import UTC, datetime, timedelta

from city.dispatcher.picker import Picker, awake, ranked

NOW = datetime(2026, 12, 23, 20, 5, tzinfo=UTC)


def worker(slug, caps, *, rank=None, status="idle", max_running=1, enabled=True, asleep=False, **extra):
    config = {"enabled": enabled, **extra}
    if rank is not None:
        config["rank"] = rank
    return {"id": sum(map(ord, slug)), "slug": slug, "status": status, "capabilities": caps, "max_running": max_running,
            "available_at": NOW + timedelta(hours=1 if asleep else -1), "config": config}


def pick(*workers, running=(), **kw):
    return Picker(list(workers), lambda wid: list(running).count(wid), NOW, **kw)


def offers(picker):
    return {w["slug"]: picker.offer(i).capabilities for i, w in enumerate(picker.workers)}


def test_the_weakest_worker_comes_first_and_no_rank_means_50():
    a, b, c = worker("strong", [], rank=90), worker("plain", []), worker("weak", [], rank=10)
    assert [w["slug"] for w in ranked([a, b, c])] == ["weak", "plain", "strong"]
    assert [w["slug"] for w in ranked([worker("b", []), worker("a", [])])] == ["a", "b"]


def test_an_ordinary_job_is_left_to_a_weaker_free_worker():
    picker = pick(worker("strong", ["code", "hard"], rank=90), worker("weak", ["code"], rank=10))
    assert offers(picker) == {"weak": ["code"], "strong": ["hard"]}
    assert picker.offer(1).deferred == ["code"]
    picker.close(0)                                   # the weak one turned out unable to work
    assert picker.offer(1).capabilities == ["code", "hard"]


def test_save_for_is_never_left_to_another():
    picker = pick(worker("strong", ["code", "hard"], rank=90, save_for=["hard"]), worker("weak", ["code", "hard"], rank=10))
    assert picker.offer(1) == (["hard"], ["code"])


def test_a_worker_that_is_off_asleep_or_full_is_not_waited_for():
    strong = worker("strong", ["code"], rank=90)
    for weak, running in ((worker("weak", ["code"], enabled=False), ()), (worker("weak", ["code"], asleep=True), ()),
                          (worker("weak", ["code"], status="error"), ()),
                          (worker("weak", ["code"]), (sum(map(ord, "weak")),))):
        assert pick(strong, weak, running=running).offer(1).capabilities == ["code"]
    assert not awake(worker("w", [], asleep=True), NOW) and awake(worker("w", []), NOW)


def test_an_audit_day_worker_takes_everything_on_its_day_and_only_chat_outside_it():
    claude = worker("claude", ["code", "research"], rank=1, only_during="audit")
    helper = worker("helper", ["research"], rank=40)
    assert pick(claude, helper, audit_open=True).kinds(0) is None
    assert pick(claude, helper).kinds(0) == []                                   # the helper can answer
    assert pick(claude, worker("helper", ["research"], asleep=True)).kinds(0) == ["chat"]
    assert pick(claude).kinds(0) == ["chat"]
    assert pick(worker("claude", ["code"], only_during="audit")).kinds(0) == []  # it cannot answer questions
    assert pick(helper).kinds(0) is None


def test_only_drills_start_while_the_tester_holds_the_queue():
    picker = pick(worker("drill-a", ["drill"], rank=1), worker("codex", ["code", "hard"]), only={"drill"})
    assert offers(picker) == {"drill-a": ["drill"], "codex": []}
