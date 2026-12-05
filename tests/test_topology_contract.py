from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from app import create_app
from backend.ac_validation import validate_ac
from backend.scenario import default_scenario, validate_scenario
from backend.scenario_library import CSV_FIELDS, import_csv_scenario
from backend.topology_contract import (
    TopologyContractError,
    apply_topology_operations,
    topology_inventory,
    topology_result_snapshot,
)


class TopologyScenarioTests(unittest.TestCase):
    def test_default_primary_devices_use_unique_buses_and_disclose_calibration(self) -> None:
        scenario = default_scenario()
        placements = [
            (asset["id"], asset["bus"])
            for asset in scenario["renewables"] + scenario["electrolyzers"]
        ] + [("H2-STORAGE", scenario["hydrogen"]["storage_bus"])]
        self.assertEqual(len({bus for _, bus in placements}), len(placements))
        self.assertIn(("PEM-24", 24), placements)
        self.assertIn(("H2-STORAGE", 29), placements)
        assumptions = " ".join(map(str, scenario["provenance"]["study_assumptions"]))
        self.assertIn("not a visual-only offset", assumptions)
        self.assertEqual(validate_scenario(scenario), {"errors": [], "warnings": []})

    def test_colocation_is_a_warning_and_duplicate_physical_branch_is_an_error(self) -> None:
        scenario = default_scenario()
        scenario["electrolyzers"][0]["bus"] = scenario["renewables"][0]["bus"]
        report = validate_scenario(scenario)
        self.assertFalse(report["errors"])
        warning = next(item for item in report["warnings"] if item["code"] == "W_DEVICE_COLOCATION")
        self.assertIn("requires a new optimization", warning["message"])

        duplicate = default_scenario()
        duplicate["branches"][-1]["from_bus"] = duplicate["branches"][0]["to_bus"]
        duplicate["branches"][-1]["to_bus"] = duplicate["branches"][0]["from_bus"]
        codes = {item["code"] for item in validate_scenario(duplicate)["errors"]}
        self.assertIn("E_BRANCH_DUPLICATE", codes)

    def test_voltage_intervals_cannot_create_an_empty_effective_validation_range(self) -> None:
        scenario = default_scenario()
        scenario["model"].update(
            {
                "planning_v_min_pu": 1.06,
                "planning_v_max_pu": 1.07,
                "validation_v_min_pu": 0.95,
                "validation_v_max_pu": 1.05,
                "slack_voltage_pu": 1.065,
            }
        )
        scenario["buses"][1]["v_min_pu"] = 1.06
        scenario["buses"][1]["v_max_pu"] = 1.07
        codes = {item["code"] for item in validate_scenario(scenario)["errors"]}
        self.assertIn("E_MODEL_VOLTAGE_MARGIN", codes)
        self.assertIn("E_VALIDATION_VOLTAGE_INTERSECTION", codes)

    def test_slack_setpoint_must_be_valid_for_the_slack_bus_validation_interval(self) -> None:
        scenario = default_scenario()
        scenario["buses"][0]["v_max_pu"] = 1.03
        codes = {item["code"] for item in validate_scenario(scenario)["errors"]}
        self.assertIn("E_SLACK_BUS_VOLTAGE", codes)
        self.assertIn("E_SLACK_BUS_VALIDATION_VOLTAGE", codes)

    def test_atomic_device_move_changes_hash_and_invalid_transaction_is_rejected(self) -> None:
        scenario = default_scenario()
        moved, metadata = apply_topology_operations(
            scenario,
            [{"op": "move_device", "device_id": "WT-14", "bus_id": 13}],
        )
        self.assertEqual(next(x for x in moved["renewables"] if x["id"] == "WT-14")["bus"], 13)
        self.assertNotEqual(metadata["source_scenario_sha256"], metadata["scenario_sha256"])
        self.assertEqual(next(x for x in scenario["renewables"] if x["id"] == "WT-14")["bus"], 14)

        with self.assertRaises(TopologyContractError) as caught:
            apply_topology_operations(
                scenario,
                [{"op": "delete_branch", "branch_id": scenario["branches"][0]["id"]}],
            )
        self.assertEqual(caught.exception.code, "E_TOPOLOGY_INVALID")

    def test_inventory_models_parallel_storage_as_one_aggregate_device(self) -> None:
        inventory = topology_inventory(default_scenario())
        storage = [item for item in inventory["devices"] if item["id"] == "H2-STORAGE"]
        self.assertEqual(len(storage), 1)
        self.assertEqual(storage[0]["storage_units"], 3)
        self.assertIn("one modeled inventory", storage[0]["aggregation"])


class TopologyResultContractTests(unittest.TestCase):
    def test_snapshot_discloses_fixed_slack_non_slack_extrema_and_energy_formula(self) -> None:
        scenario = default_scenario()
        periods = scenario["time"]["periods"]
        renewable_used = {
            asset["id"]: list(asset["available_kw"])
            for asset in scenario["renewables"]
        }
        electrolyzer_power = {
            asset["id"]: [0.0] * periods for asset in scenario["electrolyzers"]
        }
        compressor = [0.0] * periods
        ac = validate_ac(
            scenario,
            renewable_used,
            electrolyzer_power,
            additional_load_by_bus_kw={scenario["hydrogen"]["storage_bus"]: compressor},
        )
        available = [
            sum(asset["available_kw"][t] for asset in scenario["renewables"])
            for t in range(periods)
        ]
        result = {
            "status": "AC_FEASIBLE_FIXED_COMMITMENT" if ac["passed"] else "VALIDATION_FAILED",
            "series": {
                "renewable_available_kw": available,
                "renewable_used_kw": list(available),
                "renewable_curtailed_kw": [0.0] * periods,
            },
            "metrics": {
                "renewable_available_kwh": sum(available),
                "renewable_used_kwh": sum(available),
                "curtailment_kwh": 0.0,
                "renewable_utilization_pct": 100.0,
                "renewable_local_absorption_kwh": sum(available),
                "renewable_local_absorption_pct": 100.0,
            },
            "network": {
                "ac_voltage_by_bus_pu": ac["voltage_by_bus_pu"],
                "ac_line_loading_by_line_ratio": ac["line_loading_by_line_ratio"],
                "ac_bus_state_by_bus": ac["bus_state_by_bus"],
                "ac_line_state_by_line": ac["line_state_by_line"],
            },
            "ac_validation": ac,
        }
        snapshot = topology_result_snapshot(
            scenario,
            result,
            period=0,
            run_id="run-test",
            source_timestamp="2026-08-24T00:00:00+00:00",
            archive_status=result["status"],
        )
        self.assertEqual(snapshot["run_id"], "run-test")
        self.assertEqual(len(snapshot["nodes"]), 33)
        self.assertEqual(len(snapshot["branches"]), 32)
        self.assertTrue(snapshot["ac"]["slack"]["is_fixed_reference"])
        self.assertIsNotNone(snapshot["ac"]["period_extrema"]["maximum_non_slack"])
        self.assertIn(snapshot["branches"][0]["direction"], {"from_to", "to_from", "zero"})
        accounting = snapshot["renewable_accounting"]
        self.assertEqual(accounting["utilization_pct"], 100.0)
        self.assertEqual(accounting["curtailed_kwh"], 0.0)
        self.assertTrue(accounting["reported_consistent"])
        self.assertIn("renewable_used_kwh", accounting["formula"])

    def test_zero_available_energy_is_null_not_one_hundred_percent(self) -> None:
        scenario = default_scenario()
        periods = scenario["time"]["periods"]
        ac = validate_ac(
            scenario,
            {asset["id"]: [0.0] * periods for asset in scenario["renewables"]},
            {asset["id"]: [0.0] * periods for asset in scenario["electrolyzers"]},
            additional_load_by_bus_kw={scenario["hydrogen"]["storage_bus"]: [0.0] * periods},
        )
        result = {
            "status": "VALIDATION_FAILED",
            "series": {
                "renewable_available_kw": [0.0] * periods,
                "renewable_used_kw": [0.0] * periods,
                "renewable_curtailed_kw": [0.0] * periods,
            },
            "metrics": {
                "renewable_utilization_pct": 100.0,
                "renewable_local_absorption_kwh": 0.0,
                "renewable_local_absorption_pct": 100.0,
            },
            "network": {
                "ac_voltage_by_bus_pu": ac["voltage_by_bus_pu"],
                "ac_line_loading_by_line_ratio": ac["line_loading_by_line_ratio"],
                "ac_bus_state_by_bus": ac["bus_state_by_bus"],
                "ac_line_state_by_line": ac["line_state_by_line"],
            },
            "ac_validation": ac,
        }
        snapshot = topology_result_snapshot(
            scenario,
            result,
            period=0,
            run_id="zero-renewable",
            source_timestamp=None,
            archive_status="VALIDATION_FAILED",
        )
        accounting = snapshot["renewable_accounting"]
        self.assertIsNone(accounting["utilization_pct"])
        self.assertIsNone(accounting["local_absorption_pct"])
        self.assertEqual(accounting["local_absorption_kwh"], 0.0)
        self.assertFalse(accounting["utilization_reported_consistent"])
        self.assertFalse(accounting["local_absorption_reported_consistent"])
        self.assertFalse(accounting["reported_consistent"])


class CsvMultiSiteImportTests(unittest.TestCase):
    def test_aggregate_wind_and_pv_are_conserved_across_all_default_sites(self) -> None:
        header = ",".join(CSV_FIELDS)
        rows = []
        for hour in range(24):
            wind = 900.0 + hour
            pv = 1000.0 if 7 <= hour <= 17 else 0.0
            rows.append(f"{hour:02d}:00,1,{wind},{pv},0.6,0.2,10")
        imported = import_csv_scenario("\n".join([header, *rows]))
        scenario = imported["scenario"]
        wind_assets = [item for item in scenario["renewables"] if item["kind"] == "wind"]
        pv_assets = [item for item in scenario["renewables"] if item["kind"] == "pv"]
        self.assertGreater(len(wind_assets), 1)
        self.assertGreater(len(pv_assets), 1)
        for hour in range(24):
            self.assertAlmostEqual(
                sum(item["available_kw"][hour] for item in wind_assets),
                900.0 + hour,
                places=9,
            )
            self.assertAlmostEqual(
                sum(item["available_kw"][hour] for item in pv_assets),
                1000.0 if 7 <= hour <= 17 else 0.0,
                places=9,
            )
        allocation = scenario["provenance"]["time_series_source"]["renewable_site_allocation"]
        self.assertEqual(allocation["method"], "rated_kw_proportional")


class TopologyApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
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
        self.temporary.cleanup()

    def test_atomic_apply_endpoint_returns_hashes_and_validation(self) -> None:
        source = default_scenario()
        response = self.client.post(
            "/api/topology/apply",
            json={
                "scenario": source,
                "operations": [
                    {"op": "move_device", "device_id": "WT-14", "bus_id": 13}
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertFalse(payload["persisted"])
        self.assertTrue(payload["transaction"]["atomic"])
        self.assertNotEqual(
            payload["transaction"]["source_scenario_sha256"],
            payload["transaction"]["scenario_sha256"],
        )
        self.assertFalse(payload["validation"]["errors"])
        self.assertEqual(
            next(item for item in payload["scenario"]["renewables"] if item["id"] == "WT-14")["bus"],
            13,
        )

    def test_invalid_topology_endpoint_is_structured_and_non_mutating(self) -> None:
        source = default_scenario()
        response = self.client.post(
            "/api/topology/apply",
            json={
                "scenario": source,
                "operations": [
                    {"op": "delete_branch", "branch_id": source["branches"][0]["id"]}
                ],
            },
        )
        self.assertEqual(response.status_code, 422)
        error = response.get_json()["error"]
        self.assertEqual(error["code"], "E_TOPOLOGY_INVALID")
        self.assertTrue(error["details"]["errors"])


if __name__ == "__main__":
    unittest.main()
