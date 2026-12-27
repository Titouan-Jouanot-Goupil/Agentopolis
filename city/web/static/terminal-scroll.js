"use strict";

// Scrolls Claude Code with a finger. This script runs inside ttyd's page (city/web/routes/planner.py
// adds it). Claude Code draws on the terminal's second screen, which has no history to scroll: it
// scrolls by itself when it gets a mouse wheel, so each line the finger moves is sent as one.
(() => {
  const START = 8;                 // pixels before a touch is a scroll and no longer a tap
  const MOST = 12;                 // lines sent at once
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let last = null;                 // the finger: { x, y, at }, null when it is not ours
  let scrolling = false;
  let rest = 0;                    // pixels moved and not sent yet
  let speed = 0;                   // pixels per millisecond, for the glide after a flick
  let glide = 0;

  const terminal = () => (window.term && window.term.element ? window.term : null);

  function send(t, data) {
    if (typeof t.input === "function") t.input(data, false);
    else if (t._core && t._core.coreService) t._core.coreService.triggerDataEvent(data, false);
  }

  function scroll(t, pixels) {
    const screen = t.element.querySelector(".xterm-screen") || t.element;
    const line = screen.clientHeight / t.rows || 16;
    rest += pixels;
    const lines = Math.trunc(rest / line);
    if (!lines) return;
    rest -= lines * line;
    // 64: wheel up (the finger goes down, older text comes); 65: wheel down. In the middle of the screen.
    const wheel = `\x1b[<${lines > 0 ? 64 : 65};${Math.ceil(t.cols / 2)};${Math.ceil(t.rows / 2)}M`;
    send(t, wheel.repeat(Math.min(Math.abs(lines), MOST)));
  }

  function stop() {
    cancelAnimationFrame(glide);
    speed = 0;
    rest = 0;
  }

  document.addEventListener("touchstart", (event) => {
    stop();
    scrolling = false;
    const t = terminal();
    const finger = event.touches[0];
    // The first screen (no full-screen program) has a history that the terminal scrolls itself.
    last = t && event.touches.length === 1 && t.buffer.active.type === "alternate"
      ? { x: finger.clientX, y: finger.clientY, at: event.timeStamp } : null;
  }, { capture: true, passive: true });

  document.addEventListener("touchmove", (event) => {
    const t = terminal();
    if (!last || !t || event.touches.length !== 1) { last = null; return; }
    const { clientX: x, clientY: y } = event.touches[0];
    const moved = y - last.y;
    if (!scrolling) {
      if (Math.abs(moved) < START || Math.abs(moved) < Math.abs(x - last.x)) return;
      scrolling = true;
    }
    event.preventDefault();        // no tap at the end: the keyboard stays closed
    event.stopPropagation();
    const time = Math.max(1, event.timeStamp - last.at);
    speed = 0.6 * (moved / time) + 0.4 * speed;
    last = { x, y, at: event.timeStamp };
    scroll(t, moved);
  }, { capture: true, passive: false });

  document.addEventListener("touchend", (event) => {
    const flick = scrolling && last && event.timeStamp - last.at < 60 && Math.abs(speed) > 0.3;
    last = null;
    if (!flick || still) return;
    let before = performance.now();
    const step = (now) => {
      const t = terminal();
      const time = Math.min(50, now - before);
      before = now;
      speed *= Math.exp(-time / 325);
      if (!t || Math.abs(speed) < 0.05) { stop(); return; }
      scroll(t, speed * time);
      glide = requestAnimationFrame(step);
    };
    glide = requestAnimationFrame(step);
  }, { capture: true, passive: true });

  document.addEventListener("touchcancel", () => { last = null; stop(); }, { capture: true, passive: true });
})();
