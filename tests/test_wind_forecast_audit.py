"""Wind conversion and forecast-quality regression tests: no network or real DB writes."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend import data_hub, lstm_forecast
from backend.forecast_capacity import capacity_basis, prepare_power_history


def hourly_weather(start: date, speed100: float, days: int = 30) -> dict:
    count = days * 24
    return {
        "latitude": 31.2, "longitude": 121.5, "elevation": 10.0,
        "timezone": "Asia/Shanghai", "utc_offset_seconds": 28800,
        "hourly_units": {
            "temperature_2m": "°C", "wind_speed_10m": "m/s",
            "wind_speed_100m": "m/s", "shortwave_radiation": "W/m²",
            "direct_radiation": "W/m²",
        },
        "hourly": {
            "time": [f"{start + timedelta(days=i // 24)}T{i % 24:02d}:00" for i in range(count)],
            "temperature_2m": [20.0] * count, "wind_speed_10m": [2.0] * count,
            "wind_speed_100m": [speed100] * count, "shortwave_radiation": [0.0] * count,
            "direct_radiation": [0.0] * count,
        },
    }


def case() -> dict:
    return {
        "renewables": [{"kind": "wind", "rated_kw": 1820}, {"kind": "pv", "rated_kw": 2340}],
        "buses": [{"p_load_kw": 3000}], "time": {"periods": 24, "step_hours": 1.0},
    }


def history() -> dict:
    return {
        "wind_kw": [[50.0 + h for h in range(24)] for _ in range(30)],
        "pv_kw": [[0.0] * 24 for _ in range(30)],
        "load_kw": [[3000.0] * 24 for _ in range(30)],
        "_meta": {"source": "user_imported_history", "latitude": 50.0, "longitude": 100.0,
                  "wind_speed_height_m_used_for_power": 100, "renewable_capacity_basis": capacity_basis(case())},
    }


def pack(hist: dict, key: str = "test-key") -> dict:
    output = {"status": "OK", "model": {"cache_key": key}, "cache": {"hit": False}, "renewable_capacity_contract": capacity_basis(case())}
    for name in ("wind", "pv", "load"):
        actual = list(hist[f"{name}_kw"][-1])
        predicted = [0.0] * 24 if name == "wind" else list(actual)
        output[name] = {
            "forecast": list(predicted), "lower95": list(predicted), "upper95": list(actual),
            "backtest_forecast": list(predicted), "backtest_actual": list(actual),
        }
    return output


class WindCurveTests(unittest.TestCase):
    def test_low_wind_and_curve_boundaries_are_not_rated_generation(self):
        cfg = data_hub.DEFAULT_CONFIG
        self.assertEqual(data_hub.wind_power_from_speed(2.95, 1820, cfg), 0)
        self.assertAlmostEqual(data_hub.wind_power_from_speed(4.8, 1820, cfg), 89.44)
        self.assertAlmostEqual(data_hub.wind_power_from_speed(8.0, 1820, cfg), 518.9300411522634)
        self.assertEqual(data_hub.wind_power_from_speed(12.0, 1820, cfg), 1820)
        self.assertEqual(data_hub.wind_power_from_speed(25.0, 1820, cfg), 0)

    def test_capacity_scaling_is_linear_and_never_exceeds_nameplate(self):
        cfg = data_hub.DEFAULT_CONFIG
        for speed in (0, 3, 4, 6, 8, 12, 20, 25, 50):
            power = data_hub.wind_power_from_speed(speed, 1820, cfg)
            self.assertGreaterEqual(power, 0)
            self.assertLessEqual(power, 1820)
            self.assertAlmostEqual(data_hub.wind_power_from_speed(speed, 910, cfg), power / 2)

    def test_resource_diagnostics_explicitly_qualify_generic_curve(self):
        diag = data_hub.wind_resource_diagnostics([2, 4.8, 12, 25], [0, 89.44, 1820, 0], 1820, {}, 100)
        self.assertEqual(diag["wind_speed_height_m"], 100)
        self.assertEqual(diag["below_cut_in_pct"], 25)
        self.assertEqual(diag["at_or_above_cut_out_hours"], 1)
        self.assertFalse(diag["power_curve"]["manufacturer_curve_verified"])
        self.assertFalse(diag["power_curve"]["density_wake_availability_losses_modelled"])

    def test_history_uses_requested_100m_si_unit_and_separates_location_cache(self):
        clock = datetime(2026, 10, 3, tzinfo=timezone.utc)
        start = date(2026, 9, 3)
        with tempfile.TemporaryDirectory() as temp, patch("backend.data_hub._utc_now", return_value=clock):
            db = Path(temp) / "weather.sqlite3"
            with patch("backend.data_hub._json_get", return_value=hourly_weather(start, 4.8)) as request:
                first = data_hub.build_online_history(case(), latitude=50, longitude=100, days=30, path=db)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[1]["wind_speed_unit"], "ms")
            self.assertIn("wind_speed_100m", request.call_args.args[1]["hourly"])
            self.assertEqual(first["_meta"]["wind_speed_height_m_used_for_power"], 100)
            self.assertAlmostEqual(first["wind_kw"][0][0], 89.44)
            with patch("backend.data_hub._json_get", return_value=hourly_weather(start, 8.0)) as request:
                second = data_hub.build_online_history(case(), latitude=11, longitude=100, days=30, path=db)
            self.assertEqual(request.call_count, 1, "new coordinates must not reuse the previous site's weather")
            self.assertAlmostEqual(second["wind_kw"][0][0], 518.9300411522634)
            with patch("backend.data_hub._json_get", side_effect=AssertionError("use weather cache")):
                first_again = data_hub.build_online_history(case(), latitude=50, longitude=100, days=30, path=db)
                low_height = data_hub.build_online_history(case(), latitude=50, longitude=100, days=30, path=db, cfg={"wind_speed_height_m": 10})
            self.assertEqual(first_again["wind_kw"], first["wind_kw"])
            self.assertEqual(low_height["wind_kw"][0][0], 0, "10m wind must remain separate from 100m wind")
            self.assertEqual(low_height["_meta"]["wind_resource"]["wind_speed_height_m"], 10)


class ForecastAuditTests(unittest.TestCase):
    def test_negative_skill_is_flagged_against_explicit_same_hour_baseline(self):
        hist = history()
        result = pack(hist)
        before = copy.deepcopy(result["wind"]["forecast"])
        lstm_forecast._attach_forecast_diagnostics(result, hist, (1820, 2340))
        diag = result["wind"]["diagnostics"]
        self.assertEqual(diag["status"], "low_backtest_skill")
        self.assertIn("negative_holdout_r2", diag["flags"])
        self.assertIn("worse_than_previous_day_persistence", diag["flags"])
        self.assertEqual(diag["persistence_baseline"]["metrics"]["rmse"], 0)
        self.assertIsNone(diag["persistence_baseline"]["rmse_skill_score"])
        self.assertEqual(result["wind"]["forecast"], before, "diagnostics never repair power by scaling it")
        self.assertEqual(result["quality_diagnostics"]["status"], "review_required")
        self.assertFalse(result["quality_diagnostics"]["uses_future_weather_forecast"])

    def test_good_single_day_is_still_not_labelled_operationally_validated(self):
        hist = history()
        result = pack(hist)
        result["wind"]["backtest_forecast"] = result["wind"]["backtest_actual"][:]
        lstm_forecast._attach_forecast_diagnostics(result, hist, (1820, 2340))
        self.assertEqual(result["wind"]["diagnostics"]["status"], "limited_single_day_validation")
        self.assertEqual(result["quality_diagnostics"]["status"], "limited_validation")
        self.assertEqual(result["wind"]["diagnostics"]["holdout_metrics"]["r2"], 1)

    def test_cached_forecast_enrichment_does_not_retrain_or_rewrite_cache(self):
        hist = history()
        key = lstm_forecast._hash_payload(case(), prepare_power_history(case(), hist))
        result = pack(hist, key)
        with tempfile.TemporaryDirectory() as temp:
            cache_file = Path(temp) / f"{key}.json"
            original = json.dumps(result)
            cache_file.write_text(original, encoding="utf-8")
            with patch("backend.lstm_forecast.CACHE", Path(temp)), patch("backend.lstm_forecast._torch", return_value=(None, None)), patch("backend.lstm_forecast._seed_all"):
                loaded = lstm_forecast.forecast_day_ahead(case(), hist)
            self.assertTrue(loaded["cache"]["hit"])
            self.assertEqual(loaded["history_provenance"]["latitude"], 50)
            self.assertEqual(loaded["history_provenance"]["wind_speed_height_m_used_for_power"], 100)
            self.assertIn("diagnostics", loaded["wind"])
            self.assertEqual(loaded["wind"]["forecast"], result["wind"]["forecast"])
            self.assertEqual(cache_file.read_text(encoding="utf-8"), original)

    def test_zero_actuals_do_not_masquerade_as_mape_evidence(self):
        metrics = lstm_forecast._metrics([0.0] * 24, [0.0] * 24)
        self.assertEqual(metrics["mape_nonzero_samples"], 0)
        self.assertIsNone(metrics["r2"])

    def test_legacy_history_recovers_weather_statistics_not_guessed_curve(self):
        hist = history()
        hist["weather"] = {"wind_speed_ms": [[4.8] * 24 for _ in range(30)]}
        result = pack(hist)
        lstm_forecast._attach_forecast_diagnostics(result, hist, (1820, 2340))
        resource = result["history_provenance"]["wind_resource"]
        self.assertAlmostEqual(resource["wind_speed_mean_ms"], 4.8)
        self.assertEqual(resource["wind_speed_height_m"], 100)
        self.assertIsNone(resource["power_curve"])

    def test_optional_bad_weather_does_not_replace_valid_power_forecast_with_error(self):
        hist = history()
        hist["weather"] = {"wind_speed_ms": [["missing"] * 24 for _ in range(30)]}
        result = pack(hist)
        lstm_forecast._attach_forecast_diagnostics(result, hist, (1820, 2340))
        self.assertNotIn("wind_resource", result["history_provenance"])
        self.assertEqual(result["wind"]["forecast"], [0.0] * 24)


if __name__ == "__main__":
    unittest.main()
