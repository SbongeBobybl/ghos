from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.forecast_capacity import (
    ForecastCapacityError, capacity_basis, forecast_capacity_error,
    load_profile_signature, prepare_power_history,
)
from backend.lstm_forecast import ForecastDataError, _hash_payload, forecast_day_ahead, _valid_cached_pack
from backend.native_engine import NativeEngine
from backend.scenario import default_scenario, validate_scenario

ROOT = Path(__file__).resolve().parents[1]


def power_history(scenario, mode="absolute_power"):
    return {"wind_kw": [[100.0] * 24 for _ in range(60)],
            "pv_kw": [[50.0] * 24 for _ in range(60)],
            "load_kw": [[3000.0] * 24 for _ in range(60)],
            "_meta": {"source": "user_imported_history", "source_type": "imported",
                      "renewable_capacity_basis": capacity_basis(scenario, mode)}}


class CapacityHistoryTests(unittest.TestCase):
    def setUp(self):
        self.case = default_scenario()
        self.expanded = deepcopy(self.case)
        for asset in self.expanded["renewables"]:
            asset["rated_kw"] *= 2
            asset["available_kw"] = [2 * v for v in asset["available_kw"]]

    def test_absolute_history_is_bitwise_unchanged_at_same_capacity(self):
        history = power_history(self.case)
        original = deepcopy(history)
        result = prepare_power_history(self.case, history)
        for key in ("wind_kw", "pv_kw", "load_kw"):
            self.assertEqual(result[key], history[key])
        self.assertEqual(history, original)

    def test_unknown_history_basis_is_rejected_before_torch(self):
        history = power_history(self.case)
        history["_meta"].pop("renewable_capacity_basis")
        with patch("backend.lstm_forecast._torch") as torch:
            with self.assertRaises(ForecastDataError):
                forecast_day_ahead(self.case, history)
        torch.assert_not_called()

    def test_absolute_measured_power_is_never_scaled_on_expansion(self):
        history = power_history(self.case)
        with self.assertRaises(ForecastCapacityError):
            prepare_power_history(self.expanded, history)
        self.assertEqual(history["wind_kw"][0][0], 100)

    def test_power_above_declared_source_nameplate_is_rejected(self):
        history = power_history(self.case)
        history["wind_kw"][0][0] = history["_meta"]["renewable_capacity_basis"]["wind_kw"] + 1
        with self.assertRaisesRegex(ForecastCapacityError, "exceeds"):
            prepare_power_history(self.case, history)

    def test_bundled_simulation_has_explicit_physical_basis(self):
        sample = json.loads((ROOT / "static/data/simulation_history_sample.json").read_text(encoding="utf-8"))
        prepared = prepare_power_history(self.expanded, sample)
        basis = prepared["_meta"]["renewable_capacity_basis"]
        self.assertEqual(basis, capacity_basis(self.expanded, "simulation_capacity_factor"))
        for key in ("wind_kw", "pv_kw"):
            original_capacity = sample["_meta"]["renewable_capacity_basis"][key]
            for prepared_row, sample_row in zip(prepared[key], sample[key]):
                for actual, original in zip(prepared_row, sample_row):
                    self.assertAlmostEqual(actual, original / original_capacity * basis[key])
            self.assertLessEqual(max(v for row in prepared[key] for v in row), basis[key])
        self.assertEqual(prepared["load_kw"], sample["load_kw"])
        self.assertEqual(prepared["_meta"]["source_type"], "simulation")

    def test_repeated_preparation_is_idempotent(self):
        history = power_history(self.case, "simulation_capacity_factor")
        history["_meta"]["source_type"] = "simulation"
        first = prepare_power_history(self.expanded, history)
        self.assertEqual(prepare_power_history(self.expanded, first), first)

    def test_imported_history_cannot_claim_simulation_scaling(self):
        history = power_history(self.case, "simulation_capacity_factor")
        with self.assertRaises(ForecastCapacityError):
            prepare_power_history(self.expanded, history)

    def test_zero_source_capacity_cannot_invent_resource_profile(self):
        history = power_history(self.case, "simulation_capacity_factor")
        history["wind_kw"] = [[0.0] * 24 for _ in range(60)]
        history["_meta"]["source_type"] = "simulation"
        history["_meta"]["renewable_capacity_basis"]["wind_kw"] = 0
        with self.assertRaisesRegex(ForecastCapacityError, "nonzero"):
            prepare_power_history(self.expanded, history)

    def test_removing_resource_maps_simulated_generation_to_zero(self):
        history = power_history(self.case, "simulation_capacity_factor")
        history["_meta"]["source_type"] = "simulation"
        no_wind = deepcopy(self.case)
        no_wind["renewables"] = [a for a in no_wind["renewables"] if a["kind"] != "wind"]
        result = prepare_power_history(no_wind, history)
        self.assertEqual(result["wind_kw"], [[0.0] * 24 for _ in range(60)])

    def test_weather_conversion_rebuilt_from_raw_weather_not_stale_power(self):
        history = power_history(self.case, "weather_derived")
        history["_meta"].update({"source": "open_meteo_archive", "wind_pv_quality": "weather_model_derived",
            "power_conversion": {"wind_cut_in_ms": 3, "wind_rated_ms": 12, "wind_cut_out_ms": 25,
                                 "pv_temp_coeff_per_c": -0.004, "wind_speed_height_m": 100}})
        history["weather"] = {"wind_speed_ms": [[12.0] * 24 for _ in range(60)],
            "irradiance_wm2": [[500.0] * 24 for _ in range(60)],
            "temperature_c": [[25.0] * 24 for _ in range(60)]}
        result = prepare_power_history(self.expanded, history)
        basis = capacity_basis(self.expanded, "weather_derived")
        self.assertEqual(result["wind_kw"][0][0], basis["wind_kw"])
        self.assertAlmostEqual(result["pv_kw"][0][0], basis["pv_kw"] * .5 * (1 - .004 * 15))
        self.assertEqual(history["wind_kw"][0][0], 100)

    def test_missing_weather_or_curve_cannot_trigger_guessed_scaling(self):
        history = power_history(self.case, "weather_derived")
        history["_meta"].update({"source": "open_meteo_archive", "wind_pv_quality": "weather_model_derived"})
        with self.assertRaises(ForecastCapacityError):
            prepare_power_history(self.expanded, history)

    def test_estimated_load_change_requires_resync_even_at_same_renewable_capacity(self):
        history = power_history(self.case, "weather_derived")
        history["_meta"].update({"source": "open_meteo_archive", "wind_pv_quality": "weather_model_derived",
            "load_quality": "estimated_not_measured", "load_profile_sha256": load_profile_signature(self.case)})
        changed = deepcopy(self.case)
        changed["buses"][1]["p_load_kw"] += 100
        with self.assertRaises(ForecastCapacityError):
            prepare_power_history(changed, history)

    def test_cache_key_changes_with_prepared_power_and_capacity_basis(self):
        history = power_history(self.case, "simulation_capacity_factor")
        history["_meta"]["source_type"] = "simulation"
        original = prepare_power_history(self.case, history)
        expanded = prepare_power_history(self.expanded, history)
        self.assertNotEqual(_hash_payload(self.case, original), _hash_payload(self.expanded, expanded))

    def test_stale_and_legacy_forecasts_are_rejected_but_bus_only_move_is_allowed(self):
        forecast = {"renewable_capacity_contract": capacity_basis(self.case)}
        self.assertIsNone(forecast_capacity_error(forecast, self.case))
        self.assertIsNotNone(forecast_capacity_error(forecast, self.expanded))
        self.assertIsNotNone(forecast_capacity_error({}, self.case))
        moved = deepcopy(self.case)
        moved["renewables"][0]["bus"] = 7
        self.assertIsNone(forecast_capacity_error(forecast, moved))


class CapacityApiTests(unittest.TestCase):
    def setUp(self):
        from app import create_app
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app({"TESTING": True, "DATABASE": str(root / "runs.db"),
                               "DATA_DATABASE": str(root / "data.db"), "DEVICE_CONFIG": str(root / "device.json")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def test_optimize_rejects_pre_expansion_forecast_before_solver_or_cache(self):
        from test_compute_chain_boundaries import forecast_pack
        case = default_scenario()
        forecast = forecast_pack(case)
        new_asset = deepcopy(case["renewables"][0])
        new_asset.update({"id": "WT-07", "bus": 7})
        case["renewables"].append(new_asset)
        with patch("app.native_engine.optimize") as solver, patch("app.native_engine.cache_identity") as cache:
            response = self.client.post("/api/optimize", json={"scenario": case, "forecast": forecast})
        self.assertEqual(response.status_code, 422)
        solver.assert_not_called()
        cache.assert_not_called()

    def test_forecast_endpoint_rejects_missing_or_mismatched_history_basis(self):
        case = default_scenario()
        history = power_history(case)
        history["_meta"].pop("renewable_capacity_basis")
        # Run the real service validation with no actual model loading.
        with patch("app._run_lstm_forecast", side_effect=lambda s, h: forecast_day_ahead(s, h)), patch("backend.lstm_forecast._torch") as torch:
            response = self.client.post("/api/forecast/run", json={"scenario": case, "history": history})
        self.assertEqual(response.status_code, 422)
        torch.assert_not_called()


class PhysicalCurtailmentTests(unittest.TestCase):
    def test_voltage_curtailment_visits_large_asset_inventory_beyond_ten_steps(self):
        engine = NativeEngine()
        if not engine.available():
            self.skipTest("native C++ executable is unavailable")
        case = default_scenario()
        case["buses"] = [{"id": i, "p_load_kw": 5000 if i == 2 else 0, "q_load_kvar": 0,
                          "v_min_pu": .95, "v_max_pu": 1.05} for i in (1, 2, 3)]
        case["branches"] = [{"id": "L01", "from_bus": 1, "to_bus": 2, "r_ohm": .001, "x_ohm": .001, "s_max_mva": 20},
                            {"id": "L02", "from_bus": 1, "to_bus": 3, "r_ohm": .8, "x_ohm": .1, "s_max_mva": 20}]
        case["load_multiplier"] = [1.0] * 24
        case["renewables"] = [{"id": f"WT-03-{i}", "bus": 3, "kind": "wind", "rated_kw": 1000,
                               "available_kw": [500.0] * 24, "om_yuan_per_kwh": .04} for i in range(20)]
        case["electrolyzers"] = []
        case["hydrogen"].update({"storage_bus": 1, "storage_min_kg": 0, "storage_initial_kg": 0,
            "storage_terminal_min_kg": 0, "storage_max_kg": 1, "demand_kgph": [0.0] * 24,
            "charge_max_kgph": 0, "discharge_max_kgph": 0, "hourly_loss_fraction": 0})
        self.assertFalse(validate_scenario(case)["errors"])
        try:
            result = engine.evaluate_fixed(case, {})
        finally:
            engine.close()
        self.assertTrue(result["ac_validation"]["passed"])
        self.assertGreater(result["metrics"]["curtailment_kwh"], 0)
        self.assertLessEqual(result["metrics"]["ac_voltage_max_pu"], 1.05)
        self.assertLess(result["metrics"]["renewable_utilization_pct"], 100)

    def test_surplus_with_no_export_and_no_sink_has_positive_curtailment(self):
        engine = NativeEngine()
        if not engine.available():
            self.skipTest("native C++ executable is unavailable")
        case = default_scenario()
        case["buses"] = [{"id": 1, "p_load_kw": 0, "q_load_kvar": 0, "v_min_pu": .95, "v_max_pu": 1.05},
                         {"id": 2, "p_load_kw": 100, "q_load_kvar": 0, "v_min_pu": .95, "v_max_pu": 1.05}]
        case["branches"] = [{"id": "L01", "from_bus": 1, "to_bus": 2, "r_ohm": .001, "x_ohm": .001, "s_max_mva": 1}]
        case["load_multiplier"] = [1.0] * 24
        case["renewables"] = [{"id": "WT-02", "bus": 2, "kind": "wind", "rated_kw": 1000,
                               "available_kw": [900.0] * 24, "om_yuan_per_kwh": .04}]
        case["electrolyzers"] = []
        case["hydrogen"].update({"storage_bus": 1, "storage_min_kg": 0, "storage_initial_kg": 0,
            "storage_terminal_min_kg": 0, "storage_max_kg": 1, "demand_kgph": [0.0] * 24,
            "charge_max_kgph": 0, "discharge_max_kgph": 0, "hourly_loss_fraction": 0})
        case["grid"]["export_limit_kw"] = 0
        self.assertFalse(validate_scenario(case)["errors"])
        try:
            result = engine.evaluate_fixed(case, {})
        finally:
            engine.close()
        self.assertTrue(result["ac_validation"]["passed"])
        self.assertAlmostEqual(result["metrics"]["curtailment_kwh"], 800 * 24)
        self.assertLess(result["metrics"]["renewable_utilization_pct"], 100)
        self.assertEqual(result["metrics"]["grid_export_kwh"], 0)


if __name__ == "__main__":
    unittest.main()
