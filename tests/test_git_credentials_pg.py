"""Git credentials against PostgreSQL: the Settings page, the clone form, the
project page, and the dispatcher mounting one credential into a git container."""

import asyncio
import json
import shutil

import pytest

from city.config import Settings
from city.dispatcher.git_runs import CREDENTIAL_TARGET
from city.dispatcher.service import Dispatcher

from .conftest import needs_pg, open_records
from .test_phase3_pg import TaskDocker, web  # noqa: F401 - the fixture
from .test_web import csrf_from

pytestmark = needs_pg
HAS_KEYGEN = shutil.which("ssh-keygen") is not None


@pytest.fixture
def city(web, tmp_path):  # noqa: F811
    d = tmp_path / "git"
    d.mkdir()
    c = web(git_credentials_dir=str(d))
    c.git = d
    c.csrf = csrf_from(c.get("/city/settings"))
    return c


@pytest.mark.skipif(not HAS_KEYGEN, reason="no ssh-keygen")
def test_settings_create_a_deploy_key_and_save_a_token(city):
    c = city
    assert "No saved credential" in c.get("/city/settings").text
    r = c.post("/city/settings/git-key", data={"csrf": c.csrf, "name": "site"})
    assert r.status_code == 303 and "key=site" in r.headers["location"]
    page = c.get(r.headers["location"].split("#")[0]).text
    public = json.loads((c.git / "site.json").read_text())["public_key"]
    assert public in page and "PRIVATE KEY" not in page and 'class="highlight"' in page
    r = c.post("/city/settings/git-token", data={"csrf": c.csrf, "name": "tok", "host": "gitlab.com",
                                                 "username": "oauth2", "token": "glpat-secret-123456"})
    assert "Token+tok+saved" in r.headers["location"] or "Token%20tok%20saved" in r.headers["location"]
    page = c.get("/city/settings").text
    assert "oauth2 on gitlab.com" in page and "glpat-secret" not in page
    r = c.post("/city/settings/git-token", data={"csrf": c.csrf, "name": "tok", "host": "gitlab.com",
                                                 "username": "oauth2", "token": "glpat-other-123456"})
    assert "already" in r.headers["location"]
    r = c.post("/city/settings/git-key", data={"name": "nocsrf"})
    assert r.status_code in (400, 403) and not (c.git / "nocsrf.json").exists()


def test_clone_with_a_credential_that_fits_the_url(city):
    c = city
    (c.git / "key.json").write_text(json.dumps({"kind": "ssh", "private_key": "x", "public_key": "ssh-ed25519 A"}))
    (c.git / "tok.json").write_text(json.dumps({"kind": "token", "host": "gitlab.com", "username": "u",
                                                "token": "glpat-abcdefgh"}))
    page = c.get("/city/projects").text
    assert 'name="credential"' in page and "key (deploy key: SSH URL)" in page
    r = c.post("/city/projects", data={"csrf": c.csrf, "url": "https://gitlab.com/me/site.git", "credential": "key"})
    assert r.status_code == 400 and "SSH URL" in r.text
    r = c.post("/city/projects", data={"csrf": c.csrf, "url": "git@gitlab.com:me/site.git", "credential": "gone"})
    assert r.status_code == 400 and "no saved git credential" in r.text
    r = c.post("/city/projects", data={"csrf": c.csrf, "url": "git@gitlab.com:me/site.git", "credential": "key"})
    assert r.status_code == 303
    project = c.portal.call(c.records.project_by_name, "site")
    assert project["credential"] == "key"
    task = c.portal.call(c.records.task_latest, project["id"])
    assert task["kind"] == "clone"
    # the Check button sends the credential with the URL
    r = c.post("/city/projects/check", data={"csrf": c.csrf, "url": "https://gitlab.com/me/x.git", "credential": "tok"})
    assert r.status_code == 200
    check = c.portal.call(c.records._one, "SELECT args FROM git_tasks WHERE kind = 'check' ORDER BY id DESC LIMIT 1")
    assert check["args"] == {"url": "https://gitlab.com/me/x.git", "credential": "tok"}
    # the project page changes it; a credential in use cannot be deleted
    pid = project["id"]
    assert 'aria-label="Git credential"' in c.get(f"/city/projects/{pid}").text
    r = c.post(f"/city/projects/{pid}/credential", data={"csrf": c.csrf, "credential": "tok"})
    assert "HTTPS+URL" in r.headers["location"] or "HTTPS%20URL" in r.headers["location"]
    r = c.post("/city/settings/git-delete", data={"csrf": c.csrf, "name": "key"})
    assert "used+by+site" in r.headers["location"] or "used%20by%20site" in r.headers["location"]
    assert (c.git / "key.json").exists()
    c.post(f"/city/projects/{pid}/credential", data={"csrf": c.csrf, "credential": ""})
    assert c.portal.call(c.records.project_get, pid)["credential"] is None
    c.post("/city/settings/git-delete", data={"csrf": c.csrf, "name": "key"})
    assert not (c.git / "key.json").exists()


def test_the_dispatcher_mounts_one_credential_read_only(pg_dsn, tmp_path):
    d_git = tmp_path / "git"
    d_git.mkdir()
    (d_git / "tok.json").write_text(json.dumps({"kind": "token", "host": "gitlab.com", "username": "u",
                                                "token": "glpat-abcdefgh"}))
    (d_git / "other.json").write_text("{}")
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path),
                        git_credentials_dir=str(d_git))

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = TaskDocker('CITY-RESULT {"branches": ["main"], "branch_count": 1, "default_branch": "main"}\n')
        d = Dispatcher(settings, records, docker)
        try:
            t1 = await records.task_create("check", {"url": "https://gitlab.com/me/x.git", "credential": "tok"})
            await d._run_git_task(await records._one("SELECT * FROM git_tasks WHERE id = %s", (t1,)))
            (spec,) = docker.created.values()
            assert spec["HostConfig"]["Binds"] == [f"{d_git}/tok.json:{CREDENTIAL_TARGET}:ro"]
            assert f"CITY_GIT_CREDENTIAL={CREDENTIAL_TARGET}" in spec["Env"]
            assert "glpat" not in json.dumps(spec)                     # the file is mounted, never copied in
            assert (await records.task_get(t1))["status"] == "done"
            docker.created.clear()
            t2 = await records.task_create("check", {"url": "https://gitlab.com/me/x.git", "credential": "gone"})
            await d._run_git_task(await records._one("SELECT * FROM git_tasks WHERE id = %s", (t2,)))
            t = await records.task_get(t2)
            assert t["status"] == "failed" and "is gone" in t["error"] and not docker.created
            t3 = await records.task_create("check", {"url": "https://gitlab.com/me/x.git"})
            await d._run_git_task(await records._one("SELECT * FROM git_tasks WHERE id = %s", (t3,)))
            (spec,) = docker.created.values()
            assert spec["HostConfig"]["Binds"] == [] and not any("CITY_GIT_CREDENTIAL" in e for e in spec["Env"])
        finally:
            await pool.close()

    asyncio.run(body())
