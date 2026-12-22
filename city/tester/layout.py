"""The layout check (issue #22): every page of the website at phone, tablet and desktop
sizes, zoomed too, in a real browser: what sticks out of the screen, is cut, too small to
tap or to read, and screenshots to look at.

The browser never touches the city: the website renders its own pages, signed in, and
hands over their HTML (city/web/pagecheck.py); the browser container opens those files
with no network and no session. The last run's screenshots stay in WORKDIR/layout.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from city.tester import scanners
from city.tester.run import WORKDIR, TestRun

REQUEST_KEY, PAGES_KEY = "layout_request", "layout_pages"
SHOTS = WORKDIR / "layout"
STATIC = Path(__file__).resolve().parent.parent / "web" / "static"
WAIT_SECONDS = 180
PHONE = 480                  # tap targets count on screens up to this wide


async def pages(records) -> dict:
    """Ask the website for its pages: {"base", "pages": [{"name", "html"}]}."""
    await records.state_delete(PAGES_KEY)
    await records.state_set(REQUEST_KEY, {"asked": datetime.now(UTC).isoformat()})
    try:
        for _ in range(WAIT_SECONDS // 3):
            await asyncio.sleep(3)
            answer = await records.state_get(PAGES_KEY)
            if answer:
                return answer
    finally:
        await records.state_delete(REQUEST_KEY)
        await records.state_delete(PAGES_KEY)
    raise RuntimeError(f"the website did not hand over its pages in {WAIT_SECONDS} s")


def problems(results: list[dict]) -> list[tuple[str, str, str, str]]:
    """(key, severity, title, detail), one per page and kind of problem, all its screens together."""
    found: dict[tuple[str, str], dict] = {}

    def add(kind: str, item: dict, what: list[str]) -> None:
        entry = found.setdefault((item["page"], kind), {"screens": [], "what": []})
        entry["screens"].append(item["screen"])
        entry["what"] += [w for w in what if w not in entry["what"]]

    for item in results:
        if item.get("error"):
            add("error", item, [item["error"]])
            continue
        if item["scroll"] > item["width"] + 1:
            add("overflow", item, [f"{n} ends at {right} px of {item['width']}" for n, right in item["wide"]]
                or [f"the page is {item['scroll']} px wide"])
        if item["cut"]:
            add("cut", item, item["cut"])
        if item["taps"] and item["width"] <= PHONE:
            add("tap", item, [f"{n} is {h} px high" for n, h in item["taps"]])
        if item.get("over"):
            add("over", item, item["over"])
        if item["small"]:
            add("text", item, [f"{n} is {size} px" for n, size in item["small"]])
        if item["help"]:
            add("help", item, [f"{w} x {h} px" for w, h in item["help"]])
    titles = {"error": ("medium", "could not be opened"), "overflow": ("medium", "is wider than the screen"),
              "cut": ("low", "has cut text"), "tap": ("low", "has buttons under 44 px"),
              "text": ("low", "has text under 12 px"), "help": ("low", "has ? buttons that are not round"),
              "over": ("medium", "has a header whose parts overlap")}
    out = []
    for (page, kind), entry in sorted(found.items()):
        severity, words = titles[kind]
        out.append((f"{kind}:{page}", severity, f"{page} {words} at {', '.join(entry['screens'])}"[:200],
                    "; ".join(entry["what"][:12])))
    return out


def prepare(folder: Path, answer: dict) -> None:
    (folder / "in" / "pages").mkdir(parents=True)
    (folder / "out").mkdir()
    (folder / "out").chmod(0o777)                       # the browser runs as another user
    names = []
    for i, page in enumerate(answer["pages"]):
        (folder / "in" / "pages" / f"{i}.html").write_text(page["html"], encoding="utf-8")
        names.append({"name": page["name"], "file": f"{i}.html"})
    (folder / "in" / "pages.json").write_text(json.dumps({"base": answer["base"], "pages": names}))
    shutil.copytree(STATIC, folder / "in" / "static")
    shutil.copy(Path(__file__).with_name("layout_browser.py"), folder / "in" / "layout_browser.py")
    for root, dirs, files in os.walk(folder / "in"):
        for name in dirs:
            os.chmod(Path(root) / name, 0o755)
        for name in files:
            os.chmod(Path(root) / name, 0o644)
    folder.chmod(0o755)
    (folder / "in").chmod(0o755)


def clear(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():                        # the folder itself is mounted in the website
        shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)


async def check(svc, run: TestRun) -> str | None:
    answer = await pages(svc.records)
    run.log(f"{len(answer['pages'])} pages from the website")
    folder = SHOTS / str(run.run_id)
    await asyncio.to_thread(clear, SHOTS)
    await asyncio.to_thread(prepare, folder, answer)
    cmd = scanners.hardened(scanners.LAYOUT, network="none", memory="1536m")
    cmd = [*cmd[:-1], "-v", f"{folder}/in:/in:ro", "-v", f"{folder}/out:/out", cmd[-1], "/in/layout_browser.py"]
    async with scanners.scanner_image(scanners.LAYOUT):
        code, out = await scanners.run_cmd(cmd, timeout=1800, keep=None)
    run.log(out[-3000:])
    try:
        results = json.loads((folder / "out" / "results.json").read_text())
    except (OSError, ValueError):
        run.log(f"the browser gave no results (exit {code})")
        run.summary["error"] = f"no results from the browser (exit {code})"
        return "failed"
    await asyncio.to_thread(shutil.rmtree, folder / "in", True)
    for key, severity, title, detail in problems(results):
        run.find(key, severity, title, detail)
    run.summary["pages"] = len(answer["pages"])
    run.summary["screens"] = len({r["screen"] for r in results})
    run.summary["shots"] = [f"{r['shot']} {r['page']}" for r in results if r.get("shot")]
    return None
