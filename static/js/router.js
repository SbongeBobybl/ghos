"use strict";

import { api, ApiError } from "./api.js";
import { enhanceResearchPage, initializeResearchMotion, isResearchMotionEnabled } from "./ambient.js";
import { renderOverview } from "./overview.js";
import { disposeHomeExperience } from "./home-experience.js";
import { disposeHomeOrbit } from "./home-orbit.js";
import { createHeaderNavigation, MENU_CATEGORY } from "./header-navigation.js";
import { createWorkspaceTabNavigation } from "./workspace-tab-navigation.js";
import { createWorkspaceInstrument } from "./workspace-instrument.js";
import { announceError, escapeHtml, restoreWorkflowSnapshot, setTheme, store } from "./state.js";

// V5 keeps the overview bundle small. Large workspaces are imported only when the
// user opens them instead of blocking the first home-screen paint.
const ROUTES = {
  overview: { title: "系统总览", eyebrow: "PLATFORM OVERVIEW", render: renderOverview },
  scenarios: { title: "数据与场景", eyebrow: "DATA & SCENARIO CENTER", load: () => import("./scenarios.js").then((m) => m.renderScenarios) },
  devices: { title: "设备与数据", eyebrow: "FIELD DATA & RS485", load: () => import("./devices.js").then((m) => m.renderDevices) },
  topology: { title: "配电网拓扑", eyebrow: "IEEE 33-BUS FEEDER", load: () => import("./topology-page.js").then((m) => m.renderTopologyPage) },
  optimizer: { title: "优化调度", eyebrow: "DAY-AHEAD OPTIMIZATION", load: () => import("./optimizer.js").then((m) => m.renderOptimizer) },
  multiscale: { title: "预测与滚动", eyebrow: "FORECAST & MULTI-TIMESCALE", load: () => import("./multiscale.js").then((m) => m.renderMultiscale) },
  results: { title: "结果分析", eyebrow: "SCIENTIFIC ANALYSIS", load: () => import("./results.js").then((m) => m.renderResults) },
  comparison: { title: "方案实验", eyebrow: "SCENARIO LAB", load: () => import("./comparison.js").then((m) => m.renderComparison) },
  stress: { title: "极限工况", eyebrow: "RESILIENCE LAB", load: () => import("./stress.js").then((m) => m.renderStress) },
  history: { title: "运行档案", eyebrow: "SQLITE RUN ARCHIVE", load: () => import("./history.js").then((m) => m.renderHistory) },
};

const routeRenderers = new Map([["overview", renderOverview]]);
const routeLoads = new Map();

function loadRouteRenderer(route) {
  if (routeRenderers.has(route)) return Promise.resolve(routeRenderers.get(route));
  if (routeLoads.has(route)) return routeLoads.get(route);
  const loader = ROUTES[route]?.load;
  if (!loader) return Promise.reject(new Error(`Missing route renderer: ${route}`));
  const promise = loader().then((renderer) => {
    routeRenderers.set(route, renderer);
    routeLoads.delete(route);
    return renderer;
  }).catch((error) => {
    routeLoads.delete(route);
    throw error;
  });
  routeLoads.set(route, promise);
  return promise;
}

let previousRoute = null;
let headerNavigation = null;
const SILENT_RENDER_REASONS = new Set(["health-loaded", "data-hub-poll", "device-center-poll"]);

function routeFromHash() {
  const route = window.location.hash.replace(/^#\/?/, "").split(/[/?]/)[0] || "overview";
  return ROUTES[route] ? route : "overview";
}

function syncThemeControl(theme) {
  const button = document.querySelector("#themeToggle");
  if (!button) return;
  const dark = theme === "dark";
  const label = button.querySelector("[data-theme-label]");
  if (label) label.textContent = dark ? "深色" : "浅色";
  button.setAttribute("aria-label", dark ? "切换为浅色主题" : "切换为深色主题");
}

function updateChrome(state) {
  const meta = ROUTES[state.route];
  // The home photo hero is the page heading; a second overview row is redundant.
  document.querySelector(".topbar").hidden = state.route === "overview";
  document.querySelector("#pageTitle").textContent = meta.title;
  document.querySelector("#pageEyebrow").textContent = meta.eyebrow;
  document.querySelector("#currentScenarioName").textContent = state.scenarioMeta?.name || state.scenario?.name || "尚未载入";
  document.querySelectorAll("[data-route]").forEach((item) => {
    const active = item.dataset.route === state.route;
    const parentActive = item.matches(".primary-nav a") && item.dataset.route === MENU_CATEGORY[state.route];
    item.classList.toggle("active", active || parentActive);
    if (active) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  syncThemeControl(state.theme);
  const badge = document.querySelector("#healthBadge");
  if (state.health?.ok && state.health?.solver_self_test?.ok) {
    badge.className = "status-pill ok";
    badge.innerHTML = `<span class="status-indicator" aria-hidden="true"></span><span>${escapeHtml(state.health.solver_self_test.solver || "C++")} ${escapeHtml(state.health.solver_self_test.solver_version || "")} · 就绪</span>`;
  } else if (state.health?.initializing) {
    badge.className = "status-pill pending";
    badge.innerHTML = '<span class="status-indicator" aria-hidden="true"></span><span>计算引擎初始化中</span>';
  } else if (state.health) {
    badge.className = "status-pill error";
    badge.innerHTML = '<span class="status-indicator" aria-hidden="true"></span><span>计算服务异常</span>';
  }
}

function render(reason = "state") {
  const state = store.get();
  updateChrome(state);

  // Background bootstrap data should not repeatedly rebuild the current page.
  // This is especially important on the overview where SVG topology and Canvas charts are non-trivial.
  const routeSpecificReason = {
    "health-loaded": null,
    "scenarios-loaded": "scenarios",
    "history-loaded": "history",
    "experiments-loaded": "comparison",
  }[reason];
  if (SILENT_RENDER_REASONS.has(reason) || (routeSpecificReason && routeSpecificReason !== state.route)) return;

  const root = document.querySelector("#pageRoot");
  disposeHomeExperience(root);
  disposeHomeOrbit(root);
  root.dataset.routePage = state.route;
  document.body.dataset.routePage = state.route;
  const renderer = routeRenderers.get(state.route);
  if (renderer) {
    renderer(root, state);
    window.requestAnimationFrame(() => enhanceResearchPage(root, state.route));
  } else {
    const requestedRoute = state.route;
    root.innerHTML = '<div class="page-loading"><span class="loader" aria-hidden="true"></span><p>正在打开工作区</p></div>';
    loadRouteRenderer(requestedRoute).then((loadedRenderer) => {
      if (store.get().route !== requestedRoute) return;
      loadedRenderer(root, store.get());
      window.requestAnimationFrame(() => enhanceResearchPage(root, requestedRoute));
    }).catch((error) => announceError(`工作区载入失败：${error?.message || "未知错误"}`));
  }
  if (previousRoute !== state.route) {
    document.querySelector("#page-content").scrollTop = 0;
    // The editorial shell uses document scrolling, not the legacy inner scroller.
    window.scrollTo({ top: 0, behavior: "instant" });
    if (reason === "route") document.querySelector("#page-content").focus({ preventScroll: true });
    previousRoute = state.route;
  }
}

function onRouteChange() {
  const route = routeFromHash();
  store.set({ route }, "route");
  headerNavigation?.closeAll();
}

function bindShell() {
  headerNavigation = createHeaderNavigation({ root: document.querySelector(".global-header") });
  createWorkspaceTabNavigation({ root: document.querySelector("#pageRoot") });
  createWorkspaceInstrument({ root: document.querySelector("#pageRoot"), motionEnabled: isResearchMotionEnabled });
  document.querySelector("#themeToggle").addEventListener("click", () => {
    const next = store.get().theme === "dark" ? "light" : "dark";
    setTheme(next);
  });
  window.addEventListener("hashchange", onRouteChange);
}

async function initialize() {
  bindShell();
  initializeResearchMotion();
  setTheme(store.get().theme);
  // Store listeners receive (state, reason); render expects the reason, not the state object.
  store.subscribe((_state, reason) => render(reason));
  const route = routeFromHash();
  store.set({ route }, "route");

  // Critical path: fetch only the default scenario. The overview is already visible
  // before this request completes, so users never wait on archive or experiment APIs.
  try {
    const payload = await api.defaultScenario();
    const restoredWorkflow = restoreWorkflowSnapshot(payload.scenario);
    store.set({
      scenario: payload.scenario,
      scenarioMeta: {
        id: "S01", name: "S01 标准日", category: "内置基准",
        description: payload.scenario?.description || "IEEE 33 默认算例",
        source_label: "后端默认场景", is_builtin: true,
      },
      validation: { ...payload.validation, valid: !(payload.validation?.errors?.length) },
      ...restoredWorkflow,
    }, "default-loaded");
  } catch (error) {
    announceError(`默认场景载入失败：${error?.message || "未知错误"}`);
  }

  // Non-critical data loads after first content paint. This prevents slow SQLite
  // archive reads or solver health checks from delaying the home screen.
  const defer = window.requestIdleCallback
    ? (fn) => window.requestIdleCallback(fn, { timeout: 700 })
    : (fn) => window.setTimeout(fn, 120);

  defer(() => {
    let attempts = 0;
    const pollHealth = async () => {
      attempts += 1;
      try {
        const health = await api.health();
        store.set({ health }, "health-loaded");
        window.setTimeout(pollHealth, 20000);
        return;
      } catch (error) {
        try {
          const runtime = await api.runtimeHealth();
          const initializing = runtime?.ok && !runtime?.native_engine?.available;
          store.set({ health: { ok: false, initializing, runtime, error: error?.message } }, "health-loaded");
          if (initializing && attempts < 180) {
            window.setTimeout(pollHealth, 2000);
            return;
          }
        } catch (_) {}
        store.set({ health: { ok: false, initializing: false, error: error?.message } }, "health-loaded");
        if (attempts < 30) window.setTimeout(pollHealth, 3000);
      }
    };
    pollHealth();
  });

  defer(async () => {
    try {
      const payload = await api.listScenarios();
      store.set({ scenarios: payload.scenarios || [] }, "scenarios-loaded");
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) announceError(`场景库载入失败：${error.message}`);
    }
  });

  defer(async () => {
    try {
      const payload = await api.listRuns(80);
      const runs = payload.runs || [];
      store.set({ history: runs }, "history-loaded");
      // Archives are passive evidence, never an implicit workspace mutation.
      // Loading the latest run here could pair an old result with the current
      // default scenario and silently contaminate dashboard conclusions.
    } catch { /* archive is optional during bootstrap */ }
  });

  defer(async () => {
    try {
      const payload = await api.listExperiments(20);
      store.set({ experiments: payload.experiments || [] }, "experiments-loaded");
    } catch { /* experiments are loaded on demand as well */ }
  });
}

initialize();
