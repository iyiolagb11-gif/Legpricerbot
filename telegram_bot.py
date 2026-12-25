"""
telegram_bot.py -- Telegram wrapper around leg_pricer.py.

Reads a Telegram bot token from the TELEGRAM_BOT_TOKEN environment
variable (never hardcode or print it) and long-polls the Telegram Bot
API getUpdates method using only the Python standard library
(urllib.request, json, os, time). All football logic is reused from
leg_pricer.py by import -- CLI modes there are unchanged.

Commands:
    /start     explain the commands
    /today     fetch next-7-days fixtures, reply with first 10 matches
    /standings fetch Championship standings, save team_form.csv,
               reply with the top 10 form teams
    /prepare   prepare 10 Championship matches into matches.csv and
               ask the user to fill in the odds
    /odds      save matches.csv from CSV rows sent in the message:
               /odds then one home,away,odds_over,odds_under,
               odds_exactly_2 row per line (exactly-2 may be blank);
               all rows are validated before anything is saved
    /price     price matches.csv + team_form.csv, reply with the
               ranked table text and slip summary
    /pricejson send odds rows like /odds and get a clean JSON list
               of priced legs (tool-calling style; nothing is saved,
               staked or bet -- human approval only)
    /results   fill blank leg_log.csv results/profit from finished
               matches (existing results never overwritten)
    /report    reply with the calibration report from leg_log.csv

Any other message gets a short hint listing the commands. The
football-data.org key (FOOTBALL_DATA_API_KEY) is also read from the
environment by leg_pricer.py for /today and /standings -- never
hardcoded or printed here either.

Run:
    set TELEGRAM_BOT_TOKEN=...        (Windows CMD)
    $env:TELEGRAM_BOT_TOKEN = "..."   (PowerShell)
    python telegram_bot.py
"""

import json
import os
import time
import urllib.request

import bankroll_guardrails as guardrails
import leg_pricer as lp

TELEGRAM_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
MISSING_TOKEN_MESSAGE = (
    "Missing TELEGRAM_BOT_TOKEN. Set it first, then run again."
)
MISSING_FOOTBALL_KEY_MESSAGE = (
    "Missing FOOTBALL_DATA_API_KEY. Set it first, then run again."
)
UNKNOWN_MESSAGE = (
    "Use /today, /standings, /prepare, /odds, /price, "
    "/pricejson, /stake, /results or /report."
)
TELEGRAM_MESSAGE_LIMIT = 3500


def _safe(text, token):
    """Error text with the bot token scrubbed out (never log secrets)."""
    text = str(text)
    if token:
        text = text.replace(token, "***")
    return text


def football_api_key():
    """FOOTBALL_DATA_API_KEY from the environment ('' when unset)."""
    return os.environ.get(lp.API_KEY_ENV_VAR, "").strip()


# --- Telegram Bot API (urllib.request + json only) -----------------------

def api_call(token, method, params=None, payload=None, timeout=40):
    """Call a Telegram Bot API method; return the decoded JSON dict.

    GET-style params (offset/timeout for getUpdates) go in the query
    string; payloads (sendMessage) are sent as a JSON POST body.
    The URL embeds the token, so callers must never print it -- use
    _safe() on any error text.
    """
    url = f"https://api.telegram.org/bot{token}/{method}"
    if params:
        query = "&".join(
            f"{key}={value}" for key, value in params.items()
        )
        url = f"{url}?{query}"

    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def split_message(text, limit=TELEGRAM_MESSAGE_LIMIT):
    """Split long text into <=limit-char chunks on line boundaries."""
    chunks = []
    current = ""
    for line in str(text).splitlines() or [""]:
        if len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
        if current and len(current) + 1 + len(line) > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current or not chunks:
        chunks.append(current)
    return chunks


def send_message(token, chat_id, text):
    """Send plain-text message(s), splitting long text if needed."""
    for chunk in split_message(text):
        api_call(
            token,
            "sendMessage",
            payload={"chat_id": chat_id, "text": chunk},
        )


# --- Commands (reuse leg_pricer.py logic) --------------------------------

def command_start():
    return (
        "Football Over 1.5 leg pricer bot.\n"
        "Commands:\n"
        "/today - next 7 days fixtures (first 10)\n"
        "/standings - Championship form table (top 10)\n"
        "/prepare - build matches.csv with 10 Championship matches\n"
        "/odds - send odds CSV rows to save matches.csv\n"
        "/pricejson - send odds rows, get a clean JSON price list\n"
        "/results - fill blank leg_log results from finished matches\n"
        "/stake - capped stake suggestion: /stake bankroll probability odds\n"
        "/price - rank matches.csv legs and show the slip\n"
        "/report - calibration report from leg_log.csv"
    )


def command_today():
    api_key = football_api_key()
    if not api_key:
        return MISSING_FOOTBALL_KEY_MESSAGE

    today = lp.datetime.date.today()
    date_from = today.isoformat()
    date_to = (today + lp.datetime.timedelta(days=7)).isoformat()
    result = lp.fetch_upcoming_matches(
        api_key, date_from, date_to, limit=10
    )
    if result is None:
        return (
            "Could not fetch fixtures. "
            "Check FOOTBALL_DATA_API_KEY and try again."
        )
    _status_code, all_matches, scheduled_first_10 = result

    with open(lp.FIXTURES_FILE, "w", encoding="utf-8") as f:
        json.dump(all_matches, f, indent=2)

    if not scheduled_first_10:
        return "No scheduled matches found in the next 7 days."
    lines = ["Upcoming matches (first 10 scheduled):"]
    for fixture in scheduled_first_10:
        lines.append(
            f"{fixture['date']} | {fixture['competition']} | "
            f"{fixture['home_team']} vs {fixture['away_team']}"
        )
    return "\n".join(lines)


def command_standings():
    api_key = football_api_key()
    if not api_key:
        return MISSING_FOOTBALL_KEY_MESSAGE

    result = lp.fetch_standings(api_key, "ELC")
    if result is None:
        return (
            "Could not fetch Championship standings. "
            "Check FOOTBALL_DATA_API_KEY and try again."
        )
    _status_code, rows = result
    if not rows:
        return "No standings found for Championship (ELC)."

    lp.save_team_form(rows)
    lines = ["Top 10 Championship form (saved to team_form.csv):"]
    for number, row in enumerate(rows[:10], start=1):
        lines.append(
            f"{number}. {row['team']} | "
            f"GF {row['goals_for_per_game']:.3f} | "
            f"GA {row['goals_against_per_game']:.3f}"
        )
    return "\n".join(lines)


def command_prepare():
    if not os.path.exists(lp.FIXTURES_FILE):
        return "No fixtures.json yet. Send /today first."
    fixtures = lp.load_fixtures()
    if not fixtures:
        return "No fixtures.json yet. Send /today first."

    selected = lp.prepare_matches(fixtures, "Championship", 10)
    if not selected:
        return (
            "No Championship matches in fixtures.json. "
            "Send /today to refresh fixtures."
        )

    lines = [f"Prepared {len(selected)} match(es) in matches.csv:"]
    for number, match in enumerate(selected, start=1):
        lines.append(f"{number}. {match['home']} vs {match['away']}")
    lines.append(
        "Now fill odds_over, odds_under and odds_exactly_2 "
        "in matches.csv, then send /price."
    )
    return "\n".join(lines)


def command_price():
    if not os.path.exists(lp.MATCHES_FILE):
        return "No matches.csv yet. Send /prepare first."

    results, _consider, slip = lp.price_matches_from_files()
    if not results:
        return (
            "No matches could be priced. Fill odds in matches.csv "
            "(blank odds rows are skipped) and check team names "
            "match team_form.csv, then try /price again."
        )

    lines = ["Ranked Over 1.5 legs:"]
    for rank, result in enumerate(results, start=1):
        lines.append(
            f"{rank}. {result['match']} | "
            f"prob {result['final_probability']:.4f} | "
            f"odds {result['bookmaker_odds']:.2f} | "
            f"edge {result['edge']:+.4f} | {result['decision']}"
        )

    if slip:
        lines.append("")
        lines.append("Slip:")
        lines.append(f"legs: {slip['legs']}")
        lines.append(f"combined_odds: {slip['combined_odds']:.4f}")
        lines.append(
            f"combined_probability: {slip['combined_probability']:.4f}"
        )
        lines.append(
            f"break_even_probability: "
            f"{slip['break_even_probability']:.4f}"
        )
        lines.append(f"slip_edge: {slip['slip_edge']:+.4f}")
        lines.append(f"recommendation: {slip['recommendation']}")
    else:
        lines.append("No slip. No strong legs. Do not force a ticket.")
    return "\n".join(lines)


def command_report():
    lines = lp.report_lines()
    return "\n".join(lines) if lines else "No logged legs yet."


def _parse_odds_row(raw_line):
    """Validate one /odds CSV row; return (row_dict, error_message).

    Row shape (no header): home,away,odds_over,odds_under,odds_exactly_2
    Exactly 5 columns are required. odds_over and odds_under must be
    numbers above 1.0; odds_exactly_2 may be blank, but when present
    must also be a number above 1.0. On success error_message is None.
    """
    fields = [field.strip() for field in raw_line.split(",")]
    if len(fields) != 5:
        return None, f"expected 5 columns, got {len(fields)}"
    home, away, odds_over, odds_under, odds_exactly_2 = fields
    if not home or not away:
        return None, "home and away must not be blank"

    for name, value in (
        ("odds_over", odds_over),
        ("odds_under", odds_under),
    ):
        if not value:
            return None, f"{name} must not be blank"
        try:
            number = float(value)
        except ValueError:
            return None, f"{name} is not a number: {value!r}"
        if number <= 1.0:
            return None, f"{name} must be above 1.0: {value!r}"

    if odds_exactly_2:
        try:
            number = float(odds_exactly_2)
        except ValueError:
            return None, (
                f"odds_exactly_2 is not a number: {odds_exactly_2!r}"
            )
        if number <= 1.0:
            return None, (
                f"odds_exactly_2 must be above 1.0: {odds_exactly_2!r}"
            )

    row = {
        "home": home,
        "away": away,
        "odds_over": odds_over,
        "odds_under": odds_under,
        "odds_exactly_2": odds_exactly_2,
    }
    return row, None


def command_odds(text):
    """Handle /odds: validate CSV rows, then save them to matches.csv.

    The message is the /odds command followed by one
    home,away,odds_over,odds_under,odds_exactly_2 row per line (no
    header). Every row is validated first -- if any row is invalid,
    the bad line and reason are replied and matches.csv is NOT
    overwritten. Only when all rows pass are they saved (with the
    header) to matches.csv.
    """
    data_lines = [
        line.strip()
        for line in text.splitlines()[1:]
        if line.strip()
    ]
    if not data_lines:
        return (
            "Usage:\n"
            "/odds\n"
            "home,away,odds_over,odds_under,odds_exactly_2\n"
            "One match per line; odds_exactly_2 may be blank."
        )

    rows = []
    for number, raw_line in enumerate(data_lines, start=1):
        row, error = _parse_odds_row(raw_line)
        if error:
            return (
                f"Invalid odds line {number}: {raw_line}\n"
                f"Reason: {error}\n"
                "Nothing saved. Fix the line and send /odds again."
            )
        rows.append(row)

    with open(lp.MATCHES_FILE, "w", newline="", encoding="utf-8") as f:
        writer = lp.csv.DictWriter(f, fieldnames=lp.MATCHES_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return f"Saved {len(rows)} odds rows. Now send /price."


def _parse_pricejson_row(raw_line):
    """Parse one /pricejson row in old or new format.

    Old format: home,away,odds_over,odds_under,odds_exactly_2
    validated by _parse_odds_row(). New format:
    home,away,market,odds,odds_opposite where market is one of
    lp.SUPPORTED_MARKETS (over15, over25, btts, home_draw_over15,
    draw_away_over15); odds must be > 1.0 and odds_opposite blank or
    > 1.0. A row is new-format when its 3rd field is a supported
    market key, old-format otherwise.

    Returns (kind, row, error) with kind "old"/"market"/None.
    """
    fields = [field.strip() for field in raw_line.split(",")]
    if len(fields) != 5:
        return None, None, f"expected 5 columns, got {len(fields)}"

    market_key = fields[2].lower()
    if market_key not in lp.SUPPORTED_MARKETS:
        row, error = _parse_odds_row(raw_line)
        return ("old" if row else None), row, error

    home, away, _market, odds, odds_opposite = fields
    if not home or not away:
        return None, None, "home and away must not be blank"
    if not odds:
        return None, None, "odds must not be blank"
    try:
        odds_value = float(odds)
    except ValueError:
        return None, None, f"odds is not a number: {odds!r}"
    if odds_value <= 1.0:
        return None, None, f"odds must be above 1.0: {odds!r}"
    if odds_opposite:
        try:
            opposite_value = float(odds_opposite)
        except ValueError:
            return None, None, (
                f"odds_opposite is not a number: {odds_opposite!r}"
            )
        if opposite_value <= 1.0:
            return None, None, (
                f"odds_opposite must be above 1.0: {odds_opposite!r}"
            )
    row = {
        "home": home,
        "away": away,
        "market": market_key,
        "odds": odds,
        "odds_opposite": odds_opposite,
    }
    return "market", row, None


def command_pricejson(text):
    """Handle /pricejson: validate odds rows, reply with clean JSON.

    Same row format and validation as /odds, but nothing is saved:
    valid rows are priced immediately with leg_pricer.build_result()
    (xG estimated from team_form.csv, teams matched case-insensitively
    as in multi mode) and the reply is a JSON list where each item has
    exactly: match, market, model_probability, market_probability,
    final_probability, fair_price, bookmaker_odds, edge, decision,
    reason. Decision is "consider" only when edge > 0.03 (the existing
    leg_pricer threshold); reason is one short plain-English sentence.
    This is pricing information only -- no staking, no bets, human
    approval only.
    """
    data_lines = [
        line.strip()
        for line in text.splitlines()[1:]
        if line.strip()
    ]
    if not data_lines:
        return (
            "Usage:\n"
            "/pricejson\n"
            "home,away,odds_over,odds_under,odds_exactly_2\n"
            "One match per line; odds_exactly_2 may be blank."
        )

    rows = []
    for number, raw_line in enumerate(data_lines, start=1):
        kind, row, error = _parse_pricejson_row(raw_line)
        if error:
            return (
                f"Invalid odds line {number}: {raw_line}\n"
                f"Reason: {error}\n"
                "Nothing saved and nothing priced. "
                "Fix the line and send /pricejson again."
            )
        rows.append((kind, row))

    team_form = lp.load_team_form()
    items = []
    for kind, row in rows:
        home_form = team_form.get(row["home"].lower())
        away_form = team_form.get(row["away"].lower())
        for team, form in (
            (row["home"], home_form),
            (row["away"], away_form),
        ):
            if form is None:
                return (
                    f"Team not found in team_form.csv: {team}\n"
                    "Nothing priced. Run /standings first."
                )

        home_xg, away_xg = lp.estimate_expected_goals(
            home_form, away_form
        )
        if kind == "market":
            # New format: multi-market pricing (margin stripping only
            # when opposite odds were provided -- reason says so).
            result = lp.build_result_market(
                f"{row['home']} vs {row['away']}",
                home_xg,
                away_xg,
                row["market"],
                float(row["odds"]),
                float(row["odds_opposite"])
                if row["odds_opposite"]
                else None,
            )
            reason = result["reason"]
        else:
            # Old format: original Over 1.5 pricing, unchanged.
            odds_exactly_2 = (
                float(row["odds_exactly_2"])
                if row["odds_exactly_2"]
                else None
            )
            result = lp.build_result(
                f"{row['home']} vs {row['away']}",
                home_xg,
                away_xg,
                float(row["odds_over"]),
                float(row["odds_under"]),
                odds_exactly_2,
            )
            if result["decision"] == "consider":
                reason = (
                    f"Edge {result['edge']:+.4f} is above the "
                    "0.03 threshold."
                )
            else:
                reason = (
                    f"Edge {result['edge']:+.4f} is not above the "
                    "0.03 threshold."
                )
        items.append(
            {
                "match": result["match"],
                "market": result["market"],
                "model_probability": result["model_probability"],
                "market_probability": result["market_probability"],
                "final_probability": result["final_probability"],
                "fair_price": result["fair_price"],
                "bookmaker_odds": result["bookmaker_odds"],
                "edge": result["edge"],
                "decision": result["decision"],
                "reason": reason,
            }
        )
    return json.dumps(items, indent=2)


def command_results():
    """Handle /results: fill blank leg_log results from finished matches.

    Reuses leg_pricer.update_results_from_api(): existing results are
    never overwritten, profit uses the stake column when present else
    an assumed stake of 100 (stated in the summary), and the file is
    replaced atomically. Records outcomes only -- no staking.
    """
    api_key = football_api_key()
    if not api_key:
        return MISSING_FOOTBALL_KEY_MESSAGE
    lines = lp.update_results_from_api(api_key)
    if lines is None:
        return (
            "Could not fetch finished matches. "
            "Check FOOTBALL_DATA_API_KEY and try again."
        )
    return "\n".join(lines)


def command_stake(text):
    """Handle /stake bankroll probability odds (e.g. /stake 20000 0.62 1.75).

    Replies with the bankroll_guardrails decision: consider with a
    capped quarter-Kelly stake, or skip with stake 0. Suggestion only
    -- no staking is performed, human approval required.
    """
    usage = (
        "Usage: /stake bankroll probability odds\n"
        "Example: /stake 20000 0.62 1.75"
    )
    parts = text.split()
    if len(parts) != 4:
        return usage
    try:
        bankroll = float(parts[1])
        probability = float(parts[2])
        odds = float(parts[3])
    except ValueError:
        return f"Invalid numbers.\n{usage}"
    if bankroll <= 0 or not 0.0 <= probability <= 1.0 or odds <= 1.0:
        return (
            "Bankroll must be above 0, probability between 0 and 1, "
            f"and odds above 1.0.\n{usage}"
        )

    outcome = guardrails.suggested_stake(bankroll, probability, odds)
    return (
        f"Decision: {outcome['decision']}\n"
        f"Stake: {outcome['stake']:.2f}\n"
        f"Edge: {outcome['edge']:+.4f}\n"
        f"Max stake: {outcome['max_stake']:.2f}\n"
        f"Reason: {outcome['reason']}"
    )


COMMAND_HANDLERS = {
    "/start": command_start,
    "/today": command_today,
    "/standings": command_standings,
    "/prepare": command_prepare,
    "/price": command_price,
    "/pricejson": command_pricejson,
    "/stake": command_stake,
    "/report": command_report,
    "/results": command_results,
}


def handle_update(token, update):
    """Handle one getUpdates entry; only command messages get replies."""
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = (message.get("text") or "").strip()
    if chat_id is None or not text:
        return

    command = text.split()[0].split("@")[0].lower()
    handler = COMMAND_HANDLERS.get(command)
    if command in ("/odds", "/pricejson", "/stake"):
        # These need the full message text (command + arguments/rows).
        handler_with_text = {
            "/odds": command_odds,
            "/pricejson": command_pricejson,
            "/stake": command_stake,
        }[command]
        try:
            reply_text = handler_with_text(text)
        except Exception as exc:  # keep the bot alive on any failure
            reply_text = f"Error: {_safe(exc, token)[:300]}"
    elif handler is None:
        reply_text = UNKNOWN_MESSAGE
    else:
        try:
            reply_text = handler()
        except Exception as exc:  # keep the bot alive on any failure
            reply_text = f"Error: {_safe(exc, token)[:300]}"

    send_message(token, chat_id, reply_text)


def main():
    token = os.environ.get(TELEGRAM_TOKEN_ENV, "").strip()
    if not token:
        print(MISSING_TOKEN_MESSAGE)
        return

    print("Telegram bot started. Send /start in the chat.")
    offset = 0
    while True:
        try:
            data = api_call(
                token,
                "getUpdates",
                params={"offset": offset, "timeout": 30},
                timeout=40,
            )
            for update in data.get("result") or []:
                offset = update["update_id"] + 1
                handle_update(token, update)
        except KeyboardInterrupt:
            print("Bot stopped.")
            break
        except Exception as exc:
            print(f"Error: {_safe(exc, token)}")
            time.sleep(5)


if __name__ == "__main__":
    main()
