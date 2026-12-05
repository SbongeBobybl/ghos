import { escapeHtml, finiteNumber, formatNumber } from "./state.js";

export const STRESS_STAGES = [
  { key: "base", label: "正常计划", color: "#447da7" },
  { key: "unadjusted", label: "扰动未调度", color: "#c99445" },
  { key: "optimized", label: "重新优化", color: "#2c927f" },
];
export const STRESS_METRICS = [
  { key: "renewable_utilization_pct", label: "新能源利用率", qualifier: "含外送", unit: "%", digits: 2 },
  { key: "curtailment_kwh", label: "弃风弃光", unit: "kWh", digits: 1 },
  { key: "hydrogen_production_kg", label: "产氢量", unit: "kg", digits: 1 },
  { key: "hydrogen_shortage_kg", label: "缺氢量", unit: "kg", digits: 2 },
  { key: "ac_voltage_min_pu", label: "最低节点电压", unit: "p.u.", digits: 4 },
  { key: "ac_max_line_loading_pct", label: "线路峰值负载", unit: "%", digits: 1 },
  { key: "ac_total_loss_kwh", label: "网损", unit: "kWh", digits: 1 },
  { key: "grid_import_kwh", label: "购电量", unit: "kWh", digits: 1 },
];
export function stageSummary(stage) {
  const value = stage?.summary ?? stage;
  return value && typeof value === "object" ? value : {};
}
export function metricValues(payload, metric) {
  return STRESS_STAGES.map(stage => finiteNumber(stageSummary(payload?.[stage.key])[metric.key]));
}
function number(value, digits) {
  return value === null ? "—" : formatNumber(value, digits);
}
function axisRange(values, unit) {
  const valid = values.filter(value => value !== null);
  let low = Math.min(0, ...valid), high = Math.max(0, ...valid);
  if (unit === "%" && low >= 0 && high <= 100) return [0, 100];
  if (unit === "p.u." && low >= 0 && high <= 1.1) return [0, 1.1];
  if (low === high) return [0, 1];
  const quantum = 10 ** Math.floor(Math.log10(Math.max(Math.abs(low), Math.abs(high)) || 1));
  if (low < 0) low = -Math.ceil(Math.abs(low) / quantum * 2) * quantum / 2;
  if (high > 0) high = Math.ceil(high / quantum * 2) * quantum / 2;
  return [low, high];
}
export function metricFigure(payload, metric) {
  const values = metricValues(payload, metric);
  const id = "stress-metric-" + metric.key;
  const accessible = STRESS_STAGES.map((stage, i) => stage.label + " " + number(values[i], metric.digits) + " " + metric.unit).join("  ");
  const heading = `<figcaption><h3>${escapeHtml(metric.label)}${metric.qualifier ? `<small>${escapeHtml(metric.qualifier)}</small>` : ""}</h3><span>${escapeHtml(metric.unit)}</span></figcaption>`;
  if (values.every(value => value === null)) {
    return `<figure class="stress-metric-figure" aria-label="${escapeHtml(metric.label)}">${heading}<div class="stress-metric-empty">暂无数值</div></figure>`;
  }
  const [min, max] = axisRange(values, metric.unit);
  const top = 34, bottom = 180, left = 64, right = 400;
  const y = value => top + (max - value) / (max - min) * (bottom - top);
  const zero = y(0);
  const ticks = Array.from({length: 5}, (_, i) => {
    const value = min + (max - min) * i / 4, at = y(value);
    const digits = metric.unit === "p.u." ? 2 : Math.abs(max - min) < 2 ? 2 : 0;
    return `<line class="stress-plot-grid" x1="${left}" x2="${right}" y1="${at}" y2="${at}"/><text class="stress-axis-number" x="${left - 10}" y="${at + 4}" text-anchor="end">${escapeHtml(number(value, digits))}</text>`;
  }).join("");
  const bars = STRESS_STAGES.map((stage, i) => {
    const value = values[i], center = left + (right - left) * (i + .5) / 3;
    const label = number(value, metric.digits);
    const mark = value === null ? "" : value === 0
      ? `<circle class="stress-fill-${stage.key}" cx="${center}" cy="${zero}" r="3"/>`
      : `<rect class="stress-fill-${stage.key}" x="${center - 27}" y="${Math.min(zero, y(value))}" width="54" height="${Math.abs(zero - y(value))}" rx="2"/>`;
    const labelY = value === null ? bottom - 10 : value >= 0 ? y(value) - 11 : y(value) + 18;
    return `<g><title>${escapeHtml(stage.label + " " + label + (value === null ? "" : " " + metric.unit))}</title>${mark}<text class="stress-bar-value" x="${center}" y="${labelY}" text-anchor="middle">${escapeHtml(label)}</text><text class="stress-stage-axis" x="${center}" y="216" text-anchor="middle">${escapeHtml(stage.label)}</text></g>`;
  }).join("");
  return `<figure class="stress-metric-figure">${heading}<svg viewBox="0 0 420 236" role="img" aria-labelledby="${id}"><title id="${id}">${escapeHtml(metric.label + " " + accessible)}</title>${ticks}<line class="stress-zero-axis" x1="${left}" x2="${right}" y1="${zero}" y2="${zero}"/>${bars}</svg></figure>`;
}
export function stressComparisonMarkup(payload) {
  const legend = `<ul class="stress-comparison-legend" aria-label="比较阶段">${STRESS_STAGES.map(stage => `<li><i class="stress-fill-${stage.key}" aria-hidden="true"></i>${escapeHtml(stage.label)}</li>`).join("")}</ul>`;
  return `<section class="stress-comparison" aria-label="三阶段工程指标比较">${legend}<div class="stress-comparison-grid">${STRESS_METRICS.map(metric => metricFigure(payload, metric)).join("")}</div></section>`;
}
export function stressDataTable(payload) {
  const rows = STRESS_METRICS.map(metric => `<tr><th scope="row">${escapeHtml(metric.label + (metric.qualifier ? " " + metric.qualifier : ""))}</th><td>${escapeHtml(metric.unit)}</td>${metricValues(payload, metric).map(value => `<td>${escapeHtml(number(value, metric.digits))}</td>`).join("")}</tr>`).join("");
  const status = STRESS_STAGES.map(stage => {
    const pass = stageSummary(payload?.[stage.key]).ac_passed;
    return `<td>${pass === true ? "通过" : pass === false ? "未通过" : "未提供"}</td>`;
  }).join("");
  return `<details class="stress-data-details"><summary>详细数据</summary><div class="stress-data-scroll" role="region" tabindex="0" aria-label="三阶段指标数据表"><table><caption class="sr-only">极限工况三阶段工程指标</caption><thead><tr><th scope="col">指标</th><th scope="col">单位</th>${STRESS_STAGES.map(stage => `<th scope="col">${escapeHtml(stage.label)}</th>`).join("")}</tr></thead><tbody>${rows}<tr><th scope="row">潮流校核</th><td>—</td>${status}</tr></tbody></table></div></details>`;
}
