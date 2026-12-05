from __future__ import annotations

from copy import deepcopy
import gc
import io
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from backend.ac_validation import ACValidationError, validate_ac
from backend.lstm_forecast import (
    ForecastDataError,
    _bounded_prediction,
    _valid_cached_pack,
    forecast_day_ahead,
)
from backend.native_engine import NativeEngine, NativeEngineError, _ensure_finite_json
from backend.scenario import default_scenario
from backend.forecast_capacity import capacity_basis


def forecast_pack(case: dict) -> dict:
    periods = int(case["time"]["periods"])
    wind_cap = sum(
        float(asset["rated_kw"])
        for asset in case["renewables"]
        if asset["kind"] == "wind"
    )
    pv_cap = sum(
        float(asset["rated_kw"])
        for asset in case["renewables"]
        if asset["kind"] == "pv"
    )
    return {
        "method_short": "test forecast",
        "renewable_capacity_contract": capacity_basis(case),
        "wind": {"forecast": [0.4 * wind_cap] * periods},
        "pv": {"forecast": [0.3 * pv_cap] * periods},
        "load": {"forecast": [2500.0] * periods},
    }


class ForecastBoundaryTests(unittest.TestCase):
    def test_lstm_rejects_non_hourly_day_before_loading_torch(self) -> None:
        case = default_scenario()
        case["time"]["step_hours"] = 0.5
        rows = [[1.0] * 24 for _ in range(30)]
        history = {"wind_kw": rows, "pv_kw": rows, "load_kw": rows}
        with self.assertRaisesRegex(ForecastDataError, "24 x 1-hour"):
            forecast_day_ahead(case, history)

    def test_zero_installed_capacity_forces_zero_renewable_prediction(self) -> None:
        self.assertEqual(_bounded_prediction([12.0, 8.0, 20.0], 0.0, 0.0), [0.0, 0.0, 20.0])
        with self.assertRaisesRegex(ForecastDataError, "non-finite"):
            _bounded_prediction([math.nan, 0.0, 1.0], 10.0, 10.0)

    def test_history_numeric_strings_are_not_silently_coerced(self) -> None:
        case = default_scenario()
        rows = [[1.0] * 24 for _ in range(30)]
        wind = deepcopy(rows)
        wind[0][0] = "1.0"
        with self.assertRaisesRegex(ForecastDataError, "missing or invalid"):
            forecast_day_ahead(
                case,
                {"wind_kw": wind, "pv_kw": rows, "load_kw": rows},
            )

    def test_corrupt_or_nonfinite_cache_pack_is_not_accepted(self) -> None:
        series = [1.0] * 24
        item = {
            "forecast": list(series),
            "lower95": [0.5] * 24,
            "upper95": [1.5] * 24,
            "backtest_forecast": list(series),
            "backtest_actual": list(series),
        }
        pack = {
            "status": "OK",
            "model": {"cache_key": "abc"},
            "cache": {"hit": False},
            "wind": deepcopy(item),
            "pv": deepcopy(item),
            "load": deepcopy(item),
        }
        self.assertTrue(_valid_cached_pack(pack, "abc"))
        pack["wind"]["forecast"][3] = math.inf
        self.assertFalse(_valid_cached_pack(pack, "abc"))


class NativeBoundaryTests(unittest.TestCase):
    def test_nested_nonfinite_request_is_rejected_before_process_start(self) -> None:
        engine = NativeEngine()
        with patch.object(engine, "_start") as start:
            with self.assertRaisesRegex(NativeEngineError, "not finite JSON"):
                engine.optimize({}, forecast={"wind": {"forecast": [math.nan]}})
        start.assert_not_called()
        with self.assertRaisesRegex(ValueError, r"\$\.result\[1\]"):
            _ensure_finite_json({"result": [1.0, math.inf]})

    def test_overflowed_native_response_is_rejected(self) -> None:
        engine = NativeEngine()

        class FakeProcess:
            def __init__(self) -> None:
                self.stdin = io.StringIO()
                self.stdout = io.StringIO('{"status":"OK","metric":1e400}\n')
                self.stderr = io.StringIO()

            def poll(self):
                return None

            def terminate(self) -> None:
                pass

            def wait(self, timeout=None) -> int:
                return 0

            def kill(self) -> None:
                pass

        def fake_start() -> None:
            engine._process = FakeProcess()  # type: ignore[assignment]

        with patch.object(engine, "_start", side_effect=fake_start):
            with self.assertRaisesRegex(NativeEngineError, "invalid numeric output"):
                engine.call("health")


class ACInputBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.case = default_scenario()
        periods = self.case["time"]["periods"]
        self.renewable = {
            asset["id"]: [0.0] * periods for asset in self.case["renewables"]
        }
        self.electrolyzer = {
            asset["id"]: [0.0] * periods for asset in self.case["electrolyzers"]
        }

    def test_nan_and_short_schedules_are_explicit_input_errors(self) -> None:
        broken = deepcopy(self.renewable)
        broken[next(iter(broken))][0] = math.nan
        with self.assertRaisesRegex(ACValidationError, "finite and nonnegative"):
            validate_ac(self.case, broken, self.electrolyzer)

        short = deepcopy(self.electrolyzer)
        short[next(iter(short))].pop()
        with self.assertRaisesRegex(ACValidationError, "exactly 24 values"):
            validate_ac(self.case, self.renewable, short)

    def test_invalid_iteration_boundary_and_unknown_bus_are_rejected(self) -> None:
        with self.assertRaisesRegex(ACValidationError, "positive integer"):
            validate_ac(
                self.case,
                self.renewable,
                self.electrolyzer,
                max_iterations=0,
            )
        with self.assertRaisesRegex(ACValidationError, "unknown ids"):
            validate_ac(
                self.case,
                self.renewable,
                self.electrolyzer,
                additional_load_by_bus_kw={999: [0.0] * 24},
            )


class ComputeRouteBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(root / "runs.sqlite3"),
                "DATA_DATABASE": str(root / "data.sqlite3"),
                "DEVICE_CONFIG": str(root / "device.json"),
            }
        )
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.client = None
        self.app = None
        gc.collect()
        self.temp.cleanup()

    def test_optimize_rejects_non_numeric_forecast_before_native_engine(self) -> None:
        case = default_scenario()
        forecast = forecast_pack(case)
        forecast["wind"]["forecast"][0] = "100"
        with patch("app.native_engine.optimize") as optimize:
            response = self.client.post(
                "/api/optimize",
                json={"scenario": case, "forecast": forecast, "options": {"mode": "quick"}},
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()["error"]["code"], "E_FORECAST_VALUES")
        optimize.assert_not_called()

    def test_mpc_rejects_non_24x1h_grid_before_run_lookup(self) -> None:
        case = default_scenario()
        case["time"]["step_hours"] = 0.5
        case["time"]["labels"] = [
            f"{(index * 30) // 60:02d}:{(index * 30) % 60:02d}" for index in range(24)
        ]
        response = self.client.post(
            "/api/multiscale/run",
            json={"scenario": case, "forecast": forecast_pack(case)},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()["error"]["code"], "E_MPC_GRID")

    def test_realtime_rejects_nonpositive_interval_before_native_engine(self) -> None:
        with patch("app.native_engine.realtime") as realtime:
            response = self.client.post(
                "/api/realtime/respond",
                json={"scenario": default_scenario(), "response_interval_seconds": 0.0},
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()["error"]["code"], "E_REALTIME_INPUT")
        realtime.assert_not_called()


if __name__ == "__main__":
    unittest.main()
