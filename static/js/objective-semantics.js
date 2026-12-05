"use strict";

// The historical pu2h key was reused for two different native/Python objectives.
// Prefer the explicit contract; never silently label an unknown engine's units.
export function voltageObjectiveSpec(result) {
  const definitions = result?.pareto?.objective_definitions || result?.objective_definitions || {};
  const declared = definitions.voltage_deviation_pu_h || definitions.voltage_deviation_pu2h;
  if (declared?.unit) return { ...declared, native: declared.basis === "linearized_network_search" };
  const native = result?.computation_audit?.engine === "native_cpp"
    || String(result?.status || "").includes("NATIVE")
    || /Native C\+\+/.test(result?.solver?.name || "");
  if (native) return { unit: "p.u.·h", definition: "Σ_b,t |V_lin − 1|Δt", includes_slack_bus: true, native: true, legacy: true };
  return { unit: "未标注单位", definition: "档案未声明电压目标定义", native: false, unknown: true };
}

export function voltageObjectiveValue(objectives) {
  return objectives?.voltage_deviation_pu_h ?? objectives?.voltage_deviation_pu2h;
}
