"use strict";

import { drawBarChart, drawDonutChart, drawLineChart, legendHtml } from "./charts.js";
import { escapeHtml, finiteNumber, formatNumber, scenarioLabels, sum } from "./state.js";
import { mountTopology } from "./topology.js";
import { assetSvg } from "./asset-visuals.js";
import { energyStory } from "./energy-story.js";
import { capabilityGallery, platformIntro, mountHomeExperience, disposeHomeExperience } from "./home-experience.js";
import { homeOrbit, mountHomeOrbit, disposeHomeOrbit } from "./home-orbit.js";

function metric(label, value, unit, digits = 2) {
  return `<div class="hero-metric"><span>${label}</span><strong>${formatNumber(value, digits)}${unit ? `<small>${unit}</small>` : ""}</strong></div>`;
}

function resultMetrics(result) {
  const m = result?.metrics || {};
  return `${metric("新能源利用（含外送）", m.renewable_utilization_pct, "%", 2)}${metric("氢气产量", m.hydrogen_production_kg, " kg", 1)}${metric("最低电压", m.ac_voltage_min_pu, " p.u.", 4)}${metric("运行目标值", (m.dispatch_cost_yuan ?? m.objective_yuan), " 元", 0)}`;
}

function modelMetrics(state) {
  const s = state.scenario || {};
  const loaded = Boolean(state.scenario);
  return `${metric("网络规模", loaded ? (s.buses?.length || 0) : null, " 节点", 0)}${metric("调度周期", loaded ? (s.time?.periods || 0) : null, " 时段", 0)}${metric("电解槽", loaded ? (s.electrolyzers?.length || 0) : null, " 台", 0)}${metric("新能源", loaded ? (s.renewables?.length || 0) : null, " 台", 0)}`;
}

// Hero specification row: computed results when present, otherwise the loaded model's size.
function heroSpecs(state, result) {
  if (result) {
    const m = result.metrics || {};
    return [["新能源利用（含外送）", m.renewable_utilization_pct, "%", 2], ["氢气产量", m.hydrogen_production_kg, "kg", 1], ["最低电压", m.ac_voltage_min_pu, "p.u.", 4], ["运行目标值", m.dispatch_cost_yuan ?? m.objective_yuan, "元", 0]];
  }
  const s = state.scenario || {};
  const loaded = Boolean(state.scenario);
  return [["网络规模", loaded ? (s.buses?.length || 0) : null, "节点", 0], ["调度周期", loaded ? (s.time?.periods || 0) : null, "时段", 0], ["电解槽", loaded ? (s.electrolyzers?.length || 0) : null, "台", 0], ["新能源", loaded ? (s.renewables?.length || 0) : null, "台", 0]];
}

// Hydrogen Balmer lines (nm), shown as the dark absorption lines they leave in sunlight.
const BALMER = [["Hα", 656], ["Hβ", 486], ["Hγ", 434], ["Hδ", 410]];

function closingBand() {
  const lines = BALMER.map(([name, nm]) => `<i style="--nm:${nm}"></i><b style="--nm:${nm}">${name} ${nm} nm</b>`).join("");
  return `<footer class="gx-closing">
    <div class="gx-spectrum" role="img" aria-label="可见光谱中的氢巴尔末吸收线：Hα 656 nm、Hβ 486 nm、Hγ 434 nm、Hδ 410 nm">${lines}</div>
    <div class="gx-closing-row"><p class="gx-closing-title">源网氢协同优化</p>
      <nav aria-label="常用入口"><a href="#/multiscale">预测与滚动</a><a href="#/optimizer">日前调度</a><a href="#/results">结果分析</a><a href="#/comparison">方案实验</a><a href="#/history">运行档案 ↗</a></nav>
    </div>
  </footer>`;
}

function aggregateAvailable(scenario, kind) {
  const periods = scenarioLabels(scenario).length;
  return Array.from({ length: periods }, (_, t) => (scenario?.renewables || [])
    .filter((item) => String(item.kind || "").toLowerCase() === kind)
    .reduce((total, item) => total + (finiteNumber(item.available_kw?.[t]) ?? 0), 0));
}

function loadSeries(scenario) {
  const base = (scenario?.buses || []).reduce((total, bus) => total + (finiteNumber(bus.p_load_kw) ?? 0), 0);
  return scenarioLabels(scenario).map((_, t) => base * (finiteNumber(scenario?.load_multiplier?.[t]) ?? 1));
}

function electrolyzerCapacity(scenario) {
  return (scenario?.electrolyzers || []).reduce((total, item) => {
    const points = Array.isArray(item.breakpoints) ? item.breakpoints : [];
    const maximum = points.reduce((m, point) => Math.max(m, finiteNumber(point?.p_kw) ?? 0), 0);
    return total + maximum;
  }, 0);
}

function renewableCapacity(scenario, kind) {
  return (scenario?.renewables || [])
    .filter((item) => String(item.kind || "").toLowerCase() === kind)
    .reduce((total, item) => total + (finiteNumber(item.rated_kw) ?? Math.max(0, ...(item.available_kw || []).map((value) => finiteNumber(value) ?? 0))), 0);
}

function scenarioEnergy(scenario, values) {
  return sum(values) * (finiteNumber(scenario?.time?.step_hours) ?? 1);
}


function statusVisuals(result, scenario) {
  const m = result?.metrics || {};
  const inventory = result?.hydrogen?.inventory_kg?.at?.(-1) ?? finiteNumber(scenario?.hydrogen?.storage_initial_kg);
  const min = finiteNumber(scenario?.hydrogen?.storage_min_kg) ?? 0;
  const max = finiteNumber(scenario?.hydrogen?.storage_max_kg) ?? 0;
  const storagePct = max > min && finiteNumber(inventory) !== null ? Math.max(0, Math.min(100, (inventory - min) / (max - min) * 100)) : null;
  return `<dl class="overview-ledger">
    <div><dt>新能源利用率 <small>含外送</small></dt><dd>${formatNumber(result ? m.renewable_utilization_pct : null, 2)} <small>%</small></dd></div>
    <div><dt>最低节点电压</dt><dd>${formatNumber(result ? m.ac_voltage_min_pu : null, 4)} <small>p.u.</small></dd></div>
    <div><dt>${result ? "期末" : "初始"}储氢量</dt><dd>${formatNumber(inventory, 1)} <small>kg</small></dd></div>
  </dl>${storagePct === null ? "" : `<div class="inventory-meter" role="meter" aria-label="储氢可用容量占比" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${storagePct.toFixed(1)}"><span style="--inventory-fill:${storagePct}%"></span></div><p class="inventory-caption">可用容量 ${formatNumber(storagePct, 1)}%</p>`}
  ${!result ? '<p class="muted overview-data-note">电压与利用率将在计算后显示。</p>' : ""}`;
}

function capacityBars(scenario) {
  return [
    { label: "风电", value: renewableCapacity(scenario, "wind"), color: "#2f8f68" },
    { label: "光伏", value: renewableCapacity(scenario, "pv"), color: "#c89545" },
    { label: "电解槽", value: electrolyzerCapacity(scenario), color: "#218394" },
    { label: "基础负荷", value: (scenario?.buses || []).reduce((t, b) => t + (finiteNumber(b.p_load_kw) ?? 0), 0), color: "#5e6c66" },
  ];
}

export function renderOverview(root, state) {
  disposeHomeExperience(root);
  disposeHomeOrbit(root);
  const blockedHistorySnapshot = state.resultOrigin === "history" && Boolean(state.result) && !state.resultScenario;
  const scenario = blockedHistorySnapshot ? null : (state.resultScenario || state.scenario);
  const hasScenario = Boolean(scenario);
  const result = blockedHistorySnapshot ? null : state.result;
  const m = result?.metrics || {};
  const scenarioLabel = state.resultOrigin === "history"
    ? `${scenario?.name || "历史场景"} · 历史快照`
    : (state.scenarioMeta?.name || scenario?.name || "当前场景");
  const forecastReady = Boolean(state.forecastResult?.wind?.forecast?.length);
  const dayAheadReady = Boolean(state.dayAheadPlan?.run_id);
  const rollingReady = Boolean(state.multiscaleResult?.labels?.length);
  const nextRoute = !forecastReady ? "#/multiscale" : !dayAheadReady ? "#/optimizer" : "#/multiscale";
  const nextLabel = !forecastReady ? "开始日前预测" : !dayAheadReady ? "进入日前优化" : !rollingReady ? "启动日内滚动" : "查看滚动过程";
  root.innerHTML = `
  <div class="overview-workbench overview-home-restored">
  ${homeOrbit({
    titleLines: ["风光与电网协同", "驱动绿色制氢"],
    lede: "以风光荷预测为输入，结合配电网约束、ALK / PEM 电解槽与储氢边界，连接日前调度、日内滚动执行与独立校核。",
    primary: { href: nextRoute, label: nextLabel },
    secondary: { href: "#/scenarios", label: "配置场景" },
    specs: heroSpecs(state, result),
  })}

  ${capabilityGallery()}
  ${platformIntro()}

    ${hasScenario ? `<section class="overview-workspace" aria-label="当前场景数据总览">
      <header class="overview-workspace-head"><div><h3>运行概览</h3><p>${result ? "计算结果" : "场景输入 · 尚未运行优化"}</p></div><span class="overview-scenario-label" title="${escapeHtml(scenarioLabel)}">${escapeHtml(scenarioLabel)}</span></header>
      <div class="hero-metrics">${result ? resultMetrics(result) : modelMetrics(state)}</div>
      <div class="overview-dashboard-grid">
        <article class="visual-panel overview-power-panel">
          <div class="visual-panel-head"><h3>${result ? "调度功率" : "负荷与风光出力"}</h3><a href="${result ? "#/results" : "#/scenarios"}" class="text-link">${result ? "详细结果" : "编辑输入"} ↗</a></div>
          <canvas id="overviewPowerChart" class="chart overview-main-chart" aria-label="场景时序功率曲线"></canvas><div id="overviewPowerLegend"></div>
        </article>
        <article class="visual-panel overview-donut-panel">
          <div class="visual-panel-head"><h3>${result ? "新能源利用结构" : "风光资源结构"}</h3><span class="workbench-unit">kWh</span></div>
          <canvas id="overviewDonut" class="chart compact-chart" aria-label="新能源结构环形图"></canvas><div id="overviewDonutLegend" class="mini-legend"></div>
        </article>
        <article class="visual-panel overview-capacity-panel">
          <div class="visual-panel-head"><h3>设备与负荷规模</h3><span class="workbench-unit">kW</span></div>
          <canvas id="overviewCapacity" class="chart compact-chart" aria-label="系统容量柱状图"></canvas>
        </article>
        <article class="visual-panel overview-rings-panel">
          <div class="visual-panel-head"><h3>运行指标</h3><a class="text-link" href="#/results">查看分析 ↗</a></div>${statusVisuals(result, scenario)}
        </article>
        <article class="visual-panel overview-flow-panel">
          <div class="visual-panel-head"><h3>电能与氢能流</h3><a class="text-link" href="#/results">能量分析 ↗</a></div>${energyStory(result, scenario)}
        </article>
        <article class="visual-panel overview-topology-panel">
          <div class="visual-panel-head"><h3>${scenario?.buses?.length || 0} 节点配电网</h3><a href="#/scenarios" class="text-link">编辑拓扑 ↗</a></div>
          <div id="overviewTopology" class="topology-frame overview-topology"></div>
        </article>
      </div>
    </section>` : blockedHistorySnapshot ? `<section class="empty-panel"><h3>历史场景快照缺失</h3><p>无法把旧结果叠加到当前电网。</p><a class="button quiet" href="#/history">查看运行档案</a></section>` : '<section class="overview-loading-note" aria-live="polite"><span class="loader"></span><strong>正在载入场景</strong></section>'}

    ${closingBand()}
  </div>`;

  mountHomeExperience(root, state);
  mountHomeOrbit(root, state);
  if (!hasScenario) return;
  const renderedPage = root.firstElementChild;
  const drawVisuals = () => {
    // Idle work belongs to this render; the persistent root survives route changes.
    if (!root.isConnected || !root.contains(renderedPage)) return;
    const labels = scenarioLabels(scenario);
    const load = result?.series?.load_kw || loadSeries(scenario);
    const wind = aggregateAvailable(scenario, "wind");
    const pv = aggregateAvailable(scenario, "pv");
    const powerDatasets = result ? [
      { label: "负荷", values: load, color: "#202124", width: 2.2, marker: "circle" },
      { label: "新能源消纳", values: result.series?.renewable_used_kw || [], color: "#009e73", width: 1.9, marker: "square" },
      { label: "电网购电", values: result.series?.grid_import_kw || [], color: "#0072b2", width: 1.7, marker: "triangle" },
      { label: "电解槽", values: result.series?.electrolyzer_power_kw || [], color: "#d55e00", width: 1.8, marker: "diamond" },
    ] : [
      { label: "负荷", values: load, color: "#202124", width: 2.2, marker: "circle" },
      { label: "风电", values: wind, color: "#56b4e9", width: 1.8, marker: "square" },
      { label: "光伏", values: pv, color: "#e69f00", width: 1.8, marker: "triangle" },
    ];
    drawLineChart(root.querySelector("#overviewPowerChart"), labels, powerDatasets, { includeZero: true, axisDigits: 0, xLabel: "时间 (h)", yLabel: "功率 (kW)" });
    const legendRoot = root.querySelector("#overviewPowerLegend");
    if (legendRoot) legendRoot.innerHTML = legendHtml(powerDatasets.map(({ label, color }) => ({ label, color })));

    const donutSegments = result ? [
      { label: "已消纳", value: finiteNumber(m.renewable_used_kwh) ?? 0, color: "#009e73" },
      { label: "弃电", value: finiteNumber(m.curtailment_kwh) ?? 0, color: "#e69f00" },
    ] : [
      { label: "风电", value: scenarioEnergy(scenario, wind), color: "#56b4e9" },
      { label: "光伏", value: scenarioEnergy(scenario, pv), color: "#e69f00" },
    ];
    drawDonutChart(root.querySelector("#overviewDonut"), donutSegments, {
      centerValue: result ? finiteNumber(m.renewable_utilization_pct) : donutSegments.reduce((t, s) => t + s.value, 0),
      centerDigits: result ? 1 : 0,
      centerLabel: result ? "利用率 %（含外送）" : `${formatNumber(scenarioEnergy(scenario, scenarioLabels(scenario).map(() => 1)), 0)}h kWh`,
    });
    const donutLegend = root.querySelector("#overviewDonutLegend");
    if (donutLegend) donutLegend.innerHTML = donutSegments.map((item) => `<span><i style="--legend:${item.color}"></i>${escapeHtml(item.label)} <b>${formatNumber(item.value, 0)}</b></span>`).join("");

    const capacity = capacityBars(scenario);
    drawBarChart(root.querySelector("#overviewCapacity"), capacity.map((item) => item.label), [{ values: capacity.map((item) => item.value), color: "#0072b2" }], { includeZero: true, axisDigits: 0, xLabel: "设备类型", yLabel: "额定容量 (kW)" });
    mountTopology(root.querySelector("#overviewTopology"), scenario, result, state.topologyHour || 0, { mini: true });
  };
  if ("requestIdleCallback" in window) window.requestIdleCallback(drawVisuals, { timeout: 350 });
  else window.setTimeout(drawVisuals, 40);
}
