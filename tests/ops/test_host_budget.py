"""Unit checks for the 64 GiB laptop profile and the host budget planner."""
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUDGET = json.loads((ROOT / "deploy" / "laptop" / "memory-budget.json").read_text())
SPEC = importlib.util.spec_from_file_location("host_budget", ROOT / "scripts" / "host_budget.py")
host_budget = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(host_budget)


class LaptopBudgetTest(unittest.TestCase):
    def test_plan_fits_a_64_gib_host(self):
        planned = sum(component["gib"] for component in BUDGET["components"])
        self.assertLessEqual(planned + BUDGET["reserve_gib"], 64.0)

    def test_every_component_is_positive_and_named(self):
        for component in BUDGET["components"]:
            self.assertGreater(component["gib"], 0)
            self.assertTrue(component["name"])

    def test_durability_contract_is_preserved(self):
        database = BUDGET["database"]
        self.assertEqual("on", database["fsync"])
        self.assertEqual("on", database["synchronous_commit"])

    def test_certification_command_and_evidence_are_declared(self):
        self.assertIn("certify-laptop", BUDGET["certification_command"])
        self.assertTrue(BUDGET["evidence"])

    def test_fsync_target_is_stricter_than_the_durable_reply_limit(self):
        self.assertLess(BUDGET["fsync_target"]["p99_ms"], 10.0)

    def test_gib_conversion(self):
        self.assertAlmostEqual(1.0, host_budget.gib(1024 ** 3))


if __name__ == "__main__":
    unittest.main()
