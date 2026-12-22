"""Phase 4 without a database: the city MCP server (over real stdio, against a
fake planner API) and the planner container's entrypoint."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from city.mcp import server
from city.planner import __main__ as planner

REPO = Path(__file__).resolve().parents[1]


def test_planner_on_screen_keys_assets():
    template = (REPO / "city/web/templates/planner.html").read_text()
    script = REPO / "city/web/static/planner-keys.js"
    assert 'class="row tight small termkeys"' in template
    assert 'src="{{ base_path }}/static/planner-keys.js" defer' in template
    assert script.is_file() and "\\x1b" in script.read_text()
    for control in ('id="voice-start"', 'id="voice-language"', 'value="en-US"',
                    'value="fr-FR"', 'id="voice-transcript"', 'id="voice-send"',
                    'id="voice-clear"', 'Voice input needs Chrome, Edge or Safari.'):
        assert control in template
    assert 'src="{{ base_path }}/static/planner-voice.js" defer' in template


class FakeApi:
    """Records each request; answers like the city's planner API."""

    def __init__(self, token="t0ken"):
        self.token, self.calls = token, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                outer.calls.append((method, self.path, body, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != f"Bearer {outer.token}":
                    return self._reply(401, {"error": "a valid planner token is required"})
                if self.path.startswith("/city/api/planner/jobs/7") and method == "GET":
                    return self._reply(200, {"id": 7, "project": "site", "status": "in_review"})
                if self.path.endswith("/accept"):
                    return self._reply(409, {"error": "job 3 is ready: only a job in_review can be accepted"})
                return self._reply(200 if method == "GET" else 201, {"ok": True, "path": self.path})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/city/api/planner"

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()


@pytest.fixture
def mcp(tmp_path):
    token = tmp_path / "planner_token"
    token.write_text("t0ken\n")
    with FakeApi() as fake:
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO), "CITY_API": fake.url,
               "CITY_PLANNER_TOKEN_FILE": str(token), "CITY_PROJECTS_DIR": str(tmp_path / "projects")}
        yield fake, env, tmp_path


def converse(env, messages):
    """Run `python -m city.mcp` like Claude Code does and return its answers."""
    lines = "".join(json.dumps(m) + "\n" for m in messages)
    p = subprocess.run([sys.executable, "-m", "city.mcp"], input=lines, capture_output=True, text=True,
                       env=env, timeout=30)
    assert p.returncode == 0, p.stderr
    return [json.loads(x) for x in p.stdout.splitlines()]


def call(i, name, args):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


def test_mcp_handshake_and_tool_list(mcp):
    fake, env, _ = mcp
    out = converse(env, [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "ping"},
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
    ])
    assert [m["id"] for m in out] == [1, 2, 3, 4]                       # no answer to the notification
    init = out[0]["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["serverInfo"]["name"] == "city"
    assert init["capabilities"] == {"tools": {"listChanged": False}}
    names = [t["name"] for t in out[1]["result"]["tools"]]
    assert names == ["list_projects", "create_project", "clone_repo", "pause_project", "add_jobs", "list_jobs",
                     "get_report", "get_handoff", "accept", "retry", "split", "list_workers",
                     "build_job", "open_pull_request", "get_task", "list_reviews"]
    assert all(t["inputSchema"]["type"] == "object" for t in out[1]["result"]["tools"])
    assert out[2]["result"] == {} and out[3]["error"]["code"] == -32601
    assert fake.calls == []                                              # nothing called the API yet


def test_mcp_unknown_protocol_gets_the_newest(mcp):
    _, env, _ = mcp
    out = converse(env, [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999"}}])
    assert out[0]["result"]["protocolVersion"] == server.PROTOCOLS[0]


def test_mcp_tools_call_the_api_with_the_token(mcp):
    fake, env, _ = mcp
    jobs = [{"title": "T", "goal": "G", "done_criteria": "D", "depends_on": ["#1"]}]
    out = converse(env, [
        call(1, "add_jobs", {"project": "site", "jobs": jobs}),
        call(2, "list_jobs", {"project": "site", "status": "in_review"}),
        call(3, "retry", {"job_id": 5, "feedback": "Shorter."}),
        call(4, "pause_project", {"project": "site", "paused": False}),
        call(5, "clone_repo", {"url": "https://github.com/octocat/Hello-World"}),
        call(6, "accept", {"job_id": 3}),
        call(7, "list_workers", {}),
    ])
    assert [m["result"]["isError"] for m in out] == [False, False, False, False, False, True, False]
    assert "only a job in_review can be accepted (HTTP 409)" in out[5]["result"]["content"][0]["text"]
    sent = [(m, p, b) for m, p, b, _ in fake.calls]
    assert sent == [
        ("POST", "/city/api/planner/jobs", {"project": "site", "jobs": jobs}),
        ("GET", "/city/api/planner/jobs?project=site&status=in_review", None),
        ("POST", "/city/api/planner/jobs/5/retry", {"feedback": "Shorter."}),
        ("POST", "/city/api/planner/projects/site/pause", {"paused": False}),
        ("POST", "/city/api/planner/projects", {"url": "https://github.com/octocat/Hello-World", "name": None}),
        ("POST", "/city/api/planner/jobs/3/accept", {}),
        ("GET", "/city/api/planner/workers", None),
    ]
    assert {auth for *_, auth in fake.calls} == {"Bearer t0ken"}


def test_mcp_checks_arguments_before_calling(mcp):
    fake, env, _ = mcp
    out = converse(env, [
        call(1, "accept", {"job_id": "3; rm -rf /"}),
        call(2, "add_jobs", {"project": "../etc", "jobs": []}),
        call(3, "pause_project", {"project": "Site Name", "paused": True}),
        call(4, "nope", {}),
    ])
    assert out[0]["result"]["isError"] and "job_id" in out[0]["result"]["content"][0]["text"]
    assert out[1]["result"]["isError"] and out[2]["result"]["isError"]
    assert out[3]["error"]["code"] == -32602
    assert fake.calls == []


def test_mcp_reads_handoffs_from_the_projects_folder(mcp):
    _, env, tmp = mcp
    out = converse(env, [call(1, "get_handoff", {"job_id": 7})])
    assert json.loads(out[0]["result"]["content"][0]["text"])["handoff"] is None
    logs = tmp / "projects" / "site" / "logs" / "7"
    logs.mkdir(parents=True)
    (logs / "HANDOFF.md").write_text("## Next steps\n1. finish\n")
    out = converse(env, [call(1, "get_handoff", {"job_id": 7})])
    assert "## Next steps" in json.loads(out[0]["result"]["content"][0]["text"])["handoff"]


def test_mcp_without_token_or_api(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO), "CITY_API": "http://127.0.0.1:9/x",
           "CITY_PLANNER_TOKEN_FILE": str(tmp_path / "missing")}
    out = converse(env, [call(1, "list_projects", {})])
    assert out[0]["result"]["isError"] and "planner token" in out[0]["result"]["content"][0]["text"]
    (tmp_path / "missing").write_text("x")
    out = converse(env, [call(1, "list_projects", {})])
    assert out[0]["result"]["isError"] and "does not answer" in out[0]["result"]["content"][0]["text"]


def test_mcp_survives_garbage():
    assert server.handle([]) ["error"]["code"] == -32600
    assert server.handle({"jsonrpc": "2.0", "id": 1}) ["error"]["code"] == -32600
    assert server.handle({"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "x"}}) is None


# ---------- the planner container's entrypoint ----------

def test_paid_variables_and_settings_are_refused(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setattr(planner, "PROJECTS", tmp_path / "projects")
    assert planner.paid_problems({"HOME": str(home)}, home) == []
    assert planner.paid_problems({"ANTHROPIC_API_KEY": "x"}, home) == ["ANTHROPIC_API_KEY is set"]
    assert planner.paid_problems({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_BASE_URL": "http://x"}, home) == [
        "ANTHROPIC_BASE_URL is set", "CLAUDE_CODE_USE_BEDROCK is set"]
    (home / ".claude" / "settings.json").write_text(json.dumps({"apiKeyHelper": "/bin/key", "env": {
        "ANTHROPIC_AUTH_TOKEN": "y"}}))
    problems = planner.paid_problems({}, home)
    assert any("apiKeyHelper" in p for p in problems) and any("ANTHROPIC_AUTH_TOKEN" in p for p in problems)
    (home / ".claude" / "settings.json").write_text("{not json")
    assert planner.paid_problems({}, home) == []


def test_start_refuses_with_an_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        planner.start()


def test_notes_are_written_once(tmp_path):
    planner.write_projects_notes(tmp_path)
    assert "/etc/claude-code/CLAUDE.md" in (tmp_path / "CLAUDE.md").read_text()
    (tmp_path / "CLAUDE.md").write_text("mine")
    planner.write_projects_notes(tmp_path)
    assert (tmp_path / "CLAUDE.md").read_text() == "mine"


def test_ttyd_listens_only_on_the_socket_and_attaches_to_one_session():
    cmd = planner.ttyd_command("/run/planner/ttyd.sock", Path("/srv/city/projects"))
    assert cmd[:4] == ["ttyd", "--writable", "--interface", "/run/planner/ttyd.sock"]
    assert "--port" not in cmd and "-p" not in cmd
    tmux = cmd[cmd.index("tmux"):]
    assert tmux[:5] == ["tmux", "new-session", "-A", "-s", "planner"] and tmux[-2:] == ["city.planner", "session"]


def test_health(tmp_path, monkeypatch):
    import socket

    path = tmp_path / "ttyd.sock"
    monkeypatch.setattr(planner, "SOCKET", str(path))
    assert planner.health() == 1
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(path))
    try:
        assert planner.health() == 0
    finally:
        s.close()


def test_image_files_are_consistent():
    images = REPO / "images" / "planner"
    if not images.exists():
        pytest.skip("images/ is not in this image")
    settings = json.loads((images / "managed-settings.json").read_text())
    assert settings["forceLoginMethod"] == "claudeai" and settings["allowedProviders"] == ["anthropic"]
    perms = settings["permissions"]
    assert perms["disableBypassPermissionsMode"] == "disable"        # so the ask rules below always hold
    # Works on its own inside the container: no prompt for commands, edits or city tools...
    assert {"Bash", "Edit", "Write", "Read", "mcp__city__*"} <= set(perms["allow"])
    # ...but the shell-binding read block would ask for every heredoc or `python -`: file tools only.
    assert "blockReadsOutsideWorkingDirectories" not in perms and perms["blockFileToolReadsOutsideWorkingDirectories"]
    assert perms["blockWritesOutsideWorkingDirectories"] is True
    assert "Bash(git push *)" in perms["ask"] and "Bash(rm -rf *)" in perms["ask"]
    assert perms["defaultMode"] not in ("bypassPermissions", "auto")
    assert "apiKeyHelper" not in settings
    mcp = json.loads((images / "managed-mcp.json").read_text())
    assert mcp["mcpServers"]["city"]["args"] == ["-m", "city.mcp"]
    rules = (images / "CLAUDE.md").read_text()
    assert all(t["name"] in rules for t in server.TOOLS)
    # facts about the admin come only from the admin: questions jobs, sources, no scraping
    assert "`questions`" in rules and "must never invent" in rules and "Never scrape" in rules
    dockerfile = (images / "Dockerfile").read_text()
    assert "ANTHROPIC_API_KEY" not in dockerfile and "| bash" not in dockerfile.replace("`curl | bash`", "")


def test_the_planner_image_has_every_city_module_its_code_imports():
    """Only parts of the city are copied into it: a missing one crashes at the first use (the audit runs did)."""
    import re

    dockerfile = REPO / "images/planner/Dockerfile"
    if not dockerfile.is_file():
        pytest.skip("not in the image")
    copied = " ".join(re.findall(r"^COPY (city/.*)$", dockerfile.read_text(), re.M))
    for f in [*(REPO / "city/planner").glob("*.py"), *(REPO / "city/mcp").glob("*.py"), REPO / "city/audits.py"]:
        for module in re.findall(r"^\s*(?:from|import) city\.(\w+)", f.read_text(), re.M):
            assert f"city/{module}/" in copied or f"city/{module}.py" in copied, (f.name, module)
