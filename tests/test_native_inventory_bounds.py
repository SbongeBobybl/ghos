"""Tiny native regressions: leakage must not bypass per-period tank bounds."""
from __future__ import annotations

import unittest

from backend.native_engine import native_engine


def tiny_case() -> dict:
    return {
        "name": "two-period-H2-inventory-bound-regression",
        "base": {"s_base_mva": 1.0, "v_base_kv": 12.66, "slack_bus": 1},
        "time": {"periods": 2, "step_hours": 1.0, "labels": ["00:00", "01:00"]},
        "buses": [{"id": 1, "p_load_kw": 0.0, "q_load_kvar": 0.0,
                   "v_min_pu": 0.95, "v_max_pu": 1.05}],
        "branches": [], "load_multiplier": [1.0, 1.0], "renewables": [],
        "electrolyzers": [{"id": "EL", "kind": "PEM", "bus": 1,
                           "breakpoints": [{"p_kw": 1.0, "h2_kgph": 1.0},
                                           {"p_kw": 2.0, "h2_kgph": 2.0}],
                           "ramp_up_kw_per_h": 2.0, "ramp_down_kw_per_h": 2.0,
                           "startup_ramp_limit_kw": 2.0, "shutdown_ramp_limit_kw": 2.0,
                           "min_up_periods": 1, "min_down_periods": 1,
                           "initial_on": 0, "initial_power_kw": 0.0,
                           "initial_state_duration_periods": 24}],
        "hydrogen": {"storage_bus": 1, "demand_kgph": [0.0, 0.0],
                     "storage_min_kg": 50.0, "storage_max_kg": 60.0,
                     "storage_initial_kg": 50.0, "storage_terminal_min_kg": 50.0,
                     "charge_max_kgph": 5.0, "discharge_max_kgph": 5.0,
                     "charge_efficiency": 1.0, "discharge_efficiency": 1.0,
                     "hourly_loss_fraction": 0.01,
                     "compressor_charge_kwh_per_kg": 0.0,
                     "compressor_discharge_kwh_per_kg": 0.0,
                     "shortage_penalty_yuan_per_kg": 120.0, "vent_penalty_yuan_per_kg": 25.0},
        "grid": {"buy_price_yuan_per_kwh": [1.0, 1.0],
                 "sell_price_yuan_per_kwh": [0.0, 0.0],
                 "import_limit_kw": 500.0, "export_limit_kw": 500.0,
                 "reactive_limit_kvar": 500.0},
        "model": {"slack_voltage_pu": 1.0,
                  "planning_v_min_pu": 0.95, "planning_v_max_pu": 1.05,
                  "validation_v_min_pu": 0.95, "validation_v_max_pu": 1.05},
    }


def hourly_case() -> dict:
    """A 24 h fixture for the confirmed-plan reuse / 15 min replay entrypoint."""
    scenario = tiny_case()
    scenario["time"].update(periods=24, labels=[f"{hour:02}:00" for hour in range(24)])
    scenario["load_multiplier"] = [1.0] * 24
    scenario["hydrogen"]["demand_kgph"] = [0.0] * 24
    scenario["grid"]["buy_price_yuan_per_kwh"] = [1.0] * 24
    scenario["grid"]["sell_price_yuan_per_kwh"] = [0.0] * 24
    return scenario


class NativeInventoryBoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not native_engine.available():
            raise unittest.SkipTest("native C++ engine is not built")

    @classmethod
    def tearDownClass(cls):
        native_engine.close()

    def test_replay_rejects_intermediate_lower_bound_before_later_recovery(self):
        result = native_engine.evaluate_fixed(tiny_case(), {"EL": [0.0, 2.0]})
        self.assertEqual(result["status"], "INFEASIBLE")
        self.assertEqual(result["replay_constraints"]["first_invalid_period"], 0)
        self.assertAlmostEqual(result["replay_constraints"]["inventory_kg"], 49.5)

    def test_legal_replenishment_conserves_loss_instead_of_clamping_inventory(self):
        result = native_engine.evaluate_fixed(tiny_case(), {"EL": [1.0, 1.0]})
        self.assertEqual(result["status"], "AC_FEASIBLE_NATIVE")
        for actual, expected in zip(result["hydrogen"]["inventory_kg"], [50.5, 50.995]):
            self.assertAlmostEqual(actual, expected, places=9)
        self.assertAlmostEqual(result["special_residuals"]["hydrogen_inventory_balance_kg"], 0.0)

    def test_replay_checks_terminal_requirement_separately_from_storage_lower_bound(self):
        scenario = tiny_case()
        scenario["hydrogen"].update(storage_min_kg=0.0, hourly_loss_fraction=0.0,
                                    demand_kgph=[1.0, 1.0])
        result = native_engine.evaluate_fixed(scenario, {"EL": [0.0, 0.0]})
        self.assertEqual(result["status"], "INFEASIBLE")
        self.assertEqual(result["replay_constraints"]["terminal_inventory_kg"], 48.0)

    def test_both_search_paths_reject_a_leaking_lower_bound_even_if_future_can_recover(self):
        scenario = tiny_case()
        scenario["grid"]["import_limit_kw"] = 0.0
        scenario["renewables"] = [{"id": "R", "kind": "wind", "bus": 1,
                                   "rated_kw": 2.0, "available_kw": [0.0, 2.0]}]
        for options in ({"mode": "quick", "minimize_curtailment": True, "beam_width": 8},
                        {"mode": "quick", "population_size": 28, "generations": 12}):
            with self.subTest(options=options):
                result = native_engine.call("optimize", scenario=scenario, options=options)
                self.assertEqual(result["status"], "INFEASIBLE")

    def test_confirmed_reuse_rejects_intermediate_leakage_before_later_recovery(self):
        result = native_engine.multiscale(
            hourly_case(),
            options={"rolling_steps": 1},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [0.0] * 24},
            day_ahead_schedule={"EL": [0.0, 2.0] * 12},
        )
        self.assertEqual(result["status"], "INFEASIBLE_DAY_AHEAD_SCHEDULE")
        self.assertEqual(result["replay_constraints"]["stage"], "confirmed_day_ahead")
        self.assertEqual(result["replay_constraints"]["first_invalid_period"], 0)
        self.assertAlmostEqual(result["replay_constraints"]["inventory_kg"], 49.5)

    def test_confirmed_reuse_checks_terminal_floor_not_only_storage_lower_bound(self):
        scenario = hourly_case()
        scenario["hydrogen"].update(storage_min_kg=0.0, hourly_loss_fraction=0.0,
                                    demand_kgph=[1.0] * 24)
        result = native_engine.multiscale(
            scenario,
            options={"rolling_steps": 1},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [0.0] * 24},
            day_ahead_schedule={"EL": [0.0] * 24},
        )
        self.assertEqual(result["status"], "INFEASIBLE_DAY_AHEAD_SCHEDULE")
        self.assertEqual(result["replay_constraints"]["terminal_inventory_kg"], 26.0)
        self.assertEqual(result["replay_constraints"]["storage_terminal_min_kg"], 50.0)

    def test_valid_confirmed_plan_uses_quarter_hour_loss_not_copied_hourly_decay(self):
        scenario = hourly_case()
        scenario["hydrogen"].update(storage_min_kg=0.0, storage_initial_kg=60.0,
                                    storage_terminal_min_kg=0.0)
        result = native_engine.multiscale(
            scenario,
            options={"rolling_steps": 1, "mpc_population_size": 24,
                     "mpc_generations": 10, "mpc_horizon_steps": 4},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [0.0] * 24},
            day_ahead_schedule={"EL": [0.0] * 24},
        )
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["schedules"]["intraday_electrolyzer_power_kw"]["EL"][0], 0.0)
        self.assertAlmostEqual(result["schedules"]["inventory_kg"][0], 60.0 * 0.99 ** 0.25,
                               places=9)

    def test_fixed_replay_allows_off_power_zero(self):
        scenario = tiny_case()
        scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
        result = native_engine.evaluate_fixed(scenario, {"EL": [0.0, 0.0]})
        self.assertEqual(result["status"], "AC_FEASIBLE_NATIVE")
        self.assertEqual(result["electrolyzers"]["EL"]["power_kw"], [0.0, 0.0])

    def test_fixed_replay_rejects_positive_power_below_stable_minimum(self):
        scenario = tiny_case()
        scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
        result = native_engine.evaluate_fixed(scenario, {"EL": [0.5, 0.5]})
        self.assertEqual(result["status"], "INFEASIBLE")
        constraints = result["replay_constraints"]
        self.assertEqual(constraints["constraint"], "electrolyzer_minimum_stable_power")
        self.assertEqual(constraints["power_kw"], 0.5)
        self.assertEqual(constraints["minimum_stable_power_kw"], 1.0)

    def test_confirmed_reuse_rejects_positive_power_below_stable_minimum(self):
        scenario = hourly_case()
        scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
        result = native_engine.multiscale(
            scenario, options={"rolling_steps": 1},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [0.0] * 24},
            day_ahead_schedule={"EL": [0.5] * 24},
        )
        self.assertEqual(result["status"], "INFEASIBLE_DAY_AHEAD_SCHEDULE")
        self.assertEqual(result["replay_constraints"]["constraint"],
                         "electrolyzer_minimum_stable_power")

    def test_fixed_and_confirmed_reject_ramp_and_minimum_up_down_violations(self):
        cases = (
            ("ramp_up", {"initial_on": 1, "initial_power_kw": 1.0,
                         "ramp_up_kw_per_h": 0.1}, 2.0),
            ("minimum_up", {"initial_on": 1, "initial_power_kw": 1.0,
                            "initial_state_duration_periods": 1, "min_up_periods": 2}, 0.0),
            ("minimum_down", {"initial_on": 0, "initial_power_kw": 0.0,
                              "initial_state_duration_periods": 1, "min_down_periods": 2}, 1.0),
        )
        for name, device_changes, power in cases:
            for confirmed in (False, True):
                with self.subTest(constraint=name, confirmed=confirmed):
                    scenario = hourly_case() if confirmed else tiny_case()
                    scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
                    scenario["electrolyzers"][0].update(device_changes)
                    periods = scenario["time"]["periods"]
                    schedule = {"EL": [power] * periods}
                    if confirmed:
                        result = native_engine.multiscale(
                            scenario, options={"rolling_steps": 1},
                            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24,
                                      "load_kw": [0.0] * 24}, day_ahead_schedule=schedule)
                        self.assertEqual(result["status"], "INFEASIBLE_DAY_AHEAD_SCHEDULE")
                    else:
                        result = native_engine.evaluate_fixed(scenario, schedule)
                        self.assertEqual(result["status"], "INFEASIBLE")
                    self.assertEqual(result["replay_constraints"]["constraint"],
                                     "electrolyzer_transition")
                    self.assertEqual(result["replay_constraints"]["first_invalid_period"], 0)


    def test_rolling_residual_excludes_forecast_filled_intervals(self):
        scenario = hourly_case()
        scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
        scenario["buses"][0]["p_load_kw"] = 20.0
        actual = {"wind_kw": [0.0] * 96, "pv_kw": [0.0] * 96, "load_kw": [25.0] + [20.0] * 95}
        mask = {key: [False] * 96 for key in actual}
        mask["load_kw"][0] = True
        result = native_engine.multiscale(
            scenario, options={"rolling_steps": 3},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [20.0] * 24},
            day_ahead_schedule={"EL": [0.0] * 24},
            actual=actual, actual_source={"mode": "device", "slot_observed": mask},
        )
        self.assertEqual(result["status"], "OK")
        first, second, third = result["rolling_windows"]
        self.assertEqual(first["load_actual_kw"][0], 25.0)
        self.assertIsNone(first["wind_actual_kw"][0])
        self.assertAlmostEqual(second["prior_forecast_error_pct"], 25.0)
        self.assertIsNone(third["prior_forecast_error_pct"])
        self.assertAlmostEqual(third["load_bias"], 0.25)
        self.assertEqual(third["observed_through"], "00:00")

    def test_native_mpc_uses_the_published_window_without_rewriting_past_slots(self):
        scenario = hourly_case()
        scenario["hydrogen"]["hourly_loss_fraction"] = 0.0
        scenario["buses"][0]["p_load_kw"] = 20.0
        zeros = [0.0] * 16
        issue = {"start_index": 1, "wind_kw": zeros, "pv_kw": zeros,
                 "load_kw": [20.0 + i for i in range(16)]}
        result = native_engine.multiscale(
            scenario, options={"rolling_steps": 3},
            forecast={"wind_kw": [0.0] * 24, "pv_kw": [0.0] * 24, "load_kw": [20.0] * 24},
            day_ahead_schedule={"EL": [0.0] * 24}, intraday_forecast_issues=[issue],
            actual={key: [value] * 96 for key, value in [("wind_kw", 0.0), ("pv_kw", 0.0), ("load_kw", 20.0)]},
            actual_source={"slot_observed": {key: [False] * 96 for key in ("wind_kw", "pv_kw", "load_kw")}},
        )
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["intraday_forecast_issues"], [issue])
        first, second, third = result["rolling_windows"]
        self.assertIsNone(first["forecast_issue_start_index"])
        self.assertEqual(first["load_forecast_kw"], [20.0] * 8)
        self.assertEqual(second["load_forecast_kw"], issue["load_kw"][:8])
        self.assertEqual(third["load_forecast_kw"], issue["load_kw"][1:9])
        self.assertEqual(result["rolling_forecast"]["load_kw"], [20.0, 20.0, 21.0])
        self.assertEqual(result["actual"]["load_kw"], [20.0, 20.0, 21.0])
        self.assertIsNone(third["load_actual_kw"][0])


if __name__ == "__main__":
    unittest.main()
