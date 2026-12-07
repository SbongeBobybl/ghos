import { finiteNumber, formatNumber } from "./state.js";

export function networkBaselineIssues(result) {
  const rows = result?.diagnostics?.network_baseline_failed_intervals;
  return Array.isArray(rows) ? rows.filter((row) => row && typeof row === "object") : [];
}

export function dispatchDiagnostic(result) {
  if (result.status === "INFEASIBLE") {
    const issues = networkBaselineIssues(result);
    const lowestMargin = (voltage, limit) => issues
      .filter((row) => finiteNumber(row[voltage]) !== null && finiteNumber(row[limit]) !== null && row[voltage] < row[limit])
      .sort((a, b) => (a[voltage] - a[limit]) - (b[voltage] - b[limit]))[0];
    const ac = lowestMargin("ac_min_voltage_pu", "validation_v_min_pu");
    if (ac) return `未找到可行调度。停机参考潮流下，${ac.label} 的 ${ac.ac_min_voltage_bus} 号节点 AC 电压为 ${formatNumber(ac.ac_min_voltage_pu, 4)} p.u.，低于 ${formatNumber(ac.validation_v_min_pu, 4)} p.u. 下限。`;
    const linear = lowestMargin("linear_min_voltage_pu", "planning_v_min_pu");
    if (linear) return `未找到可行调度。停机参考潮流下，${linear.label} 的 ${linear.linear_min_voltage_bus} 号节点规划电压为 ${formatNumber(linear.linear_min_voltage_pu, 4)} p.u.，低于 ${formatNumber(linear.planning_v_min_pu, 4)} p.u. 下限。`;
    return "本次搜索未找到可行调度。请核对负荷、并网限额及储氢边界。";
  }
  if (result.status === "VALIDATION_FAILED") {
    return `候选调度未通过 AC 校核。全网最低电压 ${formatNumber(result.ac_validation?.min_voltage_pu, 4)} p.u.。`;
  }
  return typeof result.error === "string" ? result.error
    : result.error?.message || `计算结束，状态 ${result.status || "UNKNOWN"}。`;
}

export function slackVoltageStudy(result, scenario) {
  if (result?.status !== "INFEASIBLE" || !result.run_id) return null;
  const model = scenario?.model;
  const bus = scenario?.buses?.find((node) => node.id === scenario.base?.slack_bus);
  const current = finiteNumber(model?.slack_voltage_pu);
  const limits = [bus?.v_max_pu, model?.planning_v_max_pu, model?.validation_v_max_pu].map(finiteNumber);
  if (current === null || limits.includes(null)) return null;
  const upper = Math.min(...limits);
  const deficits = networkBaselineIssues(result).flatMap((row) => [
    [row.planning_v_min_pu, row.linear_min_voltage_pu],
    [row.validation_v_min_pu, row.ac_min_voltage_pu],
  ]);
  const largestDeficit = Math.max(0, ...deficits
    .filter(([limit, voltage]) => finiteNumber(limit) !== null && finiteNumber(voltage) !== null)
    .map(([limit, voltage]) => limit - voltage));
  if (largestDeficit <= 0 || upper <= current) return null;
  const initial = Math.min(upper, Math.ceil((current + largestDeficit - 1e-10) * 1000) / 1000);
  return { bus: bus.id, current, upper, initial };
}
