"use strict";

import { api } from "./api.js";
import { announceError, escapeHtml, finiteNumber, formatNumber, operationProgressMarkup, store, syncOperationProgress, toast } from "./state.js";

const STRUCTURE_SCHEMES = [
  ["HYBRID", "ALK + PEM"],
  ["ALK_ONLY", "仅 ALK"],
  ["PEM_ONLY", "仅 PEM"],
  ["NO_ELECTROLYZER", "无电解槽"],
  ["BATTERY_STORAGE", "锂电对照"],
];
const FLEX_SCHEMES = ["HYBRID", "ALK_ONLY", "PEM_ONLY"];

const SCHEME_COLORS = {
  HYBRID: "#447da7",
  ALK_ONLY: "#529b86",
  PEM_ONLY: "#a77c35",
  NO_ELECTROLYZER: "#8d80b8",
  BATTERY_STORAGE: "#c27463",
};

const ENGINEERING_METRICS = [
  { key: "renewable_utilization_pct", panel: "a", eyebrow: "RENEWABLE", title: "新能源利用率（含外送）", unit: "%", axisDigits: 2, valueDigits: 2, minPad: 0.12, padRatio: 0.28, clampMin: 0, clampMax: 100 },
  { key: "curtailment_kwh", panel: "b", eyebrow: "CURTAILMENT", title: "弃风弃光", unit: "kWh", axisDigits: 0, valueDigits: 0, minPad: 50, padRatio: 0.18, clampMin: 0 },
  { key: "ac_voltage_min_pu", panel: "c", eyebrow: "GRID SAFETY", title: "最低节点电压", unit: "p.u.", axisDigits: 3, valueDigits: 3, minPad: 0.002, padRatio: 0.32 },
  { key: "grid_import_kwh", panel: "d", eyebrow: "GRID IMPORT", title: "外购电量", unit: "kWh", axisDigits: 0, valueDigits: 0, minPad: 250, padRatio: 0.2, clampMin: 0 },
  { key: "hydrogen_production_kg", panel: "e", eyebrow: "HYDROGEN", title: "产氢量", unit: "kg", axisDigits: 0, valueDigits: 1, minPad: 5, padRatio: 0.22, service: "hydrogen" },
  { key: "ac_max_line_loading_pct", panel: "f", eyebrow: "LINE LOADING", title: "最大线路负载率", unit: "%", axisDigits: 1, valueDigits: 1, minPad: 0.5, padRatio: 0.28, clampMin: 0 },
];

let comparisonRunning = false;
let flexibilityRunning = false;
let flexibilityExpanded = false;
let comparisonProgress = null;
let flexibilityProgress = null;
let comparisonProgressTimer = null;
let flexibilityProgressTimer = null;

function stopProgressTimer(kind) {
  const key = kind === "comparison" ? "comparisonProgressTimer" : "flexibilityProgressTimer";
  const timer = kind === "comparison" ? comparisonProgressTimer : flexibilityProgressTimer;
  if (timer !== null) window.clearInterval(timer);
  if (key === "comparisonProgressTimer") comparisonProgressTimer = null;
  else flexibilityProgressTimer = null;
}

function startProgress(kind, stageLabel) {
  const snapshot = {
    state: "running",
    stage: "client_preflight",
    stage_label: stageLabel,
    percent: null,
    completed_units: null,
    total_units: null,
    client_pending: true,
    _client_started_ms: Date.now(),
  };
  if (kind === "comparison") comparisonProgress = snapshot;
  else flexibilityProgress = snapshot;
  stopProgressTimer(kind);
  const tick = () => {
    if (!String(window.location.hash || "").includes("comparison")) { stopProgressTimer(kind); return; }
    const current = kind === "comparison" ? comparisonProgress : flexibilityProgress;
    syncOperationProgress(document, `${kind}-calculation`, current, { unitLabel: kind === "comparison" ? "方案" : "方案" });
  };
  const timer = window.setInterval(tick, 1000);
  if (kind === "comparison") comparisonProgressTimer = timer;
  else flexibilityProgressTimer = timer;
}

function updateComparisonProgress(snapshot) {
  comparisonProgress = {
    ...comparisonProgress,
    ...snapshot,
    client_pending: snapshot?.client_pending === true,
    active_variant: snapshot?.active_variant ? schemeName(snapshot.active_variant) : comparisonProgress?.active_variant,
    _client_started_ms: comparisonProgress?._client_started_ms ?? Date.now(),
  };
  syncOperationProgress(document, "comparison-calculation", comparisonProgress, { unitLabel: "方案" });
}

function failProgress(kind, message) {
  stopProgressTimer(kind);
  const current = kind === "comparison" ? comparisonProgress : flexibilityProgress;
  const failed = current?.state === "failed" && current?.client_pending === false
    ? current
    : { ...current, state: "failed", stage: "failed", stage_label: `计算中止：${message}`, percent: null, client_pending: true };
  if (kind === "comparison") comparisonProgress = failed;
  else flexibilityProgress = failed;
}

function clearProgress(kind) {
  stopProgressTimer(kind);
  if (kind === "comparison") comparisonProgress = null;
  else flexibilityProgress = null;
}

function retireComparisonProgress(delayMs = 1400) {
  stopProgressTimer("comparison");
  const completed = comparisonProgress;
  window.setTimeout(() => {
    if (comparisonProgress !== completed) return;
    comparisonProgress = null;
    if (String(window.location.hash || "").includes("comparison")) renderComparison(document.querySelector("#pageRoot"), store.get());
  }, delayMs);
}

function metric(value, digits = 1, unit = "") {
  const number = finiteNumber(value);
  return number === null ? "—" : `${formatNumber(number, digits)}${unit ? ` ${unit}` : ""}`;
}

function statusClass(status, acPassed) {
  if (acPassed === true) return "success";
  return /FAILED|ERROR|INFEASIBLE|INVALID|UNAVAILABLE/i.test(String(status || "")) ? "danger" : "warning";
}

function schemeName(id) {
  return STRUCTURE_SCHEMES.find(([scheme]) => scheme === id)?.[1] || id;
}

function orderedRows(payload) {
  const byScheme = new Map((payload?.schemes || []).map((row) => [row.scheme, row]));
  return STRUCTURE_SCHEMES.map(([scheme]) => byScheme.get(scheme)).filter(Boolean);
}

function providesHydrogen(row) {
  return !["NO_ELECTROLYZER", "BATTERY_STORAGE"].includes(row?.scheme);
}

function metricValue(row, descriptor) {
  if (descriptor.service === "hydrogen" && !providesHydrogen(row)) return null;
  return finiteNumber(row?.summary?.[descriptor.key]);
}

function axisRange(values, descriptor) {
  const numeric = values.map(finiteNumber).filter((value) => value !== null);
  if (!numeric.length) return { min: 0, max: 1, allZero: false, empty: true };
  const allZero = numeric.every((value) => Math.abs(value) < 1e-12);
  if (allZero) return { min: 0, max: 0, allZero: true, empty: false };
  let low = Math.min(...numeric);
  let high = Math.max(...numeric);
  const observedLow = low;
  const observedHigh = high;
  const baseSpan = Math.max(high - low, Math.max(Math.abs(high), 1) * 0.01);
  const pad = Math.max(descriptor.minPad, baseSpan * descriptor.padRatio);
  const includesZero = low <= 0;
  low = includesZero ? 0 : low - pad;
  high += pad;
  // Keep conventional physical bounds for valid data, but never clip an
  // out-of-range result: a violated engineering limit must remain visible.
  if (descriptor.clampMin !== undefined && observedLow >= descriptor.clampMin) low = Math.max(descriptor.clampMin, low);
  if (descriptor.clampMax !== undefined && observedHigh <= descriptor.clampMax) high = Math.min(descriptor.clampMax, high);
  if (high <= low) {
    const fallbackPad = Math.max(descriptor.minPad, Math.abs(low || 1) * 0.02);
    low -= fallbackPad;
    high += fallbackPad;
    if (descriptor.clampMin !== undefined && observedLow >= descriptor.clampMin) low = Math.max(descriptor.clampMin, low);
    if (descriptor.clampMax !== undefined && observedHigh <= descriptor.clampMax) high = Math.min(descriptor.clampMax, high);
  }
  return { min: low, max: high, allZero: false, empty: false };
}

function cssColor(canvas, name, fallback) {
  return getComputedStyle(canvas).getPropertyValue(name).trim() || fallback;
}

function setupMetricCanvas(canvas) {
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(240, Math.round(rect.width || canvas.parentElement?.clientWidth || 460));
  const height = Math.max(250, Math.round(rect.height || 300));
  const scale = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const context = canvas.getContext("2d");
  context.setTransform(scale, 0, 0, scale, 0, 0);
  return { context, width, height };
}

function drawSchemeMetric(canvas, rows, descriptor) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawSchemeMetric(canvas, rows, descriptor);
  const { context: ctx, width, height } = setupMetricCanvas(canvas);
  const ink = cssColor(canvas, "--nature-ink", "#202124");
  const muted = cssColor(canvas, "--nature-muted", "#5f6368");
  const line = cssColor(canvas, "--nature-line", "#d9dbd7");
  const surface = cssColor(canvas, "--bg-elevated", "#ffffff");
  const font = getComputedStyle(canvas).getPropertyValue("--font-sans").trim() || 'Arial, "Microsoft YaHei", sans-serif';
  const values = rows.map((row) => metricValue(row, descriptor));
  const range = axisRange(values, descriptor);
  if (width < 420) {
    // Narrow charts become horizontal, directly-labelled rows rather than
    // squeezing five names into tiny column labels.
    ctx.fillStyle=surface; ctx.fillRect(0,0,width,height);
    rows.forEach((row,index)=>{
      const y=22+index*44, value=values[index];
      ctx.fillStyle=ink; ctx.font=`14px ${font}`; ctx.textAlign="left"; ctx.textBaseline="middle";
      ctx.fillText(schemeName(row.scheme),12,y);
      ctx.textAlign="right"; ctx.font=`600 14px ${font}`;
      ctx.fillText(value===null?"N/A":`${formatNumber(value,descriptor.valueDigits)} ${descriptor.unit}`,width-12,y);
      const left=12,right=width-12,span=range.max-range.min;
      ctx.strokeStyle=line; ctx.lineWidth=1; ctx.beginPath(); ctx.moveTo(left,y+17); ctx.lineTo(right,y+17); ctx.stroke();
      if(value!==null && !range.allZero && span>0){
        const end=left+Math.max(0,Math.min(1,(value-range.min)/span))*(right-left);
        ctx.strokeStyle=SCHEME_COLORS[row.scheme]||ink;ctx.lineWidth=5;ctx.beginPath();ctx.moveTo(left,y+17);ctx.lineTo(end,y+17);ctx.stroke();
      }
    });
    ctx.fillStyle=muted;ctx.font=`12px ${font}`;ctx.textAlign="center";ctx.textBaseline="middle";
    if(range.allZero || range.empty) ctx.fillText(range.empty?"暂无可比数据":`适用方案均为 0 ${descriptor.unit}`,width/2,height-25);
    else {
      for(let tick=0;tick<3;tick++){
        ctx.textAlign=tick===0?"left":tick===2?"right":"center";
        ctx.fillText(formatNumber(range.min+(range.max-range.min)*tick/2,descriptor.axisDigits),12+(width-24)*tick/2,height-42);
      }
      ctx.textAlign="center";ctx.fillText(`${range.min>0?"局部横轴 · ":"横轴 · "}${descriptor.unit}`,width/2,height-20);
    }
    canvas.dataset.chartReady="true";
    return;
  }
  const margin = { left: width < 400 ? 62 : 80, right: 16, top: 32, bottom: 68 };
  const plotWidth = width - margin.left - margin.right;
  const plotHeight = height - margin.top - margin.bottom;
  const bottom = margin.top + plotHeight;
  const groupWidth = plotWidth / Math.max(1, rows.length);

  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = surface;
  ctx.fillRect(0, 0, width, height);
  ctx.textBaseline = "middle";

  const drawAxisLabels = () => {
    rows.forEach((row, index) => {
      const center = margin.left + groupWidth * (index + 0.5);
      ctx.fillStyle = muted;
      ctx.font = `${width < 400 ? 11 : 13}px ${font}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      const label = { HYBRID: ["ALK", "+ PEM"], ALK_ONLY: ["仅 ALK"], PEM_ONLY: ["仅 PEM"], NO_ELECTROLYZER: ["无电解槽"], BATTERY_STORAGE: ["锂电对照"] }[row.scheme] || [schemeName(row.scheme)];
      label.forEach((part, lineIndex) => ctx.fillText(part, center, bottom + 14 + lineIndex * 17));
    });
    ctx.save();
    ctx.translate(13, margin.top + plotHeight / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.fillStyle = muted;
    ctx.font = `13px ${font}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText(descriptor.unit, 0, 0);
    ctx.restore();
  };

  if (range.empty) {
    ctx.fillStyle = muted;
    ctx.font = `16px ${font}`;
    ctx.textAlign = "center";
    ctx.fillText("暂无可比数据", margin.left + plotWidth / 2, margin.top + plotHeight / 2);
    drawAxisLabels();
    canvas.dataset.chartReady = "true";
    return;
  }

  if (range.allZero) {
    ctx.strokeStyle = ink;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(margin.left, margin.top);
    ctx.lineTo(margin.left, bottom);
    ctx.lineTo(width - margin.right, bottom);
    ctx.stroke();
    ctx.fillStyle = ink;
    ctx.font = `13px ${font}`;
    ctx.textAlign = "right";
    ctx.fillText("0", margin.left - 8, bottom);
    rows.forEach((row, index) => {
      const center = margin.left + groupWidth * (index + 0.5);
      if (values[index] === null) {
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = line;
        ctx.strokeRect(center - 14, bottom - 14, 28, 14);
        ctx.restore();
        ctx.fillStyle = muted;
        ctx.font = `600 13px ${font}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.fillText("N/A", center, bottom - 18);
      } else {
        ctx.fillStyle = SCHEME_COLORS[row.scheme] || ink;
        ctx.beginPath();
        ctx.arc(center, bottom - 1.5, 3, 0, Math.PI * 2);
        ctx.fill();
      }
    });
    ctx.fillStyle = muted;
    ctx.font = `600 ${width < 400 ? 14 : 17}px ${font}`;
    ctx.textAlign = "center";
    const zeroMessage = descriptor.key === "curtailment_kwh" && values.every((value) => value === 0)
      ? "五方案弃电均为 0 kWh"
      : `适用方案均为 0 ${descriptor.unit}`;
    ctx.fillText(zeroMessage, margin.left + plotWidth / 2, margin.top + plotHeight * 0.48);
    drawAxisLabels();
    canvas.dataset.chartReady = "true";
    return;
  }

  const span = Math.max(1e-12, range.max - range.min);
  const yAt = (value) => margin.top + (range.max - value) * plotHeight / span;
  for (let tick = 0; tick <= 4; tick += 1) {
    const value = range.min + span * tick / 4;
    const y = yAt(value);
    ctx.save();
    ctx.globalAlpha = tick === 0 ? 1 : 0.68;
    ctx.strokeStyle = tick === 0 ? ink : line;
    ctx.lineWidth = tick === 0 ? 1 : 0.75;
    ctx.beginPath();
    ctx.moveTo(margin.left, y);
    ctx.lineTo(width - margin.right, y);
    ctx.stroke();
    ctx.restore();
    ctx.fillStyle = muted;
    ctx.font = `13px ${font}`;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(formatNumber(value, descriptor.axisDigits), margin.left - 8, y);
  }
  ctx.strokeStyle = ink;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(margin.left, margin.top);
  ctx.lineTo(margin.left, bottom);
  ctx.stroke();

  if (range.min > 0) {
    ctx.strokeStyle = ink;
    ctx.lineWidth = 1.1;
    ctx.beginPath();
    ctx.moveTo(margin.left - 4, bottom - 7);
    ctx.lineTo(margin.left + 1, bottom - 2);
    ctx.moveTo(margin.left + 1, bottom - 7);
    ctx.lineTo(margin.left + 6, bottom - 2);
    ctx.stroke();
  }

  rows.forEach((row, index) => {
    const value = values[index];
    const center = margin.left + groupWidth * (index + 0.5);
    const barWidth = Math.max(18, Math.min(44, groupWidth * 0.5));
    if (value === null) {
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = line;
      ctx.strokeRect(center - barWidth / 2, bottom - 16, barWidth, 16);
      ctx.restore();
      ctx.fillStyle = muted;
      ctx.font = `600 13px ${font}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.fillText("N/A", center, bottom - 20);
      return;
    }
    const y = yAt(value);
    ctx.fillStyle = SCHEME_COLORS[row.scheme] || ink;
    ctx.fillRect(center - barWidth / 2, y, barWidth, Math.max(1.5, bottom - y));
    ctx.fillStyle = ink;
    ctx.font = `600 ${width < 400 ? 11 : 14}px ${font}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "bottom";
    ctx.fillText(formatNumber(value, descriptor.valueDigits), center, Math.max(margin.top + 10, y - 4));
  });

  drawAxisLabels();
  canvas.dataset.chartReady = "true";
}

function schemeLegend() {
  return `<div class="engineering-scheme-key" aria-label="方案颜色图例">${STRUCTURE_SCHEMES.map(([scheme, label]) => `<span><i style="--scheme:${SCHEME_COLORS[scheme]}"></i>${escapeHtml(label)}</span>`).join("")}</div>`;
}

function roleBoundaryNote(engineering = {}, rows = []) {
  const hydrogen = engineering.installed_hydrogen_system || {};
  const battery = engineering.battery_reference || {};
  return `<details class="comparison-role-note">
    <summary><strong>设备配置与计算条件</strong><span>ALK + PEM / 单技术 / 无电解槽 / 4 h 锂电储能</span><b>展开</b></summary>
    <div class="comparison-role-facts">
      <span><small>氢库存损失</small><b>${metric(hydrogen.inventory_loss_pct_per_day, 2, "%/d")}</b></span>
      <span><small>氢产品自治</small><b>${metric(hydrogen.product_autonomy_hours, 1, "h")}</b></span>
      <span><small>锂电往返效率</small><b>${metric(finiteNumber(battery.roundtrip_efficiency) === null ? null : battery.roundtrip_efficiency * 100, 0, "%")}</b></span>
      <span><small>锂电自放电</small><b>${metric(battery.self_discharge_pct_per_day, 2, "%/d")}</b></span>
      <span><small>锂电日历寿命</small><b>${metric(battery.calendar_life_years, 0, "a")}</b></span>
    </div>
    <p class="engineering-table-note">单技术方案将期末储氢下限设为物理库存下限；只有原期末要求更高时才构成放宽，协同方案保留原要求。请对照下表的实际储量边界；边界不同时，外购电与产氢差异不能直接解释为同等供氢和储备条件下的优劣。</p>
    <div class="flex-matrix-wrap"><table class="flex-matrix"><thead><tr><th>方案</th><th>初始库存</th><th>期末库存下限</th><th>实际期末库存</th></tr></thead><tbody>${rows.map((row)=>{
      const boundary = row.meta?.hydrogen_boundary;
      const service = providesHydrogen(row);
      const finalInventory = row.visual?.hydrogen?.inventory_kg?.at(-1);
      const archivedBoundary = (value) => service ? finiteNumber(value) === null ? "旧档案未记录" : metric(value,1,"kg") : "N/A";
      return `<tr><th>${escapeHtml(schemeName(row.scheme))}</th><td>${archivedBoundary(boundary?.initial_inventory_kg)}</td><td>${archivedBoundary(boundary?.terminal_min_kg)}</td><td>${service ? metric(finalInventory,1,"kg") : "N/A"}</td></tr>`;
    }).join("")}</tbody></table></div>
  </details>`;
}

function flexibilityView(payload) {
  const byScheme = new Map((payload?.schemes || []).map((row) => [row.scheme, row]));
  const rows = FLEX_SCHEMES.map((scheme) => byScheme.get(scheme)).filter(Boolean);
  if (!rows.length) return `<div class="supplement-empty">尚未运行等成本柔性实验</div>`;
  const tableRows = rows.map((row) => {
    const summary = row.equal_budget || {};
    const response = row.response || {};
    const settling = finiteNumber(response.settling_seconds_95);
    return `<tr>
      <td><span class="scheme-dot" style="--scheme:${SCHEME_COLORS[row.scheme]}"></span><b>${escapeHtml(schemeName(row.scheme))}</b></td>
      <td>${metric(summary.renewable_utilization_pct, 2, "%")}</td>
      <td>${metric(summary.curtailment_kwh, 0, "kWh")}</td>
      <td>${metric(response.one_second_absorption_pct, 1, "%")}</td>
      <td>${settling === null || settling < 0 ? "> 3600 s" : metric(settling, 0, "s")}</td>
      <td>${metric(summary.objective_yuan, 0, "元")}</td>
      <td>${metric(summary.hydrogen_production_kg, 1, "kg")}</td>
      <td><span class="status-chip ${statusClass(summary.status, summary.ac_passed)}">${summary.ac_passed === true ? "AC PASS" : escapeHtml(summary.status || "—")}</span></td>
    </tr>`;
  }).join("");
  return `<div class="supplement-result">
    <div class="supplement-meta"><span>成本上限 <b>${metric(payload.common_cost_budget_yuan, 0, "元")}</b></span><span>新能源压力 <b>× ${formatNumber(payload.renewable_scale, 2)}</b></span><span>扰动 <b>+15%</b></span></div>
    <div class="flex-matrix-wrap supplement-matrix"><table class="flex-matrix"><thead><tr><th>结构</th><th>新能源利用率（含外送）</th><th>弃风弃光</th><th>1 s 吸收</th><th>95% 响应</th><th>运行成本</th><th>产氢</th><th>AC 校核</th></tr></thead><tbody>${tableRows}</tbody></table></div>
  </div>`;
}

function metricFigure(descriptor) {
  return `<article class="engineering-metric-figure">
    <div class="engineering-figure-head"><span>${descriptor.panel}</span><div><small>${descriptor.eyebrow}</small><h3>${descriptor.title}</h3></div><b>${descriptor.unit}</b></div>
    <canvas id="engineering-${descriptor.key}" role="img" aria-label="五方案${descriptor.title}对比图"></canvas>
  </article>`;
}

function structureView(payload) {
  const rows = orderedRows(payload);
  if (!rows.length) return `<div class="engineering-empty"><strong>尚未生成五方案结果</strong><span>运行后显示 6 项工程指标与完整数据表。</span></div>`;
  const tableRows = rows.map((row) => {
    const summary = row.summary || {};
    const hydrogen = providesHydrogen(row) ? metric(summary.hydrogen_production_kg, 1, "kg") : "N/A";
    return `<tr class="scheme-row scheme-${String(row.scheme || "").toLowerCase()}">
      <td><span class="scheme-dot" style="--scheme:${SCHEME_COLORS[row.scheme] || "#6f7773"}"></span><b>${escapeHtml(schemeName(row.scheme))}</b></td>
      <td>${metric(summary.renewable_utilization_pct, 2, "%")}</td>
      <td>${metric(summary.curtailment_kwh, 0, "kWh")}</td>
      <td>${metric(summary.ac_voltage_min_pu, 3, "p.u.")}</td>
      <td>${metric(summary.grid_import_kwh, 0, "kWh")}</td>
      <td>${hydrogen}</td>
      <td>${metric(summary.ac_max_line_loading_pct, 1, "%")}</td>
      <td><span class="status-chip ${statusClass(summary.status, summary.ac_passed)}">${summary.ac_passed === true ? "AC PASS" : escapeHtml(summary.status || "—")}</span></td>
    </tr>`;
  }).join("");
  return `<section class="scheme-engineering-study">
    ${schemeLegend()}
    ${roleBoundaryNote(payload?.engineering_comparison,rows)}
    <div class="engineering-metric-grid">${ENGINEERING_METRICS.map(metricFigure).join("")}</div>
    <div class="flex-matrix-wrap engineering-matrix"><table class="flex-matrix"><thead><tr><th>方案</th><th>新能源利用率（含外送）</th><th>弃风弃光</th><th>最低电压</th><th>外购电量</th><th>产氢量</th><th>最大线路负载率</th><th>AC 校核</th></tr></thead><tbody>${tableRows}</tbody></table></div>
    <p class="engineering-table-note">利用率 = 实际使用电量 / 可用电量，含外送；N/A 表示该方案未配置供氢服务。柱图的局部坐标以轴截断符标识。电解槽方案采用原生 NSGA-II，锂电对照采用 SOC 动态规划，各方案均独立进行 AC 校核。</p>
  </section>`;
}

function drawStructure(root, payload) {
  const rows = orderedRows(payload);
  if (!rows.length) return;
  ENGINEERING_METRICS.forEach((descriptor) => {
    drawSchemeMetric(root.querySelector(`#engineering-${descriptor.key}`), rows, descriptor);
  });
}

async function runFlexibility(root) {
  const state = store.get();
  if (!state.scenario || flexibilityRunning || comparisonRunning) return;
  flexibilityRunning = true;
  flexibilityExpanded = true;
  startProgress("flexibility", "正在建立统一成本与统一扰动基准");
  const button = root.querySelector("#runFlexibility");
  if (button) {
    button.disabled = true;
    button.textContent = "正在计算柔性基准…";
  }
  const output = root.querySelector("#flexOutput");
  if (output) output.innerHTML = operationProgressMarkup(flexibilityProgress, { id: "flexibility-calculation", title: "等成本柔性对比", unitLabel: "方案" });
  try {
    const result = await api.flexibilityBenchmark(state.scenario, 1.35, { time_limit_s: 120, mip_gap: 0.0001, max_loss_iterations: 5, pareto_points: 5 });
    clearProgress("flexibility");
    store.set({ flexibilityResult: result }, "flexibility-complete");
    const failed = (result.schemes || []).filter((row) => row.equal_budget?.ac_passed !== true).map((row) => schemeName(row.scheme));
    toast(failed.length ? `柔性基准已完成；${failed.join("、")} 未通过 AC 校核` : "等成本柔性对比完成", failed.length ? "warning" : "success");
  } catch (error) {
    failProgress("flexibility", error.message);
    announceError(`等成本柔性对比失败：${error.message}`);
  } finally {
    flexibilityRunning = false;
    if (String(window.location.hash || "").includes("comparison")) renderComparison(root, store.get());
  }
}

async function runStructureComparison(root) {
  const state = store.get();
  if (!state.scenario || comparisonRunning || flexibilityRunning) return;
  comparisonRunning = true;
  startProgress("comparison", "正在提交五方案独立求解任务");
  const button = root.querySelector("#runStructureComparison");
  if (button) {
    button.disabled = true;
    button.textContent = "正在计算五方案…";
  }
  const output = root.querySelector("#schemeComparisonOutput");
  if (output) output.innerHTML = operationProgressMarkup(comparisonProgress, { id: "comparison-calculation", title: "五方案独立求解与 AC 校核", unitLabel: "方案" });
  try {
    const result = await api.compareSchemes(state.scenario, STRUCTURE_SCHEMES.map(([scheme]) => scheme), { time_limit_s: 120, mip_gap: 0.0001, max_loss_iterations: 5, pareto_points: 5 }, { onProgress: updateComparisonProgress });
    store.set({ structureComparisonResult: result }, "structure-comparison-complete");
    retireComparisonProgress();
    const failed = (result.schemes || []).filter((row) => row.summary?.ac_passed !== true).map((row) => schemeName(row.scheme));
    toast(failed.length ? `五方案计算已完成；${failed.join("、")} 未通过 AC 校核` : "五方案工程对比完成", failed.length ? "warning" : "success");
  } catch (error) {
    failProgress("comparison", error.message);
    announceError(`五方案工程对比失败：${error.message}`);
  } finally {
    comparisonRunning = false;
    if (String(window.location.hash || "").includes("comparison")) renderComparison(root, store.get());
  }
}

export function renderComparison(root, state) {
  root.innerHTML = `<div class="comparison-page">
    <header class="page-header compact-header lab-comparison-header">
      <div class="page-header-copy"><p class="eyebrow">EXPERIMENT LAB · 5 × 6</p><h2>五方案工程指标对比</h2><p>同一场景、同一求解口径、独立 AC 校核。</p></div>
      <div class="page-actions"><a class="button quiet" href="#/stress">极限工况</a><button id="runStructureComparison" class="button primary" type="button" ${comparisonRunning || flexibilityRunning ? "disabled" : ""}>${comparisonRunning ? "正在计算五方案…" : "运行五方案工程对比"}</button></div>
    </header>
    <section class="engineering-comparison-shell"><div class="engineering-shell-head"><span>五种结构 · 六项工程指标</span></div><div id="schemeComparisonOutput">${comparisonProgress ? operationProgressMarkup(comparisonProgress, { id: "comparison-calculation", title: "五方案独立求解与 AC 校核", unitLabel: "方案" }) : structureView(state.structureComparisonResult)}</div></section>
    <details id="flexibilitySupplement" class="lab-supplement" ${flexibilityExpanded ? "open" : ""}>
      <summary><span><strong>补充实验 · 等成本柔性</strong><small>ALK + PEM / 仅 ALK / 仅 PEM</small></span><b>${flexibilityExpanded ? "收起" : "展开"}</b></summary>
      <div class="lab-supplement-body"><div class="lab-supplement-head"><p>统一成本、统一新能源压力与统一扰动，仅比较电解槽结构。</p><button id="runFlexibility" class="button secondary" type="button" ${flexibilityRunning || comparisonRunning ? "disabled" : ""}>${flexibilityRunning ? "正在计算柔性基准…" : "运行等成本柔性对比"}</button></div><div id="flexOutput">${flexibilityProgress ? operationProgressMarkup(flexibilityProgress, { id: "flexibility-calculation", title: "等成本柔性对比", unitLabel: "方案" }) : flexibilityView(state.flexibilityResult)}</div></div>
    </details>
  </div>`;
  root.querySelector("#runStructureComparison")?.addEventListener("click", () => runStructureComparison(root));
  root.querySelector("#runFlexibility")?.addEventListener("click", () => runFlexibility(root));
  root.querySelector("#flexibilitySupplement")?.addEventListener("toggle", (event) => { flexibilityExpanded = event.currentTarget.open; });
  window.requestAnimationFrame(() => drawStructure(root, state.structureComparisonResult));
}
