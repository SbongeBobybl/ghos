"use strict";

// Workspace motion for every route except the overview: one entrance per route visit,
// a scroll reveal for the plates that start below the fold, and a single gold line that
// slides between tabs. Decoration only — it reads no simulation data, changes no business
// handler and leaves re-rendered content alone, so a tab click or a poll never replays it.
// Styles live in css/workspace-instrument.css.

// Outermost blocks of a workspace page. The masthead animates through its own CSS rules.
export const RISE_SELECTOR = [
  ".tabs", ".scenario-tabs", ".mts-workflow-strip", ".result-verdict", ".kpi",
  ".card", ".studio-panel", ".v249-card", ".chart-card", ".v249-progress-card",
  ".mts-datahub", ".forecast-primary-panel", ".rolling-control-bar", ".rolling-empty-state", ".mts-performance",
  ".rolling-player", ".mts-realtime-panel", ".dc-status-grid > article", ".dc-live-panel", ".dc-connect-panel",
  ".dc-developer-tools", ".dc-trace-details", ".scenario-browser", ".scenario-identity", ".scenario-stat-row",
  ".scenario-quick-actions", ".engineering-comparison-shell", ".lab-supplement", ".pareto-workbench",
  ".stress-result-header", ".stress-comparison", ".stress-data-details", ".renewable-ledger", ".empty-panel",
].join(",");
export const TAB_LIST_SELECTOR = ".tabs, .scenario-tabs";
export const TAB_SELECTED_SELECTOR = '[aria-selected="true"], .tab-button.active, .scenario-tab.active';
export const SCALE_SELECTOR = "#topologyTimeline, #mtsTimeline";

const FOLD = 0.94;            // share of the viewport that counts as "already on screen"
const STAGGER_CAP = 7;        // later blocks share the last delay instead of queueing
const REARM_MS = 600;         // a bootstrap re-render inside this window restarts the entrance
const LATE_MS = 1600;         // blocks inserted within this window still join the entrance
const SETTLE_MS = 2400;       // longest entrance transition plus its stagger

/** Split blocks into those that enter with the page and those that wait for scrolling. */
export function planEntrance(tops, viewportHeight) {
  let order = 0;
  return tops.map((top) => (top < viewportHeight * FOLD
    ? { state: "in", index: Math.min(order++, STAGGER_CAP) }
    : { state: "wait", index: 0 }));
}

/** Keep only elements that have no ancestor in the same list. */
export function outermost(elements) {
  const set = new Set(elements);
  return elements.filter((element) => {
    for (let parent = element.parentElement; parent; parent = parent.parentElement) if (set.has(parent)) return false;
    return true;
  });
}

/** Intervals between hour marks on a day scrubber: 23 for 24 hourly steps, 23.75 for 96 quarter-hours. */
export function scaleDivisions(min, max) {
  const span = Number(max) - Number(min || 0);
  if (!(span > 0)) return null;
  const perMark = span > 47 ? Math.round((span + 1) / 24) : 1;
  return span / perMark;
}

/** Position of the tab line inside its (possibly scrolling) tab list. */
export function inkGeometry(tab) {
  return tab ? { x: Math.round(tab.offsetLeft), w: Math.round(tab.offsetWidth) } : null;
}

export function createWorkspaceInstrument({ root, win = globalThis.window, motionEnabled = () => true } = {}) {
  if (!root) throw new Error("Workspace instrument root is required");
  if (root._workspaceInstrument) return root._workspaceInstrument;
  const doc = root.ownerDocument;
  const inkMemory = new Map();
  const timers = new Set();
  let disposed = false, route = null, entranceAt = 0, frame = 0, generation = 0;

  const now = () => win.performance?.now?.() ?? Date.now();
  const later = (fn, ms) => { const id = win.setTimeout(() => { timers.delete(id); fn(); }, ms); timers.add(id); return id; };
  const isWorkspace = () => Boolean(root.dataset.routePage) && root.dataset.routePage !== "overview";
  const isLoading = () => !root.firstElementChild || root.firstElementChild.classList.contains("page-loading");

  const reveal = typeof win.IntersectionObserver === "function" ? new win.IntersectionObserver((entries) => {
    let batch = 0;
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      reveal.unobserve(entry.target);
      entry.target.style.setProperty("--gxw-i", String(Math.min(batch++, 3)));
      entry.target.dataset.gxwRise = "in";
      settle(entry.target);
    }
  }, { rootMargin: "0px 0px -6% 0px", threshold: 0.04 }) : null;

  // Hand the element back to its own styles once its transition has finished.
  function settle(element, delay = SETTLE_MS) {
    later(() => {
      if (element.dataset.gxwRise !== "in") return;
      delete element.dataset.gxwRise;
      element.style.removeProperty("--gxw-i");
    }, delay);
  }

  function clearEntrance() {
    reveal?.disconnect();
    if (frame) win.cancelAnimationFrame(frame);
    frame = 0;
    delete root.dataset.gxwEnter;
    for (const element of root.querySelectorAll("[data-gxw-rise]")) {
      delete element.dataset.gxwRise;
      element.style.removeProperty("--gxw-i");
    }
  }

  function startEntrance() {
    clearEntrance();
    if (!isWorkspace() || !motionEnabled()) return;
    const run = ++generation;
    const blocks = outermost([...root.querySelectorAll(RISE_SELECTOR)]).filter((element) => element.offsetParent !== null);
    const plan = planEntrance(blocks.map((element) => element.getBoundingClientRect().top), win.innerHeight || 0);
    root.dataset.gxwEnter = "prime";
    blocks.forEach((element, i) => {
      element.dataset.gxwRise = plan[i].state;
      element.style.setProperty("--gxw-i", String(plan[i].index));
      if (plan[i].state === "wait") { if (reveal) reveal.observe(element); else element.dataset.gxwRise = "in"; }
    });
    // Two frames: the primed state has to be painted before the transition can run.
    frame = win.requestAnimationFrame(() => {
      frame = win.requestAnimationFrame(() => {
        frame = 0;
        if (disposed || run !== generation) return;
        root.dataset.gxwEnter = "play";
        later(() => {
          if (disposed || run !== generation) return;
          root.dataset.gxwEnter = "done";
          for (const element of root.querySelectorAll('[data-gxw-rise="in"]')) settle(element, 0);
        }, SETTLE_MS);
      });
    });
  }

  // Blocks a page inserts a moment after its first paint (an async tab body, a chart grid) join
  // the same entrance through the scroll-reveal path instead of popping in beside it.
  function adoptLateBlocks() {
    if (!reveal || !["prime", "play"].includes(root.dataset.gxwEnter) || now() - entranceAt > LATE_MS) return;
    for (const element of outermost([...root.querySelectorAll(RISE_SELECTOR)])) {
      if (element.dataset.gxwRise || element.closest("[data-gxw-rise]") || element.offsetParent === null) continue;
      element.dataset.gxwRise = "wait";
      reveal.observe(element);
    }
  }

  function syncInk({ animate = true } = {}) {
    if (!isWorkspace()) return;
    for (const list of root.querySelectorAll(TAB_LIST_SELECTOR)) {
      const next = inkGeometry(list.querySelector(TAB_SELECTED_SELECTOR));
      if (!next) { delete list.dataset.gxwInk; continue; }
      const key = `${root.dataset.routePage}|${list.className}`;
      const previous = inkMemory.get(key);
      const fresh = !list.dataset.gxwInk;
      const place = ({ x, w }) => { list.style.setProperty("--gxw-ink-x", `${x}px`); list.style.setProperty("--gxw-ink-w", `${w}px`); };
      const moved = previous && (previous.x !== next.x || previous.w !== next.w);
      if (animate && moved && motionEnabled()) {
        if (fresh) { list.dataset.gxwInk = "hold"; place(previous); void list.offsetWidth; } // start from where the line was before the re-render
        list.dataset.gxwInk = "slide";
      } else if (fresh || moved || !animate) {
        list.dataset.gxwInk = "hold"; // unchanged geometry leaves a running slide alone
      }
      place(next);
      inkMemory.set(key, next);
    }
  }

  function syncScales() {
    for (const input of root.querySelectorAll(SCALE_SELECTOR)) {
      const divisions = scaleDivisions(input.min, input.max);
      if (divisions) input.style.setProperty("--gxw-scale-n", String(divisions));
    }
  }

  function refresh() {
    if (disposed) return;
    const nextRoute = root.dataset.routePage || null;
    if (nextRoute !== route) {
      route = nextRoute;
      entranceAt = 0;
      clearEntrance();
    }
    if (!isWorkspace() || isLoading()) return;
    if (!entranceAt) { entranceAt = now(); startEntrance(); }
    // The first paint of a route is often followed by one bootstrap re-render; restart for it.
    else if (now() - entranceAt < REARM_MS && root.dataset.gxwEnter && !root.querySelector("[data-gxw-rise]")) startEntrance();
    else adoptLateBlocks();
    syncInk();
    syncScales();
  }

  const observer = new win.MutationObserver(refresh);
  observer.observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ["aria-selected", "data-route-page"] });
  const onResize = () => syncInk({ animate: false });
  win.addEventListener("resize", onResize, { passive: true });
  doc.fonts?.ready?.then?.(() => { if (!disposed) syncInk({ animate: false }); });

  const controller = {
    refresh,
    getState: () => ({ disposed, route, entrance: root.dataset.gxwEnter || null }),
    dispose() {
      if (disposed) return;
      disposed = true;
      observer.disconnect();
      win.removeEventListener("resize", onResize);
      for (const id of timers) win.clearTimeout(id);
      timers.clear();
      clearEntrance();
      for (const list of root.querySelectorAll("[data-gxw-ink]")) {
        delete list.dataset.gxwInk;
        list.style.removeProperty("--gxw-ink-x");
        list.style.removeProperty("--gxw-ink-w");
      }
      if (root._workspaceInstrument === controller) delete root._workspaceInstrument;
    },
  };
  root._workspaceInstrument = controller;
  refresh();
  return controller;
}
