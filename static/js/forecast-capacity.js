"use strict";

export const CAPACITY_CONTRACT_VERSION = "renewable-capacity-v1";

export function renewableCapacities(scenario) {
  const caps = { wind_kw: 0, pv_kw: 0 };
  for (const asset of scenario?.renewables || []) {
    const key = `${String(asset.kind || "").toLowerCase()}_kw`;
    if (Object.hasOwn(caps, key)) {
      if (typeof asset.rated_kw !== "number" || !Number.isFinite(asset.rated_kw) || asset.rated_kw < 0) return null;
      caps[key] += asset.rated_kw;
    }
  }
  return caps;
}

export function forecastMatchesCapacity(scenario, forecast) {
  const current = renewableCapacities(scenario), basis = forecast?.renewable_capacity_contract;
  return Boolean(current && basis?.version === CAPACITY_CONTRACT_VERSION &&
    ["wind_kw", "pv_kw"].every((key) => typeof basis[key] === "number" &&
      Number.isFinite(basis[key]) && basis[key] >= 0 &&
      Math.abs(current[key] - basis[key]) <= Math.max(1e-7, current[key] * 1e-10)));
}

export function csvCapacityBasis(header, lines) {
  const columns = ["wind_capacity_kw", "pv_capacity_kw"].map((key) => header.indexOf(key));
  if (columns.some((index) => index < 0)) throw new Error("CSV 需包含 wind_capacity_kw 和 pv_capacity_kw 两列历史装机容量");
  let baseline;
  for (const line of lines) {
    const cells = line.split(",").map((value) => value.trim());
    const values = columns.map((index) => cells[index] === "" || cells[index] == null ? NaN : Number(cells[index]));
    if (values.some((value) => !Number.isFinite(value) || value < 0 || value > 1e9)) throw new Error("CSV 历史装机容量须为有效的非负数值");
    if (baseline && values.some((value, index) => Math.abs(value - baseline[index]) > 1e-7)) throw new Error("CSV 历史窗口内装机容量发生变化 请拆分容量一致的数据窗口");
    baseline = values;
  }
  if (!baseline) throw new Error("CSV 没有历史数据");
  return { version: CAPACITY_CONTRACT_VERSION, mode: "absolute_power", wind_kw: baseline[0], pv_kw: baseline[1] };
}
