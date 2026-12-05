"use strict";

import { assetSvg } from "./asset-visuals.js";

import { api, ApiError } from "./api.js";
import { drawBarChart, drawDonutChart, drawLineChart, legendHtml } from "./charts.js";
import { mountTopology } from "./topology.js";
import { icon } from "./icons.js";
import {
  announceError, closeDialog, deepClone, downloadBlob, escapeHtml, finiteNumber,
  formatNumber, openDialog, scenarioLabels, store, toast,
} from "./state.js";

let activeTab = "library";
let importPayload = null;
let importSourceName = "";
let topologyDraft = null;
let topologyDraftSource = null;
let topologySelection = null;
let topologyEditMode = "inspect";
let topologyConnectFrom = null;
let topologyHistory = [];
let topologyDirty = false;

function recordScenario(record) {
  if (!record) return null;
  if (record.buses && record.branches) return record;
  if (record.scenario?.buses) return record.scenario;
  if (record.scenario_json) {
    try { return typeof record.scenario_json === "string" ? JSON.parse(record.scenario_json) : record.scenario_json; }
    catch { return null; }
  }
  return null;
}

function recordMeta(record) {
  return {
    id: record?.id ?? record?.scenario_id ?? null,
    name: record?.name || recordScenario(record)?.name || "未命名场景",
    category: record?.category || "研究场景",
    description: record?.description || recordScenario(record)?.description || "",
    source_label: record?.source_label || record?.source || "用户场景",
    base_scenario_id: record?.base_scenario_id || null,
    is_builtin: Boolean(record?.is_builtin) || /^S0[1-6]$/i.test(String(record?.id || record?.scenario_id || "")),
  };
}


function displayScenarioDescription(meta, scenario) {
  const builtin = {
    S01: "标准基准场景",
    S02: "高新能源渗透",
    S03: "高负荷压力",
    S04: "风光波动增强",
    S05: "储氢低库存",
    S06: "储氢高库存",
  };
  const id = String(meta?.id || "").toUpperCase();
  if (builtin[id]) return builtin[id];
  const text = meta?.description || scenario?.description || "当前工作场景";
  return /[\u4e00-\u9fff]/.test(text) ? text : "自定义研究场景";
}

function tabs() {
  const items = [
    ["library", "场景总览"], ["timeseries", "时序数据"], ["topology", "网络拓扑"],
    ["devices", "设备参数"], ["import", "导入导出"],
  ];
  return `<div class="scenario-tabs" role="tablist">${items.map(([id, label]) => `<button type="button" class="scenario-tab" data-scenario-tab="${id}" aria-selected="${activeTab === id}">${label}</button>`).join("")}</div>`;
}

function aggregateKind(scenario, kind) {
  const periods = scenarioLabels(scenario).length;
  return Array.from({ length: periods }, (_, t) => (scenario?.renewables || [])
    .filter((item) => item.kind === kind)
    .reduce((sum, item) => sum + (finiteNumber(item.available_kw?.[t]) ?? 0), 0));
}

function loadProfile(scenario) {
  const base = (scenario?.buses || []).reduce((sum, bus) => sum + (finiteNumber(bus.p_load_kw) ?? 0), 0);
  return scenarioLabels(scenario).map((_, t) => base * (finiteNumber(scenario?.load_multiplier?.[t]) ?? 1));
}


function scenarioStepHours(scenario) {
  return finiteNumber(scenario?.time?.step_hours) ?? 1;
}

function electrolyzerCapacity(scenario) {
  return (scenario?.electrolyzers || []).reduce((total, item) => total + (item.breakpoints || []).reduce((maximum, point) => Math.max(maximum, finiteNumber(point?.p_kw) ?? 0), 0), 0);
}

function renewableCapacity(scenario, kind) {
  return (scenario?.renewables || []).filter((item) => String(item.kind || "").toLowerCase() === kind).reduce((total, item) => total + (finiteNumber(item.rated_kw) ?? Math.max(0, ...(item.available_kw || []).map((value) => finiteNumber(value) ?? 0))), 0);
}

function drawTimeSeriesEditorVisuals(root, scenario) {
  const labels = scenarioLabels(scenario);
  const periods = labels.length;
  const read = (key, fallback) => Array.from({ length: periods }, (_, i) => {
    const field = root.querySelector(`[data-ts="${key}"][data-i="${i}"]`);
    const value = field ? Number(field.value) : finiteNumber(fallback?.[i]);
    return Number.isFinite(value) ? value : 0;
  });
  const loadMultiplier = read("load", scenario.load_multiplier);
  const base = (scenario.buses || []).reduce((total, bus) => total + (finiteNumber(bus.p_load_kw) ?? 0), 0);
  const load = loadMultiplier.map((value) => base * value);
  const wind = read("wind", aggregateKind(scenario, "wind"));
  const pv = read("pv", aggregateKind(scenario, "pv"));
  const buy = read("buy", scenario.grid?.buy_price_yuan_per_kwh);
  const sell = read("sell", scenario.grid?.sell_price_yuan_per_kwh);
  const h2 = read("h2", scenario.hydrogen?.demand_kgph);
  drawLineChart(root.querySelector("#timeSeriesEditorChart"), labels, [{label:"负荷",values:load,color:"#0b4f5c",width:2.2,unit:"kW"},{label:"风电",values:wind,color:"#2f8f68",width:2,unit:"kW"},{label:"光伏",values:pv,color:"#c89545",width:2,unit:"kW"}], {includeZero:true,axisDigits:0});
  drawLineChart(root.querySelector("#timeSeriesPriceChart"), labels, [{label:"购电价",values:buy,color:"#218394",width:2.1,unit:"元/kWh"},{label:"售电价",values:sell,color:"#7b8580",width:1.8,unit:"元/kWh"}], {includeZero:true,axisDigits:2});
  drawLineChart(root.querySelector("#timeSeriesH2Chart"), labels, [{label:"氢需求",values:h2,color:"#685e9f",width:2.2,unit:"kg/h"}], {includeZero:true,axisDigits:1});
}

function libraryList(state) {
  if (!state.scenarios?.length) return '<div class="empty-panel compact-empty"><p>暂无场景记录</p></div>';
  return `<div class="scenario-library-list">${state.scenarios.map((record) => {
    const meta = recordMeta(record);
    const selected = meta.id && String(meta.id) === String(state.scenarioMeta?.id);
    return `<article class="scenario-library-row ${selected ? "selected" : ""}">
      <button type="button" class="scenario-select" data-load-scenario="${escapeHtml(meta.id)}">
        <span class="scenario-code">${escapeHtml(meta.id || "USER")}</span>
        <span><strong>${escapeHtml(meta.name)}</strong><small>${escapeHtml(meta.description || meta.category)}</small></span>
        ${selected ? '<i>当前</i>' : ''}
      </button>
      ${!meta.is_builtin ? `<button type="button" class="scenario-delete" data-delete-scenario="${escapeHtml(meta.id)}" aria-label="删除 ${escapeHtml(meta.name)}">×</button>` : ""}
    </article>`;
  }).join("")}</div>`;
}

function libraryPanel(state) {
  const s = state.scenario;
  if (!s) return '<div class="empty-panel"><p>尚未载入场景</p></div>';
  const totalLoad = (s.buses || []).reduce((sum, bus) => sum + Number(bus.p_load_kw || 0), 0);
  return `<section class="scenario-studio">
    <aside class="scenario-browser">
      <div class="studio-head"><div><span>SCENARIO LIBRARY</span><h3>场景库</h3></div><button id="refreshScenarios" class="text-button" type="button">刷新</button></div>
      ${libraryList(state)}
    </aside>
    <div class="scenario-canvas">
      <div class="scenario-identity"><div><span class="section-number">WORKING SCENARIO</span><h2>${escapeHtml(state.scenarioMeta?.name || s.name || "未命名场景")}</h2><p class="scenario-subline">${escapeHtml(state.scenarioMeta?.category || "研究场景")} · ${escapeHtml(state.scenarioMeta?.source_label || "当前配置")}</p></div><span class="validation-dot ${state.validation?.valid === false ? "bad" : "good"}">${state.validation?.valid === false ? "需要修正" : "数据有效"}</span></div>
      <div class="scenario-stat-row">
        <div><span>网络</span><strong>${s.buses?.length || 0}</strong><small>节点</small></div>
        <div><span>支路</span><strong>${s.branches?.length || 0}</strong><small>条</small></div>
        <div><span>基础负荷</span><strong>${formatNumber(totalLoad, 0)}</strong><small>kW</small></div>
        <div><span>调度时域</span><strong>${scenarioLabels(s).length}</strong><small>时段</small></div>
      </div>
      <div class="scenario-visual-grid">
        <article class="studio-panel scenario-profile-panel"><div class="studio-panel-head"><div><span>TARGET-DAY REALIZATION</span><h3>目标日回放曲线</h3><small class="panel-status-note">仿真实际 · 不作为日前预测输入</small></div><button class="text-button" type="button" data-jump-tab="timeseries">编辑</button></div><canvas id="scenarioProfileChart" class="chart scenario-chart"></canvas>${legendHtml([{label:"负荷",color:"#0b4f5c"},{label:"风电",color:"#2f8f68"},{label:"光伏",color:"#c89545"}])}</article>
        <article class="studio-panel scenario-mix-panel"><div class="studio-panel-head"><div><span>RESOURCE MIX</span><h3>新能源结构</h3></div></div><canvas id="scenarioMixChart" class="chart scenario-small-chart"></canvas><div id="scenarioMixLegend" class="mini-legend"></div></article>
        <article class="studio-panel scenario-capacity-panel"><div class="studio-panel-head"><div><span>SYSTEM SCALE</span><h3>容量与负荷</h3></div></div><canvas id="scenarioCapacityChart" class="chart scenario-small-chart"></canvas></article>
        <article class="studio-panel scenario-topology-panel"><div class="studio-panel-head"><div><span>NETWORK</span><h3>拓扑预览</h3></div><button class="text-button" type="button" data-jump-tab="topology">编辑</button></div><div id="scenarioTopologyPreview" class="topology-frame scenario-topology-preview"></div></article>
      </div>
      <div class="scenario-quick-actions">
        <button id="saveScenario" class="button primary" type="button">保存为新场景</button>
        <button id="exportScenarioJson" class="button" type="button">导出 JSON</button>
        <button id="exportScenarioCsv" class="button" type="button">导出时序 CSV</button>
        <a class="button quiet" href="#/optimizer">进入调度</a>
      </div>
    </div>
  </section>`;
}

function timeseriesPanel(state) {
  const s = state.scenario;
  if (!s) return '<div class="empty-panel"><p>请先载入场景</p></div>';
  const labels = scenarioLabels(s), wind = aggregateKind(s, "wind"), pv = aggregateKind(s, "pv");
  const rows = labels.map((label, t) => `<tr>
    <th>${escapeHtml(label)}</th>
    <td><input data-ts="load" data-i="${t}" type="number" step="0.001" value="${escapeHtml(s.load_multiplier?.[t] ?? 1)}"></td>
    <td><input data-ts="wind" data-i="${t}" type="number" min="0" step="0.1" value="${escapeHtml(wind[t])}"></td>
    <td><input data-ts="pv" data-i="${t}" type="number" min="0" step="0.1" value="${escapeHtml(pv[t])}"></td>
    <td><input data-ts="buy" data-i="${t}" type="number" min="0" step="0.001" value="${escapeHtml(s.grid?.buy_price_yuan_per_kwh?.[t] ?? 0)}"></td>
    <td><input data-ts="sell" data-i="${t}" type="number" min="0" step="0.001" value="${escapeHtml(s.grid?.sell_price_yuan_per_kwh?.[t] ?? 0)}"></td>
    <td><input data-ts="h2" data-i="${t}" type="number" min="0" step="0.01" value="${escapeHtml(s.hydrogen?.demand_kgph?.[t] ?? 0)}"></td>
  </tr>`).join("");
  return `<section class="editor-workspace">
    <div class="editor-lead"><div><span class="section-number">TARGET-DAY REALIZATION</span><h2>目标日回放数据</h2><p>用于滚动仿真中的实际测量回放与误差评估 日前调度必须先由历史数据生成预测边界</p></div><button id="applyTimeSeries" class="button primary" type="button">应用场景</button></div>
    <div class="timeseries-visual-grid"><article class="studio-panel timeseries-main"><div class="studio-panel-head"><div><span>POWER</span><h3>风光荷</h3></div></div><canvas id="timeSeriesEditorChart" class="chart editor-chart"></canvas>${legendHtml([{label:"负荷",color:"#0b4f5c"},{label:"风电",color:"#2f8f68"},{label:"光伏",color:"#c89545"}])}</article><article class="studio-panel"><div class="studio-panel-head"><div><span>PRICE</span><h3>购售电价</h3></div></div><canvas id="timeSeriesPriceChart" class="chart scenario-small-chart"></canvas>${legendHtml([{label:"购电价",color:"#218394"},{label:"售电价",color:"#7b8580"}])}</article><article class="studio-panel"><div class="studio-panel-head"><div><span>HYDROGEN</span><h3>氢需求</h3></div></div><canvas id="timeSeriesH2Chart" class="chart scenario-small-chart"></canvas></article></div>
    <div class="editable-table-wrap"><table class="editable-table"><thead><tr><th>时间</th><th>负荷倍率</th><th>风电 kW</th><th>光伏 kW</th><th>购电价</th><th>售电价</th><th>氢需求 kg/h</th></tr></thead><tbody>${rows}</tbody></table></div>
  </section>`;
}

function busRow(bus) {
  return `<tr data-bus-row><td><input data-field="id" type="number" step="1" value="${escapeHtml(bus.id)}"></td><td><input data-field="p_load_kw" type="number" step="0.1" value="${escapeHtml(bus.p_load_kw)}"></td><td><input data-field="q_load_kvar" type="number" step="0.1" value="${escapeHtml(bus.q_load_kvar)}"></td><td><input data-field="v_min_pu" type="number" step="0.001" value="${escapeHtml(bus.v_min_pu)}"></td><td><input data-field="v_max_pu" type="number" step="0.001" value="${escapeHtml(bus.v_max_pu)}"></td><td><button class="row-remove" type="button" data-remove-row>×</button></td></tr>`;
}
function branchRow(branch) {
  return `<tr data-branch-row><td><input data-field="id" value="${escapeHtml(branch.id)}"></td><td><input data-field="from_bus" type="number" step="1" value="${escapeHtml(branch.from_bus)}"></td><td><input data-field="to_bus" type="number" step="1" value="${escapeHtml(branch.to_bus)}"></td><td><input data-field="r_ohm" type="number" step="0.0001" value="${escapeHtml(branch.r_ohm)}"></td><td><input data-field="x_ohm" type="number" step="0.0001" value="${escapeHtml(branch.x_ohm)}"></td><td><input data-field="s_max_mva" type="number" step="0.01" value="${escapeHtml(branch.s_max_mva)}"></td><td><button class="row-remove" type="button" data-remove-row>×</button></td></tr>`;
}

function ensureTopologyDraft(scenario) {
  if (!topologyDraft || topologyDraftSource !== scenario) {
    topologyDraft = deepClone(scenario);
    topologyDraftSource = scenario;
    topologySelection = null;
    topologyEditMode = "inspect";
    topologyConnectFrom = null;
    topologyHistory = [];
    topologyDirty = false;
  }
  return topologyDraft;
}

function nextBusId(draft) {
  return Math.max(0, ...(draft.buses || []).map((b) => Number(b.id)).filter(Number.isFinite)) + 1;
}
function nextBranchId(draft) {
  const used = new Set([...(draft.branches || []).map((b) => String(b.id)), ...topologyDevices(draft).map((device) => device.id)]);
  let n = (draft.branches || []).length + 1;
  while (used.has(`L${n}`)) n += 1;
  return `L${n}`;
}

function topologyDevices(draft) {
  const devices = [];
  (draft?.renewables || []).forEach((item) => devices.push({ type:"renewable", ref:`renewable:${item.id}`, id:String(item.id), kind:String(item.kind || "").toLowerCase(), bus:Number(item.bus), item }));
  (draft?.electrolyzers || []).forEach((item) => devices.push({ type:"electrolyzer", ref:`electrolyzer:${item.id}`, id:String(item.id), kind:String(item.kind || "").toLowerCase(), bus:Number(item.bus), item }));
  if (Number.isFinite(Number(draft?.hydrogen?.storage_bus))) devices.push({ type:"storage", ref:"storage:hydrogen", id:"H2-STORAGE", kind:"storage", bus:Number(draft.hydrogen.storage_bus), item:draft.hydrogen });
  return devices;
}

function normalizeDeviceRef(ref) {
  if (typeof ref === "string") return ref;
  return `${ref?.type || ""}:${ref?.id || ""}`;
}

function topologyDevice(draft, ref) {
  const wanted = normalizeDeviceRef(ref);
  return topologyDevices(draft).find((device) => device.ref === wanted) || null;
}

function setTopologyDeviceBus(draft, ref, busId) {
  const device = topologyDevice(draft, ref);
  if (!device) throw new Error("设备已不存在");
  if (device.type === "storage") draft.hydrogen.storage_bus = Number(busId);
  else device.item.bus = Number(busId);
}

function deviceKindLabel(kind) {
  return ({ wind:"风机", pv:"光伏", alk:"ALK 电解槽", pem:"PEM 电解槽", storage:"储氢系统" })[String(kind || "").toLowerCase()] || "设备";
}

function occupiedDevice(draft, busId, exceptRef = null) {
  return topologyDevices(draft).find((device) => Number(device.bus) === Number(busId) && device.ref !== normalizeDeviceRef(exceptRef)) || null;
}

function deviceConflicts(draft) {
  const groups = new Map();
  topologyDevices(draft).forEach((device) => {
    if (!groups.has(device.bus)) groups.set(device.bus, []);
    groups.get(device.bus).push(device);
  });
  return [...groups.entries()].filter(([, devices]) => devices.length > 1).map(([bus, devices]) => ({ bus, devices }));
}

function topologySignature(scenario) {
  if (!scenario) return "";
  return JSON.stringify({
    slack:scenario.base?.slack_bus,
    buses:(scenario.buses || []).map((bus) => [bus.id,bus.p_load_kw,bus.q_load_kvar,bus.v_min_pu,bus.v_max_pu]),
    branches:(scenario.branches || []).map((branch) => [branch.id,branch.from_bus,branch.to_bus,branch.r_ohm,branch.x_ohm,branch.s_max_mva]),
    renewables:(scenario.renewables || []).map((item) => [item.id,item.kind,item.bus]),
    electrolyzers:(scenario.electrolyzers || []).map((item) => [item.id,item.kind,item.bus]),
    storageBus:scenario.hydrogen?.storage_bus,
  });
}

function commitTopologyChange(mutator) {
  topologyHistory.push(deepClone(topologyDraft));
  if (topologyHistory.length > 30) topologyHistory.shift();
  mutator(topologyDraft);
  topologyDirty = true;
}

function topologyLocalErrors(draft) {
  const errors = [], ids = (draft.buses || []).map((bus) => Number(bus.id)), busSet = new Set(ids);
  if (ids.some((id) => !Number.isInteger(id))) errors.push("节点编号必须为整数");
  if (busSet.size !== ids.length) errors.push("节点编号不能重复");
  const edgeKeys = new Set(), branchIds = new Set(), incoming = new Map(ids.map((id) => [id, 0])), directed = new Map(ids.map((id) => [id, []]));
  for (const branch of draft.branches || []) {
    const from = Number(branch.from_bus), to = Number(branch.to_bus), branchId = String(branch.id || "");
    if (!branchId || branchIds.has(branchId)) errors.push(`支路编号 ${branchId || "（空）"} 无效或重复`);
    branchIds.add(branchId);
    if (!busSet.has(from) || !busSet.has(to)) errors.push(`支路 ${branchId} 连接了不存在的节点`);
    else { incoming.set(to, (incoming.get(to) || 0) + 1); directed.get(from).push(to); }
    if (from === to) errors.push(`支路 ${branchId} 形成自环`);
    const edgeKey = [from, to].sort((a, b) => a - b).join("-");
    if (edgeKeys.has(edgeKey)) errors.push(`Bus ${from} 与 Bus ${to} 之间存在反向或重复支路`);
    edgeKeys.add(edgeKey);
  }
  const slack = Number(draft.base?.slack_bus);
  if (!busSet.has(slack)) errors.push("Slack 节点不存在");
  else ids.forEach((id) => { const expected = id === slack ? 0 : 1; if ((incoming.get(id) || 0) !== expected) errors.push(`Bus ${id} 应有 ${expected} 条上级支路，当前为 ${incoming.get(id) || 0}`); });
  if (ids.length && (draft.branches || []).length !== ids.length - 1) errors.push(`辐射网应满足支路数 = 节点数 - 1（当前 ${draft.branches?.length || 0}/${ids.length - 1}）`);
  if (busSet.has(slack)) {
    const adjacency = new Map(ids.map((id) => [id, []]));
    (draft.branches || []).forEach((branch) => { const from=Number(branch.from_bus),to=Number(branch.to_bus); if(adjacency.has(from)&&adjacency.has(to)){adjacency.get(from).push(to);adjacency.get(to).push(from);} });
    const seen = new Set([slack]), queue = [slack];
    while (queue.length) for (const next of adjacency.get(queue.shift()) || []) if (!seen.has(next)) { seen.add(next); queue.push(next); }
    if (seen.size !== ids.length) errors.push(`网络不连通：${ids.length - seen.size} 个节点无法从 Slack 到达`);
    const directedSeen = new Set([slack]), directedQueue = [slack];
    while (directedQueue.length) for (const next of directed.get(directedQueue.shift()) || []) if (!directedSeen.has(next)) { directedSeen.add(next); directedQueue.push(next); }
    if (directedSeen.size !== ids.length) errors.push(`支路方向错误：${ids.length - directedSeen.size} 个节点不能沿 Slack 出线方向到达`);
  }
  topologyDevices(draft).forEach((device) => { if (!busSet.has(Number(device.bus))) errors.push(`${device.id} 接入了不存在的 Bus ${device.bus}`); });
  return [...new Set(errors)];
}

function rerootRadialBranches(draft, slackBus) {
  const ids = (draft.buses || []).map((bus) => Number(bus.id)), busSet = new Set(ids), root = Number(slackBus);
  if (!busSet.has(root)) throw new Error("目标 Slack 节点不存在");
  if ((draft.branches || []).length !== Math.max(0, ids.length - 1)) throw new Error("仅完整辐射网可以重定向 Slack；请先修复支路数量");
  const adjacency = new Map(ids.map((id) => [id, []]));
  (draft.branches || []).forEach((branch) => {
    const from = Number(branch.from_bus), to = Number(branch.to_bus);
    if (adjacency.has(from) && adjacency.has(to)) { adjacency.get(from).push({ next:to, branch }); adjacency.get(to).push({ next:from, branch }); }
  });
  const seen = new Set([root]), queue = [root];
  while (queue.length) {
    const from = queue.shift();
    for (const edge of adjacency.get(from) || []) {
      if (seen.has(edge.next)) continue;
      seen.add(edge.next); queue.push(edge.next);
      edge.branch.from_bus = from; edge.branch.to_bus = edge.next;
    }
  }
  if (seen.size !== ids.length) throw new Error("网络不连通，不能设置新的 Slack");
  draft.base.slack_bus = root;
}

function nextAssetId(draft, prefix, busId) {
  const used = new Set([...topologyDevices(draft).map((device) => device.id), ...(draft.branches || []).map((branch) => String(branch.id))]);
  let id = `${prefix}-${String(busId).padStart(2, "0")}`, suffix = 2;
  while (used.has(id)) id = `${prefix}-${String(busId).padStart(2, "0")}-${suffix++}`;
  return id;
}

function addTopologyDevice(kind, busId) {
  const conflict = occupiedDevice(topologyDraft, busId);
  if (conflict) throw new Error(`Bus ${busId} 已接入 ${conflict.id}；请先移动该设备或选择空闲节点`);
  const normalized = String(kind || "").toLowerCase();
  if (normalized === "storage") {
    const existing = topologyDevice(topologyDraft, "storage:hydrogen");
    if (!existing) throw new Error("当前模型要求储氢参数完整，不能仅在拓扑页创建空参数设备");
    commitTopologyChange((draft) => { draft.hydrogen.storage_bus = Number(busId); });
    topologySelection = { type:"device", ref:"storage:hydrogen" };
    return;
  }
  if (["wind", "pv"].includes(normalized)) {
    const template = (topologyDraft.renewables || []).find((item) => String(item.kind || "").toLowerCase() === normalized);
    if (!template) throw new Error(`当前场景没有${deviceKindLabel(normalized)}参数模板；请先导入完整工程参数`);
    const clone = deepClone(template), id = nextAssetId(topologyDraft, normalized === "wind" ? "WT" : "PV", busId);
    clone.id = id; clone.bus = Number(busId);
    commitTopologyChange((draft) => { draft.renewables.push(clone); });
    topologySelection = { type:"device", ref:`renewable:${id}` };
    return;
  }
  const template = (topologyDraft.electrolyzers || []).find((item) => String(item.kind || "").toLowerCase() === normalized);
  if (!template) throw new Error(`当前场景没有${deviceKindLabel(normalized)}参数模板；请先导入完整工程参数`);
  const clone = deepClone(template), prefix = normalized === "pem" ? "PEM" : "ALK", id = nextAssetId(topologyDraft, prefix, busId);
  clone.id = id; clone.bus = Number(busId);
  commitTopologyChange((draft) => { draft.electrolyzers.push(clone); });
  topologySelection = { type:"device", ref:`electrolyzer:${id}` };
}

function deleteTopologyDevice(ref) {
  const device = topologyDevice(topologyDraft, ref);
  if (!device) return;
  if (device.type === "storage") throw new Error("储氢/压缩机节点是当前氢系统模型的必填边界，只能移动，不能在拓扑页删除");
  commitTopologyChange((draft) => {
    if (device.type === "renewable") draft.renewables = draft.renewables.filter((item) => String(item.id) !== device.id);
    else draft.electrolyzers = draft.electrolyzers.filter((item) => String(item.id) !== device.id);
  });
  topologySelection = null;
}

function moveTopologyDevice(ref, busId) {
  const device = topologyDevice(topologyDraft, ref);
  if (!device || Number(device.bus) === Number(busId)) return false;
  const conflict = occupiedDevice(topologyDraft, busId, device.ref);
  if (conflict) throw new Error(`Bus ${busId} 已接入 ${conflict.id}；为保持一节点一设备，本次换接已取消`);
  commitTopologyChange((draft) => setTopologyDeviceBus(draft, device.ref, busId));
  topologySelection = { type:"device", ref:device.ref };
  return true;
}

function arrangeTopologyDevices() {
  const conflicts = deviceConflicts(topologyDraft);
  if (!conflicts.length) return 0;
  const ids = (topologyDraft.buses || []).map((bus) => Number(bus.id)).filter(Number.isInteger), slack = Number(topologyDraft.base?.slack_bus);
  const adjacency = new Map(ids.map((id) => [id, []]));
  (topologyDraft.branches || []).forEach((branch) => { const from=Number(branch.from_bus),to=Number(branch.to_bus); if(adjacency.has(from)&&adjacency.has(to)){adjacency.get(from).push(to);adjacency.get(to).push(from);} });
  const assignments = [], occupied = new Set(), records = topologyDevices(topologyDraft);
  for (const device of records) {
    if (!occupied.has(device.bus)) { occupied.add(device.bus); continue; }
    const distance = new Map([[device.bus, 0]]), queue = [device.bus];
    while (queue.length) { const node=queue.shift(); for(const next of adjacency.get(node)||[]) if(!distance.has(next)){distance.set(next,distance.get(node)+1);queue.push(next);} }
    const target = ids.filter((id) => id !== slack && !occupied.has(id)).sort((a,b)=>(distance.get(a)??1e6)-(distance.get(b)??1e6)||a-b)[0];
    if (target === undefined) throw new Error("没有足够的空闲节点完成一节点一设备整理");
    assignments.push({ ref:device.ref, bus:target }); occupied.add(target);
  }
  commitTopologyChange((draft) => assignments.forEach((assignment) => setTopologyDeviceBus(draft, assignment.ref, assignment.bus)));
  return assignments.length;
}

function topologyInspectorHtml(draft) {
  if (!topologySelection) return `<div class="topology-inspector-empty">${icon("bus")}<strong>直接选择拓扑元素</strong><span>点击节点或支路后在这里修改参数。添加节点时只需点击其上级节点，编号和支路会自动生成。</span></div>`;
  if (topologySelection.type === "device") {
    const device = topologyDevice(draft, topologySelection.ref);
    if (!device) return "";
    const options = (draft.buses || []).map((bus) => {
      const occupied = occupiedDevice(draft, bus.id, device.ref);
      return `<option value="${bus.id}" ${Number(bus.id)===Number(device.bus)?"selected":""} ${occupied?"disabled":""}>Bus ${bus.id}${occupied?` · ${escapeHtml(occupied.id)} 已占用`:""}</option>`;
    }).join("");
    const mandatory = device.type === "storage";
    return `<div class="topology-inspector-head"><span class="inspector-icon">${icon("settings")}</span><div><small>DEVICE</small><h3>${escapeHtml(device.id)}</h3></div><i>${escapeHtml(deviceKindLabel(device.kind))}</i></div>
      <div class="topology-device-summary"><span>接入规则</span><strong>单节点单设备</strong><small>拖放图标或使用下拉框换接；Shift + ←/→ 可用键盘移动。</small></div>
      <div class="topology-property-grid"><label class="full"><span>接入节点</span><select id="topologyDeviceBus">${options}</select></label></div>
      <div class="topology-inspector-actions"><button id="deleteTopologyDevice" class="button danger-soft" type="button" ${mandatory?"disabled":""}>删除设备</button></div>
      ${mandatory?'<p class="inspector-note">储氢/压缩机节点是当前氢系统模型的必填边界，可移动但不可删除。</p>':'<p class="inspector-note">删除仅修改当前草稿；点击“校验并应用”后才进入工作场景。</p>'}`;
  }
  if (topologySelection.type === "bus") {
    const bus = (draft.buses || []).find((x) => Number(x.id) === Number(topologySelection.id));
    if (!bus) return "";
    const isSlack = Number(draft.base?.slack_bus) === Number(bus.id);
    const attached = topologyDevices(draft).filter((device) => Number(device.bus) === Number(bus.id));
    return `<div class="topology-inspector-head"><span class="inspector-icon">${icon("bus")}</span><div><small>BUS</small><h3>节点 ${escapeHtml(bus.id)}</h3></div>${isSlack?'<i>SLACK</i>':''}</div>
      <div class="topology-property-grid">
        <label><span>有功负荷 kW</span><input data-topology-prop="p_load_kw" type="number" step="0.1" value="${escapeHtml(bus.p_load_kw)}"></label>
        <label><span>无功负荷 kvar</span><input data-topology-prop="q_load_kvar" type="number" step="0.1" value="${escapeHtml(bus.q_load_kvar)}"></label>
        <label><span>电压下限 p.u.</span><input data-topology-prop="v_min_pu" type="number" step="0.001" value="${escapeHtml(bus.v_min_pu)}"></label>
        <label><span>电压上限 p.u.</span><input data-topology-prop="v_max_pu" type="number" step="0.001" value="${escapeHtml(bus.v_max_pu)}"></label>
      </div>
      <div class="topology-inspector-actions"><button id="makeSlack" class="button quiet" type="button" ${isSlack?'disabled':''}>设为 Slack</button><button id="deleteTopologySelection" class="button danger-soft" type="button" ${isSlack||attached.length?'disabled':''}>删除节点</button></div>
      ${attached.length?`<p class="inspector-note">该节点接有 ${attached.map(x=>escapeHtml(x.id)).join("、")}，移动设备后才能删除。</p>`:""}`;
  }
  const branch = (draft.branches || []).find((x) => String(x.id) === String(topologySelection.id));
  if (!branch) return "";
  const options = (draft.buses || []).map((b)=>`<option value="${b.id}" ${Number(b.id)===Number(branch.from_bus)?'selected':''}>Bus ${b.id}</option>`).join("");
  const optionsTo = (draft.buses || []).map((b)=>`<option value="${b.id}" ${Number(b.id)===Number(branch.to_bus)?'selected':''}>Bus ${b.id}</option>`).join("");
  return `<div class="topology-inspector-head"><span class="inspector-icon">${icon("branch")}</span><div><small>BRANCH</small><h3>${escapeHtml(branch.id)}</h3></div></div>
    <div class="topology-property-grid">
      <label><span>起点</span><select data-topology-prop="from_bus">${options}</select></label>
      <label><span>终点</span><select data-topology-prop="to_bus">${optionsTo}</select></label>
      <label><span>R Ω</span><input data-topology-prop="r_ohm" type="number" step="0.0001" value="${escapeHtml(branch.r_ohm)}"></label>
      <label><span>X Ω</span><input data-topology-prop="x_ohm" type="number" step="0.0001" value="${escapeHtml(branch.x_ohm)}"></label>
      <label class="full"><span>容量 MVA</span><input data-topology-prop="s_max_mva" type="number" step="0.01" value="${escapeHtml(branch.s_max_mva)}"></label>
    </div><div class="topology-inspector-actions"><button id="deleteTopologySelection" class="button danger-soft" type="button">删除支路</button></div>`;
}

function topologyPanel(state) {
  const s = state.scenario;
  if (!s) return '<div class="empty-panel"><p>请先载入场景</p></div>';
  const draft = ensureTopologyDraft(s);
  const conflicts = deviceConflicts(draft);
  const selectedBus = topologySelection?.type === "bus" ? Number(topologySelection.id) : null;
  const resultMatches = Boolean(state.result && state.resultScenario && topologySignature(state.resultScenario) === topologySignature(draft) && !topologyDirty);
  const resultStatus = topologyDirty || state.result && !resultMatches ? "结果已失效 · 应用后需重新计算" : resultMatches ? "叠加最近 AC 结果" : "运行量 N/A";
  return `<section class="topology-direct-editor">
    <div class="editor-lead topology-editor-head"><div><span class="section-number">NETWORK EDITOR</span><h2>可编辑工程拓扑</h2><p>节点、支路与设备共用一张画布；拖动设备到空闲节点即可换接。</p></div><div class="topology-toolbar">
      <button class="topology-tool ${topologyEditMode==='inspect'?'active':''}" data-topology-mode="inspect" type="button">${icon("bus")}选择</button>
      <button class="topology-tool ${topologyEditMode==='add'?'active':''}" data-topology-mode="add" type="button">＋ 添加节点</button>
      <button class="topology-tool ${topologyEditMode==='connect'?'active':''}" data-topology-mode="connect" type="button">${icon("branch")}连接节点</button>
      <button id="undoTopologyDraft" class="button quiet" type="button" ${topologyHistory.length?"":"disabled"}>撤销</button>
      <button id="resetTopologyDraft" class="button quiet" type="button" ${topologyDirty?"":"disabled"}>放弃修改</button>
      <button id="applyTopology" class="button primary" type="button">校验并应用</button>
    </div></div>
    <div class="topology-direct-grid">
      <article class="topology-canvas-panel"><div class="topology-canvas-status"><span id="topologyCounts">${draft.buses?.length || 0} 节点 · ${draft.branches?.length || 0} 支路 · ${topologyDevices(draft).length} 设备</span><strong id="topologyModeHint">${topologyEditMode==='add'?'点击一个上级节点自动添加子节点':topologyEditMode==='connect'?(topologyConnectFrom?`已选择 Bus ${topologyConnectFrom}，再点击目标节点`:'依次点击起点和终点'):'选择元素或拖动设备'}</strong></div>
        <div class="topology-device-toolbar"><label><span>接入设备</span><select id="topologyDeviceKind"><option value="wind">风机</option><option value="pv">光伏</option><option value="alk">ALK</option><option value="pem">PEM</option><option value="storage">储氢系统（移动）</option></select></label><button id="addTopologyDevice" class="button" type="button" ${selectedBus===null?"disabled":""}>接入到 ${selectedBus===null?"所选节点":`Bus ${selectedBus}`}</button><button id="arrangeTopologyDevices" class="button quiet" type="button" ${conflicts.length?"":"disabled"}>整理接入${conflicts.length?`（${conflicts.length}）`:""}</button><span id="topologyDataStatus">${resultStatus}</span><a class="text-button topology-result-link" href="#/topology">查看潮流结果</a></div>
        <div id="topologyEditorPreview" class="topology-frame topology-editor-preview direct-edit"></div>
        <div class="topology-editor-legend" aria-label="拓扑状态图例"><span><i class="voltage-normal"></i>电压正常</span><span><i class="voltage-warning"></i>距有效限值 ≤ 0.006 p.u.</span><span><i class="voltage-danger"></i>AC 校核越限（含容差）</span><span><b class="line-loading"></b>支路线宽 = 负载率</span><span>箭头 = AC 有功潮流方向</span></div>
      </article>
      <aside id="topologyInspector" class="topology-inspector">${topologyInspectorHtml(draft)}</aside>
    </div>
  </section>`;
}

function renderDirectTopology(root) {
  if (!topologyDraft) return;
  const preview = root.querySelector("#topologyEditorPreview");
  const inspector = root.querySelector("#topologyInspector");
  if (!preview || !inspector) return;
  const currentState = store.get();
  const resultMatches = Boolean(currentState.result && currentState.resultScenario && topologySignature(currentState.resultScenario) === topologySignature(topologyDraft) && !topologyDirty);
  const resultOverlay = resultMatches ? currentState.result : null;
  mountTopology(preview, topologyDraft, resultOverlay, currentState.topologyHour || 0, {
    editor: true,
    selectedBus: topologySelection?.type === "bus" ? topologySelection.id : null,
    selectedLine: topologySelection?.type === "branch" ? topologySelection.id : null,
    selectedDevice: topologySelection?.type === "device" ? topologySelection.ref : null,
    onBusClick: (busId) => {
      if (topologyEditMode === "add") {
        const id = nextBusId(topologyDraft);
        commitTopologyChange((draft) => { draft.buses.push({id,p_load_kw:0,q_load_kvar:0,v_min_pu:0.95,v_max_pu:1.05}); draft.branches.push({id:nextBranchId(draft),from_bus:busId,to_bus:id,r_ohm:0.1,x_ohm:0.1,s_max_mva:5}); });
        topologySelection = {type:"bus",id}; topologyEditMode = "inspect";
      } else if (topologyEditMode === "connect") {
        if (topologyConnectFrom === null) topologyConnectFrom = busId;
        else if (Number(topologyConnectFrom) !== Number(busId)) {
          const exists = (topologyDraft.branches||[]).some((b)=>[Number(b.from_bus),Number(b.to_bus)].sort((a,c)=>a-c).join("-")===[Number(topologyConnectFrom),Number(busId)].sort((a,c)=>a-c).join("-"));
          if (!exists) commitTopologyChange((draft) => draft.branches.push({id:nextBranchId(draft),from_bus:topologyConnectFrom,to_bus:busId,r_ohm:0.1,x_ohm:0.1,s_max_mva:5}));
          else toast("这两个节点之间已存在支路", "warning");
          topologyConnectFrom = null; topologyEditMode = "inspect";
        }
      } else topologySelection = {type:"bus",id:busId};
      renderDirectTopology(root); bindTopologyInspector(root);
    },
    onLineClick: (lineId) => { topologySelection = {type:"branch",id:lineId}; topologyEditMode = "inspect"; renderDirectTopology(root); bindTopologyInspector(root); },
    onDeviceClick: (ref) => { topologySelection = {type:"device",ref:normalizeDeviceRef(ref)}; topologyEditMode = "inspect"; renderDirectTopology(root); bindTopologyInspector(root); },
    onDeviceMove: (ref, busId) => { try { if(moveTopologyDevice(ref,busId)) toast(`${topologyDevice(topologyDraft,ref)?.id || "设备"} 已换接至 Bus ${busId}`,"success"); } catch(error){ toast(error.message,"error"); } renderDirectTopology(root); bindTopologyInspector(root); },
    onDeviceDelete: (ref) => { try { deleteTopologyDevice(ref); toast("设备已从草稿删除","success"); } catch(error){ toast(error.message,"error"); } renderDirectTopology(root); bindTopologyInspector(root); },
  });
  inspector.innerHTML = topologyInspectorHtml(topologyDraft);
  const hint=root.querySelector("#topologyModeHint"); if(hint) hint.textContent=topologyEditMode==='add'?'点击一个上级节点自动添加子节点':topologyEditMode==='connect'?(topologyConnectFrom?`已选择 Bus ${topologyConnectFrom}，再点击目标节点`:'依次点击起点和终点'):'选择元素或拖动设备';
  const counts=root.querySelector("#topologyCounts"); if(counts) counts.textContent=`${topologyDraft.buses?.length||0} 节点 · ${topologyDraft.branches?.length||0} 支路 · ${topologyDevices(topologyDraft).length} 设备`;
  const status=root.querySelector("#topologyDataStatus"); if(status) status.textContent=topologyDirty||currentState.result&&!resultMatches?"结果已失效 · 应用后需重新计算":resultOverlay?"叠加最近 AC 结果":"运行量 N/A";
  const add=root.querySelector("#addTopologyDevice"); const selectedBus=topologySelection?.type==="bus"?Number(topologySelection.id):null; if(add){add.disabled=selectedBus===null;add.textContent=`接入到 ${selectedBus===null?"所选节点":`Bus ${selectedBus}`}`;}
  const arrange=root.querySelector("#arrangeTopologyDevices"); const conflicts=deviceConflicts(topologyDraft); if(arrange){arrange.disabled=!conflicts.length;arrange.textContent=`整理接入${conflicts.length?`（${conflicts.length}）`:""}`;}
  const undo=root.querySelector("#undoTopologyDraft"); if(undo) undo.disabled=!topologyHistory.length;
  const reset=root.querySelector("#resetTopologyDraft"); if(reset) reset.disabled=!topologyDirty;
}

function bindTopologyInspector(root) {
  const inspector=root.querySelector("#topologyInspector"); if(!inspector||!topologySelection) return;
  if(topologySelection.type==='device'){
    inspector.querySelector("#topologyDeviceBus")?.addEventListener("change",(event)=>{try{moveTopologyDevice(topologySelection.ref,Number(event.target.value));toast("设备接入节点已更新","success");}catch(error){toast(error.message,"error");}renderDirectTopology(root);bindTopologyInspector(root);});
    inspector.querySelector("#deleteTopologyDevice")?.addEventListener("click",()=>{try{deleteTopologyDevice(topologySelection.ref);toast("设备已从草稿删除","success");}catch(error){toast(error.message,"error");}renderDirectTopology(root);bindTopologyInspector(root);});
    return;
  }
  inspector.querySelectorAll("[data-topology-prop]").forEach((field)=>field.addEventListener("change",()=>{
    const collection=topologySelection.type==='bus'?topologyDraft.buses:topologyDraft.branches;
    const item=collection.find((x)=>String(x.id)===String(topologySelection.id)); if(!item)return;
    const key=field.dataset.topologyProp; const value=["from_bus","to_bus"].includes(key)?Number(field.value):Number(field.value);
    if(Number.isFinite(value)) {
      const candidate=deepClone(topologyDraft); const candidateCollection=topologySelection.type==='bus'?candidate.buses:candidate.branches; const candidateItem=candidateCollection.find((x)=>String(x.id)===String(topologySelection.id)); candidateItem[key]=value;
      const errors=topologyLocalErrors(candidate); if(errors.length){toast(errors[0],"error");renderDirectTopology(root);bindTopologyInspector(root);return;}
      commitTopologyChange((draft)=>{const target=(topologySelection.type==='bus'?draft.buses:draft.branches).find((x)=>String(x.id)===String(topologySelection.id));target[key]=value;});
    }
    renderDirectTopology(root); bindTopologyInspector(root);
  }));
  inspector.querySelector("#makeSlack")?.addEventListener("click",()=>{try{const target=Number(topologySelection.id);const candidate=deepClone(topologyDraft);rerootRadialBranches(candidate,target);const errors=topologyLocalErrors(candidate);if(errors.length)throw new Error(errors[0]);commitTopologyChange((draft)=>rerootRadialBranches(draft,target));toast(`已将 Bus ${target} 设为 Slack，并按新根重定向支路`,"success");}catch(error){toast(error.message,"error");}renderDirectTopology(root);bindTopologyInspector(root);});
  inspector.querySelector("#deleteTopologySelection")?.addEventListener("click",()=>{
    commitTopologyChange((draft)=>{if(topologySelection.type==='branch') draft.branches=draft.branches.filter((x)=>String(x.id)!==String(topologySelection.id)); else {const id=Number(topologySelection.id); if(id===Number(draft.base.slack_bus))return; draft.buses=draft.buses.filter((x)=>Number(x.id)!==id); draft.branches=draft.branches.filter((x)=>Number(x.from_bus)!==id&&Number(x.to_bus)!==id);}});
    topologySelection=null;renderDirectTopology(root);
  });
}

function inputField(label, path, value, step = "any") {
  return `<label class="compact-field"><span>${escapeHtml(label)}</span><input data-scenario-path="${escapeHtml(path)}" type="number" step="${step}" value="${escapeHtml(value)}"></label>`;
}
function devicesPanel(state) {
  const s = state.scenario;
  if (!s) return '<div class="empty-panel"><p>请先载入场景</p></div>';
  const renewables = (s.renewables || []).map((item, i) => `<article class="device-card visual-device-card"><div class="equipment-card-title">${assetSvg(String(item.kind).toLowerCase() === "wind" ? "wind_single_teal" : "solar_array_blue")}<div><span>${escapeHtml(item.kind.toUpperCase())}</span><h3>${escapeHtml(item.id)}</h3></div></div><canvas id="deviceRenewable${i}" class="device-mini-chart" aria-label="${escapeHtml(item.id)} 可用功率曲线"></canvas><div class="device-field-grid">${inputField("接入节点",`renewables.${i}.bus`,item.bus,"1")}${inputField("额定容量 kW",`renewables.${i}.rated_kw`,item.rated_kw,"0.1")}${inputField("运维成本 元/kWh",`renewables.${i}.om_yuan_per_kwh`,item.om_yuan_per_kwh,"0.001")}</div></article>`).join("");
  const electrolyzers = (s.electrolyzers || []).map((item, i) => `<article class="device-card visual-device-card"><div class="equipment-card-title">${assetSvg(String(item.kind).toLowerCase() === "pem" ? "electrolyzer_pem_blue" : "electrolyzer_alkaline_teal")}<div><span>${escapeHtml(item.kind)}</span><h3>${escapeHtml(item.id)}</h3></div></div><canvas id="deviceEly${i}" class="device-mini-chart" aria-label="${escapeHtml(item.id)} 功率产氢曲线"></canvas><div class="device-field-grid">${inputField("接入节点",`electrolyzers.${i}.bus`,item.bus,"1")}${inputField("上爬坡 kW/h",`electrolyzers.${i}.ramp_up_kw_per_h`,item.ramp_up_kw_per_h,"0.1")}${inputField("下爬坡 kW/h",`electrolyzers.${i}.ramp_down_kw_per_h`,item.ramp_down_kw_per_h,"0.1")}${inputField("最小开机时段",`electrolyzers.${i}.min_up_periods`,item.min_up_periods,"1")}${inputField("最小停机时段",`electrolyzers.${i}.min_down_periods`,item.min_down_periods,"1")}${inputField("启动成本 元",`electrolyzers.${i}.startup_cost_yuan`,item.startup_cost_yuan,"0.1")}</div><details class="device-curve-data"><summary>PWL 断点</summary><label class="compact-field full"><textarea data-scenario-path="electrolyzers.${i}.breakpoints" data-json-value="true">${escapeHtml(JSON.stringify(item.breakpoints || [], null, 2))}</textarea></label></details></article>`).join("");
  const h = s.hydrogen || {};
  return `<section class="editor-workspace"><div class="editor-lead"><div><span class="section-number">DEVICE PARAMETERS</span><h2>设备参数</h2></div><button id="applyDevices" class="button primary" type="button">应用参数</button></div><div id="deviceForm" class="device-card-grid">${renewables}${electrolyzers}<article class="device-card"><div><span>H2 STORAGE</span><h3>储氢系统</h3></div><div class="device-field-grid">${inputField("接入节点","hydrogen.storage_bus",h.storage_bus,"1")}${inputField("初始库存 kg","hydrogen.storage_initial_kg",h.storage_initial_kg,"0.1")}${inputField("最小库存 kg","hydrogen.storage_min_kg",h.storage_min_kg,"0.1")}${inputField("最大库存 kg","hydrogen.storage_max_kg",h.storage_max_kg,"0.1")}${inputField("最大充氢 kg/h","hydrogen.charge_max_kgph",h.charge_max_kgph,"0.1")}${inputField("最大放氢 kg/h","hydrogen.discharge_max_kgph",h.discharge_max_kgph,"0.1")}</div><canvas id="deviceStorageChart" class="device-mini-chart storage-chart" aria-label="储氢库存位置"></canvas></article></div></section>`;
}

function previewHtml(payload) {
  if (!payload) return '<div class="import-empty"><strong>等待文件</strong><p>支持完整场景 JSON 和时序 CSV</p></div>';
  const validation = payload.validation || {};
  const valid = payload.valid ?? !(validation.errors?.length);
  return `<div class="import-result ${valid ? "valid" : "invalid"}"><strong>${valid ? "数据校验通过" : "数据校验失败"}</strong><p>${valid ? "可以载入当前工作区继续编辑" : escapeHtml(validation.errors?.[0]?.message || "请检查文件内容")}</p>${valid ? '<button id="adoptImport" type="button" class="button primary">载入工作区</button>' : ""}</div>`;
}
function importPanel() {
  return `<section class="import-workspace"><div class="editor-lead"><div><span class="section-number">DATA INGESTION</span><h2>导入与导出</h2></div><button id="downloadCsvTemplate" class="button" type="button">下载 CSV 模板</button></div><div class="import-grid"><label id="importDrop" class="import-zone" for="scenarioFile"><input class="sr-only" id="scenarioFile" type="file" accept=".json,.csv,application/json,text/csv"><span>JSON  CSV</span><strong>拖入文件或点击选择</strong><small>time load_multiplier wind_kw pv_kw buy_price sell_price h2_demand</small></label><article id="importPreview" class="import-preview">${previewHtml(importPayload)}</article></div></section>`;
}

function panel(state) {
  if (activeTab === "timeseries") return timeseriesPanel(state);
  if (activeTab === "topology") return topologyPanel(state);
  if (activeTab === "devices") return devicesPanel(state);
  if (activeTab === "import") return importPanel();
  return libraryPanel(state);
}

function setPath(target, path, value) {
  const parts = path.split("."); let cursor = target;
  parts.slice(0, -1).forEach((part) => { cursor = cursor[Number.isInteger(Number(part)) && String(Number(part)) === part ? Number(part) : part]; });
  cursor[parts.at(-1)] = value;
}

async function refreshLibrary() {
  try { const payload = await api.listScenarios(); store.set({ scenarios: payload.scenarios || [] }, "scenario-library"); }
  catch (error) { if (!(error instanceof ApiError && error.status === 404)) announceError(`场景库读取失败 ${error.message}`); }
}
async function loadScenario(id) {
  try {
    const payload = await api.getScenario(id), record = payload.scenario || payload, scenario = recordScenario(record);
    if (!scenario) throw new Error("场景 API 未返回完整 scenario");
    const validation = await api.validateScenario(scenario);
    store.set({ scenario, scenarioMeta: recordMeta(record), validation, result: null, resultScenario: null, resultOrigin: null, forecastResult: null, dayAheadPlan: null, multiscaleResult: null, realtimeResult: null }, "scenario-loaded");
    toast(`已载入 ${recordMeta(record).name}`, "success");
  } catch (error) { announceError(`载入场景失败 ${error.message}`); }
}
async function deleteScenario(id) {
  if (!window.confirm("确认删除该场景记录")) return;
  try { await api.deleteScenario(id); await refreshLibrary(); toast("场景已删除", "success"); }
  catch (error) { announceError(`删除失败 ${error.message}`); }
}
function saveScenarioDialog(state) {
  const suggested = `${state.scenarioMeta?.name || state.scenario?.name || "场景"} 自定义副本`;
  const dialog = openDialog({ title: "保存场景", eyebrow: "SCENARIO LIBRARY", body: `<div class="form-grid"><div class="form-field full"><label>名称</label><input id="saveName" value="${escapeHtml(suggested)}"></div><div class="form-field"><label>类型</label><input id="saveCategory" value="用户场景"></div><div class="form-field"><label>来源</label><input id="saveSource" value="平台自定义"></div><div class="form-field full"><label>描述</label><textarea id="saveDescription"></textarea></div></div>`, actions: '<button class="button" value="cancel">取消</button><button id="confirmSaveScenario" class="button primary" type="button">保存</button>' });
  dialog.querySelector("#confirmSaveScenario").addEventListener("click", async () => {
    try { await api.createScenario({ name: dialog.querySelector("#saveName").value.trim(), category: dialog.querySelector("#saveCategory").value.trim(), description: dialog.querySelector("#saveDescription").value.trim(), source_label: dialog.querySelector("#saveSource").value.trim(), scenario: store.get().scenario }); closeDialog(); await refreshLibrary(); toast("场景已保存", "success"); }
    catch (error) { announceError(`保存失败 ${error.message}`); }
  });
}

function distributeRenewableTotal(candidate, kind, totals) {
  const assets = (candidate.renewables || []).filter((item) => item.kind === kind);
  const rated = assets.reduce((sum, item) => sum + Math.max(0, Number(item.rated_kw || 0)), 0);
  assets.forEach((asset, idx) => { const weight = rated > 0 ? Math.max(0, Number(asset.rated_kw || 0)) / rated : 1 / Math.max(1, assets.length); asset.available_kw = totals.map((value) => value * weight); });
}
async function applyTimeSeries(root) {
  const candidate = deepClone(store.get().scenario); const periods = scenarioLabels(candidate).length;
  const read = (key) => Array.from({ length: periods }, (_, i) => Number(root.querySelector(`[data-ts="${key}"][data-i="${i}"]`)?.value));
  try {
    const load = read("load"), wind = read("wind"), pv = read("pv"), buy = read("buy"), sell = read("sell"), h2 = read("h2");
    if ([...load, ...wind, ...pv, ...buy, ...sell, ...h2].some((v) => !Number.isFinite(v))) throw new Error("时序表存在非数值输入");
    candidate.load_multiplier = load; candidate.grid.buy_price_yuan_per_kwh = buy; candidate.grid.sell_price_yuan_per_kwh = sell; candidate.hydrogen.demand_kgph = h2;
    distributeRenewableTotal(candidate, "wind", wind); distributeRenewableTotal(candidate, "pv", pv);
    const validation = await api.validateScenario(candidate);
    if (validation?.valid === false || validation?.errors?.length) throw new Error(validation?.errors?.[0]?.message || "时序工程校验未通过");
    store.set({ scenario: candidate, validation, result: null, resultScenario: null, resultOrigin: null, forecastResult: null, dayAheadPlan: null, multiscaleResult: null, realtimeResult: null }, "timeseries-applied"); toast("时序数据已应用", "success");
  } catch (error) { announceError(`时序数据未应用 ${error.message}`); }
}

async function applyTopology(root) {
  try {
    if (!topologyDraft) throw new Error("没有可应用的拓扑修改");
    const candidate = deepClone(topologyDraft);
    const localErrors = topologyLocalErrors(candidate);
    if (localErrors.length) throw new Error(localErrors[0]);
    const validation = await api.validateScenario(candidate);
    if (validation?.valid === false || validation?.errors?.length) throw new Error(validation?.errors?.[0]?.message || "拓扑工程校验未通过");
    const currentState = store.get();
    const priorMeta = currentState.scenarioMeta || {};
    const sourceName = priorMeta.name || currentState.scenario?.name || "当前场景";
    const customName = priorMeta.category === "自定义拓扑" ? sourceName : `${sourceName} · 自定义拓扑`;
    candidate.name = customName;
    const scenarioMeta = {
      id: null,
      name: customName,
      category: "自定义拓扑",
      source_label: priorMeta.category === "自定义拓扑" ? (priorMeta.source_label || `源自 ${sourceName}`) : `源自 ${sourceName}`,
      is_builtin: false,
    };
    topologyDraftSource = candidate;
    topologyDraft = candidate;
    topologyHistory = [];
    topologyDirty = false;
    store.set({ scenario: candidate, scenarioMeta, validation, result: null, resultScenario: null, resultOrigin: null, forecastResult: null, dayAheadPlan: null, multiscaleResult: null, realtimeResult: null }, "topology-applied");
    toast("拓扑已校验并应用", "success");
  } catch (error) { announceError(`拓扑未应用 ${error.message}`); }
}

async function handleImportFile(file, root) {
  if (!file) return; importSourceName = file.name; root.querySelector("#importPreview").innerHTML = '<div class="page-loading"><span class="loader"></span><p>正在解析文件</p></div>';
  try { importPayload = await api.importFile(file); root.querySelector("#importPreview").innerHTML = previewHtml(importPayload); bindAdoptImport(root); }
  catch (error) { importPayload = null; root.querySelector("#importPreview").innerHTML = `<div class="import-result invalid"><strong>导入失败</strong><p>${escapeHtml(error.message)}</p></div>`; }
}
function bindAdoptImport(root) { root.querySelector("#adoptImport")?.addEventListener("click", () => { const scenario = recordScenario(importPayload); if (!scenario) return; store.set({ scenario, scenarioMeta: { id:null,name:importPayload.name||importSourceName,category:"导入场景",source_label:importSourceName }, validation:importPayload.validation||{valid:true}, result:null,resultScenario:null,resultOrigin:null, forecastResult:null,dayAheadPlan:null,multiscaleResult:null,realtimeResult:null }, "scenario-imported"); activeTab="library"; store.set({},"scenario-tab"); toast("已载入导入场景", "success"); }); }
function exportScenarioCsv(scenario) {
  const labels = scenarioLabels(scenario), wind = aggregateKind(scenario,"wind"), pv = aggregateKind(scenario,"pv");
  return ["time,load_multiplier,wind_kw,pv_kw,buy_price,sell_price,h2_demand", ...labels.map((time,i)=>[time,scenario.load_multiplier?.[i]??"",wind[i],pv[i],scenario.grid?.buy_price_yuan_per_kwh?.[i]??"",scenario.grid?.sell_price_yuan_per_kwh?.[i]??"",scenario.hydrogen?.demand_kgph?.[i]??""].join(","))].join("\n");
}

function renderVisuals(root, state) {
  if (!state.scenario) return;
  const scenario = state.scenario;
  const labels = scenarioLabels(scenario), load = loadProfile(scenario), wind = aggregateKind(scenario,"wind"), pv = aggregateKind(scenario,"pv");
  const datasets = [{label:"负荷",values:load,color:"#0b4f5c",width:2.2,unit:"kW"},{label:"风电",values:wind,color:"#2f8f68",width:2,unit:"kW"},{label:"光伏",values:pv,color:"#c89545",width:2,unit:"kW"}];
  requestAnimationFrame(() => {
    drawLineChart(root.querySelector("#scenarioProfileChart"), labels, datasets, {includeZero:true,axisDigits:0});
    drawTimeSeriesEditorVisuals(root, scenario);
    const windEnergy = wind.reduce((t,v)=>t+(finiteNumber(v)??0),0) * scenarioStepHours(scenario);
    const pvEnergy = pv.reduce((t,v)=>t+(finiteNumber(v)??0),0) * scenarioStepHours(scenario);
    drawDonutChart(root.querySelector("#scenarioMixChart"), [{label:"风电",value:windEnergy,color:"#2f8f68",unit:"kWh"},{label:"光伏",value:pvEnergy,color:"#c89545",unit:"kWh"}], {centerValue:windEnergy+pvEnergy,centerDigits:0,centerLabel:"24h kWh"});
    const mixLegend = root.querySelector("#scenarioMixLegend");
    if (mixLegend) mixLegend.innerHTML = `<span><i style="--legend:#2f8f68"></i>风电 <b>${formatNumber(windEnergy,0)}</b></span><span><i style="--legend:#c89545"></i>光伏 <b>${formatNumber(pvEnergy,0)}</b></span>`;
    const totalLoad = (scenario.buses || []).reduce((t,b)=>t+(finiteNumber(b.p_load_kw)??0),0);
    const capacityLabels = ["风电","光伏","电解槽","基础负荷"];
    const capacityValues = [renewableCapacity(scenario,"wind"),renewableCapacity(scenario,"pv"),electrolyzerCapacity(scenario),totalLoad];
    drawBarChart(root.querySelector("#scenarioCapacityChart"), capacityLabels, [{label:"容量",values:capacityValues,color:"#218394",unit:"kW"}], {includeZero:true,axisDigits:0});
    (scenario.renewables || []).forEach((item,i)=>drawLineChart(root.querySelector(`#deviceRenewable${i}`),labels,[{label:"可利用功率",values:item.available_kw||[],color:String(item.kind||"").toLowerCase()==="pv"?"#c89545":"#2f8f68",width:2,unit:"kW"}],{includeZero:true,axisDigits:0}));
    (scenario.electrolyzers || []).forEach((item,i)=>{const points=item.breakpoints||[];drawLineChart(root.querySelector(`#deviceEly${i}`),points.map((point)=>formatNumber(point.p_kw,0)),[{label:"产氢速率",values:points.map((point)=>point.h2_kgph),color:String(item.kind||"").toUpperCase()==="PEM"?"#685e9f":"#218394",width:2.2,unit:"kg/h"}],{includeZero:true,axisDigits:1});});
    const h=scenario.hydrogen||{},min=finiteNumber(h.storage_min_kg)??0,max=finiteNumber(h.storage_max_kg)??0,initial=finiteNumber(h.storage_initial_kg)??0;
    drawDonutChart(root.querySelector("#deviceStorageChart"),[{label:"已占用",value:Math.max(0,initial-min),color:"#685e9f",unit:"kg"},{label:"可用空间",value:Math.max(0,max-initial),color:"#dfe3df",unit:"kg"}],{centerValue:initial,centerDigits:1,centerLabel:"初始库存 kg"});
    mountTopology(root.querySelector("#scenarioTopologyPreview"), scenario, null, 0, {mini:false});
  });
}

function bind(root, state) {
  root.querySelectorAll("[data-scenario-tab]").forEach((button)=>button.addEventListener("click",()=>{activeTab=button.dataset.scenarioTab;store.set({},"scenario-tab");}));
  root.querySelectorAll("[data-jump-tab]").forEach((button)=>button.addEventListener("click",()=>{activeTab=button.dataset.jumpTab;store.set({},"scenario-tab");}));
  root.querySelectorAll("[data-load-scenario]").forEach((button)=>button.addEventListener("click",()=>loadScenario(button.dataset.loadScenario)));
  root.querySelectorAll("[data-delete-scenario]").forEach((button)=>button.addEventListener("click",()=>deleteScenario(button.dataset.deleteScenario)));
  root.querySelector("#refreshScenarios")?.addEventListener("click",refreshLibrary);
  root.querySelector("#saveScenario")?.addEventListener("click",()=>saveScenarioDialog(store.get()));
  root.querySelector("#exportScenarioJson")?.addEventListener("click",()=>downloadBlob(JSON.stringify(state.scenario,null,2),"scenario.json","application/json;charset=utf-8"));
  root.querySelector("#exportScenarioCsv")?.addEventListener("click",()=>downloadBlob(`\ufeff${exportScenarioCsv(state.scenario)}`,"scenario-timeseries.csv","text/csv;charset=utf-8"));
  root.querySelector("#applyTimeSeries")?.addEventListener("click",()=>applyTimeSeries(root));
  root.querySelectorAll('[data-ts]').forEach((field) => field.addEventListener("input", () => drawTimeSeriesEditorVisuals(root, store.get().scenario)));
  root.querySelector("#applyTopology")?.addEventListener("click",()=>applyTopology(root));
  root.querySelectorAll("[data-topology-mode]").forEach((button)=>button.addEventListener("click",()=>{topologyEditMode=button.dataset.topologyMode;topologyConnectFrom=null;root.querySelectorAll("[data-topology-mode]").forEach((x)=>x.classList.toggle("active",x===button));renderDirectTopology(root);bindTopologyInspector(root);}));
  root.querySelector("#undoTopologyDraft")?.addEventListener("click",()=>{if(!topologyHistory.length)return;topologyDraft=topologyHistory.pop();topologySelection=null;topologyEditMode="inspect";topologyConnectFrom=null;topologyDirty=topologyHistory.length>0||topologySignature(topologyDraft)!==topologySignature(store.get().scenario);renderDirectTopology(root);bindTopologyInspector(root);});
  root.querySelector("#resetTopologyDraft")?.addEventListener("click",()=>{topologyDraft=deepClone(store.get().scenario);topologyDraftSource=store.get().scenario;topologySelection=null;topologyEditMode="inspect";topologyConnectFrom=null;topologyHistory=[];topologyDirty=false;renderDirectTopology(root);bindTopologyInspector(root);});
  root.querySelector("#addTopologyDevice")?.addEventListener("click",()=>{const busId=topologySelection?.type==="bus"?Number(topologySelection.id):null;if(busId===null)return;try{const kind=root.querySelector("#topologyDeviceKind")?.value;addTopologyDevice(kind,busId);toast(`${deviceKindLabel(kind)}已接入 Bus ${busId}；参数继承当前场景同类工程模板`,"success");}catch(error){toast(error.message,"error");}renderDirectTopology(root);bindTopologyInspector(root);});
  root.querySelector("#arrangeTopologyDevices")?.addEventListener("click",()=>{try{const count=arrangeTopologyDevices();toast(count?`已将 ${count} 台设备换接至最近空闲节点`:"当前已满足一节点一设备","success");}catch(error){toast(error.message,"error");}renderDirectTopology(root);bindTopologyInspector(root);});
  if (!root.dataset.scenarioRemoveBound) {
    root.addEventListener("click", (event) => { const button = event.target.closest("[data-remove-row]"); if (button) button.closest("tr")?.remove(); });
    root.dataset.scenarioRemoveBound = "true";
  }
  root.querySelector("#applyDevices")?.addEventListener("click",async()=>{const candidate=deepClone(store.get().scenario);try{root.querySelectorAll("#deviceForm [data-scenario-path]").forEach((field)=>{const value=field.dataset.jsonValue==="true"?JSON.parse(field.value):Number(field.value);if(field.dataset.jsonValue!=="true"&&!Number.isFinite(value))throw new Error("设备参数存在非数值输入");setPath(candidate,field.dataset.scenarioPath,value);});const validation=await api.validateScenario(candidate);if(validation?.valid===false||validation?.errors?.length)throw new Error(validation?.errors?.[0]?.message||"设备工程校验未通过");store.set({scenario:candidate,validation,result:null,resultScenario:null,resultOrigin:null,forecastResult:null,dayAheadPlan:null,multiscaleResult:null,realtimeResult:null},"devices-applied");toast("设备参数已应用","success");}catch(error){announceError(`设备参数未应用 ${error.message}`);}});
  const fileInput=root.querySelector("#scenarioFile");fileInput?.addEventListener("change",()=>handleImportFile(fileInput.files?.[0],root));const drop=root.querySelector("#importDrop");drop?.addEventListener("dragover",e=>{e.preventDefault();drop.classList.add("dragging")});drop?.addEventListener("dragleave",()=>drop.classList.remove("dragging"));drop?.addEventListener("drop",e=>{e.preventDefault();drop.classList.remove("dragging");handleImportFile(e.dataTransfer?.files?.[0],root)});root.querySelector("#downloadCsvTemplate")?.addEventListener("click",()=>downloadBlob("\ufefftime,load_multiplier,wind_kw,pv_kw,buy_price,sell_price,h2_demand\n","scenario-template.csv","text/csv;charset=utf-8"));bindAdoptImport(root);
}

export function renderScenarios(root, state) {
  root.innerHTML = `<header class="page-header scenario-page-head"><div class="page-header-copy"><p class="eyebrow">SCENARIO STUDIO</p><h2>场景工作室</h2></div><div class="page-actions"><a class="button primary" href="#/optimizer">进入调度</a></div></header>${tabs()}<div class="scenario-tab-panel">${panel(state)}</div>`;
  bind(root,state); renderVisuals(root,state); if(activeTab === "topology"){ renderDirectTopology(root); bindTopologyInspector(root); }
}

export { refreshLibrary };
