"use strict";

import { escapeHtml, finiteNumber, formatNumber } from "./state.js";

function css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function chartPalette() {
  return {
    text: "#202124",
    muted: "#5f6368",
    grid: "#d9dbd7",
    surface: "#ffffff",
    black: "#202124",
    blue: css("--nature-blue") || "#0072b2",
    green: css("--nature-teal") || "#009e73",
    cyan: css("--nature-sky") || "#56b4e9",
    amber: css("--nature-orange") || "#e69f00",
    yellow: css("--nature-yellow") || "#f0e442",
    red: css("--nature-vermilion") || "#d55e00",
    violet: css("--nature-magenta") || "#cc79a7",
  };
}

function setupCanvas(canvas) {
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(220, Math.round(rect.width || canvas.parentElement?.clientWidth || 640));
  const height = Math.max(220, Math.round(rect.height || 260));
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  context.imageSmoothingEnabled = true;
  return { context, width, height };
}

// Keep the canvas bitmap aligned with its responsive CSS box and loaded fonts.
// Query only the live route; old canvases are not retained in a module registry.
let resizeTimer = null;
function redrawLiveCharts(force = false) {
  document.querySelectorAll("canvas").forEach((canvas) => {
    if (!canvas._chartRedraw || !canvas.isConnected) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(220, Math.round(rect.width)) * ratio;
    const height = Math.max(220, Math.round(rect.height)) * ratio;
    if (force || Math.abs(canvas.width - width) > 1 || Math.abs(canvas.height - height) > 1) canvas._chartRedraw();
  });
}
window.addEventListener("resize", () => {
  window.clearTimeout(resizeTimer);
  resizeTimer = window.setTimeout(() => redrawLiveCharts(), 120);
}, { passive:true });
document.fonts?.ready?.then(() => redrawLiveCharts(true));
document.fonts?.addEventListener?.("loadingdone", () => redrawLiveCharts(true));

function withAlpha(color, alpha) {
  const value = String(color || "").trim();
  const short = /^#([\da-f])([\da-f])([\da-f])$/i.exec(value);
  if (short) {
    const [r, g, b] = short.slice(1).map((part) => Number.parseInt(part + part, 16));
    return `rgba(${r},${g},${b},${alpha})`;
  }
  const full = /^#([\da-f]{2})([\da-f]{2})([\da-f]{2})$/i.exec(value);
  if (full) {
    const [r, g, b] = full.slice(1).map((part) => Number.parseInt(part, 16));
    return `rgba(${r},${g},${b},${alpha})`;
  }
  const rgbMatch = /^rgba?\(([^)]+)\)$/i.exec(value);
  if (rgbMatch) return `rgba(${rgbMatch[1].split(",").slice(0, 3).join(",")},${alpha})`;
  return `rgba(0,114,178,${alpha})`;
}

const LEGACY_NATURE_COLORS = new Map(Object.entries({
  "#0b4f5c": "#202124",
  "#218394": "#0072b2",
  "#2389c9": "#0072b2",
  "#21835c": "#56b4e9",
  "#31a875": "#0072b2",
  "#2f8f68": "#009e73",
  "#38a979": "#009e73",
  "#42a57a": "#009e73",
  "#48b483": "#009e73",
  "#008b9b": "#56b4e9",
  "#1b8698": "#56b4e9",
  "#2c9db0": "#56b4e9",
  "#31b9c5": "#56b4e9",
  "#4bb7bf": "#56b4e9",
  "#c57a20": "#e69f00",
  "#c89545": "#e69f00",
  "#d09a3e": "#e69f00",
  "#d39a3b": "#e69f00",
  "#d9a85d": "#e69f00",
  "#df9733": "#e69f00",
  "#e3a044": "#d55e00",
  "#685e9f": "#cc79a7",
  "#745bb8": "#cc79a7",
  "#7566b5": "#cc79a7",
  "#7a68b8": "#cc79a7",
  "#b9574f": "#d55e00",
  "#d85b4e": "#d55e00",
  "#7b8580": "#5f6368",
  "#8c9691": "#5f6368",
}));

function natureColor(color, fallback) {
  if (!color) return fallback;
  const value = String(color).trim();
  return LEGACY_NATURE_COLORS.get(value.toLowerCase()) || value;
}

function seriesColor(dataset, index, palette) {
  const fallback = [palette.blue, palette.red, palette.green, palette.violet, palette.amber, palette.cyan, palette.black][index % 7];
  return natureColor(dataset.color, fallback);
}

function seriesDash(dataset, index) {
  if (Array.isArray(dataset.dash)) return dataset.dash;
  return [[], [7, 3], [2, 3], [9, 3, 2, 3], [11, 3]][index % 5];
}

function drawMarker(ctx, shape, x, y, radius, color, surface) {
  ctx.save();
  ctx.beginPath();
  if (shape === "square") ctx.rect(x - radius, y - radius, radius * 2, radius * 2);
  else if (shape === "triangle") {
    ctx.moveTo(x, y - radius * 1.2);
    ctx.lineTo(x + radius * 1.05, y + radius * .8);
    ctx.lineTo(x - radius * 1.05, y + radius * .8);
    ctx.closePath();
  } else if (shape === "diamond") {
    ctx.moveTo(x, y - radius * 1.25);
    ctx.lineTo(x + radius, y);
    ctx.lineTo(x, y + radius * 1.25);
    ctx.lineTo(x - radius, y);
    ctx.closePath();
  } else ctx.arc(x, y, radius, 0, Math.PI * 2);
  ctx.fillStyle = color;
  ctx.fill();
  ctx.strokeStyle = surface;
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.restore();
}

function drawAxes(ctx, geometry, labels, min, max, options, palette) {
  const { width, height, margin, plotWidth, plotHeight, xAt, yAt } = geometry;
  const font = `10px ${css("--font-sans")}`;
  ctx.save();
  ctx.font = font;
  ctx.fillStyle = palette.text;
  ctx.strokeStyle = palette.text;
  ctx.lineWidth = 1;
  ctx.textBaseline = "middle";
  ctx.textAlign = "right";

  ctx.beginPath();
  ctx.moveTo(margin.left, margin.top);
  ctx.lineTo(margin.left, height - margin.bottom);
  ctx.lineTo(width - margin.right, height - margin.bottom);
  ctx.stroke();

  for (let tick = 0; tick <= 4; tick += 1) {
    const value = min + (max - min) * tick / 4;
    const y = yAt(value);
    ctx.beginPath();
    ctx.moveTo(margin.left - 4, y);
    ctx.lineTo(margin.left, y);
    ctx.stroke();
    ctx.fillText(formatNumber(value, options.axisDigits ?? 1), margin.left - 7, y);
  }

  const xStep = Math.max(1, Math.ceil(labels.length / 8));
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  labels.forEach((label, index) => {
    if (index % xStep !== 0 && index !== labels.length - 1) return;
    const x = xAt(index);
    ctx.beginPath();
    ctx.moveTo(x, height - margin.bottom);
    ctx.lineTo(x, height - margin.bottom + 4);
    ctx.stroke();
    ctx.fillText(String(label), x, height - margin.bottom + 7);
  });

  if (options.xLabel) {
    ctx.font = `11px ${css("--font-sans")}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "bottom";
    ctx.fillText(String(options.xLabel), margin.left + plotWidth / 2, height - 1);
  }
  if (options.yLabel) {
    ctx.font = `11px ${css("--font-sans")}`;
    ctx.translate(13, margin.top + plotHeight / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText(String(options.yLabel), 0, 0);
  }
  ctx.restore();
}

function safeSeries(values, length) {
  return Array.from({ length }, (_, index) => finiteNumber(values?.[index]));
}

function inferFigureOptions(labels, datasets, options, { inferTime = false } = {}) {
  let resolved = options;
  const units = [...new Set(datasets.map((dataset) => String(dataset.unit || options.unit || "").trim()).filter(Boolean))];
  if (!options.yLabel && units.length === 1) resolved = { ...resolved, yLabel: `Value (${units[0]})` };
  const timeLabels = labels.length > 1 && labels.every((label) => /^\d{1,2}(?::\d{2})?(?:\s*(?:h|s))?$/.test(String(label).trim()));
  if (inferTime && !resolved.xLabel && timeLabels) resolved = { ...resolved, xLabel: "Time" };
  return resolved;
}

function niceStep(span, tickCount = 4) {
  if (!Number.isFinite(span) || span <= 0) return 1;
  const rough = span / tickCount;
  const exponent = 10 ** Math.floor(Math.log10(rough));
  const normalized = rough / exponent;
  const factor = [1, 1.25, 1.5, 2, 2.5, 5, 10].find((candidate) => normalized <= candidate) || 10;
  return factor * exponent;
}

function bounds(datasets, options) {
  const values = datasets.flatMap((dataset) => [dataset.values, dataset.lower || [], dataset.upper || []].flat()).filter((value) => value !== null);
  if (options.bands) values.push(...options.bands.flatMap((band) => [band.min, band.max]).map(finiteNumber).filter((value) => value !== null));
  if (!values.length) return [0, 1];
  let min = options.min ?? Math.min(...values);
  let max = options.max ?? Math.max(...values);
  if (options.includeZero) { min = Math.min(0, min); max = Math.max(0, max); }
  if (Math.abs(max - min) < 1e-9) { const delta = Math.max(Math.abs(max) * 0.05, 1); min -= delta; max += delta; }
  if (options.min !== undefined && options.max !== undefined) return [Number(options.min), Number(options.max)];
  const step = niceStep(max - min);
  let lower = options.min ?? Math.floor(min / step) * step;
  let upper = options.max ?? Math.ceil(max / step) * step;
  if (options.includeZero && min >= 0) lower = 0;
  if (options.includeZero && max <= 0) upper = 0;
  if (upper - lower < step * 4) {
    if (options.min !== undefined) upper = lower + step * 4;
    else if (options.max !== undefined) lower = upper - step * 4;
    else if (lower === 0) upper = step * 4;
    else if (upper === 0) lower = -step * 4;
  }
  return [lower, upper];
}

function chartTooltipElement() {
  let el = document.getElementById("globalChartTooltip");
  if (!el) {
    el = document.createElement("div");
    el.id = "globalChartTooltip";
    el.className = "chart-tooltip-popover";
    el.setAttribute("role", "status");
    document.body.appendChild(el);
  }
  return el;
}

function hideChartTooltip() {
  const el = document.getElementById("globalChartTooltip");
  if (el) el.classList.remove("show");
}

function showChartTooltip(event, html) {
  if (!html) return hideChartTooltip();
  const el = chartTooltipElement();
  el.innerHTML = html;
  el.classList.add("show");
  const pad = 14;
  const width = el.offsetWidth || 180;
  const height = el.offsetHeight || 70;
  let left = event.clientX + 14;
  let top = event.clientY + 14;
  if (left + width + pad > window.innerWidth) left = event.clientX - width - 14;
  if (top + height + pad > window.innerHeight) top = event.clientY - height - 14;
  el.style.left = `${Math.max(pad, left)}px`;
  el.style.top = `${Math.max(pad, top)}px`;
}

function tooltipRows(title, rows) {
  return `<strong>${escapeHtml(String(title ?? ""))}</strong>${rows.filter((row)=>row?.value !== null && row?.value !== undefined).map((row)=>`<span><i style="--tip:${row.color || "#218394"}"></i>${escapeHtml(String(row.label || "数值"))}<b>${escapeHtml(String(row.value))}</b></span>`).join("")}`;
}

function bindChartInteraction(canvas, resolver) {
  if (!canvas) return;
  canvas._chartResolver = resolver;
  canvas.classList.add("chart-interactive");
  if (!canvas._chartInteractionBound) {
    canvas.addEventListener("pointermove", (event) => {
      const rect = canvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const html = canvas._chartResolver?.(x, y, rect);
      showChartTooltip(event, html);
    });
    canvas.addEventListener("pointerleave", hideChartTooltip);
    canvas.addEventListener("pointerdown", (event) => {
      const rect = canvas.getBoundingClientRect();
      const html = canvas._chartResolver?.(event.clientX - rect.left, event.clientY - rect.top, rect);
      if (html) showChartTooltip(event, html);
    });
    canvas._chartInteractionBound = true;
  }
  if (!canvas.closest(".analysis-report") && !canvas._chartEntrancePlayed && document.documentElement.dataset.motionMode !== "static"
    && document.documentElement.dataset.motionEffective !== "static"
    && !window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches && typeof canvas.animate === "function") {
    try {
      canvas._chartEntrancePlayed = true;
      canvas.getAnimations?.().forEach((animation) => animation.cancel());
      canvas.animate([
        { opacity: 0.45, transform: "translateY(5px) scale(.995)" },
        { opacity: 1, transform: "translateY(0) scale(1)" },
      ], { duration: 420, easing: "cubic-bezier(.2,.75,.25,1)" });
    } catch { /* progressive enhancement */ }
  }
}

function formatTooltipValue(value, digits = 2, unit = "") {
  const n = finiteNumber(value);
  return n === null ? "—" : `${formatNumber(n, digits)}${unit ? ` ${unit}` : ""}`;
}

export function drawLineChart(canvas, labels, rawDatasets, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawLineChart(canvas, labels, rawDatasets, options);
  const datasets = rawDatasets.map((dataset) => ({
    ...dataset,
    values: safeSeries(dataset.values, labels.length),
    lower: safeSeries(dataset.lower || dataset.bandLower, labels.length),
    upper: safeSeries(dataset.upper || dataset.bandUpper, labels.length),
  }));
  options = inferFigureOptions(labels, datasets, options, { inferTime: true });
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const margin = {
    left: options.yLabel ? 68 : 54,
    right: 18,
    top: options.panelLabel ? 30 : 20,
    bottom: options.xLabel ? 49 : 36,
  };
  const plotWidth = width - margin.left - margin.right;
  const plotHeight = height - margin.top - margin.bottom;
  const [min, max] = bounds(datasets, options);
  const xAt = (index) => margin.left + (labels.length <= 1 ? plotWidth / 2 : index * plotWidth / (labels.length - 1));
  const yAt = (value) => margin.top + (max - value) * plotHeight / (max - min);
  const geometry = { width, height, margin, plotWidth, plotHeight, xAt, yAt };

  ctx.fillStyle = palette.surface;
  ctx.fillRect(0, 0, width, height);

  for (const region of options.xRegions || []) {
    const start = Math.max(0, Math.min(labels.length - 1, Number(region.start) || 0));
    const end = Math.max(start, Math.min(labels.length - 1, Number(region.end) || start));
    const left = start === 0 ? margin.left : (xAt(start - 1) + xAt(start)) / 2;
    const right = end === labels.length - 1 ? width - margin.right : (xAt(end) + xAt(end + 1)) / 2;
    ctx.fillStyle = region.color || "rgba(227, 148, 45, .12)";
    ctx.fillRect(left, margin.top, right - left, plotHeight);
  }

  for (const band of options.bands || []) {
    const top = yAt(Math.max(band.min, band.max));
    const bottom = yAt(Math.min(band.min, band.max));
    ctx.fillStyle = band.color || "rgba(35, 137, 201, .09)";
    ctx.fillRect(margin.left, top, plotWidth, bottom - top);
  }

  datasets.forEach((dataset, seriesIndex) => {
    const validBand = dataset.lower.some((value) => value !== null) && dataset.upper.some((value) => value !== null);
    if (!validBand) return;
    const color = seriesColor(dataset, seriesIndex, palette);
    ctx.save();
    ctx.beginPath();
    let started = false;
    dataset.upper.forEach((value, index) => {
      if (value === null || dataset.lower[index] === null) return;
      const x = xAt(index), y = yAt(value);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    for (let index = dataset.lower.length - 1; index >= 0; index -= 1) {
      const value = dataset.lower[index];
      if (value === null || dataset.upper[index] === null) continue;
      ctx.lineTo(xAt(index), yAt(value));
    }
    if (started) {
      ctx.closePath();
      ctx.fillStyle = dataset.bandColor || withAlpha(color, dataset.bandAlpha ?? .13);
      ctx.fill();
    }
    ctx.restore();
  });

  drawAxes(ctx, geometry, labels, min, max, options, palette);

  if (options.panelLabel) {
    ctx.save();
    ctx.fillStyle = palette.text;
    ctx.font = `700 13px ${css("--font-sans")}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillText(String(options.panelLabel), 5, 3);
    ctx.restore();
  }

  const forecastStart = Number.isInteger(options.forecastStartIndex) ? options.forecastStartIndex : null;
  if (forecastStart !== null && forecastStart >= 0 && forecastStart < labels.length) {
    const x = xAt(forecastStart);
    ctx.save();
    ctx.strokeStyle = palette.muted;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(x, margin.top); ctx.lineTo(x, height - margin.bottom); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = palette.muted;
    ctx.font = `9px ${css("--font-sans")}`;
    ctx.textAlign = "left"; ctx.textBaseline = "top";
    ctx.fillText(options.forecastLabel || "预测起点", Math.min(x + 5, width - margin.right - 40), margin.top + 3);
    ctx.restore();
  }

  datasets.forEach((dataset, seriesIndex) => {
    const color = seriesColor(dataset, seriesIndex, palette);
    ctx.strokeStyle = color;
    ctx.lineWidth = dataset.width || 1.65;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.setLineDash(seriesDash(dataset, seriesIndex));
    ctx.beginPath();
    let active = false;
    dataset.values.forEach((value, index) => {
      if (value === null) { active = false; return; }
      const x = xAt(index); const y = yAt(value);
      if (!active) { ctx.moveTo(x, y); active = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);
    const showPoints = dataset.showPoints ?? options.showPoints ?? labels.length <= 36;
    if (showPoints) {
      const step = dataset.pointStep ?? Math.max(1, Math.ceil(labels.length / 36));
      const shape = dataset.marker || ["circle", "square", "triangle", "diamond"][seriesIndex % 4];
      dataset.values.forEach((value, index) => {
        if (value === null || index % step !== 0) return;
        drawMarker(ctx, shape, xAt(index), yAt(value), dataset.markerSize || 2.7, color, palette.surface);
      });
    }
  });

  const cursorIndex = Number.isInteger(options.cursorIndex) ? Math.max(0, Math.min(labels.length - 1, options.cursorIndex)) : null;
  if (cursorIndex !== null && labels.length) {
    const cursorX = xAt(cursorIndex);
    ctx.save();
    ctx.strokeStyle = options.cursorColor || "rgba(11,79,92,.58)";
    ctx.lineWidth = 1.25;
    ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(cursorX, margin.top); ctx.lineTo(cursorX, height - margin.bottom); ctx.stroke();
    ctx.setLineDash([]);
    datasets.forEach((dataset, seriesIndex) => {
      const value = dataset.values[cursorIndex];
      if (value === null) return;
      ctx.beginPath();
      ctx.fillStyle = seriesColor(dataset, seriesIndex, palette);
      ctx.arc(cursorX, yAt(value), 3.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.lineWidth = 1.5; ctx.strokeStyle = palette.surface; ctx.stroke();
    });
    ctx.restore();
  }

  bindChartInteraction(canvas, (x, y) => {
    if (!labels.length || x < margin.left - 8 || x > width - margin.right + 8 || y < margin.top - 12 || y > height - margin.bottom + 20) return null;
    const ratio = Math.max(0, Math.min(1, (x - margin.left) / Math.max(1, plotWidth)));
    const index = labels.length <= 1 ? 0 : Math.round(ratio * (labels.length - 1));
    return tooltipRows(labels[index], datasets.map((dataset, seriesIndex) => ({
      label: dataset.label || `系列 ${seriesIndex + 1}`,
      value: dataset.values[index] === null ? "—" : formatTooltipValue(dataset.values[index], dataset.tooltipDigits ?? options.tooltipDigits ?? options.axisDigits ?? 2, dataset.unit || options.unit || ""),
      color: seriesColor(dataset, seriesIndex, palette),
    })));
  });
  canvas.dataset.chartReady = "true";
}

function interpolate(a, b, t) { return Math.round(a + (b - a) * Math.max(0, Math.min(1, t))); }
function rgb(a, b, t) { return `rgb(${interpolate(a[0], b[0], t)},${interpolate(a[1], b[1], t)},${interpolate(a[2], b[2], t)})`; }

function multiStopColor(stops, ratio) {
  const t = Math.max(0, Math.min(1, ratio));
  const position = t * (stops.length - 1);
  const index = Math.min(stops.length - 2, Math.floor(position));
  return rgb(stops[index], stops[index + 1], position - index);
}

function voltageColor(value, min, max) {
  if (value < min || value > max) return "rgb(213,94,0)";
  const center = (min + max) / 2;
  const half = Math.max(1e-9, (max - min) / 2);
  const ratio = Math.max(-1, Math.min(1, (value - center) / half));
  return ratio < 0
    ? rgb([0, 114, 178], [245, 245, 242], ratio + 1)
    : rgb([245, 245, 242], [230, 159, 0], ratio);
}

function loadingColor(value) {
  if (value > 1) return "rgb(213,94,0)";
  // Viridis-inspired sequential scale: perceptually ordered and colour-blind safe.
  return multiStopColor([[68,1,84], [59,82,139], [33,145,140], [94,201,98], [253,231,37]], Math.max(0, value));
}

export function drawHeatmap(canvas, xLabels, rowLabels, rows, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawHeatmap(canvas, xLabels, rowLabels, rows, options);
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const showColorbar = options.showColorbar !== false;
  const margin = { left: options.leftMargin || 54, right: 18, top: 14, bottom: showColorbar ? 58 : 34 };
  const columns = Math.max(1, xLabels.length);
  const rowCount = Math.max(1, rowLabels.length);
  const cellWidth = (width - margin.left - margin.right) / columns;
  const cellHeight = (height - margin.top - margin.bottom) / rowCount;
  ctx.fillStyle = palette.surface; ctx.fillRect(0, 0, width, height);
  rows.forEach((values, rowIndex) => {
    const rowLimit = options.rowLimits?.[rowIndex] || {};
    const voltageMin = finiteNumber(rowLimit.min) ?? finiteNumber(options.min) ?? 0.95;
    const voltageMax = finiteNumber(rowLimit.max) ?? finiteNumber(options.max) ?? 1.05;
    for (let column = 0; column < columns; column += 1) {
      const value = finiteNumber(values?.[column]);
      ctx.fillStyle = value === null
        ? palette.grid
        : options.kind === "voltage"
          ? voltageColor(value, voltageMin, voltageMax)
          : loadingColor(value);
      ctx.fillRect(margin.left + column * cellWidth, margin.top + rowIndex * cellHeight, Math.ceil(cellWidth) + 0.4, Math.ceil(cellHeight) + 0.4);
    }
  });
  ctx.font = "8px " + css("--font-sans");
  ctx.fillStyle = palette.text;
  ctx.textAlign = "right"; ctx.textBaseline = "middle";
  const rowStep = Math.max(1, Math.ceil(rowCount / 12));
  rowLabels.forEach((label, index) => { if (index % rowStep === 0 || index === rowCount - 1) ctx.fillText(String(label), margin.left - 6, margin.top + (index + 0.5) * cellHeight); });
  ctx.textAlign = "center"; ctx.textBaseline = "top";
  const columnStep = Math.max(1, Math.ceil(columns / 8));
  xLabels.forEach((label, index) => { if (index % columnStep === 0 || index === columns - 1) ctx.fillText(String(label), margin.left + (index + 0.5) * cellWidth, height - margin.bottom + 9); });
  if (showColorbar) {
    const legendMin = finiteNumber(options.min) ?? (options.kind === "voltage" ? 0.95 : 0);
    const legendMax = finiteNumber(options.max) ?? (options.kind === "voltage" ? 1.05 : 1);
    const legendWidth = Math.max(90, Math.min(190, width * 0.3));
    const legendX = width - margin.right - legendWidth;
    const legendY = height - 17;
    for (let pixel = 0; pixel < Math.ceil(legendWidth); pixel += 1) {
      const ratio = pixel / Math.max(1, legendWidth - 1);
      const value = legendMin + ratio * (legendMax - legendMin);
      ctx.fillStyle = options.kind === "voltage" ? voltageColor(value, legendMin, legendMax) : loadingColor(ratio);
      ctx.fillRect(legendX + pixel, legendY, 1.5, 6);
    }
    ctx.strokeStyle = palette.text;
    ctx.lineWidth = 0.6;
    ctx.strokeRect(legendX, legendY, legendWidth, 6);
    ctx.font = "8px " + css("--font-sans");
    ctx.fillStyle = palette.text;
    ctx.textBaseline = "bottom";
    ctx.textAlign = "left";
    const valueLabel = (value) => options.kind === "loading" ? `${formatNumber(value * 100, 0)}%` : `${formatNumber(value, 2)} p.u.`;
    ctx.fillText(valueLabel(legendMin), legendX, legendY - 2);
    ctx.textAlign = "right";
    ctx.fillText(valueLabel(legendMax), legendX + legendWidth, legendY - 2);
    ctx.textAlign = "left";
    ctx.fillStyle = palette.grid;
    ctx.fillRect(margin.left, legendY, 8, 6);
    ctx.strokeStyle = palette.text;
    ctx.strokeRect(margin.left, legendY, 8, 6);
    ctx.fillStyle = palette.muted;
    ctx.fillText("缺测", margin.left + 12, legendY + 6);
    if (options.kind === "loading") {
      ctx.fillStyle = "rgb(213,94,0)";
      ctx.fillRect(margin.left + 42, legendY, 8, 6);
      ctx.strokeRect(margin.left + 42, legendY, 8, 6);
      ctx.fillStyle = palette.muted;
      ctx.fillText(">100%", margin.left + 54, legendY + 6);
    }
  }
  bindChartInteraction(canvas, (x, y) => {
    if (x < margin.left || x > width - margin.right || y < margin.top || y > height - margin.bottom) return null;
    const column = Math.max(0, Math.min(columns - 1, Math.floor((x - margin.left) / Math.max(cellWidth, 1e-9))));
    const row = Math.max(0, Math.min(rowCount - 1, Math.floor((y - margin.top) / Math.max(cellHeight, 1e-9))));
    const value = finiteNumber(rows?.[row]?.[column]);
    const suffix = options.kind === "voltage" ? " p.u." : options.kind === "loading" ? "" : (options.unit || "");
    const shown = value === null ? "—" : options.kind === "loading" ? `${formatNumber(value * 100, 1)} %` : `${formatNumber(value, options.kind === "voltage" ? 4 : 2)}${suffix}`;
    return tooltipRows(`${rowLabels[row]} · ${xLabels[column]}`, [{ label: options.kind === "voltage" ? "节点电压" : options.kind === "loading" ? "线路负载率" : "数值", value: shown, color: palette.blue }]);
  });
  canvas.dataset.chartReady = "true";
}

export function legendHtml(datasets) {
  const palette = chartPalette();
  return `<div class="chart-legend">${datasets.map((dataset, index) => {
    const color = natureColor(dataset.color, seriesColor(dataset, index, palette));
    const dashed = Array.isArray(dataset.dash) && dataset.dash.length > 0;
    const marker = dataset.marker || ["circle", "square", "triangle", "diamond"][index % 4];
    const interval = Array.isArray(dataset.lower) && Array.isArray(dataset.upper);
    return `<span class="chart-legend-item"><i class="chart-legend-line ${dashed ? "is-dashed" : ""} ${interval ? "has-interval" : ""}" style="--series-color:${color}"><b class="legend-marker marker-${marker}"></b></i>${escapeHtml(dataset.label)}</span>`;
  }).join("")}</div>`;
}

export function drawDonutChart(canvas, segments, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawDonutChart(canvas, segments, options);
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const clean = (segments || []).map((segment) => ({
    ...segment,
    value: Math.max(0, finiteNumber(segment.value) ?? 0),
  })).filter((segment) => segment.value > 0);
  const total = clean.reduce((sum, segment) => sum + segment.value, 0);
  const size = Math.min(width, height);
  const cx = width / 2;
  const cy = height / 2;
  const outer = Math.max(34, size * 0.34);
  const inner = outer * (options.holeRatio ?? 0.68);
  ctx.fillStyle = palette.surface;
  ctx.fillRect(0, 0, width, height);
  ctx.lineCap = "butt";
  if (!total) {
    ctx.strokeStyle = palette.grid;
    ctx.lineWidth = outer - inner;
    ctx.beginPath();
    ctx.arc(cx, cy, (outer + inner) / 2, 0, Math.PI * 2);
    ctx.stroke();
  } else {
    let angle = -Math.PI / 2;
    clean.forEach((segment, index) => {
      const next = angle + (segment.value / total) * Math.PI * 2;
      ctx.strokeStyle = natureColor(segment.color, [palette.green, palette.blue, palette.amber, palette.cyan, palette.violet, palette.red][index % 6]);
      ctx.lineWidth = outer - inner;
      ctx.beginPath();
      ctx.arc(cx, cy, (outer + inner) / 2, angle + 0.008, next - 0.008);
      ctx.stroke();
      angle = next;
    });
  }
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  // The donut paints its own white surface above, so the centre value uses figure ink in both themes.
  ctx.fillStyle = palette.text;
  ctx.font = `650 ${options.valueFontSize || 22}px ${css("--font-sans")}`;
  const centerValue = options.centerValue ?? total;
  ctx.fillText(typeof centerValue === "number" ? formatNumber(centerValue, options.centerDigits ?? 1) : String(centerValue ?? "—"), cx, cy - 6);
  if (options.centerLabel) {
    ctx.fillStyle = palette.text;
    ctx.font = `9px ${css("--font-sans")}`;
    ctx.fillText(String(options.centerLabel), cx, cy + 16);
  }
  bindChartInteraction(canvas, (x, y) => {
    const dx = x - cx, dy = y - cy;
    const r = Math.hypot(dx, dy);
    if (r < inner || r > outer || !total) return tooltipRows(options.centerLabel || "合计", [{label:"总量", value:typeof centerValue === "number" ? formatTooltipValue(centerValue, options.centerDigits ?? 1, options.unit || "") : String(centerValue ?? "—"), color:palette.blue}]);
    let angle = Math.atan2(dy, dx) + Math.PI / 2;
    if (angle < 0) angle += Math.PI * 2;
    let acc = 0;
    const segment = clean.find((item) => {
      const span = item.value / total * Math.PI * 2;
      const hit = angle >= acc && angle <= acc + span;
      acc += span;
      return hit;
    });
    if (!segment) return null;
    return tooltipRows(segment.label || "分项", [
      { label:"数值", value:formatTooltipValue(segment.value, segment.digits ?? options.tooltipDigits ?? 1, segment.unit || options.unit || ""), color:natureColor(segment.color, palette.blue) },
      { label:"占比", value:`${formatNumber(segment.value / total * 100, 1)} %`, color:natureColor(segment.color, palette.blue) },
    ]);
  });
  canvas.dataset.chartReady = "true";
}

export function drawBarChart(canvas, labels, rawDatasets, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawBarChart(canvas, labels, rawDatasets, options);
  const datasets = rawDatasets.map((dataset) => ({ ...dataset, values: safeSeries(dataset.values, labels.length) }));
  options = inferFigureOptions(labels, datasets, options);
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const margin = {
    left: options.leftMargin || (options.yLabel ? 68 : 54),
    right: 18,
    top: options.panelLabel ? 30 : 20,
    bottom: options.bottomMargin || (options.xLabel ? 53 : 42),
  };
  const plotWidth = width - margin.left - margin.right;
  const plotHeight = height - margin.top - margin.bottom;
  const [min, max] = bounds(datasets, { ...options, includeZero: options.includeZero ?? options.min === undefined });
  const span = Math.max(1e-9, max - min);
  const yAt = (value) => margin.top + (max - value) * plotHeight / span;
  const baselineValue = min > 0 ? min : max < 0 ? max : 0;
  const zeroY = yAt(baselineValue);
  ctx.fillStyle = palette.surface;
  ctx.fillRect(0, 0, width, height);
  ctx.font = `10px ${css("--font-sans")}`;
  ctx.textBaseline = "middle";
  ctx.textAlign = "right";
  ctx.strokeStyle = palette.text;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(margin.left, margin.top);
  ctx.lineTo(margin.left, height - margin.bottom);
  ctx.lineTo(width - margin.right, height - margin.bottom);
  ctx.stroke();
  for (let tick = 0; tick <= 4; tick += 1) {
    const value = min + span * tick / 4;
    const y = yAt(value);
    ctx.strokeStyle = palette.text;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(margin.left - 4, y); ctx.lineTo(margin.left, y); ctx.stroke();
    ctx.fillStyle = palette.text;
    ctx.fillText(formatNumber(value, options.axisDigits ?? 1), margin.left - 7, y);
  }
  if (min > 0) {
    ctx.strokeStyle = palette.text; ctx.lineWidth = 1.2;
    const by = height - margin.bottom - 1;
    ctx.beginPath(); ctx.moveTo(margin.left - 4, by - 5); ctx.lineTo(margin.left + 1, by + 1); ctx.moveTo(margin.left + 1, by - 5); ctx.lineTo(margin.left + 6, by + 1); ctx.stroke();
  }
  const groupWidth = plotWidth / Math.max(1, labels.length);
  const gap = Math.min(8, groupWidth * 0.12);
  const barWidth = Math.max(3, (groupWidth - gap * 2) / Math.max(1, datasets.length) * 0.78);
  labels.forEach((label, index) => {
    const groupLeft = margin.left + index * groupWidth;
    datasets.forEach((dataset, seriesIndex) => {
      const value = dataset.values[index];
      if (value === null) return;
      const x = groupLeft + gap + seriesIndex * (barWidth + 2);
      const y = yAt(value);
      ctx.fillStyle = seriesColor(dataset, seriesIndex, palette);
      ctx.fillRect(x, Math.min(y, zeroY), barWidth, Math.max(1, Math.abs(zeroY - y)));
    });
    ctx.save();
    ctx.translate(groupLeft + groupWidth / 2, height - margin.bottom + 11);
    if (options.rotateLabels) ctx.rotate(-Math.PI / 7);
    ctx.textAlign = options.rotateLabels ? "right" : "center";
    ctx.textBaseline = "top";
    ctx.fillStyle = palette.text;
    ctx.fillText(String(label), 0, 0);
    ctx.restore();
  });
  if (options.xLabel) {
    ctx.fillStyle = palette.text;
    ctx.font = `11px ${css("--font-sans")}`;
    ctx.textAlign = "center"; ctx.textBaseline = "bottom";
    ctx.fillText(String(options.xLabel), margin.left + plotWidth / 2, height - 1);
  }
  if (options.yLabel) {
    ctx.save();
    ctx.fillStyle = palette.text;
    ctx.font = `11px ${css("--font-sans")}`;
    ctx.translate(13, margin.top + plotHeight / 2); ctx.rotate(-Math.PI / 2);
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    ctx.fillText(String(options.yLabel), 0, 0);
    ctx.restore();
  }
  if (options.panelLabel) {
    ctx.fillStyle = palette.text;
    ctx.font = `700 13px ${css("--font-sans")}`;
    ctx.textAlign = "left"; ctx.textBaseline = "top";
    ctx.fillText(String(options.panelLabel), 5, 3);
  }
  bindChartInteraction(canvas, (x, y) => {
    if (!labels.length || x < margin.left || x > width - margin.right || y < margin.top - 10 || y > height - margin.bottom + 24) return null;
    const index = Math.max(0, Math.min(labels.length - 1, Math.floor((x - margin.left) / Math.max(groupWidth, 1e-9))));
    return tooltipRows(labels[index], datasets.map((dataset, seriesIndex) => ({
      label: dataset.label || `系列 ${seriesIndex + 1}`,
      value: dataset.values[index] === null ? "—" : formatTooltipValue(dataset.values[index], dataset.tooltipDigits ?? options.tooltipDigits ?? options.axisDigits ?? 2, dataset.unit || options.unit || ""),
      color: seriesColor(dataset, seriesIndex, palette),
    })));
  });
  canvas.dataset.chartReady = "true";
}

export function drawHorizontalBars(canvas, rows, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawHorizontalBars(canvas, rows, options);
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const clean = (rows || []).map((row) => ({ ...row, value: finiteNumber(row.value) ?? 0 }));
  const margin = { left: options.leftMargin || 86, right: 48, top: 14, bottom: 12 };
  const max = Math.max(1e-9, options.max ?? Math.max(...clean.map((row) => Math.abs(row.value)), 1));
  const rowHeight = (height - margin.top - margin.bottom) / Math.max(1, clean.length);
  ctx.fillStyle = palette.surface; ctx.fillRect(0, 0, width, height);
  ctx.font = `9px ${css("--font-sans")}`;
  clean.forEach((row, index) => {
    const cy = margin.top + rowHeight * (index + 0.5);
    const h = Math.min(16, rowHeight * 0.44);
    const available = width - margin.left - margin.right;
    const w = Math.max(1, Math.abs(row.value) / max * available);
    ctx.fillStyle = palette.grid;
    ctx.fillRect(margin.left, cy - h / 2, available, h);
    ctx.fillStyle = natureColor(row.color, palette.blue);
    ctx.fillRect(margin.left, cy - h / 2, w, h);
    ctx.fillStyle = palette.text;
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    ctx.fillText(String(row.label), margin.left - 8, cy);
    ctx.textAlign = "left";
    ctx.fillText(`${formatNumber(row.value, options.digits ?? 1)}${options.unit || ""}`, Math.min(width - margin.right + 5, margin.left + w + 6), cy);
  });
  bindChartInteraction(canvas, (x, y) => {
    if (!clean.length || y < margin.top || y > height - margin.bottom) return null;
    const index = Math.max(0, Math.min(clean.length - 1, Math.floor((y - margin.top) / Math.max(rowHeight, 1e-9))));
    const row = clean[index];
    return tooltipRows(row.label, [{label:"变化", value:formatTooltipValue(row.value, options.digits ?? 2, options.unit || ""), color:natureColor(row.color, palette.blue)}]);
  });
  canvas.dataset.chartReady = "true";
}

export function drawSparkline(canvas, values, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawSparkline(canvas, values, options);
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const clean = (values || []).map(finiteNumber);
  const numeric = clean.filter((value) => value !== null);
  ctx.fillStyle = options.transparent ? "rgba(0,0,0,0)" : palette.surface;
  ctx.fillRect(0, 0, width, height);
  if (!numeric.length) return;
  let min = Math.min(...numeric), max = Math.max(...numeric);
  if (max - min < 1e-9) { min -= 1; max += 1; }
  const padX = 3, padY = 5;
  const xAt = (i) => padX + i * (width - padX * 2) / Math.max(1, clean.length - 1);
  const yAt = (v) => padY + (max - v) * (height - padY * 2) / (max - min);
  ctx.strokeStyle = natureColor(options.color, palette.blue);
  ctx.lineWidth = options.width || 2;
  ctx.beginPath();
  let active = false;
  clean.forEach((value, index) => {
    if (value === null) { active = false; return; }
    if (!active) { ctx.moveTo(xAt(index), yAt(value)); active = true; }
    else ctx.lineTo(xAt(index), yAt(value));
  });
  ctx.stroke();
  bindChartInteraction(canvas, (x) => {
    if (!clean.length) return null;
    const index = Math.max(0, Math.min(clean.length - 1, Math.round((x - padX) / Math.max(1, width - padX * 2) * Math.max(1, clean.length - 1))));
    return tooltipRows(options.labels?.[index] ?? `#${index + 1}`, [{label:options.label || "数值", value:clean[index] === null ? "—" : formatTooltipValue(clean[index], options.tooltipDigits ?? 2, options.unit || ""), color:natureColor(options.color, palette.blue)}]);
  });
  canvas.dataset.chartReady = "true";
}

export function drawScatterChart(canvas, points, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawScatterChart(canvas, points, options);
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const clean = (points || []).map((point, index) => ({
    ...point,
    index,
    x: finiteNumber(point.x),
    y: finiteNumber(point.y),
    z: finiteNumber(point.z),
  })).filter((point) => point.x !== null && point.y !== null);
  const zValues = clean.map((point) => point.z).filter((value) => value !== null);
  const fontSize = options.fontSize || 10;
  const margin = { left: fontSize > 11 ? 76 : 62, right: 28, top: zValues.length && options.zLabel ? 42 : 28, bottom: fontSize > 11 ? 64 : 48 };
  const plotWidth = width - margin.left - margin.right;
  const plotHeight = height - margin.top - margin.bottom;
  const xs = clean.map((point) => point.x);
  const ys = clean.map((point) => point.y);
  let xmin = options.xMin ?? (options.includeZeroX === false && xs.length ? Math.min(...xs) : Math.min(...xs, 0));
  let xmax = options.xMax ?? (options.includeZeroX === false && xs.length ? Math.max(...xs) : Math.max(...xs, 1));
  const allZeroY = options.restrained && ys.length > 0 && ys.every((value) => Math.abs(value) < 1e-12);
  let ymin = options.yMin ?? Math.min(...ys, 0);
  let ymax = options.yMax ?? Math.max(...ys, 1);
  if (allZeroY) { ymin = -1; ymax = 1; }
  if (Math.abs(xmax - xmin) < 1e-9) { xmin -= 1; xmax += 1; }
  if (Math.abs(ymax - ymin) < 1e-9) { ymin -= 1; ymax += 1; }
  const xpad = (xmax - xmin) * 0.08, ypad = (ymax - ymin) * 0.08;
  xmin -= xpad; xmax += xpad; ymin -= ypad; ymax += ypad;
  const xAt = (value) => margin.left + (value - xmin) * plotWidth / (xmax - xmin);
  const yAt = (value) => margin.top + (ymax - value) * plotHeight / (ymax - ymin);
  ctx.fillStyle = palette.surface; ctx.fillRect(0, 0, width, height);
  ctx.strokeStyle = palette.text; ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(margin.left, margin.top);
  ctx.lineTo(margin.left, height - margin.bottom);
  ctx.lineTo(width - margin.right, height - margin.bottom);
  ctx.stroke();
  ctx.font = `${fontSize}px ${css("--font-sans")}`;
  for (let tick = 0; tick <= 4; tick += 1) {
    const xv = xmin + (xmax - xmin) * tick / 4;
    const yv = ymin + (ymax - ymin) * tick / 4;
    const x = xAt(xv), y = yAt(yv);
    ctx.strokeStyle = palette.text; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, height - margin.bottom); ctx.lineTo(x, height - margin.bottom + 4); ctx.stroke();
    if (!allZeroY || tick === 2) { ctx.beginPath(); ctx.moveTo(margin.left - 4, y); ctx.lineTo(margin.left, y); ctx.stroke(); }
    ctx.fillStyle = palette.text; ctx.textAlign = "center"; ctx.textBaseline = "top";
    ctx.fillText(formatNumber(xv, options.xDigits ?? 1), x, height - margin.bottom + 8);
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    if (!allZeroY || tick === 2) ctx.fillText(formatNumber(yv, options.yDigits ?? 1), margin.left - 8, y);
  }
  if (allZeroY) {
    ctx.strokeStyle = palette.grid;
    ctx.beginPath(); ctx.moveTo(margin.left, yAt(0)); ctx.lineTo(width - margin.right, yAt(0)); ctx.stroke();
    ctx.fillStyle = palette.text; ctx.textAlign = "center"; ctx.textBaseline = "top";
    ctx.fillText("候选方案弃电均为 0 kWh", margin.left + plotWidth / 2, margin.top + 12);
  }
  const zMin = zValues.length ? Math.min(...zValues) : 0;
  const zMax = zValues.length ? Math.max(...zValues) : 1;
  clean.forEach((point) => {
    const zRatio = point.z === null || zMax - zMin < 1e-12 ? 0.45 : (point.z - zMin) / (zMax - zMin);
    const radius = point.selected ? 7.5 : 5.2;
    ctx.beginPath(); ctx.arc(xAt(point.x), yAt(point.y), radius, 0, Math.PI * 2);
    ctx.fillStyle = options.restrained ? (point.selected ? "#356481" : "#818a92") : point.selected ? (options.selectedColor || palette.red) : multiStopColor([[0,114,178], [86,180,233], [0,158,115]], zRatio);
    ctx.fill();
    ctx.lineWidth = point.selected ? 2.5 : 1;
    ctx.strokeStyle = point.selected ? "#ffffff" : "rgba(255,255,255,.9)";
    ctx.stroke();
    if (options.pointLabels) {
      ctx.font = `${point.selected ? "600 " : ""}${fontSize}px ${css("--font-sans")}`;
      ctx.fillStyle = palette.text; ctx.textAlign = "center"; ctx.textBaseline = "bottom";
      ctx.fillText(point.label || `G${point.index + 1}`, xAt(point.x), yAt(point.y) - (point.index % 2 ? 23 : 12));
    }
  });
  if (!options.restrained && zValues.length && options.zLabel) {
    const barWidth = Math.max(70, Math.min(130, width * 0.24));
    const barX = width - margin.right - barWidth;
    const barY = 15;
    for (let pixel = 0; pixel < Math.ceil(barWidth); pixel += 1) {
      const ratio = pixel / Math.max(1, barWidth - 1);
      ctx.fillStyle = multiStopColor([[0,114,178], [86,180,233], [0,158,115]], ratio);
      ctx.fillRect(barX + pixel, barY, 1.5, 6);
    }
    ctx.strokeStyle = palette.text;
    ctx.lineWidth = 0.6;
    ctx.strokeRect(barX, barY, barWidth, 6);
    ctx.fillStyle = palette.text;
    ctx.font = `8px ${css("--font-sans")}`;
    ctx.textBaseline = "bottom";
    ctx.textAlign = "left";
    ctx.fillText(`${options.zLabel}: ${formatTooltipValue(zMin, options.zDigits ?? 3, options.zUnit || "")}`, barX, barY - 2);
    ctx.textAlign = "right";
    ctx.fillText(formatTooltipValue(zMax, options.zDigits ?? 3, options.zUnit || ""), barX + barWidth, barY - 2);
  }
  ctx.fillStyle = palette.text; ctx.font = `${fontSize}px ${css("--font-sans")}`;
  ctx.textAlign = "center"; ctx.textBaseline = "bottom";
  ctx.fillText(options.xLabel || "X", margin.left + plotWidth / 2, height - 4);
  ctx.save(); ctx.translate(12, margin.top + plotHeight / 2); ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center"; ctx.textBaseline = "top"; ctx.fillText(options.yLabel || "Y", 0, 0); ctx.restore();
  bindChartInteraction(canvas, (x, y) => {
    if (!clean.length) return null;
    let nearest = null, distance = Infinity;
    clean.forEach((point) => {
      const dx = xAt(point.x) - x, dy = yAt(point.y) - y;
      const d2 = dx * dx + dy * dy;
      if (d2 < distance) { distance = d2; nearest = point; }
    });
    if (!nearest || distance > 24 * 24) return null;
    return tooltipRows(nearest.label || `方案 ${nearest.index + 1}`, [
      {label:options.xLabel || "X", value:formatTooltipValue(nearest.x, options.xDigits ?? 2, options.xUnit || ""), color:palette.green},
      {label:options.yLabel || "Y", value:formatTooltipValue(nearest.y, options.yDigits ?? 2, options.yUnit || ""), color:palette.blue},
      ...(nearest.z === null ? [] : [{label:options.zLabel || "第三指标", value:formatTooltipValue(nearest.z, options.zDigits ?? 3, options.zUnit || ""), color:palette.amber}]),
    ]);
  });
  canvas.dataset.chartReady = "true";
}

export function drawRadarChart(canvas, axes, rawDatasets, options = {}) {
  if (!canvas) return;
  canvas._chartRedraw = () => drawRadarChart(canvas, axes, rawDatasets, options);
  const labels = (axes || []).map(String);
  const count = Math.max(1, labels.length);
  const datasets = (rawDatasets || []).map((dataset) => ({
    ...dataset,
    values: Array.from({ length: count }, (_, index) => finiteNumber(dataset.values?.[index]) ?? 0),
  }));
  const { context: ctx, width, height } = setupCanvas(canvas);
  const palette = chartPalette();
  const max = finiteNumber(options.max) ?? Math.max(1, ...datasets.flatMap((d)=>d.values));
  const margin = { left: Math.max(86, Math.min(126, width * .27)), right: 20, top: datasets.length > 3 ? 52 : 38, bottom: 38 };
  const plotWidth = width - margin.left - margin.right;
  const plotHeight = height - margin.top - margin.bottom;
  const xAt = (value) => margin.left + Math.max(0, Math.min(max, value)) / Math.max(max, 1e-9) * plotWidth;
  const yAt = (index) => margin.top + (index + .5) * plotHeight / count;
  ctx.fillStyle = palette.surface;
  ctx.fillRect(0, 0, width, height);

  ctx.font = `8px ${css("--font-sans")}`;
  let legendX = margin.left;
  let legendY = 10;
  datasets.forEach((dataset, datasetIndex) => {
    const color = natureColor(dataset.color, [palette.blue, palette.green, palette.amber, palette.violet][datasetIndex % 4]);
    const label = String(dataset.label || `系列 ${datasetIndex + 1}`);
    const itemWidth = 20 + ctx.measureText(label).width + 12;
    if (legendX + itemWidth > width - margin.right && legendX > margin.left) { legendX = margin.left; legendY += 15; }
    const shape = dataset.marker || ["circle", "square", "triangle", "diamond"][datasetIndex % 4];
    drawMarker(ctx, shape, legendX + 4, legendY + 3, 2.8, color, palette.surface);
    ctx.fillStyle = palette.text;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(label, legendX + 12, legendY + 3);
    legendX += itemWidth;
  });

  ctx.font = `9px ${css("--font-sans")}`;
  for (let i = 0; i < count; i += 1) {
    const y = yAt(i);
    ctx.strokeStyle = palette.grid;
    ctx.lineWidth = .7;
    ctx.beginPath(); ctx.moveTo(margin.left, y); ctx.lineTo(width - margin.right, y); ctx.stroke();
    ctx.fillStyle = palette.text;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(labels[i] || `指标${i + 1}`, margin.left - 8, y);
  }

  const axisY = height - margin.bottom + 3;
  ctx.strokeStyle = palette.text;
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(margin.left, axisY); ctx.lineTo(width - margin.right, axisY); ctx.stroke();
  for (let tick = 0; tick <= 4; tick += 1) {
    const value = max * tick / 4;
    const x = xAt(value);
    ctx.beginPath(); ctx.moveTo(x, axisY); ctx.lineTo(x, axisY + 4); ctx.stroke();
    ctx.fillStyle = palette.text;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText(options.valueFormat ? options.valueFormat(value) : formatNumber(value, options.tooltipDigits ?? 2), x, axisY + 6);
  }
  ctx.font = `9px ${css("--font-sans")}`;
  ctx.textAlign = "center";
  ctx.textBaseline = "bottom";
  ctx.fillText(options.xLabel || "归一化得分", margin.left + plotWidth / 2, height - 1);

  const plotted = [];
  datasets.forEach((dataset, datasetIndex) => {
    const color = natureColor(dataset.color, [palette.blue, palette.green, palette.amber, palette.violet][datasetIndex % 4]);
    const shape = dataset.marker || ["circle", "square", "triangle", "diamond"][datasetIndex % 4];
    const offset = (datasetIndex - (datasets.length - 1) / 2) * Math.min(6, 18 / Math.max(1, datasets.length));
    dataset.values.forEach((value, i) => {
      const x = xAt(value);
      const y = yAt(i) + offset;
      drawMarker(ctx, shape, x, y, dataset.markerSize || 3.5, color, palette.surface);
      plotted.push({ x, y, axisIndex: i, datasetIndex });
    });
  });
  bindChartInteraction(canvas, (x, y) => {
    if (!plotted.length) return null;
    let nearest = plotted[0], best = Infinity;
    plotted.forEach((point) => {
      const d2 = (point.x - x) ** 2 + (point.y - y) ** 2;
      if (d2 < best) { best = d2; nearest = point; }
    });
    if (best > 24 * 24) return null;
    return tooltipRows(labels[nearest.axisIndex], datasets.map((dataset, index) => ({
      label: dataset.label || `系列 ${index + 1}`,
      value: options.valueFormat ? options.valueFormat(dataset.values[nearest.axisIndex]) : formatTooltipValue(dataset.values[nearest.axisIndex], options.tooltipDigits ?? 2),
      color: natureColor(dataset.color, [palette.blue, palette.green, palette.amber, palette.violet][index % 4]),
    })));
  });
  canvas.dataset.chartReady = "true";
}
