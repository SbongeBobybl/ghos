"use strict";

// A technology total is not a device state. Only the actual per-asset execution
// trace can initialize a replay response; never divide totals by capacity or clip.
function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
  return JSON.stringify(value);
}

function strictNumber(value, label) {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new Error(`${label}缺少有效数值，请重新运行日内滚动`);
  return value;
}

export function buildRealtimeState(scenario, result, index) {
  const powers = result?.schedules?.intraday_electrolyzer_power_kw;
  if (!powers || Array.isArray(powers) || typeof powers !== "object") throw new Error("该日内结果缺少逐设备执行记录，请重新运行日内滚动；ALK / PEM 总功率不能作为单台设备功率");
  if (!result?.scenario_snapshot || canonicalJson(scenario) !== canonicalJson(result.scenario_snapshot)) {
    throw new Error("当前场景与日内结果的场景快照不一致，请重新运行日内滚动；不能把历史设备状态用于新的设备配置");
  }
  const labels = result.labels;
  if (!Array.isArray(labels) || !Number.isInteger(index) || index < 0 || index >= labels.length) throw new Error("回放时刻无效，请重新选择日内执行时刻");
  const assets = scenario?.electrolyzers || [];
  const expected = assets.map((asset) => String(asset.id)).sort();
  if (JSON.stringify(Object.keys(powers).sort()) !== JSON.stringify(expected)) throw new Error("日内设备记录与场景设备清单不一致，请重新运行日内滚动");
  const powerById = {};
  const totals = { ALK: 0, PEM: 0 };
  for (const asset of assets) {
    const values = powers[asset.id];
    if (!Array.isArray(values) || values.length !== labels.length) throw new Error(`${asset.id}日内功率序列不完整，请重新运行日内滚动`);
    const value = strictNumber(values[index], `${asset.id}日内功率`);
    const maximum = Math.max(...(asset.breakpoints || []).map((point) => strictNumber(point.p_kw, `${asset.id}额定功率`)));
    if (!Number.isFinite(maximum) || value < 0 || value > maximum + 1e-6) throw new Error(`${asset.id}执行功率 ${value} kW 超出设备范围 [0, ${maximum}] kW，已停止响应；请检查日内结果`);
    powerById[asset.id] = value;
    totals[String(asset.kind).toUpperCase() === "PEM" ? "PEM" : "ALK"] += value;
  }
  for (const kind of ["ALK", "PEM"]) {
    const total = strictNumber(result.schedules?.[`intraday_${kind.toLowerCase()}_kw`]?.[index], `${kind}总功率`);
    if (Math.abs(total - totals[kind]) > 1e-5) throw new Error(`${kind}逐设备功率与总功率不一致，已停止响应；请重新运行日内滚动`);
  }
  return {
    electrolyzer_power_kw: powerById,
    source_case_sha256: result.case_sha256 || null,
    source_run_id: result.run_id || null,
    source: "intraday_asset_execution",
    time_index: index,
    time_label: labels[index],
  };
}
