"use strict";

import { forecastMatchesCapacity } from "./forecast-capacity.js";

export const SUCCESS_STATUSES = new Set([
  "OPTIMAL",
  "OPTIMAL_WITHIN_GAP",
  "FEASIBLE_WITH_GAP",
  "AC_FEASIBLE_FIXED_COMMITMENT",
  "AC_FEASIBLE_NATIVE",
]);

const initialTheme = (() => {
  try { return localStorage.getItem("sgh-theme") || "light"; }
  catch { return "light"; }
})();

const data = {
  health: null,
  scenario: null,
  scenarioMeta: null,
  scenarios: [],
  validation: null,
  result: null,
  resultScenario: null,
  resultOrigin: null,
  runArchiveMeta: null,
  history: [],
  experiments: [],
  comparisonResult: null,
  flexibilityResult: null,
  structureComparisonResult: null,
  stressResult: null,
  forecastResult: null,
  forecastHistory: null,
  dataHubStatus: null,
  dataHubConfig: null,
  deviceStatus: null,
  dayAheadPlan: null,
  multiscaleResult: null,
  realtimeResult: null,
  route: "overview",
  theme: initialTheme === "dark" ? "dark" : "light",
  runState: { status: "IDLE", message: "尚未开始求解" },
  topologyHour: 0,
};


const WORKFLOW_SNAPSHOT_KEY = "sgh-workflow-v24-capacity-bound";

export function workflowScenarioSignature(scenario) {
  if (!scenario || typeof scenario !== "object") return null;
  const canonical = (value) => Array.isArray(value) ? value.map(canonical)
    : value && typeof value === "object" ? Object.fromEntries(Object.keys(value).sort().map((key) => [key, canonical(value[key])])) : value;
  return JSON.stringify(canonical(scenario));
}

function persistWorkflowSnapshot() {
  try {
    if (!data.scenario) return;
    const payload = {
      signature: workflowScenarioSignature(data.scenario),
      forecastHistory: data.forecastHistory || null,
      forecastResult: data.forecastResult || null,
      dayAheadPlan: data.dayAheadPlan ? {
        run_id: data.dayAheadPlan.run_id || null,
        status: data.dayAheadPlan.status || null,
        electrolyzers: data.dayAheadPlan.electrolyzers || null,
        solver: data.dayAheadPlan.solver || null,
        forecast_sha256: data.dayAheadPlan.forecast_sha256 || null,
        ac_validation: data.dayAheadPlan.ac_validation || null,
      } : null,
      savedAt: new Date().toISOString(),
    };
    sessionStorage.setItem(WORKFLOW_SNAPSHOT_KEY, JSON.stringify(payload));
  } catch { /* workflow persistence is an optional convenience */ }
}

export function restoreWorkflowSnapshot(scenario) {
  try {
    const raw = sessionStorage.getItem(WORKFLOW_SNAPSHOT_KEY);
    if (!raw) return {};
    const saved = JSON.parse(raw);
    if (saved?.signature !== workflowScenarioSignature(scenario)) return {};
    const validForecast = forecastMatchesCapacity(scenario, saved.forecastResult);
    return {
      forecastHistory: saved.forecastHistory || null,
      forecastResult: validForecast ? saved.forecastResult : null,
      dayAheadPlan: validForecast ? saved.dayAheadPlan : null,
    };
  } catch { return {}; }
}

const listeners = new Set();

export const store = {
  get() { return data; },
  set(patch, reason = "state") {
    const scenario = Object.hasOwn(patch, "scenario") ? patch.scenario : data.scenario;
    if (data.scenario && scenario && workflowScenarioSignature(data.scenario) !== workflowScenarioSignature(scenario)) {
      patch = { result: null, resultScenario: null, resultOrigin: null, dayAheadPlan: null,
        multiscaleResult: null, realtimeResult: null, comparisonResult: null,
        flexibilityResult: null, structureComparisonResult: null, stressResult: null, ...patch };
    }
    const forecast = Object.hasOwn(patch, "forecastResult") ? patch.forecastResult : data.forecastResult;
    if (forecast && !forecastMatchesCapacity(scenario, forecast)) {
      patch = { ...patch, forecastResult: null, dayAheadPlan: null, multiscaleResult: null, realtimeResult: null };
    }
    if (patch.result && patch.resultOrigin === "new" &&
        workflowScenarioSignature(patch.resultScenario) !== workflowScenarioSignature(scenario)) {
      patch = { ...patch, result: null, resultScenario: null, resultOrigin: null,
        dayAheadPlan: null, multiscaleResult: null, realtimeResult: null };
    }
    Object.assign(data, patch);
    if (["forecastHistory", "forecastResult", "dayAheadPlan", "scenario"].some((key) => Object.prototype.hasOwnProperty.call(patch, key))) persistWorkflowSnapshot();
    listeners.forEach((listener) => listener(data, reason));
  },
  subscribe(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
};

export function setTheme(theme) {
  const safeTheme = theme === "dark" ? "dark" : "light";
  // Set the attribute first: listeners re-render on the store change, and themed canvases (the home wind field)
  // read it while mounting.
  document.documentElement.dataset.theme = safeTheme;
  store.set({ theme: safeTheme }, "theme");
  try { localStorage.setItem("sgh-theme", safeTheme); } catch { /* storage may be unavailable */ }
}

export function finiteNumber(value) {
  if (value === null || value === undefined || typeof value === "boolean") return null;
  if (typeof value === "string" && value.trim() === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function booleanLabel(value, trueLabel = "PASSED", falseLabel = "FAILED", missingLabel = "N/A") {
  if (value === true) return trueLabel;
  if (value === false) return falseLabel;
  return missingLabel;
}

export function hasDispatchSeries(result) {
  if (!result || typeof result !== "object") return false;
  const candidates = [
    result.series?.load_kw,
    result.series?.grid_import_kw,
    result.hydrogen?.production_kgph,
    result.hydrogen?.inventory_kg,
    ...Object.values(result.renewables || {}).flatMap((asset) => [asset?.available_kw, asset?.used_kw]),
    ...Object.values(result.electrolyzers || {}).flatMap((asset) => [asset?.power_kw, asset?.h2_kgph, asset?.on]),
  ];
  return candidates.some((values) => Array.isArray(values) && values.length > 0);
}

export function formatNumber(value, digits = 2) {
  const number = finiteNumber(value);
  if (number === null) return "—";
  return number.toLocaleString("zh-CN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function progressPercent(progress) {
  const number = finiteNumber(progress?.percent);
  return number === null ? null : Math.max(0, Math.min(100, number));
}

function progressElapsedSeconds(progress) {
  const candidate = finiteNumber(progress?._client_started_ms)
    ?? (progress?.started_at ? Date.parse(progress.started_at) : null);
  return candidate === null || !Number.isFinite(candidate)
    ? 0
    : Math.max(0, Math.floor((Date.now() - candidate) / 1000));
}

export function formatElapsed(seconds) {
  const total = Math.max(0, Math.floor(finiteNumber(seconds) ?? 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  return hours
    ? `${hours}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`
    : `${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

function progressUnitText(progress, unitLabel) {
  const completed = finiteNumber(progress?.completed_units);
  const total = finiteNumber(progress?.total_units);
  if (completed === null || total === null || total <= 0) return "等待计算单元";
  const done = Math.max(0, Math.floor(completed));
  const count = Math.max(1, Math.floor(total));
  const active = progress?.active_variant && String(progress?.state || "").toLowerCase() === "running"
    ? Math.min(count, done + 1)
    : Math.min(count, done);
  return progress?.active_variant && active > done
    ? `${unitLabel} ${active}/${count} · 已完成 ${done}`
    : `${unitLabel} ${active}/${count}`;
}

function progressCacheText(progress) {
  const hits = finiteNumber(progress?.cache?.hit_count);
  const misses = finiteNumber(progress?.cache?.miss_count);
  if (hits === null && misses === null && typeof progress?.cache?.hit === "boolean") {
    return progress.cache.hit ? "缓存命中" : "当前任务需新算";
  }
  if (hits === null && misses === null) return "缓存核验中";
  return `缓存命中 ${Math.max(0, Math.floor(hits || 0))} · 新算 ${Math.max(0, Math.floor(misses || 0))}`;
}

/**
 * Render a measured computation-progress panel. `aria-valuenow` and a numeric
 * percentage are deliberately omitted until the server reports a real value.
 */
export function operationProgressMarkup(progress, {
  id = "calculation",
  title = "工程计算",
  unitLabel = "阶段",
} = {}) {
  if (!progress) return "";
  const percent = progressPercent(progress);
  const determinate = percent !== null && progress.client_pending !== true;
  const stage = progress.stage_label || "正在等待计算引擎";
  const stateName = String(progress.state || "running").toLowerCase();
  const valueAttrs = determinate
    ? ` aria-valuenow="${Math.round(percent)}" aria-valuetext="${escapeHtml(stage)}，已完成 ${formatNumber(percent, 0)}%"`
    : ` aria-valuetext="${escapeHtml(stage)}，进度尚未由计算引擎返回"`;
  const variant = progress.active_variant ? escapeHtml(progress.active_variant) : "当前单元待分配";
  const announcement = determinate ? `${stage}，已完成 ${formatNumber(percent, 0)}%` : stage;
  return `<section class="research-progress ${determinate ? "is-determinate" : "is-indeterminate"} is-${escapeHtml(stateName)}" data-operation-progress="${escapeHtml(id)}">
    <span class="sr-only" role="status" aria-live="polite" aria-atomic="true" data-progress-announcement>${escapeHtml(announcement)}</span>
    <header><div><span>MEASURED COMPUTATION</span><strong>${escapeHtml(title)}</strong></div><output data-progress-percent>${stateName === "failed" ? "已中止" : determinate ? `${formatNumber(percent, 0)}%` : "计算中"}</output></header>
    <div class="research-progress-stage"><b data-progress-stage>${escapeHtml(stage)}</b><small data-progress-variant>${variant}</small></div>
    <div class="research-progress-track" role="progressbar" aria-label="${escapeHtml(title)}" aria-valuemin="0" aria-valuemax="100"${valueAttrs}><i data-progress-fill style="--measured-progress:${determinate ? percent : 0}%"></i></div>
    <footer><span data-progress-units>${escapeHtml(progressUnitText(progress, unitLabel))}</span><span data-progress-cache>${escapeHtml(progressCacheText(progress))}</span><span>已用时 <time data-progress-elapsed>${formatElapsed(progressElapsedSeconds(progress))}</time></span></footer>
  </section>`;
}

export function syncOperationProgress(root, id, progress, { unitLabel = "阶段" } = {}) {
  const panel = root?.querySelector?.(`[data-operation-progress="${id}"]`);
  if (!panel || !progress) return false;
  const percent = progressPercent(progress);
  const determinate = percent !== null && progress.client_pending !== true;
  const stage = progress.stage_label || "正在等待计算引擎";
  const stateName = String(progress.state || "running").toLowerCase();
  panel.className = `research-progress ${determinate ? "is-determinate" : "is-indeterminate"} is-${stateName.replace(/[^a-z0-9_-]/g, "")}`;
  const percentNode = panel.querySelector("[data-progress-percent]");
  if (percentNode) percentNode.textContent = stateName === "failed" ? "已中止" : determinate ? `${formatNumber(percent, 0)}%` : "计算中";
  const stageNode = panel.querySelector("[data-progress-stage]");
  if (stageNode) stageNode.textContent = stage;
  const variantNode = panel.querySelector("[data-progress-variant]");
  if (variantNode) variantNode.textContent = progress.active_variant || "当前单元待分配";
  const unitNode = panel.querySelector("[data-progress-units]");
  if (unitNode) unitNode.textContent = progressUnitText(progress, unitLabel);
  const cacheNode = panel.querySelector("[data-progress-cache]");
  if (cacheNode) cacheNode.textContent = progressCacheText(progress);
  const elapsedNode = panel.querySelector("[data-progress-elapsed]");
  if (elapsedNode) elapsedNode.textContent = formatElapsed(progressElapsedSeconds(progress));
  const announcementNode = panel.querySelector("[data-progress-announcement]");
  const announcement = determinate ? `${stage}，已完成 ${formatNumber(percent, 0)}%` : stage;
  if (announcementNode && announcementNode.textContent !== announcement) announcementNode.textContent = announcement;
  const bar = panel.querySelector('[role="progressbar"]');
  if (bar) {
    bar.setAttribute("aria-valuetext", determinate ? `${stage}，已完成 ${formatNumber(percent, 0)}%` : `${stage}，进度尚未由计算引擎返回`);
    if (determinate) bar.setAttribute("aria-valuenow", String(Math.round(percent)));
    else bar.removeAttribute("aria-valuenow");
  }
  const fill = panel.querySelector("[data-progress-fill]");
  if (fill) fill.style.setProperty("--measured-progress", `${determinate ? percent : 0}%`);
  return true;
}

export function scientific(value, digits = 3) {
  const number = finiteNumber(value);
  return number === null ? "—" : number.toExponential(digits);
}

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

export function deepClone(value) {
  return value == null ? value : JSON.parse(JSON.stringify(value));
}

export function sum(values) {
  return (values || []).reduce((total, value) => total + (finiteNumber(value) ?? 0), 0);
}

export function mean(values) {
  const clean = (values || []).map(finiteNumber).filter((value) => value !== null);
  return clean.length ? sum(clean) / clean.length : null;
}

export function standardDeviation(values) {
  const clean = (values || []).map(finiteNumber).filter((value) => value !== null);
  if (!clean.length) return null;
  const average = mean(clean);
  return Math.sqrt(clean.reduce((total, value) => total + ((value - average) ** 2), 0) / clean.length);
}

export function maxAbsoluteRamp(values) {
  let maximum = 0;
  for (let index = 1; index < (values || []).length; index += 1) {
    const current = finiteNumber(values[index]);
    const previous = finiteNumber(values[index - 1]);
    if (current !== null && previous !== null) maximum = Math.max(maximum, Math.abs(current - previous));
  }
  return maximum;
}

export function countRampEvents(values, threshold = 1e-6) {
  let count = 0;
  for (let index = 1; index < (values || []).length; index += 1) {
    const current = finiteNumber(values[index]);
    const previous = finiteNumber(values[index - 1]);
    if (current !== null && previous !== null && Math.abs(current - previous) > threshold) count += 1;
  }
  return count;
}

export function scenarioLabels(scenario) {
  const periods = scenario?.time?.periods ?? scenario?.load_multiplier?.length ?? 0;
  return scenario?.time?.labels?.length === periods
    ? scenario.time.labels
    : Array.from({ length: periods }, (_, index) => `${String(index).padStart(2, "0")}:00`);
}

export function stepHours(scenario) {
  return finiteNumber(scenario?.time?.step_hours) ?? 1;
}

export function isExecutableResult(result) {
  return Boolean(result && SUCCESS_STATUSES.has(result.status) && result.ac_validation?.passed);
}

export function statusClass(status) {
  if (SUCCESS_STATUSES.has(status)) return "success";
  if ([
    "INPUT_INVALID",
    "INFEASIBLE",
    "UNBOUNDED",
    "SOLVER_UNAVAILABLE",
    "SOLVER_ERROR",
    "SOLVER_LIMIT_NO_INCUMBENT",
    "VALIDATION_FAILED",
    "LOSS_VALIDATION_FAILED",
    "NUMERICAL_VALIDATION_FAILED",
    "MILP_VERIFICATION_FAILED",
    "INTERNAL_ERROR",
    "ERROR",
    "REQUEST_FAILED",
  ].includes(status)) return "failed";
  return "pending";
}

export function toast(message, type = "info", duration = 5200) {
  const region = document.querySelector("#toastRegion");
  if (!region) return;
  const item = document.createElement("div");
  item.className = `toast ${type}`;
  const icon = document.createElement("span");
  icon.className = "toast-symbol";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = type === "success" ? "✓" : ["error", "warning"].includes(type) ? "!" : "i";
  const copy = document.createElement("p");
  copy.textContent = message;
  const close = document.createElement("button");
  close.type = "button";
  close.className = "toast-dismiss";
  close.setAttribute("aria-label", "关闭提示");
  close.textContent = "×";
  close.addEventListener("click", () => item.remove());
  item.append(icon, copy, close);
  // Limit stacking without letting old messages conceal a newer recovery action.
  while (region.children.length >= 2) region.firstElementChild.remove();
  region.append(item);
  let timer;
  const schedule = () => { window.clearTimeout(timer); timer = window.setTimeout(() => item.remove(), duration); };
  item.addEventListener("pointerenter", () => window.clearTimeout(timer));
  item.addEventListener("pointerleave", schedule);
  item.addEventListener("focusin", () => window.clearTimeout(timer));
  item.addEventListener("focusout", schedule);
  schedule();
}

export function announceError(message) {
  const region = document.querySelector("#alertRegion");
  if (region) region.textContent = message;
  toast(message, "error", 7200);
}

export function downloadBlob(content, filename, type = "application/octet-stream") {
  const blob = content instanceof Blob ? content : new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

export function openDialog({ title, eyebrow = "DETAIL", body = "", actions = "" }) {
  const dialog = document.querySelector("#appDialog");
  document.querySelector("#dialogTitle").textContent = title;
  document.querySelector("#dialogEyebrow").textContent = eyebrow;
  document.querySelector("#dialogBody").innerHTML = body;
  document.querySelector("#dialogActions").innerHTML = actions;
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
  return dialog;
}

export function closeDialog() {
  const dialog = document.querySelector("#appDialog");
  if (dialog?.open && typeof dialog.close === "function") dialog.close();
  else dialog?.removeAttribute("open");
}

export function unwrapRun(payload) {
  const result = payload?.result || payload;
  if (result && !result.run_id && payload?.id) result.run_id = payload.id;
  const scenario = payload?.request?.scenario || payload?.scenario || null;
  return {
    result,
    scenario,
    request: payload?.request || null,
    archiveMeta: {
      id: payload?.id || result?.run_id || null,
      created_at: payload?.created_at || null,
      finished_at: payload?.finished_at || null,
      status: payload?.status || result?.status || null,
    },
  };
}
