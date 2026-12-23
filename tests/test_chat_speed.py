"""A person waits in front of the Chat page: no step of a question's run is there for nothing."""

import asyncio

from city.adapters.common import build_prompt
from city.config import Settings
from city.dispatcher.job_runs import End, Run
from city.dispatcher.service import Dispatcher


def test_a_question_goes_to_the_worker_without_a_job_s_rules():
    job = {"id": 1, "title": "Chat: hi", "goal": "Say hi", "context": "Earlier: hello", "done_criteria": "x", "kind": "chat"}
    chat, work = build_prompt(job), build_prompt({**job, "kind": "work"})
    assert "Say hi" in chat and "Earlier: hello" in chat and "the answer only" in chat
    assert "Commit after each step" not in chat and "Confidence:" not in chat
    assert "Commit after each step" in work and "Confidence:" in work


def test_the_answer_is_delivered_at_the_end_of_the_run_and_nothing_is_collected():
    seen = []

    async def go(kind):
        d = Dispatcher(Settings(), None, None)
        run = Run(job={"id": 7, "kind": kind}, worker={}, project={}, pdir=None, branch="b", base="abc", logs_dir=None,
                  work_dir=None, node_modules=None, minutes=1)

        async def git(op, *a, **k):
            seen.append(op)
            return True, {"commits": 0}, ""

        async def prepare(job, worker):
            return run

        async def container(run):
            return End(0, False, False, False, "")

        async def result(run, end):
            await d.collect(run)
            seen.append("filed")

        async def deliver():
            seen.append("delivered")
        d.git, d.prepare_run, d.run_container, d.file_result, d.deliver_answers = git, prepare, container, result, deliver
        await d._run_job(run.job, {})
    asyncio.run(go("chat"))
    assert seen == ["filed", "delivered"]
    seen.clear()
    asyncio.run(go("work"))
    assert seen == ["collect", "filed"]
