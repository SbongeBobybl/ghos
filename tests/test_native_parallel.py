from copy import deepcopy
import unittest
from backend.native_engine import native_engine
from backend.scenario import default_scenario


class NativeParallelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not native_engine.available():
            raise unittest.SkipTest("native engine unavailable")

    @classmethod
    def tearDownClass(cls):
        native_engine.close()

    @staticmethod
    def case():
        case = default_scenario()
        periods = 4
        case["time"].update(periods=periods, labels=["00:00", "01:00", "02:00", "03:00"])
        case["load_multiplier"] = case["load_multiplier"][:periods]
        for asset in case["renewables"]:
            asset["available_kw"] = asset["available_kw"][:periods]
        case["hydrogen"]["demand_kgph"] = case["hydrogen"]["demand_kgph"][:periods]
        for key in ("buy_price_yuan_per_kwh", "sell_price_yuan_per_kwh"):
            if key in case.get("grid", {}):
                case["grid"][key] = case["grid"][key][:periods]
        return case

    def test_seed_parallel_and_population_preserve_engineering_outputs(self):
        case = self.case()
        results = []
        for threads in (1, 4, 4):
            results.append(native_engine.optimize(case, {
                "mode": "complete", "population_size": 28, "generations": 12,
                "parallel_threads": threads, "time_limit_s": 120, "random_seed": 93521,
            }))
        self.assertEqual(results[0]["status"], "AC_FEASIBLE_NATIVE")
        for item in results[1:]:
            for key in ("metrics", "electrolyzers", "renewables", "hydrogen", "ac_validation"):
                self.assertEqual(results[0].get(key), item.get(key), key)
            self.assertEqual(results[0]["pareto"]["pareto"], item["pareto"]["pareto"])
        self.assertGreater(results[0]["computation_audit"]["network_cache_hits"], 0)
        self.assertEqual(results[0]["computation_audit"]["parallel_threads"], 1)

    def test_deadline_is_not_claimed_infeasible_and_process_is_reusable(self):
        result = native_engine.optimize(self.case(), {
            "mode": "complete", "population_size": 28, "generations": 12,
            "parallel_threads": 4, "time_limit_s": 0.000001,
        })
        self.assertEqual(result["status"], "TIME_LIMIT_NO_COMPLETED_PLAN")
        self.assertFalse(result["infeasibility_proven"])
        self.assertNotIn("metrics", result)
        self.assertTrue(native_engine.health()["ok"])

    def test_memo_does_not_reuse_another_topology_or_forecast(self):
        case = self.case()
        case["electrolyzers"] = []
        case["hydrogen"]["demand_kgph"] = [0.0] * 4
        case["hydrogen"]["storage_terminal_min_kg"] = 0.0
        options = {"mode": "quick", "minimize_curtailment": True, "beam_width": 8, "parallel_threads": 4}
        original = native_engine.optimize(case, options)
        changed = deepcopy(case)
        for asset in changed["renewables"]:
            asset["available_kw"] = [v * 2 for v in asset["available_kw"]]
        expanded = native_engine.optimize(changed, options)
        self.assertNotEqual(original["metrics"]["renewable_available_kwh"],
                            expanded["metrics"]["renewable_available_kwh"])
        again = native_engine.optimize(case, options)
        self.assertEqual(original["metrics"], again["metrics"])


if __name__ == "__main__":
    unittest.main()
