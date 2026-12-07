"use strict";

import { voltageObjectiveSpec, voltageObjectiveValue } from "./objective-semantics.js";

import { api } from "./api.js";
import { drawBarChart, drawDonutChart, drawHeatmap, drawLineChart, drawScatterChart, legendHtml, chartPalette } from "./charts.js";
import { dispatchDiagnostic, networkBaselineIssues, slackVoltageStudy } from "./dispatch-diagnostics.js";
import {
  announceError, booleanLabel, countRampEvents, downloadBlob, escapeHtml, finiteNumber, formatNumber,
  hasDispatchSeries, isExecutableResult, maxAbsoluteRamp, mean, scenarioLabels, scientific, standardDeviation,
  stepHours, store, sum, toast,
} from "./state.js";

let activeTab = "summary";
const REPORT_SECTIONS = [
  ["summary", "运行总览", summaryPanel],
  ["renewables", "新能源利用与弃电", renewablePanel],
  ["electrolyzers", "电解槽调度与运行统计", electrolyzerPanel],
  ["hydrogen", "氢能链与库存", hydrogenPanel],
  ["grid", "配电网安全", gridPanel],
];

function addSeries(seriesList) {
  const length = Math.max(0, ...seriesList.map((series) => series?.length || 0));
  return Array.from({ length }, (_, index) => seriesList.reduce((total, series) => total + (finiteNumber(series?.[index]) ?? 0), 0));
}

function trueRegions(flags) {
  const regions = [];
  let start = null;
  flags.forEach((active, index) => {
    if (active && start === null) start = index;
    if (start !== null && (!active || index === flags.length - 1)) {
      regions.push({ start, end: active && index === flags.length - 1 ? index : index - 1, color: "rgba(227,148,45,.13)" });
      start = null;
    }
  });
  return regions;
}

function kindFromId(id, scenario) {
  const item = scenario?.renewables?.find((asset) => asset.id === id);
  if (item?.kind) return item.kind.toLowerCase();
  return id.toLowerCase().includes("pv") ? "pv" : "wind";
}

function renewableKind(result, scenario, kind) {
  const science = result?.analysis?.renewables_by_kind?.[kind]
    || result?.analysis?.renewables_by_kind?.[kind.toUpperCase()]
    || {};
  const source = science.series || science;
  const assets = Object.entries(result?.renewables || {}).filter(([id]) => kindFromId(id, scenario) === kind).map(([, value]) => value);
  const available = source.available_kw || source.available_power_kw || addSeries(assets.map((item) => item.available_kw));
  const used = source.used_kw || source.consumed_kw || source.utilized_kw || addSeries(assets.map((item) => item.used_kw));
  const curtailed = source.curtailed_kw || source.curtailment_kw || addSeries(assets.map((item) => item.curtailed_kw));
  const availableEnergy = sum(available) * stepHours(scenario);
  const usedEnergy = sum(used) * stepHours(scenario);
  return {
    available, used, curtailed,
    availableEnergy: finiteNumber(science.available_energy_kwh) ?? finiteNumber(science.available_kwh) ?? availableEnergy,
    usedEnergy: finiteNumber(science.used_energy_kwh) ?? finiteNumber(science.used_kwh) ?? usedEnergy,
    curtailedEnergy: finiteNumber(science.curtailed_energy_kwh) ?? finiteNumber(science.curtailment_kwh) ?? sum(curtailed) * stepHours(scenario),
    utilization: finiteNumber(science.utilization_pct) ?? (availableEnergy > 0 ? usedEnergy / availableEnergy * 100 : null),
  };
}

function kpi(label, value, unit, digits = 2, note = "") {
  return `<article class="kpi"><p class="kpi-label">${label}</p><p class="kpi-value">${formatNumber(value, digits)}<small>${unit}</small></p><p class="kpi-note">${note}</p></article>`;
}

function noResult() {
  return `<div class="empty-panel"><div><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 19V9M10 19V5M16 19v-7M22 19H2"/></svg><h3>尚无优化结果</h3><p>选择场景并运行优化后查看完整分析</p><a class="button primary" style="margin-top:14px" href="#/optimizer">前往优化调度</a></div></div>`;
}

function seriesTable(labels, datasets, caption) {
  return `<details class="disclosure"><summary>展开逐时数据表</summary><div class="table-wrap"><table><caption>${escapeHtml(caption)}</caption><thead><tr><th>时刻</th>${datasets.map((item) => `<th>${escapeHtml(item.label)} (${escapeHtml(item.unit || "")})</th>`).join("")}</tr></thead><tbody>${labels.map((label, index) => `<tr><th scope="row">${escapeHtml(label)}</th>${datasets.map((item) => `<td>${formatNumber(item.values?.[index], item.digits ?? 2)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
}

function renewablePanel(result, scenario) {
  const labels = scenarioLabels(scenario);
  const wind = renewableKind(result, scenario, "wind");
  const pv = renewableKind(result, scenario, "pv");
  const total = {
    available: addSeries([wind.available, pv.available]), used: addSeries([wind.used, pv.used]), curtailed: addSeries([wind.curtailed, pv.curtailed]),
    availableEnergy: wind.availableEnergy + pv.availableEnergy, usedEnergy: wind.usedEnergy + pv.usedEnergy,
    curtailedEnergy: wind.curtailedEnergy + pv.curtailedEnergy,
  };
  total.utilization = total.availableEnergy > 0 ? total.usedEnergy / total.availableEnergy * 100 : null;
  const surplusRegions = trueRegions(total.curtailed.map((value) => (finiteNumber(value) ?? 0) > 1e-6));
  const power = result?.series?.electrolyzer_power_kw || addSeries(Object.values(result?.electrolyzers || {}).map((item) => item.power_kw));
  return `<div class="analysis-grid">
    <article class="card wide"><div class="stat-list"><div class="stat-cell"><span>Wind 利用率（含外送）</span><strong>${formatNumber(wind.utilization, 2)}%</strong></div><div class="stat-cell"><span>PV 利用率（含外送）</span><strong>${formatNumber(pv.utilization, 2)}%</strong></div><div class="stat-cell"><span>Total 利用率（含外送）</span><strong>${formatNumber(total.utilization, 2)}%</strong></div><div class="stat-cell"><span>Total 弃电</span><strong>${formatNumber(total.curtailedEnergy, 2)} kWh</strong></div></div></article>
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">RENEWABLE ACCOUNTING</p><h2>风电与光伏可用/实际使用</h2><p>“使用”包含本地消纳与外送，弃电单独列示</p></div></div><div class="card-body">${legendHtml([{label:"Wind 可用",color:"#56b4e9"},{label:"Wind 使用（含外送）",color:"#0072b2",dash:[7,3]},{label:"PV 可用",color:"#e69f00"},{label:"PV 使用（含外送）",color:"#d55e00",dash:[7,3]}])}<div class="chart-frame"><canvas id="renewableChart" role="img" aria-label="风电和光伏可用功率及实际使用功率逐时曲线"></canvas></div>${seriesTable(labels,[{label:"Wind 可用",unit:"kW",values:wind.available},{label:"Wind 使用（含外送）",unit:"kW",values:wind.used},{label:"PV 可用",unit:"kW",values:pv.available},{label:"PV 使用（含外送）",unit:"kW",values:pv.used}],"新能源逐时能量口径")}</div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">ENERGY ACCOUNTING</p><h2>新能源分项核算</h2></div></div><div class="card-body renewable-donut-grid"><div><canvas id="windUtilDonut"></canvas><span>Wind</span></div><div><canvas id="pvUtilDonut"></canvas><span>PV</span></div><div class="renewable-accounting-bars"><canvas id="renewableEnergyBars"></canvas></div></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">COUPLING TRACE</p><h2>新能源—电解槽时段关联</h2><p>新能源与电解槽逐时联动</p></div></div><div class="card-body">${legendHtml([{label:"新能源可利用",color:"#31a875"},{label:"电解槽功率",color:"#31b9c5"},{label:"富余时段背景",color:"rgba(227,148,45,.35)"}])}<div class="chart-frame"><canvas id="couplingChart" role="img" aria-label="新能源可利用功率与电解槽用电功率的时段关联曲线"></canvas></div><p class="micro">富余时段 ${surplusRegions.reduce((count,region)=>count+region.end-region.start+1,0)} 个</p></div></article>
  </div>`;
}

function electrolyzerInfo(result, scenario, id, asset) {
  const definition = scenario?.electrolyzers?.find((item) => item.id === id) || {};
  const analysis = asset.analysis || result?.analysis?.electrolyzers_by_kind?.[asset.kind || definition.kind] || {};
  const power = asset.power_kw || [];
  const powerStats = analysis.power || {};
  const rampDeltas = (asset.ramp_delta_kw || []).map(finiteNumber).filter((value) => value !== null);
  const capacity = finiteNumber(asset.rated_power_kw) ?? finiteNumber(definition.breakpoints?.at(-1)?.p_kw);
  const avg = finiteNumber(analysis.mean_power_kw) ?? mean(power);
  return {
    id,
    kind: asset.kind || definition.kind || id.split("-")[0],
    bus: asset.bus ?? definition.bus,
    power,
    h2: asset.h2_kgph || [],
    on: asset.on || [],
    segment: asset.active_segment_detail || asset.active_segment || [],
    starts: finiteNumber(analysis.starts) ?? finiteNumber(analysis.start_count) ?? sum(asset.start),
    stops: finiteNumber(analysis.stops) ?? finiteNumber(analysis.stop_count) ?? sum(asset.stop),
    maximumRamp: finiteNumber(analysis.max_ramp_kw) ?? (rampDeltas.length ? Math.max(...rampDeltas.map(Math.abs)) : maxAbsoluteRamp(power)),
    average: finiteNumber(powerStats.mean) ?? avg,
    standardDeviation: finiteNumber(powerStats.population_std) ?? finiteNumber(analysis.std_power_kw) ?? standardDeviation(power),
    rampEvents: finiteNumber(analysis.ramp_event_count) ?? (Array.isArray(analysis.ramp_events) ? analysis.ramp_events.length : countRampEvents(power)),
    loadFactor: finiteNumber(analysis.load_factor_pct) ?? (capacity > 0 && avg !== null ? avg / capacity * 100 : null),
    capacity,
  };
}

function segmentText(segment) {
  if (segment === null || segment === undefined) return "—";
  if (typeof segment !== "object") return String(segment);
  const index = segment.index ?? segment.segment;
  const left = finiteNumber(segment.left_power_kw);
  const right = finiteNumber(segment.right_power_kw);
  return left !== null && right !== null ? `${index ?? "—"} (${formatNumber(left, 0)}–${formatNumber(right, 0)} kW)` : String(index ?? "—");
}

function electrolyzerOperatingTables(assets, labels) {
  return assets.map((asset) => `<details class="disclosure" style="margin-top:10px"><summary>展开 ${escapeHtml(asset.id)} 逐时开停、产氢与 PWL 状态</summary><div class="table-wrap"><table><caption>${escapeHtml(asset.id)} 逐时调度结果</caption><thead><tr><th>时刻</th><th>功率 (kW)</th><th>on</th><th>start</th><th>stop</th><th>产氢 (kg/h)</th><th>active segment</th></tr></thead><tbody>${labels.map((label,index)=>`<tr><th scope="row">${escapeHtml(label)}</th><td>${formatNumber(asset.power?.[index],2)}</td><td>${formatNumber(asset.on?.[index],0)}</td><td>${formatNumber(asset.rawStart?.[index],0)}</td><td>${formatNumber(asset.rawStop?.[index],0)}</td><td>${formatNumber(asset.h2?.[index],3)}</td><td>${escapeHtml(segmentText(asset.segment?.[index]))}</td></tr>`).join("")}</tbody></table></div></details>`).join("");
}

function electrolyzerPanel(result, scenario) {
  const labels = scenarioLabels(scenario);
  const assets = Object.entries(result.electrolyzers || {}).map(([id, asset]) => ({ ...electrolyzerInfo(result, scenario, id, asset), rawStart: asset.start || [], rawStop: asset.stop || [] }));
  if (!assets.length) return '<div class="notice warning">结果中没有电解槽逐时数据。</div>';
  const colors = ["#008b9b", "#745bb8", "#2389c9"];
  const volatility = [...assets].sort((a,b) => (b.standardDeviation ?? -1) - (a.standardDeviation ?? -1));
  const highestStd = finiteNumber(volatility[0]?.standardDeviation);
  const lowestStd = finiteNumber(volatility.at(-1)?.standardDeviation);
  let conclusion = "电解槽数量或统计字段不足，暂不判断异构分工。";
  if (volatility.length > 1 && highestStd !== null && lowestStd !== null) {
    conclusion = Math.abs(highestStd - lowestStd) <= 1e-9
      ? `各电解槽功率标准差均约为 ${formatNumber(highestStd,2)} kW，波动统计相近，不能据此判定谁承担更多调节。`
      : `${volatility[0].id} 的功率标准差为 ${formatNumber(highestStd,2)} kW，高于 ${volatility.at(-1).id} 的 ${formatNumber(lowestStd,2)} kW；本结论仅基于本次调度曲线的波动统计。`;
  }
  return `<div class="analysis-grid">
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">ALK / PEM DISPATCH</p><h2>异构电解槽协同功率</h2><p>ALK 与 PEM 逐时运行状态</p></div></div><div class="card-body">${legendHtml(assets.map((asset,index)=>({label:`${asset.kind} · ${asset.id}`,color:colors[index%colors.length]})))}<div class="chart-frame"><canvas id="electrolyzerChart" role="img" aria-label="ALK 与 PEM 电解槽逐时调度功率"></canvas></div>${seriesTable(labels,assets.map((asset)=>({label:`${asset.id} 功率`,unit:"kW",values:asset.power})),"电解槽功率结果")}${electrolyzerOperatingTables(assets,labels)}</div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">DAILY ELECTRICITY</p><h2>设备日电量</h2></div></div><div class="card-body"><canvas id="elyEnergyBars" class="visual-mini-chart" aria-label="各电解槽日电量"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">LOAD FACTOR</p><h2>平均负载率</h2></div></div><div class="card-body"><canvas id="elyLoadBars" class="visual-mini-chart" aria-label="各电解槽平均负载率"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">HYDROGEN OUTPUT</p><h2>逐时产氢</h2></div></div><div class="card-body">${legendHtml(assets.map((asset,index)=>({label:asset.id,color:colors[index%colors.length]})))}<canvas id="elyH2Chart" class="visual-mini-chart" aria-label="各电解槽逐时产氢"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">FLEXIBILITY</p><h2>波动与爬坡</h2></div></div><div class="card-body"><canvas id="elyRampBars" class="visual-mini-chart" aria-label="电解槽功率标准差与最大爬坡"></canvas></div></article>
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">OPERATING STATISTICS</p><h2>运行统计</h2></div></div><div class="card-body table-wrap"><table><thead><tr><th>设备</th><th>类型/节点</th><th>启动</th><th>停机</th><th>均值</th><th>标准差</th><th>最大爬坡</th><th>ramp events</th><th>平均负载率</th></tr></thead><tbody>${assets.map((asset)=>`<tr><th>${escapeHtml(asset.id)}</th><td>${escapeHtml(asset.kind)} / Bus ${escapeHtml(asset.bus)}</td><td>${formatNumber(asset.starts,0)}</td><td>${formatNumber(asset.stops,0)}</td><td>${formatNumber(asset.average,2)} kW</td><td>${formatNumber(asset.standardDeviation,2)} kW</td><td>${formatNumber(asset.maximumRamp,2)} kW</td><td>${formatNumber(asset.rampEvents,0)}</td><td>${formatNumber(asset.loadFactor,2)}%</td></tr>`).join("")}</tbody></table></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">DATA-DRIVEN READING</p><h2>协同分工判读</h2></div></div><div class="card-body"><div class="notice">${escapeHtml(conclusion)}</div><p class="micro" style="margin-top:10px">标准差、ramp events 与负载率由本次 API 曲线计算，不使用固定“PEM 更灵活”模板。</p></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">PWL STATE</p><h2>活跃 PWL 段与开停状态</h2></div></div><div class="card-body table-wrap"><table><thead><tr><th>设备</th><th>开机时段</th><th>活跃段范围</th><th>产氢总量</th></tr></thead><tbody>${assets.map((asset)=>{const segments=asset.segment.flatMap((item)=>Array.isArray(item)?item:[item]).map((item)=>item && typeof item==="object"?(item.segment??item.index):item).map(finiteNumber).filter((item)=>item!==null);return `<tr><th>${escapeHtml(asset.id)}</th><td>${sum(asset.on)} / ${labels.length}</td><td>${segments.length?`${Math.min(...segments)}–${Math.max(...segments)}`:"—"}</td><td>${formatNumber(sum(asset.h2)*stepHours(scenario),2)} kg</td></tr>`;}).join("")}</tbody></table></div></article>
  </div>`;
}

function sankeyRibbon(x1, y1, x2, y2, width, color, label, value) {
  if (!(value > 1e-9) || !(width > 0)) return "";
  const half = width / 2;
  const c1 = x1 + (x2 - x1) * 0.42;
  const c2 = x1 + (x2 - x1) * 0.58;
  const d = `M ${x1} ${y1-half} C ${c1} ${y1-half}, ${c2} ${y2-half}, ${x2} ${y2-half} L ${x2} ${y2+half} C ${c2} ${y2+half}, ${c1} ${y1+half}, ${x1} ${y1+half} Z`;
  return `<path class="sankey-link" d="${d}" fill="${color}"><title>${escapeHtml(label)} ${formatNumber(value,2)} kg</title></path>`;
}

function sankeyNode(x, y, height, color, title, value, align = "right") {
  const labelX = align === "left" ? x - 12 : x + 30;
  const anchor = align === "left" ? "end" : "start";
  return `<g class="sankey-node-group"><rect class="sankey-node" x="${x}" y="${y}" width="18" height="${height}" rx="2" fill="${color}"/><text class="sankey-node-title" x="${labelX}" y="${y + height/2 - 5}" text-anchor="${anchor}">${escapeHtml(title)}</text><text class="sankey-node-value" x="${labelX}" y="${y + height/2 + 13}" text-anchor="${anchor}">${formatNumber(value,2)} kg</text></g>`;
}

function hydrogenGraphic(values, sourceRows = []) {
  const sources = sourceRows.filter((row) => finiteNumber(row.value) !== null && row.value > 1e-9);
  const sourceTotal = sources.reduce((acc,row)=>acc+row.value,0);
  const maxFlow = Math.max(1, values.production, values.demand, values.direct, values.charge, values.discharge, values.shortage, values.vent, sourceTotal);
  const flowWidth = (value) => value > 1e-9 ? Math.max(2.5, Math.min(62, value / maxFlow * 62)) : 0;
  const alk = sources.find((row)=>String(row.kind).toUpperCase()==="ALK") || sources[0] || {label:"ALK",value:0};
  const pem = sources.find((row)=>String(row.kind).toUpperCase()==="PEM") || sources.find((row)=>row!==alk) || {label:"PEM",value:0};
  const other = Math.max(0, sourceTotal - (alk.value||0) - (pem.value||0));
  const production = values.production || sourceTotal;
  const direct = values.direct;
  const charged = values.charge;
  const discharged = values.discharge;
  const vented = values.vent;
  const shortage = values.shortage;
  const demand = values.demand;
  return `<div class="hydrogen-sankey-wrap"><svg class="hydrogen-sankey" viewBox="0 0 1000 360" role="img" aria-label="ALK PEM 制氢、直接供氢、储氢、放氢、氢需求、放散和短缺桑基图">
    <defs>
      <linearGradient id="sg-alk" x1="0" x2="1"><stop stop-color="#42a57a" stop-opacity=".78"/><stop offset="1" stop-color="#42a57a" stop-opacity=".46"/></linearGradient>
      <linearGradient id="sg-pem" x1="0" x2="1"><stop stop-color="#2c9db0" stop-opacity=".82"/><stop offset="1" stop-color="#2c9db0" stop-opacity=".46"/></linearGradient>
      <linearGradient id="sg-direct" x1="0" x2="1"><stop stop-color="#4bb7bf" stop-opacity=".58"/><stop offset="1" stop-color="#4bb7bf" stop-opacity=".78"/></linearGradient>
      <linearGradient id="sg-store" x1="0" x2="1"><stop stop-color="#7a68b8" stop-opacity=".58"/><stop offset="1" stop-color="#7a68b8" stop-opacity=".82"/></linearGradient>
    </defs>
    ${sankeyRibbon(63,100,310,145,flowWidth(alk.value||0),"url(#sg-alk)",`${alk.label} 产氢`,alk.value||0)}
    ${sankeyRibbon(63,245,310,195,flowWidth(pem.value||0),"url(#sg-pem)",`${pem.label} 产氢`,pem.value||0)}
    ${other>1e-9?sankeyRibbon(63,315,310,215,flowWidth(other),"rgba(35,137,201,.45)","其他电解槽产氢",other):""}
    ${sankeyRibbon(328,165,835,178,flowWidth(direct),"url(#sg-direct)","直接供氢",direct)}
    ${sankeyRibbon(328,135,575,92,flowWidth(charged),"url(#sg-store)","充入储氢",charged)}
    ${sankeyRibbon(593,112,835,212,flowWidth(discharged),"rgba(122,104,184,.72)","储氢放氢",discharged)}
    ${sankeyRibbon(328,205,575,292,flowWidth(vented),"rgba(216,91,78,.58)","放散",vented)}
    ${sankeyRibbon(593,252,835,235,flowWidth(shortage),"rgba(224,151,51,.70)","供氢短缺",shortage)}
    ${sankeyNode(45,68,64,"#42a57a",alk.label||"ALK",alk.value||0)}
    ${sankeyNode(45,218,64,"#2c9db0",pem.label||"PEM",pem.value||0)}
    ${other>1e-9?sankeyNode(45,300,34,"#4389c5","其他制氢",other):""}
    ${sankeyNode(310,110,120,"#56cfc1","氢气母线",production)}
    ${sankeyNode(575,58,108,"#7566b5","储氢系统",charged)}
    ${sankeyNode(575,270,46,"#d85b4e","放散",vented)}
    ${sankeyNode(575,232,40,"#df9733","短缺",shortage)}
    ${sankeyNode(835,140,118,"#90a4b4","氢需求",demand)}
    <g class="sankey-flow-key"><circle cx="723" cy="316" r="5" fill="#4bb7bf"/><text x="735" y="320">直接供氢 ${formatNumber(direct,1)} kg</text><circle cx="845" cy="316" r="5" fill="#7566b5"/><text x="857" y="320">储氢放氢 ${formatNumber(discharged,1)} kg</text></g>
  </svg></div>`;
}
function hydrogenPanel(result, scenario) {
  const h = result.hydrogen || {};
  const dt = stepHours(scenario);
  const values = { production:sum(h.production_kgph)*dt, direct:sum(h.direct_kgph)*dt, charge:sum(h.charge_kgph)*dt, discharge:sum(h.discharge_kgph)*dt, demand:sum(h.demand_kgph)*dt, shortage:sum(h.shortage_kgph)*dt, vent:sum(h.vent_kgph)*dt };
  const sourceRows = Object.entries(result.electrolyzers || {}).map(([id, asset]) => ({ label: `${String(asset.kind || "ELY").toUpperCase()} · ${id}`, kind: asset.kind, value: sum(asset.h2_kgph)*dt }));
  const limits = h.storage_limits_kg || {};
  const min = finiteNumber(limits.min) ?? finiteNumber(limits.minimum) ?? finiteNumber(scenario?.hydrogen?.storage_min_kg);
  const max = finiteNumber(limits.max) ?? finiteNumber(limits.maximum) ?? finiteNumber(scenario?.hydrogen?.storage_max_kg);
  const labels = scenarioLabels(scenario);
  return `<div class="analysis-grid">
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">HYDROGEN MASS FLOW</p><h2>氢能链流向</h2><p>累计质量流量</p></div><span class="unit-chip">kg</span></div><div class="card-body">${hydrogenGraphic(values, sourceRows)}</div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">HOURLY HYDROGEN</p><h2>产氢与需求</h2></div></div><div class="card-body">${legendHtml([{label:"产氢",color:"#218394"},{label:"需求",color:"#b9574f"},{label:"充氢",color:"#685e9f"},{label:"放氢",color:"#c89545"}])}<canvas id="hydrogenBalanceChart" class="visual-mini-chart" aria-label="逐时产氢需求充放氢"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">FLOW SHARE</p><h2>氢能流向结构</h2></div></div><div class="card-body summary-donut-wrap"><canvas id="hydrogenFlowDonut" class="summary-donut" aria-label="氢能流向结构"></canvas><div id="hydrogenFlowLegend" class="mini-legend vertical"></div></div></article>
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">STORAGE TRAJECTORY</p><h2>储氢库存及上下限带</h2><p>库存轨迹与运行边界</p></div><span class="unit-chip">kg</span></div><div class="card-body">${legendHtml([{label:"库存",color:"#745bb8"},{label:"可行边界",color:"rgba(116,91,184,.18)"}])}<div class="chart-frame"><canvas id="inventoryChart" role="img" aria-label="储氢库存逐时轨迹和上下限"></canvas></div>${seriesTable(labels,[{label:"库存",unit:"kg",values:h.inventory_kg}],"储氢库存轨迹")}</div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">MASS BALANCE</p><h2>累计质量核算</h2></div></div><div class="card-body table-wrap"><table><tbody>${Object.entries({"总产氢":values.production,"直接供氢":values.direct,"总充氢":values.charge,"总放氢":values.discharge,"氢需求":values.demand,"短缺":values.shortage,"放散":values.vent}).map(([label,value])=>`<tr><th scope="row">${label}</th><td>${formatNumber(value,3)} kg</td></tr>`).join("")}</tbody></table></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">BOUNDARY AUDIT</p><h2>库存边界审计</h2></div></div><div class="card-body"><div class="certificate-grid"><div class="certificate-item"><span>下限</span><strong>${formatNumber(min,2)} kg</strong></div><div class="certificate-item"><span>上限</span><strong>${formatNumber(max,2)} kg</strong></div><div class="certificate-item"><span>末库存</span><strong>${formatNumber(h.inventory_kg?.at(-1),2)} kg</strong></div></div><div class="gauge-row" style="margin-top:12px"><div class="gauge-card"><div class="gauge-ring" style="--gauge:${max>min?Math.max(0,Math.min(100,((finiteNumber(h.inventory_kg?.at(-1))??min)-min)/(max-min)*100)):0};--gauge-color:#685e9f"><strong>${max>min?formatNumber(Math.max(0,Math.min(100,((finiteNumber(h.inventory_kg?.at(-1))??min)-min)/(max-min)*100)),0):"—"}%</strong></div><div><span>末库存占可用区间</span><b>${formatNumber(h.inventory_kg?.at(-1),1)} kg</b></div></div></div><p class="micro" style="margin-top:10px">边界松弛和逐时合格性仅在 API 提供对应 analysis 字段时作为证书展示。</p></div></article>
  </div>`;
}

function stateSeries(value, candidates) {
  if (Array.isArray(value)) return !value.length || typeof value[0] !== "object" ? value : value.map((entry) => candidates.map((key)=>entry?.[key]).find((item)=>item!==undefined) ?? null);
  if (value && typeof value === "object") for (const key of candidates) if (Array.isArray(value[key])) return value[key];
  return [];
}

function voltageMap(result) {
  const map = result.network?.ac_bus_state_by_bus;
  if (map && Object.keys(map).length) return Object.fromEntries(Object.entries(map).map(([id,value])=>[id,stateSeries(value,["voltage_pu","v_pu","voltage"])]));
  return result.network?.ac_voltage_by_bus_pu || result.ac_validation?.voltage_by_bus_pu || {};
}

function voltageEnvelope(result, scenario) {
  const voltages = voltageMap(result);
  const entries = Object.entries(voltages);
  const slackId = String(scenario?.base?.slack_bus ?? 1);
  const periods = Math.max(0, ...entries.map(([, values]) => Array.isArray(values) ? values.length : 0));
  const collect = (index, predicate) => entries
    .filter(([id]) => predicate(id))
    .map(([, values]) => finiteNumber(values?.[index]))
    .filter((value) => value !== null);
  const minimum = Array.from({ length: periods }, (_, index) => {
    const values = collect(index, () => true);
    return values.length ? Math.min(...values) : null;
  });
  const maximumNonSlack = Array.from({ length: periods }, (_, index) => {
    const values = collect(index, (id) => String(id) !== slackId);
    return values.length ? Math.max(...values) : null;
  });
  const slack = Array.from({ length: periods }, (_, index) => finiteNumber(voltages?.[slackId]?.[index]));
  return { minimum, maximumNonSlack, slack, slackId };
}

function loadingMap(result) {
  const map = result.network?.ac_line_state_by_line;
  if (map && Object.keys(map).length) return Object.fromEntries(Object.entries(map).map(([id,value])=>[id,stateSeries(value,["loading_ratio","line_loading_ratio","loading"])]));
  return result.network?.ac_line_loading_by_line_ratio || result.ac_validation?.line_loading_by_line_ratio || {};
}

function riskLists(result, scenario, voltages, loading) {
  const analytics = result.network?.analytics || {};
  let voltageRisk = analytics.voltage_risk_top5;
  let lineRisk = analytics.line_loading_risk_top5;
  if (!Array.isArray(voltageRisk)) voltageRisk = Object.entries(voltages).map(([id,values])=>{const clean=values.map(finiteNumber).filter((v)=>v!==null);const min=Math.min(...clean);const max=Math.max(...clean);const bus=scenario.buses?.find((b)=>String(b.id)===String(id));const modelLow=finiteNumber(scenario?.model?.validation_v_min_pu)??0.95;const modelHigh=finiteNumber(scenario?.model?.validation_v_max_pu)??1.05;const ownLow=finiteNumber(bus?.v_min_pu);const ownHigh=finiteNumber(bus?.v_max_pu);const low=ownLow===null?modelLow:Math.max(modelLow,ownLow);const high=ownHigh===null?modelHigh:Math.min(modelHigh,ownHigh);return {bus_id:id,min_voltage_pu:min,max_voltage_pu:max,margin_pu:Math.min(min-low,high-max)};}).sort((a,b)=>a.margin_pu-b.margin_pu).slice(0,5);
  if (!Array.isArray(lineRisk)) lineRisk = Object.entries(loading).map(([id,values])=>({line_id:id,max_loading_ratio:Math.max(...values.map(finiteNumber).filter((v)=>v!==null))})).sort((a,b)=>b.max_loading_ratio-a.max_loading_ratio).slice(0,5);
  return { voltageRisk, lineRisk };
}

function riskRows(items, kind) {
  if (!items?.length) return '<p class="micro">API 未提供可用统计。</p>';
  return `<div class="risk-list">${items.slice(0,5).map((item,index)=>{const id=kind==="voltage"?(item.bus_id??item.bus??item.id):(item.line_id??item.branch_id??item.id);const value=kind==="voltage"?(item.voltage_pu??item.min_voltage_pu??item.minimum_voltage_pu??item.value):(item.max_loading_pct??((item.loading_ratio??item.max_loading_ratio??item.value)*100));const when=item.label??(finiteNumber(item.period)!==null?`时段 ${Number(item.period)+1}`:null);const margin=kind==="voltage"?finiteNumber(item.margin_to_limit_pu):null;return `<div class="risk-row"><span>${index+1}. ${kind==="voltage"?"Bus":"Line"} ${escapeHtml(id)}${when?` · ${escapeHtml(when)}`:""}${margin!==null?` · 裕度 ${formatNumber(margin,4)} p.u.`:""}</span><strong>${formatNumber(value,kind==="voltage"?4:2)} ${kind==="voltage"?"p.u.":"%"}</strong></div>`;}).join("")}</div>`;
}

function matrixTable(xLabels, rowLabels, rows, caption, unit, digits) {
  return `<details class="disclosure" style="margin-top:10px"><summary>展开完整数据表（${rowLabels.length} × ${xLabels.length}）</summary><div class="table-wrap"><table><caption>${escapeHtml(caption)}</caption><thead><tr><th>对象 / 时刻</th>${xLabels.map((label)=>`<th>${escapeHtml(label)}</th>`).join("")}</tr></thead><tbody>${rowLabels.map((label,rowIndex)=>`<tr><th scope="row">${escapeHtml(label)}</th>${xLabels.map((_,columnIndex)=>`<td>${formatNumber(rows[rowIndex]?.[columnIndex],digits)}${unit}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
}

function gridPanel(result, scenario) {
  const labels = scenarioLabels(scenario);
  const voltages = voltageMap(result);
  const loading = loadingMap(result);
  const busIds = Object.keys(voltages).sort((a,b)=>Number(a)-Number(b));
  const branchOrder = new Map((scenario.branches||[]).map((item,index)=>[String(item.id),index]));
  const lineIds = Object.keys(loading).sort((a,b)=>(branchOrder.get(a)??999)-(branchOrder.get(b)??999));
  const risks = riskLists(result, scenario, voltages, loading);
  return `<div class="analysis-grid">
    <article class="card"><div class="card-head"><div><p class="eyebrow">VOLTAGE ENVELOPE</p><h2>节点电压包络</h2><p>最高值排除固定电压 Slack 节点，Slack 单独作为参考线</p></div></div><div class="card-body">${legendHtml([{label:"全网最低电压",color:"#218394"},{label:"最高非 Slack 电压",color:"#685e9f"},{label:`Slack Bus ${escapeHtml(scenario?.base?.slack_bus ?? 1)} 设定值`,color:"#7b8580"}])}<canvas id="gridVoltageEnvelope" class="visual-mini-chart" aria-label="全网最低电压、最高非Slack节点电压与Slack参考电压"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">NETWORK LOSSES</p><h2>逐时网损</h2></div></div><div class="card-body"><canvas id="gridLossChart" class="visual-mini-chart" aria-label="逐时交流网损"></canvas></div></article>
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">AC VOLTAGE HEATMAP</p><h2>节点 × 时间电压热力图</h2><p>${busIds.length} 个节点 × ${labels.length} 个时段；节点电压分布</p></div><span class="unit-chip">p.u.</span></div><div class="card-body"><div class="heatmap-wrap"><canvas id="voltageHeatmap" role="img" aria-label="节点乘时间 AC 电压热力图" aria-describedby="voltageHeatmapData"></canvas></div><div class="heatmap-scale"><span>接近/低于下限</span><span>额定附近</span><span>接近/高于上限</span></div><div id="voltageHeatmapData">${matrixTable(labels,busIds.map((id)=>`Bus ${id}`),busIds.map((id)=>voltages[id]),"节点乘时间 AC 电压数值","",4)}</div></div></article>
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">LINE LOADING HEATMAP</p><h2>支路 × 时间负载率热力图</h2><p>${lineIds.length} 条支路 × ${labels.length} 个时段；支路负载率分布</p></div><span class="unit-chip">%</span></div><div class="card-body"><div class="heatmap-wrap"><canvas id="loadingHeatmap" role="img" aria-label="支路乘时间 AC 负载率热力图" aria-describedby="loadingHeatmapData"></canvas></div><div class="heatmap-scale"><span>低负载</span><span>80% 警戒</span><span>100% 越限</span></div><div id="loadingHeatmapData">${matrixTable(labels,lineIds,lineIds.map((id)=>loading[id].map((value)=>finiteNumber(value)===null?null:Number(value)*100)),"支路乘时间 AC 负载率","%",2)}</div></div></article>
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">SECURITY MARGIN</p><h2>网络安全关键指标</h2></div></div><div class="card-body"><canvas id="gridSecurityBars" class="visual-mini-chart" aria-label="网络安全关键指标"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">VOLTAGE RISK</p><h2>风险节点 TOP 5</h2></div></div><div class="card-body">${riskRows(risks.voltageRisk,"voltage")}</div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">THERMAL RISK</p><h2>高负载支路 TOP 5</h2></div></div><div class="card-body">${riskRows(risks.lineRisk,"line")}</div></article>
  </div>`;
}

function certificateItem(label, value) { return `<div class="certificate-item"><span>${label}</span><strong>${escapeHtml(value)}</strong></div>`; }
function certificatePanel(result) {
  const solver=result.solver||{}, model=solver.model_size||{}, ac=result.ac_validation||{}, loss=result.loss_closure||{}, residual=result.residuals||{}, special=result.special_residuals||{}, audit=result.computation_audit||{};
  const maxLoading=finiteNumber(ac.max_line_loading_ratio);
  const native = audit.backend_language === "C++20" || solver.engine === "native_cpp" || String(result.engine || result.model_version || "").includes("cpp-native");
  const dispatch = hasDispatchSeries(result);
  const identity = `<article class="card wide"><div class="card-head"><div><p class="eyebrow">RUN IDENTITY</p><h2>运行信息</h2></div><span class="badge ${isExecutableResult(result)?"success":"danger"}">${escapeHtml(result.status)}</span></div><div class="card-body"><div class="certificate-grid">
    ${certificateItem("运行 ID",result.run_id||"—")}${certificateItem("计算版本",result.model_version||result.engine||"—")}${certificateItem("结果契约",result.result_data_contract_version||(dispatch?"旧版兼容":"未生成逐时调度"))}${certificateItem("场景 SHA-256",result.case_sha256||"—")}${certificateItem("哈希算法",result.case_hash_algorithm||"—")}${certificateItem("在线后端",native?"C++20 原生运营引擎":"Pyomo + HiGHS")}
  </div></div></article>`;
  if (!dispatch) return `<div class="analysis-grid">${identity}</div>`;
  const solverCard = native
    ? `<article class="card"><div class="card-head"><div><p class="eyebrow">NATIVE C++ EVIDENCE</p><h2>在线计算凭证</h2></div></div><div class="card-body"><div class="table-wrap"><table><tbody><tr><th>计算引擎</th><td>${escapeHtml(solver.name||result.engine||"Native C++")}</td></tr><tr><th>终止状态</th><td>${escapeHtml(solver.termination_condition||"native feasible search")}</td></tr><tr><th>状态评估数</th><td>${formatNumber(model.states_evaluated??audit.states_evaluated,0)}</td></tr><tr><th>总计算时间</th><td>${formatNumber(solver.total_seconds??audit.solve_ms/1000,3)} s</td></tr><tr><th>数学最优性证书</th><td>未申请</td></tr><tr><th>精确复核入口</th><td>日前调度 → 离线 MILP 精确复核</td></tr></tbody></table></div></div></article>`
    : `<article class="card"><div class="card-head"><div><p class="eyebrow">MILP CERTIFICATE</p><h2>求解器证书</h2></div></div><div class="card-body"><div class="table-wrap"><table><tbody><tr><th>求解器</th><td>${escapeHtml(solver.name||"—")} ${escapeHtml(solver.version||"")}</td></tr><tr><th>终止条件</th><td>${escapeHtml(solver.termination_condition||"—")}</td></tr><tr><th>Incumbent</th><td>${formatNumber(solver.incumbent_objective,6)}</td></tr><tr><th>Best bound</th><td>${formatNumber(solver.best_bound,6)}</td></tr><tr><th>MIP gap</th><td>${scientific(solver.mip_gap,3)}</td></tr><tr><th>模型规模</th><td>${formatNumber(model.variables,0)} vars / ${formatNumber(model.constraints,0)} cons</td></tr><tr><th>总计算时间</th><td>${formatNumber(solver.total_seconds??solver.solve_seconds,3)} s</td></tr></tbody></table></div></div></article>`;
  return `<div class="analysis-grid">${identity}
  ${solverCard}
  <article class="card"><div class="card-head"><div><p class="eyebrow">PHYSICAL VALIDATION</p><h2>AC 物理校核</h2></div></div><div class="card-body"><div class="table-wrap"><table><tbody><tr><th>AC 状态</th><td>${booleanLabel(ac.passed)}</td></tr><tr><th>电压范围</th><td>${formatNumber(ac.min_voltage_pu,4)}–${formatNumber(ac.max_voltage_pu,4)} p.u.</td></tr><tr><th>最大负载率</th><td>${maxLoading === null ? "N/A" : `${formatNumber(maxLoading*100,2)}%`}</td></tr><tr><th>AC 固定点残差</th><td>${scientific(ac.max_fixed_point_residual,4)}</td></tr><tr><th>网损</th><td>${formatNumber(result.metrics?.ac_total_loss_kwh,2)} kWh</td></tr></tbody></table></div></div></article>
  <article class="card wide"><div class="card-head"><div><p class="eyebrow">NUMERICAL RESIDUALS</p><h2>数值残差</h2></div></div><div class="card-body"><div class="certificate-grid">${certificateItem("约束残差",scientific(residual.max_constraint_violation,4))}${certificateItem("变量界残差",scientific(residual.max_variable_bound_violation,4))}${certificateItem("整数残差",scientific(residual.max_integrality_violation,4))}${certificateItem("氢库存平衡",`${scientific(special.hydrogen_inventory_balance_kg,4)} kg`)}${certificateItem("PWL 非邻接权重",scientific(special.pwl_nonadjacent_lambda_weight,4))}${certificateItem("证书类型",native?"运营可行性 + AC":"MILP + AC")}</div></div></article></div>`;
}


function summaryPanel(result, scenario) {
  const m = result.metrics || {}, pack = result.pareto || {};
  // Native archives may omit the duplicate metric; use only the actual inventory sequence endpoint.
  const inventorySequence = result.hydrogen?.inventory_kg;
  const terminalInventory = finiteNumber(m.terminal_inventory_kg) ?? (Array.isArray(inventorySequence) ? finiteNumber(inventorySequence.at(-1)) : null);
  const selected = pack.selected || {};
  const objectives = selected.validated_after_ac_loss_closure || selected.objectives || m.multiobjective || {};
  const renewableAvailable = finiteNumber(m.renewable_available_kwh);
  const renewableUsed = finiteNumber(m.renewable_used_kwh);
  const renewableLocal = finiteNumber(m.renewable_local_absorption_kwh);
  const renewableExport = finiteNumber(m.grid_export_kwh);
  const renewableCurtailed = finiteNumber(m.curtailment_kwh ?? m.multiobjective?.curtailment_kwh);
  const renewableConclusion = renewableAvailable === null
    ? "缺少新能源绝对电量，利用率结论不可判定"
    : renewableAvailable <= 1e-9
      ? "本场景无可用新能源，利用率按 N/A 处理"
      : (renewableCurtailed ?? 0) <= 1e-6
        ? "本场景无弃电；100% 仅表示使用量 / 可用量 = 1，不能单独证明系统消纳能力"
        : "本场景存在弃电，利用率按使用量 / 可用量计算";
  const paretoCard = pack.pareto?.length ? `<article class="card wide"><div class="card-head"><div><p class="eyebrow">NSGA-II PARETO FRONT</p><h2>成本与弃电权衡</h2></div><div class="pareto-result-badge">${pack.pareto.length} 个候选方案 · 当前 ${escapeHtml(selected.id || "—")}</div></div><div class="card-body"><div class="result-pareto-layout"><canvas id="resultParetoChart" class="result-pareto-chart" aria-label="NSGA-II Pareto 前沿"></canvas><div class="result-objective-stack"><div><span>运行成本</span><strong>¥${formatNumber(objectives.dispatch_cost_yuan ?? m.dispatch_cost_yuan,0)}</strong></div><div><span>弃风弃光量</span><strong>${formatNumber(objectives.curtailment_kwh ?? m.multiobjective?.curtailment_kwh,1)} kWh</strong></div><div><span>AC 最低电压</span><strong>${formatNumber(m.ac_voltage_min_pu,4)} p.u.</strong></div><a class="text-link" href="#/optimizer">切换 Pareto 方案 →</a></div></div></div></article>` : "";
  return `<div class="analysis-grid result-summary-grid">
    ${paretoCard}
    <article class="card wide"><div class="card-head"><div><p class="eyebrow">POWER BALANCE</p><h2>24 小时功率协同</h2></div></div><div class="card-body">${legendHtml([{label:"负荷",color:"#202124",marker:"circle"},{label:"新能源消纳",color:"#009e73",marker:"square"},{label:"电网购电",color:"#0072b2",marker:"triangle"},{label:"电解槽",color:"#d55e00",marker:"diamond"}])}<div class="chart-frame tall-summary"><canvas id="summaryPowerChart" role="img" aria-label="24 小时功率平衡"></canvas></div></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">COST</p><h2>运行成本构成</h2></div></div><div class="card-body summary-donut-body"><canvas id="summaryCostDonut" class="summary-donut" aria-label="成本构成环形图"></canvas><div id="summaryCostLegend" class="mini-legend vertical"></div></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">RENEWABLE MIX</p><h2>新能源消纳结构</h2></div></div><div class="card-body summary-donut-body"><canvas id="summaryRenewableDonut" class="summary-donut" aria-label="风光消纳结构"></canvas><div id="summaryRenewableLegend" class="mini-legend vertical"></div></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">HYDROGEN FLOW</p><h2>氢能去向</h2></div></div><div class="card-body summary-donut-body"><canvas id="summaryHydrogenDonut" class="summary-donut" aria-label="氢能流向结构"></canvas><div id="summaryHydrogenLegend" class="mini-legend vertical"></div></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">ELECTROLYZER SHARE</p><h2>电解槽日电量</h2></div></div><div class="card-body"><canvas id="summaryElectrolyzerBars" class="summary-small-chart" aria-label="电解槽日电量"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">ENERGY</p><h2>日电量结构</h2></div></div><div class="card-body"><canvas id="summaryEnergyBars" class="summary-small-chart" aria-label="日电量结构"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">GRID EXCHANGE</p><h2>电网交换功率</h2></div></div><div class="card-body">${legendHtml([{label:"购电",color:"#0072b2"},{label:"售电",color:"#e69f00"}])}<canvas id="summaryGridChart" class="summary-small-chart" aria-label="电网购售电功率"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">VOLTAGE ENVELOPE</p><h2>节点电压包络</h2><p>最高值排除固定电压 Slack 节点</p></div></div><div class="card-body">${legendHtml([{label:"全网最低电压",color:"#0072b2"},{label:"最高非 Slack 电压",color:"#cc79a7"},{label:`Slack Bus ${escapeHtml(scenario?.base?.slack_bus ?? 1)} 设定值`,color:"#7b8580"}])}<canvas id="summaryVoltageChart" class="summary-small-chart" aria-label="全网最低电压、最高非Slack节点电压与Slack参考电压"></canvas></div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">HYDROGEN BALANCE</p><h2>产氢与用氢平衡</h2></div></div><div class="card-body">${legendHtml([{label:"产氢",color:"#009e73"},{label:"氢需求",color:"#d55e00"},{label:"储氢放出",color:"#cc79a7"}])}<canvas id="summaryHydrogenBalance" class="summary-small-chart" aria-label="产氢与氢需求平衡"></canvas></div></article>
    <article class="card wide summary-metric-strip"><div><span>新能源利用率（含外送）</span><strong>${formatNumber(m.renewable_utilization_pct,2)}%</strong></div><div><span>本地消纳率（扣除外送）</span><strong>${formatNumber(m.renewable_local_absorption_pct,2)}%</strong></div><div><span>新能源富余时段</span><strong>${formatNumber(m.native_renewable_surplus_hours,Number.isInteger(m.native_renewable_surplus_hours)?0:2)} h</strong></div><div><span>风光/原生负荷电量比</span><strong>${formatNumber(m.renewable_to_native_load_ratio_pct,1)}%</strong></div><div><span>单位制氢电耗</span><strong>${formatNumber(m.electrolyzer_specific_energy_kwh_per_kg,2)} kWh/kg</strong></div><div><span>网损</span><strong>${formatNumber(m.ac_total_loss_kwh,1)} kWh</strong></div><div><span>最大支路负载</span><strong>${formatNumber(m.ac_max_line_loading_pct,1)}%</strong></div><div><span>末端储氢</span><strong>${formatNumber(terminalInventory,1)} kg</strong></div></article>
    <section class="renewable-ledger wide" aria-label="新能源电量核算">
      <h3>电量核算 <small>kWh</small></h3>
      <dl class="renewable-ledger-values">
        <div><dt>可用电量</dt><dd>${formatNumber(renewableAvailable,1)}</dd></div>
        <div><dt>实际使用 <small>含外送</small></dt><dd>${formatNumber(renewableUsed,1)}</dd></div>
        <div><dt>本地消纳</dt><dd>${formatNumber(renewableLocal,1)}</dd></div>
        <div><dt>外送</dt><dd>${formatNumber(renewableExport,1)}</dd></div>
        <div><dt>弃电</dt><dd>${formatNumber(renewableCurtailed,1)}</dd></div>
      </dl>
      <details class="accounting-definition"><summary>查看核算口径 <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></summary><p>可用电量 = 实际使用 + 弃电；实际使用包含外送，不等同于本地消纳。</p><p>${escapeHtml(renewableConclusion)}</p></details>
    </section>
  </div>`;
}

function panel(result, scenario) {
  if (activeTab === "summary") return summaryPanel(result,scenario);
  if (activeTab === "electrolyzers") return electrolyzerPanel(result,scenario);
  if (activeTab === "hydrogen") return hydrogenPanel(result,scenario);
  if (activeTab === "grid") return gridPanel(result,scenario);
  return renewablePanel(result,scenario);
}

function drawPanel(root, result, scenario, tab = activeTab) {
  const palette=chartPalette(), labels=scenarioLabels(scenario);
  if(tab==="summary"){
    const series=result.series||{}, m=result.metrics||{}, costs=result.cost_breakdown||{};
    const voltageSeries=voltageEnvelope(result,scenario);
    const pareto=result.pareto?.pareto||[], selectedId=result.pareto?.selected?.id;
    if(pareto.length) drawScatterChart(root.querySelector("#resultParetoChart"),pareto.map((point)=>({label:point.id,x:point.objectives?.dispatch_cost_yuan,y:point.objectives?.curtailment_kwh,z:point.objectives?.voltage_deviation_pu2h,selected:point.id===selectedId})),{xLabel:"运行成本 (元)",yLabel:"弃风弃光量 (kWh)",xDigits:0,yDigits:1,includeZeroX:false,restrained:true,pointLabels:true,fontSize:13});
    drawLineChart(root.querySelector("#summaryPowerChart"),labels,[{values:series.load_kw,color:"#202124",width:2.2,marker:"circle"},{values:series.renewable_used_kw,color:"#009e73",width:1.9,marker:"square"},{values:series.grid_import_kw,color:"#0072b2",width:1.7,marker:"triangle"},{values:series.electrolyzer_power_kw,color:"#d55e00",width:1.8,marker:"diamond"}],{includeZero:true,axisDigits:0,xLabel:"时间 (h)",yLabel:"功率 (kW)"});
    const costSegments=[
      {label:"购售电",value:Math.abs(finiteNumber(costs.grid_yuan)??0),color:"#0072b2"},
      {label:"新能源运维",value:Math.abs(finiteNumber(costs.renewable_om_yuan)??0),color:"#009e73"},
      {label:"电解槽",value:Math.abs(finiteNumber(costs.electrolyzer_yuan)??0),color:"#cc79a7"},
      {label:"弃电",value:Math.abs(finiteNumber(costs.curtailment_yuan)??0),color:"#e69f00"},
      {label:"氢约束",value:Math.abs(finiteNumber(costs.hydrogen_penalty_yuan)??0),color:"#d55e00"},
    ];
    drawDonutChart(root.querySelector("#summaryCostDonut"),costSegments,{centerValue:m.dispatch_cost_yuan??m.objective_yuan,centerDigits:0,centerLabel:"运行成本 元"});
    const costLegend=root.querySelector("#summaryCostLegend");
    if(costLegend)costLegend.innerHTML=costSegments.filter(x=>x.value>0).map(x=>`<span><i style="--legend:${x.color}"></i>${escapeHtml(x.label)} <b>${formatNumber(x.value,0)}</b></span>`).join("");
    const wind=renewableKind(result,scenario,"wind"), pv=renewableKind(result,scenario,"pv");
    const renewableSegments=[{label:"风电",value:wind.usedEnergy,color:"#56b4e9"},{label:"光伏",value:pv.usedEnergy,color:"#e69f00"}];
    drawDonutChart(root.querySelector("#summaryRenewableDonut"),renewableSegments,{centerValue:wind.usedEnergy+pv.usedEnergy,centerDigits:0,centerLabel:"消纳 kWh"});
    const renewableLegend=root.querySelector("#summaryRenewableLegend"); if(renewableLegend)renewableLegend.innerHTML=renewableSegments.map(x=>`<span><i style="--legend:${x.color}"></i>${escapeHtml(x.label)} <b>${formatNumber(x.value,0)}</b></span>`).join("");
    const ht=result.hydrogen?.analysis?.totals_kg||{}; const hydrogenSegments=[{label:"直接供氢",value:finiteNumber(ht.direct_supply)??0,color:"#009e73"},{label:"充氢",value:finiteNumber(ht.charged)??0,color:"#cc79a7"},{label:"放散",value:finiteNumber(ht.vented)??0,color:"#e69f00"}];
    drawDonutChart(root.querySelector("#summaryHydrogenDonut"),hydrogenSegments,{centerValue:finiteNumber(ht.production)??m.hydrogen_production_kg,centerDigits:1,centerLabel:"产氢 kg"});
    const hydrogenLegend=root.querySelector("#summaryHydrogenLegend"); if(hydrogenLegend)hydrogenLegend.innerHTML=hydrogenSegments.filter(x=>x.value>0).map(x=>`<span><i style="--legend:${x.color}"></i>${escapeHtml(x.label)} <b>${formatNumber(x.value,1)}</b></span>`).join("");
    const elyEntries=Object.entries(result.electrolyzers||{}); const elyLabels=elyEntries.map(([id])=>id); const elyEnergy=elyEntries.map(([,item])=>sum(item.power_kw||[])*stepHours(scenario));
    drawBarChart(root.querySelector("#summaryElectrolyzerBars"),elyLabels,[{values:elyEnergy,color:"#009e73"}],{includeZero:true,axisDigits:0,rotateLabels:false,xLabel:"电解槽",yLabel:"能量 (kWh)"});
    drawBarChart(root.querySelector("#summaryEnergyBars"),["负荷","新能源","购电","电解槽","网损"],[{values:[m.total_load_kwh,m.renewable_used_kwh,m.grid_import_kwh,m.electrolyzer_energy_kwh,m.ac_total_loss_kwh],color:"#0072b2"}],{includeZero:true,axisDigits:0,rotateLabels:false,xLabel:"能量项",yLabel:"能量 (kWh)"});
    drawLineChart(root.querySelector("#summaryGridChart"),labels,[{label:"购电",values:series.grid_import_kw,color:"#0072b2",width:1.9},{label:"售电",values:series.grid_export_kw,color:"#e69f00",width:1.7,dash:[7,3]}],{includeZero:true,axisDigits:0,xLabel:"时间 (h)",yLabel:"功率 (kW)"});
    drawLineChart(root.querySelector("#summaryVoltageChart"),labels,[{label:"全网最低电压",values:voltageSeries.minimum,color:"#0072b2",width:1.9},{label:"最高非 Slack 电压",values:voltageSeries.maximumNonSlack,color:"#cc79a7",width:1.9},{label:`Slack Bus ${voltageSeries.slackId} 设定值`,values:voltageSeries.slack,color:"#7b8580",width:1.3,dash:[7,3]}],{min:0.9,max:1.1,axisDigits:3,xLabel:"时间 (h)",yLabel:"电压 (p.u.)",bands:[{min:0.95,max:1.05,color:"rgba(0,158,115,.07)"}]});
    drawLineChart(root.querySelector("#summaryHydrogenBalance"),labels,[{label:"产氢",values:result.hydrogen?.production_kgph||[],color:"#009e73",width:1.9},{label:"氢需求",values:result.hydrogen?.demand_kgph||[],color:"#d55e00",width:1.7,dash:[7,3]},{label:"储氢放出",values:result.hydrogen?.discharge_kgph||[],color:"#cc79a7",width:1.7,dash:[2,3]}],{includeZero:true,axisDigits:2,xLabel:"时间 (h)",yLabel:"氢流量 (kg h⁻¹)"});
  }else if(tab==="renewables"){
    const wind=renewableKind(result,scenario,"wind"),pv=renewableKind(result,scenario,"pv"),total=addSeries([wind.available,pv.available]);
    drawLineChart(root.querySelector("#renewableChart"),labels,[{label:"风电可用",values:wind.available,color:"#56b4e9"},{label:"风电使用（含外送）",values:wind.used,color:"#0072b2",dash:[7,3]},{label:"光伏可用",values:pv.available,color:"#e69f00"},{label:"光伏使用（含外送）",values:pv.used,color:"#d55e00",dash:[7,3]}],{includeZero:true,xLabel:"时间 (h)",yLabel:"功率 (kW)"});
    const curtailed=addSeries([wind.curtailed,pv.curtailed]);
    drawLineChart(root.querySelector("#couplingChart"),labels,[{values:total,color:"#31a875"},{values:result.series?.electrolyzer_power_kw||addSeries(Object.values(result.electrolyzers||{}).map((item)=>item.power_kw)),color:"#31b9c5"}],{includeZero:true,xRegions:trueRegions(curtailed.map((value)=>(finiteNumber(value)??0)>1e-6))});
    drawDonutChart(root.querySelector("#windUtilDonut"),[{value:wind.usedEnergy,color:"#2f8f68"},{value:wind.curtailedEnergy,color:"#d9a85d"}],{centerValue:wind.utilization,centerDigits:1,centerLabel:"利用率 %（含外送）"});
    drawDonutChart(root.querySelector("#pvUtilDonut"),[{value:pv.usedEnergy,color:"#c89545"},{value:pv.curtailedEnergy,color:"#e5d2ad"}],{centerValue:pv.utilization,centerDigits:1,centerLabel:"利用率 %（含外送）"});
    drawBarChart(root.querySelector("#renewableEnergyBars"),["Wind","PV","Total"],[{values:[wind.usedEnergy,pv.usedEnergy,wind.usedEnergy+pv.usedEnergy],color:"#2f8f68"},{values:[wind.curtailedEnergy,pv.curtailedEnergy,wind.curtailedEnergy+pv.curtailedEnergy],color:"#c89545"}],{includeZero:true,axisDigits:0});
  }else if(tab==="electrolyzers"){
    const colors=["#008b9b","#745bb8","#2389c9"];
    const entries=Object.entries(result.electrolyzers||{});
    const assets=entries.map(([id,item])=>electrolyzerInfo(result,scenario,id,item));
    drawLineChart(root.querySelector("#electrolyzerChart"),labels,entries.map(([id,item],index)=>({values:item.power_kw,color:colors[index%colors.length],width:2.1})),{includeZero:true});
    drawBarChart(root.querySelector("#elyEnergyBars"),assets.map(a=>a.id),[{values:assets.map(a=>sum(a.power)*stepHours(scenario)),color:"#218394"}],{includeZero:true,axisDigits:0,rotateLabels:false});
    drawBarChart(root.querySelector("#elyLoadBars"),assets.map(a=>a.id),[{values:assets.map(a=>a.loadFactor),color:"#685e9f"}],{includeZero:true,axisDigits:0,rotateLabels:false,max:100});
    drawLineChart(root.querySelector("#elyH2Chart"),labels,assets.map((a,index)=>({values:a.h2,color:colors[index%colors.length],width:2})),{includeZero:true,axisDigits:2});
    drawBarChart(root.querySelector("#elyRampBars"),assets.map(a=>a.id),[{label:"标准差",values:assets.map(a=>a.standardDeviation),color:"#218394"},{label:"最大爬坡",values:assets.map(a=>a.maximumRamp),color:"#c89545"}],{includeZero:true,axisDigits:0,rotateLabels:false});
  }else if(tab==="hydrogen"){
    const h=result.hydrogen||{};
    const limits=h.storage_limits_kg||{},min=finiteNumber(limits.min)??finiteNumber(limits.minimum)??finiteNumber(scenario.hydrogen?.storage_min_kg),max=finiteNumber(limits.max)??finiteNumber(limits.maximum)??finiteNumber(scenario.hydrogen?.storage_max_kg);
    drawLineChart(root.querySelector("#inventoryChart"),labels,[{values:h.inventory_kg,color:"#745bb8",width:2.4}],{bands:min!==null&&max!==null?[{min,max,color:"rgba(116,91,184,.13)"}]:[]});
    drawLineChart(root.querySelector("#hydrogenBalanceChart"),labels,[{values:h.production_kgph,color:"#218394",width:2.1},{values:h.demand_kgph,color:"#b9574f",width:1.9},{values:h.charge_kgph,color:"#685e9f",width:1.6},{values:h.discharge_kgph,color:"#c89545",width:1.6}],{includeZero:true,axisDigits:2});
    const dt=stepHours(scenario); const flowSegments=[{label:"直接供氢",value:sum(h.direct_kgph)*dt,color:"#218394"},{label:"充氢",value:sum(h.charge_kgph)*dt,color:"#685e9f"},{label:"放散",value:sum(h.vent_kgph)*dt,color:"#c89545"},{label:"短缺",value:sum(h.shortage_kgph)*dt,color:"#b9574f"}];
    drawDonutChart(root.querySelector("#hydrogenFlowDonut"),flowSegments,{centerValue:sum(h.production_kgph)*dt,centerDigits:1,centerLabel:"产氢 kg"});
    const fl=root.querySelector("#hydrogenFlowLegend"); if(fl) fl.innerHTML=flowSegments.filter(x=>x.value>1e-9).map(x=>`<span><i style="--legend:${x.color}"></i>${escapeHtml(x.label)} <b>${formatNumber(x.value,1)}</b></span>`).join("");
  }else if(tab==="grid"){
    const volts=voltageMap(result),loads=loadingMap(result),busIds=Object.keys(volts).sort((a,b)=>Number(a)-Number(b));
    const voltageSeries=voltageEnvelope(result,scenario);
    const order=new Map((scenario.branches||[]).map((item,index)=>[String(item.id),index])),lineIds=Object.keys(loads).sort((a,b)=>(order.get(a)??999)-(order.get(b)??999));
    const globalMin=finiteNumber(scenario.model?.validation_v_min_pu)??0.95,globalMax=finiteNumber(scenario.model?.validation_v_max_pu)??1.05;
    const rowLimits=busIds.map((id)=>{const bus=scenario.buses?.find((item)=>String(item.id)===String(id));const ownMin=finiteNumber(bus?.v_min_pu),ownMax=finiteNumber(bus?.v_max_pu);return {min:ownMin===null?globalMin:Math.max(globalMin,ownMin),max:ownMax===null?globalMax:Math.min(globalMax,ownMax)};});
    drawHeatmap(root.querySelector("#voltageHeatmap"),labels,busIds.map((id)=>`Bus ${id}`),busIds.map((id)=>volts[id]),{kind:"voltage",min:globalMin,max:globalMax,rowLimits});
    drawHeatmap(root.querySelector("#loadingHeatmap"),labels,lineIds,lineIds.map((id)=>loads[id]),{kind:"loading"});
    drawLineChart(root.querySelector("#gridVoltageEnvelope"),labels,[{label:"全网最低电压",values:voltageSeries.minimum,color:"#218394",width:2.2},{label:"最高非 Slack 电压",values:voltageSeries.maximumNonSlack,color:"#685e9f",width:2.2},{label:`Slack Bus ${voltageSeries.slackId} 设定值`,values:voltageSeries.slack,color:"#7b8580",width:1.3,dash:[7,3]}],{min:0.9,max:1.1,axisDigits:3,bands:[{min:globalMin,max:globalMax,color:"rgba(47,143,104,.08)"}]});
    const lossSeries=(result.ac_validation?.periods||[]).map(item=>finiteNumber(item?.loss_kw));
    drawLineChart(root.querySelector("#gridLossChart"),labels,[{values:lossSeries,color:"#c89545",width:2.2}],{includeZero:true,axisDigits:2});
    const maxLoadingPct=(finiteNumber(result.metrics?.ac_max_line_loading_pct)??0);
    const lowMargins=[], highMargins=[], slackId=String(scenario?.base?.slack_bus??1);
    busIds.forEach((id,index)=>(volts[id]||[]).forEach((raw)=>{const value=finiteNumber(raw);if(value===null)return;lowMargins.push(value-rowLimits[index].min);if(String(id)!==slackId)highMargins.push(rowLimits[index].max-value);}));
    const lowMargin=lowMargins.length?Math.min(...lowMargins)*100:null; const highMargin=highMargins.length?Math.min(...highMargins)*100:null;
    drawBarChart(root.querySelector("#gridSecurityBars"),["低压最小裕度","非Slack高压最小裕度","最大负载率"],[{values:[lowMargin,highMargin,maxLoadingPct],color:"#218394"}],{includeZero:true,axisDigits:1,rotateLabels:false});
  }
}

function reportSupplement(result, scenario) {
  const costs = Object.entries(result.cost_breakdown || {});
  const names = { grid_yuan:"购售电净费用",renewable_om_yuan:"新能源运维",electrolyzer_yuan:"电解槽费用",curtailment_yuan:"弃电惩罚",hydrogen_penalty_yuan:"氢约束惩罚" };
  const points = result.pareto?.pareto || [];
  const voltageSpec = voltageObjectiveSpec(result);
  return `<div class="analysis-grid report-supplement">
    <article class="card"><div class="card-head"><h2>成本分项 · 原始符号</h2></div><div class="card-body table-wrap"><table><thead><tr><th>项目</th><th>费用 (元)</th></tr></thead><tbody>${costs.map(([key,value])=>`<tr><th>${escapeHtml(names[key] || key)}</th><td>${formatNumber(value,2)}</td></tr>`).join("") || '<tr><td colspan="2">本次结果未提供成本明细</td></tr>'}</tbody></table><p>环形图表示费用绝对值占比；此表保留收入或负费用的原始符号。</p></div></article>
    <article class="card"><div class="card-head"><h2>调度边界</h2></div><div class="card-body table-wrap"><table><tbody><tr><th>步长</th><td>${formatNumber(stepHours(scenario),2)} h</td></tr><tr><th>时段数</th><td>${scenarioLabels(scenario).length}</td></tr><tr><th>网络规模</th><td>${scenario.buses?.length || 0} 节点 / ${scenario.branches?.length || 0} 支路</td></tr><tr><th>参考节点 (Slack)</th><td>${escapeHtml(scenario.base?.slack_bus ?? "—")}</td></tr><tr><th>电压校核边界</th><td>${formatNumber(scenario.model?.validation_v_min_pu,3)}–${formatNumber(scenario.model?.validation_v_max_pu,3)} p.u.</td></tr></tbody></table><p>参考节点电压是潮流边界，不是优化产生的响应值。</p></div></article>
    ${points.length ? `<article class="card wide"><div class="card-head"><h2>候选方案完整指标</h2></div><div class="card-body table-wrap"><table><thead><tr><th>方案</th><th>运行成本 (元)</th><th>弃电 (kWh)</th><th>电压偏差积分 (${escapeHtml(voltageSpec.unit)})</th><th>选择</th></tr></thead><tbody>${points.map((point)=>`<tr><th>${escapeHtml(point.id)}</th><td>${formatNumber(point.objectives?.dispatch_cost_yuan,2)}</td><td>${formatNumber(point.objectives?.curtailment_kwh,2)}</td><td>${formatNumber(voltageObjectiveValue(point.objectives),3)}</td><td>${point.id === result.pareto?.selected?.id ? "当前采用" : "候选"}</td></tr>`).join("")}</tbody></table><p>候选表使用搜索阶段目标；电压目标定义：${escapeHtml(voltageSpec.definition)}。当前方案经重算与网损闭合后的指标以总览为准。未执行重算的候选不能代替当前运行结果。</p></div></article>` : ""}
  </div>`;
}

// Reuse every analysis panel's data and renderer, independently of the selected
// tab. Freeze canvases into images only after fonts and drawing are complete.
async function openAnalysisReport(result, scenario, origin, trigger) {
  const dialog = document.createElement("dialog");
  dialog.className = "analysis-report-dialog";
  dialog.setAttribute("aria-labelledby", "analysisReportTitle");
  const created = new Date().toLocaleString("zh-CN", { timeZone:"Asia/Shanghai", hour12:false });
  dialog.innerHTML = `<header class="report-toolbar"><h2 id="analysisReportTitle">完整分析报告</h2><label><input type="checkbox" data-report-tables>打印逐时附表</label><button type="button" class="button primary" data-report-print disabled>正在生成图表…</button><button type="button" class="button" data-report-close>关闭</button></header>
    <article class="analysis-report"><header class="report-title"><p>源网氢协同优化 · 运行分析</p><h1>${escapeHtml(scenario.name || "调度分析报告")}</h1><dl><div><dt>运行 ID</dt><dd>${escapeHtml(result.run_id || "未入库")}</dd></div><div><dt>运行状态</dt><dd>${escapeHtml(result.status || "—")}</dd></div><div><dt>结果来源</dt><dd>${origin === "history" ? "运行档案 · 绑定场景快照" : "当前计算 · 绑定场景快照"}</dd></div><div><dt>报告时间</dt><dd>${escapeHtml(created)} (UTC+08:00)</dd></div></dl><p>本报告汇总所有分析栏目，不受当前标签页影响。数值来自本次运行结果，不重新求解；缺失字段显示为 —。AC 通过表示物理可行性，不表示全局最优，也不等同于现场实测验证。</p></header>
    <nav class="report-contents" aria-label="报告目录">${REPORT_SECTIONS.map(([key,title],index)=>`<button type="button" data-report-anchor="${key}">${index+1}. ${title}</button>`).join("")}<button type="button" data-report-anchor="technical">6. 运行信息与补充数据</button></nav>
    ${REPORT_SECTIONS.map(([key,title,render],index)=>`<section class="report-section" id="report-section-${key}" data-report-section="${key}"><h2 class="report-section-title">${index+1}. ${title}</h2>${render(result,scenario)}</section>`).join("")}
    <section class="report-section" id="report-section-technical"><h2 class="report-section-title">6. 运行信息与补充数据</h2>${reportSupplement(result,scenario)}${certificatePanel(result)}</section>
    <footer class="report-footer">源网氢协同优化调度平台 · 运行 ${escapeHtml(result.run_id || "未入库")} · 电量 kWh / 功率 kW / 氢质量 kg / 电压 p.u.</footer></article>`;
  // Avoid duplicate IDs alongside the original tab, including SVG paint refs.
  const idMap = new Map();
  dialog.querySelectorAll(".analysis-report [id]").forEach((element)=>{
    if(element.id.startsWith("report-section-")) return;
    idMap.set(element.id, `report-${element.id}`);
    element.id = `report-${element.id}`;
  });
  dialog.querySelectorAll(".analysis-report *").forEach((element)=>{
    ["aria-describedby", "aria-labelledby", "fill"].forEach((name)=>{
      const value=element.getAttribute(name); if(!value) return;
      const replaced=name === "fill" ? value.replace(/url\(#([^)]*)\)/g,(_,id)=>`url(#${idMap.get(id)||id})`) : value.split(" ").map((id)=>idMap.get(id)||id).join(" ");
      element.setAttribute(name,replaced);
    });
  });
  document.body.append(dialog);
  const closeReport = () => dialog.close();
  dialog.addEventListener("close",()=>{ dialog.remove(); trigger?.focus({preventScroll:true}); },{once:true});
  dialog.querySelector("[data-report-close]").addEventListener("click",closeReport);
  dialog.querySelectorAll("[data-report-anchor]").forEach((button)=>button.addEventListener("click",()=>{
    dialog.querySelector(`#report-section-${button.dataset.reportAnchor}`)?.scrollIntoView({block:"start",behavior:"instant"});
  }));
  dialog.querySelector("[data-report-tables]").addEventListener("change",(event)=>{
    const include=event.target.checked;
    dialog.classList.toggle("include-report-tables",include);
    dialog.querySelectorAll(".disclosure").forEach((details)=>{details.open=include;});
  });
  dialog.showModal();
  try {
    await document.fonts?.ready;
    await new Promise((resolve)=>requestAnimationFrame(resolve));
    if(!dialog.isConnected) return;
    for (const [key] of REPORT_SECTIONS) {
      const section=dialog.querySelector(`[data-report-section="${key}"]`);
      const scoped={querySelector:(selector)=>section.querySelector(selector.replace(/^#/,"#report-"))};
      drawPanel(scoped,result,scenario,key);
    }
    // Print wide matrices in readable time blocks, repeating object labels.
    dialog.querySelectorAll(".heatmap-wrap + .heatmap-scale + div .table-wrap").forEach((wrap)=>{
      const table=wrap.querySelector("table"); if(!table) return;
      const rows=[...table.rows]; const columns=rows[0]?.cells.length||0;
      if(columns <= 9) return;
      wrap.innerHTML="";
      for(let start=1;start<columns;start+=8){
        const chunk=table.cloneNode(false);
        if(table.caption) chunk.append(table.caption.cloneNode(true));
        const head=document.createElement("thead"),body=document.createElement("tbody");
        rows.forEach((row,index)=>{
          const clone=document.createElement("tr"); clone.append(row.cells[0].cloneNode(true));
          for(let column=start;column<Math.min(columns,start+8);column++) clone.append(row.cells[column].cloneNode(true));
          (index===0?head:body).append(clone);
        });
        chunk.append(head,body); wrap.append(chunk);
      }
    });
    dialog.querySelectorAll(".accounting-definition").forEach((details)=>{details.open=true;});
    const decodes=[];
    dialog.querySelectorAll("canvas").forEach((canvas)=>{
      const image=document.createElement("img"); image.className=`${canvas.className} report-chart-image`;
      image.alt=canvas.getAttribute("aria-label") || canvas.closest(".card")?.querySelector("h2")?.textContent || "运行数据图表";
      image.width=canvas.width; image.height=canvas.height; image.src=canvas.toDataURL("image/png");
      canvas.replaceWith(image); if(image.decode) decodes.push(image.decode());
    });
    await Promise.all(decodes);
    if(!dialog.isConnected) return;
    const button=dialog.querySelector("[data-report-print]");
    button.disabled=false; button.textContent="打印 / 保存 PDF";
    button.addEventListener("click",()=>{
      document.body.classList.add("printing-analysis-report");
      const finish=()=>document.body.classList.remove("printing-analysis-report");
      window.addEventListener("afterprint",finish,{once:true});
      try { window.print(); } finally { finish(); }
    });
  } catch(error) {
    dialog.close(); announceError(`报告生成失败：${error.message}`);
  }
}

async function downloadResult(result, format) {
  if (!result.run_id) return;
  try { const file=await api.downloadRun(result.run_id,format); downloadBlob(file.blob,file.filename,file.blob.type); }
  catch(error){ announceError(`下载失败：${error.message}`); }
}

function infeasiblePanel(result, study) {
  const issues = networkBaselineIssues(result);
  const rows = issues.map((row) => `<tr><th scope="row">${escapeHtml(row.label ?? "—")}</th>
    <td>${escapeHtml(row.ac_min_voltage_bus ?? "—")}</td><td>${formatNumber(row.ac_min_voltage_pu, 4)}</td><td>${formatNumber(row.validation_v_min_pu, 4)}</td>
    <td>${escapeHtml(row.linear_min_voltage_bus ?? "—")}</td><td>${formatNumber(row.linear_min_voltage_pu, 4)}</td><td>${formatNumber(row.planning_v_min_pu, 4)}</td></tr>`).join("");
  return `<article class="card" style="margin-bottom:14px"><div class="card-head"><h2>未生成可行调度</h2></div><div class="card-body">
    <p>${escapeHtml(dispatchDiagnostic(result))}</p>
    ${rows ? `<div class="table-wrap"><table aria-label="停机参考潮流"><caption>电解槽与压缩机停机时的潮流校核</caption>
      <thead><tr><th scope="col">时段</th><th scope="col">AC 最低点</th><th scope="col">AC 最低电压 (p.u.)</th><th scope="col">AC 下限 (p.u.)</th>
      <th scope="col">规划最低点</th><th scope="col">规划最低电压 (p.u.)</th><th scope="col">规划下限 (p.u.)</th></tr></thead><tbody>${rows}</tbody></table></div>` : ""}
    ${study ? `<form id="slackVoltageStudy">
      <div class="form-grid"><label>仿真参考电压 (p.u.) <input name="voltage" type="number" inputmode="decimal" min="${study.current}" max="${study.upper}" step="any" value="${study.initial}" required aria-describedby="slackVoltageStudyHelp"></label></div>
      <p id="slackVoltageStudyHelp">参考节点 ${escapeHtml(study.bus)} 当前设定 ${formatNumber(study.current, 3)} p.u.。试算沿用原风光、负荷和各项限值，通过 AC 校核后载入试算场景。</p>
      <div class="form-footer"><button class="button primary" type="submit">沿用原预测试算</button></div>
      <p id="slackVoltageStudyStatus" role="status"></p>
    </form>` : ""}
  </div></article>`;
}

async function runSlackVoltageStudy(event, result, study) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  const status = form.querySelector("[role=status]");
  const reference = form.elements.voltage.valueAsNumber;
  if (button.disabled) return;
  if (!Number.isFinite(reference) || reference <= study.current || reference > study.upper) {
    status.textContent = `试算值应大于 ${study.current} 且不超过 ${study.upper} p.u.。`;
    return;
  }
  button.disabled = true;
  status.textContent = "正在读取原运行的场景与预测…";
  try {
    const { request } = await api.getRun(result.run_id);
    if (!request?.scenario?.model || !request.forecast || !request.options) {
      throw new Error("原运行缺少完整场景、预测或求解参数。");
    }
    const scenario = {
      ...request.scenario,
      model: { ...request.scenario.model, slack_voltage_pu: reference },
    };
    const validation = await api.validateScenario(scenario);
    if (validation.valid === false || validation.errors?.length) {
      throw new Error(validation.errors?.[0]?.message || "试算场景校验未通过。");
    }
    status.textContent = "正在求解并进行 AC 潮流校核…";
    const trial = await api.optimize(scenario, request.options, request.forecast, {
      onProgress: (progress) => {
        if (progress?.stage_label) status.textContent = progress.stage_label;
      },
    });
    const passed = trial.ac_validation?.passed === true
      && (isExecutableResult(trial) || trial.status === "PRELIMINARY_AC_FEASIBLE");
    if (!passed) {
      status.textContent = `${dispatchDiagnostic(trial)}${trial.run_id ? ` 试算运行 ID ${trial.run_id}` : ""}`;
      return;
    }
    const current = store.get();
    if (current.result !== result || !form.isConnected) return;
    store.set({
      scenario,
      scenarioMeta: { id: null, name: `参考电压 ${formatNumber(reference, 3)} p.u. · 仿真试算`, is_builtin: false },
      validation,
      forecastHistory: current.resultOrigin === "history" ? null : current.forecastHistory,
      forecastResult: request.forecast,
      dayAheadPlan: trial,
      result: trial,
      resultScenario: scenario,
      resultOrigin: "new",
      runArchiveMeta: null,
      multiscaleResult: null,
      realtimeResult: null,
      runState: { status: "DONE", message: "参考电压试算通过 AC 校核" },
    }, "reference-voltage-study");
    toast("参考电压试算通过 AC 校核，已载入试算场景。", "success");
  } catch (error) {
    status.textContent = `试算失败。${error.message}`;
  } finally {
    button.disabled = false;
  }
}

export function renderResults(root, state) {
  if (!["summary", "renewables", "electrolyzers", "hydrogen", "grid"].includes(activeTab)) activeTab = "summary";
  const result=state.result;
  const scenario=state.resultOrigin==="history" ? state.resultScenario : (state.resultScenario||state.scenario);
  if(!result){root.innerHTML=`<header class="page-header"><div class="page-header-copy"><p class="eyebrow">RESULT ANALYSIS</p><h2>结果分析</h2><p>新能源 制氢 储氢 配电网运行结果</p></div></header><article class="card">${noResult()}</article>`;return;}
  if(!scenario){root.innerHTML=`<header class="page-header"><div class="page-header-copy"><p class="eyebrow">RESULT ANALYSIS</p><h2>结果分析不可用</h2><p>档案缺少与本次结果绑定的场景快照</p></div></header><article class="card"><div class="notice danger">为避免将历史结果错误映射到当前拓扑，节点、支路和时序图已禁用。仍可回到运行档案下载原始 JSON 复现包。</div><div class="form-footer"><a class="button primary" href="#/history">返回运行档案</a></div></article>`;return;}
  const executable=isExecutableResult(result),m=result.metrics||{};
  if(!hasDispatchSeries(result)){
    const study = slackVoltageStudy(result, scenario);
    root.innerHTML=`<header class="page-header"><div class="page-header-copy"><p class="eyebrow">RESULT DIAGNOSTIC</p><h2>运行诊断</h2><p>运行 ${escapeHtml(result.run_id||"未入库")} 没有可分析的逐时调度解。</p></div><div class="page-actions"><button id="printResult" class="button" type="button">打印诊断</button><button id="downloadResultJson" class="button" type="button" ${result.run_id?"":"disabled"}>JSON 复现包</button></div></header>
      ${infeasiblePanel(result, study)}
      ${certificatePanel(result)}`;
    root.querySelector("#slackVoltageStudy")?.addEventListener("submit", (event) => runSlackVoltageStudy(event, result, study));
    root.querySelector("#printResult")?.addEventListener("click",()=>window.print());
    root.querySelector("#downloadResultJson")?.addEventListener("click",()=>downloadResult(result,"json"));
    return;
  }
  root.innerHTML=`<header class="page-header"><div class="page-header-copy"><p class="eyebrow">RESULT ANALYSIS · ${escapeHtml(state.resultOrigin==="history"?"ARCHIVED RUN":"NEW COMPUTATION")}</p><h2>优化结果</h2><p>消纳 制氢 储氢 电网安全</p></div><div class="page-actions"><a class="button quiet" href="#/history">技术详情</a><button id="printResult" class="button" type="button">打印报告</button><button id="downloadResultCsv" class="button" type="button" ${result.run_id?"":"disabled"}>CSV</button><button id="downloadResultJson" class="button" type="button" ${result.run_id?"":"disabled"}>JSON</button></div></header>
    <div class="result-verdict ${executable?"pass":"fail"}"><div><span>${executable?"PHYSICALLY VALIDATED":"REQUIRES REVIEW"}</span><strong>${executable?"方案通过 AC 物理校核":"方案未满足当前可执行口径"}</strong></div><p>运行 ${escapeHtml(result.run_id||"未入库")} · ${escapeHtml(result.status||"UNKNOWN")}</p></div>
    <section class="kpi-grid result-kpis" style="margin-bottom:18px">${kpi("运行成本",result.pareto?.selected?.validated_after_ac_loss_closure?.dispatch_cost_yuan ?? result.pareto?.selected?.objectives?.dispatch_cost_yuan ?? m.dispatch_cost_yuan ?? m.objective_yuan,"元",0,"当前运行方案")}${kpi("弃风弃光",result.pareto?.selected?.validated_after_ac_loss_closure?.curtailment_kwh ?? result.pareto?.selected?.objectives?.curtailment_kwh ?? m.multiobjective?.curtailment_kwh,"kWh",1,"新能源消纳")}${kpi("氢气产量",m.hydrogen_production_kg,"kg",1,"ALK + PEM")}${kpi("最低节点电压",m.ac_voltage_min_pu,"p.u.",4,"独立 AC 校核")}</section>
    <div class="tabs result-tabs" role="tablist" aria-label="结果分析主题">${[["summary","总览"],["renewables","新能源"],["electrolyzers","电解槽"],["hydrogen","氢能链"],["grid","电网安全"]].map(([id,label])=>`<button class="tab-button" type="button" data-result-tab="${id}" role="tab" aria-selected="${activeTab===id}">${label}</button>`).join("")}</div>
    <div class="tab-panel">${panel(result,scenario)}</div>`;
  root.querySelectorAll("[data-result-tab]").forEach((button)=>button.addEventListener("click",()=>{activeTab=button.dataset.resultTab;import("./state.js").then(({store})=>store.set({},"result-tab"));}));
  root.querySelector("#printResult")?.addEventListener("click",(event)=>openAnalysisReport(result,scenario,state.resultOrigin,event.currentTarget));
  root.querySelector("#downloadResultJson")?.addEventListener("click",()=>downloadResult(result,"json"));
  root.querySelector("#downloadResultCsv")?.addEventListener("click",()=>downloadResult(result,"csv"));
  requestAnimationFrame(()=>drawPanel(root,result,scenario));
}
