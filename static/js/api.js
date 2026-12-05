"use strict";

export class ApiError extends Error {
  constructor(message, status = 0, payload = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

function errorMessage(payload, status) {
  const root = payload?.error;
  const first = root?.details?.errors?.[0]?.message
    || payload?.errors?.[0]?.message
    || payload?.errors?.[0];
  const message = root?.message || payload?.message || `请求失败（HTTP ${status}）`;
  return first ? `${message}：${typeof first === "string" ? first : JSON.stringify(first)}` : message;
}

export async function request(url, options = {}) {
  const { timeoutMs = 0, ...fetchOptions } = options;
  const controller = timeoutMs > 0 && !fetchOptions.signal ? new AbortController() : null;
  const timeout = controller ? window.setTimeout(() => controller.abort(), timeoutMs) : null;
  let response;
  try {
    response = await fetch(url, { credentials: "same-origin", ...fetchOptions, ...(controller ? { signal: controller.signal } : {}) });
  } catch (error) {
    if (error?.name === "AbortError" && controller) throw new ApiError(`请求超时（${Math.round(timeoutMs / 1000)} s）`, 0, { url, timeout: true });
    if (error?.name === "AbortError") throw new ApiError("请求已取消", 0, { url, cancelled: true });
    throw error;
  } finally {
    if (timeout) window.clearTimeout(timeout);
  }
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await response.json().catch(() => ({}))
    : await response.text();
  if (!response.ok) throw new ApiError(errorMessage(payload, response.status), response.status, payload);
  return payload;
}

function jsonOptions(method, body) {
  return {
    method,
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(body),
  };
}

export function createProgressId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  globalThis.crypto?.getRandomValues?.(bytes);
  if (!bytes.some(Boolean)) {
    const seed = `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`;
    return `web-${seed}`.slice(0, 64);
  }
  return [...bytes].map((value) => value.toString(16).padStart(2, "0")).join("");
}

function routeKey() {
  return String(globalThis.location?.hash || "").replace(/^#\/?/, "").split(/[/?]/)[0];
}

async function progressiveRequest(url, body, progress = {}) {
  const progressId = progress.progressId || createProgressId();
  const initialRoute = routeKey();
  const pollIntervalMs = Math.max(250, Number(progress.pollIntervalMs) || 500);
  let polling = typeof progress.onProgress === "function";
  let settled = false;
  let timer = null;
  const stopPolling = () => {
    polling = false;
    if (timer !== null) globalThis.clearTimeout(timer);
    timer = null;
  };
  const onRouteChange = () => {
    if (routeKey() !== initialRoute) stopPolling();
  };
  globalThis.addEventListener?.("hashchange", onRouteChange);

  const poll = async () => {
    if (!polling || settled) return;
    try {
      const snapshot = await request(`/api/progress/${encodeURIComponent(progressId)}`, {
        headers: { Accept: "application/json" },
        ...(progress.signal ? { signal: progress.signal } : {}),
      });
      if (!polling || settled) return;
      progress.onProgress(snapshot);
      if (["completed", "failed"].includes(String(snapshot?.state || ""))) {
        stopPolling();
        return;
      }
    } catch (error) {
      // The POST can win the first race with the poller. A brief 404 therefore
      // means "not registered yet", not a failed computation.
      if (error?.name === "AbortError" || progress.signal?.aborted) {
        stopPolling();
        return;
      }
      if (!(error instanceof ApiError && error.status === 404)) progress.onPollError?.(error);
    }
    if (polling && !settled) timer = globalThis.setTimeout(poll, pollIntervalMs);
  };

  if (polling) {
    progress.onProgress({
      progress_id: progressId,
      operation: progress.operation || null,
      state: "queued",
      stage: "submitting",
      stage_label: "正在提交计算任务",
      percent: null,
      completed_units: null,
      total_units: null,
      started_at: new Date().toISOString(),
      client_pending: true,
    });
    timer = globalThis.setTimeout(poll, 120);
  }

  const readTerminalSnapshot = async () => {
    if (!polling || progress.signal?.aborted) return;
    try {
      const snapshot = await request(`/api/progress/${encodeURIComponent(progressId)}`, {
        headers: { Accept: "application/json" },
        ...(progress.signal ? { signal: progress.signal } : {}),
      });
      progress.onProgress(snapshot);
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) progress.onPollError?.(error);
    }
  };

  try {
    const payload = await request(url, {
      ...jsonOptions("POST", { ...body, progress_id: progressId }),
      ...(progress.signal ? { signal: progress.signal } : {}),
    });
    settled = true;
    if (timer !== null) globalThis.clearTimeout(timer);
    timer = null;
    // Read, never synthesize, the terminal 100% event before the caller swaps
    // the progress panel for results.
    await readTerminalSnapshot();
    return payload;
  } catch (error) {
    settled = true;
    if (timer !== null) globalThis.clearTimeout(timer);
    timer = null;
    // A failed POST may still have a precise backend failure stage. Surface it
    // when available instead of replacing it with a generic client message.
    await readTerminalSnapshot();
    throw error;
  } finally {
    settled = true;
    stopPolling();
    globalThis.removeEventListener?.("hashchange", onRouteChange);
  }
}

export const api = {
  health: () => request("/api/health"),
  runtimeHealth: () => request("/api/runtime/health"),
  defaultScenario: () => request("/api/scenario/default"),
  validateScenario: (scenario) => request("/api/validate", jsonOptions("POST", { scenario })),
  optimize: (scenario, options, forecast = {}, progress = {}) => progressiveRequest("/api/optimize", { scenario, options, forecast }, { operation: "optimize", ...progress }),
  selectPareto: (scenario, paretoPoint, options, forecast = {}) => request("/api/optimize/pareto-select", jsonOptions("POST", { scenario, pareto_point: paretoPoint, options, forecast })),
  forecast: (scenario, history = {}) => request("/api/forecast/run", jsonOptions("POST", { scenario, history })),
  dataStatus: () => request("/api/data/status"),
  dataConfig: () => request("/api/data/config"),
  saveDataConfig: (config) => request("/api/data/config", jsonOptions("POST", { config })),
  syncOnlineHistory: (scenario, days, latitude, longitude, existingHistory = {}) => request("/api/data/history/sync", { ...jsonOptions("POST", { scenario, days, latitude, longitude, existing_history: existingHistory }), timeoutMs: 120000 }),
  fetchLiveWeather: (scenario, latitude, longitude) => request("/api/data/live/fetch", { ...jsonOptions("POST", { scenario, latitude, longitude }), timeoutMs: 30000 }),
  latestData: () => request("/api/data/latest"),
  ingestMeasurement: (measurement) => request("/api/data/ingest", jsonOptions("POST", measurement)),
  ingestMeasurementCsv: (content) => request("/api/data/ingest/csv", jsonOptions("POST", { csv: content })),
  deviceStatus: () => request("/api/devices/status"),
  saveDeviceConfig: (config) => request("/api/devices/config", jsonOptions("POST", { config })),
  readDeviceOnce: () => request("/api/devices/read-once", jsonOptions("POST", {})),
  startDeviceAcquisition: () => request("/api/devices/acquisition/start", jsonOptions("POST", {})),
  stopDeviceAcquisition: () => request("/api/devices/acquisition/stop", jsonOptions("POST", {})),
  simulateDevice: (payload = {}) => request("/api/devices/simulate", jsonOptions("POST", payload)),
  multiscale: (scenario, options = {}, history = {}, forecast = {}, dayAheadRunId = null, progress = {}) => progressiveRequest("/api/multiscale/run", { scenario, options, history, forecast, day_ahead_run_id: dayAheadRunId }, { operation: "multiscale_replay", ...progress }),
  multiscaleLiveStep: (scenario, options = {}, history = {}, forecast = {}, dayAheadRunId = null, source = "online", latitude = null, longitude = null, progress = {}) => progressiveRequest("/api/multiscale/live-step", { scenario, options, history, forecast, day_ahead_run_id: dayAheadRunId, source, latitude, longitude }, { operation: "multiscale_live", ...progress }),
  realtime: (scenario, state, disturbanceKw, responseIntervalSeconds = 1) => request("/api/realtime/respond", jsonOptions("POST", { scenario, state, disturbance_kw: disturbanceKw, response_interval_seconds: responseIntervalSeconds })),
  certifiedAudit: (scenario, options = {}) => request("/api/audit/milp", jsonOptions("POST", { scenario, options })),
  nativeHealth: () => request("/api/native/health"),

  listScenarios: () => request("/api/scenarios"),
  getScenario: (id) => request(`/api/scenarios/${encodeURIComponent(id)}`),
  createScenario: (payload) => request("/api/scenarios", jsonOptions("POST", payload)),
  updateScenario: (id, payload) => request(`/api/scenarios/${encodeURIComponent(id)}`, jsonOptions("PUT", payload)),
  deleteScenario: (id) => request(`/api/scenarios/${encodeURIComponent(id)}`, { method: "DELETE", headers: { Accept: "application/json" } }),
  transformScenario: (payload) => request("/api/scenarios/transform", jsonOptions("POST", payload)),
  importJson: (scenario, metadata = {}) => request("/api/scenarios/import", jsonOptions("POST", { format: "json", scenario, ...metadata })),
  importCsv: (content, metadata = {}) => request("/api/scenarios/import", jsonOptions("POST", { format: "csv", content, ...metadata })),
  importFile: (file) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return request("/api/scenarios/import", { method: "POST", headers: { Accept: "application/json" }, body: form });
  },

  compareSchemes: (scenario, schemes, options, progress = {}) => progressiveRequest("/api/experiments/compare", { scenario, schemes, options }, { operation: "scheme_comparison", ...progress }),
  flexibilityBenchmark: (scenario, renewableScale = 1.35, options = {}) => request("/api/experiments/flexibility", jsonOptions("POST", { scenario, renewable_scale: renewableScale, options })),
  dispatchEffect: (scenario, scheme, options) => request("/api/experiments/dispatch-effect", jsonOptions("POST", { scenario, scheme, options })),
  runStress: (scenario, definition, options) => request("/api/experiments/stress", jsonOptions("POST", { scenario, definition, options })),
  listExperiments: (limit = 30) => request(`/api/experiments?limit=${encodeURIComponent(limit)}`),
  getExperiment: (id) => request(`/api/experiments/${encodeURIComponent(id)}`),

  listRuns: (limit = 50) => request(`/api/runs?limit=${encodeURIComponent(limit)}`),
  getRun: (id) => request(`/api/runs/${encodeURIComponent(id)}`),
  runExportUrl: (id, format) => `/api/runs/${encodeURIComponent(id)}/export?format=${encodeURIComponent(format)}`,

  async downloadRun(id, format) {
    const response = await fetch(this.runExportUrl(id, format), { credentials: "same-origin" });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new ApiError(errorMessage(payload, response.status), response.status, payload);
    }
    const disposition = response.headers.get("Content-Disposition") || "";
    const matched = disposition.match(/filename\*?=(?:UTF-8'')?["']?([^"';]+)|filename=["']?([^"';]+)/i);
    return {
      blob: await response.blob(),
      filename: decodeURIComponent(matched?.[1] || matched?.[2] || `dispatch-${id}.${format}`),
    };
  },
};
