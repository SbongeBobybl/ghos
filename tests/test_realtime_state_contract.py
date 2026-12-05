from __future__ import annotations

from copy import deepcopy
import gc
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from backend.native_engine import NativeEngine, NativeEngineError
from backend.realtime_state import validate_multiscale_actuator_trace
from backend.scenario import default_scenario
from backend.science_contract import canonical_sha256


def trace_fixture(case):
    powers = {asset["id"]: [0.0] for asset in case["electrolyzers"]}
    return {"status": "OK", "labels": ["10:30"], "schedules": {
        "intraday_electrolyzer_power_kw": powers,
        "intraday_alk_kw": [0.0], "intraday_pem_kw": [0.0],
    }}


class NativeReplayContractTests(unittest.TestCase):
    def test_trace_rejects_quarter_hour_ramp_and_unmatured_shutdown(self):
        case=default_scenario();asset=case["electrolyzers"][-1]
        asset.update(initial_on=1,initial_power_kw=198.0,initial_state_duration_periods=24)
        result=trace_fixture(case)
        result["schedules"]["intraday_electrolyzer_power_kw"][asset["id"]]=[102.0]
        result["schedules"]["intraday_pem_kw"]=[102.0]
        with self.assertRaisesRegex(ValueError,"ramp limits"):
            validate_multiscale_actuator_trace(result,case)
        asset.update(initial_power_kw=100.0,initial_state_duration_periods=1,min_up_periods=4)
        result=trace_fixture(case)
        with self.assertRaisesRegex(ValueError,"shutdown violates inherited"):
            validate_multiscale_actuator_trace(result,case)

    def test_valid_snapshot_and_hash_are_copied_from_submitted_case(self):
        case = default_scenario()
        engine = NativeEngine()
        with patch.object(engine, "call", return_value=trace_fixture(case)):
            result = engine.multiscale(case)
        self.assertEqual(result["scenario_snapshot"], case)
        self.assertEqual(result["case_sha256"], canonical_sha256(case))
        case["name"] = "edited"
        self.assertNotEqual(result["scenario_snapshot"]["name"], "edited")

    def test_old_binary_without_per_asset_execution_is_not_silently_accepted(self):
        engine = NativeEngine()
        with patch.object(engine, "call", return_value={"status": "OK", "labels": ["00:00"], "schedules": {}}):
            with self.assertRaisesRegex(NativeEngineError, "rebuild the native engine"):
                engine.multiscale(default_scenario())

    def test_trace_bounds_and_aggregate_consistency_are_enforced(self):
        case = default_scenario()
        result = trace_fixture(case)
        first = case["electrolyzers"][0]
        result["schedules"]["intraday_electrolyzer_power_kw"][first["id"]] = [448.0]
        with self.assertRaisesRegex(ValueError, "device bounds"):
            validate_multiscale_actuator_trace(result, case)
        result = trace_fixture(case)
        result["schedules"]["intraday_alk_kw"] = [1.0]
        with self.assertRaisesRegex(ValueError, "aggregate disagrees"):
            validate_multiscale_actuator_trace(result, case)

    def test_trace_rejects_positive_power_below_stable_minimum(self):
        case = default_scenario()
        result = trace_fixture(case)
        result["schedules"]["intraday_electrolyzer_power_kw"][case["electrolyzers"][0]["id"]] = [0.5]
        with self.assertRaisesRegex(ValueError, "stable minimum"):
            validate_multiscale_actuator_trace(result, case)


class RealtimeRouteStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app({"TESTING": True, "DATABASE": str(root / "runs.sqlite3"), "DATA_DATABASE": str(root / "data.sqlite3"), "DEVICE_CONFIG": str(root / "devices.json")})
        self.client = self.app.test_client()
        self.case = default_scenario()
        self.powers = {asset["id"]: 0.0 for asset in self.case["electrolyzers"]}

    def tearDown(self):
        self.client = self.app = None
        gc.collect()
        self.temp.cleanup()

    def test_448_technology_total_still_fails_on_405_device_bound(self):
        wrong = deepcopy(self.powers)
        wrong["ALK-22"] = 448.0
        with patch("app.native_engine.realtime") as native:
            response = self.client.post("/api/realtime/respond", json={"scenario": self.case, "state": {"electrolyzer_power_kw": wrong}, "disturbance_kw": 300})
        self.assertEqual(response.status_code, 422)
        self.assertIn("[0, 405]", response.get_json()["error"]["message"])
        native.assert_not_called()

    def test_positive_subminimum_input_is_rejected_not_clipped(self):
        self.powers["ALK-22"] = 0.5
        with patch("app.native_engine.realtime") as native:
            response = self.client.post("/api/realtime/respond", json={"scenario": self.case,
                "state": {"electrolyzer_power_kw": self.powers}, "disturbance_kw": 0})
        self.assertEqual(response.status_code, 422)
        self.assertIn("最小稳定功率", response.get_json()["error"]["message"])
        native.assert_not_called()

    def test_non_ok_native_response_is_not_exposed_as_success(self):
        with patch("app.native_engine.realtime", return_value={"status": "INFEASIBLE_REALTIME_STATE"}):
            response = self.client.post("/api/realtime/respond", json={"scenario": self.case,
                "state": {"electrolyzer_power_kw": self.powers}, "disturbance_kw": 0})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()["error"]["code"], "E_REALTIME_INFEASIBLE")

    def test_valid_asset_state_is_forwarded_unchanged(self):
        self.powers.update({"ALK-22": 201.6, "ALK-30": 246.4, "PEM-24": 150.8, "PEM-33": 226.2})
        state = {"electrolyzer_power_kw": self.powers, "source": "intraday_asset_execution", "source_case_sha256": canonical_sha256(self.case)}
        with patch("app.native_engine.realtime", return_value={"status": "OK"}) as native:
            response = self.client.post("/api/realtime/respond", json={"scenario": self.case, "state": state, "disturbance_kw": 300})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(native.call_args.args[1]["electrolyzer_power_kw"], self.powers)

    def test_state_from_different_case_is_rejected_before_native(self):
        with patch("app.native_engine.realtime") as native:
            response = self.client.post("/api/realtime/respond", json={"scenario": self.case, "state": {"electrolyzer_power_kw": self.powers, "source_case_sha256": "different-case"}})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()["error"]["code"], "E_REALTIME_CASE_MISMATCH")
        native.assert_not_called()

    def test_replay_states_must_include_all_assets(self):
        with patch("app.native_engine.realtime") as native:
            response = self.client.post("/api/realtime/respond", json={"scenario": self.case, "state": {"electrolyzer_power_kw": {"ALK-22": 200}, "source": "intraday_asset_execution"}})
        self.assertEqual(response.status_code, 422)
        native.assert_not_called()


if __name__ == "__main__":
    unittest.main()
