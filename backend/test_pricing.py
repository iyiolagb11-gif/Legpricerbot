"""
test_pricing.py -- Unit tests for backend/pricing.py (stdlib unittest).

Run from the backend/ folder (or anywhere) with:

    python test_pricing.py
"""

import math
import unittest

import pricing


class TestPriceLeg(unittest.TestCase):
    def test_spec_example_negative_edge_skips(self):
        # probability 0.84, odds 1.17 -> edge about -0.017, verdict skip.
        out = pricing.price_leg(0.84, 1.17)
        self.assertAlmostEqual(out["edge"], -0.0172, places=4)
        self.assertEqual(out["verdict"], "skip")
        self.assertAlmostEqual(out["fair_price"], 1 / 0.84, places=3)
        self.assertAlmostEqual(out["break_even"], 1 / 1.17, places=3)
        self.assertIn("Negative edge", out["reason"])

    def test_positive_edge_considers(self):
        out = pricing.price_leg(0.62, 1.75)
        self.assertAlmostEqual(out["edge"], 0.085, places=4)
        self.assertEqual(out["verdict"], "consider")

    def test_exactly_three_percent_considers(self):
        # edge exactly 0.03 -> consider (>= rule).
        out = pricing.price_leg(0.515, 2.00)
        self.assertAlmostEqual(out["edge"], 0.03, places=6)
        self.assertEqual(out["verdict"], "consider")

    def test_invalid_inputs_raise(self):
        with self.assertRaises(ValueError):
            pricing.price_leg(1.2, 1.50)
        with self.assertRaises(ValueError):
            pricing.price_leg(0.50, 1.00)


class TestPoissonMarkets(unittest.TestCase):
    def test_over_1_5_formula(self):
        lam = 1.7 + 1.2
        expected = 1 - math.exp(-lam) * (1 + lam)
        self.assertAlmostEqual(
            pricing.prob_over_1_5(1.7, 1.2), expected, places=10
        )

    def test_over_2_5_below_over_1_5(self):
        self.assertLess(
            pricing.prob_over_2_5(1.7, 1.2), pricing.prob_over_1_5(1.7, 1.2)
        )

    def test_btts(self):
        expected = (1 - math.exp(-1.7)) * (1 - math.exp(-1.2))
        self.assertAlmostEqual(
            pricing.prob_btts_yes(1.7, 1.2), expected, places=6
        )

    def test_double_chance_and_over15_ordering(self):
        dc = pricing.prob_double_chance(1.7, 1.2, "home_draw")
        dc_o15 = pricing.prob_double_chance_over_1_5(1.7, 1.2, "home_draw")
        self.assertGreater(dc, dc_o15)          # adding Over 1.5 lowers it
        self.assertGreater(dc_o15, 0.0)
        # Home-favoured xG: home/draw & over15 ahead of draw/away version.
        self.assertGreater(
            dc_o15,
            pricing.prob_double_chance_over_1_5(1.7, 1.2, "draw_away"),
        )


class TestCombinedAndStake(unittest.TestCase):
    def test_combined_slip_products(self):
        legs = [
            {"probability": 0.80, "odds": 1.40},
            {"probability": 0.75, "odds": 1.60},
        ]
        out = pricing.combined_slip(legs)
        self.assertAlmostEqual(out["combined_odds"], 2.24, places=4)
        self.assertAlmostEqual(out["combined_probability"], 0.60, places=4)
        self.assertAlmostEqual(out["slip_edge"], 0.60 * 2.24 - 1, places=4)
        self.assertAlmostEqual(
            out["break_even_probability"], 1 / 2.24, places=4
        )

    def test_stake_zero_when_edge_not_positive(self):
        out = pricing.stake_suggestion(10000, -0.05)
        self.assertEqual(out["stake"], 0.0)
        out = pricing.stake_suggestion(10000, 0.0)
        self.assertEqual(out["stake"], 0.0)

    def test_stake_capped_at_two_percent(self):
        out = pricing.stake_suggestion(10000, 0.50)
        self.assertEqual(out["stake"], 200.0)   # 2% cap
        self.assertEqual(out["max_stake"], 200.0)

    def test_stake_smaller_for_small_edge(self):
        out = pricing.stake_suggestion(10000, 0.04)
        self.assertEqual(out["stake"], 100.0)   # 0.04 * 0.25 = 1%


class TestBuildSlipGBRules(unittest.TestCase):
    def candidates(self):
        return [
            # Same match twice: only one may be picked (best preferred).
            {"match_id": "m1", "match": "A vs B", "market": "Over 1.5",
             "market_key": "over15", "probability": 0.90, "odds": 1.50},
            {"match_id": "m1", "match": "A vs B", "market": "BTTS Yes",
             "market_key": "btts", "probability": 0.85, "odds": 1.60},
            # Negative edge: never qualifies.
            {"match_id": "m2", "match": "C vs D", "market": "Over 1.5",
             "market_key": "over15", "probability": 0.50, "odds": 1.50},
            {"match_id": "m3", "match": "E vs F", "market": "Over 2.5",
             "market_key": "over25", "probability": 0.70, "odds": 1.80},
        ]

    def test_only_qualifying_one_per_match(self):
        out = pricing.build_slip(self.candidates(), count=3, bankroll=10000)
        ids = [leg["match_id"] for leg in out["legs"]]
        self.assertEqual(ids, ["m1", "m3"])  # over15 preferred over btts
        self.assertTrue(all(l["edge"] >= 0.03 for l in out["legs"]))

    def test_target_not_forced(self):
        out = pricing.build_slip(
            self.candidates(), target_odds=10.0, bankroll=10000
        )
        self.assertFalse(out["target_reached"])
        self.assertIn("target not forced", out["message"])
        self.assertEqual(len(out["legs"]), 2)

    def test_target_reached_stops(self):
        out = pricing.build_slip(
            self.candidates(), target_odds=2.0, bankroll=10000
        )
        self.assertTrue(out["target_reached"])
        self.assertGreaterEqual(out["combined_odds"], 2.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
