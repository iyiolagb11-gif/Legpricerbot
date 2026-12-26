"""
main.py -- GB Leg Pricer mini-app backend (FastAPI, v2 live data).

Run locally (from this backend/ folder):

    pip install -r requirements.txt
    uvicorn main:app --reload

Endpoints:
    GET  /health
    GET  /fixtures?date=YYYY-MM-DD   real football-data.org fixtures
    GET  /legs?date=YYYY-MM-DD       priced legs (odds may be null ->
                                      verdict "needs odds")
    POST /price-leg                  one leg from probability+odds,
                                      or home_xg/away_xg + market
                                      (odds optional -> "needs odds")
    POST /build-slip                 combined maths / GB Rules build
    POST /slips                      save a slip for live tracking
    GET  /live?slip_id=...           live leg health + slip advice
    POST /log                        append finished legs to results log
    GET  /log                        entries + calibration summary

Secrets come from environment variables only (FOOTBALL_DATA_API_KEY,
ODDS_API_KEY) -- never hardcoded, never sent to the frontend. API
responses are cached for 10 minutes to respect rate limits. When the
football-data key is missing, /fixtures and /legs return a clear
"Connect API key to load live fixtures" error -- never fake fixtures.
The frontend is also served at /app when present (same-origin deploy).
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, timedelta, datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

import pricing

app = FastAPI(title="GB Leg Pricer API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"
RESULTS_LOG_PATH = BASE_DIR / "results_log.json"
FOOTBALL_DATA_BASE = "https://api.football-data.org/v4"
COMPETITION_CODES = "PL,ELC,PD,SA,BL1,FL1,DED,PPL,CL"
CACHE_TTL_SECONDS = 600
_cache = {}
_slips = {}


def _football_key():
    return os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()


def _odds_key():
    return os.environ.get("ODDS_API_KEY", "").strip()


class FootballApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _http_get_json(url, headers=None, timeout=30):
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def _football_get(api_key, path_query):
    """Cached GET on football-data.org v4. Raises FootballApiError."""
    cache_key = path_query
    now = time.time()
    cached = _cache.get(cache_key)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    url = f"{FOOTBALL_DATA_BASE}{path_query}"
    try:
        status, data = _http_get_json(
            url, headers={"X-Auth-Token": api_key, "Accept": "application/json"}
        )
    except urllib.error.HTTPError as exc:
        raise FootballApiError(
            exc.code, f"football-data.org returned HTTP {exc.code}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FootballApiError(502, f"Could not reach football-data.org ({exc})") from exc
    _cache[cache_key] = (now, data)
    return data


def _fetch_matches_window(api_key, date_from, date_to):
    query = urllib.parse.urlencode(
        {
            "dateFrom": date_from.isoformat(),
            "dateTo": date_to.isoformat(),
            "competitions": COMPETITION_CODES,
        }
    )
    data = _football_get(api_key, f"/matches?{query}")
    return data.get("matches") or []


def _score(raw):
    score = (raw.get("score") or {}).get("fullTime") or {}
    home, away = score.get("home"), score.get("away")
    if home is None or away is None:
        return None
    return {"home": int(home), "away": int(away)}


def _compute_forms(raw_matches):
    """Per-competition, per-team goals for/against from finished matches.

    Returns {competition_name: {"league_avg": float, "teams": {name:
    {"gf5", "ga5", "gf10", "ga10", "played"}}}} using each team's
    most recent finished matches (last 5 and last 10).
    """
    finished = [
        m for m in raw_matches
        if m.get("status") in ("FINISHED", "AWARDED") and _score(m)
    ]
    finished.sort(key=lambda m: m.get("utcDate") or "")
    by_competition = {}
    for match in finished:
        comp = (match.get("competition") or {}).get("name") or "League"
        by_competition.setdefault(comp, []).append(match)

    forms = {}
    global_goals = sum(
        _score(m)["home"] + _score(m)["away"] for m in finished
    )
    global_avg = global_goals / (2 * len(finished)) if finished else 1.35

    for comp_name, matches in by_competition.items():
        total_goals = sum(
            _score(m)["home"] + _score(m)["away"] for m in matches
        )
        league_avg = (
            total_goals / (2 * len(matches)) if matches else global_avg
        )
        per_team = {}
        for match in matches:
            score = _score(match)
            home = (match.get("homeTeam") or {}).get("name") or ""
            away = (match.get("awayTeam") or {}).get("name") or ""
            for team, gf, ga in (
                (home, score["home"], score["away"]),
                (away, score["away"], score["home"]),
            ):
                if team:
                    per_team.setdefault(team, []).append((gf, ga))
        teams = {}
        for team, games in per_team.items():
            recent = games[-10:]
            last5 = recent[-5:]
            teams[team] = {
                "gf5": round(sum(g for g, _ in last5) / len(last5), 3),
                "ga5": round(sum(a for _, a in last5) / len(last5), 3),
                "gf10": round(sum(g for g, _ in recent) / len(recent), 3),
                "ga10": round(sum(a for _, a in recent) / len(recent), 3),
                "played": len(recent),
            }
        forms[comp_name] = {
            "league_avg": round(league_avg, 3),
            "teams": teams,
        }
    return forms, round(global_avg, 3)


def _estimate_xg(home_name, away_name, comp_form, global_avg):
    """Attack/defence xG estimate vs league average (inputs returned)."""
    league_avg = comp_form["league_avg"] if comp_form else global_avg
    teams = comp_form["teams"] if comp_form else {}

    def factors(name):
        form = teams.get(name)
        if not form:
            return 1.0, 1.0, None
        return form["gf10"] / league_avg, form["ga10"] / league_avg, form

    home_attack, home_defence, home_form = factors(home_name)
    away_attack, away_defence, away_form = factors(away_name)
    home_xg = round(home_attack * away_defence * league_avg * 1.10, 3)
    away_xg = round(away_attack * home_defence * league_avg * 0.90, 3)
    return home_xg, away_xg, home_form, away_form, league_avg


class OddsProvider:
    """Odds source interface. Implementations return
    {normalized_match_key: {market_key: {"odds", "source", "time"}}}."""

    def get_odds(self, matches):
        return {}


class ManualOddsProvider(OddsProvider):
    """No server-side odds: UI manual entry fills odds per leg."""

    def get_odds(self, matches):
        return {}


class OddsApiProvider(OddsProvider):
    """the-odds-api.com totals (Over 1.5 / Over 2.5) when a key is set.

    Best-effort mapping by team names; any failure disables cleanly
    (returns {}) so legs simply show "needs odds" for manual entry.
    Never invents odds.
    """

    def get_odds(self, matches):
        api_key = _odds_key()
        if not api_key:
            return {}
        try:
            query = urllib.parse.urlencode(
                {
                    "apiKey": api_key,
                    "regions": "eu",
                    "markets": "totals",
                    "oddsFormat": "decimal",
                }
            )
            url = f"https://api.the-odds-api.com/v4/sports/soccer/odds/?{query}"
            _status, events = _http_get_json(url, timeout=20)
        except Exception:
            return {}
        wanted = {
            _normalize_team(m["home"]) + "|" + _normalize_team(m["away"]): m
            for m in matches
        }
        now = datetime.now(timezone.utc).isoformat()
        result = {}
        for event in events if isinstance(events, list) else []:
            home = _normalize_team(event.get("home_team") or "")
            away = _normalize_team(event.get("away_team") or "")
            key = home + "|" + away
            if key not in wanted and away + "|" + home not in wanted:
                continue
            markets = {}
            for bookmaker in event.get("bookmakers") or []:
                for market in bookmaker.get("markets") or []:
                    if market.get("key") != "totals":
                        continue
                    for outcome in market.get("outcomes") or []:
                        point = outcome.get("point")
                        name = str(outcome.get("name") or "").lower()
                        price = outcome.get("price")
                        if name != "over" or price is None:
                            continue
                        if float(point) == 1.5:
                            markets.setdefault(
                                "over15",
                                {"odds": float(price), "source": "odds_api",
                                 "time": now},
                            )
                        elif float(point) == 2.5:
                            markets.setdefault(
                                "over25",
                                {"odds": float(price), "source": "odds_api",
                                 "time": now},
                            )
            if markets:
                result[key] = markets
        return result


def _normalize_team(name):
    return " ".join(str(name or "").strip().lower().split())


def _odds_provider():
    return OddsApiProvider() if _odds_key() else ManualOddsProvider()


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _day_key(match_date, today):
    delta = (match_date - today).days
    return {0: "today", -1: "yesterday", 1: "tomorrow"}.get(delta, "today")


def _load_live_fixtures(requested_date):
    """Real fixtures for a date with form/xG and provider odds filled."""
    api_key = _football_key()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "missing_api_key",
                "message": "Connect API key to load live fixtures",
            },
        )
    today = date.today()
    try:
        raw_today = _fetch_matches_window(api_key, requested_date, requested_date)
        try:
            raw_recent = _fetch_matches_window(
                api_key, today - timedelta(days=90), today
            )
            forms, global_avg = _compute_forms(raw_recent)
        except FootballApiError:
            forms, global_avg = {}, 1.35
    except FootballApiError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error": "football_data_error",
                "message": f"Live fixtures unavailable: {exc.message}",
            },
        ) from exc

    provider = _odds_provider()
    matches = []
    for raw in raw_today:
        comp_name = (raw.get("competition") or {}).get("name") or "League"
        match_date = _parse_date((raw.get("utcDate") or "")[:10]) or requested_date
        home = (raw.get("homeTeam") or {}).get("name") or ""
        away = (raw.get("awayTeam") or {}).get("name") or ""
        comp_form = forms.get(comp_name)
        home_xg, away_xg, home_form, away_form, league_avg = _estimate_xg(
            home, away, comp_form, global_avg
        )
        matches.append(
            {
                "id": str(raw.get("id")),
                "day": _day_key(match_date, today),
                "league": comp_name,
                "kickoff": (raw.get("utcDate") or "")[11:16],
                "date": match_date.isoformat(),
                "dateLabel": match_date.strftime("%a %d %b"),
                "home": home,
                "away": away,
                "status": raw.get("status") or "",
                "minute": raw.get("minute"),
                "score": _score(raw),
                "home_xg": home_xg,
                "away_xg": away_xg,
                "home_form": home_form,
                "away_form": away_form,
                "form_inputs": {"league_avg": league_avg},
                "markets": {},
            }
        )

    try:
        odds_map = provider.get_odds(matches)
    except Exception:
        odds_map = {}
    for match in matches:
        key = _normalize_team(match["home"]) + "|" + _normalize_team(match["away"])
        found = odds_map.get(key) or {}
        for market_key in pricing.MARKET_DISPLAY_NAMES:
            entry = found.get(market_key)
            match["markets"][market_key] = (
                entry
                if entry
                else {"odds": None, "source": "manual", "time": None}
            )
    return matches


def _priced_legs_for_date(requested_date):
    matches = _load_live_fixtures(requested_date)
    legs = []
    for match in matches:
        over15_edge = None
        priced_by_market = {}
        for market_key in pricing.MARKET_DISPLAY_NAMES:
            probability = pricing.model_probability(
                market_key, match["home_xg"], match["away_xg"]
            )
            entry = match["markets"][market_key]
            odds = entry.get("odds")
            if odds is not None:
                priced = pricing.price_leg(probability, float(odds))
                if market_key == "over15":
                    over15_edge = priced["edge"]
                priced_by_market[market_key] = priced
            else:
                priced_by_market[market_key] = {
                    "probability": round(probability, 4),
                    "odds": None,
                    "fair_price": round(1 / probability, 4) if probability else None,
                    "break_even": None,
                    "edge": None,
                    "verdict": "needs odds",
                    "reason": "Needs odds - enter odds to price this leg.",
                }
        for market_key, priced in priced_by_market.items():
            leg = {
                "match_id": match["id"],
                "match": f"{match['home']} vs {match['away']}",
                "league": match["league"],
                "day": match["day"],
                "kickoff": match["kickoff"],
                "date": match["date"],
                "market_key": market_key,
                "market": pricing.MARKET_DISPLAY_NAMES[market_key],
                **priced,
                "odds_source": match["markets"][market_key].get("source"),
                "odds_time": match["markets"][market_key].get("time"),
                "principles": pricing.evaluate_principles(
                    {**priced, "market_key": market_key},
                    {"over15_edge": over15_edge},
                ),
            }
            legs.append(leg)
    return legs


@app.get("/health")
def health():
    return {
        "status": "ok",
        "api_key_configured": bool(_football_key()),
        "odds_api_configured": bool(_odds_key()),
    }


@app.get("/fixtures")
def fixtures(date_: str = Query(default=None, alias="date")):
    requested = _parse_date(date_) if date_ else date.today()
    if requested is None:
        raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD")
    matches = _load_live_fixtures(requested)
    return {
        "sample": False,
        "live": True,
        "date": requested.isoformat(),
        "leagues": sorted({m["league"] for m in matches}),
        "matches": matches,
    }


@app.get("/legs")
def legs(date_: str = Query(default=None, alias="date")):
    requested = _parse_date(date_) if date_ else date.today()
    if requested is None:
        raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD")
    return {"date": requested.isoformat(), "legs": _priced_legs_for_date(requested)}


@app.post("/price-leg")
def price_leg(body: dict):
    """Price one leg.

    Direct:        {"probability": 0.62, "odds": 1.75}
    From xG:       {"home_xg": 1.7, "away_xg": 1.2, "market": "over15",
                    "odds": 1.35}   (odds optional -> "needs odds")
    """
    try:
        if body.get("probability") is not None:
            probability = float(body["probability"])
        else:
            probability = pricing.model_probability(
                body.get("market", "over15"),
                float(body["home_xg"]),
                float(body["away_xg"]),
            )
        if body.get("odds") is None:
            return {
                "probability": round(probability, 4),
                "odds": None,
                "fair_price": round(1 / probability, 4) if probability else None,
                "break_even": None,
                "edge": None,
                "verdict": "needs odds",
                "reason": "Needs odds - enter odds to price this leg.",
            }
        return pricing.price_leg(probability, float(body["odds"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/build-slip")
def build_slip(body: dict):
    bankroll = float(body.get("bankroll", 10000))
    mode = body.get("mode", "main")
    try:
        if body.get("candidates") is not None:
            return pricing.build_slip(
                body["candidates"],
                count=body.get("count"),
                target_odds=body.get("target_odds"),
                bankroll=bankroll,
                mode=mode,
            )
        legs = body.get("legs") or []
        combined = pricing.combined_slip(legs)
        return {
            **combined,
            "stake": pricing.stake_suggestion(
                bankroll, combined["slip_edge"], mode=mode
            ),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/slips")
def create_slip(body: dict):
    legs = body.get("legs") or []
    slip_id = uuid.uuid4().hex[:12]
    _slips[slip_id] = {"id": slip_id, "legs": legs}
    return {"slip_id": slip_id, "legs": len(legs)}


@app.get("/live")
def live(slip_id: str = None):
    slip = _slips.get(slip_id or "")
    if not slip:
        raise HTTPException(status_code=404, detail="Unknown slip_id")
    api_key = _football_key()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "missing_api_key",
                "message": "Connect API key to load live fixtures",
            },
        )
    today = date.today()
    try:
        raw = _fetch_matches_window(
            api_key, today - timedelta(days=1), today + timedelta(days=1)
        )
    except FootballApiError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error": "football_data_error",
                "message": f"Live scores unavailable: {exc.message}",
            },
        ) from exc
    by_id = {str(m.get("id")): m for m in raw}

    leg_states = []
    for leg in slip["legs"]:
        raw_match = by_id.get(str(leg.get("match_id")))
        if raw_match is None:
            leg_states.append({
                **leg,
                "state": "not_found",
                "minute": None,
                "score": None,
                "detail": "Match not found in live window.",
            })
            continue
        score = _score(raw_match)
        status = raw_match.get("status") or ""
        finished = status in ("FINISHED", "AWARDED")
        home_goals = score["home"] if score else 0
        away_goals = score["away"] if score else 0
        state = pricing.leg_health(
            leg.get("market_key", "over15"),
            raw_match.get("minute") or 0,
            home_goals,
            away_goals,
            finished=finished,
        )
        if status in ("SCHEDULED", "TIMED"):
            state = "scheduled"
        leg_states.append({
            **leg,
            "state": state,
            "minute": raw_match.get("minute"),
            "status": status,
            "score": score,
            "detail": (
                f"{home_goals}-{away_goals} at {raw_match.get('minute') or 0}'"
                if score and not finished
                else (f"Full time {home_goals}-{away_goals}" if finished
                      else "Not started")
            ),
        })

    advice = pricing.slip_advice([
        {**l, "match": l.get("match", ""), "market": l.get("market", "")}
        for l in leg_states if l["state"] != "not_found"
    ])
    return {"slip_id": slip_id, "legs": leg_states, "advice": advice}


def _load_log_entries():
    if not RESULTS_LOG_PATH.exists():
        return []
    try:
        data = json.loads(RESULTS_LOG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


@app.post("/log")
def post_log(body: dict):
    entries = body.get("legs") or []
    cleaned = []
    for entry in entries:
        outcome = str(entry.get("outcome") or "").strip().lower()
        if outcome not in ("win", "loss"):
            raise HTTPException(
                status_code=422, detail="each leg needs outcome win/loss")
        cleaned.append({
            "match": entry.get("match", ""),
            "market": entry.get("market", ""),
            "market_key": entry.get("market_key", ""),
            "probability": float(entry.get("probability", 0)),
            "odds": entry.get("odds"),
            "edge": entry.get("edge"),
            "outcome": outcome,
            "logged_at": datetime.now(timezone.utc).isoformat(),
        })
    all_entries = _load_log_entries() + cleaned
    RESULTS_LOG_PATH.write_text(
        json.dumps(all_entries, indent=2), encoding="utf-8")
    return {"saved": len(cleaned), "total": len(all_entries)}


@app.get("/log")
def get_log():
    entries = _load_log_entries()
    return {
        "entries": entries,
        "calibration": pricing.calibration_summary(entries),
    }


# Serve the static frontend at /app when present (same-origin deploy).
if FRONTEND_DIR.exists():
    app.mount("/app", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
