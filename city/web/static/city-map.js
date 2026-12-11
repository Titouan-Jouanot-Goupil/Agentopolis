(() => {
  const key = "city-map-animations-off";
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const readOff = () => {
    try { return localStorage.getItem(key) === "true"; } catch (_) { return false; }
  };
  const setOff = off => {
    document.documentElement.classList.toggle("animations-off", off || reduced.matches);
    document.querySelectorAll("[data-motion-toggle]").forEach(button => {
      button.setAttribute("aria-pressed", String(off));
      button.textContent = off ? "Animations on" : "Animations off";
      button.title = off ? "Turn city map animations on" : "Turn city map animations off";
    });
  };
  setOff(readOff());
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-motion-toggle]");
    if (!button) return;
    const off = button.getAttribute("aria-pressed") !== "true";
    try { localStorage.setItem(key, String(off)); } catch (_) { /* storage may be disabled */ }
    setOff(off);
  });
  const syncAfterSwap = () => setOff(readOff());
  document.addEventListener("htmx:afterSwap", syncAfterSwap);
  document.addEventListener("htmx:afterSettle", syncAfterSwap);
  reduced.addEventListener?.("change", () => setOff(readOff()));
})();
