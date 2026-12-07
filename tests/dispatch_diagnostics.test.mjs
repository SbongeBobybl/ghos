import assert from "node:assert/strict";
import test from "node:test";
import { dispatchDiagnostic, slackVoltageStudy } from "../static/js/dispatch-diagnostics.js";

const result = {
  status: "INFEASIBLE",
  run_id: "archived-run",
  diagnostics: {
    network_baseline_failed_intervals: [
      { label: "15:00", ac_min_voltage_bus: 5, ac_min_voltage_pu: 0.956, validation_v_min_pu: 0.950 },
      { label: "17:00", ac_min_voltage_bus: 18, ac_min_voltage_pu: 0.9494, validation_v_min_pu: 0.950,
        linear_min_voltage_pu: 0.9522, planning_v_min_pu: 0.958 },
    ],
  },
};
const scenario = {
  base: { slack_bus: 1 },
  buses: [{ id: 1, v_max_pu: 1.05 }],
  model: { slack_voltage_pu: 1.04, planning_v_max_pu: 1.048, validation_v_max_pu: 1.05 },
};

test("diagnosis identifies the AC violation and gives a bounded trial value", () => {
  assert.match(dispatchDiagnostic(result), /17:00.*18 号节点.*0\.9494.*0\.9500/);
  assert.deepEqual(slackVoltageStudy(result, scenario), { bus: 1, current: 1.04, upper: 1.048, initial: 1.046 });
});

test("voltage trials respect the reference node's own limit and require recorded violations", () => {
  const cappedScenario = { ...scenario, buses: [{ id: 1, v_max_pu: 1.043 }] };
  assert.equal(slackVoltageStudy(result, cappedScenario).initial, 1.043);
  assert.equal(slackVoltageStudy(result, { ...scenario, buses: [{ id: 1, v_max_pu: 1.04 }] }), null);
  assert.equal(slackVoltageStudy({ ...result, diagnostics: null }, scenario), null);
});
