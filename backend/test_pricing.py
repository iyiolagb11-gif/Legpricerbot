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


class TestPrinciples(unittest.TestCase):
    def test_needs_odds_fails_priced_rule(self):
        checks = pricing.evaluate_principles(
            {"market_key": "over15", "probability": 0.7,
             "odds": None, "edge": None})
        self.assertFalse(checks[0]["passed"])
        self.assertIn("Needs odds", checks[0]["detail"])

    def test_btts_only_passes_when_much_better(self):
        leg = {"market_key": "btts", "probability": 0.7,
               "odds": 1.9, "edge": 0.33}
        checks = pricing.evaluate_principles(
            leg, {"over15_edge": 0.05})
        btts = [c for c in checks if "BTTS" in c["rule"]][0]
        self.assertTrue(btts["passed"])
        checks = pricing.evaluate_principles(
            leg, {"over15_edge": 0.30})
        btts = [c for c in checks if "BTTS" in c["rule"]][0]
        self.assertFalse(btts["passed"])

    def test_shaky_straight_win_flagged(self):
        checks = pricing.evaluate_principles(
            {"market_key": "home_win", "probability": 0.55,
             "odds": 2.0, "edge": 0.10})
        rule = [c for c in checks if "straight win" in c["rule"]][0]
        self.assertFalse(rule["passed"])
        self.assertIn("Double Chance", rule["detail"])

    def test_forbidden_props_fail(self):
        checks = pricing.evaluate_principles(
            {"market_key": "fouls", "probability": 0.9,
             "odds": 1.5, "edge": 0.35})
        self.assertTrue(any(not c["passed"] for c in checks))


class TestLegHealth(unittest.TestCase):
    def test_over15_examples_from_spec(self):
        # 0-0 after 70' = in danger; 1-0 after 80' = weakening.
        self.assertEqual(pricing.leg_health("over15", 70, 0, 0), "danger")
        self.assertEqual(
            pricing.leg_health("over15", 80, 1, 0), "weakening")
        self.assertEqual(
            pricing.leg_health("over15", 30, 1, 0), "on_track")
        self.assertEqual(
            pricing.leg_health("over15", 85, 1, 1), "landed")

    def test_finished_landed_locked_and_dead(self):
        self.assertEqual(pricing.leg_health(
            "over15", 90, 2, 0, finished=True), "landed")
        self.assertEqual(pricing.leg_health(
            "over15", 90, 1, 0, finished=True), "dead")

    def test_btts_and_double_chance(self):
        self.assertEqual(pricing.leg_health("btts", 85, 1, 0), "danger")
        self.assertEqual(pricing.leg_health("btts", 40, 1, 1), "landed")
        self.assertEqual(pricing.leg_health(
            "double_chance_home_draw", 85, 0, 1), "danger")
        self.assertEqual(pricing.leg_health(
            "home_draw_over15", 90, 1, 1, finished=True), "landed")

    def test_slip_advice_dead_and_cashout(self):
        out = pricing.slip_advice([
            {"state": "landed", "match": "A vs B", "market": "Over 1.5"},
            {"state": "danger", "match": "C vs D", "market": "Over 1.5"},
        ])
        self.assertEqual(out["advice"], "consider_cash_out")
        self.assertIn("C vs D", out["reason"])
        out = pricing.slip_advice([
            {"state": "dead", "match": "E vs F", "market": "BTTS Yes"},
        ])
        self.assertEqual(out["advice"], "dead")


class TestCalibrationAndWeakest(unittest.TestCase):
    def test_brier_and_bands(self):
        entries = [
            {"probability": 0.9, "outcome": "win"},
            {"probability": 0.9, "outcome": "loss"},
            {"probability": 0.6, "outcome": "win"},
            {"probability": 0.6, "outcome": "win"},
            {"probability": 0.6, "outcome": "loss"},
        ]
        out = pricing.calibration_summary(entries)
        self.assertEqual(out["n"], 5)
        self.assertEqual(out["wins"], 3)
        self.assertAlmostEqual(out["hit_rate"], 0.6, places=4)
        # Brier: (0.01 + 0.81 + 0.16 + 0.16 + 0.36)/5 = 0.30
        self.assertAlmostEqual(out["brier_score"], 0.30, places=4)
        band = [b for b in out["bands"] if b["band"] == "60%-70%"][0]
        self.assertEqual(band["n"], 3)
        self.assertAlmostEqual(band["hit_rate"], 2 / 3, places=4)
        top = [b for b in out["bands"] if b["band"] == "90%-100%"][0]
        self.assertEqual(top["n"], 2)
        self.assertAlmostEqual(top["hit_rate"], 0.5, places=4)

    def test_weakest_leg_removal(self):
        legs = [
            {"match": "A", "probability": 0.9, "edge": 0.20},
            {"match": "B", "probability": 0.6, "edge": 0.04},
            {"match": "C", "probability": 0.8, "edge": 0.10},
        ]
        self.assertEqual(pricing.weakest_leg(legs)["match"], "B")
        remaining, removed = pricing.remove_weakest(legs)
        self.assertEqual(removed["match"], "B")
        self.assertEqual([l["match"] for l in remaining], ["A", "C"])

    def test_lottery_stake_is_tiny(self):
        out = pricing.stake_suggestion(10000, 0.50, mode="lottery")
        self.assertEqual(out["stake"], 20.0)  # 0.2% cap
        self.assertEqual(out["mode"], "lottery")


if __name__ == "__main__":
    unittest.main(verbosity=2)
