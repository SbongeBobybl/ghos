"use strict";

import { escapeHtml, formatNumber, scenarioLabels } from "./state.js";
import { mountTopology } from "./topology.js";

function seriesFromState(value, candidates) {
  if (Array.isArray(value)) {
    if (!value.length || typeof value[0] !== "object") return value;
    return value.map((entry) => candidates.map((key) => entry?.[key]).find((item) => item !== undefined) ?? null);
  }
  if (value && typeof value === "object") {
    for (const key of candidates) if (Array.isArray(value[key])) return value[key];
  }
  return null;
}

function busVoltageMap(result) {
  const scientific = result?.network?.ac_bus_state_by_bus || {};
  if (Object.keys(scientific).length) return Object.fromEntries(Object.entries(scientific).map(([id, value]) => [id, seriesFromState(value, ["voltage_pu", "v_pu", "voltage"]) || []]));
  return result?.network?.ac_voltage_by_bus_pu || result?.ac_validation?.voltage_by_bus_pu || {};
}

function lineLoadingMap(result) {
  const scientific = result?.network?.ac_line_state_by_line || {};
  if (Object.keys(scientific).length) return Object.fromEntries(Object.entries(scientific).map(([id, value]) => [id, seriesFromState(value, ["loading_ratio", "line_loading_ratio", "loading"]) || []]));
  return result?.network?.ac_line_loading_by_line_ratio || result?.ac_validation?.line_loading_by_line_ratio || {};
}

function topologyResult(result) {
  if (!result) return null;
  return {
    ...result,
    network: {
      ...result.network,
      ac_voltage_by_bus_pu: busVoltageMap(result),
      ac_line_loading_by_line_ratio: lineLoadingMap(result),
    },
  };
}

function engineeringLegend() {
  return `<div class="topology-legend"><span class="legend-item"><i class="legend-swatch" style="--legend-color:var(--green-500)"></i>电压正常</span><span class="legend-item"><i class="legend-swatch" style="--legend-color:var(--amber-500)"></i>距有效限值 ≤ 0.006 p.u.</span><span class="legend-item"><i class="legend-swatch" style="--legend-color:var(--red-500)"></i>AC 校核越限（含求解器容差）</span><span class="legend-item">节点下方：电压 p.u.</span><span class="legend-item">支路数字：负载率；箭头：AC 有功潮流方向</span></div>`;
}

function engineeringStorageScope(scenario) {
  const units = Math.max(1, Number(scenario?.hydrogen?.storage_units) || 1);
  return units <= 1 ? "" : `<p class="topology-model-scope">${units} 个储氢单元共享接入点；电气拓扑按一个聚合库存状态建模，不重复绘制为独立电气设备。</p>`;
}

export function renderTopologyPage(root, state) {
  if (state.resultOrigin === "history" && state.result && !state.resultScenario) {
    root.innerHTML = `<header class="page-header"><div class="page-header-copy"><p class="eyebrow">INTERACTIVE AC FEEDER</p><h2>节点状态拓扑</h2></div></header><div class="empty-panel"><p>该历史档案不含场景快照。为避免把潮流结果映射到错误网络，拓扑叠加已禁用。</p><div class="inline-actions"><a class="button" href="#/history">返回运行档案</a><a class="button quiet" href="#/scenarios">查看当前场景</a></div></div>`;
    return;
  }
  const scenario = state.resultScenario || state.scenario;
  const result = state.result;
  if (!scenario) {
    root.innerHTML = '<div class="empty-panel"><p>尚未载入网络场景。</p></div>';
    return;
  }
  const labels = scenarioLabels(scenario);
  const hour = Math.min(state.topologyHour || 0, Math.max(0, labels.length - 1));
  const hasSnapshot = Boolean(state.resultScenario);
  const hasAc = Boolean(result && hasSnapshot && Object.keys(busVoltageMap(result)).length && typeof result.ac_validation?.passed === "boolean");
  const source = hasAc ? (state.resultOrigin === "history" ? "历史档案 AC 结果" : "当前场景 AC 结果") : result && !hasSnapshot ? "档案缺少场景快照 · 禁止叠加" : result ? "结果存在，但无完整 AC 节点状态" : "场景结构预览 · 运行量 N/A";
  const sourceClass = hasAc ? (result.ac_validation.passed ? "success" : "danger") : "warning";
  root.innerHTML = `<header class="page-header"><div class="page-header-copy"><p class="eyebrow">INTERACTIVE AC FEEDER</p><h2>节点状态拓扑</h2><p>在同一张工程拓扑上读取节点电压、支路负载率与潮流方向。</p></div><div class="page-actions"><span class="badge ${sourceClass}">${escapeHtml(source)}</span><a class="button" href="#/scenarios">编辑拓扑</a></div></header>
    ${!hasAc ? `<div class="notice warning" style="margin-bottom:14px">${result && !hasSnapshot ? "当前结果没有对应场景快照，为避免错配，不显示节点与支路运行量。" : "当前没有可映射的 AC 潮流结果；所有缺失运行量明确显示为 N/A。"}</div>` : ""}
    <article class="card">
      <div class="card-head"><div><p class="eyebrow">RADIAL NETWORK</p><h2>配电网运行断面</h2><p id="topologyTimeText">当前时刻：${escapeHtml(labels[hour] || `${hour}:00`)}</p></div><div class="card-actions"><span class="unit-chip">${scenario.buses?.length || 0} BUS</span><span class="unit-chip">${scenario.branches?.length || 0} BRANCH</span></div></div>
      <div id="fullTopology" class="topology-frame full"></div>
      ${engineeringLegend()}${engineeringStorageScope(scenario)}
      <div class="timeline-control"><span>${escapeHtml(labels[0] || "00:00")}</span><input id="topologyTimeline" type="range" min="0" max="${Math.max(0, labels.length - 1)}" step="1" value="${hour}" aria-label="选择潮流结果时刻"><output id="topologyHourOutput">${escapeHtml(labels[hour] || "—")}</output></div>
    </article>
    <section class="grid grid-4" style="margin-top:14px">
      <article class="kpi" style="--kpi-accent:var(--blue-500)"><p class="kpi-label">Slack bus</p><p class="kpi-value">${escapeHtml(scenario.base?.slack_bus ?? 1)}<small>Bus</small></p><p class="kpi-note">AC 潮流参考节点</p></article>
      <article class="kpi" style="--kpi-accent:var(--green-500)"><p class="kpi-label">新能源设备</p><p class="kpi-value">${scenario.renewables?.length || 0}<small>台</small></p><p class="kpi-note">风电与光伏</p></article>
      <article class="kpi" style="--kpi-accent:var(--cyan-600)"><p class="kpi-label">电解槽</p><p class="kpi-value">${scenario.electrolyzers?.length || 0}<small>台</small></p><p class="kpi-note">ALK 与 PEM</p></article>
      <article class="kpi" style="--kpi-accent:var(--violet-500)"><p class="kpi-label">AC 最大支路负载率</p><p class="kpi-value">${hasAc ? formatNumber(result?.metrics?.ac_max_line_loading_pct, 2) : "N/A"}<small>${hasAc ? "%" : ""}</small></p><p class="kpi-note">全支路 · 全时段</p></article>
    </section>`;
  const normalized = hasAc ? topologyResult(result) : null;
  const container = root.querySelector("#fullTopology");
  mountTopology(container, scenario, normalized, hour, { showMeasurements:true });
  const slider = root.querySelector("#topologyTimeline");
  slider.addEventListener("input", () => {
    const next = Number(slider.value);
    state.topologyHour = next;
    root.querySelector("#topologyHourOutput").textContent = labels[next] || `${next}:00`;
    root.querySelector("#topologyTimeText").textContent = `当前时刻：${labels[next] || `${next}:00`}`;
    mountTopology(container, scenario, normalized, next, { showMeasurements:true });
  });
}
