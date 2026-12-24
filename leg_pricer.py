"""
leg_pricer.py -- Price a football Over 1.5 goals leg.

Agent-style tool: ask for a few inputs, print structured JSON only.

How to run:
    python leg_pricer.py

Modes:
- single: ask for one match's xG and odds, print one JSON result.
- multi:  if a matches.csv (or leg_log.csv) file exists in this folder,
  the script first asks "Mode: single, multi or report? [multi]", then
  prices every row in matches.csv. matches.csv supplies the teams and
  odds only; expected goals are calculated from team_form.csv (see
  estimate_expected_goals()). It prints a ranked table (by edge,
  highest first) followed by a JSON list of all the results, and builds
  a suggested slip from the "consider" legs only (with a
  bankroll-based stake suggestion).
- report: read leg_log.csv and print a calibration report (total
  logged, consider logged, average final_probability, win/loss filled
  counts, hit rate, calibration gap, total profit). Report mode never
  changes MODEL_WEIGHT / MARKET_WEIGHT automatically -- it only
  suggests considering a change once at least 30 legs are completed.
- api:    preparation step only -- fetch matches for the next 7 days
  (dateFrom=today, dateTo=today+7) from football-data.org (API v4)
  using the FOOTBALL_DATA_API_KEY environment variable (never
  hardcode a key), print the status code / total / first 10 scheduled
  matches, and save all returned matches to fixtures.json. No legs are
  priced in this mode yet; it only proves the data connection works.
- prepare: read fixtures.json (from api mode), optionally filter by
  competition name (Championship suggested; blank = all competitions),
  ask how many matches (default 10), and create matches.csv with those
  teams and blank odds columns for manual entry. Team names are copied
  exactly as the API returned them so they match team_form.csv.
- standings: fetch a competition's standings table from
  football-data.org (API v4, default code ELC = Championship), derive
  each team's goals for/against per game, print the first 10 teams,
  and overwrite team_form.csv with the results (same env-var key).
- results: fill blank result/profit cells in leg_log.csv from finished
  football-data.org matches (same env-var key). Existing results are
  never overwritten; the file is replaced atomically via a temp file.
  Profit uses the row's stake column when present, otherwise an
  assumed stake of 100 (stated in the summary). No staking is done --
  this only records outcomes for calibration.

In single mode, press Enter at any prompt to accept the sample default
shown in [brackets]. Prompts are written to stderr, so stdout stays
clean (one JSON object in single mode; a table plus a JSON list in
multi mode). That makes the output easy for another program (an agent)
to parse.

No external libraries are used -- only the Python standard library.
"""

import contextlib
import csv
import datetime
import io
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

# --- Tunable constants ---------------------------------------------------
# Final probability is a weighted blend of the model probability and the
# market probability. Weights must add up to 1.0.
MODEL_WEIGHT = 0.60
MARKET_WEIGHT = 0.40

# Only consider a bet when the edge is strictly above this threshold.
EDGE_THRESHOLD = 0.03

# --- Multi-market pricing (v9) -------------------------------------------
# Market keys accepted by telegram /pricejson's new row format
# (home,away,market,odds,odds_opposite). Over 1.5 ("over15") stays the
# original market; the others are priced by build_result_market().
MARKET_DISPLAY_NAMES = {
    "over15": "Over 1.5",
    "over25": "Over 2.5",
    "btts": "BTTS Yes",
    "home_draw_over15": "Double Chance & Over 1.5 (Home or Draw)",
    "draw_away_over15": "Double Chance & Over 1.5 (Draw or Away)",
}
SUPPORTED_MARKETS = frozenset(MARKET_DISPLAY_NAMES)

# --- Expected-goals estimator constants (multi mode) ---------------------
# Team attack/defence rates are measured against a typical league team,
# so dividing by LEAGUE_AVERAGE_GOALS puts them on a neutral baseline:
# scoring/conceding 1.35 per game is exactly average (factor of 1.0).
LEAGUE_AVERAGE_GOALS = 1.35

# Home advantage factor: home teams tend to score more than the same
# matchup would suggest at a neutral venue (familiarity, crowd, travel
# for the visitors), so the home team's estimated xG is boosted by 10%.
HOME_ADVANTAGE_FACTOR = 1.10

# Away factor: the mirror image -- the away team's estimated xG is cut
# by 10% to reflect that same home advantage working against them.
AWAY_FACTOR = 0.90

# Optional CSV log written when the user answers yes at the end.
# `result` and `profit` are left blank for now (to be filled in later,
# once the match outcome is known).
LOG_FILE = "leg_log.csv"
LOG_FIELDS = [
    "date",
    "match",
    "market",
    "model_probability",
    "market_probability",
    "final_probability",
    "fair_price",
    "bookmaker_odds",
    "edge",
    "decision",
    "result",
    "profit",
]

# API mode (v6 preparation): fixtures come from football-data.org v4.
# The key is read from the FOOTBALL_DATA_API_KEY environment variable
# at run time -- never hardcode a real key in this file.
API_KEY_ENV_VAR = "FOOTBALL_DATA_API_KEY"
FOOTBALL_DATA_MATCHES_URL = "https://api.football-data.org/v4/matches"
FOOTBALL_DATA_STANDINGS_URL = (
    "https://api.football-data.org/v4/competitions/{code}/standings"
)
FIXTURES_FILE = "fixtures.json"

# Multi-leg mode reads these files (see load_matches()/load_team_form()).
# matches.csv has teams and odds only -- xG is estimated from team_form.csv.
MATCHES_FILE = "matches.csv"
MATCHES_FIELDS = [
    "home",
    "away",
    "odds_over",
    "odds_under",
    "odds_exactly_2",
]
TEAM_FORM_FILE = "team_form.csv"
TEAM_FORM_FIELDS = [
    "team",
    "goals_for_per_game",
    "goals_against_per_game",
]


# --- Poisson maths -------------------------------------------------------
def poisson_pmf(k, lam):
    """Probability of scoring exactly k goals with expected goals `lam`.

    Poisson formula:  P(k) = e^-lam * lam^k / k!
    """
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def prob_over_1_5(home_xg, away_xg):
    """Model probability of Over 1.5 goals (i.e. 2 or more total goals).

    Over 1.5 fails only when the total is 0 or 1 goal, so:

        P(Under 1.5) = P(total = 0) + P(total = 1)
        P(total = 0) = P_home(0) * P_away(0)
        P(total = 1) = P_home(1) * P_away(0) + P_home(0) * P_away(1)
        P(Over 1.5)  = 1 - P(Under 1.5)

    This assumes home and away goals are independent, which is the
    standard simple Poisson assumption for this kind of pricing.
    """
    home_0 = poisson_pmf(0, home_xg)
    home_1 = poisson_pmf(1, home_xg)
    away_0 = poisson_pmf(0, away_xg)
    away_1 = poisson_pmf(1, away_xg)

    prob_under = (home_0 * away_0) + (home_1 * away_0) + (home_0 * away_1)
    return 1.0 - prob_under


def prob_exactly_2(home_xg, away_xg):
    """Model probability of exactly 2 total goals (used only as a cross-check).

        P(total = 2) = P_home(2)*P_away(0)
                     + P_home(1)*P_away(1)
                     + P_home(0)*P_away(2)
    """
    return (
        poisson_pmf(2, home_xg) * poisson_pmf(0, away_xg)
        + poisson_pmf(1, home_xg) * poisson_pmf(1, away_xg)
        + poisson_pmf(0, home_xg) * poisson_pmf(2, away_xg)
    )


def prob_over_2_5(home_xg, away_xg):
    """Model probability of Over 2.5 goals (3 or more total goals).

    Total goals are Poisson with lambda = home_xg + away_xg, so
    P(Over 2.5) = 1 - P(0) - P(1) - P(2) for the total.
    """
    total_lambda = home_xg + away_xg
    under = sum(poisson_pmf(k, total_lambda) for k in range(3))
    return 1.0 - under


def prob_btts_yes(home_xg, away_xg):
    """Model probability that both teams score (BTTS Yes).

    With independent Poisson goals: P(both >= 1)
    = P(home >= 1) * P(away >= 1) = (1 - P_home(0)) * (1 - P_away(0)).
    """
    return (1.0 - poisson_pmf(0, home_xg)) * (
        1.0 - poisson_pmf(0, away_xg)
    )


def prob_double_chance_over_1_5(home_xg, away_xg, selection):
    """P(Double Chance & Over 1.5) for a home/draw or draw/away selection.

    Sums the independent-Poisson scoreline grid (0..12 goals per team,
    which covers essentially all probability mass) over scorelines
    with total >= 2 and: home >= away ("home_draw_over15") or
    away >= home ("draw_away_over15").
    """
    if selection not in ("home_draw_over15", "draw_away_over15"):
        raise ValueError(f"Unknown double chance selection: {selection}")
    probability = 0.0
    for home_goals in range(13):
        home_prob = poisson_pmf(home_goals, home_xg)
        for away_goals in range(13):
            if home_goals + away_goals < 2:
                continue
            if selection == "home_draw_over15" and home_goals < away_goals:
                continue
            if selection == "draw_away_over15" and away_goals < home_goals:
                continue
            probability += home_prob * poisson_pmf(away_goals, away_xg)
    return probability


def model_probability_for_market(market, home_xg, away_xg):
    """Model (Poisson) probability for any supported market key."""
    if market == "over15":
        return prob_over_1_5(home_xg, away_xg)
    if market == "over25":
        return prob_over_2_5(home_xg, away_xg)
    if market == "btts":
        return prob_btts_yes(home_xg, away_xg)
    if market in ("home_draw_over15", "draw_away_over15"):
        return prob_double_chance_over_1_5(home_xg, away_xg, market)
    raise ValueError(f"Unsupported market: {market}")


# --- Market maths --------------------------------------------------------
def strip_margin(odds_over, odds_under):
    """Turn Over/Under odds into a fair market probability for Over 1.5.

    Bookmaker odds include a margin (the 'overround'). Converting each
    price to an implied probability:

        implied_over  = 1 / odds_over
        implied_under = 1 / odds_under

    Their sum is greater than 1; the excess is the bookmaker margin.
    Dividing the Over implied probability by the sum removes that margin
    proportionally from both sides:

        market_probability = implied_over / (implied_over + implied_under)
    """
    implied_over = 1.0 / odds_over
    implied_under = 1.0 / odds_under
    return implied_over / (implied_over + implied_under)


def combine_probabilities(model_probability, market_probability):
    """Blend model and market probabilities into one final probability.

        final = 0.60 * model + 0.40 * market

    Why blend at all? The Poisson model captures the goal expectations
    you entered, but the market price also contains information (team
    news, conditions, trader judgement) that your two xG numbers may
    miss. Weighting the model 60% trusts your xG more, while keeping
    40% on the market means a model that disagrees wildly with the
    market is pulled back towards reality.
    """
    return (
        MODEL_WEIGHT * model_probability
        + MARKET_WEIGHT * market_probability
    )


# --- Input helpers -------------------------------------------------------
# Prompts go to stderr so that stdout stays as clean JSON only.
def _read_line(prompt):
    """Write `prompt` to stderr and return one line of stdin (stripped).

    Returns '' for a blank line, and also '' on EOF (e.g. stdin closed),
    so running with no input at all falls back to the sample defaults.
    """
    sys.stderr.write(prompt)
    sys.stderr.flush()
    try:
        return input().strip()
    except EOFError:
        return ""


def ask_text(prompt, default):
    """Ask for text; pressing Enter accepts `default`."""
    answer = _read_line(f"{prompt} [{default}]: ")
    return answer if answer else default


def ask_float(prompt, default, minimum, allow_none=False):
    """Ask for a float greater than `minimum`; re-ask until valid.

    - Pressing Enter accepts `default`.
    - If `allow_none` is True, typing 'none' returns None (used for the
      optional Exactly 2 goals odds).
    - Invalid or too-small values are rejected with a message on stderr.
    """
    while True:
        answer = _read_line(f"{prompt} [{default}]: ")

        if answer == "":
            return default

        if allow_none and answer.lower() in ("none", "n/a", "na", "-"):
            return None

        try:
            value = float(answer)
        except ValueError:
            sys.stderr.write(
                f"  Please enter a number greater than {minimum}"
                + (" (or 'none').\n" if allow_none else ".\n")
            )
            continue

        if value <= minimum:
            sys.stderr.write(
                f"  Please enter a number greater than {minimum}.\n"
            )
            continue

        return value


def ask_yes_no(prompt):
    """Ask a yes/no question; return True for yes, False for no.

    Accepts yes/y/no/n (case-insensitive) and re-asks on anything else.
    A blank answer (just pressing Enter), or end-of-input, counts as no,
    so nothing is ever saved unless the user explicitly says yes.
    """
    while True:
        answer = _read_line(prompt).lower()
        if answer in ("yes", "y"):
            return True
        if answer in ("no", "n", ""):
            return False
        sys.stderr.write("  Please answer yes or no.\n")


def ask_mode():
    """Ask any mode (single/multi/report/api/standings/prepare). Enter = multi.

    This is only asked when matches.csv or leg_log.csv exists; without
    either file the script simply runs in single mode, as before.
    """
    while True:
        answer = _read_line(
            "Mode: single, multi, report, api, standings, prepare or results? [multi]: "
        ).lower()
        if answer in ("", "multi", "m"):
            return "multi"
        if answer in ("single", "s"):
            return "single"
        if answer in ("report", "r"):
            return "report"
        if answer in ("api", "a"):
            return "api"
        if answer in ("standings", "standing", "st"):
            return "standings"
        if answer in ("prepare", "p"):
            return "prepare"
        if answer in ("results", "result"):
            return "results"
        sys.stderr.write(
            "  Please enter 'single', 'multi', 'report', 'api', 'standings', 'prepare' or 'results'.\n"
        )


def _log_row(result):
    """Build one leg_log.csv row (a dict) from a priced result.

    `result` and `profit` are left blank for now.
    """
    return {
        "date": datetime.date.today().isoformat(),
        "match": result["match"],
        "market": result["market"],
        "model_probability": result["model_probability"],
        "market_probability": result["market_probability"],
        "final_probability": result["final_probability"],
        "fair_price": result["fair_price"],
        "bookmaker_odds": result["bookmaker_odds"],
        "edge": result["edge"],
        "decision": result["decision"],
        "result": "",
        "profit": "",
    }


def save_results_to_csv(results):
    """Append a list of results as rows to leg_log.csv.

    - The file is opened in append mode ("a"), so old rows are never
      overwritten.
    - If the file does not exist yet (or is empty), the header row is
      written first.
    - An empty list saves nothing (and does not create the file).
    """
    if not results:
        return

    file_has_content = (
        os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 0
    )

    with open(LOG_FILE, "a", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=LOG_FIELDS)
        if not file_has_content:
            writer.writeheader()
        for result in results:
            writer.writerow(_log_row(result))


def save_result_to_csv(result):
    """Append one result as a row to leg_log.csv (single-leg mode)."""
    save_results_to_csv([result])


def build_result(match, home_xg, away_xg, odds_over, odds_under,
                 odds_exactly_2):
    """Price one Over 1.5 leg and return the result dict.

    Used by both single mode (xG values typed at the prompts) and multi
    mode (xG values estimated from team_form.csv in load_matches()),
    so the maths is identical:

    1. Model probability from Poisson.
    2. Market probability with the bookmaker margin stripped out.
    3. Final probability = 60% model + 40% market.
    4. Fair price = 1 / final probability.
    5. Edge = final probability * Over odds - 1.
    6. Decision: edge above 0.03 -> "consider", otherwise "skip".
    """
    # 1. Model probability from Poisson.
    model_probability = prob_over_1_5(home_xg, away_xg)

    # 2. Market probability with the bookmaker margin stripped out.
    market_probability = strip_margin(odds_over, odds_under)

    # 3. Final probability = 60% model + 40% market (see function above).
    final_probability = combine_probabilities(
        model_probability, market_probability
    )

    # 4 & 5. Fair price and edge, based on the Over 1.5 bookmaker odds.
    fair_price = 1.0 / final_probability
    edge = final_probability * odds_over - 1.0

    # 6. Decision rule: edge above 0.03 -> consider, otherwise skip.
    decision = "consider" if edge > EDGE_THRESHOLD else "skip"

    # Reason: explain the decision in plain words, using the real numbers.
    if decision == "consider":
        reason = (
            f"Edge {edge:.4f} is above the {EDGE_THRESHOLD} threshold; "
            f"fair price {fair_price:.2f} is better than bookmaker "
            f"odds {odds_over:.2f}."
        )
    else:
        reason = (
            f"Edge {edge:.4f} is not above the {EDGE_THRESHOLD} threshold; "
            f"fair price {fair_price:.2f} vs bookmaker odds {odds_over:.2f}."
        )

    # Exactly-2 cross-check only: compare the model's P(2 goals) with
    # the raw implied probability from the Exactly 2 odds. This is
    # reported in the reason only -- it does NOT change the final
    # probability, because Exactly 2 is a sub-outcome of Over 1.5 and
    # would need a separate 3-way margin-strip treatment.
    if odds_exactly_2 is not None:
        model_exactly_2 = prob_exactly_2(home_xg, away_xg)
        implied_exactly_2 = 1.0 / odds_exactly_2
        reason += (
            f" Exactly-2 cross-check only: model P(2 goals) = "
            f"{model_exactly_2:.4f} vs implied {implied_exactly_2:.4f}, "
            f"not used in final probability."
        )
    else:
        reason += " Exactly-2 odds not provided, so no cross-check was done."

    return {
        "match": match,
        "market": "Over 1.5",
        "home_xg": round(home_xg, 4),
        "away_xg": round(away_xg, 4),
        "model_probability": round(model_probability, 4),
        "market_probability": round(market_probability, 4),
        "final_probability": round(final_probability, 4),
        "fair_price": round(fair_price, 4),
        "bookmaker_odds": odds_over,
        "edge": round(edge, 4),
        "decision": decision,
        "reason": reason,
    }


def build_result_market(match, home_xg, away_xg, market, odds,
                        odds_opposite=None):
    """Price one leg in any supported market; return the result dict.

    Same maths as build_result() (Over 1.5, unchanged): Poisson model
    probability, market probability by stripping the bookmaker margin
    against the opposite odds when provided, 60/40 blend, fair price
    = 1/final, edge = final*odds-1, "consider" only when edge > 0.03.

    When opposite odds are NOT provided, margin stripping is not
    possible, so market_probability = 1/odds (raw implied probability,
    margin included) and the reason clearly says so.

    The reason here is one short plain-English sentence (plus the
    margin note when applicable) -- unlike build_result()'s longer
    CLI reason with the Exactly-2 cross-check.
    """
    if market not in SUPPORTED_MARKETS:
        raise ValueError(f"Unsupported market: {market}")
    if odds <= 1.0:
        raise ValueError("odds must be greater than 1.0")
    if odds_opposite is not None and odds_opposite <= 1.0:
        raise ValueError("opposite odds must be greater than 1.0")

    model_probability = model_probability_for_market(
        market, home_xg, away_xg
    )
    margin_stripped = odds_opposite is not None
    if margin_stripped:
        market_probability = strip_margin(odds, odds_opposite)
    else:
        market_probability = 1.0 / odds

    final_probability = combine_probabilities(
        model_probability, market_probability
    )
    fair_price = 1.0 / final_probability
    edge = final_probability * odds - 1.0
    decision = "consider" if edge > EDGE_THRESHOLD else "skip"

    if decision == "consider":
        reason = (
            f"Edge {edge:+.4f} is above the {EDGE_THRESHOLD} threshold."
        )
    else:
        reason = (
            f"Edge {edge:+.4f} is not above the {EDGE_THRESHOLD} "
            "threshold."
        )
    if not margin_stripped:
        reason += (
            " Market probability uses 1/odds because opposite odds "
            "were not provided (margin stripping was not possible)."
        )

    return {
        "match": match,
        "market": MARKET_DISPLAY_NAMES[market],
        "home_xg": round(home_xg, 4),
        "away_xg": round(away_xg, 4),
        "model_probability": round(model_probability, 4),
        "market_probability": round(market_probability, 4),
        "final_probability": round(final_probability, 4),
        "fair_price": round(fair_price, 4),
        "bookmaker_odds": odds,
        "edge": round(edge, 4),
        "decision": decision,
        "reason": reason,
    }


def estimate_expected_goals(home_form, away_form):
    """Estimate expected goals (xG) for a match from team form.

    Each form value is a tuple:
        (goals_for_per_game, goals_against_per_game)

        home_xg = (home_goals_for * away_goals_against
                   / league_average_goals) * 1.10
        away_xg = (away_goals_for * home_goals_against
                   / league_average_goals) * 0.90

    Dividing by the league average (1.35) measures each attack/defence
    relative to a typical team: a home side scoring 2.70 per game has
    an attack factor of exactly 2.0, and so on.

    The 1.10 home advantage factor boosts the home team's xG by 10%:
    home teams generally outscore visitors (familiar ground, crowd,
    opponent travel), so the same attack/defence matchup is worth more
    goals for the home side than at a neutral venue. The 0.90 away
    factor is the mirror adjustment: it cuts the away team's xG by 10%
    to reflect that home advantage working against them.
    """
    home_goals_for, home_goals_against = home_form
    away_goals_for, away_goals_against = away_form

    home_xg = (
        home_goals_for * away_goals_against / LEAGUE_AVERAGE_GOALS
    ) * HOME_ADVANTAGE_FACTOR
    away_xg = (
        away_goals_for * home_goals_against / LEAGUE_AVERAGE_GOALS
    ) * AWAY_FACTOR
    return home_xg, away_xg


def load_team_form():
    """Read team_form.csv into {team_name_lowercase: (goals_for, goals_against)}.

    Expected columns:
        team,goals_for_per_game,goals_against_per_game

    Team names in matches.csv are matched case-insensitively. If the
    file is missing, an error is printed and an empty dict is returned
    (every match will then be reported as having a missing team and
    skipped, rather than the program crashing). Invalid rows are
    reported on stderr and skipped.
    """
    if not os.path.exists(TEAM_FORM_FILE):
        print(
            f"Error: {TEAM_FORM_FILE} not found. "
            "Cannot calculate expected goals."
        )
        return {}

    team_form = {}
    with open(TEAM_FORM_FILE, newline="", encoding="utf-8-sig") as csv_file:
        reader = csv.DictReader(csv_file)
        for line_number, row in enumerate(reader, start=2):
            try:
                team = row["team"].strip()
                if not team:
                    raise ValueError("team must not be blank")
                goals_for = float(row["goals_for_per_game"])
                goals_against = float(row["goals_against_per_game"])
                if goals_for < 0 or goals_against < 0:
                    raise ValueError(
                        "goals per game values must not be negative"
                    )
            except (KeyError, AttributeError, TypeError, ValueError) as exc:
                sys.stderr.write(
                    f"  Skipping {TEAM_FORM_FILE} line {line_number}: {exc}\n"
                )
                continue

            team_form[team.lower()] = (goals_for, goals_against)
    return team_form


def load_matches(team_form):
    """Read matches.csv, estimate xG from team_form, return pricing inputs.

    Expected columns (teams and odds only -- no xG columns):
        home,away,odds_over,odds_under,odds_exactly_2

    Each returned item is a tuple:
        (match, home_xg, away_xg, odds_over, odds_under, odds_exactly_2)
    where match is "Home vs Away", the xG values are estimated by
    estimate_expected_goals() from team_form, and odds_exactly_2 is
    None when the cell is blank.

    If a team is missing from team_form, a clear error is printed and
    that match is skipped (the program does not crash). Rows with
    blank odds_over/odds_under (prepare mode leaves them blank) are
    skipped with a clear "blank odds" message, and rows with invalid
    odds values are reported on stderr and skipped, so one bad row
    does not stop the other matches from being priced.
    """
    matches = []
    with open(MATCHES_FILE, newline="", encoding="utf-8-sig") as csv_file:
        reader = csv.DictReader(csv_file)
        for line_number, row in enumerate(reader, start=2):
            try:
                home = row["home"].strip()
                away = row["away"].strip()
                if not home or not away:
                    raise ValueError("home and away must not be blank")

                # Prepare mode leaves the odds columns blank for manual
                # entry. Blank Over/Under odds cannot be priced yet, so
                # skip the row with a clear message instead of crashing
                # (blank odds_exactly_2 is fine -- it is optional).
                odds_over_raw = (row.get("odds_over") or "").strip()
                odds_under_raw = (row.get("odds_under") or "").strip()
                if not odds_over_raw or not odds_under_raw:
                    print(
                        f"Skipping match: {home} vs {away} "
                        f"(blank odds). Fill odds_over and odds_under "
                        f"in {MATCHES_FILE} first."
                    )
                    continue

                odds_over = float(odds_over_raw)
                odds_under = float(odds_under_raw)

                exactly_raw = (row["odds_exactly_2"] or "").strip()
                odds_exactly_2 = float(exactly_raw) if exactly_raw else None

                if odds_over <= 1 or odds_under <= 1:
                    raise ValueError("odds must be greater than 1.0")
                if odds_exactly_2 is not None and odds_exactly_2 <= 1:
                    raise ValueError(
                        "Exactly 2 odds must be greater than 1.0"
                    )
            except (KeyError, AttributeError, TypeError, ValueError) as exc:
                sys.stderr.write(
                    f"  Skipping {MATCHES_FILE} line {line_number}: {exc}\n"
                )
                continue

            # Both teams must be in team_form.csv to estimate xG.
            # Names are matched case-insensitively (see load_team_form).
            home_form = team_form.get(home.lower())
            away_form = team_form.get(away.lower())
            missing_teams = [
                team
                for team, form in ((home, home_form), (away, away_form))
                if form is None
            ]
            if missing_teams:
                for team in missing_teams:
                    print(
                        f"Error: team '{team}' not found in "
                        f"{TEAM_FORM_FILE}. "
                        f"Skipping match: {home} vs {away}."
                    )
                continue

            home_xg, away_xg = estimate_expected_goals(
                home_form, away_form
            )

            matches.append(
                (
                    f"{home} vs {away}",
                    home_xg,
                    away_xg,
                    odds_over,
                    odds_under,
                    odds_exactly_2,
                )
            )
    return matches


def price_matches(matches):
    """Price every match and sort the results by edge, highest first."""
    results = [
        build_result(match, home_xg, away_xg, odds_over, odds_under,
                     odds_exactly_2)
        for (match, home_xg, away_xg, odds_over, odds_under,
             odds_exactly_2) in matches
    ]
    results.sort(key=lambda result: result["edge"], reverse=True)
    return results


def print_ranked_table(results):
    """Print a clean ranked table: rank, match, home_xg, away_xg,
    final probability, fair price, bookmaker odds, edge, decision."""
    match_width = max(
        [len("Match")] + [len(result["match"]) for result in results]
    )
    header = (
        f"{'Rank':<5}"
        f"{'Match':<{match_width}}  "
        f"{'home_xg':>7}  "
        f"{'away_xg':>7}  "
        f"{'Final Prob':>10}  "
        f"{'Fair Price':>10}  "
        f"{'Odds':>6}  "
        f"{'Edge':>8}  "
        f"Decision"
    )
    print(header)
    print("-" * len(header))
    for rank, result in enumerate(results, start=1):
        print(
            f"{rank:<5}"
            f"{result['match']:<{match_width}}  "
            f"{result['home_xg']:>7.4f}  "
            f"{result['away_xg']:>7.4f}  "
            f"{result['final_probability']:>10.4f}  "
            f"{result['fair_price']:>10.4f}  "
            f"{result['bookmaker_odds']:>6.2f}  "
            f"{result['edge']:>+8.4f}  "
            f"{result['decision']}"
        )


def has_overlapping_team(results):
    """True if the same team appears in more than one leg.

    Each result's match is stored as "Home vs Away", so splitting on
    " vs " gives the two teams in that leg. If any team name is seen
    twice across the legs, the slip is exposed to the same team twice.
    """
    seen = set()
    for result in results:
        for team in result["match"].split(" vs "):
            team = team.strip()
            if team in seen:
                return True
            seen.add(team)
    return False


def build_slip(leg_results):
    """Combine the "consider" legs into one slip and summarise it.

        combined_odds            = product of bookmaker odds
        combined_probability     = product of final probabilities
        break_even_probability   = 1 / combined_odds
        slip_edge                = combined_probability
                                   * combined_odds - 1

    Recommendation rule (checked in this order):
        slip_edge <= 0                  -> "skip slip"
        legs > 3                        -> "too many legs, reduce slip"
        slip_edge > 0 and legs <= 3     -> "small stake only"
    """
    combined_odds = 1.0
    combined_probability = 1.0
    for result in leg_results:
        combined_odds *= result["bookmaker_odds"]
        combined_probability *= result["final_probability"]

    break_even_probability = 1.0 / combined_odds
    slip_edge = combined_probability * combined_odds - 1.0
    legs = len(leg_results)

    if slip_edge <= 0:
        recommendation = "skip slip"
    elif legs > 3:
        recommendation = "too many legs, reduce slip"
    else:
        # slip_edge > 0 and legs <= 3
        recommendation = "small stake only"

    return {
        "legs": legs,
        "combined_odds": round(combined_odds, 4),
        "combined_probability": round(combined_probability, 4),
        "break_even_probability": round(break_even_probability, 4),
        "slip_edge": round(slip_edge, 4),
        "recommendation": recommendation,
    }


def suggest_stake(bankroll):
    """Suggest a stake: 1% of bankroll, rounded down to the nearest 50.

    The suggestion is never above 2% of bankroll: the 2% cap is also
    rounded down to the nearest 50 and the smaller value is used.
    (1% rounded down is already <= 2%, so the cap is a safety check.)
    A bankroll under 5000 gives a suggested stake of 0.
    """
    one_percent_stake = math.floor((bankroll * 0.01) / 50) * 50
    two_percent_cap = math.floor((bankroll * 0.02) / 50) * 50
    return int(min(one_percent_stake, two_percent_cap))


def run_multi():
    """Multi-leg mode: price every row in matches.csv and rank by edge.

    Expected goals are estimated from team_form.csv (see
    estimate_expected_goals); matches.csv itself has teams and odds only.
    """
    if not os.path.exists(MATCHES_FILE):
        print(f"Error: {MATCHES_FILE} not found. Cannot run multi mode.")
        return
    team_form = load_team_form()
    matches = load_matches(team_form)
    results = price_matches(matches)

    # Ranked table first, then a JSON list of all the results.
    print_ranked_table(results)
    print(json.dumps(results, indent=2))

    # Slip builder: combine only the "consider" legs into one slip.
    consider_results = [
        result for result in results if result["decision"] == "consider"
    ]

    if consider_results:
        if has_overlapping_team(consider_results):
            print("Warning: overlapping team detected.")

        slip = build_slip(consider_results)
        print(json.dumps(slip, indent=2))

        # Stake suggestion: ask for the bankroll, then suggest 1% of it
        # rounded down to the nearest 50 (never above 2% -- see
        # suggest_stake). Pressing Enter uses the 10000 default. Follow
        # the slip recommendation above ("skip slip" / "too many legs"
        # mean do not stake on this slip as-is).
        bankroll = ask_float("Bankroll amount", 10000, minimum=0)
        print(f"Suggested stake: {suggest_stake(bankroll)}")

        # Save prompt (multi mode): only "consider" legs are saved.
        # Skip legs are never saved in multi mode.
        if ask_yes_no("Save this result to leg_log.csv? yes/no: "):
            save_results_to_csv(consider_results)
            print("Saved to leg_log.csv.")
        else:
            print("Not saved.")
    else:
        print("No slip. No strong legs. Do not force a ticket.")

    # End-of-run summary counts.
    print(f"Consider legs: {len(consider_results)}")
    print(f"Skip legs: {len(results) - len(consider_results)}")
    if not consider_results:
        print("No strong legs. Do not force a ticket.")


def run_report():
    """Report mode: calibration summary from leg_log.csv.

    Reads LOG_FILE. If it is missing or has no data rows, prints
    "No logged legs yet." and returns. Otherwise prints:

        total logged legs, consider legs logged, average
        final_probability (all logged legs), win/loss filled counts,
        hit rate (wins / completed), average final_probability for
        completed legs, calibration gap (hit rate minus that average),
        and total profit summed where the profit cell is filled in.

    Calibration advice (never applied automatically -- MODEL_WEIGHT
    and MARKET_WEIGHT are left untouched):

        completed < 30            -> "Sample too small. Do not
                                      recalibrate yet."
        completed >= 30 and
          gap < -0.10             -> "Model may be overconfident.
                                      Consider reducing model weight."
          gap > +0.10             -> "Model may be underconfident.
                                      Consider increasing model weight."
    """
    if not os.path.exists(LOG_FILE) or os.path.getsize(LOG_FILE) == 0:
        print("No logged legs yet.")
        return

    rows = []
    with open(LOG_FILE, newline="", encoding="utf-8-sig") as csv_file:
        reader = csv.DictReader(csv_file)
        for row in reader:
            # DictReader yields None key/values for malformed rows;
            # skip fully blank lines.
            if row is None or all(
                (v is None or str(v).strip() == "") for v in row.values()
            ):
                continue
            rows.append(row)

    if not rows:
        print("No logged legs yet.")
        return

    def parse_float(row, field):
        raw = (row.get(field) or "").strip()
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            sys.stderr.write(
                f"  Warning: could not parse {field}={raw!r} "
                f"for match {row.get('match', '')!r}; ignoring.\n"
            )
            return None

    total_logged = len(rows)
    consider_logged = sum(
        1
        for row in rows
        if (row.get("decision") or "").strip().lower() == "consider"
    )

    all_final = [
        value
        for value in (parse_float(row, "final_probability") for row in rows)
        if value is not None
    ]
    average_final = (
        sum(all_final) / len(all_final) if all_final else 0.0
    )

    wins = 0
    losses = 0
    completed_final = []
    total_profit = 0.0

    for row in rows:
        result = (row.get("result") or "").strip().lower()
        profit = parse_float(row, "profit")
        if profit is not None:
            total_profit += profit

        if result in ("win", "won", "w"):
            wins += 1
        elif result in ("loss", "lost", "l"):
            losses += 1
        else:
            continue

        final_probability = parse_float(row, "final_probability")
        if final_probability is not None:
            completed_final.append(final_probability)

    completed = wins + losses
    hit_rate = wins / completed if completed else 0.0
    average_final_completed = (
        sum(completed_final) / len(completed_final)
        if completed_final
        else 0.0
    )
    calibration_gap = hit_rate - average_final_completed

    print(f"Total logged legs: {total_logged}")
    print(f"Consider legs logged: {consider_logged}")
    print(f"Average final_probability: {average_final:.4f}")
    print(f"Legs with result filled: {completed} (win/loss: {wins}/{losses})")
    if completed:
        print(f"Hit rate: {hit_rate:.4f}")
        print(
            "Average final_probability (completed legs): "
            f"{average_final_completed:.4f}"
        )
        print(f"Calibration gap: {calibration_gap:+.4f}")
    else:
        print("Hit rate: 0.0000 (n/a, no completed legs)")
        print(
            "Average final_probability (completed legs): 0.0000 "
            "(n/a, no completed legs)"
        )
        print("Calibration gap: 0.0000 (n/a, no completed legs)")
    print(f"Total profit: {total_profit:.2f}")

    # Calibration advice only -- weights are never changed here.
    if completed < 30:
        print("Sample too small. Do not recalibrate yet.")
    elif calibration_gap < -0.10:
        print(
            "Model may be overconfident. "
            "Consider reducing model weight."
        )
    elif calibration_gap > 0.10:
        print(
            "Model may be underconfident. "
            "Consider increasing model weight."
        )


def report_lines():
    """Return run_report()'s output as a list of text lines.

    Non-interactive reuse for telegram_bot.py: captures run_report's
    stdout so wrappers can send it as a message without duplicating
    the calibration maths (and without changing CLI behaviour).
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        run_report()
    return buffer.getvalue().splitlines()


def price_matches_from_files():
    """Price matches.csv + team_form.csv without prompts; return results.

    Non-interactive reuse for telegram_bot.py (the /price command):
    estimates xG from team_form.csv, prices every match, ranks by
    edge, and builds the slip from "consider" legs. Returns
    (results, consider_results, slip_or_None). Skip/blank-odds/missing
    -team messages from the loaders still print to stdout as in CLI
    multi mode. No bankroll/save prompts are asked.
    """
    team_form = load_team_form()
    matches = load_matches(team_form)
    results = price_matches(matches)
    consider_results = [
        result for result in results if result["decision"] == "consider"
    ]
    slip = build_slip(consider_results) if consider_results else None
    return results, consider_results, slip


# --- Result updater (results mode / telegram /results) -------------------

def _normalize_team_name(name):
    """Lowercase team name without trailing FC/AFC/SC suffix, for matching.

    Log rows store API names (e.g. "Middlesbrough FC") and the API
    returns the same names, so this is only a safety net for minor
    suffix differences -- exact names always match first.
    """
    normalized = str(name or "").strip().lower()
    for suffix in (" fc", " afc", " sc"):
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)].strip()
            break
    return normalized


def _leg_outcome(market, home_goals, away_goals):
    """Win/loss for a logged leg given the finished score.

    Over 1.5: win when total goals >= 2. Over 2.5: >= 3. BTTS Yes:
    both teams scored. Double Chance & Over 1.5: total >= 2 and the
    selected side (inferred from the market label) did not lose.
    Unknown/blank market labels fall back to the Over 1.5 rule.
    """
    market_text = str(market or "").lower()
    total = home_goals + away_goals
    if "over 2.5" in market_text:
        won = total >= 3
    elif "btts" in market_text:
        won = home_goals >= 1 and away_goals >= 1
    elif "away" in market_text and "double" in market_text:
        won = total >= 2 and away_goals >= home_goals
    elif "double" in market_text:
        won = total >= 2 and home_goals >= away_goals
    else:  # Over 1.5 (and anything unrecognised)
        won = total >= 2
    return "win" if won else "loss"


def fetch_finished_matches(api_key, date_from, date_to):
    """Fetch matches in a date window; return finished ones with scores.

    GET /v4/matches?dateFrom=...&dateTo=... (same stdlib urllib style
    as fetch_upcoming_matches; key from the caller, never printed).
    Returns a list of {"date", "home", "away", "home_goals",
    "away_goals", "status"} for FINISHED/AWARDED matches with a
    full-time score, or None if the request/response fails.
    """
    query = urllib.parse.urlencode(
        {"dateFrom": date_from, "dateTo": date_to}
    )
    url = f"{FOOTBALL_DATA_MATCHES_URL}?{query}"
    request = urllib.request.Request(
        url,
        headers={
            "X-Auth-Token": api_key,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        print(f"API status code: {exc.code}")
        print(
            f"Error: football-data.org request failed "
            f"(HTTP {exc.code}). Check your API key."
        )
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"Error: could not reach football-data.org ({exc}).")
        return None

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        print("Error: football-data.org returned invalid JSON.")
        return None

    finished = []
    for match in data.get("matches") or []:
        if match.get("status") not in ("FINISHED", "AWARDED"):
            continue
        score = (match.get("score") or {}).get("fullTime") or {}
        home_goals = score.get("home")
        away_goals = score.get("away")
        if home_goals is None or away_goals is None:
            continue
        finished.append(
            {
                "date": match.get("utcDate") or "",
                "home": (match.get("homeTeam") or {}).get("name") or "",
                "away": (match.get("awayTeam") or {}).get("name") or "",
                "home_goals": int(home_goals),
                "away_goals": int(away_goals),
                "status": match.get("status") or "",
            }
        )
    return finished


def _parse_log_date(raw):
    """Parse an ISO log date (YYYY-MM-DD); return a date or None."""
    try:
        return datetime.date.fromisoformat(str(raw or "").strip()[:10])
    except ValueError:
        return None


def _find_finished_score(finished, home, away, log_date):
    """Find the finished match for a logged leg, or None.

    Teams must match (normalized names, same home/away orientation).
    Where several meetings exist, prefer the earliest match on/after
    the log date, otherwise the latest one available.
    """
    candidates = [
        match
        for match in finished
        if _normalize_team_name(match["home"])
        == _normalize_team_name(home)
        and _normalize_team_name(match["away"])
        == _normalize_team_name(away)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda match: match["date"])
    if log_date is not None:
        for match in candidates:
            match_date = _parse_log_date(match["date"])
            if match_date is not None and match_date >= log_date:
                return match
    return candidates[-1]


def _log_summary(rows):
    """Summary stats over leg_log rows (completed = result win/loss)."""
    wins = losses = 0
    completed_final = []
    total_profit = 0.0
    for row in rows:
        result = str(row.get("result") or "").strip().lower()
        if result in ("win", "won", "w"):
            wins += 1
        elif result in ("loss", "lost", "l"):
            losses += 1
        else:
            continue
        try:
            completed_final.append(float(row.get("final_probability")))
        except (TypeError, ValueError):
            pass
        try:
            total_profit += float(row.get("profit"))
        except (TypeError, ValueError):
            pass
    completed = wins + losses
    average_final = (
        sum(completed_final) / len(completed_final)
        if completed_final
        else 0.0
    )
    hit_rate = wins / completed if completed else 0.0
    return {
        "wins": wins,
        "losses": losses,
        "completed": completed,
        "hit_rate": hit_rate,
        "total_profit": total_profit,
        "average_final_probability": average_final,
        "calibration_gap": hit_rate - average_final,
    }


def update_results_from_api(api_key):
    """Fill blank leg_log results from finished API matches.

    Reads leg_log.csv; rows that already have a result are never
    touched. For each blank row, looks for a finished match with the
    same teams (date used as a tie-breaker where possible) in the
    window from the earliest blank log date to today. Found legs get
    result win/loss (see _leg_outcome) and profit: stake*(odds-1) for
    a win, -stake for a loss, using the row's stake column when present
    and valid, otherwise an assumed stake of 100 (stated in the
    summary). Not-found/not-finished legs stay blank (pending).

    The updated file is written to a temp file first and atomically
    replaced (os.replace), so leg_log.csv is never half-written.

    Returns summary lines (list of str) for CLI/telegram display, or
    None when no log file exists or the API fetch fails.
    """
    if not os.path.exists(LOG_FILE) or os.path.getsize(LOG_FILE) == 0:
        return [f"No {LOG_FILE} found. Save a leg first, then run results."]

    with open(LOG_FILE, newline="", encoding="utf-8-sig") as csv_file:
        reader = csv.DictReader(csv_file)
        fieldnames = reader.fieldnames or list(LOG_FIELDS)
        rows = []
        for row in reader:
            if row is None:
                continue
            row.pop(None, None)
            if all(
                value is None or str(value).strip() == ""
                for value in row.values()
            ):
                continue
            rows.append(row)

    blank_rows = [
        row for row in rows if not str(row.get("result") or "").strip()
    ]

    updated = 0
    assumed_stake_used = False
    if blank_rows:
        log_dates = [
            parsed
            for parsed in (
                _parse_log_date(row.get("date")) for row in blank_rows
            )
            if parsed is not None
        ]
        today = datetime.date.today()
        date_from = min(log_dates).isoformat() if log_dates else today.isoformat()
        finished = fetch_finished_matches(api_key, date_from, today.isoformat())
        if finished is None:
            return None

        for row in blank_rows:
            home, _, away = str(row.get("match") or "").partition(" vs ")
            match = _find_finished_score(
                finished, home, away, _parse_log_date(row.get("date"))
            )
            if match is None:
                continue  # pending / not found -- leave blank

            outcome = _leg_outcome(
                row.get("market"),
                match["home_goals"],
                match["away_goals"],
            )

            stake = None
            if "stake" in fieldnames:
                try:
                    stake = float(row.get("stake"))
                except (TypeError, ValueError):
                    stake = None
            if stake is None:
                stake = 100.0
                assumed_stake_used = True

            try:
                odds = float(row.get("bookmaker_odds"))
            except (TypeError, ValueError):
                continue  # cannot compute profit -- leave blank

            profit = stake * (odds - 1.0) if outcome == "win" else -stake
            row["result"] = outcome
            row["profit"] = f"{profit:.2f}"
            updated += 1

    if updated:
        tmp_file = LOG_FILE + ".tmp"
        with open(tmp_file, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f, fieldnames=fieldnames, extrasaction="ignore"
            )
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp_file, LOG_FILE)

    summary = _log_summary(rows)
    pending = len(rows) - summary["completed"]
    lines = [
        "Results updater summary:",
        f"Updated legs: {updated}",
        f"Pending legs: {pending}",
        f"Wins: {summary['wins']}",
        f"Losses: {summary['losses']}",
        f"Hit rate: {summary['hit_rate']:.4f}",
        f"Total profit: {summary['total_profit']:.2f}",
        "Average final_probability: "
        f"{summary['average_final_probability']:.4f}",
        f"Calibration gap: {summary['calibration_gap']:+.4f}",
    ]
    if assumed_stake_used:
        lines.append(
            "Assumed stake: 100 used where no stake was recorded "
            "(win profit = stake * (odds - 1), loss profit = -stake)."
        )
    return lines


def run_results():
    """CLI results mode: fill blank leg_log results from the API."""
    api_key = _get_api_key_or_warn()
    if api_key is None:
        return
    lines = update_results_from_api(api_key)
    if lines is None:
        print("Could not update results. Check your API key and try again.")
        return
    for line in lines:
        print(line)


# --- Main ----------------------------------------------------------------
def run_single():
    """Single-leg mode (the original behaviour): price one match."""
    # 1. Ask for team names, expected goals, and bookmaker odds.
    home_team = ask_text("Home team", "Arsenal")
    away_team = ask_text("Away team", "Chelsea")

    home_xg = ask_float("Home expected goals (xG)", 1.70, minimum=0)
    away_xg = ask_float("Away expected goals (xG)", 1.20, minimum=0)

    odds_over = ask_float("Bookmaker odds Over 1.5", 1.35, minimum=1.0)
    odds_under = ask_float("Bookmaker odds Under 1.5", 3.20, minimum=1.0)
    # Exactly 2 goals odds are optional (type 'none' if unavailable).
    # In this version they are used only as a cross-check -- see below.
    odds_exactly_2 = ask_float(
        "Bookmaker odds Exactly 2 goals (or 'none' if not available)",
        3.40,
        minimum=1.0,
        allow_none=True,
    )

    # 2. Price the leg (Poisson -> margin strip -> 60/40 blend ->
    # fair price, edge, decision). This is the same build_result()
    # helper that multi mode uses for every row in matches.csv.
    result = build_result(
        f"{home_team} vs {away_team}",
        home_xg,
        away_xg,
        odds_over,
        odds_under,
        odds_exactly_2,
    )

    # 3. Print clean JSON to stdout.
    print(json.dumps(result, indent=2))

    # 4. Tool calling: optionally save this result to leg_log.csv.
    # The prompt goes to stderr (see _read_line); it accepts
    # y/yes/n/no, case-insensitive (see ask_yes_no). Answering no
    # (or pressing Enter) saves nothing.
    if ask_yes_no("Save this result to leg_log.csv? yes/no: "):
        save_result_to_csv(result)
        print("Saved to leg_log.csv.")
    else:
        print("Not saved.")


def _normalize_match(match):
    """Turn one football-data.org match object into a flat fixture dict."""
    competition = match.get("competition") or {}
    home_team = match.get("homeTeam") or {}
    away_team = match.get("awayTeam") or {}
    return {
        "date": match.get("utcDate") or "",
        "competition": competition.get("name")
        or competition.get("code")
        or "",
        "home_team": home_team.get("name") or "",
        "away_team": away_team.get("name") or "",
        "status": match.get("status") or "",
    }


def fetch_upcoming_matches(api_key, date_from, date_to, limit=10):
    """Fetch matches dated date_from..date_to from football-data.org v4.

    The plain /v4/matches endpoint does not reliably return a useful
    upcoming window on its own, so the date range is always sent
    explicitly as ?dateFrom=<date_from>&dateTo=<date_to>.

    Uses only urllib.request + json from the standard library. The API
    key is sent in the X-Auth-Token header (football-data.org style)
    and comes from the caller -- this function never sees a hardcoded
    key, and the key is never printed.

    Returns (status_code, all_matches, scheduled_first_10) where
    all_matches / scheduled_first_10 are lists of normalized fixture
    dicts (see _normalize_match) sorted by date, or None if the
    request/response fails (a message is printed).
    """
    query = urllib.parse.urlencode(
        {"dateFrom": date_from, "dateTo": date_to}
    )
    url = f"{FOOTBALL_DATA_MATCHES_URL}?{query}"
    request = urllib.request.Request(
        url,
        headers={
            "X-Auth-Token": api_key,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status_code = getattr(response, "status", None)
            if status_code is None and hasattr(response, "getcode"):
                status_code = response.getcode()
            raw_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        print(f"API status code: {exc.code}")
        print(
            f"Error: football-data.org request failed "
            f"(HTTP {exc.code}). Check your API key."
        )
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"Error: could not reach football-data.org ({exc}).")
        return None

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        print("Error: football-data.org returned invalid JSON.")
        return None

    raw_matches = data.get("matches") or []
    all_matches = [_normalize_match(match) for match in raw_matches]
    all_matches.sort(key=lambda fixture: fixture["date"])

    scheduled = [
        fixture
        for fixture in all_matches
        if fixture["status"] in ("", "SCHEDULED")
    ]
    return status_code, all_matches, scheduled[:limit]


def run_api():
    """API mode (v6 preparation): prove the data connection only.

    Reads the API key from the FOOTBALL_DATA_API_KEY environment
    variable -- never hardcode a key. If it is missing, prints the
    missing-key message and returns cleanly (no crash, no fetch).

    Otherwise fetches matches for the next 7 days (dateFrom = today,
    dateTo = today + 7 days) from football-data.org -- without an
    explicit date range the endpoint can return no scheduled matches
    at all. It prints the API status code, the total number of matches
    returned, and the first 10 scheduled matches (date / competition /
    home team / away team), then saves ALL returned matches to
    fixtures.json. No legs are priced in this mode yet.
    """
    api_key = _get_api_key_or_warn()
    if api_key is None:
        return

    today = datetime.date.today()
    date_from = today.isoformat()
    date_to = (today + datetime.timedelta(days=7)).isoformat()
    print(f"Fetching matches from {date_from} to {date_to}...")

    result = fetch_upcoming_matches(api_key, date_from, date_to, limit=10)
    if result is None:
        return
    status_code, all_matches, scheduled_first_10 = result

    print(f"API status code: {status_code}")
    print(f"Total matches returned: {len(all_matches)}")

    if not scheduled_first_10:
        print("No scheduled matches found.")

    for fixture in scheduled_first_10:
        print(
            f"{fixture['date']} | {fixture['competition']} | "
            f"{fixture['home_team']} vs {fixture['away_team']}"
        )

    with open(FIXTURES_FILE, "w", encoding="utf-8") as fixtures_file:
        json.dump(all_matches, fixtures_file, indent=2)
    print(f"Saved {len(all_matches)} match(es) to {FIXTURES_FILE}.")


def _get_api_key_or_warn():
    """Return FOOTBALL_DATA_API_KEY from the environment, or None.

    Prints the missing-key message when unset/blank. The key itself is
    never printed or hardcoded anywhere.
    """
    api_key = os.environ.get(API_KEY_ENV_VAR, "").strip()
    if not api_key:
        print(
            "Missing FOOTBALL_DATA_API_KEY. "
            "Set it first, then run again."
        )
        return None
    return api_key


def fetch_standings(api_key, competition_code):
    """Fetch one competition's standings from football-data.org v4.

    GET /v4/competitions/{code}/standings with the key in the
    X-Auth-Token header (standard library only).

    Returns (status_code, team_form_rows) where each row is
    {"team", "goals_for_per_game", "goals_against_per_game"} derived
    from the TOTAL table (see team_form_from_standings), or None if
    the request/response fails (a message is printed).
    """
    code = urllib.parse.quote(str(competition_code).strip().upper())
    url = FOOTBALL_DATA_STANDINGS_URL.format(code=code)
    request = urllib.request.Request(
        url,
        headers={
            "X-Auth-Token": api_key,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status_code = getattr(response, "status", None)
            if status_code is None and hasattr(response, "getcode"):
                status_code = response.getcode()
            raw_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        print(f"API status code: {exc.code}")
        print(
            f"Error: football-data.org request failed "
            f"(HTTP {exc.code}). Check your API key and competition code."
        )
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"Error: could not reach football-data.org ({exc}).")
        return None

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        print("Error: football-data.org returned invalid JSON.")
        return None

    return status_code, team_form_from_standings(data)


def team_form_from_standings(data):
    """Build team_form rows from a football-data.org standings response.

    Uses the TOTAL standings table (the first table whose type is
    "TOTAL"; falls back to the first table present):

        goals_for_per_game     = goalsFor / playedGames
        goals_against_per_game = goalsAgainst / playedGames

    rounded to 3 decimal places. A team with playedGames == 0 (or a
    missing/invalid value) gets 0.000 for both -- it is kept in the
    output and never crashes the calculation. Rows without a team
    name are skipped. Table order (league position) is preserved.
    """
    standings = data.get("standings") or []
    table = []
    for entry in standings:
        if str(entry.get("type") or "").upper() == "TOTAL":
            table = entry.get("table") or []
            break
    if not table and standings:
        table = standings[0].get("table") or []

    rows = []
    for row in table:
        team = (row.get("team") or {}).get("name") or ""
        team = str(team).strip()
        if not team:
            continue

        try:
            played = float(row.get("playedGames") or 0)
        except (TypeError, ValueError):
            played = 0.0

        if played <= 0:
            goals_for_per_game = 0.0
            goals_against_per_game = 0.0
        else:
            try:
                goals_for = float(row.get("goalsFor") or 0)
                goals_against = float(row.get("goalsAgainst") or 0)
            except (TypeError, ValueError):
                goals_for = 0.0
                goals_against = 0.0
            goals_for_per_game = round(goals_for / played, 3)
            goals_against_per_game = round(goals_against / played, 3)

        rows.append(
            {
                "team": team,
                "goals_for_per_game": goals_for_per_game,
                "goals_against_per_game": goals_against_per_game,
            }
        )
    return rows


def save_team_form(rows):
    """Overwrite team_form.csv with standings-derived form rows.

    Columns: team,goals_for_per_game,goals_against_per_game with the
    per-game values formatted to exactly 3 decimal places. This file
    is consumed by multi mode's estimator (load_team_form).
    """
    with open(TEAM_FORM_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=TEAM_FORM_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "team": row["team"],
                    "goals_for_per_game": (
                        f"{row['goals_for_per_game']:.3f}"
                    ),
                    "goals_against_per_game": (
                        f"{row['goals_against_per_game']:.3f}"
                    ),
                }
            )


def run_standings():
    """Standings mode (v7): build team_form.csv from automatic data.

    Asks for a competition code (default ELC, the Championship),
    fetches the standings table from football-data.org using the
    FOOTBALL_DATA_API_KEY environment variable (never hardcoded,
    never printed), calculates goals for/against per game for each
    team, prints the first 10 teams, and saves all teams to
    team_form.csv -- overwriting the previous file (which multi mode
    then reads). Teams with 0 played games get 0.000 instead of
    crashing. If no teams are returned, team_form.csv is left alone.
    """
    api_key = _get_api_key_or_warn()
    if api_key is None:
        return

    code = ask_text("Competition code", "ELC").strip().upper()
    if not code:
        code = "ELC"
    print(f"Fetching standings for {code}...")

    result = fetch_standings(api_key, code)
    if result is None:
        return
    status_code, rows = result

    print(f"API status code: {status_code}")
    print(f"Total teams returned: {len(rows)}")

    if not rows:
        print("No standings found. team_form.csv left unchanged.")
        return

    for position, row in enumerate(rows[:10], start=1):
        print(
            f"{position}. {row['team']} | "
            f"goals_for_per_game={row['goals_for_per_game']:.3f} | "
            f"goals_against_per_game={row['goals_against_per_game']:.3f}"
        )

    save_team_form(rows)
    print(f"Saved {len(rows)} team(s) to {TEAM_FORM_FILE}.")


def _fixture_team_name(fixture, flat_key, nested_key):
    """Team name from a fixture dict (normalized or raw API shape).

    fixtures.json written by api mode uses flat home_team/away_team
    strings; raw football-data.org matches use homeTeam/awayTeam
    objects. The name is returned exactly as stored (only surrounding
    whitespace is stripped) so it matches team_form.csv verbatim.
    """
    value = fixture.get(flat_key)
    if isinstance(value, dict):
        value = value.get("name")
    if not value:
        nested = fixture.get(nested_key) or {}
        value = nested.get("name") if isinstance(nested, dict) else None
    return str(value).strip() if value else ""


def load_fixtures():
    """Read fixtures.json; return a list of fixture dicts or None.

    Accepts the list written by api mode, or a raw API-style object
    with a "matches" key. Prints a clear message and returns None if
    the file is missing or invalid.
    """
    if not os.path.exists(FIXTURES_FILE):
        print(
            f"No {FIXTURES_FILE} found. "
            "Run api mode first to fetch fixtures."
        )
        return None
    try:
        with open(FIXTURES_FILE, encoding="utf-8") as fixtures_file:
            data = json.load(fixtures_file)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error: could not read {FIXTURES_FILE} ({exc}).")
        return None

    if isinstance(data, dict):
        data = data.get("matches") or []
    if not isinstance(data, list):
        print(f"Error: {FIXTURES_FILE} does not contain a list of matches.")
        return None
    return data


def _fixture_competition_name(fixture):
    """Competition name/code from a fixture dict (flat or raw API shape)."""
    competition = fixture.get("competition") or ""
    if isinstance(competition, dict):
        competition = (
            competition.get("name") or competition.get("code") or ""
        )
    return str(competition)


def prepare_matches(fixtures, competition_filter, count):
    """Write matches.csv from fixtures; return the prepared matches.

    Shared by CLI prepare mode and telegram_bot.py's /prepare.
    Filters fixtures by competition name (case-insensitive substring;
    blank filter = all competitions), takes the first `count`, copies
    home/away exactly as stored in the fixtures, and overwrites
    matches.csv with blank odds columns. Returns a list of
    {"home", "away", "competition", "date"} dicts, or [] when nothing
    matched (matches.csv is then left unchanged).
    """
    competition_filter = (competition_filter or "").strip()
    matched = []
    for fixture in fixtures or []:
        if not isinstance(fixture, dict):
            continue
        if competition_filter and competition_filter.lower() not in (
            _fixture_competition_name(fixture).lower()
        ):
            continue
        home = _fixture_team_name(fixture, "home_team", "homeTeam")
        away = _fixture_team_name(fixture, "away_team", "awayTeam")
        if not home or not away:
            continue
        matched.append((fixture, home, away))

    selected = matched[:count]
    if not selected:
        return []

    with open(MATCHES_FILE, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=MATCHES_FIELDS)
        writer.writeheader()
        for _fixture, home, away in selected:
            writer.writerow(
                {
                    "home": home,
                    "away": away,
                    "odds_over": "",
                    "odds_under": "",
                    "odds_exactly_2": "",
                }
            )

    return [
        {
            "home": home,
            "away": away,
            "competition": _fixture_competition_name(fixture),
            "date": fixture.get("date") or fixture.get("utcDate") or "",
        }
        for fixture, home, away in selected
    ]


def run_prepare():
    """Prepare mode (v8): build matches.csv from fixtures.json.

    Asks for a competition name filter (Championship is suggested;
    blank -- or "all" -- means every competition) and how many matches
    to prepare (default 10). Creates matches.csv -- overwriting any
    existing file -- with home/away copied from fixtures.json exactly
    as the API returned them (so the names match team_form.csv) and
    the odds columns left blank for manual entry. Multi mode skips
    blank-odds rows with a clear message until the odds are filled in.
    """
    fixtures = load_fixtures()
    if fixtures is None:
        return
    if not fixtures:
        print(f"No matches in {FIXTURES_FILE}. Run api mode first.")
        return

    competition_filter = _read_line(
        "Competition name filter [Championship] "
        "(blank = all competitions): "
    ).strip()
    if competition_filter.lower() in ("all", "*"):
        competition_filter = ""
    count = int(
        ask_float("How many matches to prepare", 10, minimum=0)
    )

    selected = prepare_matches(fixtures, competition_filter, count)
    if not selected:
        filter_text = (
            f" for '{competition_filter}'" if competition_filter else ""
        )
        print(
            f"No matches found{filter_text}. "
            f"{MATCHES_FILE} left unchanged."
        )
        return

    print(f"Prepared {len(selected)} match(es) in {MATCHES_FILE}:")
    for number, match in enumerate(selected, start=1):
        suffix = (
            f" ({match['competition']})" if match["competition"] else ""
        )
        print(f"{number}. {match['home']} vs {match['away']}{suffix}")
    print(
        "Now fill odds_over, odds_under and odds_exactly_2 "
        "in matches.csv, then run multi mode."
    )


def main():
    # If matches.csv, leg_log.csv or fixtures.json exists, let the user
    # pick the mode (Enter = multi). If none exists, run single as before.
    if (
        os.path.exists(MATCHES_FILE)
        or os.path.exists(LOG_FILE)
        or os.path.exists(FIXTURES_FILE)
    ):
        mode = ask_mode()
        if mode == "report":
            run_report()
            return
        if mode == "api":
            run_api()
            return
        if mode == "standings":
            run_standings()
            return
        if mode == "prepare":
            run_prepare()
            return
        if mode == "results":
            run_results()
            return
        if mode == "multi":
            run_multi()
            return
    run_single()


if __name__ == "__main__":
    main()
