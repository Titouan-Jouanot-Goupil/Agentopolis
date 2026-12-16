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
  const projectCounts = new Map();
  const markNewJobs = () => {
    document.querySelectorAll("[data-project-queue]").forEach(badge => {
      const id = badge.dataset.projectId;
      const count = Number(badge.dataset.count);
      const previous = projectCounts.get(id);
      if (previous !== undefined && count > previous) {
        badge.classList.add("jobs-increased");
        window.setTimeout(() => badge.classList.remove("jobs-increased"), 800);
      }
      projectCounts.set(id, count);
    });
  };
  // The map's design (city/web/static/map-designs/<slug>/), remembered per browser.
  const designKey = "city-map-design";
  const readDesign = () => {
    try { return localStorage.getItem(designKey) || "classic"; } catch (_) { return "classic"; }
  };
  const applyDesign = () => {
    const pickers = document.querySelectorAll("[data-map-design]");
    let design = readDesign();
    const known = [...(pickers[0]?.options || [])].map(o => o.value);
    if (known.length && !known.includes(design)) design = "classic";
    document.querySelectorAll(".city-scene").forEach(scene => { scene.dataset.design = design; });
    pickers.forEach(select => { select.value = design; });
  };
  document.addEventListener("change", event => {
    const select = event.target.closest("[data-map-design]");
    if (!select) return;
    try { localStorage.setItem(designKey, select.value); } catch (_) { /* storage may be disabled */ }
    applyDesign();
  });
  setOff(readOff());
  applyDesign();
  markNewJobs();
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-motion-toggle]");
    if (!button) return;
    const off = button.getAttribute("aria-pressed") !== "true";
    try { localStorage.setItem(key, String(off)); } catch (_) { /* storage may be disabled */ }
    setOff(off);
  });
  const syncAfterSwap = () => {
    setOff(readOff());
    applyDesign();
    markNewJobs();
  };
  document.addEventListener("htmx:afterSwap", syncAfterSwap);
  document.addEventListener("htmx:afterSettle", syncAfterSwap);
  reduced.addEventListener?.("change", () => setOff(readOff()));
})();
