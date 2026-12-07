"use strict";

import { forecastMatchesCapacity } from "./forecast-capacity.js";

import { voltageObjectiveSpec, voltageObjectiveValue } from "./objective-semantics.js";

import { assetSvg } from "./asset-visuals.js";
import { electrolyzerDispatch } from "./dispatch-visuals.js";
import { dispatchDiagnostic } from "./dispatch-diagnostics.js";

import { api } from "./api.js";
import { drawBarChart, drawDonutChart, drawLineChart, drawScatterChart, legendHtml } from "./charts.js";
import { mountTopology } from "./topology.js";
import { icon } from "./icons.js";
import { announceError, deepClone, escapeHtml, finiteNumber, formatNumber, isExecutableResult, operationProgressMarkup, scenarioLabels, scientific, store, syncOperationProgress, toast } from "./state.js";

let selectedMode = "complete";
let pendingParetoId = null;
let optimizerProgress = null;
let optimizerProgressTimer = null;
const paretoDisclosureState = new WeakMap();

function restoreParetoDisclosure(root, result) {
  const details = root.querySelector(".pareto-selection-method");
  if (details && result) details.open = paretoDisclosureState.get(result) === true;
}

function stopOptimizerProgressTimer() {
  if (optimizerProgressTimer !== null) window.clearInterval(optimizerProgressTimer);
  optimizerProgressTimer = null;
}

function ensureOptimizerProgressTimer() {
  stopOptimizerProgressTimer();
  optimizerProgressTimer = window.setInterval(() => {
    if (!String(window.location.hash || "").includes("optimizer") || !optimizerProgress) {
      stopOptimizerProgressTimer();
      return;
    }
    syncOperationProgress(document, "optimizer-calculation", optimizerProgress, { unitLabel: selectedMode === "complete" ? "计算单元" : "阶段" });
  }, 1000);
}

function beginOptimizerProgress(stageLabel) {
  optimizerProgress = {
    operation: "optimize",
    state: "running",
    stage: "client_preflight",
    stage_label: stageLabel,
    percent: null,
    completed_units: null,
    total_units: null,
    client_pending: true,
    _client_started_ms: Date.now(),
  };
  ensureOptimizerProgressTimer();
}

function updateOptimizerProgress(snapshot) {
  optimizerProgress = {
    ...optimizerProgress,
    ...snapshot,
    client_pending: snapshot?.client_pending === true,
    _client_started_ms: optimizerProgress?._client_started_ms ?? Date.now(),
  };
  syncOperationProgress(document, "optimizer-calculation", optimizerProgress, { unitLabel: selectedMode === "complete" ? "计算单元" : "阶段" });
}

function finishOptimizerProgress() {
  stopOptimizerProgressTimer();
  optimizerProgress = null;
}

function retireOptimizerProgress(delayMs = 1400) {
  stopOptimizerProgressTimer();
  const completed = optimizerProgress;
  window.setTimeout(() => {
    if (optimizerProgress !== completed) return;
    optimizerProgress = null;
    if (String(window.location.hash || "").includes("optimizer")) store.set({}, "optimizer-progress-cleared");
  }, delayMs);
}

function failOptimizerProgress(message) {
  stopOptimizerProgressTimer();
  if (optimizerProgress?.state === "failed" && optimizerProgress?.client_pending === false) {
    syncOperationProgress(document, "optimizer-calculation", optimizerProgress, { unitLabel: selectedMode === "complete" ? "计算单元" : "阶段" });
    return;
  }
  updateOptimizerProgress({ state: "failed", stage: "failed", stage_label: `计算中止：${message}`, client_pending: true, percent: null });
}

// V25.3: solver parameters are real, persistent UI state.
// Each compute mode keeps its own draft so switching modes no longer resets values.
const solverParameterDraft = {
  quick: { populationSize: 36, generations: 22, mutationRate: 0.055, paretoPoints: 4 },
  complete: { populationSize: 84, generations: 72, mutationRate: 0.045, paretoPoints: 7 },
  audit: { timeLimit: 180, mipGap: 0.0001, lossIterations: 5 },
};

const OPTIMIZER_ICONS = {
  forecast: `<path class="op-icon-wash" d="M3.2 17.5c2.7-5.5 5.2-7 8-4.3 2.4 2.4 4.2 1.2 8-5.7v10z"/><path d="M3.5 18V5.2M3.5 18.5h17"/><path d="M5.2 15.8c2.2-4 4.1-5.4 6.1-3.2 2.3 2.5 4.6.5 7.5-5.3"/><circle cx="11.3" cy="12.6" r="1.25"/><circle cx="18.8" cy="7.3" r="1.25"/>`,
  strategy: `<path class="op-icon-wash" d="M5 6.3h14v11.4H5z"/><circle cx="7.2" cy="7" r="2.2"/><circle cx="16.8" cy="8.2" r="2.2"/><circle cx="12" cy="16.6" r="2.2"/><path d="m8.9 8.3 5.8-.1M8.5 8.6l2.5 6M15.8 10l-2.7 4.7"/>`,
  fast: `<path class="op-icon-wash" d="M4 17.4a8.6 8.6 0 0 1 16 0z"/><path d="M4 17.4a8.6 8.6 0 1 1 16 0M6.8 15.8h10.4"/><path d="M12 13.8 16.7 7"/><circle cx="12" cy="13.8" r="1.45"/><path d="M6.4 8.6 8 10M17.6 8.6 16 10M12 5v2"/>`,
  pareto: `<path class="op-icon-wash" d="M4.2 18V6h15.6v12z"/><path d="M4 4.5v15h16"/><path d="M6.8 16.8c2.1-.3 2.8-3.6 5-4.3 1.8-.6 2.8.6 4.1-1.2 1-1.3 1.4-3 2.2-5"/><circle cx="6.8" cy="16.8" r="1.3"/><circle cx="11.8" cy="12.5" r="1.3"/><circle cx="15.9" cy="11.3" r="1.3"/><circle cx="18.1" cy="6.3" r="1.3"/>`,
  validate: `<path class="op-icon-wash" d="M12 3 19 5.8v5.6c0 4.3-2.5 7.6-7 9.6-4.5-2-7-5.3-7-9.6V5.8z"/><path d="M12 3 19 5.8v5.6c0 4.3-2.5 7.6-7 9.6-4.5-2-7-5.3-7-9.6V5.8z"/><path d="m8.4 12.1 2.3 2.3 5-5.2"/>`,
  ac: `<path class="op-icon-wash" d="M4 15.8c2.4-6.1 4.8-6.1 7.2 0 2.4 6.1 4.8 6.1 7.2 0V20H4z"/><path d="M3.5 12c2.7-6.8 5.3-6.8 8 0s5.3 6.8 8 0"/><path d="M4 20h16M12 4v3"/>`,
  intraday: `<circle class="op-icon-wash" cx="12" cy="12" r="8.3"/><path d="M5 8.1A8 8 0 0 1 18.5 6M18.5 3.6V6h-2.6"/><path d="M19 15.9A8 8 0 0 1 5.5 18M5.5 20.4V18h2.6"/><path d="M12 7.7v4.6l3 1.8"/>`,
  topology: `<path class="op-icon-wash" d="M4.5 6.2h5v5h-5zm10 6.7h5v5h-5z"/><circle cx="6.9" cy="8.7" r="2.4"/><circle cx="17" cy="6.8" r="2.4"/><circle cx="17" cy="15.5" r="2.4"/><path d="M9.3 8.2 14.6 7M8.7 10.2l6.4 4.1M17 9.2v3.9"/>`,
  capacity: `<rect class="op-icon-wash" x="4" y="12.5" width="3.5" height="7" rx="1"/><rect class="op-icon-wash" x="10.2" y="8.5" width="3.5" height="11" rx="1"/><rect class="op-icon-wash" x="16.5" y="4" width="3.5" height="15.5" rx="1"/><path d="M4 20h16M4.2 12.5h3.2V20H4.2zm6.1-4h3.2V20h-3.2zm6.2-4.5h3.2v16h-3.2z"/>`,
  renewable: `<circle class="op-icon-wash" cx="7.1" cy="7.2" r="3.2"/><circle cx="7.1" cy="7.2" r="2.1"/><path d="M7.1 2.5v1.3M7.1 10.6v1.3M2.4 7.2h1.3M10.5 7.2h1.3M3.8 3.9l1 1M10.4 3.9l-1 1"/><circle cx="16.4" cy="12.6" r="1.2"/><path d="M16.4 11.4c.8-3 2.1-4.7 4-5.3.3 2.2-.8 4.2-3 5.7M17.4 13.3c2.8.8 4.4 2.1 5 4-2.2.3-4.1-.7-5.4-2.8M15.5 13.5c-.8 2.8-2.1 4.4-4 5 .1-2.1 1.1-4 3-5.2M16.4 13.8v7"/>`,
  database: `<ellipse class="op-icon-wash" cx="12" cy="6" rx="7" ry="3"/><ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v6c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12v5.8c0 1.7 3.1 3 7 3s7-1.3 7-3V12"/>`,
  certificate: `<path class="op-icon-wash" d="M6 3.5h9l3 3v9H6z"/><path d="M6 3.5h9l3 3v9H6zM15 3.5v3h3M8.5 9.2h6.5M8.5 12h4.2"/><circle cx="16" cy="17.4" r="3"/><path d="m14.6 20-.3 2 1.7-1 1.7 1-.3-2"/>`,
  play: `<circle class="op-icon-wash" cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="8.5"/><path class="op-icon-solid" d="m10 8.3 5.8 3.7-5.8 3.7z"/>`,
  settings: `<circle class="op-icon-wash" cx="12" cy="12" r="4"/><circle cx="12" cy="12" r="2.6"/><path d="M19.4 13.3a7.5 7.5 0 0 0 0-2.6l2-1.5-2-3.3-2.5 1a8.2 8.2 0 0 0-2.2-1.3L14.3 3h-4.6l-.4 2.6A8.2 8.2 0 0 0 7.1 7l-2.5-1-2 3.3 2 1.5a7.5 7.5 0 0 0 0 2.6l-2 1.5 2 3.3 2.5-1a8.2 8.2 0 0 0 2.2 1.3l.4 2.6h4.6l.4-2.6a8.2 8.2 0 0 0 2.2-1.3l2.5 1 2-3.3z"/>`,
  back: `<path d="M19.5 12H5.2M10.2 6.8 5 12l5.2 5.2"/>`,
  next: `<path d="M4.5 12h14.3M13.8 6.8 19 12l-5.2 5.2"/>`,
  check: `<circle class="op-icon-wash" cx="12" cy="12" r="9"/><path d="m7.5 12 3 3 6-6.3"/>`,
  scenario: `<path class="op-icon-wash" d="m12 3 8 4.2-8 4.2-8-4.2z"/><path d="m12 3 8 4.2-8 4.2-8-4.2zM5 11l7 3.7 7-3.7M5 15l7 3.7 7-3.7"/>`,
};

function opIcon(name, className = "") {
  const body = OPTIMIZER_ICONS[name] || OPTIMIZER_ICONS.strategy;
  return `<svg class="op-icon ${className}" viewBox="0 0 24 24" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
}

function modeCards(running) {
  const quickSelected = selectedMode === "quick";
  const completeSelected = selectedMode === "complete";
  return `<div class="v249-mode-switch ux25-mode-switch" role="radiogroup" aria-label="计算模式">
    <label class="v249-mode-card ux25-mode-option quick ${quickSelected ? "selected" : ""}" data-motion-card>
      <input type="radio" name="computeMode" value="quick" ${quickSelected ? "checked" : ""} ${running ? "disabled" : ""}>
      <span class="ux25-mode-no">01</span>
      <div class="v249-mode-body"><strong>快速调度</strong><small>${solverParameterDraft.quick.populationSize} × ${solverParameterDraft.quick.generations} · AC 校核</small></div>
      <span class="v249-mode-check">${quickSelected ? opIcon("check") : ""}</span>
    </label>
    <label class="v249-mode-card ux25-mode-option complete ${completeSelected ? "selected" : ""}" data-motion-card>
      <input type="radio" name="computeMode" value="complete" ${completeSelected ? "checked" : ""} ${running ? "disabled" : ""}>
      <span class="ux25-mode-no">02</span>
      <div class="v249-mode-body"><strong>多目标 NSGA-II</strong><small>${solverParameterDraft.complete.populationSize} × ${solverParameterDraft.complete.generations} · Pareto</small></div>
      <span class="v249-mode-check">${completeSelected ? opIcon("check") : ""}</span>
    </label>
  </div>`;
}

function processSteps(runState, mode) {
  const status = runState?.status || "IDLE";
  const running = ["VALIDATING", "SOLVING"].includes(status);
  const finished = ["DONE", "DIAGNOSTIC"].includes(status);
  const items = mode === "complete"
    ? [["预测锁定", "LSTM 24 h"], ["种群初始化", "NSGA-II"], ["非支配进化", "Pareto"], ["物理校核", "AC BFS"], ["计划输出", "24 × 1 h"]]
    : [["预测锁定", "LSTM 24 h"], ["快速进化", "NSGA-II"], ["物理校核", "AC BFS"], ["计划输出", "24 × 1 h"]];
  return `<div class="v249-flow-track">${items.map(([title, tag], index) => {
    const done = finished || (status === "SOLVING" && index === 0);
    const active = running && !finished && (status === "VALIDATING" ? index === 0 : index === 1);
    return `<div class="v249-flow-node ${done ? "done" : ""} ${active ? "active" : ""}"><span>${String(index + 1).padStart(2,"0")}</span><div><strong>${title}</strong><small>${tag}</small></div></div>`;
  }).join("")}</div>`;
}

function dispatchVisual(result, scenario) {
  const groups = electrolyzerDispatch(result, scenario);
  return `<div class="dispatch-kind-summary">${groups.map(group => `<div><span>${group.kind} <small>${group.count} 台</small></span><strong>${formatNumber(group.energy,0)} <small>kWh</small></strong><em>产氢 ${formatNumber(group.hydrogen,1)} kg</em></div>`).join("")}</div>
    <canvas id="optimizerDispatchChart" class="optimizer-dispatch-chart" role="img" aria-label="ALK和PEM两类电解槽的实际逐时调度功率"></canvas><div id="optimizerDispatchLegend"></div>
    <details class="dispatch-data-details"><summary>查看逐时功率数据</summary><div class="dispatch-table-wrap"><table><caption>按设备类型汇总 · kW</caption><thead><tr><th scope="col">时刻</th><th scope="col">ALK</th><th scope="col">PEM</th></tr></thead><tbody>${scenarioLabels(scenario).map((label,t)=>`<tr><th scope="row">${escapeHtml(label)}</th>${groups.map(group=>`<td>${formatNumber(group.power[t],1)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
}

function resultSummary(result) {
  if (!result) return "";
  const m = result.metrics || {};
  const available = finiteNumber(m.renewable_available_kwh);
  const used = finiteNumber(m.renewable_used_kwh);
  const curtailed = finiteNumber(m.curtailment_kwh ?? m.multiobjective?.curtailment_kwh);
  const utilization = finiteNumber(m.renewable_utilization_pct);
  const accounting = available === null
    ? "新能源绝对电量缺失，利用率不可复核"
    : `本算例：可用 ${formatNumber(available, 1)} kWh · 使用 ${formatNumber(used, 1)} kWh · 弃电 ${formatNumber(curtailed, 1)} kWh${utilization !== null && utilization >= 99.995 ? "；100% 仅表示本算例弃电为 0，并非系统保证" : ""}`;
  return `<div class="decision-summary">
    <div><span>新能源利用率（含外送）</span><strong>${formatNumber(m.renewable_utilization_pct, 2)}%</strong></div>
    <div><span>运行成本</span><strong>¥${formatNumber(m.dispatch_cost_yuan ?? m.objective_yuan, 0)}</strong></div>
    <div><span>氢气产量</span><strong>${formatNumber(m.hydrogen_production_kg, 1)} kg</strong></div>
    <div><span>最低电压</span><strong>${formatNumber(m.ac_voltage_min_pu, 4)} p.u.</strong></div>
  </div><p class="optimizer-accounting-line"><b>核算判据</b> 可用 = 使用 + 弃电；利用率 = 使用 / 可用。${accounting}</p>`;
}

function paretoPanel(result, running = false) {
  const pack = result?.pareto;
  if (!pack?.pareto?.length) return "";
  const activeId = pendingParetoId || pack.selected?.id;
  const active = pack.pareto.find((point) => point.id === activeId) || pack.selected || pack.pareto[0];
  const rows = pack.pareto.map((point) => {
    const o = point.objectives || {};
    const selected = point.id === active?.id;
    const ac = point.ac_snapshot || {};
    const acLabel = ac.passed === true ? "AC 通过" : ac.passed === false ? "AC 未通过" : "采用后 AC 校核";
    return `<button class="pareto-chip ${selected ? "selected" : ""}" type="button" aria-pressed="${selected}" data-pareto-id="${escapeHtml(point.id)}" ${running ? "disabled" : ""}><span>${escapeHtml(point.id)}${selected ? " ✓" : ""}</span><strong>¥${formatNumber(o.dispatch_cost_yuan, 0)}</strong><small>弃电 ${formatNumber(o.curtailment_kwh, 1)} kWh · ${acLabel}</small></button>`;
  }).join("");
  const o = active?.objectives || {};
  const manuallyAdopted = pack.selected?.selection === "user_selected_nsga2_pareto_schedule";
  const defaultId = pack.default_selected_id || (!manuallyAdopted ? pack.selected?.id : null);
  const selectionLabel = active?.id === pack.selected?.id && manuallyAdopted ? "已手动采用" : active?.id === defaultId ? "默认候选" : "手动选择";
  const deviationSpec = voltageObjectiveSpec(result);
  const nativeDeviation = deviationSpec.native;
  const deviationUnit = deviationSpec.unit;
  const deviationFormula = deviationSpec.definition;
  const zeroCurtailment = pack.pareto.every((p) => Math.abs(finiteNumber(p.objectives?.curtailment_kwh) ?? Infinity) < 1e-6);
  const voltageExplanation = deviationSpec.unknown ? "该旧档案未声明电压目标定义，不能确认其单位或物理含义；请重新运行获取完整定义。" : `电压偏差为 ${nativeDeviation ? "Σ_b,t |V_lin − 1|Δt" : deviationFormula}（${deviationUnit}），是${nativeDeviation ? "线性化搜索电压" : "声明的模型电压目标"}在全网和全部时段的累积指标${deviationSpec.includes_slack_bus ? "，包含参考节点" : ""}，不是单个节点的 AC 电压误差。`;
  return `<section class="pareto-workbench">
    <div class="studio-panel-head"><div><span>NSGA-II PARETO FRONT</span><h3>多目标候选方案</h3></div><div class="pareto-count">${pack.pareto.length} 个可选方案</div></div>
    <div class="pareto-grid"><div><canvas id="paretoChart" class="pareto-chart"></canvas><div class="pareto-axis-note">运行成本 / 弃风弃光量 · 点击候选，再采用并校核</div>
      <details class="pareto-selection-method"><summary>默认候选如何选出？</summary><p>原生 NSGA-II 先返回采样后的候选集，再将运行成本、弃电量、电压偏差三个目标各自按当前候选集的最小值与最大值缩放到 0–1；目标完全相同时该项记为 0。选择与理想点 (0, 0, 0) 等权欧氏距离最小的候选，完全同分时保留成本排序较前的候选。</p><p>${zeroCurtailment ? "本组候选弃电均为 0，弃电项不影响默认选择；差别来自成本与电压偏差。" : "默认选择是三个目标的等权折中，权重并未表达项目业主的经济偏好。"} 这只是当前搜索返回的候选，不代表全局最优，也不是最终推荐。${escapeHtml(voltageExplanation)}</p><p>未完成校核的候选不会标记为“AC 通过”；采用时重新计算该候选并执行 AC 潮流校核。</p></details>
    </div><div><div class="pareto-list">${rows}</div><div class="pareto-decision"><span>当前选择 ${escapeHtml(active?.id || "—")} · ${selectionLabel}</span><div class="pareto-objectives"><div><small>运行成本</small><strong>¥${formatNumber(o.dispatch_cost_yuan, 0)}</strong></div><div><small>弃风弃光</small><strong>${formatNumber(o.curtailment_kwh, 1)} <em>kWh</em></strong></div><div><small>电压偏差积分</small><strong>${formatNumber(voltageObjectiveValue(o), 2)} <em>${escapeHtml(deviationUnit)}</em></strong></div></div><button id="validatePareto" class="button primary" type="button" ${running ? "disabled" : ""}>采用并完整校核</button></div></div></div></section>`;
}

async function validateCurrent() {
  const state = store.get(); if (!state.scenario) return;
  store.set({ runState: { status: "VALIDATING", message: "正在校验当前场景" } }, "run-state");
  try { const validation = await api.validateScenario(state.scenario); store.set({ validation, runState: { status: "IDLE", message: "场景校验通过" } }, "validated"); toast("场景校验通过", "success"); }
  catch (error) { store.set({ runState: { status: "ERROR", message: error.message } }, "run-error"); announceError(`场景校验失败 ${error.message}`); }
}

async function validateParetoSelection(result, scenario, point, options) {
  if (!result?.pareto || !scenario || !point) return;
  beginOptimizerProgress(`正在重放 Pareto 候选 ${point.id}`);
  store.set({ runState: { status: "SOLVING", message: `正在对 Pareto 方案 ${point.id} 执行 C++ 重算与 AC 校核` } }, "pareto-replay");
  try {
    const replay = await api.selectPareto(scenario, point, { ...options, mode: "complete" }, store.get().forecastResult || {});
    const pack = deepClone(result.pareto);
    pack.default_selected_id ||= pack.selected?.selection === "user_selected_nsga2_pareto_schedule" ? null : pack.selected?.id;
    const actualAcSnapshot = deepClone(replay.ac_validation || {});
    pack.pareto = pack.pareto.map((candidate) => candidate.id === point.id ? { ...candidate, ac_snapshot: actualAcSnapshot } : candidate);
    pack.selected = { ...deepClone(point), ac_snapshot: actualAcSnapshot, selection: "user_selected_nsga2_pareto_schedule", validated_after_ac_loss_closure: replay?.pareto_selection?.validated_after_fixed_schedule_replay || replay?.pareto_selection?.validated_after_ac_loss_closure || {} };
    replay.pareto = pack;
    replay.multiobjective_version = result.multiobjective_version || replay.multiobjective_version;
    pendingParetoId = point.id;
    const executable = isExecutableResult(replay);
    finishOptimizerProgress();
    store.set({ result: replay, dayAheadPlan: replay, resultScenario: deepClone(scenario), resultOrigin: "new", runArchiveMeta: null, runState: { status: executable ? "DONE" : "DIAGNOSTIC", message: executable ? `Pareto 方案 ${point.id} 已通过物理校核` : `Pareto 方案 ${point.id} 校核完成 需要诊断` } }, "pareto-replay-complete");
    toast(executable ? `已采用 ${point.id} 并完成物理校核` : `${point.id} 已校核 请查看诊断`, executable ? "success" : "warning");
  } catch (error) {
    failOptimizerProgress(error.message);
    store.set({ runState: { status: "ERROR", message: error.message } }, "pareto-replay-error");
    announceError(`Pareto 方案校核失败 ${error.message}`);
  }
}

async function solve(options) {
  let state = store.get();
  if (!state.scenario) {
    announceError("尚未载入场景，无法启动日前调度");
    return;
  }
  beginOptimizerProgress("正在校验场景与工程边界");
  store.set({ runState: { status: "VALIDATING", message: "正在执行调度前检查" } }, "run-state");
  try {
    // 1) Always validate on click. The run button must never silently fail because of
    // HTML form validation or a stale frontend validation flag.
    const validation = await api.validateScenario(state.scenario);
    store.set({ validation }, "validated-before-solve");
    if (validation?.valid === false || validation?.errors?.length) {
      throw new Error(validation?.errors?.[0]?.message || "当前场景校验未通过");
    }

    // 2) If forecast history exists but the 24 h LSTM boundary was lost after a
    // refresh/navigation, regenerate it automatically. We never substitute target-day
    // actuals or synthetic values here.
    state = store.get();
    if (!hasDayAheadForecast(state)) {
      const history = state.forecastHistory;
      const historyReady = ["wind_kw", "pv_kw", "load_kw"].every((key) => Array.isArray(history?.[key]) && history[key].length >= 30);
      if (historyReady) {
        updateOptimizerProgress({ stage: "forecast", stage_label: "正在重建 24 h 日前预测边界", client_pending: true, percent: null });
        store.set({ runState: { status: "SOLVING", message: "日前预测边界缺失，正在先运行 LSTM 预测" } }, "auto-forecast-before-dispatch");
        const forecastResult = await api.forecast(state.scenario, history);
        store.set({ forecastResult, dayAheadPlan: null }, "auto-forecast-complete");
        state = store.get();
      } else {
        finishOptimizerProgress();
        store.set({ runState: { status: "IDLE", message: "缺少日前预测，请先导入历史数据" } }, "forecast-required");
        announceError("尚未生成日前预测。请到“预测滚动”导入至少 60 个完整历史日，再运行 LSTM 预测。完成后即可开始优化。");
        window.location.hash = "#/multiscale";
        return;
      }
    }

    // 3) Check native engine explicitly so a backend initialization problem is reported
    // as a real error instead of looking like a dead button.
    try {
      updateOptimizerProgress({ stage: "engine_health", stage_label: "正在核验 C++20 原生计算引擎", client_pending: true, percent: null });
      const native = await api.nativeHealth();
      if (!native?.ok) throw new Error(native?.error || "C++ NSGA-II 引擎未就绪");
    } catch (error) {
      throw new Error(`C++ NSGA-II 计算引擎未就绪：${error.message}`);
    }

    store.set({ runState: { status: "SOLVING", message: options.mode === "complete" ? "C++ NSGA-II 正在生成 Pareto 前沿并执行 AC 物理校核" : "C++ NSGA-II 正在执行快速日前调度与 AC 校核" } }, "run-state");
    const scenarioSnapshot = deepClone(state.scenario);
    const result = await api.optimize(scenarioSnapshot, options, state.forecastResult, { onProgress: updateOptimizerProgress });
    pendingParetoId = result?.pareto?.selected?.id || null;
    const executable = isExecutableResult(result);
    const preliminary = result.status === "PRELIMINARY_AC_FEASIBLE";
    const message = executable ? "C++ NSGA-II 多目标调度与物理校核完成"
      : preliminary ? "快速调度完成" : dispatchDiagnostic(result);
    store.set({ result, dayAheadPlan: result, resultScenario: scenarioSnapshot, resultOrigin: "new", runArchiveMeta: null, runState: { status: executable || preliminary ? "DONE" : "DIAGNOSTIC", message } }, "solve-complete");
    retireOptimizerProgress();
    toast(message, executable ? "success" : "warning");
  } catch (error) {
    failOptimizerProgress(error.message);
    store.set({ runState: { status: "ERROR", message: error.message } }, "run-error");
    announceError(`求解失败 ${error.message}`);
  }
}

async function loadStandardForForecast() {
  try {
    const payload = await api.defaultScenario();
    store.set({ scenario: payload.scenario, scenarioMeta: { id:"S01",name:"S01 标准日",category:"内置基准",source_label:"内置标准场景",is_builtin:true }, validation: payload.validation, result:null,resultScenario:null,resultOrigin:null, forecastResult:null,dayAheadPlan:null,multiscaleResult:null,realtimeResult:null }, "standard-default");
    location.hash = "#/multiscale";
    toast("标准场景已载入 请先导入历史并生成日前预测", "success");
  } catch (error) { announceError(`标准场景载入失败 ${error.message}`); }
}


function aggregateRenewable(scenario, kind) {
  const labels = scenarioLabels(scenario);
  return labels.map((_, t) => (scenario?.renewables || []).filter((item) => String(item.kind || "").toLowerCase() === kind).reduce((total, item) => total + (finiteNumber(item.available_kw?.[t]) ?? 0), 0));
}

function inputPreviewSeries(scenario) {
  const labels = scenarioLabels(scenario);
  const baseLoad = (scenario?.buses || []).reduce((total, bus) => total + (finiteNumber(bus.p_load_kw) ?? 0), 0);
  return { labels, load: labels.map((_, t) => baseLoad * (finiteNumber(scenario?.load_multiplier?.[t]) ?? 1)), wind: aggregateRenewable(scenario, "wind"), pv: aggregateRenewable(scenario, "pv") };
}

function hasDayAheadForecast(state) {
  const n = scenarioLabels(state?.scenario).length;
  return forecastMatchesCapacity(state?.scenario, state?.forecastResult) && n > 0 && ["wind","pv","load"].every((key) => Array.isArray(state?.forecastResult?.[key]?.forecast) && state.forecastResult[key].forecast.length === n);
}

function forecastPreviewSeries(scenario, forecast) {
  const labels = scenarioLabels(scenario);
  if (!forecast || !["wind","pv","load"].every((key)=>Array.isArray(forecast?.[key]?.forecast))) return inputPreviewSeries(scenario);
  return { labels, load: forecast.load.forecast, wind: forecast.wind.forecast, pv: forecast.pv.forecast };
}

function forecastDrivenScenario(scenario, forecast) {
  const out = deepClone(scenario);
  if (!out || !forecast || !["wind","pv","load"].every((key)=>Array.isArray(forecast?.[key]?.forecast))) return out;
  const periods = scenarioLabels(out).length;
  const baseLoad = (out.buses || []).reduce((total,bus)=>total+(finiteNumber(bus.p_load_kw)||0),0);
  const rawTotals = { wind: aggregateRenewable(out,"wind"), pv: aggregateRenewable(out,"pv") };
  const caps = { wind: (out.renewables||[]).filter(x=>String(x.kind).toLowerCase()==="wind").reduce((a,x)=>a+(finiteNumber(x.rated_kw)||0),0), pv: (out.renewables||[]).filter(x=>String(x.kind).toLowerCase()==="pv").reduce((a,x)=>a+(finiteNumber(x.rated_kw)||0),0) };
  for (const asset of out.renewables || []) {
    const kind = String(asset.kind || "").toLowerCase(); if (!(kind in rawTotals)) continue;
    asset.available_kw = Array.from({length:periods},(_,t)=>{
      const share = caps[kind] > 1e-9 ? (finiteNumber(asset.rated_kw)||0)/caps[kind] : 0;
      return Math.max(0, Math.min(finiteNumber(asset.rated_kw)||Infinity, (finiteNumber(forecast[kind].forecast?.[t])||0)*share));
    });
  }
  out.load_multiplier = Array.from({length:periods},(_,t)=>baseLoad>1e-9?Math.max(0,(finiteNumber(forecast.load.forecast?.[t])||0)/baseLoad):(finiteNumber(out.load_multiplier?.[t])||1));
  out._forecast_audit = { source: forecast.history_source || "day_ahead_forecast", method: forecast.method_short || forecast.method || "forecast" };
  return out;
}

function scenarioCapacityRows(scenario) {
  const wind = (scenario?.renewables || []).filter((x) => String(x.kind).toLowerCase() === "wind").reduce((s, x) => s + (finiteNumber(x.rated_kw) ?? 0), 0);
  const pv = (scenario?.renewables || []).filter((x) => String(x.kind).toLowerCase() === "pv").reduce((s, x) => s + (finiteNumber(x.rated_kw) ?? 0), 0);
  const alk = (scenario?.electrolyzers || []).filter((x) => String(x.kind).toUpperCase() === "ALK").reduce((s, x) => s + (finiteNumber(x.breakpoints?.at(-1)?.p_kw) ?? 0), 0);
  const pem = (scenario?.electrolyzers || []).filter((x) => String(x.kind).toUpperCase() === "PEM").reduce((s, x) => s + (finiteNumber(x.breakpoints?.at(-1)?.p_kw) ?? 0), 0);
  return { labels:["风电","光伏","ALK","PEM"], values:[wind,pv,alk,pem] };
}

function capacityMeters(scenario) {
  const rows = scenarioCapacityRows(scenario);
  const tones = ["wind", "solar", "alk", "pem"];
  const maxValue = Math.max(1, ...rows.values.map((v) => finiteNumber(v) ?? 0));
  return `<div class="v248-capacity-list">${rows.labels.map((label, index) => {
    const value = finiteNumber(rows.values[index]) ?? 0;
    const pct = Math.max(0, value / maxValue * 100);
    return `<div class="v248-capacity-row ${tones[index] || ""}"><div class="capacity-asset-copy">${assetSvg(["wind_single_teal", "solar_array_blue", "electrolyzer_alkaline_teal", "electrolyzer_pem_blue"][index])}<span>${escapeHtml(label)}</span><strong>${formatNumber(value, 0)} <small>kW</small></strong></div><i><b style="width:${pct}%"></b></i></div>`;
  }).join("")}</div>`;
}

function forecastHeadline(state) {
  if (!state.scenario || !state.forecastResult?.wind?.forecast?.length) return { load: null, renewable: null, surplusHours: null, ratio: null };
  const preview = forecastPreviewSeries(state.scenario, state.forecastResult);
  const load = Math.max(0, ...(preview.load || []).map((v) => finiteNumber(v) ?? 0));
  const renewableSeries = (preview.wind || []).map((v, i) => (finiteNumber(v) ?? 0) + (finiteNumber(preview.pv?.[i]) ?? 0));
  const renewable = Math.max(0, ...renewableSeries);
  const dt = finiteNumber(state.scenario?.time?.step_hours) ?? 1;
  const surplusHours = renewableSeries.reduce((count, v, i) => count + (v > (finiteNumber(preview.load?.[i]) ?? 0) ? dt : 0), 0);
  const loadEnergy = (preview.load || []).reduce((a,b)=>a+(finiteNumber(b)??0),0);
  const renEnergy = renewableSeries.reduce((a,b)=>a+(finiteNumber(b)??0),0);
  return { load, renewable, surplusHours, ratio: loadEnergy > 1e-9 ? renEnergy / loadEnergy * 100 : null };
}

function wireOptimizerMotion(root) {
  if (!root || window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) return;
  root.querySelectorAll("[data-motion-card]").forEach((card) => {
    let frame = 0;
    card.addEventListener("pointermove", (event) => {
      if (frame) cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const rect = card.getBoundingClientRect();
        const x = ((event.clientX - rect.left) / Math.max(1, rect.width)) * 100;
        const y = ((event.clientY - rect.top) / Math.max(1, rect.height)) * 100;
        card.style.setProperty("--spot-x", `${x}%`);
        card.style.setProperty("--spot-y", `${y}%`);
      });
    });
  });
  const canvas = root.querySelector(".v249-optimizer");
  if (canvas) {
    canvas.addEventListener("pointermove", (event) => {
      const rect = canvas.getBoundingClientRect();
      canvas.style.setProperty("--page-x", `${((event.clientX - rect.left) / Math.max(1, rect.width))*100}%`);
      canvas.style.setProperty("--page-y", `${((event.clientY - rect.top) / Math.max(1, rect.height))*100}%`);
    });
  }
}


export function renderOptimizer(root, state) {
  const blockedHistorySnapshot = state.resultOrigin === "history" && Boolean(state.result) && !state.resultScenario;
  const renderResult = blockedHistorySnapshot ? null : state.result;
  const renderResultScenario = blockedHistorySnapshot ? null : (state.resultScenario || state.scenario);
  const running = ["VALIDATING", "SOLVING"].includes(state.runState?.status);
  const valid = state.validation?.valid !== false && Boolean(state.scenario);
  const forecastReady = hasDayAheadForecast(state);
  const planReady = Boolean(state.dayAheadPlan?.run_id);
  const scenarioName = escapeHtml(state.resultOrigin === "history"
    ? `${state.resultScenario?.name || "历史场景"} · 历史快照`
    : (state.scenarioMeta?.name || state.scenario?.name || "尚未载入场景"));
  const headline = forecastHeadline(state);
  const runMessage = escapeHtml(state.runState?.message || "等待开始求解");

  root.innerHTML = `<section class="v249-optimizer" data-route-page="optimizer">
    <div class="v249-grid-bg" aria-hidden="true"></div>
    <header class="v249-hero v28-compact-optimizer-head">
      <div class="v249-title-block">
        <p class="eyebrow">DAY-AHEAD DISPATCH · 24 × 1 h</p>
        <h2>日前优化</h2>
      </div>
      <div class="v28-optimizer-head-actions">
        <span class="v28-readiness ${forecastReady ? "ok" : "warn"}"><i></i>${forecastReady ? "预测已就绪" : "需要日前预测"}</span>
        <a href="#/multiscale">${forecastReady ? "查看预测" : "先做预测"}</a>
        ${planReady ? '<a class="primary" href="#/multiscale">进入滚动调度</a>' : ""}
      </div>
    </header>

    <main class="v249-bento">
      <section class="v249-card v249-forecast-card ${forecastReady ? "has-forecast" : "needs-forecast"}" data-motion-card>
        <div class="v249-card-head"><div><h3>24 h 风光荷预测</h3></div><a href="#/multiscale">${forecastReady ? "更新预测" : "生成预测"} <span>↗</span></a></div>
        <div class="v249-forecast-stage">
          ${forecastReady ? '<canvas id="optimizerInputChart" class="v249-forecast-chart"></canvas><div id="optimizerInputLegend" class="v249-legend"></div>' : `<div class="v249-forecast-empty"><strong>先准备 24 小时预测</strong><small>导入 60 个完整历史日，生成风电、光伏和负荷预测。求解器将以这些曲线作为调度边界。</small><a class="button primary" href="#/multiscale">前往预测</a></div>`}
        </div>
        <div class="v249-forecast-metrics">
          <div><small>峰值负荷</small><strong>${headline.load == null ? "—" : `${formatNumber(headline.load,0)} kW`}</strong></div>
          <div><small>峰值风光</small><strong>${headline.renewable == null ? "—" : `${formatNumber(headline.renewable,0)} kW`}</strong></div>
          <div><small>新能源 / 负荷</small><strong>${headline.ratio == null ? "—" : `${formatNumber(headline.ratio,1)}%`}</strong></div>
          <div><small>富余时段</small><strong>${headline.surplusHours == null ? "—" : `${headline.surplusHours} h`}</strong></div>
        </div>
      </section>

      <aside class="v249-card v249-solver-card ux25-solver" data-motion-card>
        <div class="v249-card-head solver"><div><h3>求解控制</h3></div><span class="v249-live-dot"><i></i>C++20</span></div>
        <section class="v249-solver-block ux25-mode-block"><div class="v249-block-label"><strong>模式</strong></div>${modeCards(running)}</section>
        <section class="v249-solver-block params ux25-params"><div class="v249-block-label"><strong>参数</strong><em>可调</em></div>
          <div class="v249-param-grid v253-param-grid">
            <div class="v253-param-card"><span>种群</span><div class="v253-stepper"><button class="v253-step" type="button" data-step-target="populationSize" data-direction="down" aria-label="减少种群规模">−</button><input class="v253-param-input" id="populationSize" data-param-scope="mode" data-param-key="populationSize" aria-label="种群规模" type="number" min="24" max="240" step="4" value="${solverParameterDraft[selectedMode].populationSize}"><button class="v253-step" type="button" data-step-target="populationSize" data-direction="up" aria-label="增加种群规模">+</button></div></div>
            <div class="v253-param-card"><span>代数</span><div class="v253-stepper"><button class="v253-step" type="button" data-step-target="generations" data-direction="down" aria-label="减少进化代数">−</button><input class="v253-param-input" id="generations" data-param-scope="mode" data-param-key="generations" aria-label="进化代数" type="number" min="10" max="400" step="1" value="${solverParameterDraft[selectedMode].generations}"><button class="v253-step" type="button" data-step-target="generations" data-direction="up" aria-label="增加进化代数">+</button></div></div>
            <div class="v253-param-card"><span>变异率</span><div class="v253-stepper"><button class="v253-step" type="button" data-step-target="mutationRate" data-direction="down" aria-label="降低变异率">−</button><input class="v253-param-input" id="mutationRate" data-param-scope="mode" data-param-key="mutationRate" aria-label="变异率" type="number" min="0.001" max="0.5" step="0.001" value="${solverParameterDraft[selectedMode].mutationRate}"><button class="v253-step" type="button" data-step-target="mutationRate" data-direction="up" aria-label="提高变异率">+</button></div></div>
            <div class="v253-param-card ${selectedMode === "quick" ? "is-disabled" : ""}"><span>Pareto</span><div class="v253-stepper"><button class="v253-step" type="button" data-step-target="paretoPoints" data-direction="down" aria-label="减少 Pareto 输出点" ${selectedMode === "quick" ? "disabled" : ""}>−</button><input class="v253-param-input" id="paretoPoints" data-param-scope="mode" data-param-key="paretoPoints" aria-label="Pareto 输出点数" type="number" min="4" max="12" step="1" value="${solverParameterDraft[selectedMode].paretoPoints}" ${selectedMode === "quick" ? "disabled" : ""}><button class="v253-step" type="button" data-step-target="paretoPoints" data-direction="up" aria-label="增加 Pareto 输出点" ${selectedMode === "quick" ? "disabled" : ""}>+</button></div></div>
          </div>
          <details class="v249-advanced v253-audit-advanced"><summary>高级参数 <small>MILP 复核</small><span>＋</span></summary><div class="v249-advanced-grid"><label>时间上限 / s<input class="v253-param-input" id="timeLimit" data-param-scope="audit" data-param-key="timeLimit" type="number" min="20" max="3600" step="10" value="${solverParameterDraft.audit.timeLimit}"></label><label>MIP gap<input class="v253-param-input" id="mipGap" data-param-scope="audit" data-param-key="mipGap" type="number" min="0" max="0.2" step="0.0001" value="${solverParameterDraft.audit.mipGap}"></label><label>网损迭代<input class="v253-param-input" id="lossIterations" data-param-scope="audit" data-param-key="lossIterations" type="number" min="0" max="5" step="1" value="${solverParameterDraft.audit.lossIterations}"></label></div></details>
        </section>
        <section class="v249-launch-block ux25-launch">
          <div class="ux25-launch-line"><strong>${selectedMode === "complete" ? "多目标 NSGA-II" : "快速 NSGA-II"}</strong><span>${forecastReady && valid ? "就绪" : "待检查"}</span></div>
          <form id="solverForm" class="compute-actions" novalidate><button id="runDispatch" class="ux25-primary-action" type="button" ${running ? "disabled" : ""}><span class="v249-play">${running ? opIcon("settings") : opIcon("play")}</span><b>${running ? "正在求解" : "开始优化"}</b><em>→</em></button></form>
          <div class="v249-quick-tools ux25-quick-tools"><button id="validateScenario" type="button" ${running || !state.scenario ? "disabled" : ""}>校验</button><button id="standardRun" type="button" ${running ? "disabled" : ""}>标准预测</button><button id="certifiedAudit" type="button" ${running || !state.scenario ? "disabled" : ""}>MILP 复核</button></div>
        </section>
      </aside>

      ${state.scenario ? `<section class="v249-card v249-topology-card" data-motion-card>
        <div class="v249-card-head"><div><h3>源网氢接入拓扑</h3></div><a href="#/scenarios">编辑拓扑 <span>↗</span></a></div>
        <div id="optimizerTopology" class="topology-frame v249-topology"></div>
        <div class="v249-topology-caption"><span><i class="wind"></i>风电</span><span><i class="solar"></i>光伏</span><span><i class="alk"></i>ALK</span><span><i class="pem"></i>PEM</span><span><i class="storage"></i>储氢</span></div>
      </section>

      <section class="v249-card v249-resource-card" data-motion-card>
        <div class="v249-card-head"><div><h3>资源结构</h3></div></div>
        <div class="resource-structure-body"><div class="v249-resource-donut-wrap"><canvas id="optimizerResourceDonut" class="v249-resource-donut"></canvas></div>
        <div class="v249-capacity-wrap">${capacityMeters(state.scenario)}</div></div>
      </section>` : ""}
    </main>

    ${!renderResult || running || optimizerProgress ? `<section class="v249-progress-card" data-motion-card>
      <div class="v249-progress-copy"><small>COMPUTATION STATUS</small><h3>${running ? "计算进行中" : planReady ? "日前计划已生成" : state.runState?.status === "DIAGNOSTIC" ? "日前求解需要诊断" : "等待启动"}</h3><p role="status">${runMessage}</p></div>
      ${optimizerProgress
        ? operationProgressMarkup(optimizerProgress, { id: "optimizer-calculation", title: selectedMode === "complete" ? "日前多目标优化" : "日前快速优化", unitLabel: selectedMode === "complete" ? "计算单元" : "阶段" })
        : processSteps(state.runState, selectedMode)}
    </section>` : ""}

    ${blockedHistorySnapshot ? `<div class="notice warning">该历史档案缺少场景快照，已禁止把旧调度结果映射到当前拓扑。请返回档案页选择含完整快照的记录。</div>` : ""}
    ${renderResult ? `<section class="v249-results">
      <div class="compute-result-grid"><article class="studio-panel dispatch-visual-panel"><div class="studio-panel-head"><div><span>ELECTROLYZER DISPATCH</span><h3>ALK / PEM 协同运行</h3></div><a class="text-link" href="#/results">设备分析 ↗</a></div>${dispatchVisual(renderResult, renderResultScenario)}</article><article class="studio-panel"><div class="studio-panel-head"><div><span>LATEST OUTPUT</span><h3>关键结果</h3></div><div class="output-actions"><a href="#/results" class="text-link">展开分析</a>${state.dayAheadPlan?.run_id ? '<a href="#/multiscale" class="text-link next">进入日内滚动 →</a>' : ''}</div></div>${resultSummary(renderResult)}<canvas id="optimizerOutputChart" class="optimizer-output-chart"></canvas><div id="optimizerOutputLegend"></div></article></div>
      <div class="optimizer-extra-visual-grid"><article class="studio-panel"><div class="studio-panel-head"><div><span>POWER BALANCE</span><h3>功率协同</h3></div></div><canvas id="optimizerBalanceChart" class="optimizer-detail-chart"></canvas><div id="optimizerBalanceLegend"></div></article><article class="studio-panel"><div class="studio-panel-head"><div><span>HYDROGEN INVENTORY</span><h3>储氢库存</h3></div></div><canvas id="optimizerInventoryChart" class="optimizer-detail-chart"></canvas><div id="optimizerInventoryLegend"></div></article><article class="studio-panel"><div class="studio-panel-head"><div><span>HYDROGEN DEMAND</span><h3>用氢流量</h3></div></div><canvas id="optimizerDemandChart" class="optimizer-detail-chart"></canvas><div id="optimizerDemandLegend"></div></article><article class="studio-panel"><div class="studio-panel-head"><div><span>VOLTAGE</span><h3>电压包络</h3><small>Slack 是上级电网电压/相角参考，其电压为给定边界；其他节点由 AC 潮流计算</small></div></div><canvas id="optimizerVoltageChart" class="optimizer-detail-chart"></canvas><div id="optimizerVoltageLegend"></div></article></div>
      ${paretoPanel(renderResult, running)}
    </section>` : ""}
  </section>`;

  // Resources sit with forecast inputs; the network gets a full-width row.
  const bento = root.querySelector(".v249-bento");
  const mainColumn = document.createElement("div");
  const sideColumn = document.createElement("div");
  mainColumn.className = "dispatch-main-column";
  sideColumn.className = "dispatch-side-column";
  bento.querySelectorAll(".v249-forecast-card,.v249-resource-card").forEach((card)=>mainColumn.append(card));
  bento.querySelectorAll(".v249-solver-card").forEach((card)=>sideColumn.append(card));
  const networkCard = bento.querySelector(".v249-topology-card");
  bento.append(mainColumn,sideColumn);
  if (networkCard) bento.append(networkCard);

  if (state.scenario) {
    const preview = forecastPreviewSeries(state.scenario, state.forecastResult);
    const inputSets = [{ label: "负荷", values: preview.load, color: "#133f46", width: 2.4 }, { label: "风电", values: preview.wind, color: "#529b86", width: 2.0 }, { label: "光伏", values: preview.pv, color: "#a77c35", width: 2.0 }];
    drawLineChart(root.querySelector("#optimizerInputChart"), preview.labels, inputSets, { includeZero: true, axisDigits: 0, xLabel: "Time (h)", yLabel: "Power (kW)", panelLabel: "a" });
    const legend = root.querySelector("#optimizerInputLegend"); if (legend) legend.innerHTML = legendHtml(inputSets.map(({ label, color }) => ({ label, color })));
    mountTopology(root.querySelector("#optimizerTopology"), state.scenario, blockedHistorySnapshot ? null : state.result, 0, { mini: false });
    const dt = finiteNumber(state.scenario.time?.step_hours) ?? 1;
    const windEnergy = preview.wind.reduce((a,b)=>a+(finiteNumber(b)??0),0)*dt, pvEnergy = preview.pv.reduce((a,b)=>a+(finiteNumber(b)??0),0)*dt;
    const inputHours = preview.wind.length * dt;
    drawDonutChart(root.querySelector("#optimizerResourceDonut"), [{label:"风电",value:windEnergy,color:"#529b86"},{label:"光伏",value:pvEnergy,color:"#a77c35"}], { centerValue: windEnergy + pvEnergy, centerDigits:0, centerLabel:`${formatNumber(inputHours,Number.isInteger(inputHours)?0:2)} h 可用 kWh` });
  }
  if (renderResult && renderResultScenario) {
    const labels = scenarioLabels(renderResultScenario), series = renderResult.series || {};
    const dispatchSets = electrolyzerDispatch(renderResult, renderResultScenario).map((group, index) => ({label: `${group.kind} 功率`, values: group.power, color: index ? "#0072b2" : "#009e73", width: 2.2, marker: index ? "triangle" : "circle", dash: index ? [6,3] : [], unit: "kW"}));
    drawLineChart(root.querySelector("#optimizerDispatchChart"), labels, dispatchSets, {includeZero:true, axisDigits:0, xLabel:"时间 (h)", yLabel:"电解槽功率 (kW)"});
    const dispatchLegend = root.querySelector("#optimizerDispatchLegend"); if (dispatchLegend) dispatchLegend.innerHTML = legendHtml(dispatchSets);
    const outputSets = [{ label: "新能源消纳", values: series.renewable_used_kw || [], color: "#2f8f68", width: 2.1 }, { label: "电解槽", values: series.electrolyzer_power_kw || [], color: "#218394", width: 2.1 }, { label: "电网购电", values: series.grid_import_kw || [], color: "#7b8580", width: 1.8 }];
    drawLineChart(root.querySelector("#optimizerOutputChart"), labels, outputSets, { includeZero: true, axisDigits: 0, xLabel: "Time (h)", yLabel: "Power (kW)", panelLabel: "a" });
    const outputLegend = root.querySelector("#optimizerOutputLegend"); if (outputLegend) outputLegend.innerHTML = legendHtml(outputSets.map(({ label, color }) => ({ label, color })));
    const balanceSets = [{label:"负荷",values:series.load_kw||[],color:"#0b4f5c",width:2.1},{label:"新能源",values:series.renewable_used_kw||[],color:"#2f8f68",width:1.9},{label:"电解槽",values:series.electrolyzer_power_kw||[],color:"#218394",width:1.9},{label:"AC 网侧",values:series.ac_grid_net_kw||[],color:"#7b8580",width:1.7}];
    drawLineChart(root.querySelector("#optimizerBalanceChart"), labels, balanceSets, { includeZero:true, axisDigits:0, xLabel:"Time (h)", yLabel:"Power (kW)", panelLabel:"a" });
    const bl=root.querySelector("#optimizerBalanceLegend"); if(bl) bl.innerHTML=legendHtml(balanceSets.map(({label,color})=>({label,color})));
    const h=renderResult.hydrogen||{};
    const inventorySets=[{label:"库存",values:h.inventory_kg||[],color:"#0072b2",width:2.2,marker:"circle",unit:"kg"}];
    drawLineChart(root.querySelector("#optimizerInventoryChart"), labels, inventorySets, { includeZero:false, axisDigits:1, xLabel:"Time (h)", yLabel:"Inventory (kg)", panelLabel:"b" }); const il=root.querySelector("#optimizerInventoryLegend"); if(il) il.innerHTML=legendHtml(inventorySets);
    const demandSets=[{label:"需求流量",values:h.demand_kgph||[],color:"#d55e00",width:2.0,marker:"square",unit:"kg h⁻¹"}];
    drawLineChart(root.querySelector("#optimizerDemandChart"), labels, demandSets, { includeZero:true, axisDigits:1, xLabel:"Time (h)", yLabel:"Demand (kg h⁻¹)", panelLabel:"c" }); const dl=root.querySelector("#optimizerDemandLegend"); if(dl) dl.innerHTML=legendHtml(demandSets);
    const hasNonSlackMaximum = Array.isArray(series.ac_voltage_max_non_slack_pu) && series.ac_voltage_max_non_slack_pu.some((value) => finiteNumber(value) !== null);
    const slackVoltage = finiteNumber(renderResult.ac_validation?.slack_voltage_pu) ?? finiteNumber(renderResultScenario?.model?.slack_voltage_pu);
    const vSets=[
      {label:"全网最低电压",values:series.ac_voltage_min_pu||[],color:"#2f8f68",width:2.0},
      {label:hasNonSlackMaximum?"最高非 Slack 电压":"全网最高（含固定 Slack）",values:hasNonSlackMaximum?series.ac_voltage_max_non_slack_pu:(series.ac_voltage_max_pu||[]),color:"#218394",width:2.0},
      ...(slackVoltage === null ? [] : [{label:`Slack 设定值 ${slackVoltage.toFixed(3)} p.u.`,values:labels.map(()=>slackVoltage),color:"#7b8580",width:1.3,dash:[7,3]}]),
    ];
    drawLineChart(root.querySelector("#optimizerVoltageChart"), labels, vSets, { min:0.94,max:1.06,axisDigits:3,bands:[{min:0.95,max:1.05,color:"rgba(0,158,115,.08)"}], xLabel:"Time (h)", yLabel:"Voltage (p.u.)", panelLabel:"d" }); const vl=root.querySelector("#optimizerVoltageLegend"); if(vl) vl.innerHTML=legendHtml(vSets);
    const pack = renderResult.pareto || {}; const pareto = pack.pareto || [];
    if (pareto.length) {
      const selectedId = pendingParetoId || pack.selected?.id;
      drawScatterChart(root.querySelector("#paretoChart"), pareto.map((point) => ({ label: point.id, x: point.objectives?.dispatch_cost_yuan, y: point.objectives?.curtailment_kwh, z: point.objectives?.voltage_deviation_pu2h, selected: point.id === selectedId })), { xLabel: "运行成本 (元)", yLabel: "弃风弃光量 (kWh)", xDigits: 0, yDigits: 1, includeZeroX: false, restrained: true, pointLabels: true, fontSize: 13 });
    }
  }

  restoreParetoDisclosure(root, renderResult);
  root.querySelector(".pareto-selection-method")?.addEventListener("toggle", (event) => {
    if (event.currentTarget.isConnected && renderResult) paretoDisclosureState.set(renderResult,event.currentTarget.open);
  });
  wireOptimizerMotion(root);
  root.querySelectorAll("[data-pareto-id]").forEach((button) => button.addEventListener("click", () => { pendingParetoId = button.dataset.paretoId; store.set({}, "pareto-selection"); }));
  const options = () => {
    const tune = solverParameterDraft[selectedMode];
    return {
      engine: "native_cpp",
      mode: selectedMode,
      beam_width: 300,
      population_size: Number(tune.populationSize),
      generations: Number(tune.generations),
      crossover_rate: selectedMode === "complete" ? 0.90 : 0.88,
      mutation_rate: Number(tune.mutationRate),
      random_seed: 20260818,
      time_limit_s: Number(solverParameterDraft.audit.timeLimit),
      mip_gap: Number(solverParameterDraft.audit.mipGap),
      max_loss_iterations: Number(solverParameterDraft.audit.lossIterations),
      pareto_points: selectedMode === "complete" ? Number(tune.paretoPoints) : 4,
    };
  };
  const syncParameterInput = (input) => {
    if (!input || input.disabled) return;
    const min = Number(input.min);
    const max = Number(input.max);
    let value = Number(input.value);
    if (!Number.isFinite(value)) value = Number(input.defaultValue);
    if (Number.isFinite(min)) value = Math.max(min, value);
    if (Number.isFinite(max)) value = Math.min(max, value);
    const stepText = String(input.step || "1");
    const decimals = stepText.includes(".") ? stepText.split(".")[1].length : 0;
    input.value = decimals ? value.toFixed(decimals) : String(Math.round(value));
    const scope = input.dataset.paramScope;
    const key = input.dataset.paramKey;
    if (scope === "mode" && key) solverParameterDraft[selectedMode][key] = Number(input.value);
    if (scope === "audit" && key) solverParameterDraft.audit[key] = Number(input.value);
  };
  root.querySelectorAll(".v253-param-input").forEach((input) => {
    input.addEventListener("input", () => syncParameterInput(input));
    input.addEventListener("change", () => syncParameterInput(input));
  });
  root.querySelectorAll(".v253-step").forEach((button) => button.addEventListener("click", () => {
    const input = root.querySelector(`#${button.dataset.stepTarget}`);
    if (!input || input.disabled) return;
    try { button.dataset.direction === "up" ? input.stepUp() : input.stepDown(); }
    catch (_) { return; }
    syncParameterInput(input);
  }));

  root.querySelector("#validatePareto")?.addEventListener("click", () => { const pack = state.result?.pareto; const point = pack?.pareto?.find((item) => item.id === (pendingParetoId || pack?.selected?.id)); validateParetoSelection(state.result, state.resultScenario || state.scenario, point, options()); });
  root.querySelectorAll('input[name="computeMode"]').forEach((input) => input.addEventListener("change", () => { selectedMode = input.value; store.set({}, "compute-mode"); }));
  root.querySelector("#validateScenario")?.addEventListener("click", validateCurrent);
  root.querySelector("#certifiedAudit")?.addEventListener("click", async () => {
    const current = store.get(); if (!current.scenario) return;
    beginOptimizerProgress("正在执行离线 Pyomo + HiGHS 精确 MILP 复核");
    store.set({ runState: { status: "SOLVING", message: "正在执行离线 Pyomo + HiGHS 精确 MILP 复核" } }, "certified-audit");
    try {
      if (!hasDayAheadForecast(current)) throw new Error("请先完成日前预测");
      const auditScenario = forecastDrivenScenario(current.scenario, current.forecastResult);
      const audit = await api.certifiedAudit(auditScenario, { time_limit_s: Number(solverParameterDraft.audit.timeLimit), mip_gap: Number(solverParameterDraft.audit.mipGap), max_loss_iterations: Number(solverParameterDraft.audit.lossIterations) });
      finishOptimizerProgress();
      store.set({ result: audit, resultScenario: deepClone(auditScenario), resultOrigin: "certified_audit", runState: { status: isExecutableResult(audit) ? "DONE" : "DIAGNOSTIC", message: "离线 MILP 精确复核完成" } }, "certified-audit-complete");
      toast("离线 MILP 精确复核完成", "success");
    } catch (error) { failOptimizerProgress(error.message); store.set({ runState: { status: "ERROR", message: error.message } }, "certified-audit-error"); announceError(`MILP 精确复核失败 ${error.message}`); }
  });
  root.querySelector("#runDispatch")?.addEventListener("click", () => solve(options()));
  root.querySelector("#solverForm")?.addEventListener("submit", (event) => { event.preventDefault(); solve(options()); });
  root.querySelector("#standardRun")?.addEventListener("click", loadStandardForForecast);
}
