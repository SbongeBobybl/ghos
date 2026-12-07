from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from app import create_app, _record_started, _record_finished
from backend.scenario import default_scenario
from backend.science_contract import canonical_sha256
from tests.test_compute_chain_boundaries import forecast_pack

class RollingProgressRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.db=str(root/"runs.sqlite3")
        self.app=create_app({"TESTING":True,"DATABASE":self.db,"DATA_DATABASE":str(root/"data.sqlite3"),
            "DEVICE_CONFIG":str(root/"device.json")})
        self.client=self.app.test_client();self.case=default_scenario();self.forecast=forecast_pack(self.case)
        _record_started(self.db,"rolling-ready",{"scenario":self.case,"forecast_sha256":canonical_sha256(self.forecast)})
        _record_finished(self.db,"rolling-ready",{"status":"AC_FEASIBLE_NATIVE",
            "case_sha256":canonical_sha256(self.case),"electrolyzers":{e["id"]:{"power_kw":[0]*24} for e in self.case["electrolyzers"]}})
        self.payload={"scenario":self.case,"forecast":self.forecast,"day_ahead_run_id":"rolling-ready",
            "options":{"parallel_threads":4},"progress_id":"rolling_progress_01"}
    def tearDown(self):
        self.client=None;self.app=None;self.temp.cleanup()

    def test_replay_progress_forwarding_actual_window_count_and_completion(self):
        def run(case,options,history,forecast,schedule,**kwargs):
            self.assertEqual(options["parallel_threads"],4)
            self.assertEqual(kwargs["progress_id"],"rolling_progress_01")
            callback=kwargs["progress_callback"]
            callback({"stage":"native_process_start"})
            callback({"stage":"native_seed_expand","rolling_index":12,"rolling_total":96,
                "period_index":3,"periods":8,"completed_units":84,"total_units":168,"stage_label":"seed"})
            snapshot=self.app.extensions["compute_progress_registry"].get("rolling_progress_01")
            self.assertAlmostEqual(snapshot["percent"],5+90*(12+.45*3.5/8)/96)
            self.assertEqual(snapshot["completed_units"],12)
            callback({"stage":"native_rolling_window","rolling_index":95,"rolling_total":96,
                "completed_units":96,"total_units":96})
            return {"status":"OK","labels":[str(i) for i in range(96)]}
        with patch("app.native_engine.multiscale",side_effect=run):
            response=self.client.post("/api/multiscale/run",json=self.payload)
        self.assertEqual(response.status_code,200)
        progress=self.client.get("/api/progress/rolling_progress_01").get_json()
        self.assertEqual((progress["state"],progress["percent"],progress["completed_units"]),("completed",100.0,96))

    def test_failure_keeps_real_progress_and_never_claims_completion(self):
        def run(*args,**kwargs):
            kwargs["progress_callback"]({"stage":"native_rolling_window","rolling_index":23,"rolling_total":96,
                "completed_units":24,"total_units":96})
            return {"status":"INFEASIBLE_INTRADAY_EXECUTION","replay_constraints":{
                "constraint":"joint_interval_feasibility","label":"06:00","candidate_not_executed":True}}
        with patch("app.native_engine.multiscale",side_effect=run):
            response=self.client.post("/api/multiscale/run",json=self.payload)
        self.assertEqual(response.status_code,422)
        progress=self.client.get("/api/progress/rolling_progress_01").get_json()
        self.assertEqual(progress["state"],"failed")
        self.assertLess(progress["percent"],100)
        self.assertEqual(progress["completed_units"],24)

    def test_invalid_thread_count_does_not_run_native(self):
        with patch("app.native_engine.multiscale") as run:
            for value in (-1,33,True,1.5):
                payload=deepcopy(self.payload);payload["options"]["parallel_threads"]=value
                self.assertEqual(self.client.post("/api/multiscale/run",json=payload).status_code,422)
            run.assert_not_called()

    def test_live_progress_finishes_at_its_actual_prefix_not_96(self):
        total_box=[]
        def run(case,options,history,forecast,schedule,**kwargs):
            total=options["rolling_steps"];total_box.append(total)
            self.assertEqual(options["parallel_threads"],4)
            self.assertEqual(kwargs["intraday_forecast_issues"][-1]["start_index"],total-1)
            kwargs["progress_callback"]({"stage":"native_process_start"})
            kwargs["progress_callback"]({"stage":"native_rolling_window","rolling_index":total-1,
                "rolling_total":total,"completed_units":total,"total_units":total})
            return {"status":"OK","labels":[str(i) for i in range(total)]}
        online={"timestamp":datetime.now(timezone.utc).isoformat(),"source":"weather_model",
                "wind_kw":0.0,"pv_kw":0.0}
        actual={key:[0.0]*96 for key in ("wind_kw","pv_kw","load_kw")}
        with patch("app.fetch_online_current",return_value=online), patch(
            "app.actual_series_for_day",return_value=(actual,{"measurement_slots":1})
        ), patch("app.fetch_online_intraday_weather", return_value=(
            {"wind_kw": {k: float(k) for k in range(112)}, "pv_kw": {k: 0.0 for k in range(112)}}, {"provider": "fixture"}
        )), patch("app.native_engine.multiscale",side_effect=run):
            response=self.client.post("/api/multiscale/live-step",json={**self.payload,"source":"online",
                "latitude":40.0,"longitude":116.0})
        self.assertEqual(response.status_code,200,response.get_json())
        progress=self.client.get("/api/progress/rolling_progress_01").get_json()
        self.assertEqual(progress["state"],"completed")
        self.assertEqual(progress["completed_units"],total_box[0])
        self.assertEqual(progress["total_units"],total_box[0])

    def test_live_issues_use_only_past_samples_and_are_reused_until_next_block(self):
        actual = {"wind_kw": [100.0] * 96, "pv_kw": [0.0] * 96, "load_kw": [900.0] * 96}
        observed = {channel: [True] * 96 for channel in actual}
        captured = []
        class TestClock(datetime):
            current = datetime(2026, 12, 7, 10, 15, tzinfo=timezone.utc)

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz)

        def run(*args, **kwargs):
            captured.append(deepcopy(kwargs["intraday_forecast_issues"]))
            return {"status": "OK"}

        weather = {"wind_kw": {k: 60.0 + k for k in range(112)}, "pv_kw": {k: 0.0 for k in range(112)}}
        request = {**self.payload, "source": "online", "latitude": 40.0, "longitude": 116.0}
        with patch("app.datetime", TestClock), patch("app.fetch_online_current"), patch(
            "app.actual_series_for_day", return_value=(actual, {"slot_observed": observed})
        ), patch("app.fetch_online_intraday_weather", return_value=(weather, {})) as fetch, patch(
            "app.native_engine.multiscale", side_effect=run
        ):
            for suffix, time in enumerate(((10, 15), (10, 30), (12, 0))):
                TestClock.current = datetime(2026, 12, 7, *time, tzinfo=timezone.utc)
                response = self.client.post("/api/multiscale/live-step", json={**request, "progress_id": f"issue_reuse_0{suffix}"})
                self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(captured[0], captured[1])
        first, second = captured[2]
        self.assertEqual((first["start_index"], second["start_index"]), (73, 80))
        self.assertEqual(first["observed_through"]["wind_kw"], 72)
        self.assertEqual(second["observed_through"]["load_kw"], 79)
        self.assertEqual(len(first["wind_kw"]), 16)
        self.assertNotEqual(first["wind_kw"][0], first["wind_kw"][-1])
