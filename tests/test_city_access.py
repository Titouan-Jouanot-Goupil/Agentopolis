"""0.9.7: the planner has full access to the city; the city stays isolated from the rest of the VM."""

import json
import re
import stat
import subprocess
from pathlib import Path

import pytest

from city.planner import __main__ as planner

REPO = Path(__file__).resolve().parent.parent
if not (REPO / "compose.yaml").is_file():   # the city-app image holds city/ and tests/ only (patch run tests)
    pytest.skip("checks the repository checkout: compose.yaml not present", allow_module_level=True)
COMPOSE = re.sub(r"(^|\s)#.*$", "", (REPO / "compose.yaml").read_text(), flags=re.M)     # without comments
SOCKET = "${XDG_RUNTIME_DIR:?run as the city user, with its rootless Docker}/docker.sock"


def service_block(name: str) -> str:
    m = re.search(rf"^  {name}:\n(.*?)(?=^  [a-z][a-z0-9-]*:\n|^[a-z]|\Z)", COMPOSE, re.M | re.S)
    assert m, name
    return m.group(1)


def test_every_mount_stays_inside_the_city():
    """Bind mounts come from /srv/city or are the city user's rootless Docker socket: nothing else of the VM."""
    sources = re.findall(r"source:\s*\"?([^,}\"]+)\"?", COMPOSE)
    assert sources
    for src in sources:
        src = src.strip()
        assert src.startswith("/srv/city/") or src == SOCKET or "/" not in src, src
    for line in re.findall(r"^\s*- (/[^:\s]+):", COMPOSE, re.M):                     # short syntax binds
        assert line.startswith("/srv/city/"), line
    for path in re.findall(r"\{file:\s*(\S+?)\}", COMPOSE):                          # secrets
        assert path.startswith("/srv/city/secrets/"), path
    assert "/var/run/docker.sock:" not in COMPOSE.replace("target: /var/run/docker.sock", "")


def test_nothing_runs_privileged_and_only_web_publishes_a_port():
    for word in ("privileged", "cap_add", "network_mode", "pid:", "ipc:", "userns_mode", "devices:"):
        assert word not in COMPOSE, word
    assert re.findall(r"ports:\s*\[(.*?)\]", COMPOSE) == ['"127.0.0.1:${CITY_PORT:-3032}:3032"']
    assert not re.search(r'user:\s*"?(0|root)\b', COMPOSE)
    hardened = COMPOSE.split("x-hardened: &hardened", 1)[1].split("\n\n", 1)[0]
    assert "read_only: true" in hardened and "cap_drop: [ALL]" in hardened and "no-new-privileges:true" in hardened


def test_the_planner_has_the_city_and_its_docker():
    block = service_block("planner")
    for target in ("/srv/city/app", "/srv/city/settings.toml", "/srv/city/workers", "/srv/city/projects",
                   "/var/run/docker.sock"):
        assert f"target: {target}" in block, target
    assert "<<: *hardened" in block and "city_push_key" in block and "XDG_RUNTIME_DIR" in block


def test_tester_does_not_mount_dispatcher_cleanup_paths():
    block = service_block("tester")
    assert "source: /srv/city/projects" not in block
    assert "source: /srv/city/previews" not in block


def test_the_planners_rules_and_settings_follow():
    settings = json.loads((REPO / "images/planner/managed-settings.json").read_text())
    assert settings["forceLoginMethod"] == "claudeai" and settings["allowedProviders"] == ["anthropic"]
    perms = settings["permissions"]
    assert perms["additionalDirectories"] == ["/srv/city"]
    assert "Bash(git push *)" in perms["ask"] and "Bash(docker system prune*)" in perms["ask"]
    assert perms["disableBypassPermissionsMode"] == "disable"
    rules = (REPO / "images/planner/CLAUDE.md").read_text()
    assert "## Changing the city" in rules and "city-security patch" in rules and "/srv/city/app/CLAUDE.md" in rules


def test_the_docker_cli_pins_match_the_security_image():
    def pins(path):
        return dict(re.findall(r"^ARG ((?:DOCKER|COMPOSE|BUILDX)_(?:VERSION|SHA256))=(\S+)", (REPO / path).read_text(),
                               re.M))
    planner_pins = pins("images/planner/Dockerfile")
    assert len(planner_pins) == 6 and planner_pins == pins("images/security/Dockerfile")


@pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0, reason="no git")
def test_git_and_ssh_are_set_up_for_the_city(tmp_path, monkeypatch):
    home, tmp, app = tmp_path / "home", tmp_path / "tmp", tmp_path / "app"
    for d in (home, tmp, app / ".git"):
        d.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    secret = tmp_path / "city_push_key"
    begin = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"         # built here: the pre-push scan blocks the literal
    secret.write_text(f"{begin}\nabc\n")
    secret.chmod(0o640)
    assert planner.setup_city_access(home, secret, tmp, app) == []
    key = tmp / "city-push-key"
    assert key.read_text().startswith(begin) and stat.S_IMODE(key.stat().st_mode) == 0o600
    config = (home / ".ssh" / "config").read_text()
    assert "Host github-city github.com" in config and f"IdentityFile {key}" in config
    assert "StrictHostKeyChecking yes" in config
    assert (home / ".ssh" / "known_hosts_city").read_text().startswith("github.com ssh-ed25519 ")
    safe = subprocess.run(["git", "config", "--global", "--get-all", "safe.directory"], capture_output=True,
                          text=True).stdout.split()
    assert safe == [str(app)]
    planner.setup_city_access(home, secret, tmp, app)                       # again: no duplicate entry
    assert subprocess.run(["git", "config", "--global", "--get-all", "safe.directory"], capture_output=True,
                          text=True).stdout.split() == [str(app)]
    secret.write_text("")
    missing = planner.setup_city_access(home, secret, tmp, tmp_path / "nowhere")
    assert any("no push key" in m for m in missing) and any("not mounted" in m for m in missing)


def test_the_repos_skills_reach_the_planner(tmp_path):
    app, home = tmp_path / "app", tmp_path / "home"
    for name in ("city-readme", "city-tests-metiers"):
        (app / ".claude/skills" / name / "evals/case-a").mkdir(parents=True)
        (app / ".claude/skills" / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: x\n---\n")
    (app / ".claude/skills/city-tests-metiers/references").mkdir()
    (app / ".claude/skills/city-tests-metiers/references/template.md").write_text("t")
    mine = home / ".claude/skills/my-own"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("mine")
    assert planner.sync_city_skills(home, app) == ["city-readme", "city-tests-metiers"]
    skills = home / ".claude/skills"
    assert (skills / "city-tests-metiers/references/template.md").read_text() == "t"
    assert not (skills / "city-readme/evals").exists()                     # test cases stay in the repo
    assert (mine / "SKILL.md").read_text() == "mine"                       # a hand-made skill is never touched
    import shutil
    shutil.rmtree(app / ".claude/skills/city-readme")                      # removed from the repo: removed here
    assert planner.sync_city_skills(home, app) == ["city-tests-metiers"]
    assert not (skills / "city-readme").exists() and (mine / "SKILL.md").exists()
    assert planner.sync_city_skills(home, tmp_path / "nowhere") == []
