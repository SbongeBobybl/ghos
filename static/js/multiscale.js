"use strict";

import { csvCapacityBasis } from "./forecast-capacity.js";

import { api } from "./api.js";
import { chartPalette, drawBarChart, drawLineChart, drawRadarChart, drawScatterChart, legendHtml } from "./charts.js";
import { announceError, downloadBlob, escapeHtml, finiteNumber, formatNumber, operationProgressMarkup, store, syncOperationProgress, toast } from "./state.js";
import { icon } from "./icons.js";
import { buildRealtimeState } from "./realtime-state.js";
import { forecastQualityReview, windResourceDiagnostics } from "./forecast-diagnostics.js";

function measurementStatusText(value) {
  const raw = String(value || "unknown");
  return ({ no_data:"暂无数据", missing:"暂无数据", unknown:"待核验", fresh:"新鲜", stale:"已过期", clock_skew:"时钟偏差", measured_valid:"实测有效", measured_stale:"实测陈旧", measured_suspect:"实测待核验", model_valid:"模式数据有效", simulated:"模拟数据" })[raw] || raw;
}
function measurementStatusSummary(source) {
  return [...new Set([measurementStatusText(source.quality), measurementStatusText(source.freshness)])].join(" · ");
}

let runningForecast = false;
let runningMultiscale = false;
let runningRealtime = false;
let lastRealtimeError = { message: "", at: 0 };
let playbackIndex = 0;
let playbackTimer = null;
let playbackSpeed = 1;
let dataHubLoading = false;
let deviceBusy = false;
let syncingOnlineHistory = false;
let liveFetching = false;
let liveStepRunning = false;
let liveSource = "online";
let liveAutoEnabled = false;
let liveAutoTimer = null;
let deviceMonitorTimer = null;
let forecastProgress = null;
let multiscaleProgress = null;
let forecastProgressTimer = null;
let multiscaleProgressTimer = null;
const rollingDraft = { trigger: 3, threads: 0, open: false };
// Keep the user's disclosure choice for this forecast, not for a newly generated forecast.
const forecastDisclosureState = new WeakMap();

function restoreForecastDisclosure(root, forecast) {
  const details = root.querySelector("#forecastTraceDetails");
  if (details && forecast) details.open = forecastDisclosureState.get(forecast) === true;
}

function stopMtsProgressTimer(kind) {
  const timer = kind === "forecast" ? forecastProgressTimer : multiscaleProgressTimer;
  if (timer !== null) window.clearInterval(timer);
  if (kind === "forecast") forecastProgressTimer = null;
  else multiscaleProgressTimer = null;
}

function beginMtsProgress(kind, stageLabel) {
  const snapshot = {
    state: "running",
    stage: "running",
    stage_label: stageLabel,
    percent: null,
    completed_units: null,
    total_units: null,
    client_pending: true,
    _client_started_ms: Date.now(),
  };
  if (kind === "forecast") forecastProgress = snapshot;
  else multiscaleProgress = snapshot;
  stopMtsProgressTimer(kind);
  const timer = window.setInterval(() => {
    if (!String(window.location.hash || "").includes("multiscale")) { stopMtsProgressTimer(kind); return; }
    const current = kind === "forecast" ? forecastProgress : multiscaleProgress;
    syncOperationProgress(document, `${kind}-calculation`, current, { unitLabel: kind === "forecast" ? "训练阶段" : "滚动窗口" });
  }, 1000);
  if (kind === "forecast") forecastProgressTimer = timer;
  else multiscaleProgressTimer = timer;
}

function clearMtsProgress(kind) {
  stopMtsProgressTimer(kind);
  if (kind === "forecast") forecastProgress = null;
  else multiscaleProgress = null;
}

function receiveRollingProgress(snapshot) {
  multiscaleProgress = { ...snapshot, _client_started_ms: multiscaleProgress?._client_started_ms ?? Date.now() };
  syncOperationProgress(document, "multiscale-calculation", multiscaleProgress, { unitLabel: "滚动窗口" });
}

function failMtsProgress(kind, message) {
  stopMtsProgressTimer(kind);
  const current = kind === "forecast" ? forecastProgress : multiscaleProgress;
  const failed = { ...current, state: "failed", stage: "failed", stage_label: `计算停止 ${message}` };
  if (kind === "forecast") forecastProgress = failed;
  else multiscaleProgress = failed;
}

const REQUIRED_HISTORY_DAYS = 60;
const RECOMMENDED_HISTORY_DAYS = 60;

function stopPlayback() {
  if (playbackTimer) window.clearInterval(playbackTimer);
  playbackTimer = null;
  document.querySelector("#mtsPlay")?.setAttribute("data-playing", "false");
  const button = document.querySelector("#mtsPlay");
  if (button) button.textContent = "播放";
}

function strictHistoryNumber(value) {
  if (value === null || value === undefined || typeof value === "boolean") return null;
  if (typeof value === "string" && !value.trim()) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function normalizedHistory(history) {
  if (!history || typeof history !== "object") return null;
  const keys = ["wind_kw", "pv_kw", "load_kw"];
  const out = { _meta: { ...(history._meta || {}) } };
  for (const key of keys) {
    const rows = Array.isArray(history[key]) ? history[key] : [];
    if (rows.length < REQUIRED_HISTORY_DAYS || rows.some((row) => !Array.isArray(row) || row.length !== 24)) return null;
    out[key] = rows.map((row) => row.map(strictHistoryNumber));
    if (out[key].some((row) => row.some((value) => value === null))) return null;
  }
  for (const key of ["dates", "timestamps"]) if (Array.isArray(history[key])) out[key] = [...history[key]];
  for (const key of ["weather", "raw_weather", "conversion"]) if (history[key] && typeof history[key] === "object") out[key] = history[key];
  return out;
}

function historyInfo(history) {
  const h = normalizedHistory(history);
  if (!h) return { label: "未导入", detail: `需要最近 ${REQUIRED_HISTORY_DAYS} 个完整日`, ready: false, sample: false, online: false, verified: false };
  const meta = h._meta || {};
  const sample = meta.source === "simulation_sample_not_measured";
  const online = meta.source === "open_meteo_archive" || ["reanalysis", "model_forecast"].includes(meta.source_type);
  const actualDays = strictHistoryNumber(meta.actual_days) ?? h.wind_kw.length;
  const hourlyPoints = strictHistoryNumber(meta.hourly_points) ?? actualDays * 24;
  const missingPoints = strictHistoryNumber(meta.missing_points);
  const requestStatus = String(meta.request_status || "");
  const provenanceComplete = Boolean(
    meta.start_date && meta.end_date && meta.fetched_at && meta.timezone
    && /^[a-f0-9]{64}$/i.test(String(meta.response_sha256 || ""))
    && meta.validation?.status === "validated"
  );
  const verified = online
    && (["success", "degraded_cached", "network_failed_using_validated_cache"].includes(requestStatus) || meta.retrieval_status === "degraded_cached")
    && actualDays >= REQUIRED_HISTORY_DAYS
    && hourlyPoints >= REQUIRED_HISTORY_DAYS * 24
    && missingPoints === 0
    && provenanceComplete;
  let detail = h._meta?.filename || "用户导入历史";
  if (sample) detail = "仿真样例 · 非现场实测";
  if (!sample && !online) detail = "本地导入 · 未经联网来源验证";
  if (online) {
    const range = meta.start_date && meta.end_date ? `${meta.start_date} → ${meta.end_date}` : "日期范围待核验";
    detail = `${verified ? "已核验" : "待核验"} · ${range} · Open-Meteo 模式/再分析（非现场实测）`;
  }
  return { label: `${actualDays} 个完整历史日 · ${hourlyPoints} h`, detail, ready: true, sample, online, verified, requestStatus };
}

function dayAheadInfo(state) {
  const plan = state?.dayAheadPlan;
  const ready = Boolean(plan?.run_id && ["AC_FEASIBLE_NATIVE", "PRELIMINARY_AC_FEASIBLE", "OPTIMAL", "OPTIMAL_WITHIN_GAP", "FEASIBLE_WITH_GAP"].includes(String(plan?.status || "")));
  return { ready, runId: ready ? plan.run_id : null, status: plan?.status || null };
}

function parseHistoryCsv(text, filename = "history.csv") {
  const lines = String(text || "").replace(/^\uFEFF/, "").split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
  if (lines.length < REQUIRED_HISTORY_DAYS * 24 + 1) throw new Error(`历史 CSV 至少需要 ${REQUIRED_HISTORY_DAYS} 个完整日 × 24 行`);
  const header = lines[0].split(",").map((x) => x.trim().toLowerCase());
  const capacityBasis = csvCapacityBasis(header, lines.slice(1));
  const iw = header.indexOf("wind_kw"), ip = header.indexOf("pv_kw"), il = header.indexOf("load_kw");
  if (iw < 0 || ip < 0 || il < 0) throw new Error("CSV 必须包含 wind_kw, pv_kw, load_kw 三列");
  const iday = Math.max(header.indexOf("date"), header.indexOf("day"));
  const ihour = header.indexOf("hour");
  const groups = new Map();
  lines.slice(1).forEach((line, idx) => {
    const cols = line.split(",").map((x) => x.trim());
    const key = iday >= 0 ? cols[iday] : String(Math.floor(idx / 24));
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push({ hour: ihour >= 0 ? strictHistoryNumber(cols[ihour]) : idx % 24, wind: strictHistoryNumber(cols[iw]), pv: strictHistoryNumber(cols[ip]), load: strictHistoryNumber(cols[il]) });
  });
  const history = { _meta: { source: "user_imported_history", source_type: "imported", request_status: "imported_unverified", filename, imported_at: new Date().toISOString(), renewable_capacity_basis: capacityBasis }, wind_kw: [], pv_kw: [], load_kw: [] };
  for (const rows0 of groups.values()) {
    const rows = [...rows0].sort((a, b) => a.hour - b.hour);
    if (rows.length !== 24 || rows.some((r, index) => r.hour !== index || ![r.wind, r.pv, r.load].every((value) => value !== null))) continue;
    history.wind_kw.push(rows.map((r) => r.wind));
    history.pv_kw.push(rows.map((r) => r.pv));
    history.load_kw.push(rows.map((r) => r.load));
  }
  const valid = normalizedHistory(history);
  if (!valid) throw new Error(`未找到至少 ${REQUIRED_HISTORY_DAYS} 个有效的 24 h 历史日`);
  return valid;
}

async function importHistoryFile(file) {
  if (!file) return;
  const text = await file.text();
  let history;
  if (file.name.toLowerCase().endsWith(".json")) {
    const parsed = JSON.parse(text);
    const raw = parsed.history || parsed;
    if (raw._meta?.renewable_capacity_basis) raw._meta.renewable_capacity_basis = { ...raw._meta.renewable_capacity_basis, mode: "absolute_power" };
    raw._meta = { ...(raw._meta || {}), import_claimed_source: raw._meta?.source || null, source: "user_imported_history", source_type: "imported", request_status: "imported_unverified", filename: file.name, imported_at: new Date().toISOString() };
    history = normalizedHistory(raw);
    if (!history) throw new Error(`JSON 需要 wind_kw / pv_kw / load_kw，且每类至少 ${REQUIRED_HISTORY_DAYS} 个 24 点历史日`);
  } else history = parseHistoryCsv(text, file.name);
  stopPlayback(); playbackIndex = 0;
  store.set({ forecastHistory: history, forecastResult: null, dayAheadPlan: null, multiscaleResult: null, realtimeResult: null }, "forecast-history-imported");
  toast(`已导入 ${history.wind_kw.length} 个历史日 日前预测需重新计算`, "success");
}

async function loadSimulationHistory() {
  try {
    const response = await fetch("/static/data/simulation_history_sample.json", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const history = normalizedHistory(await response.json());
    if (!history) throw new Error("样例历史格式无效");
    stopPlayback(); playbackIndex = 0;
    store.set({ forecastHistory: history, forecastResult: null, dayAheadPlan: null, multiscaleResult: null, realtimeResult: null }, "simulation-history-loaded");
    toast("已载入仿真样例历史 该数据不是现场实测", "warning");
  } catch (error) { announceError(`仿真样例历史载入失败 ${error.message}`); }
}

function downloadHistoryTemplate() {
  const rows = ["date,hour,wind_kw,pv_kw,load_kw,wind_capacity_kw,pv_capacity_kw"];
  const end = new Date(); end.setDate(end.getDate() - 1);
  const start = new Date(end); start.setDate(end.getDate() - (RECOMMENDED_HISTORY_DAYS - 1));
  for (let d = 0; d < RECOMMENDED_HISTORY_DAYS; d += 1) {
    const day = new Date(start); day.setDate(start.getDate() + d);
    const date = `${day.getFullYear()}-${String(day.getMonth()+1).padStart(2,"0")}-${String(day.getDate()).padStart(2,"0")}`;
    for (let h = 0; h < 24; h += 1) rows.push(`${date},${h},,,,,`);
  }
  downloadBlob(`\ufeff${rows.join("\n")}`, "wind-pv-load-history-template.csv", "text/csv;charset=utf-8");
}

function workflowStrip(state) {
  const history = historyInfo(state.forecastHistory);
  const forecastReady = Boolean(state.forecastResult?.wind?.forecast?.length);
  const dayAhead = dayAheadInfo(state);
  const rollingReady = Boolean(state.multiscaleResult?.labels?.length);
  const stages = [
    ["历史数据", history.ready ? "done" : "active"],
    ["日前预测", forecastReady ? "done" : history.ready ? "active" : ""],
    ["日前调度", dayAhead.ready ? "done" : forecastReady ? "active" : ""],
    ["滚动执行", rollingReady ? "done" : dayAhead.ready ? "active" : ""],
  ];
  return `<nav class="mts-workflow-strip ux25-stepper" aria-label="多时间尺度流程">${stages.map(([title,status],i)=>`<div class="ux25-step ${status}"><span>${status === "done" ? "✓" : String(i+1).padStart(2,"0")}</span><strong>${title}</strong></div>${i<stages.length-1?'<i></i>':''}`).join("")}</nav>`;
}

function fmtTs(ts) {
  if (!ts) return "—";
  try { return new Date(ts).toLocaleString("zh-CN", { hour12: false }); }
  catch { return String(ts); }
}

function dataSourcePresentation(measurement, status = {}) {
  const raw = String(measurement?.source_type || status.source_type || measurement?.source || "").toLowerCase();
  const source = String(measurement?.source || "尚无数据");
  let type = raw;
  if (!type || !["sensor", "model_forecast", "reanalysis", "simulation", "imported"].includes(type)) {
    if (/rs485|modbus|device|sensor/.test(raw)) type = "sensor";
    else if (/simulat/.test(raw)) type = "simulation";
    else if (/archive|era5|reanalysis/.test(raw)) type = "reanalysis";
    else if (/open.?meteo|forecast|online/.test(raw)) type = "model_forecast";
    else type = "unknown";
  }
  const labels = {
    sensor: "物理实测",
    model_forecast: "天气模式",
    reanalysis: "网格再分析",
    simulation: "模拟 / 非实测",
    imported: "用户导入",
    unknown: "来源未核验",
  };
  const quality = String(measurement?.quality_state || measurement?.quality || status.quality_state || "unknown");
  const freshnessValue = measurement?.freshness || status.freshness || "unknown";
  const freshness = String(typeof freshnessValue === "object" ? freshnessValue.status || "unknown" : freshnessValue);
  const ageSeconds = finiteNumber(measurement?.age_seconds ?? (typeof freshnessValue === "object" ? freshnessValue.age_seconds : null) ?? status.latest_device_age_seconds);
  return { type, label: labels[type], source, quality, freshness, ageSeconds };
}

function historyProvenance(history, info) {
  const meta = history?._meta || {};
  if (!info.ready) return `<div class="history-proof pending"><strong>等待 60 日数据</strong><span>缺测、空值或不足 1,440 个逐小时点时，预测入口保持锁定。</span></div>`;
  if (!info.online) return `<div class="history-proof ${info.sample ? "simulation" : "imported"}"><strong>${info.sample ? "SIMULATED · NOT MEASURED" : "IMPORTED · UNVERIFIED"}</strong><span>${escapeHtml(info.detail)}</span></div>`;
  const statusLabels = { success: "联网校验通过", degraded_cached: "网络失败 · 使用已校验缓存", network_failed_using_validated_cache: "网络失败 · 使用已校验缓存", error: "同步失败" };
  const actualDays = strictHistoryNumber(meta.actual_days) ?? history.wind_kw?.length ?? 0;
  const hourlyPoints = strictHistoryNumber(meta.hourly_points) ?? actualDays * 24;
  const missingPoints = strictHistoryNumber(meta.missing_points);
  const grid = meta.grid_lat !== undefined && meta.grid_lon !== undefined ? `${formatNumber(meta.grid_lat,4)}, ${formatNumber(meta.grid_lon,4)}` : "—";
  return `<div class="history-proof ${info.verified ? "verified" : "warning"}">
    <div class="history-proof-head"><strong>${statusLabels[info.requestStatus] || "来源待核验"}</strong><span>${escapeHtml(String(meta.source_type || "reanalysis"))}</span></div>
    <div class="history-proof-grid">
      <div><span>完整日期</span><b>${escapeHtml(String(meta.start_date || "—"))} → ${escapeHtml(String(meta.end_date || "—"))}</b></div>
      <div><span>逐小时覆盖</span><b>${formatNumber(actualDays,0)} d / ${formatNumber(hourlyPoints,0)} h</b></div>
      <div><span>缺失点</span><b>${missingPoints === null ? "待校验" : formatNumber(missingPoints,0)}</b></div>
      <div><span>缓存状态</span><b>${escapeHtml(String(meta.cache_status || "—"))}</b></div>
      <div><span>实际网格</span><b>${grid}</b></div>
      <div><span>获取时间</span><b>${escapeHtml(fmtTs(meta.fetched_at))}</b></div>
      <div><span>数据集 / 模型</span><b>${escapeHtml(String(meta.model || "Open-Meteo Archive"))}</b></div>
      <div><span>时区 / 风速单位</span><b>${escapeHtml(String(meta.timezone || "Asia/Shanghai"))} · m s⁻¹</b></div>
      <div><span>响应 SHA-256</span><b title="${escapeHtml(String(meta.response_sha256 || ""))}">${escapeHtml(String(meta.response_sha256 || "—").slice(0,16))}${meta.response_sha256 ? "…" : ""}</b></div>
      <div><span>许可</span><b>${escapeHtml(String(meta.license || "CC BY 4.0"))}</b></div>
    </div>
    <p><strong>边界声明：</strong>Open-Meteo 是天气模式/再分析，不是现场传感器实测；辐射为小时统计，负荷若无历史测量则为场景估算。<a href="https://open-meteo.com/en/docs/historical-weather-api" target="_blank" rel="noreferrer">Weather data by Open-Meteo.com</a></p>
  </div>`;
}

function dataHubPanel(state) {
  const status = state.dataHubStatus || {};
  const cfg = state.dataHubConfig || status.config || {};
  const device = state.deviceStatus || {};
  const deviceCfg = device.config || {};
  const acq = device.acquisition || {};
  const latest = status.latest || null;
  const latestDevice = status.latest_device || null;
  const info = historyInfo(state.forecastHistory);
  const windowDays = Number(state.forecastHistory?._meta?.history_window_days || cfg.history_window_days || 60);
  const lat = cfg.latitude ?? "";
  const lon = cfg.longitude ?? "";
  const sourceView = dataSourcePresentation(latest, status);
  const latestSource = escapeHtml(sourceView.source);
  const latestQuality = escapeHtml(measurementStatusSummary(sourceView));
  const wind = finiteNumber(latest?.wind_speed_ms);
  const irr = finiteNumber(latest?.irradiance_wm2);
  const load = finiteNumber(latest?.load_kw);
  const selectedPort = String(deviceCfg.port || "").trim();
  const connectionReady = Boolean(device.serial_available && selectedPort);
  const pipelineMode = latestDevice ? "物理实测已入库" : "等待物理设备";
  const serialLabel = !device.serial_available ? "串口驱动未就绪" : selectedPort ? `${selectedPort} · 已配置` : "尚未配置 COM 口";
  return `<section class="mts-datahub mts-datahub-compact">
    <div class="mts-datahub-head"><div><span>01 / 数据准备</span><h3>历史数据与现场接入</h3></div><div class="datahub-health"><i data-live-health-dot class="${latest ? "online" : ""}"></i><span data-live-health-text>${latest ? `最近更新 ${fmtTs(latest.timestamp)}` : "等待数据"}</span></div></div>
    <div class="mts-datahub-grid">
      <div class="datahub-block history-source-block">
        <div class="datahub-block-title"><h4>日前训练集</h4><strong>${info.ready ? escapeHtml(info.label) : "尚未准备"}</strong></div>
        <p class="datahub-help">选择站点与历史窗口，获取数据或导入已有记录。</p>
        <div class="datahub-inline-fields">
          <label><span>历史窗口</span><select id="historyWindow"><option value="60" ${windowDays===60?"selected":""}>60 日</option><option value="90" ${windowDays===90?"selected":""}>90 日</option><option value="180" ${windowDays===180?"selected":""}>180 日</option></select></label>
          <label><span>纬度</span><input id="dataLatitude" type="number" min="-90" max="90" step="0.0001" value="${escapeHtml(String(lat))}" placeholder="例如 30.67"></label>
          <label><span>经度</span><input id="dataLongitude" type="number" min="-180" max="180" step="0.0001" value="${escapeHtml(String(lon))}" placeholder="例如 104.06"></label>
        </div>
        <div class="history-input-actions"><button id="syncOnlineHistory" class="button primary" type="button" ${syncingOnlineHistory ? "disabled" : ""}>${syncingOnlineHistory ? "联网校验中" : "获取在线历史"}</button><input id="historyFile" type="file" accept=".csv,.json" hidden><button id="importHistory" class="button quiet" type="button">导入文件</button><button id="loadSimulationHistory" class="text-button" type="button">仿真样例</button><button id="downloadHistoryTemplate" class="text-button" type="button">CSV 模板</button></div>
        <small class="history-readiness">${escapeHtml(info.detail)}${state.forecastHistory?._meta?.load_quality === "estimated_not_measured" ? " · 当前负荷非实测" : ""}</small>
        <details class="mts-trace-details"><summary><span>来源与数据校验</span><b aria-hidden="true">展开</b></summary>${historyProvenance(state.forecastHistory, info)}</details>
      </div>
      <div class="datahub-block live-source-block">
        <div class="datahub-block-title"><h4>最新环境数据</h4><strong data-live-source-label class="source-badge source-${sourceView.type}">${escapeHtml(sourceView.label)}</strong></div>
        <p class="datahub-help">物理实测和天气模式数据分开标识。</p>
        <div class="datahub-live-kpis"><div><span>风速</span><b data-live-wind>${wind===null?"—":`${formatNumber(wind,2)} m/s`}</b></div><div><span>辐照度</span><b data-live-irradiance>${irr===null?"—":`${formatNumber(irr,0)} W/m²`}</b></div><div><span>负荷</span><b data-live-load>${load===null?"—":`${formatNumber(load,0)} kW`}</b></div></div>
        <div class="datahub-live-actions"><button id="fetchLiveNow" class="button quiet" type="button" ${liveFetching ? "disabled" : ""}>${liveFetching ? "获取中" : "刷新模式气象"}</button><span data-live-quality>${latestQuality}</span></div>
        <details class="live-source-details"><summary>数据来源与时效</summary><small data-live-source-identity class="source-identity">${latestSource} · ${sourceView.ageSeconds === null ? escapeHtml(measurementStatusText(sourceView.freshness)) : `${formatNumber(sourceView.ageSeconds,0)} s 前`}</small></details>
      </div>
    </div>
    <details class="device-source-block lab-device-block" ${acq.running || acq.last_error ? "open" : ""}>
      <summary><span>现场设备 · RS485</span><strong data-device-pipeline>${acq.running ? "采集中" : pipelineMode}</strong></summary>
      <div class="device-connection-body"><div class="device-quick-state" aria-live="polite"><span data-device-serial>${serialLabel}</span><span data-device-samples>${acq.samples ? `已采 ${formatNumber(acq.samples,0)} 次` : "尚未采样"}</span><em data-device-error title="${escapeHtml(acq.last_error || "")}" ${acq.last_error ? "" : "hidden"}>通信异常</em></div><div class="device-actions"><button id="readDeviceOnce" class="button secondary" type="button" ${deviceBusy || !connectionReady?"disabled":""}>读取一次</button><button id="toggleAcquisition" class="button ${acq.running?"quiet":"primary"}" type="button" ${deviceBusy || (!acq.running && !connectionReady)?"disabled":""}>${acq.running?"停止采集":"连续采集"}</button><a class="button quiet" href="#/devices">设备设置</a></div></div>
    </details>
  </section>`;
}
function readDataLocation() {
  const lat = finiteNumber(document.querySelector("#dataLatitude")?.value);
  const lon = finiteNumber(document.querySelector("#dataLongitude")?.value);
  if (lat === null || lon === null || lat < -90 || lat > 90 || lon < -180 || lon > 180) throw new Error("请填写有效纬度和经度");
  return { lat, lon };
}

function deviceConnectionState(device = store.get().deviceStatus || {}) {
  const port = String(device.config?.port || "").trim();
  return { port, ready: Boolean(device.serial_available && port) };
}

function patchDataHubPanel(state) {
  const root = document.querySelector('.page-root[data-route-page="multiscale"]');
  if (!root) return;
  const status = state.dataHubStatus || {};
  const device = state.deviceStatus || {};
  const acq = device.acquisition || {};
  const latest = status.latest || null;
  const latestDevice = status.latest_device || null;
  const sourceView = dataSourcePresentation(latest, status);
  const wind = finiteNumber(latest?.wind_speed_ms);
  const irradiance = finiteNumber(latest?.irradiance_wm2);
  const load = finiteNumber(latest?.load_kw);
  const connection = deviceConnectionState(device);
  const serialLabel = !device.serial_available ? "串口驱动未就绪" : connection.port ? `${connection.port} · 已配置` : "尚未配置 COM 口";
  const setText = (selector, value) => {
    const node = root.querySelector(selector);
    if (node) node.textContent = value;
  };

  const healthDot = root.querySelector("[data-live-health-dot]");
  healthDot?.classList.toggle("online", Boolean(latest));
  setText("[data-live-health-text]", latest ? `最近更新 ${fmtTs(latest.timestamp)}` : "等待数据");
  const sourceLabel = root.querySelector("[data-live-source-label]");
  if (sourceLabel) {
    sourceLabel.className = `source-badge source-${sourceView.type}`;
    sourceLabel.textContent = sourceView.label;
  }
  setText("[data-live-source-identity]", `${sourceView.source} · ${sourceView.ageSeconds === null ? measurementStatusText(sourceView.freshness) : `${formatNumber(sourceView.ageSeconds,0)} s 前`}`);
  setText("[data-live-wind]", wind === null ? "—" : `${formatNumber(wind,2)} m/s`);
  setText("[data-live-irradiance]", irradiance === null ? "—" : `${formatNumber(irradiance,0)} W/m²`);
  setText("[data-live-load]", load === null ? "—" : `${formatNumber(load,0)} kW`);
  setText("[data-live-quality]", measurementStatusSummary(sourceView));
  setText("[data-device-pipeline]", acq.running ? "采集中" : latestDevice ? "物理实测已入库" : "等待物理设备");
  setText("[data-device-serial]", serialLabel);
  setText("[data-device-samples]", acq.samples ? `已采 ${formatNumber(acq.samples,0)} 次` : "尚未采样");

  const deviceError = root.querySelector("[data-device-error]");
  if (deviceError) {
    deviceError.hidden = !acq.last_error;
    deviceError.title = acq.last_error || "";
  }
  if (acq.last_error || acq.running) {
    const deviceDetails = root.querySelector("details.device-source-block");
    if (deviceDetails) deviceDetails.open = true;
  }
  const readButton = root.querySelector("#readDeviceOnce");
  if (readButton) readButton.disabled = deviceBusy || !connection.ready;
  const toggleButton = root.querySelector("#toggleAcquisition");
  if (toggleButton) {
    toggleButton.disabled = deviceBusy || (!acq.running && !connection.ready);
    toggleButton.className = `button ${acq.running ? "quiet" : "primary"}`;
    toggleButton.textContent = acq.running ? "停止采集" : "连续采集";
  }
}

async function refreshDataHub({ reason = "data-hub-status" } = {}) {
  if (dataHubLoading) return;
  dataHubLoading = true;
  try {
    const [dataResult, deviceResult] = await Promise.allSettled([api.dataStatus(), api.deviceStatus()]);
    const patch = {};
    if (dataResult.status === "fulfilled") {
      patch.dataHubStatus = dataResult.value;
      patch.dataHubConfig = dataResult.value.config || null;
    }
    if (deviceResult.status === "fulfilled") patch.deviceStatus = deviceResult.value;
    store.set(patch, reason);
    if (reason === "data-hub-poll") patchDataHubPanel(store.get());
  } catch (error) {
    console.warn("data hub status unavailable", error);
  } finally { dataHubLoading = false; }
}

async function readRs485Once() {
  if (deviceBusy) return;
  const connection = deviceConnectionState();
  if (!connection.ready) {
    announceError("请先在“设备数据”页配置并保存可用 COM 口");
    return;
  }
  deviceBusy = true;
  patchDataHubPanel(store.get());
  try {
    const payload = await api.readDeviceOnce();
    store.set({ deviceStatus: payload.device_status, dataHubStatus: payload.data_status }, "device-read-done");
    toast("RS485 设备读取成功，测量值已写入 Data Hub", "success");
  } catch (error) { announceError(`设备读取失败 ${error.message}`); }
  finally {
    deviceBusy = false;
    patchDataHubPanel(store.get());
  }
}

async function toggleDeviceAcquisition() {
  if (deviceBusy) return;
  const device = store.get().deviceStatus || {};
  const running = Boolean(device.acquisition?.running);
  if (!running && !deviceConnectionState(device).ready) {
    announceError("请先在“设备数据”页配置并保存可用 COM 口");
    return;
  }
  deviceBusy = true;
  patchDataHubPanel(store.get());
  try {
    if (running) {
      const payload = await api.stopDeviceAcquisition();
      store.set({ deviceStatus: { ...(store.get().deviceStatus || {}), acquisition: payload.acquisition } }, "device-acq-stopped");
      toast("RS485 连续采集已停止", "warning");
    } else {
      const payload = await api.startDeviceAcquisition();
      store.set({ deviceStatus: { ...(store.get().deviceStatus || {}), acquisition: payload.acquisition } }, "device-acq-running");
      toast("RS485 连续采集已启动；原始样本会自动进入 15 min 聚合", "success");
    }
  } catch (error) { announceError(`设备采集操作失败 ${error.message}`); }
  finally {
    deviceBusy = false;
    patchDataHubPanel(store.get());
    window.setTimeout(() => refreshDataHub({ reason: "data-hub-poll" }), 600);
  }
}
async function syncHistoryFromOnline() {
  const state = store.get();
  if (!state.scenario || syncingOnlineHistory) return;
  let location;
  try { location = readDataLocation(); }
  catch (error) { announceError(error.message); return; }
  const days = Number(document.querySelector("#historyWindow")?.value || 60);
  syncingOnlineHistory = true; store.set({}, "online-history-syncing");
  try {
    const payload = await api.syncOnlineHistory(state.scenario, days, location.lat, location.lon, state.forecastHistory || {});
    const syncedHistory = normalizedHistory(payload.history);
    const syncedInfo = historyInfo(syncedHistory);
    if (!syncedHistory || !syncedInfo.online || !syncedInfo.verified) throw new Error("服务端响应未通过 60 日 / 1,440 点 / 零缺失来源校验");
    stopPlayback(); playbackIndex = 0;
    store.set({
      forecastHistory: syncedHistory,
      dataHubConfig: payload.config || state.dataHubConfig,
      forecastResult: null, dayAheadPlan: null, result: null, resultScenario: null,
      multiscaleResult: null, realtimeResult: null,
    }, "online-history-synced");
    const loadQuality = syncedHistory?._meta?.load_quality;
    const cacheNote = syncedHistory?._meta?.retrieval_status === "degraded_cached" ? "（已校验缓存）" : "";
    toast(loadQuality === "estimated_not_measured" ? `已核验 ${syncedHistory._meta.actual_days} 日逐小时气象${cacheNote}；负荷仍为场景估算` : `已核验 ${syncedHistory._meta.actual_days} 日训练数据${cacheNote}`, loadQuality === "estimated_not_measured" ? "warning" : "success");
  } catch (error) { announceError(`在线历史同步失败 ${error.message}`); }
  finally { syncingOnlineHistory = false; store.set({}, "online-history-finished"); }
}

async function fetchLiveNow() {
  const state = store.get();
  if (!state.scenario || liveFetching) return;
  let location;
  try { location = readDataLocation(); }
  catch (error) { announceError(error.message); return; }
  liveFetching = true; store.set({}, "live-fetching");
  try {
    const payload = await api.fetchLiveWeather(state.scenario, location.lat, location.lon);
    store.set({ dataHubStatus: payload.status, dataHubConfig: payload.status?.config || state.dataHubConfig }, "live-fetched");
    toast("当前气象已更新；风电/光伏为气象换算值", "success");
  } catch (error) { announceError(`实时气象获取失败 ${error.message}`); }
  finally { liveFetching = false; store.set({}, "live-fetch-finished"); }
}

function scheduleNextLiveStep() {
  if (liveAutoTimer) window.clearTimeout(liveAutoTimer);
  liveAutoTimer = null;
  if (!liveAutoEnabled) return;
  const now = new Date();
  const next = new Date(now);
  next.setSeconds(2, 0);
  next.setMinutes(Math.floor(now.getMinutes() / 15) * 15 + 15);
  const untilMpc = next.getTime() - now.getTime();
  const wait = Math.max(1000, liveSource === "device" ? Math.min(untilMpc, 60_000) : untilMpc);
  liveAutoTimer = window.setTimeout(async () => {
    if (!String(window.location.hash || "").includes("multiscale")) { liveAutoEnabled = false; liveAutoTimer = null; return; }
    await runLiveStep();
    scheduleNextLiveStep();
  }, wait);
}

function toggleAutoLive() {
  liveAutoEnabled = !liveAutoEnabled;
  if (liveAutoEnabled) {
    toast("已启用 15 min 自动 MPC，设备模式每分钟检查新读数", "success");
    runLiveStep().finally(scheduleNextLiveStep);
  } else {
    if (liveAutoTimer) window.clearTimeout(liveAutoTimer);
    liveAutoTimer = null;
    toast("已停止自动滚动", "warning");
    store.set({}, "live-auto-stopped");
  }
}

function forecastMetricsFor(pack, channel) {
  const model = pack?.[channel] || {};
  return { ...model.metrics, ...model.diagnostics?.holdout_metrics };
}

function forecastMetrics(pack) {
  if (!pack) return "";
  const source = pack.history_source === "simulation_sample_not_measured"
    ? "仿真样例 · 非实测"
    : pack.history_source === "open_meteo_archive" ? "Open-Meteo 模式/再分析" : "用户导入历史";
  const definitions = [
    ["mape_pct", "MAPE", "%", 2],
    ["mae", "MAE", "kW", 2],
    ["rmse", "RMSE", "kW", 2],
    ["bias", "Bias", "kW", 2],
    ["r2", "R²", "", 3],
    ["n", "n", "", 0],
    ["mape_nonzero_samples", "MAPE 有效 n", "", 0],
  ];
  const series = [["风电", forecastMetricsFor(pack,"wind")], ["光伏", forecastMetricsFor(pack,"pv")], ["负荷", forecastMetricsFor(pack,"load")]];
  const available = definitions.filter(([key]) => series.some(([, metrics]) => finiteNumber(metrics?.[key]) !== null));
  const table = available.length ? `<div class="forecast-metric-scroll" role="region" tabindex="0" aria-label="回测误差表，可横向滚动"><table class="forecast-metric-table"><caption>最后一个历史日 · 留出回测误差</caption>
    <thead><tr><th scope="col">序列</th>${available.map(([, label])=>`<th scope="col">${label}</th>`).join("")}</tr></thead>
    <tbody>${series.map(([label, metrics])=>`<tr><th scope="row">${label}</th>${available.map(([key,,unit,digits])=>{ const value=finiteNumber(metrics?.[key]); return `<td>${value===null?"—":`${formatNumber(value,digits)}${unit ? ` ${unit}` : ""}`}</td>`; }).join("")}</tr>`).join("")}</tbody>
  </table><small>MAPE 仅使用实际出力非零的样本；其有效样本数可能少于留出日总样本数 n。</small></div>` : "";
  return `<div class="forecast-audit-grid">
    <div><span>预测方法</span><strong>${escapeHtml(pack.method_short || "PyTorch LSTM")}</strong><small>${formatNumber(pack.model?.lookback_steps,0)} 步回看 · ${formatNumber(pack.model?.layers,0)} 层 LSTM</small></div>
    <div><span>训练历史</span><strong>${formatNumber(pack.history_days,0)} 日</strong><small>${escapeHtml(source)}</small></div>
  </div>${table}`;
}

function forecastPanel(pack, state) {
  const info = historyInfo(state.forecastHistory);
  const dayAhead = dayAheadInfo(state);
  const sourceLabel = info.sample ? "仿真样例" : info.online ? "在线历史" : "用户历史";
  const historyLine = pack ? `${formatNumber(pack.history_days,0)} 日 · ${sourceLabel}` : escapeHtml(info.label);
  const modelLine = pack ? `${escapeHtml(pack.method_short || "LSTM")} · ${formatNumber(pack.model?.layers ?? 2,0)}×${formatNumber(pack.model?.hidden_size ?? 48,0)} · ${formatNumber(pack.model?.lookback_steps ?? 48,0)} h · ${escapeHtml(pack.model?.device || "CPU")}` : "LSTM";
  return `<section class="forecast-workspace-refined">
    <article class="forecast-primary-panel ux25-forecast-main-panel">
      <div class="forecast-section-head"><div><small>02 / 日前预测</small><h3>未来 24 小时风光荷</h3></div><div class="forecast-section-actions"><button id="runForecast" class="button primary" type="button" ${runningForecast || runningMultiscale || !info.ready ? "disabled" : ""}>${runningForecast ? "预测计算中" : pack ? "重新预测" : "开始预测"}</button>${pack ? `<a class="button quiet" href="#/optimizer">${dayAhead.ready ? "查看日前计划" : "进入日前优化"} →</a>` : ""}</div></div>
      ${pack ? '<canvas id="mtsDayAheadForecast" class="mts-forecast-main" aria-label="未来24小时风电、光伏、负荷预测及回测残差经验区间"></canvas><div id="mtsDayAheadLegend"></div>' : `<div class="forecast-preparation" role="status"><span class="forecast-preparation-icon">${icon("forecast")}</span><div><h4>${info.ready ? "历史数据已准备，开始生成预测" : "先准备历史数据"}</h4><p>${info.ready ? "预测结果将显示风电、光伏、负荷曲线与回测残差经验区间。" : `使用上方在线获取或导入文件，至少需要 ${REQUIRED_HISTORY_DAYS} 个完整历史日。`}</p></div></div>`}
      ${pack?.target_weather ? `<p class="forecast-provenance-note" role="status">${pack.target_weather.status === "ok"
        ? `目标日 ${escapeHtml(pack.target_weather.target_date)} · 风光采用 Open-Meteo 模式预报换算值，负荷采用 LSTM。回测误差对应 LSTM。`
        : `目标日气象预报未取得，当前风光负荷采用 LSTM。 ${escapeHtml(pack.target_weather.message || "")}`}</p>` : ""}
      <div class="forecast-context-row"><span>训练数据 <b>${historyLine}</b></span>${pack ? '<span>阴影：LSTM 回测残差经验区间</span>' : '<span>输出：风电 / 光伏 / 负荷</span>'}<details class="forecast-method-details"><summary>模型与误差</summary><div class="ux25-model-line"><strong>${modelLine}</strong></div>${pack ? `<div class="forecast-error-list ux25-mape">${[["wind","风电"],["pv","光伏"],["load","负荷"]].map(([channel,label])=>{const metrics=forecastMetricsFor(pack,channel);return `<div><span>${label} MAPE</span><strong>${formatNumber(metrics.mape_pct,2)}%</strong><small>非零样本 ${formatNumber(metrics.mape_nonzero_samples,0)} / ${formatNumber(metrics.n,0)}</small></div>`;}).join("")}</div>` : ""}${pack?.history_warning ? `<small class="forecast-provenance-note">${escapeHtml(pack.history_warning)}</small>` : ""}</details></div>
      ${forecastQualityReview(pack)}
    </article>
  </section>
  ${forecastProgress ? operationProgressMarkup(forecastProgress, { id: "forecast-calculation", title: "LSTM 日前预测", unitLabel: "训练阶段" }) : ""}
  ${pack ? `<details id="forecastTraceDetails" class="forecast-backtest-panel chart-card forecast-trace-disclosure"><summary><div><span>可追溯详情</span><strong>风资源与回测评估</strong></div><small>留出日预测 / 实际</small></summary><div class="forecast-backtest-body">${windResourceDiagnostics(pack,state.forecastHistory)}${forecastMetrics(pack)}<canvas id="mtsForecastBacktest" aria-label="风电、光伏与负荷留出日回测曲线"></canvas><div id="mtsBacktestLegend"></div></div></details>` : ""}`;
}
// Intervals where no legal electrolyzer action could meet the linear-network limits under the
// actual boundary. The engine ran the least-violating legal action instead of aborting; say so
// once, with the figures, and never present those intervals as feasible.
const LIMIT_NAMES = { voltage_lower_limit: "电压下限", voltage_upper_limit: "电压上限", line_loading_limit: "线路负载", grid_import_limit: "购电上限", grid_export_limit: "外送上限", terminal_reachability_reserve: "期末储氢储备", hydrogen_terminal_minimum: "期末储氢下限" };
export function limitViolationNotice(result) {
  const rows = Array.isArray(result?.limit_violations) ? result.limit_violations : [];
  if (!rows.length) return "";
  const item = (row) => {
    const kinds = Array.isArray(row.violations) ? row.violations : [];
    const what = kinds.map((key) => LIMIT_NAMES[key] || key).join("、") || "网络边界";
    const voltage = kinds.some((key) => String(key).startsWith("voltage")) && finiteNumber(row.minimum_voltage_pu) !== null
      ? `，电压 ${formatNumber(row.minimum_voltage_pu, 4)}–${formatNumber(row.maximum_voltage_pu, 4)} p.u.，限值 ${formatNumber(row.planning_v_min_pu, 3)}–${formatNumber(row.planning_v_max_pu, 3)}` : "";
    return `<li><b>${escapeHtml(row.label || "—")}</b> ${escapeHtml(what)}${voltage}</li>`;
  };
  return `<div class="notice warning limit-violation-notice" role="status"><strong>${rows.length} 个时段越限，已执行越限最小的合法动作</strong><p>实际输入下没有合法的电解槽动作能满足线性网络边界，滚动未中止。这些时段未通过网络复核，也不是 AC 认证。</p><ul>${rows.slice(0, 6).map(item).join("")}</ul>${rows.length > 6 ? `<p>其余 ${rows.length - 6} 个时段见导出数据。</p>` : ""}</div>`;
}
function performancePanel(result) {
  if (!result) return "";
  const p = result.performance || {};
  return `<div class="mts-performance compact">
    <div><span>日前 C++</span><strong>${formatNumber(p.dayahead_ms, 0)} ms</strong></div>
    <div><span>固定滚动</span><strong>${formatNumber(p.fixed_roll_calls, 0)} 次</strong></div>
    <div><span>NSGA-II MPC 平均</span><strong>${formatNumber(p.mpc_average_ms, 1)} ms</strong></div>
    <div><span>MPC 最慢</span><strong>${formatNumber(p.mpc_max_ms, 1)} ms</strong></div>
    <div><span>3% 触发</span><strong>${formatNumber(p.event_trigger_count, 0)} 次</strong></div>
    <div><span>24 h 回放</span><strong>${formatNumber((p.end_to_end_ms || 0) / 1000, 2)} s</strong></div>
  </div>`;
}

function currentWindowCard(result, index) {
  const w = result?.rolling_windows?.[index];
  const s = result?.schedules || {};
  if (!w) return "";
  const issue = result.intraday_forecast_issues?.find((item) => item.start_index === w.forecast_issue_start_index);
  const issueTime = issue?.issued_at?.slice(11, 16) || (issue && quarterLabel(issue.start_index));
  const action = w.mpc_reused ? "沿用 MPC 计划" : w.feasible === false ? "日前计划回退" : w.event_trigger ? "事件增强 NSGA-II" : "NSGA-II MPC";
  return `<article class="studio-panel rolling-window-card"><div class="studio-panel-head"><div><span>WINDOW ${String(index+1).padStart(2,"0")} / 96</span><h3>${escapeHtml(result.labels?.[index] || "—")} 滚动窗口</h3></div><span class="event-mode ${w.event_trigger ? "alert" : ""}">${action}</span></div>
    <div class="rolling-window-kpis">
      <div><span>最近预测误差</span><strong>${percentLabel(w.prior_forecast_error_pct, 2)}</strong></div>
      <div><span>电压偏差</span><strong>${formatNumber(w.prior_voltage_deviation_pct,2)}%</strong></div>
      ${Array.isArray(result.intraday_forecast_issues) ? `
      <div><span>日内预测发布时间</span><strong>${escapeHtml(issueTime || "尚未发布")}</strong></div>
      <div><span>发布窗口</span><strong>${issue ? `${issue.wind_kw.length} × 15 min` : "日前边界补位"}</strong></div>
      <div><span>本次 MPC 时域</span><strong>${w.labels.length * 15} min</strong></div>` : `
      <div><span>风电偏差修正</span><strong>${percentLabel(w.wind_bias, 1, 100)}</strong></div>
      <div><span>光伏偏差修正</span><strong>${percentLabel(w.pv_bias, 1, 100)}</strong></div>
      <div><span>负荷偏差修正</span><strong>${percentLabel(w.load_bias, 1, 100)}</strong></div>`}
      <div><span>MPC 求解</span><strong>${formatNumber(w.solve_ms,1)} ms</strong></div>
      <div><span>ALK 执行</span><strong>${formatNumber(s.intraday_alk_kw?.[index],0)} kW</strong></div>
      <div><span>PEM 执行</span><strong>${formatNumber(s.intraday_pem_kw?.[index],0)} kW</strong></div>
    </div>${issue?.weather?.status === "unavailable" ? `<p>${escapeHtml(issue.weather.message)}</p>` : ""}
    ${issue ? '<div id="mtsWindowForecastLegend"></div>' : ""}
    <canvas id="mtsCurrentWindow" class="rolling-window-chart"></canvas></article>`;
}

function rollingPanels(result) {
  if (!result) return `<div class="rolling-empty-state"><span>${icon("intraday")}</span><div><h3>等待日前计划</h3><p>日前预测与日前调度完成后，才可启动 96 个 15 min 滚动窗口</p></div></div>`;
  const maxIndex = Math.max(0, (result.labels?.length || 1) - 1);
  playbackIndex = Math.max(0, Math.min(playbackIndex, maxIndex));
  const live = result.live || null;
  const hasNonSlackVoltage = Array.isArray(result.schedules?.voltage_max_non_slack_pu) && result.schedules.voltage_max_non_slack_pu.length > 0;
  const voltageScopeNote = hasNonSlackVoltage
    ? "滚动电压为线性潮流近似计算值，非现场测量；Slack 为给定参考边界，日前 AC 校核另列"
    : "当前结果未单列非 Slack 上轨；滚动电压为线性潮流近似，参考节点的给定电压不是响应量";
  const liveBanner = live ? `<div class="live-run-banner"><span><i></i> LIVE</span><strong>${live.source === "device" ? "设备实测" : "在线气象"}</strong><em>${escapeHtml(result.labels?.[maxIndex] || "—")} · 已覆盖 ${formatNumber(live.measurement_slots,0)} 个测量时段</em></div>` : "";
  const missingCurrent = live?.current_observation_available === false
    ? `<div class="notice warning">当前时段暂无观测，控制计算采用预测边界。${live.current_weather_error ? ` ${escapeHtml(live.current_weather_error)}` : ""}</div>` : "";
  return `${liveBanner}${missingCurrent}${limitViolationNotice(result)}${performancePanel(result)}
    <section class="rolling-player">
      <div class="rolling-player-head"><div><span>ROLLING PLAYBACK</span><h2>预测—优化—修正动态回放</h2></div><div class="player-controls"><button id="mtsPrev" class="icon-button" type="button">←</button><button id="mtsPlay" class="button primary compact-button" type="button" data-playing="${playbackTimer ? "true" : "false"}">${playbackTimer ? "暂停" : "播放"}</button><button id="mtsNext" class="icon-button" type="button">→</button><select id="mtsSpeed" aria-label="回放速度"><option value="0.5" ${playbackSpeed===.5?"selected":""}>0.5×</option><option value="1" ${playbackSpeed===1?"selected":""}>1×</option><option value="2" ${playbackSpeed===2?"selected":""}>2×</option><option value="4" ${playbackSpeed===4?"selected":""}>4×</option></select></div></div>
      <input id="mtsTimeline" class="rolling-timeline" type="range" min="0" max="${maxIndex}" step="1" value="${playbackIndex}">
      <div class="rolling-time-scale"><span>00:00</span><strong id="mtsCurrentTime">${escapeHtml(result.labels?.[playbackIndex] || "—")}</strong><span>${escapeHtml(result.labels?.[maxIndex] || "—")}</span></div>
    </section>
    ${currentWindowCard(result, playbackIndex)}
    <div class="mts-analysis-grid compact-grid">
      <article class="chart-card span-2"><header><div><span>预测更新</span><h3>日前预测 / 日内已发布预测 / ${live ? '可用观测' : '场景回放'}</h3></div><small>${live ? '日内预测每 2 h 发布 · 阴影为当前 MPC 预测域' : '阴影为当前 MPC 预测域'}</small></header><canvas id="mtsTracking"></canvas><div id="mtsTrackingLegend"></div></article>
      <article class="chart-card"><header><div><span>触发判据</span><h3>预测偏差与触发</h3></div><small>阈值 ${formatNumber(result.triggers?.threshold_pct, 1)}%</small></header><canvas id="mtsTriggers"></canvas></article>
      <article class="chart-card span-2"><header><div><span>设备调度</span><h3>ALK / PEM 日前计划与日内执行</h3></div><small>虚线日前 实线日内</small></header><canvas id="mtsSchedule"></canvas></article>
      <article class="chart-card"><header><div><span>储氢状态</span><h3>储氢库存</h3></div><small>状态逐窗口继承</small></header><canvas id="mtsInventory"></canvas></article>
      <article class="chart-card span-2"><header><div><span>电网安全</span><h3>配电网电压包络</h3></div><small>${voltageScopeNote}</small></header><canvas id="mtsVoltage"></canvas></article>
      <article class="chart-card"><header><div><span>实时性能</span><h3>计算裕度</h3></div><small>相对 15 min 控制周期</small></header><canvas id="mtsPerformanceRadar"></canvas></article>
    </div>`;
}

function realtimePanel(result, rt) {
  if (!result) return "";
  const schedules = result?.schedules || {};
  const idx = result ? Math.max(0, Math.min(playbackIndex, (result.labels?.length || 1) - 1)) : 0;
  if (rt?.time_index !== idx) rt = null;
  const alk = finiteNumber(schedules.intraday_alk_kw?.[idx]);
  const pem = finiteNumber(schedules.intraday_pem_kw?.[idx]);
  return `<section class="mts-realtime-panel"><div><span class="eyebrow">实时修正</span><h2>实时扰动响应</h2><p>以 ${escapeHtml(result.labels?.[idx] || "当前")} 各设备的实际日内执行功率为基准。PEM 优先分配，ALK 按配置爬坡；超出调节能力的偏差保留为残余。此处计算控制参考分配，不是设备瞬态仿真。</p></div><div class="realtime-control"><label>瞬时功率偏差 <input id="rtDisturbance" type="number" value="300" step="50"><span>kW</span></label><button id="runRealtime" class="button primary" type="button" ${runningRealtime || !result ? "disabled" : ""}>${runningRealtime ? "计算中" : "计算响应"}</button></div><div class="realtime-state"><div><span>当前 ALK 合计</span><strong>${formatNumber(alk, 0)} kW</strong></div><div><span>当前 PEM 合计</span><strong>${formatNumber(pem, 0)} kW</strong></div><div><span>分配计算用时</span><strong>${rt ? `${formatNumber(rt.response_us, 2)} μs` : "—"}</strong></div><div><span>残余偏差</span><strong>${rt ? `${formatNumber(rt.residual_kw, 2)} kW` : "—"}</strong></div></div>${rt ? `<canvas id="mtsRealtimeActions" class="mini-realtime-chart"></canvas>` : ""}</section>`;
}

async function runForecast() {
  const state = store.get();
  const history = normalizedHistory(state.forecastHistory);
  if (!state.scenario || runningForecast || runningMultiscale) return;
  if (!history) { announceError(`请先导入至少 ${REQUIRED_HISTORY_DAYS} 个完整历史日`); return; }
  const selectedWindow = Number(document.querySelector("#historyWindow")?.value || history._meta?.history_window_days || RECOMMENDED_HISTORY_DAYS);
  history._meta = { ...(history._meta || {}), history_window_days: [30,60,90,180].includes(selectedWindow) ? selectedWindow : RECOMMENDED_HISTORY_DAYS };
  runningForecast = true;
  beginMtsProgress("forecast", "正在训练并回测 LSTM 日前预测模型");
  store.set({ forecastHistory: { ...(state.forecastHistory || history), _meta: history._meta } }, "mts-forecast-running");
  try {
    const result = await api.forecast(state.scenario, history);
    stopPlayback(); playbackIndex = 0;
    runningForecast = false;
    clearMtsProgress("forecast");
    store.set({ forecastResult: result, dayAheadPlan: null, result: null, resultScenario: null, multiscaleResult: null, realtimeResult: null }, "mts-forecast-complete");
    toast("日前预测完成。风光荷曲线已更新，可进入日前优化。", "success");
    window.setTimeout(() => document.querySelector('.forecast-side-actions a[href="#/optimizer"]')?.focus(), 0);
  } catch (error) { runningForecast = false; failMtsProgress("forecast", error.message); store.set({}, "mts-forecast-error"); announceError(`预测失败 ${error.message}`); }
}

async function runMultiscale() {
  const state = store.get(); if (!state.scenario || runningMultiscale || runningForecast) return;
  if (!state.forecastResult?.wind?.forecast?.length) { announceError("请先完成日前风光荷预测"); return; }
  const dayAhead = dayAheadInfo(state);
  if (!dayAhead.ready) { announceError("请先完成日前优化调度，再进入日内滚动"); window.location.hash = "#/optimizer"; return; }
  const trigger = finiteNumber(document.querySelector("#mtsTrigger")?.value) ?? 3;
  const threads = finiteNumber(document.querySelector("#mtsThreads")?.value) ?? 0;
  runningMultiscale = true; stopPlayback(); playbackIndex = 0;
  beginMtsProgress("multiscale", "正在执行 96 个 15 min MPC 滚动窗口");
  store.set({ runState: { status: "SOLVING", message: "沿用已确认的日前计划，每 2 h 发布预测，每 15 min 执行 MPC" } }, "mts-running");
  try {
    const result = await api.multiscale(state.scenario, { trigger_pct: trigger, horizon_hours: 2, parallel_threads: threads }, state.forecastHistory || {}, state.forecastResult, dayAhead.runId, { onProgress: receiveRollingProgress });
    clearMtsProgress("multiscale");
    store.set({ multiscaleResult: result, realtimeResult: null, runState: { status: "DONE", message: "日前计划—日内滚动—实时修正闭环完成" } }, "mts-complete");
    toast(`96 次滚动完成 MPC平均 ${formatNumber(result.performance?.mpc_average_ms, 1)} ms`, "success");
  } catch (error) { failMtsProgress("multiscale", error.message); store.set({ runState: { status: "ERROR", message: error.message } }, "mts-error"); announceError(`日内滚动失败 ${error.message}`); }
  finally { runningMultiscale = false; store.set({}, "mts-finished"); }
}

async function runLiveStep() {
  const state = store.get();
  if (!state.scenario || liveStepRunning || runningMultiscale || runningForecast) return;
  if (!state.forecastResult?.wind?.forecast?.length) { announceError("请先完成日前风光荷预测"); return; }
  const dayAhead = dayAheadInfo(state);
  if (!dayAhead.ready) { announceError("请先完成日前优化调度"); return; }
  const trigger = finiteNumber(document.querySelector("#mtsTrigger")?.value) ?? 3;
  const threads = finiteNumber(document.querySelector("#mtsThreads")?.value) ?? 0;
  const source = document.querySelector("#liveDataSource")?.value || liveSource;
  liveSource = source;
  let lat = null, lon = null;
  if (source === "online") {
    try { ({ lat, lon } = readDataLocation()); }
    catch (error) { announceError(error.message); return; }
  }
  liveStepRunning = true; stopPlayback();
  beginMtsProgress("multiscale", "读取当前数据并准备滚动计算");
  multiscaleProgress.operation = "multiscale_live";
  store.set({ runState: { status: "SOLVING", message: source === "device" ? "读取设备实测并执行当前 15 min MPC" : "获取在线气象并执行当前 15 min MPC" } }, "live-step-running");
  try {
    const result = await api.multiscaleLiveStep(
      state.scenario,
      { trigger_pct: trigger, horizon_hours: 2, parallel_threads: threads },
      state.forecastHistory || {}, state.forecastResult, dayAhead.runId,
      source, lat, lon, { onProgress: receiveRollingProgress },
    );
    playbackIndex = Math.max(0, (result.labels?.length || 1) - 1);
    clearMtsProgress("multiscale");
    store.set({ multiscaleResult: result, realtimeResult: null, runState: { status: "DONE", message: `当前 15 min 滚动完成 · ${source === "device" ? "设备实测" : "在线气象"}` } }, "live-step-complete");
    refreshDataHub();
    if (!result.live?.update_kind || result.live.update_kind === "mpc") {
      toast(`滚动到 ${result.labels?.at?.(-1) || "当前时段"} · 已使用 ${result.live?.measurement_slots ?? 0} 个测量时段`, "success");
    }
  } catch (error) {
    failMtsProgress("multiscale", error.message);
    store.set({ runState: { status: "ERROR", message: error.message } }, "live-step-error");
    announceError(`实时滚动失败 ${error.message}`);
  } finally { liveStepRunning = false; store.set({}, "live-step-finished"); }
}

async function runRealtime(result) {
  const state = store.get(); if (!state.scenario || !result || runningRealtime) return;
  const disturbance = finiteNumber(document.querySelector("#rtDisturbance")?.value) ?? 0;
  const idx = Math.max(0, Math.min(playbackIndex, (result.labels?.length || 1) - 1));
  stopPlayback();
  runningRealtime = true; store.set({}, "rt-running");
  try {
    const engineState = buildRealtimeState(state.scenario, result, idx);
    const rt = await api.realtime(result.scenario_snapshot, engineState, disturbance, 1);
    // A scenario switch may finish while the request is in flight. Never attach
    // a response initialized from the old replay to the new workbench state.
    if (store.get().multiscaleResult !== result) return;
    buildRealtimeState(store.get().scenario, result, idx);
    store.set({ realtimeResult: { ...rt, time_index: idx, time_label: result.labels[idx], source_run_id: result.run_id || null } }, "rt-complete");
    lastRealtimeError = { message: "", at: 0 };
    toast(`实时分配完成 ${formatNumber(rt.response_us, 2)} μs`, "success");
  }
  catch (error) {
    const message = `实时响应失败 ${error.message}`;
    if (message !== lastRealtimeError.message || Date.now() - lastRealtimeError.at > 3000) {
      announceError(message);
      lastRealtimeError = { message, at: Date.now() };
    }
  }
  finally { runningRealtime = false; store.set({}, "rt-finished"); }
}

function modelInterval(model) {
  if (!model || typeof model !== "object") return {};
  return {
    lower: model.lower || model.lower95 || model.q10 || model.p10 || model.forecast_lower,
    upper: model.upper || model.upper95 || model.q90 || model.p90 || model.forecast_upper,
  };
}

function drawForecast(pack) {
  if (!pack) {
    const legend = document.querySelector("#mtsDayAheadLegend"); if (legend) legend.innerHTML = "";
    return;
  }
  const p = chartPalette(); const labels = pack.labels || [];
  const daySets = [
    { label: "负荷预测", values: pack.load?.forecast, ...modelInterval(pack.load), color: p.black, width: 2.4, dash: [7,3], marker: "circle", unit: "kW" },
    { label: "风电预测", values: pack.wind?.forecast, ...modelInterval(pack.wind), color: p.cyan, width: 2.2, dash: [7,3], marker: "triangle", unit: "kW" },
    { label: "光伏预测", values: pack.pv?.forecast, ...modelInterval(pack.pv), color: p.amber, width: 2.2, dash: [7,3], marker: "diamond", unit: "kW" },
  ];
  drawLineChart(document.querySelector("#mtsDayAheadForecast"), labels, daySets, { includeZero: true, axisDigits: 0, xLabel: "Time (h)", yLabel: "Power (kW)", panelLabel: "a" });
  const legend = document.querySelector("#mtsDayAheadLegend"); if (legend) legend.innerHTML = legendHtml(daySets);
  const traceDetails = document.querySelector("#forecastTraceDetails");
  if (traceDetails && !traceDetails.open) return;
  const backSets = [
    { label: "负荷预测", values: pack.load?.backtest_forecast, color: p.black, dash: [6,4], marker: "circle", unit: "kW" },
    { label: "负荷实际", values: pack.load?.backtest_actual, color: p.black, width: 2.4, dash: [], marker: "circle", unit: "kW" },
    { label: "风电预测", values: pack.wind?.backtest_forecast, color: p.cyan, dash: [6,4], marker: "triangle", unit: "kW" },
    { label: "风电实际", values: pack.wind?.backtest_actual, color: p.cyan, width: 2.2, dash: [], marker: "triangle", unit: "kW" },
    { label: "光伏预测", values: pack.pv?.backtest_forecast, color: p.amber, dash: [6,4], marker: "diamond", unit: "kW" },
    { label: "光伏实际", values: pack.pv?.backtest_actual, color: p.amber, width: 2.2, dash: [], marker: "diamond", unit: "kW" },
  ];
  drawLineChart(document.querySelector("#mtsForecastBacktest"), labels, backSets, { includeZero: true, axisDigits: 0, xLabel: "Time (h)", yLabel: "Power (kW)", panelLabel: "b" });
  const bl = document.querySelector("#mtsBacktestLegend"); if (bl) bl.innerHTML = legendHtml(backSets);
}

function percentLabel(value, digits, scale = 1) {
  const number = finiteNumber(value);
  return number === null ? "—" : `${formatNumber(number * scale, digits)}%`;
}

function netSeries(wind, pv, load) {
  return (load || []).map((value, index) => {
    const w = finiteNumber(wind?.[index]);
    const p = finiteNumber(pv?.[index]);
    const l = finiteNumber(value);
    return w === null || p === null || l === null ? null : w + p - l;
  });
}

export function rollingObservedNet(result) {
  const actual = result.actual || {};
  const values = netSeries(actual.wind_kw, actual.pv_kw, actual.load_kw);
  if (!result.live && !result.actual_source?.mode) return { full: values, partial: [] };
  const observed = result.live?.provenance?.slot_observed || result.actual_source?.slot_observed;
  const full = [], partial = [];
  for (let i = 0; i < (result.labels || []).length; i++) {
    const renewablesAvailable = observed?.wind_kw?.[i] === true && observed?.pv_kw?.[i] === true;
    const loadAvailable = observed?.load_kw?.[i] === true;
    full.push(renewablesAvailable && loadAvailable ? values[i] ?? null : null);
    partial.push(renewablesAvailable && !loadAvailable ? values[i] ?? null : null);
  }
  return { full, partial };
}

function quarterLabel(index) {
  const hours = Math.floor(index / 4);
  return `${hours >= 24 ? "次日 " : ""}${String(hours % 24).padStart(2, "0")}:${String(index % 4 * 15).padStart(2, "0")}`;
}

export function publishedRollingNet(result, cursor) {
  const issues = result.intraday_forecast_issues;
  const dayAhead = result.day_ahead_forecast || {};
  if (!Array.isArray(issues)) {
    const { wind_kw, pv_kw, load_kw } = result.rolling_forecast || {};
    const legacy = result.live ? [] : netSeries(wind_kw, pv_kw, load_kw);
    return { labels: result.labels || [], issued: legacy, forecast: result.forecast || {} };
  }
  const available = issues.filter((issue) => issue.start_index <= cursor);
  const end = Math.max(96, cursor + 8, ...available.map((issue) => issue.start_index + issue.wind_kw.length));
  const labels = Array.from({ length: end }, (_, i) => result.labels?.[i] || quarterLabel(i));
  const forecast = Object.fromEntries(["wind_kw", "pv_kw", "load_kw"].map((channel) => [
    channel, labels.map((_, i) => i < 96 ? dayAhead[channel]?.[Math.floor(i / 4)] ?? result.forecast?.[channel]?.[i] ?? null : null),
  ]));
  const issued = Array(end).fill(null);
  for (const issue of available) {
    const allFallback = Object.values(issue.channel_sources || {}).every((source) => source === "day_ahead_fallback");
    const values = netSeries(issue.wind_kw, issue.pv_kw, issue.load_kw);
    values.forEach((value, i) => { issued[issue.start_index + i] = allFallback ? null : value; });
  }
  return { labels, issued, forecast };
}

function drawRolling(result, index = playbackIndex) {
  if (!result) return;
  const p = chartPalette(), labels = result.labels || [], s = result.schedules || {};
  const cursor = Math.max(0, Math.min(index, labels.length - 1));
  const outlook = publishedRollingNet(result, cursor);
  const windowSize = result.rolling_windows?.[cursor]?.labels?.length || 8;
  const region = { start: cursor, end: Math.min(outlook.labels.length - 1, cursor + windowSize - 1), color: "rgba(33,131,148,.09)" };
  const played = (values) => values?.slice(0, cursor + 1);
  const observed = rollingObservedNet(result);
  const isLive = Boolean(result.live || result.actual_source?.mode);
  const observationLabel = isLive ? (result.live?.source === "online" || result.actual_source?.mode === "online"
    ? "在线气象换算风光 + 负荷观测" : "设备观测净功率") : "场景仿真净功率";
  const observationSets = [
    { label: observationLabel, values: observed.full.slice(0, cursor + 1), color: p.green, width: 2.6, unit: "kW", showPoints: isLive, pointStep: 1 },
    { label: "可用风光 + 负荷预测", values: observed.partial.slice(0, cursor + 1), color: p.amber, dash: [3, 4], unit: "kW", showPoints: true, pointStep: 1 },
  ];
  const tracking = [
    { label: "日前净功率预测", values: netSeries(outlook.forecast.wind_kw,outlook.forecast.pv_kw,outlook.forecast.load_kw), color: p.blue, dash: [6,4], unit: "kW" },
    ...(outlook.issued.some((value) => value !== null) ? [{
      label: Array.isArray(result.intraday_forecast_issues) ? "已发布的日内净功率预测" : "旧回放 · 日前偏差修正",
      values: outlook.issued, color: p.cyan, width: 2.4, unit: "kW", showPoints: true, pointStep: 1,
    }] : []),
    ...observationSets.filter((dataset) => dataset.values.some((value) => value !== null)),
  ];
  const trackingLegend = document.querySelector("#mtsTrackingLegend");
  if (trackingLegend) trackingLegend.innerHTML = legendHtml(tracking);
  drawLineChart(document.querySelector("#mtsTracking"), outlook.labels, tracking, { includeZero: true, axisDigits: 0, xRegions: [region], cursorIndex: cursor });
  const events = result.triggers?.events || [];
  const auditableEvents = !isLive || result.actual_source?.slot_observed || result.live?.provenance?.slot_observed ? events : [];
  drawScatterChart(document.querySelector("#mtsTriggers"), auditableEvents.map((e) => ({ x: e.index, y: e.forecast_error_pct, z: e.solve_ms, label: e.label, selected: e.index === cursor || String(e.action).startsWith("EVENT") })), { xLabel: "15 min 时段", yLabel: "上一时段可用数据偏差", yUnit: "%", zLabel: "求解时间", zUnit: " ms", xDigits: 0, yDigits: 1 });
  drawLineChart(document.querySelector("#mtsSchedule"), outlook.labels, [
    { label: "ALK 日前", values: result.day_ahead_reference?.alk_kw || s.dayahead_alk_kw, color: p.green, dash: [6,4], unit: "kW" },
    { label: "ALK 已执行", values: played(s.intraday_alk_kw), color: p.green, width: 2.8, unit: "kW" },
    { label: "PEM 日前", values: result.day_ahead_reference?.pem_kw || s.dayahead_pem_kw, color: p.cyan, dash: [6,4], unit: "kW" },
    { label: "PEM 已执行", values: played(s.intraday_pem_kw), color: p.cyan, width: 2.8, unit: "kW" },
  ], { includeZero: true, xRegions: [region], cursorIndex: cursor });
  drawLineChart(document.querySelector("#mtsInventory"), outlook.labels, [{ label: "储氢库存", values: played(s.inventory_kg), color: p.violet, width: 2.7, unit: "kg" }], { includeZero: false, xRegions: [region], cursorIndex: cursor });
  const hasNonSlackVoltage = Array.isArray(s.voltage_max_non_slack_pu) && s.voltage_max_non_slack_pu.length > 0;
  const voltageSets = [
    { label: "最低电压", values: played(s.voltage_min_pu), color: p.red, unit: "p.u." },
    { label: hasNonSlackVoltage ? "最高非 Slack 电压" : "全网最高（含固定 Slack）", values: played(hasNonSlackVoltage ? s.voltage_max_non_slack_pu : s.voltage_max_pu), color: p.blue, unit: "p.u." },
  ];
  const slackValue = finiteNumber(s.slack_voltage_pu);
  const slackSeries = Array.isArray(s.slack_voltage_pu) ? played(s.slack_voltage_pu) : slackValue === null ? null : outlook.labels.map(() => slackValue);
  if (slackSeries?.length) voltageSets.push({ label: "上级电网参考（Slack）", values: slackSeries, color: p.black, dash: [4, 4], width: 1.4, unit: "p.u." });
  drawLineChart(document.querySelector("#mtsVoltage"), outlook.labels, voltageSets, { min: 0.93, max: 1.07, axisDigits: 3, bands: [{ min: .95, max: 1.05 }], xRegions: [region], cursorIndex: cursor });
  const perf = result.performance || {};
  drawRadarChart(document.querySelector("#mtsPerformanceRadar"), ["日前速度", "MPC速度", "实时响应", "滚动成功", "稳定执行"], [{ label: "当前", values: [
    Math.max(0, 1 - (perf.dayahead_ms || 0) / 30000), Math.max(0, 1 - (perf.mpc_max_ms || 0) / 30000), Math.max(0, 1 - (perf.realtime_average_us || 0) / 50000), (perf.fixed_roll_feasible || 0) / Math.max(1, perf.fixed_roll_calls || 1), 1 - (perf.fallback_calls || 0) / Math.max(1, perf.fixed_roll_calls || 1),
  ], color: p.cyan }], { max: 1 });

  const w = result.rolling_windows?.[cursor];
  if (w) {
    const issue = result.intraday_forecast_issues?.find((item) => item.start_index === w.forecast_issue_start_index);
    if (issue) {
      const sourceLabel = {
        weather: "气象预报换算",
        weather_bias_corrected: "气象预报＋前序数据校正",
        observation_nowcast: "前序数据短临预测",
        day_ahead_fallback: "日前补位",
      };
      const points = issue.wind_kw.map((_, i) => quarterLabel(issue.start_index + i));
      const offset = cursor - issue.start_index;
      const sets = [["风电", "wind_kw", p.blue], ["光伏", "pv_kw", p.amber], ["负荷", "load_kw", p.green]].map(
        ([name, key, color]) => ({
          label: `${name} · ${sourceLabel[issue.channel_sources?.[key]] || "预测"}`, values: issue[key], color, unit: "kW",
        }),
      );
      if (w.planned_electrolyzer_kw?.length) sets.push({
        label: "MPC 计划电解总功率", values: points.map((_, i) => w.planned_electrolyzer_kw[i - offset] ?? null),
        color: p.cyan, dash: [5, 4], unit: "kW",
      });
      const detailLegend = document.querySelector("#mtsWindowForecastLegend");
      if (detailLegend) detailLegend.innerHTML = legendHtml(sets);
      drawLineChart(document.querySelector("#mtsCurrentWindow"), points, sets, { includeZero: true, axisDigits: 0, cursorIndex: offset });
      return;
    }
    const wl = Array.isArray(w.labels) ? w.labels : labels.slice(cursor, Math.min(labels.length,cursor+8));
    const wf = w.wind_forecast_kw || w.wind_kw || [];
    const pf = w.pv_forecast_kw || w.pv_kw || [];
    const lf = w.load_forecast_kw || w.load_kw || [];
    const intradayNet = netSeries(wf,pf,lf);
    const f = outlook.forecast;
    const dayNet = netSeries(f.wind_kw?.slice(cursor,cursor+wl.length), f.pv_kw?.slice(cursor,cursor+wl.length), f.load_kw?.slice(cursor,cursor+wl.length));
    drawLineChart(document.querySelector("#mtsCurrentWindow"), wl, [
      {label:"日前净功率",values:dayNet,color:p.blue,dash:[5,4],unit:"kW"},
      ...(!Array.isArray(result.intraday_forecast_issues) && !isLive ? [{label:"旧回放修正预测",values:intradayNet,color:p.cyan,width:2.5,unit:"kW"}] : []),
      ...observationSets.filter((dataset) => finiteNumber(dataset.values[cursor]) !== null)
        .map((dataset) => ({ ...dataset, showPoints: true, values: wl.map((_, i) => i === 0 ? dataset.values[cursor] : null) })),
    ], {includeZero:true,axisDigits:0,cursorIndex:0});
  }
}

function updatePlayback(result, index) {
  const max = Math.max(0, (result?.labels?.length || 1) - 1);
  playbackIndex = Math.max(0, Math.min(max, Number(index) || 0));
  const slider = document.querySelector("#mtsTimeline"); if (slider) slider.value = String(playbackIndex);
  const time = document.querySelector("#mtsCurrentTime"); if (time) time.textContent = result?.labels?.[playbackIndex] || "—";
  const card = document.querySelector(".rolling-window-card");
  if (card) {
    const holder = document.createElement("div"); holder.innerHTML = currentWindowCard(result, playbackIndex);
    card.replaceWith(holder.firstElementChild);
  }
  drawRolling(result, playbackIndex);
}

function togglePlayback(result) {
  if (playbackTimer) { stopPlayback(); return; }
  const button = document.querySelector("#mtsPlay"); if (button) { button.textContent = "暂停"; button.dataset.playing = "true"; }
  playbackTimer = window.setInterval(() => {
    const max = Math.max(0, (result?.labels?.length || 1) - 1);
    if (playbackIndex >= max) { stopPlayback(); return; }
    updatePlayback(result, playbackIndex + 1);
  }, Math.max(90, 700 / playbackSpeed));
}

function drawRealtime(rt) {
  if (!rt) return;
  const rows = (rt.actions || []).map((x) => ({ label: `${x.device} ${x.kind}`, value: x.delta_kw }));
  drawBarChart(document.querySelector("#mtsRealtimeActions"), rows.map((x) => x.label), [{ label: "调节量", values: rows.map((x) => x.value), unit: "kW" }], { includeZero: true });
}

function bind(root, state) {
  for (const [id, key] of [["mtsTrigger","trigger"],["mtsThreads","threads"]]) {
    const field = root.querySelector(`#${id}`);
    if (!field) continue;
    field.value = String(rollingDraft[key]);
    field.disabled = liveStepRunning || runningMultiscale;
    field.addEventListener("change", () => {
      const value = finiteNumber(field.value);
      if (value !== null) rollingDraft[key] = value;
    });
  }
  const rollingOptions = root.querySelector(".rolling-options");
  if (rollingOptions) {
    rollingOptions.open = rollingDraft.open;
    rollingOptions.addEventListener("toggle", () => {
      if (rollingOptions.isConnected) rollingDraft.open = rollingOptions.open;
    });
  }
  if (!state.dataHubStatus && !dataHubLoading) refreshDataHub();
  root.querySelector("#syncOnlineHistory")?.addEventListener("click", syncHistoryFromOnline);
  root.querySelector("#fetchLiveNow")?.addEventListener("click", fetchLiveNow);
  root.querySelector("#readDeviceOnce")?.addEventListener("click", readRs485Once);
  root.querySelector("#toggleAcquisition")?.addEventListener("click", toggleDeviceAcquisition);
  root.querySelector("#runLiveStep")?.addEventListener("click", runLiveStep);
  root.querySelector("#toggleAutoLive")?.addEventListener("click", toggleAutoLive);
  root.querySelector("#liveDataSource")?.addEventListener("change", (event) => { liveSource = event.target.value === "device" ? "device" : "online"; });
  root.querySelector("#runForecast")?.addEventListener("click", runForecast);
  root.querySelector("#showForecastDiagnostics")?.addEventListener("click", () => {
    const details = root.querySelector("#forecastTraceDetails");
    if (details) { forecastDisclosureState.set(state.forecastResult,true); details.open = true; details.scrollIntoView({ behavior: "smooth", block: "start" }); }
  });
  root.querySelector("#forecastTraceDetails")?.addEventListener("toggle", (event) => {
    if (!event.currentTarget.isConnected) return;
    forecastDisclosureState.set(state.forecastResult,event.currentTarget.open);
    if (event.currentTarget.open) window.requestAnimationFrame(() => drawForecast(state.forecastResult));
  });
  root.querySelector("#importHistory")?.addEventListener("click", () => root.querySelector("#historyFile")?.click());
  root.querySelector("#historyFile")?.addEventListener("change", async (event) => { try { await importHistoryFile(event.target.files?.[0]); } catch (error) { announceError(`历史数据导入失败 ${error.message}`); } finally { event.target.value = ""; } });
  root.querySelector("#loadSimulationHistory")?.addEventListener("click", loadSimulationHistory);
  root.querySelector("#downloadHistoryTemplate")?.addEventListener("click", downloadHistoryTemplate);
  root.querySelector("#runMultiscale")?.addEventListener("click", runMultiscale);
  root.querySelector("#runRealtime")?.addEventListener("click", () => runRealtime(state.multiscaleResult));
  const result = state.multiscaleResult;
  if (result) {
    root.querySelector("#mtsTimeline")?.addEventListener("input", (event) => { stopPlayback(); updatePlayback(result, event.target.value); });
    root.querySelector("#mtsPrev")?.addEventListener("click", () => { stopPlayback(); updatePlayback(result, playbackIndex - 1); });
    root.querySelector("#mtsNext")?.addEventListener("click", () => { stopPlayback(); updatePlayback(result, playbackIndex + 1); });
    root.querySelector("#mtsPlay")?.addEventListener("click", () => togglePlayback(result));
    root.querySelector("#mtsSpeed")?.addEventListener("change", (event) => { const wasPlaying = Boolean(playbackTimer); stopPlayback(); playbackSpeed = Number(event.target.value) || 1; if (wasPlaying) togglePlayback(result); });
  }
}

function syncDeviceMonitor(state) {
  const running = Boolean(state?.deviceStatus?.acquisition?.running);
  if (!running) {
    if (deviceMonitorTimer) window.clearInterval(deviceMonitorTimer);
    deviceMonitorTimer = null;
    return;
  }
  if (deviceMonitorTimer) return;
  deviceMonitorTimer = window.setInterval(() => {
    if (!String(window.location.hash || "").includes("multiscale")) {
      window.clearInterval(deviceMonitorTimer);
      deviceMonitorTimer = null;
      return;
    }
    refreshDataHub({ reason: "data-hub-poll" });
  }, 3000);
}

export function renderMultiscale(root, state) {
  const forecast = state.forecastResult, result = state.multiscaleResult, rt = state.realtimeResult;
  const info = historyInfo(state.forecastHistory);
  const forecastReady = Boolean(forecast?.wind?.forecast?.length);
  const dayAhead = dayAheadInfo(state);
  const launch = !forecastReady
    ? `<section class="mts-gate-band ux25-gate"><span class="gate-icon">${icon("forecast")}</span><div><h3>先完成日前预测</h3></div></section>`
    : !dayAhead.ready
      ? `<section class="mts-gate-band active ux25-gate"><span class="gate-icon">${icon("dayahead")}</span><div><h3>预测完成，进入日前调度</h3></div><a class="button primary" href="#/optimizer">日前调度 →</a></section>`
      : `<section class="mts-launch-band ux25-launch-band mts-launch-compact rolling-control-bar"><div class="launch-copy"><span class="launch-icon">${icon("intraday")}</span><div><h3>日内滚动</h3><p>每 2 h 发布预测，每 15 min 执行控制</p></div></div><div class="mts-live-primary"><label><span>实时数据源</span><select id="liveDataSource"><option value="online" ${liveSource==="online"?"selected":""}>在线气象</option><option value="device" ${liveSource==="device"?"selected":""}>设备实测</option></select></label><button id="runLiveStep" class="button primary" type="button" ${liveStepRunning || runningMultiscale || runningForecast ? "disabled" : ""}>${liveStepRunning ? "滚动中" : "执行当前 15 min"}</button></div><details class="rolling-options"><summary><span>滚动参数与回放</span></summary><div class="rolling-options-grid"><label><span>偏差触发</span><div class="rolling-number"><input id="mtsTrigger" type="number" min="0.1" max="30" step="0.5" value="3"><b>%</b></div></label><label><span>日内预测窗口</span><input value="4 h / 16 点" aria-label="每 2 h 发布十六个预测点" readonly></label><label><span>计算线程</span><select id="mtsThreads"><option value="0" selected>自动分配</option><option value="1">1 线程</option><option value="4">4 线程</option><option value="8">8 线程</option><option value="16">16 线程</option></select></label><div class="rolling-actions"><button id="toggleAutoLive" class="button ${liveAutoEnabled ? "secondary" : "quiet"}" type="button">${liveAutoEnabled ? "停止自动" : "自动 15 min"}</button><button id="runMultiscale" class="text-button replay-button" type="button" ${runningMultiscale || runningForecast ? "disabled" : ""}>${runningMultiscale ? "回放中" : "整日回放验证"}</button></div></div></details></section>`;
  root.innerHTML = `<div class="page-stack mts-page ux25-mts-page">
    <section class="mts-titlebar ux25-mts-title"><div><h2>预测与滚动调度</h2></div></section>
    ${workflowStrip(state)}
    ${dataHubPanel(state)}
    ${forecastPanel(forecast, state)}
    ${launch}
    ${multiscaleProgress ? operationProgressMarkup(multiscaleProgress, { id: "multiscale-calculation", title: multiscaleProgress.operation === "multiscale_live" ? "当前 15 min 滚动计算" : "整日 15 min MPC 回放", unitLabel: "滚动窗口" }) : ""}
    ${rollingPanels(result)}
    ${realtimePanel(result, rt)}
  </div>`;
  restoreForecastDisclosure(root, forecast);
  bind(root, state);
  syncDeviceMonitor(state);
  requestAnimationFrame(() => { drawForecast(forecast); drawRolling(result, playbackIndex); drawRealtime(rt); });
}
