"""Real feedback must not bypass a feasible MPC plan's hydrogen constraints."""
from __future__ import annotations

from copy import deepcopy
import gc
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app import create_app, _record_started, _record_finished
from backend.native_engine import native_engine
from backend.realtime_state import intraday_failure_message
from backend.scenario import default_scenario
from backend.science_contract import canonical_sha256
from test_native_inventory_bounds import tiny_case


def feedback_case():
    case = tiny_case()
    case["time"].update(periods=24, labels=[f"{hour:02d}:00" for hour in range(24)])
    case["load_multiplier"] = [1.0] * 24
    case["buses"][0]["p_load_kw"] = 10.0
    case["grid"]["buy_price_yuan_per_kwh"] = [1.0] * 24
    case["grid"]["sell_price_yuan_per_kwh"] = [0.0] * 24
    case["hydrogen"]["demand_kgph"] = [0.0] * 24
    case["electrolyzers"][0]["breakpoints"][0]["h2_kgph"] = 0.01
    # This counterexample explicitly configures a fast actuator. The allocator
    # must not invent a full-span PEM ramp when the configured rate is slow.
    case["electrolyzers"][0].update(ramp_up_kw_per_h=120.0, ramp_down_kw_per_h=120.0)
    return case


def run_feedback(case, count=1, actual_load=20.0):
    return native_engine.multiscale(
        case, {"rolling_steps": count, "mpc_population_size": 24, "mpc_generations": 10, "mpc_horizon_steps": 4},
        forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [10.0] * 24},
        day_ahead_schedule={"EL": [2.0] * 24},
        actual={"wind_kw": [0.0] * 96, "pv_kw": [0.0] * 96, "load_kw": [actual_load] * 96},
    )


def voltage_case():
    case = feedback_case()
    case["base"]["v_base_kv"] = 1.0
    case["buses"][0].update(p_load_kw=0.0, q_load_kvar=0.0)
    case["buses"].append({"id": 2, "p_load_kw": 10.0, "q_load_kvar": 10.0,
                          "v_min_pu": 0.9777, "v_max_pu": 1.05})
    case["branches"] = [{"id": "L", "from_bus": 1, "to_bus": 2, "r_ohm": 1.0,
                         "x_ohm": 1.0, "s_max_mva": 0.1}]
    case["electrolyzers"][0]["bus"] = 2
    case["hydrogen"].update(storage_initial_kg=55.0, storage_terminal_min_kg=55.0,
                            hourly_loss_fraction=0.0)
    case["model"].update(planning_v_min_pu=0.9777, validation_v_min_pu=0.9777)
    case["renewables"] = [{"id": "W", "bus": 1, "kind": "wind", "rated_kw": 2.0,
                           "available_kw": [0.0] * 24}]
    return case


class IntradayFeedbackNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not native_engine.available():
            raise unittest.SkipTest("native engine unavailable")

    @classmethod
    def tearDownClass(cls):
        native_engine.close()

    def test_feedback_is_filtered_before_it_can_drain_a_legal_plan_below_storage_minimum(self):
        result = run_feedback(feedback_case())
        self.assertEqual(result["status"], "OK")
        power = result["schedules"]["intraday_electrolyzer_power_kw"]["EL"][0]
        production = 0.01 + (power - 1.0) * 1.99
        self.assertAlmostEqual(result["schedules"]["inventory_kg"][0], 50.0 * 0.99 ** 0.25 + production * 0.25, places=9)
        self.assertGreaterEqual(result["schedules"]["inventory_kg"][0], 50.0)
        self.assertTrue(result["rolling_windows"][0]["realtime_safety_filtered"])

    def test_legal_buffer_preserves_actual_leakage_and_partial_day_has_no_terminal_gate(self):
        case = feedback_case()
        case["hydrogen"].update(storage_initial_kg=55.0, storage_terminal_min_kg=55.0)
        result = run_feedback(case)
        self.assertEqual(result["status"], "OK")
        actual = result["schedules"]["inventory_kg"][0]
        power = result["schedules"]["intraday_electrolyzer_power_kw"]["EL"][0]
        production = 0.0 if power == 0.0 else 0.01 + (power - 1.0) * 1.99
        self.assertAlmostEqual(actual, 55.0 * 0.99 ** 0.25 + production * 0.25, places=9)
        self.assertLess(actual, 55.0)  # partial replay may be below full-day terminal target

    def test_full_day_reachable_terminal_inventory_is_protected_not_just_checked_at_the_end(self):
        case = feedback_case()
        case["hydrogen"].update(storage_min_kg=0.0, storage_initial_kg=100.0,
                                storage_max_kg=200.0, storage_terminal_min_kg=100.0,
                                hourly_loss_fraction=0.0, demand_kgph=[1.0] * 24)
        partial = run_feedback(case, count=1)
        self.assertEqual(partial["status"], "OK")
        result = run_feedback(case, count=96)
        self.assertEqual(result["status"], "OK")
        self.assertGreaterEqual(result["schedules"]["inventory_kg"][-1], 100.0 - 1e-6)
        self.assertEqual(len(result["labels"]), 96)
        for inventory, window in zip(result["schedules"]["inventory_kg"], result["rolling_windows"]):
            self.assertGreaterEqual(inventory, window["terminal_reachability_reserve_kg"] - 1e-6)

    def test_post_feedback_checks_inherited_minimum_down_duration(self):
        case = feedback_case()
        case["hydrogen"].update(storage_initial_kg=55.0, hourly_loss_fraction=0.0,
                                storage_terminal_min_kg=55.0)
        case["electrolyzers"][0].update(initial_on=0, initial_power_kw=0.0,
                                        initial_state_duration_periods=1, min_down_periods=2)
        result = native_engine.multiscale(
            case, {"rolling_steps": 1, "mpc_population_size": 24, "mpc_generations": 10,
                   "mpc_horizon_steps": 4},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [10.0] * 24},
            day_ahead_schedule={"EL": [0.0] * 24},
            actual={"wind_kw": [0.0] * 96, "pv_kw": [0.0] * 96, "load_kw": [0.0] * 96},
        )
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["schedules"]["intraday_electrolyzer_power_kw"]["EL"], [0.0])
        self.assertTrue(result["rolling_windows"][0]["realtime_safety_filtered"])
        self.assertGreater(abs(result["schedules"]["realtime_residual_kw"][0]), 0.0)

    def test_unavoidable_actual_grid_import_excess_is_executed_best_effort_and_reported(self):
        case = feedback_case()
        case["hydrogen"].update(storage_initial_kg=55.0, storage_terminal_min_kg=55.0)
        case["grid"]["import_limit_kw"] = 15.0
        # Confirmed forecast load10 + full EL2 is legal. Actual load20 alone already
        # exceeds the import limit, so no admissible electrolyzer action can meet it.
        # Engine 2.0.8: the day is not aborted; the least-violating legal action runs
        # and the interval is listed as a limit violation, never as feasible.
        result = run_feedback(case, count=1, actual_load=20.0)
        self.assertEqual(result["status"], "OK")
        self.assertIs(result["limits_respected"], False)
        self.assertEqual(len(result["limit_violations"]), 1)
        details = result["limit_violations"][0]
        self.assertEqual(details["constraint"], "linear_network")
        self.assertEqual(details["stage"], "intraday_post_feedback")
        self.assertEqual(details["model_basis"], "linearized_network")
        self.assertIs(details["independent_ac_validation"], False)
        self.assertIs(details["passed"], False)
        self.assertIs(details["executed_best_effort"], True)
        self.assertIs(details["candidate_not_executed"], False)
        self.assertEqual(details["violations"], ["grid_import_limit"])
        self.assertEqual(details["grid_import_limit_kw"], 15.0)
        self.assertEqual(details["first_invalid_period"], 0)
        # Least-violating means no admissible action imports less than the one executed.
        self.assertGreater(details["grid_net_kw"], 15.0)
        self.assertLessEqual(details["grid_net_kw"], 21.0)
        self.assertGreater(details["network_limit_excess"], 0.0)
        window = result["rolling_windows"][0]
        self.assertEqual(window["execution_method"], "BEST_EFFORT_LIMIT_SUPPORT")
        self.assertIs(window["final_execution_feasible"], False)
        self.assertIs(window["seconds_response_accepted"], False)
        executed = result["schedules"]["intraday_electrolyzer_power_kw"]["EL"][0]
        self.assertEqual(details["candidate_power_kw"]["EL"], executed)

    def test_nonzero_actual_load_cannot_disappear_from_zero_base_load_network(self):
        case = feedback_case()
        case["buses"][0]["p_load_kw"] = 0.0
        case["hydrogen"].update(storage_initial_kg=55.0, storage_terminal_min_kg=55.0)
        result = run_feedback(case, count=1, actual_load=20.0)
        self.assertEqual(result["status"], "INFEASIBLE_INTRADAY_EXECUTION")
        details = result["replay_constraints"]
        self.assertEqual(details["violations"], ["actual_load_distribution_undefined"])
        self.assertEqual(details["actual_load_kw"], 20.0)
        self.assertNotIn("schedules", result)

    def test_safe_feedback_checks_local_voltage_not_just_aggregate_grid_power(self):
        case = voltage_case()
        result = native_engine.multiscale(case,
            {"rolling_steps": 1, "mpc_population_size": 24, "mpc_generations": 10,
             "mpc_horizon_steps": 4},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [10.0] * 24},
            day_ahead_schedule={"EL": [2.0] * 24},
            actual={"wind_kw": [2.0] * 96, "pv_kw": [0.0] * 96, "load_kw": [10.5] * 96})
        self.assertEqual(result["status"], "OK", result)
        self.assertTrue(result["rolling_windows"][0]["realtime_safety_filtered"])
        self.assertGreaterEqual(result["schedules"]["voltage_min_pu"][0], 0.9777 - 2e-4)
        self.assertGreater(result["schedules"]["realtime_residual_kw"][0], 0.0)

    def test_unavoidable_actual_voltage_violation_continues_with_reported_best_effort(self):
        result = run_feedback(voltage_case(), actual_load=20.0)
        self.assertEqual(result["status"], "OK")
        self.assertIs(result["limits_respected"], False)
        details = result["limit_violations"][0]
        self.assertIs(details["executed_best_effort"], True)
        self.assertIn("voltage_lower_limit", details["violations"])
        self.assertLess(details["minimum_voltage_pu"], details["planning_v_min_pu"] - 2e-4)
        self.assertLess(details["grid_net_kw"], details["grid_import_limit_kw"])
        self.assertIs(details["independent_ac_validation"], False)
        # The reported schedule carries the real, out-of-limit voltage; nothing is clamped.
        self.assertAlmostEqual(result["schedules"]["voltage_min_pu"][0], details["minimum_voltage_pu"], places=9)
        self.assertIs(result["rolling_windows"][0]["final_execution_feasible"], False)

    def test_limits_that_can_be_met_are_still_met_and_nothing_is_flagged(self):
        # Same network as above with a load the electrolyzer can compensate for:
        # the feasible action must still be chosen, with no best-effort flag.
        case = voltage_case()
        result = native_engine.multiscale(case,
            {"rolling_steps": 1, "mpc_population_size": 24, "mpc_generations": 10,
             "mpc_horizon_steps": 4},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [10.0] * 24},
            day_ahead_schedule={"EL": [2.0] * 24},
            actual={"wind_kw": [2.0] * 96, "pv_kw": [0.0] * 96, "load_kw": [10.5] * 96})
        self.assertEqual(result["status"], "OK", result)
        self.assertIs(result["limits_respected"], True)
        self.assertEqual(result["limit_violations"], [])
        self.assertIs(result["rolling_windows"][0]["final_execution_feasible"], True)

    def test_default_full_day_passes_all_96_post_feedback_network_gates(self):
        case = default_scenario()
        periods = case["time"]["periods"]
        forecast = {kind + "_kw": [sum(r["available_kw"][t] for r in case["renewables"]
            if r["kind"] == kind) for t in range(periods)] for kind in ["wind", "pv"]}
        forecast["load_kw"] = [sum(b["p_load_kw"] for b in case["buses"]) * m
                               for m in case["load_multiplier"]]
        result = native_engine.multiscale(case,
            {"rolling_steps": 96, "mpc_population_size": 24, "mpc_generations": 10,
             "mpc_horizon_steps": 4}, forecast=forecast,
            day_ahead_schedule={a["id"]: [a["breakpoints"][-1]["p_kw"]] * periods
                                for a in case["electrolyzers"]},
            actual={key: [x for x in values for _ in range(4)] for key, values in forecast.items()})
        self.assertEqual(result["status"], "OK")
        self.assertEqual(len(result["labels"]), 96)
        self.assertEqual(result["performance"]["fixed_roll_feasible"], 96)
        self.assertEqual(result["performance"]["fallback_calls"], 0)


class IntradayDiagnosticRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.db = root / "runs.sqlite3"
        self.app = create_app({"TESTING": True, "DATABASE": str(self.db), "DATA_DATABASE": str(root / "data.sqlite3"), "DEVICE_CONFIG": str(root / "devices.json")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.client = self.app = None
        gc.collect()
        self.temp.cleanup()

    def test_infeasible_native_result_returns_422_and_archive_does_not_claim_success(self):
        case = default_scenario()
        forecast = {kind: {"forecast": [100.0 if kind != "load" else 2500.0] * 24} for kind in ["wind", "pv", "load"]}
        from backend.forecast_capacity import capacity_basis
        forecast["renewable_capacity_contract"] = capacity_basis(case)
        _record_started(self.db, "confirmed-fixture", {"scenario": case, "forecast_sha256": canonical_sha256(forecast)})
        _record_finished(self.db, "confirmed-fixture", {"status": "AC_FEASIBLE_NATIVE", "case_sha256": canonical_sha256(case), "electrolyzers": {asset["id"]: {"power_kw": [asset["breakpoints"][-1]["p_kw"]] * 24} for asset in case["electrolyzers"]}})
        failure = {"status": "INFEASIBLE_INTRADAY_EXECUTION", "replay_constraints": {"stage": "intraday_post_feedback", "first_invalid_period": 0, "label": "00:00", "inventory_kg": 49.877, "storage_min_kg": 50.0, "storage_max_kg": 60.0}}
        with patch("app.native_engine.multiscale", return_value=deepcopy(failure)):
            response = self.client.post("/api/multiscale/run", json={"scenario": case, "forecast": forecast, "day_ahead_run_id": "confirmed-fixture"})
        self.assertEqual(response.status_code, 422)
        payload = response.get_json()
        self.assertEqual(payload["error"]["code"], "E_INTRADAY_INFEASIBLE")
        self.assertIn("49.877 kg", payload["error"]["message"])
        self.assertIn("滚动已中止", payload["error"]["message"])
        run_id = payload["error"]["details"]["run_id"]
        with sqlite3.connect(self.db) as conn:
            status, error = conn.execute("SELECT status,error_text FROM runs WHERE id=?", (run_id,)).fetchone()
        self.assertEqual(status, "INFEASIBLE_INTRADAY_EXECUTION")
        self.assertIn("E_INTRADAY_INFEASIBLE", error)

    def test_incomplete_diagnostics_still_render_a_safe_explanation(self):
        message = intraday_failure_message({"status": "INFEASIBLE", "replay_constraints": {"inventory_kg": 49.0}})
        self.assertIn("未提供", message)
        self.assertIn("已中止", message)

    def test_actuator_operating_diagnostic_does_not_masquerade_as_inventory_failure(self):
        message = intraday_failure_message({"status": "INFEASIBLE_DAY_AHEAD_SCHEDULE", "replay_constraints": {"constraint": "electrolyzer_minimum_stable_power", "device": "EL", "label": "00:00", "power_kw": 0.5, "minimum_stable_power_kw": 1.0}})
        self.assertIn("设备 EL", message)
        self.assertIn("0.5 kW", message)
        self.assertIn("最小稳定功率 1 kW", message)
        self.assertNotIn("储氢库存", message)

    def test_linear_network_diagnostic_names_limit_without_claiming_ac_certificate(self):
        message = intraday_failure_message({"status": "INFEASIBLE_INTRADAY_EXECUTION",
            "replay_constraints": {"constraint": "linear_network", "label": "00:00",
                "violations": ["grid_import_limit"], "grid_net_kw": 21.0,
                "grid_import_limit_kw": 15.0, "grid_export_limit_kw": 500.0}})
        self.assertIn("购电上限", message)
        self.assertIn("21 kW", message)
        self.assertIn("非独立 AC 认证", message)
        self.assertIn("滚动已中止", message)
        self.assertNotIn("储氢库存", message)

    def test_undefined_actual_load_allocation_has_a_specific_diagnostic(self):
        message = intraday_failure_message({"status": "INFEASIBLE_INTRADAY_EXECUTION",
            "replay_constraints": {"constraint": "linear_network", "label": "00:00",
                "violations": ["actual_load_distribution_undefined"], "actual_load_kw": 20.0}})
        self.assertIn("实际总负荷为 20 kW", message)
        self.assertIn("基础节点负荷全为 0", message)
        self.assertIn("配置节点负荷", message)

    def test_voltage_diagnostic_reports_the_actual_voltage_and_configured_limit(self):
        message = intraday_failure_message({"status": "INFEASIBLE_INTRADAY_EXECUTION",
            "replay_constraints": {"constraint": "linear_network", "label": "16:30",
                "violations": ["voltage_lower_limit"], "minimum_voltage_pu": 0.942,
                "planning_v_min_pu": 0.95, "grid_net_kw": 3497.14,
                "grid_import_limit_kw": 8000.0, "grid_export_limit_kw": 2000.0}})
        self.assertIn("最低节点电压 0.942 p.u.", message)
        self.assertIn("下限 0.95 p.u.", message)
        self.assertIn("非独立 AC 认证", message)

    def test_adopted_candidate_retains_forecast_identity_so_rolling_accepts_it(self):
        case = default_scenario()
        forecast = {kind: {"forecast": [100.0 if kind != "load" else 2500.0] * 24}
                    for kind in ["wind", "pv", "load"]}
        from backend.forecast_capacity import capacity_basis
        forecast["renewable_capacity_contract"] = capacity_basis(case)
        schedule = {a["id"]: [a["breakpoints"][-1]["p_kw"]] * 24 for a in case["electrolyzers"]}
        fixed = {"status": "AC_FEASIBLE_NATIVE", "ac_validation": {"passed": True},
                 "electrolyzers": {key: {"power_kw": values} for key, values in schedule.items()}}
        with patch("app.native_engine.evaluate_fixed", return_value=deepcopy(fixed)):
            adopted = self.client.post("/api/optimize/pareto-select", json={"scenario": case,
                "forecast": forecast, "pareto_point": {"id": "G3", "schedule_kw": schedule}})
        self.assertEqual(adopted.status_code, 200)
        run = adopted.get_json()
        self.assertEqual(run["forecast_sha256"], canonical_sha256(forecast))
        self.assertEqual(run["workflow_stage"], "day_ahead")
        with patch("app.native_engine.multiscale", return_value={"status": "OK"}) as native:
            response = self.client.post("/api/multiscale/run", json={"scenario": case,
                "forecast": forecast, "day_ahead_run_id": run["run_id"]})
        self.assertEqual(response.status_code, 200, response.get_json())
        native.assert_called_once()

    def test_linear_network_failure_is_422_and_archived_as_infeasible(self):
        case = default_scenario()
        forecast = {kind: {"forecast": [100.0 if kind != "load" else 2500.0] * 24}
                    for kind in ["wind", "pv", "load"]}
        from backend.forecast_capacity import capacity_basis
        forecast["renewable_capacity_contract"] = capacity_basis(case)
        _record_started(self.db, "confirmed-network-fixture", {"scenario": case,
            "forecast_sha256": canonical_sha256(forecast)})
        _record_finished(self.db, "confirmed-network-fixture", {"status": "AC_FEASIBLE_NATIVE",
            "case_sha256": canonical_sha256(case), "electrolyzers": {a["id"]:
            {"power_kw": [a["breakpoints"][-1]["p_kw"]] * 24} for a in case["electrolyzers"]}})
        failure = {"status": "INFEASIBLE_INTRADAY_EXECUTION", "replay_constraints": {
            "constraint": "linear_network", "stage": "intraday_post_feedback", "label": "00:00",
            "violations": ["grid_import_limit"], "grid_net_kw": 21.0,
            "grid_import_limit_kw": 15.0, "grid_export_limit_kw": 500.0}}
        with patch("app.native_engine.multiscale", return_value=deepcopy(failure)):
            response = self.client.post("/api/multiscale/run", json={"scenario": case,
                "forecast": forecast, "day_ahead_run_id": "confirmed-network-fixture"})
        self.assertEqual(response.status_code, 422)
        payload = response.get_json()
        self.assertEqual(payload["error"]["code"], "E_INTRADAY_INFEASIBLE")
        self.assertIn("购电上限", payload["error"]["message"])
        run_id = payload["error"]["details"]["run_id"]
        with sqlite3.connect(self.db) as conn:
            status = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]
        self.assertEqual(status, "INFEASIBLE_INTRADAY_EXECUTION")


if __name__ == "__main__":
    unittest.main()
