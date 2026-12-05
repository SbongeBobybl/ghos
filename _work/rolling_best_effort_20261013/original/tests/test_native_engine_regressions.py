from __future__ import annotations

import math
import unittest

from backend.native_engine import native_engine
from backend.scenario import default_scenario


class NativeEngineRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not native_engine.available():
            raise unittest.SkipTest("native C++ engine is not built")

    @classmethod
    def tearDownClass(cls) -> None:
        native_engine.close()

    def test_battery_soc_replay_conserves_energy_with_explicit_losses(self) -> None:
        scenario = default_scenario()
        result = native_engine.battery_benchmark(
            scenario,
            {
                "battery_power_kw": 600.0,
                "battery_energy_kwh": 2400.0,
                "initial_soc": 0.50,
                "roundtrip_efficiency": 0.90,
                "terminal_soc_tolerance_fraction": 0.01,
            },
        )
        battery = result["battery"]
        self.assertAlmostEqual(battery["self_discharge_pct_per_day"], 0.30, places=6)
        self.assertTrue(result["computation_audit"]["continuous_soc_energy_conservation"])
        self.assertGreaterEqual(
            battery["soc_kwh"][-1] + 1e-6,
            battery["terminal_soc_floor_kwh"],
        )

        state = 0.50 * battery["energy_rating_kwh"]
        eta = math.sqrt(battery["roundtrip_efficiency"])
        retention = (1.0 - battery["self_discharge_fraction_per_hour"]) ** scenario["time"]["step_hours"]
        for charge, discharge, reported_soc in zip(
            battery["charge_kw"], battery["discharge_kw"], battery["soc_kwh"]
        ):
            state = state * retention
            state += charge * eta * scenario["time"]["step_hours"]
            state -= discharge / eta * scenario["time"]["step_hours"]
            self.assertAlmostEqual(state, reported_soc, places=6)

    def test_single_slack_bus_load_is_included_in_ac_grid_power(self) -> None:
        scenario = {
            "name": "single-slack-regression",
            "base": {"s_base_mva": 1.0, "v_base_kv": 12.66, "slack_bus": 1},
            "time": {"periods": 1, "step_hours": 1.0, "labels": ["00:00"]},
            "buses": [
                {
                    "id": 1,
                    "p_load_kw": 123.0,
                    "q_load_kvar": 45.0,
                    "v_min_pu": 0.95,
                    "v_max_pu": 1.05,
                }
            ],
            "branches": [],
            "load_multiplier": [1.0],
            "renewables": [],
            "electrolyzers": [],
            "hydrogen": {
                "storage_bus": 1,
                "demand_kgph": [0.0],
                "storage_min_kg": 0.0,
                "storage_max_kg": 1.0,
                "storage_initial_kg": 0.0,
                "storage_terminal_min_kg": 0.0,
                "charge_max_kgph": 0.0,
                "discharge_max_kgph": 0.0,
                "charge_efficiency": 1.0,
                "discharge_efficiency": 1.0,
                "hourly_loss_fraction": 0.0,
                "compressor_charge_kwh_per_kg": 0.0,
                "compressor_discharge_kwh_per_kg": 0.0,
                "shortage_penalty_yuan_per_kg": 0.0,
                "vent_penalty_yuan_per_kg": 0.0,
            },
            "grid": {
                "buy_price_yuan_per_kwh": [1.0],
                "sell_price_yuan_per_kwh": [0.0],
                "import_limit_kw": 500.0,
                "export_limit_kw": 500.0,
                "reactive_limit_kvar": 500.0,
            },
            "model": {
                "slack_voltage_pu": 1.0,
                "planning_v_min_pu": 0.95,
                "planning_v_max_pu": 1.05,
                "validation_v_min_pu": 0.95,
                "validation_v_max_pu": 1.05,
            },
        }
        result = native_engine.evaluate_fixed(scenario, {})
        self.assertTrue(result["ac_validation"]["passed"])
        self.assertAlmostEqual(result["series"]["ac_grid_net_kw"][0], 123.0, places=6)
        self.assertAlmostEqual(result["series"]["ac_grid_reactive_kvar"][0], 45.0, places=6)
        self.assertEqual(result["series"]["ac_voltage_max_non_slack_pu"], [None])
        self.assertEqual(result["series"]["ac_voltage_min_non_slack_pu"], [None])
        self.assertIsNone(result["metrics"]["ac_voltage_max_non_slack_pu"])
        self.assertIsNone(result["ac_validation"]["max_non_slack_voltage_pu"])
        self.assertTrue(result["ac_validation"]["slack_is_fixed_reference"])

    def test_default_non_slack_voltage_series_matches_each_period_bus_map(self) -> None:
        scenario = default_scenario()
        # This fixture isolates electrical voltage-map consistency. A zero
        # electrolyzer plan cannot supply the default H2 demand while retaining
        # its terminal inventory; do not use an infeasible H2 plan for this test.
        scenario["hydrogen"]["demand_kgph"] = [0.0] * scenario["time"]["periods"]
        scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
        result = native_engine.evaluate_fixed(
            scenario,
            {
                asset["id"]: [0.0] * scenario["time"]["periods"]
                for asset in scenario["electrolyzers"]
            },
        )
        series = result["series"]
        voltage_map = result["network"]["ac_voltage_by_bus_pu"]
        slack = str(scenario["base"]["slack_bus"])
        self.assertEqual(len(series["ac_voltage_max_non_slack_pu"]), 24)
        self.assertEqual(len(series["ac_voltage_max_non_slack_bus"]), 24)
        for period, reported in enumerate(series["ac_voltage_max_non_slack_pu"]):
            expected = max(
                values[period]
                for bus, values in voltage_map.items()
                if bus != slack
            )
            self.assertAlmostEqual(reported, expected, places=12)
            reported_bus = str(series["ac_voltage_max_non_slack_bus"][period])
            self.assertNotEqual(reported_bus, slack)
            self.assertAlmostEqual(voltage_map[reported_bus][period], expected, places=12)
        reference = result["network"]["voltage_reference"]
        self.assertEqual(reference["slack_bus"], scenario["base"]["slack_bus"])
        self.assertEqual(reference["slack_voltage_pu"], scenario["model"]["slack_voltage_pu"])
        self.assertTrue(reference["is_fixed_reference"])

    def test_multiscale_exposes_non_slack_envelope_and_fixed_reference(self) -> None:
        scenario = default_scenario()
        periods = scenario["time"]["periods"]
        wind = [
            sum(
                asset["available_kw"][t]
                for asset in scenario["renewables"]
                if asset["kind"] == "wind"
            )
            for t in range(periods)
        ]
        pv = [
            sum(
                asset["available_kw"][t]
                for asset in scenario["renewables"]
                if asset["kind"] == "pv"
            )
            for t in range(periods)
        ]
        base_load = sum(bus["p_load_kw"] for bus in scenario["buses"])
        load = [base_load * multiplier for multiplier in scenario["load_multiplier"]]
        result = native_engine.multiscale(
            scenario,
            options={
                "rolling_steps": 1,
                "mpc_population_size": 24,
                "mpc_generations": 10,
                "mpc_horizon_steps": 4,
            },
            forecast={"wind_kw": wind, "pv_kw": pv, "load_kw": load},
            day_ahead_schedule={
                # A confirmed full-load plan is feasible for the default case:
                # it respects every startup limit and keeps the hydrogen/network
                # states inside their modeled bounds.  Do not weaken the native
                # feasibility gate merely to exercise the response contract.
                asset["id"]: [asset["breakpoints"][-1]["p_kw"]] * periods
                for asset in scenario["electrolyzers"]
            },
        )
        self.assertEqual(result["status"], "OK")
        schedules = result["schedules"]
        self.assertEqual(len(schedules["voltage_max_non_slack_pu"]), 1)
        self.assertIsNotNone(schedules["voltage_max_non_slack_pu"][0])
        self.assertEqual(schedules["slack_voltage_pu"], scenario["model"]["slack_voltage_pu"])
        reference = result["voltage_reference"]
        self.assertTrue(reference["is_fixed_reference"])
        self.assertEqual(reference["event_trigger_voltage_scope"], "non-slack buses only")
        self.assertEqual(result["scenario_snapshot"], scenario)
        per_asset = schedules["intraday_electrolyzer_power_kw"]
        self.assertEqual(set(per_asset), {asset["id"] for asset in scenario["electrolyzers"]})
        for asset in scenario["electrolyzers"]:
            self.assertEqual(len(per_asset[asset["id"]]), 1)
            self.assertGreaterEqual(per_asset[asset["id"]][0], 0.0)
            self.assertLessEqual(per_asset[asset["id"]][0], asset["breakpoints"][-1]["p_kw"] + 1e-6)
        for kind in ("ALK", "PEM"):
            expected = sum(per_asset[asset["id"]][0] for asset in scenario["electrolyzers"] if asset["kind"] == kind)
            self.assertAlmostEqual(expected, schedules[f"intraday_{kind.lower()}_kw"][0], places=8)
        state = {"electrolyzer_power_kw": {asset_id: values[0] for asset_id, values in per_asset.items()}}
        response = native_engine.realtime(scenario, state, 300.0, 1.0)
        self.assertEqual(response["status"], "OK")
        for action in response["actions"]:
            self.assertEqual(action["from_kw"], state["electrolyzer_power_kw"][action["device"]])
        absorbed = sum(action["delta_kw"] for action in response["actions"])
        self.assertAlmostEqual(absorbed + response["residual_kw"], 300.0, places=8)

    def test_zero_renewable_denominator_is_null_in_dispatch_and_battery_results(self) -> None:
        scenario = default_scenario()
        scenario["renewables"] = []
        # Isolate zero-denominator accounting from an intentionally unavailable
        # H2 production schedule; retaining a tank without demand is feasible.
        scenario["hydrogen"]["demand_kgph"] = [0.0] * scenario["time"]["periods"]
        scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
        fixed = native_engine.evaluate_fixed(
            scenario,
            {
                asset["id"]: [0.0] * scenario["time"]["periods"]
                for asset in scenario["electrolyzers"]
            },
        )
        self.assertEqual(fixed["model_version"], "cpp-native-nsga2-2.0.7")
        self.assertEqual(fixed["metrics"]["renewable_available_kwh"], 0.0)
        self.assertIsNone(fixed["metrics"]["renewable_utilization_pct"])
        self.assertIsNone(fixed["metrics"]["renewable_local_absorption_pct"])

        battery = native_engine.battery_benchmark(
            scenario,
            {
                "battery_power_kw": 100.0,
                "battery_energy_kwh": 400.0,
                "initial_soc": 0.50,
                "roundtrip_efficiency": 0.90,
            },
        )
        self.assertEqual(battery["model_version"], "cpp-native-nsga2-2.0.7")
        self.assertEqual(battery["metrics"]["renewable_available_kwh"], 0.0)
        self.assertIsNone(battery["metrics"]["renewable_utilization_pct"])
        self.assertIsNone(battery["metrics"]["renewable_local_absorption_pct"])

    def test_surplus_duration_uses_half_hour_time_step_in_both_dispatch_and_battery(self) -> None:
        from test_native_inventory_bounds import tiny_case
        scenario = tiny_case()
        scenario["time"]["step_hours"] = 0.5
        scenario["electrolyzers"] = []
        scenario["buses"][0]["p_load_kw"] = 1.0
        scenario["renewables"] = [{"id": "W", "kind": "wind", "bus": 1,
                                    "rated_kw": 2.0, "available_kw": [2.0, 0.0]}]
        scenario["hydrogen"].update(hourly_loss_fraction=0.0, storage_terminal_min_kg=0.0)
        fixed = native_engine.evaluate_fixed(scenario, {})
        self.assertEqual(fixed["metrics"]["native_renewable_surplus_hours"], 0.5)
        battery = native_engine.battery_benchmark(scenario, {"battery_power_kw": 1.0,
            "battery_energy_kwh": 4.0, "initial_soc": 0.5, "roundtrip_efficiency": 0.9})
        self.assertEqual(battery["metrics"]["native_renewable_surplus_hours"], 0.5)

    def test_realtime_does_not_start_below_stable_power_or_clip_invalid_input(self) -> None:
        from test_native_inventory_bounds import tiny_case
        case = tiny_case()
        result = native_engine.realtime(case, {"electrolyzer_power_kw": {"EL": 0.0}}, 0.5, 3600.0)
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["actions"][0]["to_kw"], 0.0)
        self.assertEqual(result["residual_kw"], 0.5)
        invalid = native_engine.realtime(case, {"electrolyzer_power_kw": {"EL": 0.5}}, 0.0, 1.0)
        self.assertEqual(invalid["status"], "INFEASIBLE_REALTIME_STATE")
        self.assertEqual(invalid["power_kw"], 0.5)

    def test_realtime_pem_obeys_its_configured_ramp_and_conserves_residual(self) -> None:
        from test_native_inventory_bounds import tiny_case
        case = tiny_case()
        result = native_engine.realtime(case, {"electrolyzer_power_kw": {"EL": 1.0}}, 1.0, 60.0)
        self.assertEqual(result["status"], "OK")
        action = result["actions"][0]
        self.assertAlmostEqual(action["delta_kw"], 2.0 / 60.0, places=9)
        self.assertAlmostEqual(action["delta_kw"] + result["residual_kw"], 1.0, places=9)

    def test_realtime_startup_obeys_existing_startup_power_limit(self) -> None:
        from test_native_inventory_bounds import tiny_case
        case = tiny_case()
        case["electrolyzers"][0]["startup_ramp_limit_kw"] = 1.0
        result = native_engine.realtime(case, {"electrolyzer_power_kw": {"EL": 0.0}}, 2.0, 3600.0)
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["actions"][0]["to_kw"], 1.0)
        self.assertEqual(result["residual_kw"], 1.0)


if __name__ == "__main__":
    unittest.main()
