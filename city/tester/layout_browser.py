"""Runs inside the layout check's browser container (images/scanners/layout), with no
network: serves the saved pages to a headless Chromium, measures each one at several
screen sizes and takes screenshots. city/tester/layout.py prepares /in and reads /out.
"""

import http.server
import json
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

IN, OUT = Path("/in"), Path("/out")
# name, width, height, device scale, screenshot
SCREENS = [("360x740", 360, 740, 1, True), ("390x844", 390, 844, 1, False), ("390x844@3x", 390, 844, 3, False),
           ("844x390", 844, 390, 1, False), ("768x1024", 768, 1024, 1, True), ("1280x800", 1280, 800, 1, True),
           ("1536x864", 1536, 864, 1, False),
           ("1280x800 zoomed 200%", 640, 400, 2, False), ("1920x1080", 1920, 1080, 1, False)]
MAX_SHOT = 6000              # pixels of a page kept in its screenshot

MEASURE = """() => {
  const W = document.documentElement.clientWidth;
  const css = e => getComputedStyle(e);
  const seen = e => { const r = e.getBoundingClientRect(), s = css(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.opacity !== '0'; };
  const name = e => (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '')
    + [...e.classList].slice(0, 3).map(c => '.' + c).join('')).slice(0, 90);
  const inside = e => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement)
    if (css(p).overflowX !== 'visible') return true; return false; };
  const all = [...document.body.querySelectorAll('*')].filter(e => !e.closest('svg') && seen(e));
  const wide = all.filter(e => e.getBoundingClientRect().right > W + 1 && !inside(e));
  const round = e => { const r = e.getBoundingClientRect();
    return Math.abs(r.width - r.height) <= 1.5 && parseFloat(css(e).borderTopLeftRadius) >= Math.min(r.width, r.height) / 2 - 1
      || css(e).borderTopLeftRadius === '50%' && Math.abs(r.width - r.height) <= 1.5; };
  const ownText = e => [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
  return {
    width: W, scroll: document.documentElement.scrollWidth,
    wide: wide.filter(e => !wide.some(o => o !== e && e.contains(o))).slice(0, 8)
      .map(e => [name(e), Math.round(e.getBoundingClientRect().right)]),
    cut: all.filter(e => ownText(e) && css(e).overflowX === 'hidden' && css(e).textOverflow !== 'ellipsis'
      && e.scrollWidth > e.clientWidth + 2).slice(0, 8).map(name),
    taps: all.filter(e => e.matches('button:not(.help):not(.help-close), select, .button, nav a, summary,'
      + ' input:not([type=hidden]):not([type=checkbox]):not([type=radio])'))
      .map(e => [name(e), Math.round(e.getBoundingClientRect().height)]).filter(x => x[1] < 44).slice(0, 12),
    small: all.filter(e => ownText(e) && parseFloat(css(e).fontSize) < 12)
      .map(e => [name(e), Math.round(parseFloat(css(e).fontSize) * 10) / 10]).slice(0, 12),
    over: (() => {                 // parts of the header on top of each other, or out of it
      const top = document.querySelector('header.top'); if (!top) return [];
      const parts = [...top.querySelectorAll('a, button, .who, .nav-toggle-label')].filter(seen).filter(e => !e.matches('.nav-toggle'));
      const box = e => e.getBoundingClientRect(), T = box(top), bad = [];
      parts.forEach((e, i) => { const r = box(e);
        if (r.bottom > T.bottom + 1 || r.left < -1) bad.push(name(e));
        for (const o of parts.slice(i + 1)) { const q = box(o);
          if (Math.min(r.right, q.right) - Math.max(r.left, q.left) > 2 && Math.min(r.bottom, q.bottom) - Math.max(r.top, q.top) > 2)
            bad.push(name(e) + ' over ' + name(o)); } });
      return bad.slice(0, 6); })(),
    help: all.filter(e => e.matches('button.help') && !round(e))
      .map(e => { const r = e.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; }).slice(0, 3),
  };
}"""


def serve(base: str, pages: dict) -> str:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            static = (IN / "static" / path.removeprefix(base + "/static/")).resolve()
            if path in pages:
                body, kind = (IN / "pages" / pages[path]).read_bytes(), "text/html; charset=utf-8"
            elif path.startswith(base + "/static/") and (IN / "static") in static.parents and static.is_file():
                body = static.read_bytes()
                kind = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}.get(
                    static.suffix, "application/octet-stream")
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def main() -> None:
    spec = json.loads((IN / "pages.json").read_text())           # {"base", "pages": [{"name", "file"}]}
    url = serve(spec["base"], {f"/page/{i}": p["file"] for i, p in enumerate(spec["pages"])})
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        for screen, width, height, scale, shot in SCREENS:
            context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=scale,
                                          service_workers="block", reduced_motion="reduce")
            tab = context.new_page()
            for i, page in enumerate(spec["pages"]):
                item = {"page": page["name"], "screen": screen, "width": width}
                try:
                    tab.goto(f"{url}/page/{i}", wait_until="load", timeout=20_000)
                    tab.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    tab.wait_for_timeout(100)
                    item.update(tab.evaluate(MEASURE))
                    if shot:
                        tab.evaluate("window.scrollTo(0, 0)")
                        size = tab.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
                        name = f"{i:02d}-{width}.jpg"
                        tab.screenshot(path=str(OUT / name), type="jpeg", quality=60, full_page=True,
                                       clip={"x": 0, "y": 0, "width": max(size[0], width), "height": min(size[1], MAX_SHOT)})
                        item["shot"] = name
                except Exception as exc:                         # noqa: BLE001 - one page never stops the others
                    item["error"] = f"{type(exc).__name__}: {exc}"[:300]
                results.append(item)
            context.close()
            print(f"{screen}: {len(spec['pages'])} pages", flush=True)
        browser.close()
    (OUT / "results.json").write_text(json.dumps(results))


if __name__ == "__main__":
    main()
