import html
import re

from fastapi.testclient import TestClient

from city.config import Settings
from city.web.app import create_app

from .conftest import SESSION_KEY, MemoryStore
from .test_web import add_admin, csrf_from, login


class CapabilityRecords:
    def __init__(self):
        self.worker = {
            "id": 1, "slug": "local", "name": "Local", "adapter": "aider", "status": "idle",
            "capabilities": ["code"], "config": {"enabled": True, "rank": 90, "save_for": ["code"],
                                                   "limits": {"job_minutes": 45}},
        }
        self.notified = False

    async def workers_list(self, include_removed=True):
        return [self.worker]

    async def worker_capability_records(self):
        return [{
            "worker_id": 1, "capability": "code", "runs": 4, "accepted": 2, "first_try": 1,
            "came_back": 2, "failed": 2, "average_attempts": 1.5,
            "median_minutes": 9.5, "timed_runs": 4, "capability_median_minutes": 8.0,
            "workers_with_data": 2, "job_minutes": 45,
        }]

    async def worker_capability_gaps(self):
        return [{"id": 42, "capability": "hard"}]

    async def worker_by_slug(self, slug):
        return self.worker if slug == self.worker["slug"] else None

    async def notify(self, _what):
        self.notified = True


def test_worker_capabilities_page_save_apply_csrf_and_login(tmp_path):
    workers = tmp_path / "workers"
    workers.mkdir()
    worker_file = workers / "local.toml"
    original = '''name = "Local"
adapter = "aider"
capabilities = ["code"] # keep this comment
rank = 90
save_for = ["code"]
enabled = true
# Keep this file comment.
[cost]
class = "free"
[model]
name = "ollama_chat/qwen2.5-coder:3b"
'''
    worker_file.write_text(original)
    records = CapabilityRecords()
    store = MemoryStore()
    app = create_app(Settings(workers_dir=str(workers)), store, SESSION_KEY, records=records)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        assert client.get("/city/workers/capabilities").status_code == 303
        add_admin(store)
        assert login(client).status_code == 303
        page = client.get("/city/workers/capabilities")
        assert page.status_code == 200
        assert ('<div class="capability-table-wrap" role="region" '
                'aria-label="Worker capability matrix" tabindex="0">') in page.text
        assert "rank 90" in page.text and "saves code" in page.text
        assert "Runs 4" in page.text and "Accepted 2" in page.text and "Avg. attempts 1.50" in page.text
        assert "9.5 min (4 runs)" in page.text and "All workers median:" in page.text and "8.0 min" in page.text
        assert "per-attempt event times" in page.text and "remove (too slow)" in page.text
        assert "no enabled worker has it" in page.text and "#42" in page.text
        assert re.search(r'name="capabilities" value="code" form="cap-local" checked', page.text)
        assert "remove" in page.text
        new_page = client.get("/city/workers/new")
        assert '<aside class="panel worker-preview">' in new_page.text
        assert 'name="rank"' in new_page.text and 'name="save_for"' in new_page.text
        edit_page = client.get("/city/workers/local/edit")
        assert '<label for="worker-file">Worker file (TOML)</label>' in edit_page.text
        assert "rank" in edit_page.text and 'save_for = ["code"]' in html.unescape(edit_page.text)
        preview_form = {
            "csrf": csrf_from(new_page), "slug": "new-worker", "name": "New worker", "adapter": "aider",
            "capabilities": ["code"], "rank": "101", "save_for": [], "max_running": "1",
            "job_minutes": "45", "cost_class": "free", "model_name": "ollama_chat/qwen2.5-coder:3b",
            "model_endpoint": "http://ollama:11434", "model_edit_format": "whole",
        }
        bad_rank = client.post("/city/workers/preview", data=preview_form)
        assert bad_rank.status_code == 200 and "Rank: a whole number from 1 to 100" in bad_rank.text
        bad_save_for = client.post("/city/workers/preview",
                                   data={**preview_form, "rank": "50", "save_for": "hard"})
        assert bad_save_for.status_code == 200 and "save_for must be a list" in bad_save_for.text

        applied = client.post("/city/workers/capabilities/local",
                              data={"csrf": csrf_from(page), "action": "apply"})
        assert applied.status_code == 200 and "Recommendations applied" in applied.text
        assert not re.search(r'name="capabilities" value="code" form="cap-local" checked', applied.text)
        assert worker_file.read_text() == original
        assert not records.notified

        refused = client.post("/city/workers/capabilities/local",
                              data={"csrf": "invalid", "action": "save", "capabilities": "research"})
        assert refused.status_code == 403 and worker_file.read_text() == original

        invalid_save = client.post("/city/workers/capabilities/local",
                                   data={"csrf": csrf_from(page), "action": "save", "capabilities": "research"})
        assert invalid_save.status_code == 400 and "save_for" in invalid_save.text
        assert worker_file.read_text() == original

        saved = client.post("/city/workers/capabilities/local",
                            data={"csrf": csrf_from(page), "action": "save",
                                  "capabilities": ["research", "code"]})
        assert saved.status_code == 303 and records.notified
        updated = worker_file.read_text()
        assert 'capabilities = ["research", "code"] # keep this comment' in updated
        assert "# Keep this file comment." in updated
        assert '[model]\nname = "ollama_chat/qwen2.5-coder:3b"' in updated

        edit_page = client.get("/city/workers/local/edit")
        sha = re.search(r'name="sha" value="([0-9a-f]+)"', edit_page.text).group(1)
        invalid_text = updated.replace("rank = 90", "rank = 101")
        invalid_edit = client.post("/city/workers/local/edit",
                                   data={"csrf": csrf_from(edit_page), "sha": sha, "text": invalid_text})
        assert invalid_edit.status_code == 400 and "rank must be a whole number from 1 to 100" in invalid_edit.text
        assert worker_file.read_text() == updated
        edit_page = client.get("/city/workers/local/edit")
        sha = re.search(r'name="sha" value="([0-9a-f]+)"', edit_page.text).group(1)
        valid_text = updated.replace("rank = 90", "rank = 75")
        edited = client.post("/city/workers/local/edit",
                             data={"csrf": csrf_from(edit_page), "sha": sha, "text": valid_text})
        assert edited.status_code == 303 and "rank = 75" in worker_file.read_text()
