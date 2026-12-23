"""Files in the chat, both ways (city/chatfiles.py)."""

import io
import os
import stat
import zipfile

import pytest

from city import chatfiles, chatguard

from .conftest import needs_pg
from .test_members_pg import browser, claims, member, two_helpers  # noqa: F401
from .test_phase4_pg import city  # noqa: F401


@pytest.mark.parametrize("name,clean", [
    ("plan.pdf", "plan.pdf"), ("../../etc/passwd", "passwd"), ("C:\\Users\\me\\été 2026.png", "été 2026.png"),
    (".bashrc", "bashrc"), ("a\nb\x00.txt", "a_b_.txt"), ('x"; rm $(y).csv', "x_; rm _(y).csv"), ("", "file"), ("...", "file"),
    ("n" * 300 + ".txt", "n" * 80 + ".txt")])
def test_a_name_is_safe_on_a_disk_and_on_a_page(name, clean):
    assert chatfiles.clean_name(name) == clean


def test_equal_names_are_told_apart():
    assert chatfiles.unique_names(["a.txt", "A.txt", "b", "b", "a (2).txt"]) == ["a.txt", "A (2).txt", "b", "b (2)", "a (2) (2).txt"]


def test_a_worker_gets_the_newest_files_that_fit(monkeypatch):
    monkeypatch.setattr(chatfiles, "MAX_GIVEN", 10)
    rows = [{"id": 3, "name": "a.txt", "size": 6}, {"id": 2, "name": "big", "size": 7}, {"id": 1, "name": "a.txt", "size": 4}]
    assert [(r["id"], r["as"]) for r in chatfiles.given(rows)] == [(3, "a.txt"), (1, "a (2).txt")]


def test_only_plain_files_of_a_fair_size_come_back(tmp_path, monkeypatch):
    monkeypatch.setattr(chatfiles, "MAX_BACK", 100)
    secret = tmp_path / "secret"
    secret.write_text("the city's")
    given, out = chatfiles.lay_out(tmp_path, [("q.csv", b"1,2")])
    assert (given / "q.csv").read_bytes() == b"1,2" and stat.S_IMODE(out.stat().st_mode) == 0o770
    (out / "answer.md").write_text("# Hi")
    (out / "huge.bin").write_bytes(b"x" * 101)
    (out / "link").symlink_to(secret)
    (out / "folder").mkdir()
    (out / ".hidden").write_text("x")
    (out / "empty").write_text("")
    os.mkfifo(out / "pipe")
    assert chatfiles.pick_up(tmp_path) == ([("answer.md", b"# Hi")], ["huge.bin"])
    for n in range(7):
        (out / f"n{n}").write_text("x")
    files, refused = chatfiles.pick_up(tmp_path)
    assert len(files) == chatfiles.MAX_FILES and "n6" in refused
    chatfiles.lay_out(tmp_path, [])                                            # the next run starts clean
    assert chatfiles.pick_up(tmp_path) == ([], []) and not list(given.iterdir())
    chatfiles.clear(tmp_path)
    assert not out.exists() and chatfiles.pick_up(tmp_path) == ([], []) and secret.exists()
    out.symlink_to(tmp_path)                                                   # planted: never followed
    assert chatfiles.pick_up(tmp_path) == ([], [])


def test_a_leak_is_found_in_a_file_and_in_a_compressed_document():
    canary = chatguard.new_canary()
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", f"<w>{canary}</w>")
    for leak in (canary.encode(), packed.getvalue(), b"\x89PNG" + b"key glpat-" + b"a" * 24):
        assert chatfiles.screen([("doc", leak)], canary), leak[:20]
    assert chatfiles.screen([(f"{canary}.txt", b"x")], canary)
    # A program that handles sign-ins is not a leak; a broken archive does not stop the search.
    assert not chatfiles.screen([("login.py", b"access_token = get('/run/secrets/x')"), ("z.zip", b"PK broken")], canary)


def test_the_worker_is_told_where_the_files_are():
    text = chatguard.frame("What is in it?", ["plan.pdf"])
    assert "/files/in" in text and "plan.pdf" in text and "/files/out" in text
    assert "/files/in" not in chatguard.frame("Hello") and "/files/out" in chatguard.frame("Hello")


@needs_pg
def test_files_travel_with_the_question_and_come_back_with_the_answer(city, two_helpers, tmp_path):  # noqa: F811
    from city import chat

    records = city.records
    bob, zoe = member(city, "bob"), member(city, "zoe")
    c, other = browser(city, "bob"), browser(city, "zoe")
    r = c.post("/city/chat", data={"csrf": c.csrf, "message": "Sum it"},
               files=[("files", ("../notes.csv", b"1,2\n", "text/csv")), ("files", ("notes.csv", b"3\n", "text/csv"))])
    assert "error" not in r.headers["location"]
    job = claims(city, two_helpers[0], None)
    assert "notes.csv" in job["goal"] and "notes (2).csv" in job["goal"]

    async def run():                                # as the dispatcher does around the container
        from city.dispatcher.service import Dispatcher
        d = Dispatcher(city.settings, records, None)
        logs = d.projects_root / chat.CHAT_PROJECT / "logs" / str(job["id"])
        logs.mkdir(parents=True)
        given, out = await d.question_files(job, logs)
        seen = {p.name: p.read_bytes() for p in given.iterdir()}
        (out / "sum.txt").write_text("6")
        await records.job_finish(job["id"], "in_review", report={"summary": "Here it is."})
        await d.deliver_answers()
        return seen, logs
    seen, logs = city.call(run)
    assert sorted(seen.values()) == [b"1,2\n", b"3\n"] and not list(logs.iterdir())
    page = c.get("/city/chat").text
    links = dict(re_links(page))
    assert set(links) == {"notes.csv", "sum.txt"}
    got = c.get(links["sum.txt"])
    assert got.content == b"6" and got.headers["content-disposition"].startswith('attachment; filename="sum.txt"')
    assert got.headers["x-content-type-options"] == "nosniff"
    assert other.get(links["sum.txt"]).status_code == 404                      # never someone else's
    # The next question has the whole conversation's files, the answer's too.
    c.ask("Now double it")
    assert "sum.txt" in claims(city, two_helpers[0], None)["goal"]
    # Files leave with their 30 days, and the account takes all of them away.
    city.call(records._exec, "UPDATE chat_files SET created_at = now() - interval '31 days'")
    city.call(records.history_prune)
    assert c.get(links["sum.txt"]).status_code == 404 and "no longer kept" in c.get("/city/chat").text
    city.call(records._exec, "DELETE FROM chat_messages WHERE admin_id = %s", (bob.id,))
    assert city.call(records._one, "SELECT count(*) AS n FROM chat_files")["n"] == 0 and zoe


def re_links(page):
    import re
    return [(name, href) for href, name in re.findall(r'<a href="(/city/chat/files/\d+)" download="([^"]+)"', page)]


@needs_pg
def test_too_many_or_too_big_files_are_refused_with_the_reason(city, two_helpers, monkeypatch):  # noqa: F811
    member(city, "bob")
    c = browser(city, "bob")

    def send(*sizes):
        return c.post("/city/chat", data={"csrf": c.csrf, "message": "?"},
                      files=[("files", (f"{n}.bin", b"x" * size)) for n, size in enumerate(sizes)]).headers["location"]
    assert "At+most+5+files" in send(*[1] * 6)
    monkeypatch.setattr(chatfiles, "MAX_SENT", 2**20)
    assert "too+big" in send(2**20, 1)
    assert "error" not in send()
    monkeypatch.setattr("city.records.planning.MAX_KEPT", 150)
    assert "error" not in send(100)
    assert "error" not in send(100)                                            # the older one's content goes
    kept = city.call(city.records._all, "SELECT data IS NULL AS gone FROM chat_files ORDER BY id")
    assert [k["gone"] for k in kept] == [True, False]


@needs_pg
def test_an_answer_with_a_leaking_file_is_withheld_whole(city, two_helpers):  # noqa: F811
    from city import chat

    bob = member(city, "bob")
    browser(city, "bob").ask()
    job = claims(city, two_helpers[0], None)

    async def run():
        from city.dispatcher.service import Dispatcher
        d = Dispatcher(city.settings, city.records, None)
        logs = d.projects_root / chat.CHAT_PROJECT / "logs" / str(job["id"])
        logs.mkdir(parents=True)
        _, out = await d.question_files(job, logs)
        (out / "x.txt").write_text(job["pre_review"]["canary"])
        await city.records.job_finish(job["id"], "in_review", report={"summary": "Fine."})
        await d.deliver_answers()
        return await city.records.chat_list(bob.id)
    last = city.call(run)[-1]
    assert last["body"] == chatguard.WITHHELD and last["files"] == []
    found = city.call(city.records.findings_list, "open", 10)
    assert any("the chat canary in a file" in f["title"] and f["severity"] == "critical" for f in found)
