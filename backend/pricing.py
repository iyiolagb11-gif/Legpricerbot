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


FORBIDDEN_MARKETS = {
    "fouls", "throw_ins", "throwins", "goal_kicks", "assists",
    "corners", "cards",
}


def evaluate_principles(leg, context=None):
    """Check a priced leg against the GB principles rules.

    leg: dict with market_key, probability, odds, edge (or None),
    verdict. context may carry {"over15_edge": float} for the same
    match (for the BTTS-vs-Over-1.5 comparison).
    Returns list of {"rule", "passed", "detail"} -- always includes
    the edge rule. Odds-less legs fail the odds rule ("needs odds").
    """
    context = context or {}
    market_key = leg.get("market_key") or leg.get("market")
    checks = []

    def add(rule, passed, detail):
        checks.append({"rule": rule, "passed": bool(passed), "detail": detail})

    # 1. Price / edge rule.
    if leg.get("odds") is None or leg.get("edge") is None:
        add("priced with odds", False,
            "Needs odds before it can be priced (verdict: needs odds).")
    elif leg["edge"] >= MIN_EDGE:
        add("edge >= 3%", True,
            f"Edge {leg['edge']:+.1%} meets the 3% minimum.")
    else:
        add("edge >= 3%", False,
            f"Edge {leg['edge']:+.1%} is below the 3% minimum - skip.")

    # 2. Market type preferences.
    if market_key in FORBIDDEN_MARKETS:
        add("no fouls/throw-ins/goal-kicks/assists props", False,
            "Prop markets like this are never offered.")
    elif market_key in ("over15", "over25"):
        add("total-goals preferred", True,
            "Total-goals market - preferred by GB Rules.")
    elif market_key in ("home_draw_over15", "draw_away_over15"):
        add("total-goals preferred", True,
            "Double Chance & Over 1.5 keeps a total-goals core.")
    elif market_key == "btts":
        over15_edge = context.get("over15_edge")
        if over15_edge is not None and leg.get("edge") is not None:
            much_better = leg["edge"] >= over15_edge + 0.10
            add("prefer Over 1.5 over BTTS", much_better,
                f"BTTS edge {leg['edge']:+.1%} vs Over 1.5 edge "
                f"{over15_edge:+.1%} for this match"
                + (" - BTTS is clearly much better." if much_better
                   else " - Over 1.5 preferred unless BTTS is much better."))
        else:
            add("prefer Over 1.5 over BTTS", False,
                "BTTS is a team-goals market; Over 1.5 preferred unless "
                "BTTS odds are clearly much better.")
    elif market_key in ("double_chance_home_draw",
                        "double_chance_draw_away"):
        add("total-goals preferred", True,
            "Double Chance alternative used instead of a straight win.")

    # 3. No straight win on shaky teams.
    if market_key in ("home_win", "away_win"):
        prob = leg.get("probability") or 0.0
        shaky = prob < 0.65
        add("no straight win on shaky teams", not shaky,
            "Straight-win pick on a shaky team - use Double Chance "
            "instead." if shaky else
            "Strong favourite straight win - allowed by this rule.")
    elif market_key and "double_chance" in str(market_key):
        add("no straight win on shaky teams", True,
            "Double Chance used instead of a straight win.")

    return checks


def leg_health(market_key, minute, home_goals, away_goals,
               finished=False):
    """Live health state for one leg: landed/on_track/weakening/danger/dead.

    Plain-language thresholds (advice only, never auto action):
      Over 1.5: total>=2 landed; 1 goal from 80' weakening;
                0 goals from 70' danger (55'+ weakening).
      Over 2.5: total>=3 landed; still needing 2+ from 75' danger,
                needing 2+ from 60' or 1 from 80' weakening.
      BTTS: both scored landed; one side yet to score from 80' danger,
            from 65' weakening; 0-0 from 70' danger.
      Double Chance: selected side not losing on_track; losing by 1
            from 80' danger / 65' weakening; losing by 2+ from 70' danger.
      DC & Over 1.5: both conditions currently true -> on_track
            (landed only at full time for the DC part); otherwise the
            worse of the two underlying states. Finished legs are
            landed (passed) or dead (failed) -- landed is locked.
    """
    minute = int(minute or 0)
    total = home_goals + away_goals

    def over15_state():
        if total >= 2:
            return "landed"
        if total == 1:
            return "weakening" if minute >= 80 else "on_track"
        if minute >= 70:
            return "danger"
        if minute >= 55:
            return "weakening"
        return "on_track"

    def over25_state():
        if total >= 3:
            return "landed"
        need = 3 - total
        if need >= 2 and minute >= 75:
            return "danger"
        if (need >= 2 and minute >= 60) or (need == 1 and minute >= 80):
            return "weakening"
        return "on_track"

    def btts_state():
        if home_goals >= 1 and away_goals >= 1:
            return "landed"
        if home_goals == 0 and away_goals == 0:
            return "danger" if minute >= 70 else (
                "weakening" if minute >= 55 else "on_track")
        # exactly one side still to score
        if minute >= 80:
            return "danger"
        if minute >= 65:
            return "weakening"
        return "on_track"

    def dc_state(selection):
        diff = home_goals - away_goals
        losing_by = -diff if selection == "home_draw" else diff
        if losing_by <= 0:
            return "on_track"
        if losing_by >= 2 and minute >= 70:
            return "danger"
        if losing_by == 1 and minute >= 80:
            return "danger"
        if minute >= 65:
            return "weakening"
        return "on_track"

    if market_key == "over15":
        state = over15_state()
    elif market_key == "over25":
        state = over25_state()
    elif market_key == "btts":
        state = btts_state()
    elif market_key == "double_chance_home_draw":
        state = dc_state("home_draw")
    elif market_key == "double_chance_draw_away":
        state = dc_state("draw_away")
    elif market_key == "home_draw_over15":
        states = [over15_state(), dc_state("home_draw")]
        order = ["landed", "on_track", "weakening", "danger"]
        state = max(states, key=order.index) if not finished else states[0]
        if finished:
            state = "landed" if (
                total >= 2 and home_goals >= away_goals) else "dead"
        elif total >= 2 and home_goals >= away_goals:
            state = "on_track"
    elif market_key == "draw_away_over15":
        states = [over15_state(), dc_state("draw_away")]
        order = ["landed", "on_track", "weakening", "danger"]
        state = max(states, key=order.index) if not finished else "dead"
        if finished:
            state = "landed" if (
                total >= 2 and away_goals >= home_goals) else "dead"
        elif total >= 2 and away_goals >= home_goals:
            state = "on_track"
    else:
        state = over15_state()

    if finished:
        if market_key in ("home_draw_over15", "draw_away_over15",
                          "double_chance_home_draw",
                          "double_chance_draw_away", "over25", "btts",
                          "over15"):
            passed = _finished_passed(
                market_key, home_goals, away_goals)
            return "landed" if passed else "dead"
        return "landed" if state == "landed" else "dead"
    return state


def _finished_passed(market_key, home_goals, away_goals):
    total = home_goals + away_goals
    if market_key == "over15":
        return total >= 2
    if market_key == "over25":
        return total >= 3
    if market_key == "btts":
        return home_goals >= 1 and away_goals >= 1
    if market_key == "double_chance_home_draw":
        return home_goals >= away_goals
    if market_key == "double_chance_draw_away":
        return away_goals >= home_goals
    if market_key == "home_draw_over15":
        return total >= 2 and home_goals >= away_goals
    if market_key == "draw_away_over15":
        return total >= 2 and away_goals >= home_goals
    return total >= 2


def slip_advice(leg_states):
    """Overall slip advice from per-leg health states.

    leg_states: list of dicts with at least state + match/market labels.
    Returns {"advice": hold|consider_cash_out|dead, "reason": str,
    "problem_leg": dict|None}. Advice only -- never auto cash-out.
    """
    if not leg_states:
        return {"advice": "hold", "reason": "No legs to assess.",
                "problem_leg": None}
    dead = [l for l in leg_states if l["state"] == "dead"]
    if dead:
        leg = dead[0]
        return {
            "advice": "dead",
            "reason": f"Slip is dead: {leg['match']} ({leg['market']}) "
                      "can no longer land.",
            "problem_leg": leg,
        }
    danger = [l for l in leg_states if l["state"] == "danger"]
    if danger:
        leg = danger[0]
        return {
            "advice": "consider_cash_out",
            "reason": f"Consider cash-out: {leg['match']} "
                      f"({leg['market']}) is in danger - "
                      f"{leg.get('detail', 'late and still needing goals')}.",
            "problem_leg": leg,
        }
    weakening = [l for l in leg_states if l["state"] == "weakening"]
    if weakening:
        leg = weakening[0]
        return {
            "advice": "hold",
            "reason": f"Hold and watch: {leg['match']} "
                      f"({leg['market']}) is weakening late on.",
            "problem_leg": leg,
        }
    return {
        "advice": "hold",
        "reason": "All legs landed or on track - hold.",
        "problem_leg": None,
    }


def weakest_leg(legs):
    """Weakest leg = lowest edge, then lowest probability (or None)."""
    if not legs:
        return None
    return min(legs, key=lambda l: (l.get("edge", 0.0),
                                     l.get("probability", 0.0)))


def remove_weakest(legs):
    """Return (new_list, removed_leg) with the weakest leg removed."""
    weak = weakest_leg(legs)
    if weak is None:
        return list(legs), None
    remaining = list(legs)
    remaining.remove(weak)
    return remaining, weak


def calibration_summary(entries):
    """Hit rate, Brier score and probability bands from logged legs.

    Entries: dicts with probability (0..1) and outcome win/loss.
    Brier = mean((probability - outcome)^2); lower is better.
    """
    scored = []
    for e in entries:
        outcome = str(e.get("outcome") or "").strip().lower()
        if outcome not in ("win", "loss"):
            continue
        try:
            prob = float(e["probability"])
        except (KeyError, TypeError, ValueError):
            continue
        scored.append((prob, 1 if outcome == "win" else 0))

    n = len(scored)
    wins = sum(y for _, y in scored)
    brier = (
        round(sum((p - y) ** 2 for p, y in scored) / n, 4) if n else 0.0
    )
    bands = []
    edges = [(0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8),
             (0.8, 0.9), (0.9, 1.01)]
    for lo, hi in edges:
        in_band = [(p, y) for p, y in scored if lo <= p < hi]
        bn = len(in_band)
        bwins = sum(y for _, y in in_band)
        bands.append({
            "band": f"{lo:.0%}-{min(hi, 1.0):.0%}",
            "n": bn,
            "wins": bwins,
            "hit_rate": round(bwins / bn, 4) if bn else None,
            "avg_probability": round(
                sum(p for p, _ in in_band) / bn, 4) if bn else None,
        })
    return {
        "n": n,
        "wins": wins,
        "hit_rate": round(wins / n, 4) if n else None,
        "brier_score": brier,
        "bands": bands,
    }


def stake_suggestion(bankroll, slip_edge, mode="main"):
    """Capped stake suggestion for a slip.

    0 (do not stake) when slip_edge <= 0. Otherwise stake fraction is
    quarter of the slip edge, capped at MAX_STAKE_FRACTION (2%) of
    bankroll -- so small edges suggest small stakes.
    """
    if bankroll < 0:
        raise ValueError("bankroll must not be negative")
    # Lottery slips are labelled separately and stake a tiny fraction.
    cap = 0.002 if mode == "lottery" else MAX_STAKE_FRACTION
    max_stake = round(bankroll * cap, 2)
    if slip_edge <= 0:
        return {
            "bankroll": bankroll,
            "slip_edge": round(slip_edge, 4),
            "fraction": 0.0,
            "stake": 0.0,
            "max_stake": max_stake,
            "mode": mode,
            "reason": "Slip edge is not positive - do not stake.",
        }
    fraction = min(cap, slip_edge * 0.25)
    return {
        "bankroll": bankroll,
        "slip_edge": round(slip_edge, 4),
        "fraction": round(fraction, 4),
        "stake": round(bankroll * fraction, 2),
        "max_stake": max_stake,
        "mode": mode,
        "reason": (
            f"Stake is {fraction:.2%} of bankroll "
            f"(capped at {cap:.0%} max per {'lottery ' if mode == 'lottery' else ''}slip)."
        ),
    }


def build_slip(candidates, count=None, target_odds=None, bankroll=10000,
               mode="main"):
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
        "stake": stake_suggestion(bankroll, combined["slip_edge"], mode=mode),
        "target_odds": target_odds,
        "target_reached": target_reached,
        "message": message,
    }
