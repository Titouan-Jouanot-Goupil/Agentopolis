"use strict";

(() => {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const start = document.getElementById("voice-start");
  const unsupported = document.getElementById("voice-unsupported");
  const language = document.getElementById("voice-language");
  const transcript = document.getElementById("voice-transcript");
  const send = document.getElementById("voice-send");
  const clear = document.getElementById("voice-clear");
  const controls = document.querySelector(".planner-voice");

  if (!Recognition) {
    controls.querySelectorAll("label, select, textarea, #voice-send, #voice-clear").forEach((el) => {
      el.hidden = true;
    });
    unsupported.hidden = false;
    return;
  }

  start.hidden = false;
  try {
    const saved = window.localStorage.getItem("planner-voice-language");
    if (saved === "en-US" || saved === "fr-FR") language.value = saved;
  } catch (_) {
    // Storage can be disabled by the browser.
  }
  language.addEventListener("change", () => {
    try { window.localStorage.setItem("planner-voice-language", language.value); } catch (_) {}
  });

  let recognition = null;
  let finalText = "";
  start.addEventListener("click", () => {
    if (recognition) {
      recognition.stop();
      return;
    }
    recognition = new Recognition();
    recognition.lang = language.value;
    recognition.continuous = true;
    recognition.interimResults = true;
    finalText = transcript.value;
    recognition.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const text = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalText += text;
        else interim += text;
      }
      transcript.value = finalText + interim;
    };
    recognition.onerror = () => { recognition = null; start.textContent = cityText("🎙 Dictate"); };
    recognition.onend = () => { recognition = null; start.textContent = cityText("🎙 Dictate"); };
    recognition.start();
    start.textContent = cityText("Stop dictation");
  });

  send.addEventListener("click", () => {
    const value = transcript.value;
    if (!value) return;
    try {
      const frame = document.querySelector("iframe.terminal");
      const w = frame && frame.contentWindow;
      const t = w && w.term;
      if (!t) return;
      if (typeof t.input === "function") t.input(value, true);
      else if (t._core && t._core.coreService &&
               typeof t._core.coreService.triggerDataEvent === "function") {
        t._core.coreService.triggerDataEvent(value, true);
      } else return;
      t.focus();
    } catch (_) {
      // The terminal may be unavailable or cross-origin during navigation.
    }
  });
  clear.addEventListener("click", () => { transcript.value = ""; finalText = ""; });
})();
