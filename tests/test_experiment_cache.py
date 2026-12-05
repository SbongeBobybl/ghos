from __future__ import annotations

from contextlib import closing
import gc
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from app import create_app
from backend.experiments import (
    EXPERIMENT_COMPARISON_MODEL_VERSION,
    EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION,
    experiment_variant_cache_contract,
    experiment_variant_cache_key,
    scheme_scenario,
)
from backend.scenario import default_scenario
from backend.science_contract import CASE_HASH_ALGORITHM, MODEL_VERSION, canonical_sha256


TEST_ENGINE_IDENTITY = {
    "available": True,
    "reported_engine_version": "cpp-native-nsga2-2.0.0",
    "binary_sha256": "a" * 64,
    "binary_size_bytes": 1234,
    "binary_mtime_ns": 5678,
}


def successful_native_result(scenario: dict, *, battery: bool = False) -> dict:
    periods = int(scenario["time"]["periods"])
    labels = list(scenario["time"]["labels"])
    zeros = [0.0] * periods
    result = {
        "status": "AC_FEASIBLE_NATIVE",
        "model_version": TEST_ENGINE_IDENTITY["reported_engine_version"],
        "case_sha256": canonical_sha256(scenario),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "labels": labels,
        "metrics": {
            "objective_yuan": 123.0,
            "renewable_utilization_pct": 98.0,
            "curtailment_kwh": 2.0,
        },
        "series": {
            "load_kw": list(zeros),
            "renewable_available_kw": list(zeros),
            "renewable_used_kw": list(zeros),
            "renewable_curtailed_kw": list(zeros),
            "grid_import_kw": list(zeros),
            "grid_export_kw": list(zeros),
            "electrolyzer_power_kw": list(zeros),
        },
        "renewables": {},
        "electrolyzers": {},
        "hydrogen": {
            "production_kgph": list(zeros),
            "demand_kgph": list(zeros),
            "served_kgph": list(zeros),
            "shortage_kgph": list(zeros),
            "inventory_kg": list(zeros),
        },
        "network": {
            "ac_voltage_by_bus_pu": {},
            "ac_line_loading_by_line_ratio": {},
        },
        "ac_validation": {"passed": True},
        "solver": {
            "name": (
                "Native C++ battery SOC dynamic program"
                if battery
                else "Native C++ NSGA-II Fast"
            ),
            "version": TEST_ENGINE_IDENTITY["reported_engine_version"],
            "total_seconds": 0.05,
            "model_size": (
                {}
                if battery
                else {
                    "population_size": 36,
                    "generations": 22,
                    "crossover_rate": 0.88,
                    "mutation_rate": 0.055,
                }
            ),
        },
        "computation_audit": {
            "front_end_synthetic_results": False,
            "operational_optimizer": (
                "battery SOC dynamic programming benchmark"
                if battery
                else "NSGA-II fast multi-objective genetic algorithm"
            ),
            "nsga2_population_size": 36,
            "nsga2_generations": 22,
            "nsga2_crossover_rate": 0.88,
            "nsga2_mutation_rate": 0.055,
        },
    }
    if battery:
        result["battery"] = {
            "roundtrip_efficiency": 0.85,
            "charge_kw": list(zeros),
            "discharge_kw": list(zeros),
            "soc_kwh": list(zeros),
        }
    return result


class ExperimentCacheContractTests(unittest.TestCase):
    def test_key_covers_transformed_case_options_engine_parameters_and_versions(self) -> None:
        scenario, _ = scheme_scenario(default_scenario(), "HYBRID")
        options = {
            "time_limit_s": 120.0,
            "mip_gap": 1e-4,
            "max_loss_iterations": 5,
            "pareto_points": 5,
        }
        engine_parameters = {
            "mode": "quick",
            "beam_width": 300,
            "population_size": 36,
            "generations": 22,
            "native_engine_identity": TEST_ENGINE_IDENTITY,
        }
        contract = experiment_variant_cache_contract(
            scenario,
            "HYBRID",
            options,
            operation="optimize",
            engine_parameters=engine_parameters,
        )
        key = experiment_variant_cache_key(contract)
        self.assertEqual(contract["scenario_sha256"], canonical_sha256(scenario))
        self.assertEqual(contract["dispatch_model_version"], MODEL_VERSION)
        self.assertEqual(
            contract["comparison_model_version"], EXPERIMENT_COMPARISON_MODEL_VERSION
        )
        self.assertEqual(
            contract["cache_schema_version"], EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION
        )
        self.assertEqual(
            contract["engine_parameters"]["native_engine_identity"]["binary_sha256"],
            "a" * 64,
        )
        changed_options = {**options, "mip_gap": 0.01}
        changed = experiment_variant_cache_contract(
            scenario,
            "HYBRID",
            changed_options,
            operation="optimize",
            engine_parameters=engine_parameters,
        )
        self.assertNotEqual(key, experiment_variant_cache_key(changed))


class ExperimentCompareCacheRouteTests(unittest.TestCase):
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
            }
        )
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.client = None
        self.app = None
        gc.collect()
        self.temp.cleanup()

    def _count(self, table: str) -> int:
        with closing(sqlite3.connect(self.database)) as connection, connection:
            return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def test_experiment_archive_index_returns_compact_latest_metadata(self) -> None:
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.executemany(
                """INSERT INTO experiments
                   (id, created_at, experiment_type, name, base_case_sha256,
                    definition_json, result_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [
                    ("older", "2026-08-24T01:00:00+00:00", "STRESS_TEST", "旧实验", "a" * 64, "{}", "{}"),
                    ("latest", "2026-08-24T02:00:00+00:00", "SCHEME_COMPARISON", "新实验", "b" * 64, "{}", "{}"),
                ],
            )

        response = self.client.get("/api/experiments?limit=1")

        self.assertEqual(response.status_code, 200)
        rows = response.get_json()["experiments"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "latest")
        self.assertEqual(
            set(rows[0]),
            {"id", "created_at", "experiment_type", "name", "base_case_sha256"},
        )

    def test_hot_repeat_reuses_verified_result_and_does_not_duplicate_archives(self) -> None:
        scenario = default_scenario()

        def slow_success(case, options):
            time.sleep(0.08)
            return successful_native_result(case)

        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=slow_success) as optimize:
            cold_started = time.perf_counter()
            cold_response = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
            cold_elapsed = time.perf_counter() - cold_started
            hot_started = time.perf_counter()
            hot_response = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
            hot_elapsed = time.perf_counter() - hot_started

        self.assertEqual(cold_response.status_code, 200)
        self.assertEqual(hot_response.status_code, 200)
        cold = cold_response.get_json()
        hot = hot_response.get_json()
        self.assertEqual(optimize.call_count, 1)
        self.assertEqual(cold["cache"]["status"], "miss_all")
        self.assertEqual(cold["cache"]["native_solve_count"], 1)
        self.assertEqual(hot["cache"]["status"], "hit_all")
        self.assertEqual(hot["cache"]["native_solve_count"], 0)
        self.assertTrue(hot["schemes"][0]["cache"]["hit"])
        self.assertEqual(hot["archive"]["status"], "not_written_cache_hit")
        self.assertEqual(hot["experiment_id"], cold["experiment_id"])
        self.assertNotEqual(hot["request_id"], cold["request_id"])
        self.assertLess(hot_elapsed, cold_elapsed * 0.5)
        self.assertEqual(self._count("runs"), 1)
        self.assertEqual(self._count("experiments"), 1)
        self.assertEqual(self._count("experiment_variant_cache"), 1)

    def test_changed_normalized_option_or_scenario_cannot_hit_old_result(self) -> None:
        first = default_scenario()
        changed = default_scenario()
        changed["load_multiplier"][0] += 0.01

        def success(case, options):
            return successful_native_result(case)

        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=success) as optimize:
            response_a = self.client.post(
                "/api/experiments/compare",
                json={"scenario": first, "schemes": ["HYBRID"]},
            )
            response_b = self.client.post(
                "/api/experiments/compare",
                json={
                    "scenario": first,
                    "schemes": ["HYBRID"],
                    "options": {"mip_gap": 0.01},
                },
            )
            response_c = self.client.post(
                "/api/experiments/compare",
                json={"scenario": changed, "schemes": ["HYBRID"]},
            )

        self.assertEqual(response_a.get_json()["cache"]["status"], "miss_all")
        self.assertEqual(response_b.get_json()["cache"]["status"], "miss_all")
        self.assertEqual(response_c.get_json()["cache"]["status"], "miss_all")
        self.assertEqual(optimize.call_count, 3)
        self.assertEqual(self._count("experiment_variant_cache"), 3)

    def test_failures_and_infeasible_results_are_never_cached(self) -> None:
        scenario = default_scenario()
        failed_results = [
            {
                "status": "INFEASIBLE",
                "model_version": TEST_ENGINE_IDENTITY["reported_engine_version"],
            },
            {
                "status": "VALIDATION_FAILED",
                "model_version": TEST_ENGINE_IDENTITY["reported_engine_version"],
                "metrics": {},
                "labels": [],
                "ac_validation": {"passed": False},
            },
        ]
        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=failed_results) as optimize:
            first = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
            second = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
        self.assertEqual(optimize.call_count, 2)
        self.assertEqual(
            first.get_json()["schemes"][0]["cache"]["status"],
            "miss_failure_not_cached",
        )
        self.assertEqual(second.get_json()["cache"]["status"], "miss_all")
        self.assertEqual(self._count("experiment_variant_cache"), 0)

    def test_native_binary_identity_change_invalidates_the_cache(self) -> None:
        first_identity = dict(TEST_ENGINE_IDENTITY)
        second_identity = {
            **TEST_ENGINE_IDENTITY,
            "reported_engine_version": "cpp-native-test-2.0",
            "binary_sha256": "b" * 64,
        }
        identities = [first_identity, second_identity]
        results = [
            successful_native_result(default_scenario()),
            {
                **successful_native_result(default_scenario()),
                "model_version": second_identity["reported_engine_version"],
            },
        ]
        with patch(
            "app.native_engine.cache_identity", side_effect=identities
        ), patch("app.native_engine.optimize", side_effect=results) as optimize:
            first = self.client.post(
                "/api/experiments/compare",
                json={"scenario": default_scenario(), "schemes": ["HYBRID"]},
            )
            second = self.client.post(
                "/api/experiments/compare",
                json={"scenario": default_scenario(), "schemes": ["HYBRID"]},
            )
        self.assertEqual(first.get_json()["cache"]["status"], "miss_all")
        self.assertEqual(second.get_json()["cache"]["status"], "miss_all")
        self.assertEqual(optimize.call_count, 2)
        self.assertEqual(self._count("experiment_variant_cache"), 2)

    def test_tampered_cached_payload_is_rejected_and_recomputed(self) -> None:
        scenario = default_scenario()

        def success(case, options):
            return successful_native_result(case)

        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=success) as optimize:
            first = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
            self.assertEqual(first.get_json()["cache"]["status"], "miss_all")
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute(
                    """UPDATE experiment_variant_cache
                       SET result_json=json_set(result_json, '$.metrics.objective_yuan', 999999.0)"""
                )
                # Isolate cache-integrity behavior from the separate, verified
                # legacy-archive promotion path.
                connection.execute("DELETE FROM experiments")
            second = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
        self.assertEqual(second.get_json()["cache"]["status"], "miss_all")
        self.assertEqual(optimize.call_count, 2)

    def test_verified_complete_archive_is_promoted_without_native_recompute(self) -> None:
        scenario = default_scenario()

        def success(case, options):
            return successful_native_result(case)

        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=success) as optimize:
            cold = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            ).get_json()
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute("DELETE FROM experiment_variant_cache")
            promoted = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            ).get_json()

        self.assertEqual(optimize.call_count, 1)
        self.assertEqual(promoted["cache"]["status"], "hit_all")
        variant_cache = promoted["schemes"][0]["cache"]
        self.assertEqual(variant_cache["status"], "promoted_verified_archive")
        self.assertEqual(variant_cache["source_experiment_id"], cold["experiment_id"])
        self.assertEqual(variant_cache["source_run_id"], cold["schemes"][0]["summary"]["run_id"])
        self.assertEqual(promoted["experiment_id"], cold["experiment_id"])
        self.assertEqual(promoted["archive"]["status"], "not_written_cache_hit")
        self.assertEqual(self._count("experiments"), 1)
        self.assertEqual(self._count("runs"), 1)

    def test_newer_binary_or_solver_parameter_mismatch_rejects_promotion(self) -> None:
        scenario = default_scenario()

        def success(case, options):
            return successful_native_result(case)

        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=success) as optimize:
            self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute("DELETE FROM experiment_variant_cache")
                connection.execute(
                    """UPDATE runs SET result_json=json_set(
                         json_set(result_json, '$.solver.model_size.population_size', 35),
                         '$.computation_audit.nsga2_population_size', 35
                       )"""
                )
            second = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            ).get_json()
        self.assertEqual(optimize.call_count, 2)
        self.assertEqual(second["cache"]["status"], "miss_all")
        self.assertEqual(
            second["schemes"][0]["cache"]["status"], "miss_computed_cached"
        )

        # A binary newer than the archived run is independently ineligible.
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("DELETE FROM experiment_variant_cache")
            connection.execute("DELETE FROM experiments WHERE id != ?", (second["experiment_id"],))
        future_identity = {
            **TEST_ENGINE_IDENTITY,
            "binary_sha256": "c" * 64,
            "binary_mtime_ns": time.time_ns() + 60_000_000_000,
        }
        with patch(
            "app.native_engine.cache_identity", return_value=future_identity
        ), patch("app.native_engine.optimize", side_effect=success) as future_optimize:
            third = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            ).get_json()
        self.assertEqual(future_optimize.call_count, 1)
        self.assertEqual(third["cache"]["status"], "miss_all")

    def test_archive_definition_or_transformed_scenario_mismatch_rejects_promotion(self) -> None:
        scenario = default_scenario()

        def success(case, options):
            return successful_native_result(case)

        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=success) as optimize:
            self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute("DELETE FROM experiment_variant_cache")
                connection.execute(
                    """UPDATE experiments SET definition_json=json_set(
                         definition_json, '$.options.mip_gap', 0.02
                       )"""
                )
                connection.execute(
                    """UPDATE runs SET request_json=json_set(
                         request_json, '$.scenario.load_multiplier[0]', 9.0
                       )"""
                )
            response = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            ).get_json()
        self.assertEqual(optimize.call_count, 2)
        self.assertEqual(response["cache"]["status"], "miss_all")

    def test_corrupt_or_naive_time_archive_is_skipped_without_a_500(self) -> None:
        scenario = default_scenario()

        def success(case, options):
            return successful_native_result(case)

        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch("app.native_engine.optimize", side_effect=success) as optimize:
            first = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            ).get_json()
            first_run = first["schemes"][0]["summary"]["run_id"]
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute("DELETE FROM experiment_variant_cache")
                connection.execute(
                    "UPDATE runs SET finished_at=? WHERE id=?",
                    ("2026-08-24T00:00:00", first_run),
                )
            second_response = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
            second = second_response.get_json()
            second_run = second["schemes"][0]["summary"]["run_id"]
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute("DELETE FROM experiment_variant_cache")
                connection.execute(
                    "UPDATE runs SET request_json=? WHERE id=?",
                    ('{"scenario":{"nonfinite":NaN}}', second_run),
                )
            third_response = self.client.post(
                "/api/experiments/compare",
                json={"scenario": scenario, "schemes": ["HYBRID"]},
            )
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(third_response.status_code, 200)
        self.assertEqual(optimize.call_count, 3)
        self.assertEqual(third_response.get_json()["cache"]["status"], "miss_all")

    def test_engineering_only_returns_structure_without_native_or_archive(self) -> None:
        with patch("app.native_engine.cache_identity") as identity, patch(
            "app.native_engine.optimize"
        ) as optimize:
            response = self.client.post(
                "/api/experiments/compare",
                json={
                    "scenario": default_scenario(),
                    "schemes": [
                        "HYBRID",
                        "NO_ELECTROLYZER",
                        "BATTERY_STORAGE",
                    ],
                    "execution_mode": "engineering_only",
                },
            )
        payload = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["cache"]["status"], "not_applicable_engineering_only")
        self.assertEqual(payload["cache"]["native_solve_count"], 0)
        self.assertEqual(payload["archive"]["status"], "not_written_engineering_only")
        self.assertIsNone(payload["experiment_id"])
        self.assertIsNotNone(payload["engineering_comparison"])
        self.assertEqual(
            payload["dispatch_contract"]["methods_by_scheme"]["NO_ELECTROLYZER"],
            "NSGA-II fast multi-objective genetic algorithm",
        )
        self.assertEqual(
            payload["dispatch_contract"]["methods_by_scheme"]["BATTERY_STORAGE"],
            "Native C++ battery SOC dynamic program",
        )
        identity.assert_not_called()
        optimize.assert_not_called()
        self.assertEqual(self._count("experiments"), 0)

    def test_battery_benchmark_uses_85_percent_and_is_cached(self) -> None:
        calls: list[dict] = []

        def battery_success(case, options):
            calls.append(dict(options))
            return successful_native_result(case, battery=True)

        request_payload = {
            "scenario": default_scenario(),
            "schemes": ["BATTERY_STORAGE"],
        }
        with patch(
            "app.native_engine.cache_identity", return_value=TEST_ENGINE_IDENTITY
        ), patch(
            "app.native_engine.battery_benchmark", side_effect=battery_success
        ):
            first = self.client.post("/api/experiments/compare", json=request_payload)
            second = self.client.post("/api/experiments/compare", json=request_payload)
        self.assertEqual(first.status_code, 200)
        second_payload = second.get_json()
        self.assertEqual(second_payload["cache"]["status"], "hit_all")
        self.assertEqual(
            second_payload["dispatch_contract"]["methods_by_scheme"][
                "BATTERY_STORAGE"
            ],
            "Native C++ battery SOC dynamic program",
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["roundtrip_efficiency"], 0.85)


if __name__ == "__main__":
    unittest.main()
