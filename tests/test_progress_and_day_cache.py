from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import gc
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from app import create_app
from backend.native_engine import NativeEngineError
from backend.progress import (
    ProgressConflictError,
    ProgressIdError,
    ProgressRegistry,
    validate_progress_id,
)
from backend.scenario import default_scenario
from tests.test_compute_chain_boundaries import forecast_pack
from tests.test_experiment_cache import successful_native_result


ENGINE_IDENTITY = {
    "available": True,
    "reported_engine_version": "cpp-native-nsga2-2.0.0",
    "binary_sha256": "b" * 64,
    "binary_size_bytes": 1234,
    "binary_mtime_ns": 5678,
}


class ProgressRegistryTests(unittest.TestCase):
    def test_id_validation_conflict_terminal_reuse_and_monotonic_units(self) -> None:
        registry = ProgressRegistry(max_entries=2, ttl_seconds=60)
        with self.assertRaises(ProgressIdError):
            validate_progress_id("short")
        with self.assertRaises(ProgressIdError):
            validate_progress_id("bad id value")
        progress_id = "progress_A123"
        registry.start(progress_id, "optimize", total_units=70)
        with self.assertRaises(ProgressConflictError):
            registry.start(progress_id, "optimize")
        registry.update(progress_id, percent=60, completed_units=40, total_units=70)
        snapshot = registry.update(
            progress_id, percent=20, completed_units=0, total_units=1
        )
        self.assertEqual(snapshot["percent"], 60.0)
        self.assertEqual(snapshot["completed_units"], 40)
        self.assertEqual(snapshot["total_units"], 70)
        failed = registry.fail(progress_id, {"code": "E_TEST"})
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["percent"], 60.0)
        self.assertIn("finished_at", failed)
        reused = registry.start(progress_id, "optimize")
        self.assertEqual(reused["state"], "queued")
        completed = registry.complete(progress_id)
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(completed["percent"], 100.0)

    def test_ttl_and_capacity_with_only_active_entries(self) -> None:
        registry = ProgressRegistry(max_entries=1, ttl_seconds=0.01)
        registry.start("progress_A1", "optimize")
        with self.assertRaises(ProgressConflictError):
            registry.start("progress_B2", "optimize")
        registry.complete("progress_A1")
        time.sleep(0.02)
        self.assertIsNone(registry.get("progress_A1"))
        self.assertEqual(registry.start("progress_B2", "optimize")["state"], "queued")


class ProgressAndDayAheadRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.database = root / "runs.sqlite3"
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(self.database),
                "DATA_DATABASE": str(root / "data.sqlite3"),
                "DEVICE_CONFIG": str(root / "device.json"),
                "PROGRESS_MAX_ENTRIES": 8,
                "PROGRESS_TTL_SECONDS": 60,
            }
        )
        self.client = self.app.test_client()
        self.case = default_scenario()
        self.forecast = forecast_pack(self.case)

    def tearDown(self) -> None:
        self.client = None
        self.app = None
        gc.collect()
        self.temp.cleanup()

    def _post(self, **extra):
        payload = {
            "scenario": self.case,
            "forecast": self.forecast,
            "options": {"mode": "quick"},
            **extra,
        }
        return self.client.post("/api/optimize", json=payload)

    def _count(self, table: str) -> int:
        with closing(sqlite3.connect(self.database)) as connection:
            return int(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    def test_progress_get_boundaries_and_old_post_compatibility(self) -> None:
        unknown = self.client.get("/api/progress/progress_Z9")
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(unknown.headers["Cache-Control"], "no-store")
        invalid = self.client.get("/api/progress/bad")
        self.assertEqual(invalid.status_code, 422)
        old_post = self.client.post(
            "/api/experiments/compare",
            json={
                "scenario": self.case,
                "execution_mode": "engineering_only",
                "schemes": ["HYBRID"],
            },
        )
        self.assertEqual(old_post.status_code, 200)
        self.assertEqual(old_post.get_json()["overall_status"], "COMPLETED")

    def test_progress_can_be_polled_while_sync_native_request_runs(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        response_box = {}

        def slow_success(scenario, options, forecast, **kwargs):
            callback = kwargs["progress_callback"]
            callback({
                "event": "progress",
                "stage": "native_seed",
                "stage_label": "seed",
                "completed_units": 12,
                "total_units": 24,
            })
            entered.set()
            release.wait(5)
            return successful_native_result(scenario)

        def post_request():
            with self.app.test_client() as client:
                response_box["response"] = client.post(
                    "/api/optimize",
                    json={
                        "scenario": self.case,
                        "forecast": self.forecast,
                        "options": {"mode": "quick"},
                        "progress_id": "progress_poll_01",
                    },
                )

        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", side_effect=slow_success
        ):
            worker = threading.Thread(target=post_request)
            worker.start()
            self.assertTrue(entered.wait(3))
            with self.app.test_client() as polling_client:
                snapshot_response = polling_client.get(
                    "/api/progress/progress_poll_01"
                )
            self.assertEqual(snapshot_response.status_code, 200)
            snapshot = snapshot_response.get_json()
            self.assertEqual(snapshot["state"], "running")
            self.assertEqual(snapshot["stage"], "native_seed")
            self.assertGreater(snapshot["percent"], 5)
            self.assertEqual(snapshot["completed_units"], 12)
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(response_box["response"].status_code, 200)
        final = self.client.get("/api/progress/progress_poll_01").get_json()
        self.assertEqual(final["state"], "completed")
        self.assertEqual(final["percent"], 100.0)

    def test_native_failure_enters_failed_terminal_state(self) -> None:
        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", side_effect=NativeEngineError("boom")
        ):
            response = self._post(progress_id="progress_fail_01")
        self.assertEqual(response.status_code, 422)
        snapshot = self.client.get("/api/progress/progress_fail_01").get_json()
        self.assertEqual(snapshot["state"], "failed")
        self.assertIn("finished_at", snapshot)

    def test_thread_option_forwarded_and_seed_expansion_progress_is_truthful(self) -> None:
        def success(scenario, options, forecast, **kwargs):
            self.assertEqual(options["parallel_threads"], 4)
            self.assertEqual(options["time_limit_s"], 180.0)
            kwargs["progress_callback"]({
                "event": "progress", "stage": "native_seed_expand",
                "period_index": 6, "periods": 24, "completed_units": 84, "total_units": 168,
                "stage_label": "state expansion",
            })
            snapshot = self.app.extensions["compute_progress_registry"].get("progress_thread_01")
            self.assertAlmostEqual(snapshot["percent"], 8.0 + 37.0 * 6.5 / 24)
            self.assertEqual(snapshot["stage_completed_units"], 84)
            return successful_native_result(scenario)
        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", side_effect=success
        ):
            response = self._post(options={"mode": "quick", "parallel_threads": 4, "time_limit_s": 180},
                                  progress_id="progress_thread_01")
        self.assertEqual(response.status_code, 200)

    def test_native_deadline_does_not_complete_progress_or_cache_an_incomplete_plan(self) -> None:
        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", return_value={
                "status": "TIME_LIMIT_NO_COMPLETED_PLAN", "infeasibility_proven": False,
                "time_limit_s": 1,
            }
        ) as optimize:
            response = self._post(progress_id="progress_deadline_01")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(optimize.call_count, 1)
        snapshot = self.client.get("/api/progress/progress_deadline_01").get_json()
        self.assertEqual(snapshot["state"], "failed")
        self.assertEqual(snapshot["error"]["code"], "E_NATIVE_TIME_LIMIT")
        self.assertEqual(self._count("day_ahead_result_cache"), 0)

    def test_invalid_thread_count_is_rejected_before_solver_runs(self) -> None:
        with patch("app.native_engine.optimize") as optimize:
            for value in (-1, 33, 1.5, True):
                self.assertEqual(self._post(options={"parallel_threads": value}).status_code, 422)
            optimize.assert_not_called()

    def test_exact_cache_hits_and_forecast_options_or_binary_changes_miss(self) -> None:
        def success(scenario, options, forecast):
            return successful_native_result(scenario)

        changed_identity = {**ENGINE_IDENTITY, "binary_sha256": "c" * 64}
        with patch(
            "app.native_engine.cache_identity",
            side_effect=[ENGINE_IDENTITY, ENGINE_IDENTITY, ENGINE_IDENTITY, ENGINE_IDENTITY, changed_identity],
        ), patch("app.native_engine.optimize", side_effect=success) as optimize:
            first = self._post()
            second = self._post()
            changed_forecast = deepcopy(self.forecast)
            changed_forecast["load"]["forecast"][0] += 1.0
            third = self.client.post(
                "/api/optimize",
                json={"scenario": self.case, "forecast": changed_forecast, "options": {"mode": "quick"}},
            )
            fourth = self.client.post(
                "/api/optimize",
                json={"scenario": self.case, "forecast": self.forecast, "options": {"mode": "quick", "population_size": 40}},
            )
            fifth = self._post()
        self.assertEqual([first.status_code, second.status_code, third.status_code, fourth.status_code, fifth.status_code], [200] * 5)
        self.assertFalse(first.get_json()["cache"]["hit"])
        self.assertTrue(second.get_json()["cache"]["hit"])
        self.assertEqual(second.get_json()["run_id"], first.get_json()["run_id"])
        self.assertEqual(optimize.call_count, 4)
        self.assertEqual(self._count("runs"), 4)
        self.assertEqual(self._count("day_ahead_result_cache"), 4)

    def test_same_key_concurrent_requests_are_single_flight(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        responses = []

        def slow_success(scenario, options, forecast, **kwargs):
            entered.set()
            release.wait(5)
            return successful_native_result(scenario)

        def request_in_thread(progress_id: str):
            with self.app.test_client() as client:
                responses.append(
                    client.post(
                        "/api/optimize",
                        json={
                            "scenario": self.case,
                            "forecast": self.forecast,
                            "options": {"mode": "quick"},
                            "progress_id": progress_id,
                        },
                    )
                )

        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", side_effect=slow_success
        ) as optimize:
            first = threading.Thread(
                target=request_in_thread, args=("progress_single_1",)
            )
            second = threading.Thread(
                target=request_in_thread, args=("progress_single_2",)
            )
            first.start()
            self.assertTrue(entered.wait(3))
            second.start()
            time.sleep(0.05)
            release.set()
            first.join(5)
            second.join(5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(optimize.call_count, 1)
        self.assertEqual(len(responses), 2)
        self.assertTrue(all(response.status_code == 200 for response in responses))
        payloads = [response.get_json() for response in responses]
        self.assertEqual(sorted(item["cache"]["hit"] for item in payloads), [False, True])
        self.assertEqual(len({item["run_id"] for item in payloads}), 1)
        self.assertEqual(self._count("runs"), 1)
        self.assertEqual(self._count("day_ahead_result_cache"), 1)
        second_progress = self.client.get(
            "/api/progress/progress_single_2"
        ).get_json()
        self.assertEqual(second_progress["state"], "completed")
        self.assertEqual(second_progress["cache"]["hit_count"], 1)
        self.assertEqual(second_progress["cache"]["miss_count"], 0)

    def test_tamper_rejected_and_failed_result_not_cached(self) -> None:
        calls = 0

        def success(scenario, options, forecast):
            nonlocal calls
            calls += 1
            return successful_native_result(scenario)

        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", side_effect=success
        ):
            self.assertEqual(self._post().status_code, 200)
            with closing(sqlite3.connect(self.database)) as connection:
                connection.execute(
                    "UPDATE day_ahead_result_cache SET result_json=?",
                    ('{"status":"AC_FEASIBLE_NATIVE","tampered":true}',),
                )
                connection.commit()
            self.assertEqual(self._post().status_code, 200)
        self.assertEqual(calls, 2)

        failure_case = deepcopy(self.case)
        failure_case["name"] = "uncacheable-result-case"
        failed_result = {"status": "INFEASIBLE", "model_version": "cpp-native-nsga2-2.0.0"}
        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", return_value=failed_result
        ) as optimize:
            for _ in range(2):
                response = self.client.post(
                    "/api/optimize",
                    json={"scenario": failure_case, "forecast": forecast_pack(failure_case), "options": {"mode": "quick"}},
                )
                self.assertEqual(response.status_code, 200)
        self.assertEqual(optimize.call_count, 2)

    def test_compare_progress_cache_hit_and_truthful_seed_beam_contract(self) -> None:
        def success(scenario, options, **kwargs):
            return successful_native_result(scenario)

        request_base = {
            "scenario": self.case,
            "schemes": ["HYBRID"],
        }
        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", side_effect=success
        ) as optimize:
            first = self.client.post(
                "/api/experiments/compare",
                json={**request_base, "progress_id": "progress_compare_1"},
            )
            second = self.client.post(
                "/api/experiments/compare",
                json={**request_base, "progress_id": "progress_compare_2"},
            )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(optimize.call_count, 1)
        parameters = second.get_json()["dispatch_contract"]["parameters"]
        self.assertEqual(parameters["requested_beam_width"], 300)
        self.assertEqual(parameters["seed_beam_width"], 120)
        self.assertFalse(parameters["requested_beam_width_consumed_by_quick_nsga"])
        first_progress = self.client.get(
            "/api/progress/progress_compare_1"
        ).get_json()
        second_progress = self.client.get(
            "/api/progress/progress_compare_2"
        ).get_json()
        self.assertEqual(first_progress["state"], "completed")
        self.assertEqual(first_progress["cache"]["miss_count"], 1)
        self.assertEqual(second_progress["state"], "completed")
        self.assertEqual(second_progress["cache"]["hit_count"], 1)
        self.assertEqual(second_progress["cache"]["miss_count"], 0)

    def test_compare_infeasible_is_completed_scientific_diagnostic(self) -> None:
        def infeasible(scenario, options, **kwargs):
            result = successful_native_result(scenario)
            result["status"] = "INFEASIBLE"
            return result

        with patch("app.native_engine.cache_identity", return_value=ENGINE_IDENTITY), patch(
            "app.native_engine.optimize", side_effect=infeasible
        ):
            response = self.client.post(
                "/api/experiments/compare",
                json={
                    "scenario": self.case,
                    "schemes": ["HYBRID"],
                    "progress_id": "progress_diagnostic_1",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["overall_status"], "COMPLETED_WITH_DIAGNOSTICS")
        progress = self.client.get(
            "/api/progress/progress_diagnostic_1"
        ).get_json()
        self.assertEqual(progress["state"], "completed")
        self.assertEqual(progress["percent"], 100.0)


if __name__ == "__main__":
    unittest.main()
