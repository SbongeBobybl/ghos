"use strict";

import { api } from "./api.js";
import {
  drawHeatmap, drawLineChart, legendHtml,
} from "./charts.js";
import { announceError, escapeHtml, finiteNumber, store, toast } from "./state.js";

import { STRESS_STAGES, stageSummary, stressComparisonMarkup, stressDataTable } from "./stress-comparison.js";

let selectedStressType = "RENEWABLE_DROP";

const TYPES = [
  ["RENEWABLE_DROP", "新能源骤降", "风光可用功率在指定窗口下降"],
  ["RENEWABLE_SURGE", "新能源激增", "风光可用功率在指定窗口上升"],
  ["LOAD_SURGE", "负荷跃升", "负荷倍率在指定窗口提升"],
  ["STORAGE_LOW", "储氢低库存", "初始库存逼近下边界"],
  ["STORAGE_HIGH", "储氢高库存", "初始库存逼近上边界"],
];

function summary(stage) { return stageSummary(stage); }
function visual(stage) { return stage?.visual || {}; }

function resultView(payload) {
  if (!payload) return `<div class="empty-panel visual-empty"><div><h3>选择工况后运行测试</h3></div></div>`;
  const optimized = summary(payload.optimized);
  const type = payload.stress?.definition?.type;
  const title = TYPES.find(([id]) => id === type)?.[1] || payload.stress?.name || "压力测试";
  // Keep a genuine failed check visible without a decorative success badge.
  const warning = optimized.ac_passed === false
    ? `<p class="stress-check-warning" role="status">重新优化未通过潮流校核</p>`
    : /FAILED|INFEASIBLE|ERROR|NO_COMPLETED_PLAN/.test(optimized.status || "")
      ? `<p class="stress-check-warning" role="status">重新优化未生成可用计划</p>`
      : "";
  return `<section class="stress-result-view">
    <header class="stress-result-header"><h2>${escapeHtml(title)}</h2>${warning}</header>
    ${stressComparisonMarkup(payload)}
    ${stressDataTable(payload)}
    <div class="stress-viz-grid-rich">
      <article class="studio-panel"><div class="studio-panel-head"><h3>新能源消纳功率</h3><span class="stress-plot-unit">kW</span></div><canvas id="stressRenewableFlow" class="dynamic-chart"></canvas>${legendHtml(STRESS_STAGES)}</article>
      <article class="studio-panel"><div class="studio-panel-head"><h3>电解槽功率</h3><span class="stress-plot-unit">kW</span></div><canvas id="stressElyFlow" class="dynamic-chart"></canvas>${legendHtml(STRESS_STAGES)}</article>
      <article class="studio-panel"><div class="studio-panel-head"><h3>最低节点电压</h3><span class="stress-plot-unit">p.u.</span></div><canvas id="stressVoltageFlow" class="dynamic-chart"></canvas>${legendHtml(STRESS_STAGES)}</article>
      <article class="studio-panel"><div class="studio-panel-head"><h3>储氢库存</h3><span class="stress-plot-unit">kg</span></div><canvas id="stressInventoryFlow" class="dynamic-chart"></canvas>${legendHtml(STRESS_STAGES)}</article>
      <article class="studio-panel stress-wide"><div class="studio-panel-head"><h3>优化后节点电压</h3><span class="stress-plot-unit">p.u.</span></div><div class="heatmap-wrap"><canvas id="stressVoltageHeatmap" class="dynamic-chart heatmap-chart"></canvas></div></article>
      <article class="studio-panel stress-wide"><div class="studio-panel-head"><h3>优化后支路负载</h3><span class="stress-plot-unit">%</span></div><div class="heatmap-wrap"><canvas id="stressLineHeatmap" class="dynamic-chart heatmap-chart"></canvas></div></article>
    </div>
  </section>`;
}

function drawResults(root, payload) {
  if (!payload?.optimized) return;
  const stages = STRESS_STAGES.map(stage => ({ ...stage, visual: visual(payload[stage.key]) }));
  const ov = visual(payload.optimized);
  const labels = [...stages].reverse().find(stage => stage.visual.labels?.length)?.visual.labels || [];
  const three = (group, key) => stages.map((stage, index) => ({
    label: stage.label, values: stage.visual[group]?.[key] || [], color: stage.color,
    width: index === 2 ? 2.4 : 1.8,
  }));
  const regions = stressRegion(payload, labels);
  drawLineChart(root.querySelector("#stressRenewableFlow"), labels, three("series", "renewable_used_kw"), { includeZero: true, axisDigits: 0, unit: "kW", xRegions: regions });
  drawLineChart(root.querySelector("#stressElyFlow"), labels, three("series", "electrolyzer_power_kw"), { includeZero: true, axisDigits: 0, unit: "kW", xRegions: regions });
  drawLineChart(root.querySelector("#stressVoltageFlow"), labels, three("series", "ac_voltage_min_pu"), { axisDigits: 3, unit: "p.u.", xRegions: regions });
  drawLineChart(root.querySelector("#stressInventoryFlow"), labels, three("hydrogen", "inventory_kg"), { axisDigits: 1, unit: "kg", xRegions: regions });
  drawVoltageHeatmap(root.querySelector("#stressVoltageHeatmap"), labels, ov.voltage_by_bus_pu || {});
  drawLoadingHeatmap(root.querySelector("#stressLineHeatmap"), labels, ov.line_loading_ratio || {});
}

function stressRegion(payload, labels) {
  const def=payload?.stress?.definition||{};
  if (!labels?.length || !Number.isFinite(Number(def.start_hour)) || !Number.isFinite(Number(def.duration_hours))) return [];
  const start=Math.max(0,Number(def.start_hour));
  const end=Math.min(labels.length-1,start+Number(def.duration_hours)-1);
  return [{start,end,color:"rgba(201,149,69,.10)"}];
}
function drawVoltageHeatmap(canvas,labels,map) {
  const buses=Object.keys(map).sort((a,b)=>Number(a)-Number(b));
  if (!buses.length) return;
  drawHeatmap(canvas,labels,buses,buses.map((id)=>map[id]),{kind:"voltage",min:.95,max:1.05,leftMargin:48});
}
function drawLoadingHeatmap(canvas,labels,map) {
  const lines=Object.keys(map);
  if (!lines.length) return;
  drawHeatmap(canvas,labels,lines,lines.map((id)=>(map[id]||[]).map((v)=>finiteNumber(v))),{kind:"loading",leftMargin:58});
}

function formFields(type) {
  if (["STORAGE_LOW", "STORAGE_HIGH"].includes(type)) {
    return `<div class="form-field"><label for="inventoryRatio">库存位置（0–1）</label><input id="inventoryRatio" type="number" min="0" max="1" step="0.01" value="${type === "STORAGE_LOW" ? "0.08" : "0.92"}"></div>`;
  }
  const factor = type === "RENEWABLE_DROP" ? 0.35 : type === "RENEWABLE_SURGE" ? 1.25 : 1.15;
  return `<div class="form-field"><label for="startHour">开始时刻</label><input id="startHour" type="number" min="0" max="23" step="1" value="10"></div>
    <div class="form-field"><label for="durationHours">持续时间（h）</label><input id="durationHours" type="number" min="1" max="24" step="1" value="4"></div>
    <div class="form-field full"><label for="stressFactor">${type === "LOAD_SURGE" ? "负荷倍率" : "风光倍率"}</label><input id="stressFactor" type="number" min="0.01" max="5" step="0.05" value="${factor}"></div>`;
}

async function runStress(root) {
  const state = store.get();
  const type = root.querySelector("#stressType").value;
  selectedStressType = type;
  const definition = { type };
  if (["STORAGE_LOW", "STORAGE_HIGH"].includes(type)) definition.inventory_ratio = Number(root.querySelector("#inventoryRatio").value);
  else {
    definition.start_hour = Number(root.querySelector("#startHour").value);
    definition.duration_hours = Number(root.querySelector("#durationHours").value);
    const factor = Number(root.querySelector("#stressFactor").value);
    if (type === "LOAD_SURGE") definition.load_factor = factor;
    else { definition.wind_factor = factor; definition.pv_factor = factor; }
  }
  const btn = root.querySelector("#runStress");
  btn.disabled = true; btn.textContent = "正在计算…";
  root.querySelector("#stressOutput").innerHTML = `<div class="solve-live lab-solve"><span class="loader"></span><div><strong>三阶段压力测试计算中</strong><p>正常计划 → 扰动后原计划回放 → 扰动场景重新优化</p></div></div>`;
  try {
    const result = await api.runStress(state.scenario, definition, { time_limit_s: 120, mip_gap: 0.0001, max_loss_iterations: 5 });
    selectedStressType = result?.stress?.definition?.type || type;
    store.set({ stressResult: result }, "stress-complete");
    toast("三阶段压力测试完成", "success");
  } catch (error) { announceError(`压力测试失败：${error.message}`); }
  finally { btn.disabled = false; btn.textContent = "运行压力测试"; renderStress(root, store.get()); }
}

export function renderStress(root, state) {
  root.innerHTML = `<header class="page-header compact-header"><div class="page-header-copy"><h2>极限工况压力测试</h2></div><div class="page-actions"><a class="button quiet" href="#/comparison">返回调度效果实验</a></div></header>
  <section class="stress-lab-layout">
    <aside class="card stress-control"><div class="card-head"><div><h2>构造扰动</h2><p>${escapeHtml(state.scenarioMeta?.name || state.scenario?.name || "当前场景")}</p></div></div><div class="card-body">
      <div class="form-field"><label for="stressType">工况类型</label><select id="stressType">${TYPES.map(([id,name])=>`<option value="${id}" ${id === selectedStressType ? "selected" : ""}>${name}</option>`).join("")}</select></div>
      <div id="stressFields" class="form-grid" style="margin-top:16px">${formFields(selectedStressType)}</div>
      <div class="form-footer"><button id="runStress" class="button primary" type="button">运行压力测试</button></div>
    </div></aside>
    <main id="stressOutput" class="stress-output-rich">${resultView(state.stressResult)}</main>
  </section>`;
  const select = root.querySelector("#stressType");
  select.addEventListener("change", () => { selectedStressType = select.value; root.querySelector("#stressFields").innerHTML = formFields(select.value); });
  root.querySelector("#runStress")?.addEventListener("click", () => runStress(root));
  requestAnimationFrame(() => drawResults(root, state.stressResult));
}
