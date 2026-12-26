import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from budget import MonthlyFreeBudget


class MonthlyFreeBudgetTests(unittest.TestCase):
    def test_hard_stop_prevents_overspend(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = MonthlyFreeBudget(Path(td) / "budget.json", "tavily", 10, 10)
            ledger.spend(9)
            self.assertTrue(ledger.can_spend(1))
            self.assertFalse(ledger.can_spend(2))
            ledger.spend(1)
            self.assertFalse(ledger.can_spend(1))
            with self.assertRaises(RuntimeError):
                ledger.spend(1)

    def test_zero_cost_mode_rejects_invalid_limits(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                MonthlyFreeBudget(Path(td) / "budget.json", "tavily", 0, 0)

    def test_state_is_persistent(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "budget.json"
            first = MonthlyFreeBudget(path, "tavily", 1000, 900)
            first.spend(7)
            second = MonthlyFreeBudget(path, "tavily", 1000, 900)
            self.assertEqual(second.snapshot()["used"], 7)
            self.assertEqual(second.snapshot()["remaining_before_hard_stop"], 893)

    def test_month_rolls_over_without_carrying_usage(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "budget.json"
            path.write_text(json.dumps({"month": "2026-08", "providers": {"tavily": 899}}))
            ledger = MonthlyFreeBudget(path, "tavily", 1000, 900)
            with patch("budget.MonthlyFreeBudget._month", return_value="2026-09"):
                snap = ledger.snapshot()
                self.assertEqual(snap["used"], 0)
                self.assertEqual(snap["remaining_before_hard_stop"], 900)


if __name__ == "__main__":
    unittest.main()
