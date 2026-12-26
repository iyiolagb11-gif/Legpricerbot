"""
main.py -- GB Leg Pricer mini-app backend (FastAPI).

Run locally (from this backend/ folder):

    pip install -r requirements.txt
    uvicorn main:app --reload

Endpoints:
    GET  /health     {"status": "ok"}
    GET  /fixtures   sample fixtures (frontend/sample_data.json) --
                     real football-data.org data replaces this later
                     without touching the frontend contract.
    POST /price-leg  price one leg from probability+odds, or from
                     home_xg/away_xg + market + odds.
    POST /build-slip combined slip maths / GB Rules slip building.

Secrets (not needed for v1 sample data): FOOTBALL_DATA_API_KEY and
TELEGRAM_BOT_TOKEN are read from the environment only when real API
data is wired in -- never hardcode them here.
"""

import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

import pricing

app = FastAPI(title="GB Leg Pricer API")

# Local dev: the static frontend may be served from another localhost
# port. Tighten this before any public deployment.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

SAMPLE_DATA_PATH = (
    Path(__file__).resolve().parent.parent / "frontend" / "sample_data.json"
)


def _load_sample_data():
    with open(SAMPLE_DATA_PATH, encoding="utf-8") as f:
        return json.load(f)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/fixtures")
def fixtures():
    if not SAMPLE_DATA_PATH.exists():
        raise HTTPException(status_code=500, detail="sample_data.json missing")
    return _load_sample_data()


@app.post("/price-leg")
def price_leg(body: dict):
    """Price one leg.

    Direct:        {"probability": 0.62, "odds": 1.75}
    From xG:       {"home_xg": 1.7, "away_xg": 1.2,
                    "market": "over15", "odds": 1.35}
    """
    odds = body.get("odds")
    if odds is None:
        raise HTTPException(status_code=422, detail="odds is required")
    try:
        odds = float(odds)
        if body.get("probability") is not None:
            probability = float(body["probability"])
        else:
            market = body.get("market", "over15")
            probability = pricing.model_probability(
                market,
                float(body["home_xg"]),
                float(body["away_xg"]),
            )
        return pricing.price_leg(probability, odds)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/build-slip")
def build_slip(body: dict):
    """Combined slip maths, or GB Rules building from candidates.

    Combined only:  {"legs": [{"probability": ..., "odds": ...}, ...],
                     "bankroll": 10000}
    GB Rules build: {"candidates": [...], "count": 3} or
                    {"candidates": [...], "target_odds": 5.0}
    """
    bankroll = float(body.get("bankroll", 10000))
    try:
        if body.get("candidates") is not None:
            return pricing.build_slip(
                body["candidates"],
                count=body.get("count"),
                target_odds=body.get("target_odds"),
                bankroll=bankroll,
            )
        legs = body.get("legs") or []
        combined = pricing.combined_slip(legs)
        return {
            **combined,
            "stake": pricing.stake_suggestion(
                bankroll, combined["slip_edge"]
            ),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
