import math
import unittest

from backend.experiments import (
    BATTERY_BENCHMARK_ROUNDTRIP_EFFICIENCY,
    scheme_scenario,
)
from backend.scenario import default_scenario
from backend.technology_comparison import (
    PLANNING_ASSUMPTIONS,
    SOURCE_CATALOG,
    build_storage_role_comparison,
)


class TechnologyRoleComparisonTests(unittest.TestCase):
    def setUp(self):
        self.result = build_storage_role_comparison(default_scenario())

    def test_never_claims_an_overall_winner(self):
        self.assertEqual(self.result["ranking_policy"], "no overall winner across unlike services")
        self.assertFalse(self.result["battery_reference"]["hydrogen_product_service"])

    def test_duration_costs_are_monotone_and_cross(self):
        curve = self.result["duration_cost_curve"]
        self.assertEqual([row["duration_hours"] for row in curve], list(range(1, 169)))
        battery = [row["battery_capex_usd_per_kw"] for row in curve]
        hydrogen = [row["hydrogen_product_capex_usd_per_kw"] for row in curve]
        self.assertTrue(all(right > left for left, right in zip(battery, battery[1:])))
        self.assertTrue(all(right > left for left, right in zip(hydrogen, hydrogen[1:])))
        self.assertLess(battery[0], hydrogen[0])
        self.assertGreater(battery[-1], hydrogen[-1])
        self.assertGreater(self.result["cost_crossover_hours"], 1.0)

    def test_hydrogen_index_is_normalized_to_source_side_kw_e(self):
        installed = self.result["installed_hydrogen_system"]
        mass_yield = installed["electrolysis_efficiency_kg_h2_per_kwh_e"]
        row = self.result["duration_cost_curve"][23]
        expected_storage = 35.0 * mass_yield * 24.0
        self.assertAlmostEqual(row["hydrogen_storage_component_usd_per_kw_e"], expected_storage)
        self.assertAlmostEqual(
            row["hydrogen_product_component_cost_index_usd_per_kw_e"],
            942.0 + expected_storage,
        )
        self.assertEqual(row["normalization_basis"], "source_side_kw_e")
        self.assertFalse(self.result["normalization"]["is_lcos"])
        self.assertFalse(self.result["source_metadata"]["is_lcos_source_set"])
        self.assertFalse(self.result["source_metadata"]["currency_year_harmonized"])
        self.assertIn("component-cost index", self.result["formulae"]["not_lcos"])
        self.assertIn("source-year USD", self.result["normalization"]["currency_basis"])

    def test_missing_electrolyzer_rating_is_not_given_a_fabricated_index(self):
        scenario = default_scenario()
        scenario["electrolyzers"] = []
        result = build_storage_role_comparison(scenario)
        self.assertIsNone(result["installed_hydrogen_system"]["electrolysis_efficiency_lhv"])
        self.assertIsNone(result["duration_cost_curve"][0]["hydrogen_product_capex_usd_per_kw"])
        self.assertIsNone(result["cost_crossover_hours"])

    def test_battery_efficiency_is_consistently_85_percent(self):
        self.assertEqual(PLANNING_ASSUMPTIONS["battery"]["roundtrip_efficiency"], 0.85)
        self.assertEqual(BATTERY_BENCHMARK_ROUNDTRIP_EFFICIENCY, 0.85)
        _, metadata = scheme_scenario(default_scenario(), "BATTERY_STORAGE")
        self.assertEqual(metadata["battery"]["roundtrip_efficiency"], 0.85)

    def test_sources_are_separated_by_evidence_role(self):
        battery = self.result["assumptions"]["battery"]
        self.assertEqual(battery["cost_source_id"], "nrel_2019_component_costs")
        self.assertEqual(battery["technology_source_id"], "nrel_atb_2024_battery_technology")
        self.assertEqual(battery["self_discharge_source_id"], "pimm_2020_self_discharge_model")
        self.assertEqual(SOURCE_CATALOG["nrel_2019_component_costs"]["publication_year"], 2019)
        self.assertEqual(SOURCE_CATALOG["nrel_atb_2024_battery_technology"]["publication_year"], 2024)
        self.assertNotEqual(battery["cost_source_id"], battery["technology_source_id"])

    def test_parallel_vessels_are_display_only_and_solver_inventory_is_aggregate(self):
        installed = self.result["installed_hydrogen_system"]
        scope = self.result["storage_scope"]
        self.assertEqual(installed["parallel_storage_units"], 3)
        self.assertEqual(installed["solver_inventory_aggregation"], "single_aggregated_inventory")
        self.assertEqual(scope["storage_units_semantics"], "parallel-vessel display metadata only")
        self.assertEqual(scope["solver_capacity_multiplier"], 1.0)
        self.assertIn("does not multiply", scope["note"])

    def test_installed_hydrogen_metrics_are_physical(self):
        installed = self.result["installed_hydrogen_system"]
        self.assertGreater(installed["electrolyzer_power_kw"], 0.0)
        self.assertGreater(installed["usable_storage_kg"], 0.0)
        self.assertGreater(installed["product_autonomy_hours"], 0.0)
        self.assertTrue(0.0 < installed["electrolysis_efficiency_lhv"] <= 1.0)
        self.assertTrue(math.isfinite(installed["inventory_loss_pct_per_day"]))


if __name__ == "__main__":
    unittest.main()
