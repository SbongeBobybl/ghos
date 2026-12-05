"use strict";

import { assetSvg } from "./asset-visuals.js";
import { api } from "./api.js";
import { announceError, escapeHtml, finiteNumber, formatNumber, store, toast } from "./state.js";

let loading = false;
let actionBusy = false;
let monitorTimer = null;

const fallbackConfig = {
  port: "",
  baudrate: 9600,
  timeout_seconds: 0.8,
  poll_interval_seconds: 5,
  station_id: "lab_station_01",
  wind_height_m: 10,
  radiation_interval: "instantaneous",
  devices: {
    wind: { enabled: false, name: "风速传感器", slave_id: 2, function: 3, register: 0, count: 1, data_type: "uint16", word_order: "big", scale: 0.1, offset: 0, field: "wind_speed_ms", unit: "m/s" },
    irradiance: { enabled: false, name: "太阳总辐射传感器", slave_id: 1, function: 3, register: 0, count: 1, data_type: "uint16", word_order: "big", scale: 1, offset: 0, field: "irradiance_wm2", unit: "W/m²" },
  },
};

function fmtTime(ts) {
  if (!ts) return "—";
  try { return new Date(ts).toLocaleString("zh-CN", { hour12: false }); }
  catch { return String(ts); }
}

function valueText(value, digits, unit) {
  const number = finiteNumber(value);
  return number === null ? "—" : `${formatNumber(number, digits)} ${unit}`;
}

function sourceType(row) {
  const raw = String(row?.source_type || row?.source || "").toLowerCase();
  if (/sensor|rs485|modbus|device/.test(raw)) return { key: "sensor", label: "物理实测" };
  if (/simulat/.test(raw)) return { key: "simulation", label: "模拟 / 非实测" };
  if (/archive|reanalysis|era5/.test(raw)) return { key: "reanalysis", label: "网格再分析" };
  if (/forecast|open.?meteo|online/.test(raw)) return { key: "model_forecast", label: "天气模式" };
  return { key: "unknown", label: "来源未核验" };
}

function mergedConfig(state) {
  const cfg = state.deviceStatus?.config || {};
  return {
    ...fallbackConfig,
    ...cfg,
    devices: {
      wind: { ...fallbackConfig.devices.wind, ...(cfg.devices?.wind || {}) },
      irradiance: { ...fallbackConfig.devices.irradiance, ...(cfg.devices?.irradiance || {}) },
    },
  };
}

function updateLiveView(state) {
  const status = state.deviceStatus || {};
  const cfg = mergedConfig(state);
  const acq = status.acquisition || {};
  const latest = state.dataHubStatus?.latest_device || null;
  const source = sourceType(latest);
  const freshnessValue = latest?.freshness || state.dataHubStatus?.freshness || (latest ? "unknown" : "missing");
  const age = finiteNumber(state.dataHubStatus?.latest_device_age_seconds ?? (typeof freshnessValue === "object" ? freshnessValue.age_seconds : null) ?? latest?.age_seconds);
  const freshness = String(typeof freshnessValue === "object" ? freshnessValue.status || "unknown" : freshnessValue);
  const quality = String(state.dataHubStatus?.quality_state || latest?.quality_state || latest?.quality || "unknown");
  const freshnessLabel = ({ fresh: "新鲜", stale: "陈旧", clock_skew: "时钟偏差", no_data: "暂无数据", missing: "暂无数据", unknown: "待判定" })[freshness] || freshness;
  const qualityLabel = ({ measured_valid: "实测有效", measured_stale: "实测陈旧", measured_suspect: "实测可疑", no_data: "暂无数据", unknown: "待判定" })[quality] || quality;
  const setText = (selector, value) => { const node = document.querySelector(selector); if (node) node.textContent = value; };
  setText("#dcAcqState", acq.running ? "连续采集中" : "已停止");
  setText("#dcAcqDetail", acq.samples ? `累计 ${formatNumber(acq.samples, 0)} 次` : `周期 ${formatNumber(cfg.poll_interval_seconds, 0)} s`);
  setText("#dcLatestSource", latest ? source.label : "暂无实测");
  setText("#dcLatestDetail", latest ? `${latest.source || "RS485"} · ${age === null ? fmtTime(latest.timestamp) : `${formatNumber(age, 0)} s 前`}` : "不会回退显示模式或模拟数据");
  setText("#dcWindValue", valueText(latest?.wind_speed_ms, 2, "m/s"));
  setText("#dcIrrValue", valueText(latest?.irradiance_wm2, 0, "W/m²"));
  setText("#dcLoadValue", valueText(latest?.load_kw, 1, "kW"));
  setText("#dcSampleTime", latest ? fmtTime(latest.timestamp) : "—");
  const meta = document.querySelector("#dcLatestMeta");
  if (meta) meta.innerHTML = `<em class="source-badge source-${source.key}">${latest ? escapeHtml(source.label) : "等待实测"}</em>${metaTail(latest, freshnessLabel, qualityLabel)}`;
  const recent = document.querySelector("#dcRecentRows");
  if (recent) recent.innerHTML = recentRows(state);
}

// One statement per fact: with no sample the badge already says so, and a freshness
// label that equals the quality label is shown once.
function metaTail(latest, freshnessLabel, qualityLabel) {
  if (!latest) return "";
  return [...new Set([freshnessLabel, qualityLabel])].map((label) => ` · ${escapeHtml(label)}`).join("");
}

async function refresh({ render = true } = {}) {
  if (loading) return;
  loading = true;
  try {
    const [device, data] = await Promise.allSettled([api.deviceStatus(), api.dataStatus()]);
    const patch = {};
    if (device.status === "fulfilled") patch.deviceStatus = device.value;
    if (data.status === "fulfilled") {
      patch.dataHubStatus = data.value;
      patch.dataHubConfig = data.value.config || null;
    }
    store.set(patch, render ? "device-center-status" : "device-center-poll");
    if (!render) updateLiveView(store.get());
    if (device.status === "rejected" && data.status === "rejected") throw device.reason || data.reason;
  } catch (error) {
    announceError(`设备状态读取失败：${error?.message || error}`);
  } finally { loading = false; }
}

function portOptions(status, selected) {
  const ports = Array.isArray(status?.ports) ? status.ports : [];
  const known = new Set(ports.map((x) => String(x.device)));
  const rows = [`<option value="" ${selected ? "" : "selected"}>请选择 COM 串口</option>`];
  if (selected && !known.has(selected)) rows.push(`<option value="${escapeHtml(selected)}" selected>${escapeHtml(selected)} · 已保存</option>`);
  for (const item of ports) {
    const name = String(item.device || "");
    rows.push(`<option value="${escapeHtml(name)}" ${name === selected ? "selected" : ""}>${escapeHtml(name)}${item.description ? ` · ${escapeHtml(item.description)}` : ""}</option>`);
  }
  return rows.join("");
}

function deviceRow(key, title, cfg) {
  const id = key === "wind" ? "Wind" : "Irr";
  const unit = key === "wind" ? "m/s" : "W/m²";
  return `<section class="dc-device-row ${cfg.enabled ? "enabled" : ""}">
    <div class="dc-device-name">
      ${assetSvg(key === "wind" ? "sensor_wind_navy" : "sensor_irradiance_blue")}
      <label class="dc-switch"><input id="dc${id}Enabled" aria-label="启用${escapeHtml(title)}" type="checkbox" ${cfg.enabled ? "checked" : ""}><span></span></label>
      <div><strong>${title}</strong><small>${key === "wind" ? "风速实测" : "太阳总辐射实测"}</small></div>
    </div>
    <label><span>设备地址</span><input id="dc${id}Slave" type="number" min="1" max="247" value="${escapeHtml(String(cfg.slave_id))}"></label>
    <label><span>功能码</span><select id="dc${id}Function"><option value="3" ${Number(cfg.function)===3?"selected":""}>03 保持寄存器</option><option value="4" ${Number(cfg.function)===4?"selected":""}>04 输入寄存器</option></select></label>
    <label><span>寄存器</span><input id="dc${id}Register" type="number" min="0" max="65535" value="${escapeHtml(String(cfg.register))}"></label>
    <label><span>数据类型</span><select id="dc${id}Type">${["uint16","int16","uint32","int32","float32"].map((t)=>`<option value="${t}" ${String(cfg.data_type)===t?"selected":""}>${t}</option>`).join("")}</select></label>
    <label><span>倍率</span><input id="dc${id}Scale" type="number" step="0.0001" value="${escapeHtml(String(cfg.scale))}"></label>
    <label><span>偏置</span><input id="dc${id}Offset" type="number" step="0.0001" value="${escapeHtml(String(cfg.offset || 0))}"></label>
    <div class="dc-device-unit"><span>输出</span><strong>${unit}</strong></div>
  </section>`;
}

function recentRows(state) {
  const rows = Array.isArray(state.dataHubStatus?.recent) ? [...state.dataHubStatus.recent].reverse().slice(0, 8) : [];
  if (!rows.length) return `<div class="dc-empty">还没有采样数据。没有传感器时可先使用“模拟注入”验证整条链路。</div>`;
  return `<div class="dc-log-table">
    <div class="dc-log-head"><span>时间</span><span>风速</span><span>辐照度</span><span>来源</span><span>质量</span></div>
    ${rows.map((row)=>{ const source = sourceType(row); return `<div class="dc-log-row"><time>${escapeHtml(fmtTime(row.timestamp))}</time><b>${valueText(row.wind_speed_ms,2,"m/s")}</b><b>${valueText(row.irradiance_wm2,0,"W/m²")}</b><span><em class="source-badge source-${source.key}">${escapeHtml(source.label)}</em><small>${escapeHtml(row.source || "—")}</small></span><span>${escapeHtml(row.quality_state || row.quality || "—")}</span></div>`; }).join("")}
  </div>`;
}

function readDeviceConfig(state) {
  const current = mergedConfig(state);
  function dev(id, base, field, unit) {
    const type = String(document.querySelector(`#dc${id}Type`)?.value || base.data_type || "uint16");
    return {
      ...base,
      enabled: Boolean(document.querySelector(`#dc${id}Enabled`)?.checked),
      slave_id: Number(document.querySelector(`#dc${id}Slave`)?.value || base.slave_id),
      function: Number(document.querySelector(`#dc${id}Function`)?.value || base.function || 3),
      register: Number(document.querySelector(`#dc${id}Register`)?.value || base.register || 0),
      count: ["uint32","int32","float32"].includes(type) ? 2 : 1,
      data_type: type,
      scale: Number(document.querySelector(`#dc${id}Scale`)?.value ?? base.scale ?? 1),
      offset: Number(document.querySelector(`#dc${id}Offset`)?.value ?? base.offset ?? 0),
      field,
      unit,
    };
  }
  return {
    ...current,
    port: String(document.querySelector("#dcPort")?.value || ""),
    baudrate: Number(document.querySelector("#dcBaud")?.value || 9600),
    timeout_seconds: Number(document.querySelector("#dcTimeout")?.value || 0.8),
    poll_interval_seconds: Number(document.querySelector("#dcPoll")?.value || 5),
    station_id: String(document.querySelector("#dcStation")?.value || "").trim(),
    wind_height_m: Number(document.querySelector("#dcWindHeight")?.value || 10),
    radiation_interval: String(document.querySelector("#dcRadiationInterval")?.value || "instantaneous"),
    devices: {
      wind: dev("Wind", current.devices.wind, "wind_speed_ms", "m/s"),
      irradiance: dev("Irr", current.devices.irradiance, "irradiance_wm2", "W/m²"),
    },
  };
}

async function saveConfig({ quiet = false } = {}) {
  const config = readDeviceConfig(store.get());
  const result = await api.saveDeviceConfig(config);
  store.set({ deviceStatus: result.status || { ...(store.get().deviceStatus || {}), config: result.config } }, "device-center-config");
  if (!quiet) toast("RS485 配置已保存", "success");
  return result;
}

async function doAction(fn, startReason, doneReason, successMessage) {
  if (actionBusy) return;
  actionBusy = true;
  try {
    await fn();
    await refresh();
    if (successMessage) toast(successMessage, "success");
  } catch (error) {
    announceError(error?.message || String(error));
  } finally {
    actionBusy = false;
  }
}

function bind(root, state) {
  root.querySelector("#dcRefresh")?.addEventListener("click", refresh);
  root.querySelector("#dcSave")?.addEventListener("click", () => doAction(() => saveConfig({ quiet: true }), "device-save-start", "device-save-done", "设备配置已保存"));
  root.querySelector("#dcReadOnce")?.addEventListener("click", () => doAction(async () => { await saveConfig({ quiet: true }); await api.readDeviceOnce(); }, "device-read-start", "device-read-done", "读取成功，数据已写入 Data Hub"));
  root.querySelector("#dcToggle")?.addEventListener("click", () => doAction(async () => {
    const running = Boolean(store.get().deviceStatus?.acquisition?.running);
    if (running) await api.stopDeviceAcquisition();
    else { await saveConfig({ quiet: true }); await api.startDeviceAcquisition(); }
  }, "device-acq-start", "device-acq-done", Boolean(state.deviceStatus?.acquisition?.running) ? "连续采集已停止" : "连续采集已启动"));
  root.querySelector("#dcCsvUpload")?.addEventListener("click", () => root.querySelector("#dcCsvFile")?.click());
  root.querySelector("#dcCsvFile")?.addEventListener("change", (event) => doAction(async () => {
    const file = event.target.files?.[0];
    if (!file) return;
    const result = await api.ingestMeasurementCsv(await file.text());
    const accepted = Number(result.accepted_count || 0);
    const rejected = Number(result.rejected_count || 0);
    toast(`CSV 校验完成：接收 ${accepted} 条，拒绝 ${rejected} 条`, rejected ? "warning" : "success");
    event.target.value = "";
  }, "device-csv-start", "device-csv-done", null));
  root.querySelector("#dcSimulate")?.addEventListener("click", () => doAction(async () => {
    const wind = finiteNumber(root.querySelector("#dcSimWind")?.value);
    const irr = finiteNumber(root.querySelector("#dcSimIrr")?.value);
    if (wind === null || wind < 0 || wind > 80) throw new Error("模拟风速应在 0~80 m/s");
    if (irr === null || irr < 0 || irr > 1600) throw new Error("模拟辐照度应在 0~1600 W/m²");
    await api.simulateDevice({ wind_speed_ms: wind, irradiance_wm2: irr });
  }, "device-sim-start", "device-sim-done", "模拟数据已注入；该数据明确标记为模拟值"));
}

function startMonitor(state) {
  const running = Boolean(state.deviceStatus?.acquisition?.running);
  if (!running) {
    if (monitorTimer) window.clearInterval(monitorTimer);
    monitorTimer = null;
    return;
  }
  if (monitorTimer) return;
  monitorTimer = window.setInterval(() => {
    if (!String(window.location.hash || "").includes("devices")) {
      window.clearInterval(monitorTimer); monitorTimer = null; return;
    }
    refresh({ render: false });
  }, 2500);
}

export function renderDevices(root, state) {
  if (!state.deviceStatus) {
    root.innerHTML = `<div class="page-stack dc-page dc-minimal-page"><section class="dc-hero"><div><span class="eyebrow">FIELD DATA</span><h2>现场设备</h2><p>正在读取串口环境与已保存配置…</p></div><button class="button quiet" type="button" disabled>读取中</button></section></div>`;
    if (!loading) window.setTimeout(refresh, 0);
    return;
  }
  const status = state.deviceStatus || {};
  const cfg = mergedConfig(state);
  const windCfg = cfg.devices.wind;
  const irrCfg = cfg.devices.irradiance;
  const acq = status.acquisition || {};
  const latest = state.dataHubStatus?.latest_device || null;
  const latestSource = sourceType(latest);
  const freshnessValue = latest?.freshness || state.dataHubStatus?.freshness || (latest ? "unknown" : "missing");
  const latestAge = finiteNumber(state.dataHubStatus?.latest_device_age_seconds ?? (typeof freshnessValue === "object" ? freshnessValue.age_seconds : null) ?? latest?.age_seconds);
  const freshness = String(typeof freshnessValue === "object" ? freshnessValue.status || "unknown" : freshnessValue);
  const quality = String(state.dataHubStatus?.quality_state || latest?.quality_state || latest?.quality || "unknown");
  const freshnessLabel = ({ fresh: "新鲜", stale: "陈旧", clock_skew: "时钟偏差", no_data: "暂无数据", missing: "暂无数据", unknown: "待判定" })[freshness] || freshness;
  const qualityLabel = ({ measured_valid: "实测有效", measured_stale: "实测陈旧", measured_suspect: "实测可疑", no_data: "暂无数据", unknown: "待判定" })[quality] || quality;
  const ports = Array.isArray(status.ports) ? status.ports : [];
  const serialReady = Boolean(status.serial_available);
  const running = Boolean(acq.running);
  const connectionReady = serialReady && Boolean(String(cfg.port || "").trim());

  root.innerHTML = `<div class="page-stack dc-page dc-minimal-page">
    <section class="dc-hero">
      <div><span class="eyebrow">FIELD DATA</span><h2>现场设备</h2><p>连接传感器并核验实时风速与辐照度。</p></div>
      <button id="dcRefresh" class="button quiet" type="button" ${loading?"disabled":""}>${loading?"刷新中":"刷新"}</button>
    </section>

    <section class="dc-status-grid">
      <article><span>串口环境</span><strong>${serialReady ? "就绪" : "未就绪"}</strong><small>${serialReady ? `${ports.length} 个 COM 端口` : escapeHtml(status.serial_error || "等待 pyserial")}</small><i class="${serialReady?"ok":""}"></i></article>
      <article><span>采集状态</span><strong id="dcAcqState">${running ? "连续采集中" : "已停止"}</strong><small id="dcAcqDetail">${acq.samples ? `累计 ${formatNumber(acq.samples,0)} 次` : `周期 ${formatNumber(cfg.poll_interval_seconds,0)} s`}</small><i class="${running?"ok":""}"></i></article>
      <article><span>物理实测来源</span><strong id="dcLatestSource">${latest ? escapeHtml(latestSource.label) : "暂无实测"}</strong><small id="dcLatestDetail">${latest ? `${escapeHtml(latest.source || "RS485")} · ${latestAge===null?fmtTime(latest.timestamp):`${formatNumber(latestAge,0)} s 前`}` : "不会回退显示模式或模拟数据"}</small><i class="${latest && latestSource.key==="sensor"?"ok":""}"></i></article>
    </section>

    <section class="dc-live-panel">
      <header><div><span>LIVE</span><h3>现场实测</h3></div><small id="dcLatestMeta"><em class="source-badge source-${latestSource.key}">${latest ? escapeHtml(latestSource.label) : "等待实测"}</em>${metaTail(latest, freshnessLabel, qualityLabel)}</small></header>
      <div class="dc-live-values">
        <div><span>风速</span><strong id="dcWindValue">${valueText(latest?.wind_speed_ms,2,"m/s")}</strong></div>
        <div><span>太阳总辐射</span><strong id="dcIrrValue">${valueText(latest?.irradiance_wm2,0,"W/m²")}</strong></div>
        <div><span>负荷</span><strong id="dcLoadValue">${valueText(latest?.load_kw,1,"kW")}</strong></div>
        <div><span>最近采样</span><strong id="dcSampleTime" class="dc-time-value">${latest ? escapeHtml(fmtTime(latest.timestamp)) : "—"}</strong></div>
      </div>
    </section>

    <section class="dc-connect-panel">
      <header><div><span>CONNECTION</span><h3>USB-RS485</h3></div><small>8N1 · Modbus RTU</small></header>
      <div class="dc-connect-core">
        <label><span>COM 串口</span><select id="dcPort">${portOptions(status, String(cfg.port || ""))}</select></label>
        <label><span>波特率</span><select id="dcBaud">${[1200,2400,4800,9600,19200,38400,57600,115200].map((x)=>`<option value="${x}" ${Number(cfg.baudrate)===x?"selected":""}>${x}</option>`).join("")}</select></label>
        <label><span>采样周期</span><div class="dc-field-unit"><input id="dcPoll" type="number" min="1" max="3600" step="1" value="${escapeHtml(String(cfg.poll_interval_seconds))}"><b>s</b></div></label>
      </div>
      <div class="dc-primary-actions"><button id="dcSave" class="button secondary" type="button" ${actionBusy?"disabled":""}>保存连接</button><button id="dcReadOnce" class="button quiet" type="button" ${actionBusy || !connectionReady?"disabled":""}>读取一次</button><button id="dcToggle" class="button primary" type="button" ${actionBusy || (!running && !connectionReady)?"disabled":""}>${running ? "停止采集" : "开始采集"}</button></div>
      ${!serialReady ? `<div class="dc-warning">串口环境未就绪；可在开发者工具中使用模拟链路。</div>` : !cfg.port ? `<div class="dc-warning">请先选择 COM 串口并保存连接。</div>` : ""}
    </section>

    <details class="dc-developer-tools">
      <summary><span><strong>高级 / 开发者工具</strong><small>寄存器、数据契约与链路测试</small></span><b aria-hidden="true">展开</b></summary>
      <div class="dc-developer-body">
        <details class="dc-tool-section">
          <summary><span><strong>通信元数据</strong><small>超时、站点与传感器时空基准</small></span></summary>
          <div class="dc-advanced-grid">
            <label><span>超时</span><div class="dc-field-unit"><input id="dcTimeout" type="number" min="0.1" max="10" step="0.1" value="${escapeHtml(String(cfg.timeout_seconds))}"><b>s</b></div></label>
            <label><span>站点 ID</span><input id="dcStation" type="text" maxlength="64" value="${escapeHtml(String(cfg.station_id || ""))}" placeholder="station-01"></label>
            <label><span>风速测高</span><div class="dc-field-unit"><input id="dcWindHeight" type="number" min="0.5" max="300" step="0.1" value="${escapeHtml(String(cfg.wind_height_m ?? 10))}"><b>m</b></div></label>
            <label><span>辐射时基</span><select id="dcRadiationInterval"><option value="instantaneous" ${cfg.radiation_interval!=="interval_mean"?"selected":""}>瞬时值</option><option value="interval_mean" ${cfg.radiation_interval==="interval_mean"?"selected":""}>采样区间均值</option></select></label>
          </div>
        </details>

        <details class="dc-tool-section">
          <summary><span><strong>寄存器映射</strong><small>按设备 Modbus 说明书配置</small></span></summary>
          <div class="dc-device-list">
            ${deviceRow("wind", "风速传感器", windCfg)}
            ${deviceRow("irradiance", "太阳总辐射传感器", irrCfg)}
          </div>
        </details>

        <details class="dc-tool-section">
          <summary><span><strong>HTTP / CSV 数据契约</strong><small>外部网关批量接入</small></span></summary>
          <div class="dc-ingress-grid">
            <article><span>JSON</span><strong>POST /api/data/ingest</strong><code>{ "timestamp": "2026-08-23T10:00:00+08:00",<br>  "device_id": "met-station-01",<br>  "wind_speed_ms": 6.4,<br>  "irradiance_wm2": 712 }</code><small>批量：/api/data/ingest/batch</small></article>
            <article><span>CSV</span><strong>POST /api/data/ingest/csv</strong><code>timestamp,device_id,wind_speed_ms,irradiance_wm2<br>2026-08-23T10:00:00+08:00,met-station-01,6.4,712</code><input id="dcCsvFile" type="file" accept=".csv,text/csv" hidden><button id="dcCsvUpload" class="button quiet" type="button" ${actionBusy?"disabled":""}>导入并校验</button></article>
            <article><span>质量约束</span><strong>MEASURED ≠ CLAIMED</strong><ul><li>时间戳包含 UTC 偏移</li><li>越界或陈旧样本显式拒收</li><li>来源与质量由服务端判定</li></ul></article>
          </div>
        </details>

        <details class="dc-tool-section source-isolation-panel" data-watermark="SIMULATED · NOT MEASURED">
          <summary><span><strong>模拟注入</strong><small>仅验证链路，不标记为实测</small></span></summary>
          <div class="dc-sim-row"><label><span>风速</span><div class="dc-field-unit"><input id="dcSimWind" type="number" min="0" max="80" step="0.1" value="4.8"><b>m/s</b></div></label><label><span>辐照度</span><div class="dc-field-unit"><input id="dcSimIrr" type="number" min="0" max="1600" step="10" value="650"><b>W/m²</b></div></label><button id="dcSimulate" class="button secondary" type="button" ${actionBusy?"disabled":""}>注入</button></div>
        </details>
      </div>
    </details>

    <details class="dc-trace-details">
      <summary><span><strong>最近采样与来源</strong><small>保留实测、模拟与在线数据标记</small></span></summary>
      <div id="dcRecentRows">${recentRows(state)}</div>
    </details>
  </div>`;

  bind(root, state);
  startMonitor(state);
}
