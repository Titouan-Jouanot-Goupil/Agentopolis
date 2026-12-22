// Copy buttons and click-to-copy inline code (For admins page).
(function () {
  function copy(text, el) {
    function done(ok) {
      var old = el.getAttribute("data-label") || el.textContent;
      el.setAttribute("data-label", old);
      if (el.tagName === "BUTTON") { el.textContent = cityText(ok ? "Copied" : "Select and copy"); }
      el.classList.add(ok ? "copied" : "copy-failed");
      setTimeout(function () {
        if (el.tagName === "BUTTON") { el.textContent = old; }
        el.classList.remove("copied", "copy-failed");
      }, 1500);
    }
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(function () { done(true); }, function () { fallback(); });
    } else { fallback(); }
    function fallback() {
      var area = document.createElement("textarea");
      area.value = text; area.setAttribute("readonly", ""); area.style.position = "fixed"; area.style.opacity = "0";
      document.body.appendChild(area); area.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(area);
      done(ok);
    }
  }
  document.addEventListener("click", function (event) {
    var el = event.target.closest("[data-copy]");
    if (el) { copy(el.getAttribute("data-copy"), el); }
  });
  document.addEventListener("keydown", function (event) {
    var el = event.target.closest && event.target.closest("code[data-copy]");
    if (el && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); copy(el.getAttribute("data-copy"), el); }
  });
})();
