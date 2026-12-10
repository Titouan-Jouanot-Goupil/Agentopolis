"""The Status page's collector (city.dispatcher.stats) against a fake /proc and
a fake Docker API, and the page's view model and size filter."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from city.dispatcher import stats
from city.web.pages import fmt_size
from city.web.routes.status import view

STAT = "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 50 0 25 400 25 0 0 0 0 0\ncpu1 50 0 25 400 25 0 0 0 0 0\nintr 1\n"
STAT2 = "cpu  160 0 70 900 70 0 0 0 0 0\ncpu0 80 0 35 450 35 0 0 0 0 0\ncpu1 80 0 35 450 35 0 0 0 0 0\n"
MEMINFO = "MemTotal:        8000000 kB\nMemFree:  1000 kB\nMemAvailable:    6000000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"


class FakeDocker:
    def __init__(self):
        self.df_calls = 0
        self.usage = {"web": (1_000_000_000, 10_000_000_000), "job": (0, 10_000_000_000)}
        self.fail = False

    async def running(self):
        if self.fail:
            raise OSError("socket gone")
        return [
            {"Id": "web", "Names": ["/city-web-1"], "Labels": {"com.docker.compose.service": "web"}},
            {"Id": "job", "Names": ["/city-job-7-1-abc"], "Labels": {"city.role": "job", "city.job": "7",
                                                                       "city.worker": "codex-free"}},
        ]

    async def stats(self, cid):
        used, system = self.usage[cid]
        return {"cpu_stats": {"cpu_usage": {"total_usage": used}, "system_cpu_usage": system},
                "memory_stats": {"usage": 300 << 20, "limit": 400 << 20, "stats": {"inactive_file": 100 << 20}}}

    async def disk_usage(self):
        self.df_calls += 1
        return {"LayersSize": 12 << 30, "Images": [{}, {}],
                "Containers": [{"SizeRw": 4096}, {"SizeRw": None}],
                "Volumes": [{"Name": "city_pgdata", "UsageData": {"Size": 300 << 20}},
                            {"Name": "city_planner-run", "UsageData": {"Size": -1}}],
                "BuildCache": [{"Size": 10 << 30, "Shared": False}, {"Size": 5 << 30, "Shared": True}]}


@pytest.fixture
def proc(tmp_path):
    p = tmp_path / "proc"
    p.mkdir()
    (p / "stat").write_text(STAT)
    (p / "meminfo").write_text(MEMINFO)
    (p / "loadavg").write_text("0.50 0.40 0.30 1/200 1234\n")
    (p / "uptime").write_text("90000.5 1000.0\n")
    return p


def test_parsers():
    assert stats.cpu_times(STAT) == (150, 1000)               # idle 800 + iowait 50
    assert stats.cpu_count(STAT) == 2
    mem = stats.meminfo(MEMINFO)
    assert mem["MemTotal"] == 8_000_000 * 1024 and mem["MemAvailable"] == 6_000_000 * 1024
    assert stats.container_label({"Labels": {"city.role": "test", "city.worker": "codex-free"}}) == "test of codex-free"
    assert stats.container_label({"Labels": {"city.role": "git", "city.op": "clone"}}) == "git task (clone)"
    assert stats.container_label({"Labels": {}}) == "other"


def test_dir_usage_counts_blocks_without_following_links(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"x" * 10000)
    (tmp_path / "link").symlink_to("/usr")                      # not followed
    assert 10000 <= stats.dir_usage(tmp_path) < 1_000_000


def test_sampler_turns_counters_into_rates(proc, tmp_path):
    docker = FakeDocker()
    s = stats.Sampler(docker, tmp_path, proc)

    async def body():
        first = await s.snapshot()
        assert first["host"]["cpu_percent"] is None               # no previous reading yet
        assert first["host"]["cpus"] == 2 and first["host"]["load"] == [0.5, 0.4, 0.3]
        assert first["host"]["mem_total"] == 8_000_000 * 1024 and first["host"]["disk_total"] > 0
        assert [c["what"] for c in first["containers"]] == ["web", "job 7 on codex-free"]
        assert first["containers"][0]["mem_used"] == 200 << 20      # usage minus the file cache
        assert first["containers"][0]["cpu_percent"] is None
        assert first["disk"]["images"] == 12 << 30 and first["disk"]["build_cache"] == 10 << 30
        assert first["disk"]["containers"] == 4096
        assert {v["name"]: v["size"] for v in first["disk"]["volumes"]} == {"city_pgdata": 300 << 20,
                                                                           "city_planner-run": 0}
        (proc / "stat").write_text(STAT2)
        docker.usage = {"web": (1_500_000_000, 20_000_000_000), "job": (2_500_000_000, 20_000_000_000)}
        second = await s.snapshot()
        assert second["host"]["cpu_percent"] == 40.0              # 80 busy of 200 jiffies
        assert {c["what"]: c["cpu_percent"] for c in second["containers"]} == {"web": 5.0,
                                                                             "job 7 on codex-free": 25.0}
        assert docker.df_calls == 1                              # disk: every 10 minutes only
        docker.fail = True
        third = await s.snapshot()
        assert third["containers"] == [] and "containers: OSError" in third["errors"][0]
        assert third["host"]["cpu_percent"] is None and third["disk"] is not None   # no time passed

    asyncio.run(body())


def test_view_and_sizes(proc, tmp_path):
    s = stats.Sampler(FakeDocker(), tmp_path, proc)
    snap = asyncio.run(s.snapshot())
    snap["containers"][0]["cpu_percent"] = 5.0
    snap["containers"][1]["cpu_percent"] = 25.0
    now = datetime.now(UTC)
    v = view({**snap, "saved_at": now}, "city", now)
    assert v["mem_percent"] == 25.0 and not v["stale"] and v["uptime"] == "1 d 1 h"
    labels = [p["label"] for p in v["parts"]]
    assert labels[:2] == ["Docker images", "Build cache"] and "Database" in labels
    assert "Planner socket" not in labels                        # empty parts are left out
    assert v["city_total"] == sum(p["size"] for p in v["parts"])
    assert v["city_cpu"] == 30.0
    assert v["city_mem"] == sum(c["mem_used"] for c in snap["containers"])
    assert v["city_mem_percent"] == round(100 * v["city_mem"] / snap["host"]["mem_total"], 1)
    assert v["city_disk_percent"] == round(100 * v["city_total"] / (snap["host"]["disk_used"] + snap["host"]["disk_free"]), 1)
    web = v["containers"][0]
    assert web["limited"] and web["mem_percent"] == 50.0
    assert view({**snap, "saved_at": now - timedelta(minutes=5)}, "city", now)["stale"]
    assert view(None, "city", now) is None
    empty = view({**snap, "saved_at": now, "containers": []}, "city", now)
    assert empty["city_cpu"] == 0 and empty["city_mem"] == 0
    assert fmt_size(0) == "0 B" and fmt_size(2048) == "2 KiB" and fmt_size(3 << 30) == "3.0 GiB"
    assert fmt_size(1536 << 20) == "1.5 GiB" and fmt_size(5 << 40) == "5.0 TiB"
