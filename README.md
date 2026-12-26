# leg_pricer.py

A small, beginner-friendly Python tool that prices football
**Over 1.5 goals** legs (v8: single-leg, multi-leg ranking with
expected goals estimated from team form, a suggested-slip builder, a
calibration report over logged legs, an API fixture loader, a
standings mode that builds `team_form.csv` automatically, and a
prepare mode that builds `matches.csv` from `fixtures.json` — odds are
still entered manually).

No external libraries are used — only the Python standard library
(`csv`, `datetime`, `json`, `math`, `os`, `sys`, `urllib`).

## Project overview

A football Over 1.5 goals pricing tool with a CLI (`leg_pricer.py`)
and a Telegram wrapper (`telegram_bot.py`, stdlib long polling) that
share the same logic. Data files (`fixtures.json`, `team_form.csv`,
`matches.csv`, `leg_log.csv`) are local working files and are
git-ignored — they are never committed (see `.gitignore`).

**Features**

- CLI modes: `single` (price one leg), `multi` (rank `matches.csv` by
  edge + slip builder), `report` (calibration report from
  `leg_log.csv`), `api` (fetch next-7-days fixtures), `standings`
  (build `team_form.csv` from a standings table), `prepare` (build
  `matches.csv` from `fixtures.json`)
- Telegram Mini App shell in `frontend/` + FastAPI backend in
  `backend/` (sample data v1; see "GB Leg Pricer Mini App" below)
- Telegram commands: `/today`, `/standings`, `/prepare`, `/odds`,
  `/price`, `/report`, `/start`
- Poisson model + margin-stripped market blend, expected-goals
  estimator from team form, slip/stake maths, calibration reporting

**Flow:** `/today` → `/standings` → `/odds` → `/price` → `/report`
(Telegram), or the equivalent CLI modes in the same order.

### Setup

Requires Python 3. No packages to install (`requirements.txt` is a
comment only — standard library exclusively).

```bash
git clone https://github.com/iyiolagb11-gif/Legpricerbot.git
cd Legpricerbot
python leg_pricer.py          # CLI
python telegram_bot.py        # Telegram bot (needs TELEGRAM_BOT_TOKEN)
```

For hosting the bot as a worker (e.g. Heroku-styledynos), the
`Procfile` runs `worker: python telegram_bot.py`.

### Environment variables

Secrets are read from environment variables only — never hardcode
them in code, and never commit a real `.env` (it is git-ignored; see
`.env.example` for placeholders). Copy the variable *names* from
`.env.example` and set real values in your shell/hosting dashboard:

| Variable | Used by | Where to get it |
|---|---|---|
| `FOOTBALL_DATA_API_KEY` | CLI `api`/`standings` modes, bot `/today` + `/standings` | football-data.org account token |
| `TELEGRAM_BOT_TOKEN` | `telegram_bot.py` only | BotFather (`/newbot`) token |

Note: the programs read these from the process environment directly;
a `.env` file is **not** auto-loaded, so set the variables in the
terminal/host that launches Python (Windows CMD/PowerShell examples
are under "API mode" and "Telegram bot" below).

> **Warning: model output is not betting advice._** Odds, edges and
> slip/stake suggestions are calculations from a simple Poisson +
> market-blend model on sample/manual inputs — they can be wrong.
> **There is no automatic staking:** nothing in this project places
> bets, connects to a bookmaker, or moves money. Any bet (or none) is
> entirely your own manual decision and risk.

## How to run

```bash
python leg_pricer.py
```

There are six modes:

- **Multi mode** — if a `matches.csv` (or `leg_log.csv`) file exists in
  this folder, the script first asks
  `Mode: single, multi, report, api, standings or prepare? [multi]`. Pressing Enter (or typing
  `multi`) prices every row in `matches.csv`. That file now contains
  only teams and odds; expected goals are calculated from
  `team_form.csv` (see below).
- **Report mode** — type `report` at that prompt to print a calibration
  report from `leg_log.csv` (see "Report mode" below).
- **API mode** — type `api` at that prompt to fetch matches for the
  next 7 days from football-data.org and save them to `fixtures.json`
  (see "API mode" below). No legs are priced in this
  mode yet — it only proves the data connection works.
- **Standings mode** — type `standings` at that prompt to build
  `team_form.csv` automatically from a competition's standings table
  (see "Standings mode" below).
- **Prepare mode** — type `prepare` at that prompt to build
  `matches.csv` from `fixtures.json` (see "Prepare mode" below).
- **Single mode** — type `single` at that prompt (or delete/rename
  `matches.csv` and `leg_log.csv` and the script goes straight to
  single mode with no mode question, exactly as in v1).

In single mode the script asks a few questions. Press **Enter** at any
prompt to accept the sample default shown in `[brackets]`, so you can
run it immediately:

| Prompt | Sample default | Notes |
|---|---|---|
| Home team | `Arsenal` | Team name, used in the `match` field |
| Away team | `Chelsea` | Team name |
| Home expected goals (xG) | `1.70` | Must be > 0 |
| Away expected goals (xG) | `1.20` | Must be > 0 |
| Bookmaker odds Over 1.5 | `1.35` | Must be > 1.0 |
| Bookmaker odds Under 1.5 | `3.20` | Must be > 1.0 |
| Bookmaker odds Exactly 2 goals | `3.40` | Optional — type `none` if not available |

Invalid numbers (e.g. negative xG, odds ≤ 1.0) are rejected and you are
asked again.

Prompts are written to stderr. In single mode **stdout is one clean
JSON object**; in multi mode stdout is the ranked table followed by a
JSON list of all results; in report mode stdout is the plain-text
calibration report — easy for another program (an agent) to parse.

## Multi-leg mode (`matches.csv`)

Create/edit `matches.csv` in the same folder as `leg_pricer.py` with
exactly this header, then one row per match:

```csv
home,away,odds_over,odds_under,odds_exactly_2
Arsenal,Chelsea,1.35,3.20,3.40
Man City,Liverpool,1.28,3.60,4.00
Real Madrid,Barcelona,1.45,2.75,3.90
Newcastle,Tottenham,1.30,3.40,3.80
Brighton,Aston Villa,1.30,3.40,3.30
Wolves,Everton,1.60,2.30,3.20
```

There are no xG columns any more: expected goals are estimated from
`team_form.csv` (below). The sample odds above ship with the project —
they are realistic looking but are **sample values for demonstration
only**, not real prices. Replace them with your own. Rules: odds must
be > 1.0, and `odds_exactly_2` may be left blank if unavailable. Rows
with **blank** `odds_over`/`odds_under` (prepare mode leaves them blank
for you to fill in) are skipped with a clear
`Skipping match: ... (blank odds). Fill odds_over and odds_under in
matches.csv first.` message — multi mode never crashes on them, and
rows with odds filled in are still priced normally. Rows with
invalid odds are reported on stderr and skipped.

### Team form (`team_form.csv`)

Expected goals in multi mode come from each team's scoring and
conceding rates. Create/edit `team_form.csv` in the same folder with
exactly this header, then one row per team that appears in
`matches.csv`:

```csv
team,goals_for_per_game,goals_against_per_game
Arsenal,1.85,0.95
Chelsea,1.65,1.25
Man City,2.35,0.90
Liverpool,2.05,1.15
Real Madrid,2.10,1.10
Barcelona,2.20,1.20
Newcastle,1.65,1.20
Tottenham,1.75,1.35
Brighton,1.55,1.30
Aston Villa,1.60,1.35
Wolves,1.05,1.45
Everton,1.00,1.35
```

The sample above covers the 12 teams in the bundled `matches.csv` —
again, realistic looking **sample numbers for demonstration only**.
Update them with your own per-game averages (for example from a team's
last 10 league games). Rules: values must be ≥ 0, and team names must
match the names in `matches.csv` (matching is case-insensitive).

If a team in `matches.csv` is **missing from `team_form.csv`**, the
script prints a clear error like
`Error: team 'Missing FC' not found in team_form.csv. Skipping match: Missing FC vs Arsenal.`
and skips that match — it does not crash, and the other matches are
still priced. If `team_form.csv` itself is missing, an error is printed
and every match is skipped for the same reason. (Single mode is
unaffected: it still asks you to type the two xG values directly.)

Run `python leg_pricer.py`, choose multi (or just press Enter), and the
script estimates each match's expected goals from `team_form.csv`, then
prices every row with the same Poisson model, margin stripping,
60/40 blend, fair price, edge and 0.03 decision rule as single mode.
Results are **sorted by edge, highest to lowest**, then printed as:

1. a ranked table (`rank, match, home_xg, away_xg, final_probability,
   fair_price, bookmaker_odds, edge, decision`), followed by
2. a JSON list of all the results (same fields as single mode), then
3. a slip summary (see below).

### Slip builder

After ranking, a suggested slip is built using **only
`decision = "consider"` legs**:

- If there are **0 consider legs**, it prints
  `No slip. No strong legs. Do not force a ticket.` and no bankroll or
  save prompt is asked.
- Otherwise it calculates:

  ```
  combined_odds           = product of bookmaker odds of the legs
  combined_probability    = product of final probabilities of the legs
  break_even_probability  = 1 / combined_odds
  slip_edge               = combined_probability × combined_odds − 1
  ```

  and prints a slip summary JSON with `legs`, `combined_odds`,
  `combined_probability`, `break_even_probability`, `slip_edge`, and
  `recommendation`, where the recommendation is:

  - `slip_edge <= 0` → `"skip slip"`
  - `slip_edge > 0` and `legs <= 3` → `"small stake only"`
  - `legs > 3` → `"too many legs, reduce slip"`

- **Overlapping teams:** if the same team appears in more than one
  consider leg, it prints `Warning: overlapping team detected.` before
  the slip summary.
- **Stake suggestion:** it asks `Bankroll amount [10000]` (press Enter
  for the 10000 default) and prints `Suggested stake: X`, where X is
  **1% of bankroll rounded down to the nearest 50**, never above a 2%
  of bankroll cap (also rounded down). For example, bankroll 10000 →
  suggested stake 100. Always follow the slip `recommendation` first:
  `"skip slip"` and `"too many legs, reduce slip"` mean do not stake on
  the slip as-is.

If you answer yes to the save prompt, **only `consider` rows are
appended to `leg_log.csv` — `skip` rows are never saved in multi mode**
(in single mode, saving still saves the one priced leg, as before).

At the end it prints `Consider legs: X` and `Skip legs: Y`. If there are
no consider legs, it prints `No strong legs. Do not force a ticket.`
(and does not ask to save anything).

Sample ranked table from the bundled `matches.csv`:

```
Rank Match                     home_xg  away_xg  Final Prob  Fair Price    Odds      Edge  Decision
---------------------------------------------------------------------------------------------------
1    Real Madrid vs Barcelona   2.0533   1.6133      0.7903      1.2653    1.45   +0.1460  consider
2    Man City vs Liverpool      2.2020   1.2300      0.8091      1.2359    1.28   +0.0357  consider
3    Newcastle vs Tottenham     1.8150   1.4000      0.7878      1.2693    1.30   +0.0242  skip
4    Arsenal vs Chelsea         1.8843   1.0450      0.7553      1.3239    1.35   +0.0197  skip
5    Brighton vs Aston Villa    1.7050   1.3867      0.7778      1.2856    1.30   +0.0112  skip
6    Wolves vs Everton          1.1550   0.9667      0.6115      1.6354    1.60   -0.0217  skip
```

With the sample files the slip summary is:

```json
{
  "legs": 2,
  "combined_odds": 1.856,
  "combined_probability": 0.6394,
  "break_even_probability": 0.5388,
  "slip_edge": 0.1868,
  "recommendation": "small stake only"
}
```

A bankroll of 10000 gives `Suggested stake: 100`. The JSON list of all
results also follows the table in the terminal, before the slip summary;
`Consider legs: 2` / `Skip legs: 4` are printed at the end (after the
save prompt, answered `no` for this demo run).

## How it works

### Expected goals estimation (multi mode only)

In multi mode there are no xG columns in `matches.csv`. Instead, each
match's expected goals are estimated from the two teams' goals
for/against per game in `team_form.csv`:

```
league_average_goals = 1.35

home_xg = (home_goals_for_per_game × away_goals_against_per_game
           / league_average_goals) × 1.10
away_xg = (away_goals_for_per_game × home_goals_against_per_game
           / league_average_goals) × 0.90
```

Dividing by the league average (1.35 goals per team per game) measures
each attack and defence relative to a typical team. The **1.10 home
advantage factor** then boosts the home team's xG by 10%: home teams
generally score more than the same matchup would suggest at a neutral
venue (familiarity, crowd, and opponent travel). The **0.90 away
factor** is the mirror adjustment — it cuts the away team's xG by 10%
to reflect that home advantage working against them. These factors are
the `HOME_ADVANTAGE_FACTOR` / `AWAY_FACTOR` constants in
`leg_pricer.py`.

For example, with the sample form file, Arsenal (1.85 scored, 0.95
conceded) at home to Chelsea (1.65 scored, 1.25 conceded):

```
home_xg = (1.85 × 1.25 / 1.35) × 1.10 = 1.8843
away_xg = (1.65 × 0.95 / 1.35) × 0.90 = 1.0450
```

— exactly the `home_xg`/`away_xg` shown for that match in the ranked
table and JSON. In single mode this step is skipped: the xG values you
type at the prompts are used directly (and are echoed back as
`home_xg`/`away_xg` in the JSON output).

### 1. Model probability — Poisson

For a team with expected goals `λ`, the Poisson formula gives the
probability of scoring exactly `k` goals:

```
P(k) = e^-λ · λ^k / k!
```

Over 1.5 fails only when the total is 0 or 1 goal, so:

```
P(Under 1.5)        = P_home(0)·P_away(0)
                      + P_home(1)·P_away(0) + P_home(0)·P_away(1)
model_probability   = 1 − P(Under 1.5)
```

This assumes home and away goals are independent — the standard simple
Poisson assumption.

### 2. Market probability — strip the bookmaker margin

Bookmaker odds include a margin. Converting odds to implied probabilities
and normalising removes it proportionally:

```
implied_over        = 1 / odds_over
implied_under       = 1 / odds_under
market_probability  = implied_over / (implied_over + implied_under)
```

### 3. Final probability — blend model and market

```
final_probability = 0.60 · model_probability + 0.40 · market_probability
```

The model captures the goal expectations (typed in single mode,
estimated from team form in multi mode); the market price
also contains information (team news, conditions, trader judgement) your
two xG numbers may miss. Weighting the model 60% trusts your xG more,
while keeping 40% on the market pulls a model that wildly disagrees with
the market back towards reality. The weights are the `MODEL_WEIGHT` /
`MARKET_WEIGHT` constants at the top of `leg_pricer.py`.

### 4. Fair price, edge, and decision

```
fair_price = 1 / final_probability
edge       = final_probability × bookmaker_odds_over − 1

edge > 0.03   →  decision = "consider"
otherwise     →  decision = "skip"
```

### Exactly-2 odds (cross-check only)

If Exactly 2 goals odds are provided, the script also calculates the
model's P(exactly 2 goals) and compares it with the implied probability
from those odds (`1 / odds`). In this version that comparison is reported
in the `reason` field only — it does **not** change the final probability,
because Exactly 2 is a sub-outcome of Over 1.5 and would need a separate
3-way margin-strip treatment.

### Additional markets (Telegram `/pricejson` new format)

Over 1.5 remains the CLI market exactly as above. Telegram
`/pricejson` also accepts a new row format
(`home,away,market,odds,odds_opposite`) with these markets, each
priced with the same Poisson xG (from `team_form.csv`), 60/40 blend,
fair price, edge and `edge > 0.03 → consider` rule:

| Market value | Meaning | Model probability |
|---|---|---|
| `over15` | Over 1.5 goals | P(total ≥ 2) — as before |
| `over25` | Over 2.5 goals | P(total ≥ 3), total ~ Poisson(home_xg + away_xg) |
| `btts` | BTTS Yes (both teams score) | (1 − P(home=0)) × (1 − P(away=0)) |
| `home_draw_over15` | Double Chance & Over 1.5, Home or Draw | P(total ≥ 2 and home ≥ away) |
| `draw_away_over15` | Double Chance & Over 1.5, Draw or Away | P(total ≥ 2 and away ≥ home) |

`market_probability` is margin-stripped against `odds_opposite` when
provided. When it is blank, margin stripping is not possible, so
`market_probability = 1 / odds` is used and the `reason` says so
explicitly.

## Output fields

| Field | Meaning |
|---|---|
| `match` | e.g. `"Arsenal vs Chelsea"` |
| `market` | Always `"Over 1.5"` |
| `home_xg` | Home expected goals used (typed in single mode; estimated from `team_form.csv` in multi mode) |
| `away_xg` | Away expected goals used (same sources as `home_xg`) |
| `model_probability` | Poisson P(Over 1.5) |
| `market_probability` | Market P(Over 1.5) with margin stripped |
| `final_probability` | 60% model + 40% market |
| `fair_price` | `1 / final_probability` |
| `bookmaker_odds` | The Over 1.5 odds you entered |
| `edge` | `final_probability × bookmaker_odds − 1` |
| `decision` | `"consider"` if edge > 0.03, else `"skip"` |
| `reason` | Plain-English explanation using the actual numbers |

## Example output (single mode)

Running single mode (type `single` at the mode prompt, then press Enter
at every question) produces exactly this JSON:

```json
{
  "match": "Arsenal vs Chelsea",
  "market": "Over 1.5",
  "home_xg": 1.7,
  "away_xg": 1.2,
  "model_probability": 0.7854,
  "market_probability": 0.7033,
  "final_probability": 0.7526,
  "fair_price": 1.3288,
  "bookmaker_odds": 1.35,
  "edge": 0.016,
  "decision": "skip",
  "reason": "Edge 0.0160 is not above the 0.03 threshold; fair price 1.33 vs bookmaker odds 1.35. Exactly-2 cross-check only: model P(2 goals) = 0.2314 vs implied 0.2941, not used in final probability."
}
```

Here the model is more optimistic about goals than the market
(0.7854 vs 0.7033), but after blending, the edge at odds 1.35 is only
0.0160 — below the 0.03 threshold — so the decision is `"skip"`.

## Saving results (`leg_log.csv`)

After printing the JSON, the script asks:

```
Save this result to leg_log.csv? yes/no:
```

- Answer `yes` (or `y`, case-insensitive) to save, then the script
  prints `Saved to leg_log.csv.` In single mode that appends the one
  priced leg; in multi mode it appends only the `consider` rows (never
  `skip` rows). The file is created with a header row if it does not
  exist yet, and opened in append mode, so old rows are never
  overwritten.
- Answer `no` (or `n`, case-insensitive; or just press Enter) to save
  nothing, and the script prints `Not saved.`

Columns: `date, match, market, model_probability, market_probability,
final_probability, fair_price, bookmaker_odds, edge, decision, result,
profit`

The `result` and `profit` columns are left blank for now, to be filled
in later once the match outcome is known (edit `leg_log.csv` by hand:
put `win` or `loss` in `result` and your profit/loss number in
`profit` — report mode reads those filled-in values).

## Report mode (calibration)

Type `report` at the mode prompt to read `leg_log.csv` and print a
calibration report. If `leg_log.csv` is missing or has no data rows, it
prints `No logged legs yet.`

Otherwise it prints:

- `Total logged legs` — all data rows in `leg_log.csv`
- `Consider legs logged` — rows with `decision = consider`
- `Average final_probability` — mean over all logged legs
- `Legs with result filled: N (win/loss: W/L)` — completed legs are
  rows where `result` is `win`/`loss`
- `Hit rate` — `wins / completed` (shown as `0.0000 (n/a, no completed
  legs)` when nothing is completed yet)
- `Average final_probability (completed legs)` and `Calibration gap` —
  gap = hit rate minus that average. A negative gap means the model
  said "more likely" than reality delivered; positive means the
  opposite.
- `Total profit` — sum of the `profit` cells that are filled in

Calibration advice is printed only when the completed sample is big
enough, and **weights are never changed automatically** —
`MODEL_WEIGHT` (0.60) and `MARKET_WEIGHT` (0.40) in `leg_pricer.py`
stay exactly as they are unless you edit them yourself:

- completed < 30 → `Sample too small. Do not recalibrate yet.`
- completed >= 30 and gap < −0.10 →
  `Model may be overconfident. Consider reducing model weight.`
- completed >= 30 and gap > +0.10 →
  `Model may be underconfident. Consider increasing model weight.`

Actual output from running report mode on the bundled sample
`leg_log.csv` (2 consider legs, no results filled in yet):

```
Total logged legs: 6
Consider legs logged: 2
Average final_probability: 0.7663
Legs with result filled: 0 (win/loss: 0/0)
Hit rate: 0.0000 (n/a, no completed legs)
Average final_probability (completed legs): 0.0000 (n/a, no completed legs)
Calibration gap: 0.0000 (n/a, no completed legs)
Total profit: 0.00
Sample too small. Do not recalibrate yet.
```

## Results mode (automatic results + calibration logging)

CLI mode `results` (Telegram: `/results`) fills blank `result`/`profit`
cells in `leg_log.csv` from finished football-data.org matches, using
`FOOTBALL_DATA_API_KEY` from the environment only (missing key →
`Missing FOOTBALL_DATA_API_KEY. Set it first, then run again.`, no
crash). For each blank row it looks for a finished match with the same
teams (date used as a tie-breaker where possible); rows not finished
or not found stay blank and are counted as pending. Rows that already
have a result are never overwritten, and the updated file is written
to a temp file and atomically replaced.

Outcomes by market: Over 1.5 wins on total goals ≥ 2 (loss ≤ 1),
Over 2.5 on ≥ 3, BTTS Yes when both teams scored, Double Chance &
Over 1.5 on total ≥ 2 plus the selected side not losing. Profit uses
the row's `stake` column when present and valid, otherwise an
**assumed stake of 100** (stated in the summary): win profit =
`stake × (odds − 1)`, loss profit = `−stake`.

The summary reports updated/pending counts, wins, losses, hit rate,
total profit, average `final_probability` (completed legs) and the
calibration gap — the same numbers report mode uses, so run
`results` (or `/results`) after matches finish, then `report`. This
records outcomes only: no staking, no bets.

## API mode (`fixtures.json`)

v6 preparation step: this mode only proves the data connection works.
It does **not** price any legs yet.

Type `api` at the mode prompt. The script reads your API key from the
`FOOTBALL_DATA_API_KEY` environment variable — the key is **never
hardcoded** in `leg_pricer.py`, and should never be committed to git or
shared. If the variable is not set, it prints:

```
Missing FOOTBALL_DATA_API_KEY. Set it first, then run again.
```

and exits cleanly (no crash, nothing fetched, no `fixtures.json`
written).

### Setting the environment variable (Windows)

Replace `YOUR_KEY_HERE` with your own key from football-data.org. The
examples below use a placeholder only — do not paste a real key into
any shared file or screenshot.

Windows CMD (current session only):

```bat
set FOOTBALL_DATA_API_KEY=YOUR_KEY_HERE
python leg_pricer.py
```

PowerShell (current session only):

```powershell
$env:FOOTBALL_DATA_API_KEY = "YOUR_KEY_HERE"
python leg_pricer.py
```

To set it permanently for your user account instead, use Windows
**Settings → System → About → Advanced system settings → Environment
Variables**, or from PowerShell:

```powershell
[Environment]::SetEnvironmentVariable("FOOTBALL_DATA_API_KEY", "YOUR_KEY_HERE", "User")
```

`set` / `$env:` only last for that terminal window; close the window
and you will need to set it again. The permanent option survives
restarts but may need a new terminal before Python sees it.

### What API mode does

1. Sends a request with `urllib.request` (standard library only, no
   external libraries) to
   `https://api.football-data.org/v4/matches?dateFrom=<today>&dateTo=<today+7>`
   with your key in the `X-Auth-Token` header. The explicit 7-day
   window matters: without `dateFrom`/`dateTo` the endpoint can return
   no scheduled matches at all.
2. Prints the API status code, the total number of matches returned,
   and the first 10 with status `SCHEDULED` (sorted by date), one line
   per match: `date | competition | home team vs away team`.
3. Saves **all** returned matches to `fixtures.json` in this folder as
   a JSON list of
   `{"date", "competition", "home_team", "away_team", "status"}`
   objects. The API key is never printed.

Example output (shape only — dates/teams depend on the live API):

```
Fetching matches from 2026-12-23 to 2026-12-30...
API status code: 200
Total matches returned: 42
2026-12-26T15:00:00Z | Premier League | Arsenal FC vs Chelsea FC
Saved 42 match(es) to fixtures.json.
```

## Standings mode (automatic `team_form.csv`)

Type `standings` at the mode prompt. It asks for a competition code —
press Enter for the default `ELC` (Championship) — then fetches:

```
https://api.football-data.org/v4/competitions/{code}/standings
```

using the same `FOOTBALL_DATA_API_KEY` environment variable as API
mode (set it as described under "API mode" above; never hardcoded,
never printed). If the key is missing it prints
`Missing FOOTBALL_DATA_API_KEY. Set it first, then run again.` and
exits cleanly without touching `team_form.csv`.

From the **TOTAL** standings table it calculates, per team:

```
goals_for_per_game     = goalsFor / playedGames
goals_against_per_game = goalsAgainst / playedGames
```

rounded to 3 decimal places. A team with `playedGames = 0` gets
`0.000` for both values instead of crashing. It prints the API status
code, the total teams returned, and the first 10 teams, e.g.:

```
Fetching standings for ELC...
API status code: 200
Total teams returned: 24
1. Example FC | goals_for_per_game=1.850 | goals_against_per_game=0.950
Saved 24 team(s) to team_form.csv.
```

Finally it **overwrites `team_form.csv`** with:

```csv
team,goals_for_per_game,goals_against_per_game
Example FC,1.850,0.950
```

in standings (league-position) order — the same columns multi mode
already reads, so the estimator then uses the automatic form with no
other changes.

Two things to check after a run:

- **Team names must match `matches.csv`.** Names come from the API
  verbatim (e.g. they may include suffixes like `FC`), while your
  `matches.csv` may use short names. Multi mode matches
  case-insensitively but not fuzzy — edit `matches.csv` (or
  `team_form.csv`) so names line up, or those matches will be reported
  as missing teams and skipped.
- **Competition code:** use the football-data.org code for the league
  in your `matches.csv` (`ELC` Championship, `PL` Premier League,
  `PD` La Liga, `BL1` Bundesliga, `SA` Serie A, `FL1` Ligue 1, …).
  Fetching the wrong competition silently fills form for the wrong
  teams. Re-run standings mode whenever you switch competitions; the
  previous `team_form.csv` is replaced, not merged.

## Prepare mode (fixtures → `matches.csv`)

Type `prepare` at the mode prompt. It reads `fixtures.json` (written
by API mode — run `api` first if it is missing; prepare prints
`No fixtures.json found. Run api mode first to fetch fixtures.` and
stops cleanly). It then asks:

1. `Competition name filter [Championship] (blank = all competitions):`
   — type a competition name such as `Championship` (matching is
   case-insensitive substring); leave it blank (or type `all`) for
   every competition in `fixtures.json`.
2. `How many matches to prepare [10]:` — press Enter for 10.

It **overwrites `matches.csv`** with:

```csv
home,away,odds_over,odds_under,odds_exactly_2
Bolton Wanderers FC,Burnley FC,,,
```

- Home/away are copied from `fixtures.json` **exactly as the API
  returned them**, so they match the names in `team_form.csv` built by
  standings mode (multi mode matches case-insensitively).
- All three odds columns are left blank for manual entry.
- If no fixture matches the filter, it prints
  `No matches found for '...'. matches.csv left unchanged.` — your
  existing file is only replaced when there is at least one match to
  prepare. (Back up any manually entered odds before re-running
  prepare: it rewrites the whole file.)

It prints the prepared list and finishes with:

```
Now fill odds_over, odds_under and odds_exactly_2 in matches.csv, then run multi mode.
```

Until odds are filled in, multi mode skips those rows with a clear
blank-odds message (see above) instead of crashing.

Actual output from running prepare for Championship, 10 matches:

```
Prepared 10 match(es) in matches.csv:
1. Bolton Wanderers FC vs Burnley FC (Championship)
2. Sheffield United FC vs Middlesbrough FC (Championship)
3. Preston North End FC vs Derby County FC (Championship)
4. Queens Park Rangers FC vs Bristol City FC (Championship)
5. Portsmouth FC vs Watford FC (Championship)
6. Cardiff City FC vs Millwall FC (Championship)
7. West Ham United FC vs Norwich City FC (Championship)
8. Charlton Athletic FC vs Southampton FC (Championship)
9. Stoke City FC vs Wrexham AFC (Championship)
10. Blackburn Rovers FC vs Birmingham City FC (Championship)
Now fill odds_over, odds_under and odds_exactly_2 in matches.csv, then run multi mode.
```

## Telegram bot (`telegram_bot.py`)

`telegram_bot.py` is a thin wrapper around `leg_pricer.py`: it imports
the CLI module and reuses its API fetch, standings, prepare, pricing
and report logic (plus small non-interactive helpers —
`prepare_matches()`, `price_matches_from_files()`, `report_lines()` —
extracted from the CLI modes, whose behaviour is unchanged). It uses
only the Python standard library (`urllib.request`, `json`, `os`,
`time`) and Telegram long polling (`getUpdates`).

### Create a bot with BotFather

1. In Telegram, open a chat with **@BotFather**.
2. Send `/newbot`, choose a display name and a username ending in
   `bot`, and copy the token BotFather shows you. Treat it like a
   password: anyone with it can control the bot. Never commit it,
   paste it into shared files/screenshots, or print it — the bot reads
   it from the environment and never prints it.

### Set the token and run

Run the bot from this project folder (it reads/writes
`fixtures.json`, `team_form.csv`, `matches.csv` and `leg_log.csv` in
the current folder, exactly like the CLI). Replace `YOUR_TOKEN_HERE`
with your BotFather token:

Windows CMD (current session only):

```bat
set TELEGRAM_BOT_TOKEN=YOUR_TOKEN_HERE
python telegram_bot.py
```

PowerShell (current session only):

```powershell
$env:TELEGRAM_BOT_TOKEN = "YOUR_TOKEN_HERE"
python telegram_bot.py
```

If `TELEGRAM_BOT_TOKEN` is not set, the bot prints
`Missing TELEGRAM_BOT_TOKEN. Set it first, then run again.` and exits.
Stop it with Ctrl+C. `/today` and `/standings` additionally need
`FOOTBALL_DATA_API_KEY` set (see "API mode" above); without it they
reply with the missing-key message.

### Commands

| Command | Reply |
|---|---|
| `/start` | Short explanation of all commands |
| `/today` | Next 7 days' fixtures from football-data.org (also saves `fixtures.json`); first 10 scheduled matches |
| `/standings` | Fetches Championship (`ELC`) standings, overwrites `team_form.csv`, replies with the top 10 form teams (goals for/against per game) |
| `/prepare` | Builds `matches.csv` with 10 Championship matches from `fixtures.json` (blank odds) and asks you to fill in the odds, then send `/price` |
| `/odds` | Saves odds you send in the message (see below) to `matches.csv`; replies `Saved X odds rows. Now send /price.` |
| `/price` | Prices `matches.csv` + `team_form.csv`: ranked legs (probability, odds, edge, decision) plus the slip summary — the same numbers as CLI multi mode, without bankroll/save prompts |
| `/pricejson` | Structured pricing: send odds rows like `/odds` (old format) or `home,away,market,odds,odds_opposite` (new format: `over15`, `over25`, `btts`, `home_draw_over15`, `draw_away_over15`), get back a clean JSON list. Nothing is saved, staked or bet — human approval only |
| `/results` | Fills blank `leg_log.csv` results/profit from finished matches (assumed stake 100 stated when no stake column); replies with updated/pending/wins/losses/hit-rate/profit/calibration summary |
| `/stake` | `/stake bankroll probability odds` — capped quarter-Kelly stake suggestion (or skip); suggestion only, no staking |
| `/report` | Calibration report from `leg_log.csv` (same text as CLI report mode) |

Any other message replies
`Use /today, /standings, /prepare, /odds, /price, /pricejson, /stake, /results or /report.`
Long replies are split automatically to fit Telegram's message limit.

For `/odds`, send the command followed by one CSV row per line (no
header), e.g.:

```
/odds
Bolton Wanderers FC,Burnley FC,1.21,4.50,3.75
Sheffield United FC,Middlesbrough FC,1.28,3.70,3.40
```

Each row must have exactly 5 columns
(`home,away,odds_over,odds_under,odds_exactly_2`); `odds_over` and
`odds_under` must be numbers above 1.0, and `odds_exactly_2` may be
blank (or a number above 1.0). **All** rows are validated before
anything is saved: if any row is invalid, the bot replies with the bad
line and the reason and leaves `matches.csv` unchanged. When every
row is valid, the rows are saved to `matches.csv` with the header and
the bot replies `Saved X odds rows. Now send /price.`

For `/pricejson`, send rows after the command in either format — the
old `/odds` format
(`home,away,odds_over,odds_under,odds_exactly_2`, Over 1.5 only) still
works, and the new format
(`home,away,market,odds,odds_opposite`) supports `over25`, `btts`,
`home_draw_over15` and `draw_away_over15` as well (see "Additional
markets" above; a row is new-format when its third field is a market
key). All rows are validated first (same rules as `/odds`, plus
`odds`/`odds_opposite` numeric > 1.0 with `odds_opposite` allowed
blank): if any row is invalid, the
bot replies with the bad line and reason, and **nothing is saved and
nothing is priced**. If every row is valid (and both teams are in
`team_form.csv` — run `/standings` first), the legs are priced with
the existing `leg_pricer.py` maths and the reply is a clean JSON list
only. Each item has exactly `match`, `market`, `model_probability`,
`market_probability`, `final_probability`, `fair_price`,
`bookmaker_odds`, `edge`, `decision`, `reason`; `decision` is
`consider` only when `edge > 0.03`, otherwise `skip`, and `reason` is
one short plain-English sentence. Nothing is staked or bet — pricing
information only, human approval required.

Example `/pricejson` output (actual reply for the `/odds` example
rows above plus a third leg, shortened to the first item):

```json
[
  {
    "match": "Bolton Wanderers FC vs Burnley FC",
    "market": "Over 1.5",
    "model_probability": 0.9164,
    "market_probability": 0.7881,
    "final_probability": 0.8651,
    "fair_price": 1.1559,
    "bookmaker_odds": 1.21,
    "edge": 0.0468,
    "decision": "consider",
    "reason": "Edge +0.0468 is above the 0.03 threshold."
  }
]
```

Typical flow from chat: `/today` → `/standings` → `/odds` → `/price` →
(after matches finish) `/results` → `/report`. (`/pricejson` can
replace `/odds` + `/price` when you want a structured JSON reply, and
`/prepare` remains as an alternative way to
scaffold a blank-odds `matches.csv` from fixtures and fill odds in the
file directly.) Note the bot shares the folder's files with
the CLI, so it is designed for a single personal user — anyone who can
message the bot can trigger it to rewrite `matches.csv` /
`team_form.csv`.

## Bankroll guardrails (capped stake suggestions)

`bankroll_guardrails.py` turns a price into a disciplined stake
suggestion — or a skip. `suggested_stake(bankroll, probability, odds)`
computes `edge = probability * odds - 1` and applies, in order:

1. **Daily loss limit reached** (optional `daily_loss_limit` /
   `lost_today`): `skip`, stake 0 — no chase stake.
2. **Edge below minimum** (`min_edge`, default 0.03): `skip`, stake 0.
3. Otherwise a **quarter-Kelly** stake
   (`bankroll × kelly_fraction × edge/(odds−1)`, defaults
   `kelly_fraction=0.25`), capped at `max_fraction` of bankroll
   (default 1%) and at any remaining daily loss allowance.

It returns `{decision, stake, bankroll, probability, odds, edge,
max_stake, reason}`. Run `python bankroll_guardrails.py` for JSON
demo examples (consider / skip / daily-loss-limit) and
`python test_bankroll_guardrails.py` for the test suite.

Telegram `/stake` wraps the same function — send bankroll,
probability and odds:

```
/stake 20000 0.62 1.75
```

```
Decision: consider
Stake: 200.00
Edge: +0.0850
Max stake: 200.00
Reason: Edge +0.0850 meets the 0.03 minimum; quarter-Kelly style stake capped by max stake (1% of bankroll max).
```

This is stake *suggestion* only: nothing is staked automatically, and
any bet requires your own human approval.

## GB Leg Pricer Mini App (v2: live data + principles + live health)

A Telegram Mini App version of the pricer lives in `frontend/`
(plain HTML/CSS/JavaScript, no build step) with a FastAPI backend in
`backend/`. v2 loads **real fixtures/results** from football-data.org
(env-var key only, 10-minute response cache, covering the free-tier
leagues: Premier League, Championship, La Liga, Serie A, Bundesliga,
Ligue 1, Eredivisie, Primeira Liga, Champions League). There is no
silent fallback to fake fixtures: with no key the UI shows
"Connect API key to load live fixtures", and the SAMPLE label only
appears if sample data is actually served. Team form (goals
for/against per game, last 5 and last 10 from recent results) drives
a simple attack/defence xG estimate vs league average, and the inputs
behind every estimate are shown in the match detail sheet.
Probabilities are labelled as model estimates throughout.

**Run locally**

```bash
# Backend - terminal 1 (set keys first, see below):
cd backend
pip install -r requirements.txt
uvicorn main:app --reload
# API docs (Swagger UI) at http://127.0.0.1:8000/docs
# The backend also serves the frontend itself at http://127.0.0.1:8000/app/

# Frontend standalone - terminal 2 (optional alternative):
cd frontend
python -m http.server 8080
# then open http://localhost:8080 (it talks to the backend on :8000)
```

Set secrets in the shell that launches the backend (PowerShell:
`$env:FOOTBALL_DATA_API_KEY = "..."`; CMD: `set FOOTBALL_DATA_API_KEY=...`).
`ODDS_API_KEY` is optional — without it, odds are entered manually in
the UI (see below) and legs without odds show probability + fair
price only, verdict **"needs odds"**; odds are never invented. Every
priced leg shows its odds source and time.

Backend endpoints: `GET /health`, `GET /fixtures?date=`,
`GET /legs?date=` (priced legs with principles checks),
`POST /price-leg` (`{probability, odds}` or `{home_xg, away_xg,
market, odds}`; odds optional → "needs odds"), `POST /build-slip`
(combined maths or GB Rules building, main/lottery mode),
`POST /slips` + `GET /live?slip_id=` (live leg health, polled every
60s by the UI), `POST /log` + `GET /log` (finished-legs log +
calibration: hit rate, Brier score, probability bands). Backend tests
(pricing, principles filters, weakest-leg removal, target-not-forced,
live leg-health states, calibration maths):

```bash
cd backend
python test_pricing.py
```

**Screens** (bottom nav: Today · Top Legs · Slip Builder · My Slip ·
Live, plus a floating slip badge with leg count + combined odds):

- **Today** — Yesterday/Today/Tomorrow strip, league chips, live
  fixtures grouped by league; each match shows its best-priced market
  edge (or "needs odds"). Tapping a match opens a detail sheet with
  the form/xG inputs behind the estimate and every market (odds —
  editable manual entry per leg —, probability, fair price, edge,
  verdict + reason, and the principles checks it passes/fails); skip
  markets are greyed with the reason visible.
- **Top Legs** ("Today's Legs") — qualifying legs ranked by **edge
  descending** (not confidence), filterable by market / league /
  kickoff window, selectable up to 30, probability ring per leg, and
  an honest header (legs priced today / legs that qualify / average
  qualifying edge — no fake win-rate numbers).
- **Slip Builder** — day, markets (default Over 1.5 only), league,
  leg count (up to 30) *or* target odds, main vs lottery mode, GB
  Rules preset (total-goals preferred over BTTS/team-goals unless BTTS
  odds are clearly much better, no straight win on shaky teams —
  Double Chance offered instead, one leg per match, qualifying legs
  only, props like fouls/throw-ins never offered, target never
  forced: *"Only N legs qualify — target not forced"*).
- **My Slip** — legs with remove buttons, weakest leg flagged
  amber/red with one-tap remove-weakest, combined odds/probability,
  break-even probability, slip edge, bankroll input + capped stake
  suggestion (main slip max 2%, lottery slips labelled separately with
  a tiny stake, 0 when slip edge ≤ 0), overlapping-match warning,
  Copy slip and Share (Telegram) buttons, Clear, and "Save for live
  tracking". Persisted in `localStorage`. Note shown in-app: booking
  codes are created on the bookmaker site — the slip is priced and
  ready to enter, never bet for you.
- **Live** — for a saved slip: scores polled every 60 seconds, each
  leg labelled landed / on track / weakening / in danger / dead with
  minute and score (e.g. Over 1.5 at 0-0 after 70' = in danger; 1-0
  after 80' = weakening; landed legs locked), plus overall slip
  advice (hold / consider cash-out / dead) naming the problem leg.
  Advice only — never auto cash-out, never place or modify a bet.
  Finished legs can be saved to the results log, and the calibration
  card shows hit rate by probability band and Brier score so the
  model improves honestly over time.

**Deploying, and opening it as a Telegram Mini App**

1. **Frontend (Vercel or any static host):** deploy the `frontend/`
   folder as a static site (Vercel: import the repo and set the
   root directory to `frontend`, or any static host serving those
   files over HTTPS — Telegram requires HTTPS for Mini Apps). For
   same-origin serving, the FastAPI backend also mounts the frontend
   at `/app`.
2. **Backend:** run `uvicorn main:app` from `backend/` on any Python
   host (Render/Railway/Fly/your own server), with
   `FOOTBALL_DATA_API_KEY` (and optionally `ODDS_API_KEY`) set in the
   host's environment settings — never in code or the repo.
3. In Telegram, open **@BotFather** → `/setmenubutton` → choose your
   bot → enter the HTTPS URL of the hosted frontend (e.g.
   `https://your-frontend.vercel.app/`). The bot chat then shows a
   menu button that opens the Mini App.
4. The app calls `Telegram.WebApp.ready()` / `expand()` and uses
   `themeParams` when available, guarded so it works in a normal
   browser too; if the backend is down it shows a clear error state.

**Environment variables:** `FOOTBALL_DATA_API_KEY` (live fixtures,
form and live scores), `ODDS_API_KEY` (optional odds API; without it
odds are manual-only and legs show "needs odds"), and
`TELEGRAM_BOT_TOKEN` (the Telegram bot) — environment only, see the
environment-variables table near the top of this README; never commit
a real `.env`. No keys exist in frontend code.

## Limitations

- Odds are entered manually (typed in single mode, edited in
  `matches.csv`, or sent via `/odds` / `/pricejson`) — they can be
  stale or mistyped, and the model simply trusts them.
- The team-form estimator is crude: it uses only each team's season
  average goals for/against per game (e.g. from standings), ignoring
  opponent strength, schedule, recent form changes, home/away splits,
  lineups and injuries — none of which are modelled yet.
- Result matching (`results` mode / `/results`) matches by team names
  (with the log date only as a tie-breaker — log rows carry the pricing
  date, not the match date), so it may fail or stay pending when team
  names differ between `leg_log.csv` and the API.
- Goals are assumed independent Poisson — real matches have
  correlations (game state, tactics, red cards) this ignores.
- The 60/40 blend weight and the 0.03 edge threshold are judgement
  calls, kept as named constants at the top of the file. Report mode
  can suggest reconsidering the blend once 30+ legs are completed, but
  it never edits the weights for you.
- A slip's combined probability multiplies the leg probabilities, which
  assumes the legs are independent. The overlapping-team warning flags
  one obvious source of correlation, but correlated legs can still make
  the slip edge look better than it really is.
- This is a pricing aid, not betting advice and not financial advice.
  Check the inputs and the market before placing any bet; there is no
  automatic staking anywhere in this project.
