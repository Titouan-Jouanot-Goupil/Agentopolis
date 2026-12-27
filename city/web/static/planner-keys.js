"use strict";

(() => {
  const keys = {
    esc: "\x1b",
    tab: "\t",
    up: "\x1b[A",
    down: "\x1b[B",
    left: "\x1b[D",
    right: "\x1b[C",
    ctrlc: "\x03",
    enter: "\r",
    pageup: "\x1b[5~",
    pagedown: "\x1b[6~",
    latest: "\x1b[1;5F",
  };
  const reading = ["pageup", "pagedown", "latest"];   // to read, not to type: the phone's keyboard stays closed

  document.querySelectorAll(".termkeys button[data-key]").forEach((button) => {
    button.addEventListener("mousedown", (event) => event.preventDefault());
    button.addEventListener("click", () => {
      try {
        const frame = document.querySelector("iframe.terminal");
        const w = frame && frame.contentWindow;
        const t = w && w.term;
        const data = keys[button.dataset.key];
        if (!t || data === undefined) return;
        if (typeof t.input === "function") {
          t.input(data, true);
        } else if (t._core && t._core.coreService &&
                   typeof t._core.coreService.triggerDataEvent === "function") {
          t._core.coreService.triggerDataEvent(data, true);
        } else {
          return;
        }
        if (!reading.includes(button.dataset.key)) t.focus();
      } catch (_) {
        // The terminal may be unavailable or cross-origin during navigation.
      }
    });
  });
})();
