"""
bankroll_guardrails.py -- Capped stake suggestions (no auto-staking).

Price is not enough: a good edge still needs a safe stake size. This
module turns (bankroll, probability, odds) into a structured
decision -- "consider" with a capped stake, or "skip" with stake 0 --
using a fraction of Kelly betting capped by a maximum fraction of
bankroll and by any remaining daily loss limit.

This is stake *suggestion* only. Nothing here places bets or moves
money; a human must approve and place any bet themselves.

Standard library only. Run the demo with:

    python bankroll_guardrails.py
"""

import json


def suggested_stake(bankroll, probability, odds, max_fraction=0.01,
                    kelly_fraction=0.25, min_edge=0.03,
                    daily_loss_limit=None, lost_today=0):
    """Suggest a capped stake, or skip. Returns a structured dict.

    Inputs:
        bankroll         total bankroll in money units (>= 0)
        probability      model final probability for the leg (0..1)
        odds             bookmaker decimal odds (> 1.0)
        max_fraction     hard cap as a fraction of bankroll (default 1%)
        kelly_fraction   fraction of full Kelly to use (default 0.25 =
                         quarter-Kelly)
        min_edge         minimum edge required to consider (default 0.03)
        daily_loss_limit optional daily loss limit in money units
        lost_today       amount already lost today (same units)

    Rules, in order:
        1. Daily loss limit reached (lost_today >= daily_loss_limit)
           -> skip, stake 0, "no chase stake" reason.
        2. edge = probability * odds - 1 below min_edge
           -> skip, stake 0.
        3. Otherwise stake = bankroll * kelly_fraction * full_Kelly,
           capped at max_fraction * bankroll and, when a daily loss
           limit is provided, at the remaining daily allowance
           (daily_loss_limit - lost_today).

    Returns dict with decision, stake, bankroll, probability, odds,
    edge, max_stake and reason.
    """
    if bankroll < 0:
        raise ValueError("bankroll must not be negative")
    if not 0.0 <= probability <= 1.0:
        raise ValueError("probability must be between 0 and 1")
    if odds <= 1.0:
        raise ValueError("odds must be greater than 1.0")
    if max_fraction < 0 or kelly_fraction < 0:
        raise ValueError("fractions must not be negative")

    edge = probability * odds - 1.0
    max_stake = round(bankroll * max_fraction, 2)

    def result(decision, stake, reason):
        return {
            "decision": decision,
            "stake": round(float(stake), 2),
            "bankroll": bankroll,
            "probability": probability,
            "odds": odds,
            "edge": round(edge, 4),
            "max_stake": max_stake,
            "reason": reason,
        }

    # 1. Daily loss limit: never chase losses.
    if daily_loss_limit is not None and lost_today >= daily_loss_limit:
        return result(
            "skip",
            0,
            "Daily loss limit reached. No chase stake - stop for today.",
        )

    # 2. Edge too small to consider.
    if edge < min_edge:
        return result(
            "skip",
            0,
            f"Edge {edge:+.4f} is below minimum {min_edge:.2f}.",
        )

    # 3. Fractional Kelly, capped by max fraction and daily allowance.
    full_kelly = edge / (odds - 1.0)
    kelly_stake = bankroll * kelly_fraction * full_kelly
    stake = min(kelly_stake, bankroll * max_fraction)
    capped_by = (
        "max stake"
        if bankroll * max_fraction < kelly_stake
        else "quarter-Kelly sizing"
    )
    if daily_loss_limit is not None:
        remaining = daily_loss_limit - lost_today
        if remaining < stake:
            stake = remaining
            capped_by = "remaining daily loss limit"

    reason = (
        f"Edge {edge:+.4f} meets the {min_edge:.2f} minimum; "
        f"quarter-Kelly style stake capped by {capped_by} "
        f"({max_fraction:.0%} of bankroll max)."
    )
    return result("consider", stake, reason)


def _demo():
    examples = [
        ("good edge -> consider", suggested_stake(10000, 0.62, 1.75)),
        ("bad edge -> skip", suggested_stake(10000, 0.55, 1.60)),
        (
            "daily loss limit -> skip (no chase)",
            suggested_stake(
                10000, 0.62, 1.75,
                daily_loss_limit=200, lost_today=200,
            ),
        ),
    ]
    for label, outcome in examples:
        print(f"# {label}")
        print(json.dumps(outcome, indent=2))
        print()


if __name__ == "__main__":
    _demo()
