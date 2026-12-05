import unittest
from backend.experiments import scheme_scenario
from backend.scenario import default_scenario


class ComparisonBoundaryMetadataTests(unittest.TestCase):
    def test_records_actual_boundaries_without_changing_comparison_models(self):
        base = default_scenario()
        for scheme in ("HYBRID", "ALK_ONLY", "PEM_ONLY"):
            variant, meta = scheme_scenario(base, scheme)
            boundary = meta["hydrogen_boundary"]
            self.assertTrue(boundary["service_enabled"])
            self.assertEqual(boundary["initial_inventory_kg"], variant["hydrogen"]["storage_initial_kg"])
            self.assertEqual(boundary["terminal_min_kg"], variant["hydrogen"]["storage_terminal_min_kg"])
            self.assertEqual(boundary["terminal_reserve_relaxed"], scheme != "HYBRID")
        self.assertEqual(base, default_scenario())

    def test_non_hydrogen_references_do_not_claim_a_hydrogen_stock(self):
        for scheme in ("NO_ELECTROLYZER", "BATTERY_STORAGE"):
            _, meta = scheme_scenario(default_scenario(), scheme)
            boundary = meta["hydrogen_boundary"]
            self.assertFalse(boundary["service_enabled"])
            self.assertIsNone(boundary["initial_inventory_kg"])
            self.assertIsNone(boundary["terminal_min_kg"])

    def test_already_minimal_terminal_reserve_is_not_reported_as_relaxed(self):
        base = default_scenario()
        base["hydrogen"]["storage_terminal_min_kg"] = base["hydrogen"]["storage_min_kg"]
        original_terminal = base["hydrogen"]["storage_terminal_min_kg"]
        for scheme in ("HYBRID", "ALK_ONLY", "PEM_ONLY"):
            variant, meta = scheme_scenario(base, scheme)
            self.assertEqual(variant["hydrogen"]["storage_terminal_min_kg"], original_terminal)
            self.assertFalse(meta["hydrogen_boundary"]["terminal_reserve_relaxed"])
        self.assertEqual(base["hydrogen"]["storage_terminal_min_kg"], original_terminal)


if __name__ == "__main__":
    unittest.main()
