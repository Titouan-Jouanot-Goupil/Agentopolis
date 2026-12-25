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
      button.textContent = off ? button.dataset.labelOn : button.dataset.labelOff;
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
  // A job accepted while the page is open sends a truck to the gate, once. The page sees its ids
  // in data-done on each building; the first reading, and any refresh, only learn them. The live
  // block is replaced every 2 seconds, so a running truck is put back with its elapsed time.
  const TRUCK_MS = 4000;
  const seenDone = new Map();
  const trucks = [];
  let doneKnown = false;
  const trucksSync = () => {
    const now = Date.now();
    if (!document.querySelector(".iso-building[data-project]")) {   // another design: only learn the ids on return
      doneKnown = false;
      seenDone.clear();
      trucks.length = 0;
    }
    document.querySelectorAll(".iso-building[data-project]").forEach(b => {
      const ids = (b.dataset.done || "").split(",").filter(Boolean);
      const before = seenDone.get(b.dataset.project);
      if (doneKnown && before) ids.filter(id => !before.has(id)).forEach(() => {
        trucks.push({ project: b.dataset.project, start: now });
      });
      seenDone.set(b.dataset.project, new Set([...(before || []), ...ids]));
    });
    if (document.querySelector(".iso-building[data-project]")) doneKnown = true;
    while (trucks.length && now - trucks[0].start > TRUCK_MS) trucks.shift();
    document.querySelectorAll(".iso-truck").forEach(t => t.remove());      // put back below, not twice
    if (document.documentElement.classList.contains("animations-off")) return;
    const template = document.getElementById("iso-truck-template");
    const ground = document.querySelector(".iso-ground");
    if (!template || !ground) return;
    trucks.forEach(t => {
      const b = ground.querySelector(`.iso-building[data-project="${t.project}"]`);
      if (!b) return;
      const truck = template.content.firstElementChild.cloneNode(true);
      truck.className += " " + [...b.classList].filter(c => /^i[xy]\d+$/.test(c)).join(" ");
      truck.style.setProperty("--dx", b.dataset.gateDx);
      truck.style.setProperty("--dy", b.dataset.gateDy);
      truck.style.setProperty("--elapsed", `${((now - t.start) / 1000).toFixed(2)}s`);
      ground.appendChild(truck);
    });
  };
  // The map's design (city/web/static/map-designs/<slug>/), remembered per browser.
  const designKey = "city-map-design";
  const readDesign = () => {
    try { return localStorage.getItem(designKey) || "classic"; } catch (_) { return "classic"; }
  };
  const applyDesign = () => {
    const buttons = [...document.querySelectorAll("[data-map-design]")];
    let design = readDesign();
    if (buttons.length && !buttons.some(b => b.dataset.mapDesign === design)) design = "classic";
    document.querySelectorAll(".city-scene").forEach(scene => { scene.dataset.design = design; });
    buttons.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.mapDesign === design)));
  };
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-map-design]");
    if (!button) return;
    try { localStorage.setItem(designKey, button.dataset.mapDesign); } catch (_) { /* storage may be disabled */ }
    applyDesign();
    window.htmx?.ajax("GET", document.getElementById("city-live").getAttribute("hx-get"),
      { target: "#city-live", swap: "outerHTML", source: "#city-live" });       // its picture, now
  });
  // A refresh asks for the design on the screen only.
  document.addEventListener("htmx:configRequest", event => {
    if (event.target.id === "city-live") event.detail.parameters.design = readDesign();
  });
  // The live block is replaced every 2 seconds. The view's turn, and the clock that keeps
  // long animations from starting again, are put back on each new copy of the map.
  let turns = 0;
  const applyView = () => {
    document.querySelectorAll(".city-scene").forEach(scene => {
      scene.style.setProperty("--turn", `${turns * 90}deg`);
    });
  };
  const applyClock = () => {
    const clock = `${((Date.now() / 1000) % 3600).toFixed(2)}s`;
    document.querySelectorAll(".city-scene").forEach(scene => scene.style.setProperty("--clock", clock));
  };
  const turn = by => { turns += by; applyView(); };
  let drag = null;
  let dragged = false;
  document.addEventListener("pointerdown", event => {
    dragged = false;
    if (event.isPrimary && event.target.closest("[data-map-drag]")) drag = event.clientX;
  });
  document.addEventListener("pointermove", event => {
    if (drag === null || Math.abs(event.clientX - drag) < 60) return;
    turn(event.clientX > drag ? -1 : 1);
    drag = event.clientX;
    dragged = true;
  });
  const drop = () => { drag = null; };
  document.addEventListener("pointerup", drop);
  document.addEventListener("pointercancel", drop);
  document.addEventListener("dragstart", event => {
    if (event.target.closest?.("[data-map-drag]")) event.preventDefault();     // a link would be dragged instead
  });
  // The end of a drag is not a click on the building under it.
  document.addEventListener("click", event => {
    if (dragged && event.target.closest("[data-map-drag]")) event.preventDefault();
    dragged = false;
  }, true);
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-map-turn]");
    if (button) turn(Number(button.dataset.mapTurn));
  });
  document.addEventListener("keydown", event => {
    if (!event.target.closest?.(".map-layout-isometric") || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    turn(event.key === "ArrowLeft" ? -1 : 1);
  });
  setOff(readOff());
  applyDesign();
  applyClock();
  markNewJobs();
  trucksSync();
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-motion-toggle]");
    if (!button) return;
    const off = button.getAttribute("aria-pressed") !== "true";
    try { localStorage.setItem(key, String(off)); } catch (_) { /* storage may be disabled */ }
    setOff(off);
  });
  const syncAfterSwap = () => {
    setOff(readOff());
    trucksSync();
    applyDesign();
    applyView();
    markNewJobs();
  };
  document.addEventListener("htmx:afterSwap", () => { syncAfterSwap(); applyClock(); });
  document.addEventListener("htmx:afterSettle", syncAfterSwap);
  reduced.addEventListener?.("change", () => setOff(readOff()));
})();
