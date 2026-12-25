"""
test_bankroll_guardrails.py -- Tests for bankroll_guardrails.suggested_stake.

Standard library only (unittest). Run with:

    python test_bankroll_guardrails.py
"""

import unittest

from bankroll_guardrails import suggested_stake


class TestBankrollGuardrails(unittest.TestCase):
    def test_positive_edge_gets_capped_stake(self):
        # edge = 0.62*1.75-1 = +0.085; quarter-Kelly = 283.33 on 10000,
        # capped by the default 1% max -> 100.00.
        out = suggested_stake(10000, 0.62, 1.75)
        self.assertEqual(out["decision"], "consider")
        self.assertEqual(out["stake"], 100.00)
        self.assertEqual(out["max_stake"], 100.00)
        self.assertAlmostEqual(out["edge"], 0.085, places=4)

    def test_small_edge_is_skipped(self):
        # edge = 0.60*1.70-1 = +0.02 < 0.03 minimum.
        out = suggested_stake(10000, 0.60, 1.70)
        self.assertEqual(out["decision"], "skip")
        self.assertEqual(out["stake"], 0)
        self.assertIn("below minimum", out["reason"])

    def test_daily_loss_limit_blocks_chase(self):
        out = suggested_stake(
            10000, 0.62, 1.75, daily_loss_limit=200, lost_today=200
        )
        self.assertEqual(out["decision"], "skip")
        self.assertEqual(out["stake"], 0)
        self.assertIn("Daily loss limit reached", out["reason"])
        self.assertIn("No chase stake", out["reason"])

    def test_max_fraction_cap_respected(self):
        # Huge edge: quarter-Kelly is far above the cap either way.
        out = suggested_stake(10000, 0.80, 2.00)
        self.assertEqual(out["decision"], "consider")
        self.assertEqual(out["stake"], 100.00)  # 1% of 10000
        out = suggested_stake(10000, 0.80, 2.00, max_fraction=0.02)
        self.assertEqual(out["stake"], 200.00)  # 2% of 10000

    def test_remaining_daily_allowance_caps_stake(self):
        # Good edge, max cap 100, but only 50 left today.
        out = suggested_stake(
            10000, 0.62, 1.75, daily_loss_limit=500, lost_today=450
        )
        self.assertEqual(out["decision"], "consider")
        self.assertEqual(out["stake"], 50.00)

    def test_below_daily_limit_still_considers(self):
        out = suggested_stake(
            10000, 0.62, 1.75, daily_loss_limit=500, lost_today=100
        )
        self.assertEqual(out["decision"], "consider")
        self.assertEqual(out["stake"], 100.00)


if __name__ == "__main__":
    unittest.main(verbosity=2)
