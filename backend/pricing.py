"""
pricing.py -- GB Leg Pricer mini-app pricing maths (backend).

Spec (exact):
    fair_price = 1 / probability
    break_even  = 1 / odds
    edge        = probability * odds - 1
    verdict     = "consider" only if edge >= 0.03, else "skip"

    P(Over 1.5) = 1 - e^-lambda * (1 + lambda), lambda = home_xg + away_xg

Combined slip:
    combined_odds        = product of odds
    combined_probability = product of probabilities
    slip_edge            = combined_probability * combined_odds - 1

Stake suggestion: a capped fraction of bankroll (max 2% per slip,
less when slip_edge is small; 0 / do not stake when slip_edge <= 0).

GB Rules slip building: total-goals markets preferred over
team-goals/BTTS, one leg per match, qualifying legs only
(edge >= 0.03), and never force a target -- if the target cannot be
reached with qualifying legs, return the shorter slip and say so.

Standard library only in this module.
"""

import math

MIN_EDGE = 0.03
MAX_STAKE_FRACTION = 0.02

# Market keys used by the mini app (frontend sample_data.json / API).
MARKET_DISPLAY_NAMES = {
    "over15": "Over 1.5",
    "over25": "Over 2.5",
    "btts": "BTTS Yes",
    "double_chance_home_draw": "Double Chance (Home or Draw)",
    "double_chance_draw_away": "Double Chance (Draw or Away)",
    "home_draw_over15": "Home/Draw & Over 1.5",
    "draw_away_over15": "Draw/Away & Over 1.5",
}

# GB Rules preference: total-goals markets first, then double-chance
# combos, then BTTS, then plain double chance last.
MARKET_PREFERENCE = {
    "over15": 0,
    "over25": 1,
    "home_draw_over15": 2,
    "draw_away_over15": 2,
    "btts": 3,
    "double_chance_home_draw": 4,
    "double_chance_draw_away": 4,
}


def _verdict_reason(probability, odds, edge):
    break_even = 1.0 / odds
    if edge >= MIN_EDGE:
        return "consider", (
            f"Positive edge: {probability:.0%} at {odds:.2f} vs "
            f"{break_even:.1%} break-even."
        )
    if edge < 0:
        return "skip", (
            f"Negative edge: {probability:.0%} at {odds:.2f} needs "
            f"{break_even:.1%} to break even."
        )
    return "skip", (
        f"Edge {edge:+.1%} is below the 3% minimum "
        f"(needs {break_even:.1%} to break even)."
    )


def price_leg(probability, odds):
    """Price one leg from probability + odds.

    Returns dict with probability, odds, fair_price, break_even, edge,
    verdict and reason.
    """
    if not 0.0 <= probability <= 1.0:
        raise ValueError("probability must be between 0 and 1")
    if odds <= 1.0:
        raise ValueError("odds must be greater than 1.0")

    fair_price = 1.0 / probability if probability > 0 else float("inf")
    break_even = 1.0 / odds
    edge = probability * odds - 1.0
    verdict, reason = _verdict_reason(probability, odds, edge)
    return {
        "probability": round(probability, 4),
        "odds": odds,
        "fair_price": round(fair_price, 4),
        "break_even": round(break_even, 4),
        "edge": round(edge, 4),
        "verdict": verdict,
        "reason": reason,
    }


def _poisson_pmf(k, lam):
    return math.exp(-lam) * lam**k / math.factorial(k)


def prob_over_1_5(home_xg, away_xg):
    """P(Over 1.5) = 1 - e^-lambda * (1 + lambda), lambda = total xG."""
    lam = home_xg + away_xg
    return 1.0 - math.exp(-lam) * (1.0 + lam)


def prob_over_2_5(home_xg, away_xg):
    """P(Over 2.5) = 1 - P(total = 0..2), total ~ Poisson(lambda)."""
    lam = home_xg + away_xg
    return 1.0 - sum(_poisson_pmf(k, lam) for k in range(3))


def prob_btts_yes(home_xg, away_xg):
    """P(both teams score) = (1 - P(home=0)) * (1 - P(away=0))."""
    return (1.0 - _poisson_pmf(0, home_xg)) * (1.0 - _poisson_pmf(0, away_xg))


def _scoreline_probability(home_xg, away_xg, predicate):
    total = 0.0
    for home_goals in range(13):
        home_p = _poisson_pmf(home_goals, home_xg)
        for away_goals in range(13):
            if predicate(home_goals, away_goals):
                total += home_p * _poisson_pmf(away_goals, away_xg)
    return total


def prob_double_chance(home_xg, away_xg, selection):
    """P(Double Chance): home_draw = home >= away; draw_away = away >= home."""
    if selection == "home_draw":
        return _scoreline_probability(
            home_xg, away_xg, lambda h, a: h >= a
        )
    if selection == "draw_away":
        return _scoreline_probability(
            home_xg, away_xg, lambda h, a: a >= h
        )
    raise ValueError(f"Unknown double chance selection: {selection}")


def prob_double_chance_over_1_5(home_xg, away_xg, selection):
    """P(Double Chance & Over 1.5) for home_draw / draw_away selections."""
    if selection == "home_draw":
        return _scoreline_probability(
            home_xg, away_xg, lambda h, a: h + a >= 2 and h >= a
        )
    if selection == "draw_away":
        return _scoreline_probability(
            home_xg, away_xg, lambda h, a: h + a >= 2 and a >= h
        )
    raise ValueError(f"Unknown double chance selection: {selection}")


def model_probability(market, home_xg, away_xg):
    """Poisson model probability for a mini-app market key."""
    if market == "over15":
        return prob_over_1_5(home_xg, away_xg)
    if market == "over25":
        return prob_over_2_5(home_xg, away_xg)
    if market == "btts":
        return prob_btts_yes(home_xg, away_xg)
    if market == "double_chance_home_draw":
        return prob_double_chance(home_xg, away_xg, "home_draw")
    if market == "double_chance_draw_away":
        return prob_double_chance(home_xg, away_xg, "draw_away")
    if market == "home_draw_over15":
        return prob_double_chance_over_1_5(home_xg, away_xg, "home_draw")
    if market == "draw_away_over15":
        return prob_double_chance_over_1_5(home_xg, away_xg, "draw_away")
    raise ValueError(f"Unsupported market: {market}")


def price_market(market, home_xg, away_xg, odds):
    """Price a market leg from xG + odds (probability = model Poisson)."""
    probability = model_probability(market, home_xg, away_xg)
    priced = price_leg(probability, odds)
    priced["market"] = MARKET_DISPLAY_NAMES[market]
    priced["market_key"] = market
    return priced


def combined_slip(legs):
    """Combine priced legs: products of odds/probabilities + slip edge.

    Each leg needs probability and odds keys.
    """
    combined_odds = 1.0
    combined_probability = 1.0
    for leg in legs:
        combined_odds *= leg["odds"]
        combined_probability *= leg["probability"]
    slip_edge = combined_probability * combined_odds - 1.0
    return {
        "legs": len(legs),
        "combined_odds": round(combined_odds, 4),
        "combined_probability": round(combined_probability, 4),
        "break_even_probability": round(
            1.0 / combined_odds if combined_odds else 0.0, 4
        ),
        "slip_edge": round(slip_edge, 4),
    }


def stake_suggestion(bankroll, slip_edge):
    """Capped stake suggestion for a slip.

    0 (do not stake) when slip_edge <= 0. Otherwise stake fraction is
    quarter of the slip edge, capped at MAX_STAKE_FRACTION (2%) of
    bankroll -- so small edges suggest small stakes.
    """
    if bankroll < 0:
        raise ValueError("bankroll must not be negative")
    max_stake = round(bankroll * MAX_STAKE_FRACTION, 2)
    if slip_edge <= 0:
        return {
            "bankroll": bankroll,
            "slip_edge": round(slip_edge, 4),
            "fraction": 0.0,
            "stake": 0.0,
            "max_stake": max_stake,
            "reason": "Slip edge is not positive - do not stake.",
        }
    fraction = min(MAX_STAKE_FRACTION, slip_edge * 0.25)
    return {
        "bankroll": bankroll,
        "slip_edge": round(slip_edge, 4),
        "fraction": round(fraction, 4),
        "stake": round(bankroll * fraction, 2),
        "max_stake": max_stake,
        "reason": (
            f"Stake is {fraction:.2%} of bankroll "
            f"(capped at {MAX_STAKE_FRACTION:.0%} max per slip)."
        ),
    }


def build_slip(candidates, count=None, target_odds=None, bankroll=10000):
    """Build a slip under GB Rules from candidate legs.

    Candidates: dicts with match_id (or match), match, market
    (display or key), probability, odds. Only qualifying legs
    (edge >= 0.03) are used, at most one per match, preferring
    total-goals markets then highest edge. Stops at `count` legs or
    when combined odds reach `target_odds` -- never forces the
    target: if qualifying legs run out first, the shorter slip is
    returned with target_reached=False and a plain message.
    """
    priced = []
    for cand in candidates:
        leg = price_leg(cand["probability"], cand["odds"])
        market_key = cand.get("market_key") or cand.get("market")
        priced.append(
            {
                "match_id": cand.get("match_id") or cand.get("match"),
                "match": cand["match"],
                "market": cand["market"],
                "market_key": market_key,
                "probability": leg["probability"],
                "odds": leg["odds"],
                "fair_price": leg["fair_price"],
                "break_even": leg["break_even"],
                "edge": leg["edge"],
                "verdict": leg["verdict"],
                "reason": leg["reason"],
            }
        )

    qualifying = [leg for leg in priced if leg["edge"] >= MIN_EDGE]
    qualifying.sort(
        key=lambda leg: (
            MARKET_PREFERENCE.get(leg["market_key"], 99),
            -leg["edge"],
        )
    )

    selected = []
    seen_matches = set()
    combined_odds = 1.0
    for leg in qualifying:
        if leg["match_id"] in seen_matches:
            continue
        if count is not None and len(selected) >= count:
            break
        if target_odds is not None and combined_odds >= target_odds:
            break
        selected.append(leg)
        seen_matches.add(leg["match_id"])
        combined_odds *= leg["odds"]

    combined = combined_slip(selected)
    target_reached = True
    message = "Slip built from qualifying legs only."
    if target_odds is not None and combined["combined_odds"] < target_odds:
        target_reached = False
        message = (
            f"Only {len(selected)} legs qualify - target not forced."
        )
    elif count is not None and len(selected) < count:
        message = f"Only {len(selected)} legs qualify."
        target_reached = False

    return {
        **combined,
        "legs": selected,
        "leg_count": combined["legs"],
        "qualifying_count": len(qualifying),
        "stake": stake_suggestion(bankroll, combined["slip_edge"]),
        "target_odds": target_odds,
        "target_reached": target_reached,
        "message": message,
    }
