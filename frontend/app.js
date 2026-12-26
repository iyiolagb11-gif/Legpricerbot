/*
 * GB Leg Pricer - Telegram Mini App (v2, live data)
 *
 * Plain JS, no build step. Pricing mirrors backend/pricing.py:
 *   fair_price = 1 / probability, edge = probability * odds - 1,
 *   verdict "consider" only if edge >= 0.03, else "skip"
 *   ("needs odds" when no odds are available yet).
 *   P(Over 1.5) = 1 - e^-lambda * (1 + lambda), lambda = home_xg + away_xg.
 *
 * Data comes from the backend (GET /fixtures?date=...). When the
 * backend is down or its API key is missing, a clear error state is
 * shown - sample fixtures are never silently substituted in v2.
 */
(function () {
  "use strict";

  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) {
    tg.ready();
    tg.expand();
    applyThemeParams(tg);
  }

  function applyThemeParams(tg) {
    var tp = tg.themeParams || {};
    var root = document.documentElement.style;
    if (tp.bg_color) root.setProperty("--bg", tp.bg_color);
    if (tp.secondary_bg_color) root.setProperty("--card", tp.secondary_bg_color);
    if (tp.text_color) root.setProperty("--text", tp.text_color);
    if (tp.hint_color) root.setProperty("--muted", tp.hint_color);
    if (tp.button_color) root.setProperty("--accent", tp.button_color);
  }

  // Same-origin when served by the backend at /app; otherwise local backend.
  var API_BASE = window.location.pathname.indexOf("/app") === 0
    ? "" : "http://127.0.0.1:8000";

  var MARKETS = [
    { key: "over15", label: "Over 1.5" },
    { key: "over25", label: "Over 2.5" },
    { key: "btts", label: "BTTS Yes" },
    { key: "double_chance_home_draw", label: "Double Chance (Home or Draw)" },
    { key: "double_chance_draw_away", label: "Double Chance (Draw or Away)" },
    { key: "home_draw_over15", label: "Home/Draw & Over 1.5" },
    { key: "draw_away_over15", label: "Draw/Away & Over 1.5" }
  ];
  var MARKET_PREFERENCE = {
    over15: 0, over25: 1, home_draw_over15: 2, draw_away_over15: 2,
    btts: 3, double_chance_home_draw: 4, double_chance_draw_away: 4
  };
  var ALL_LEAGUES = ["Premier League", "Championship", "La Liga", "Serie A",
    "Bundesliga", "Ligue 1", "Eredivisie", "Primeira Liga", "Champions League"];
  var MIN_EDGE = 0.03;
  var STORAGE_KEY = "gblegpricer.slip.v2";

  // ---------- Pricing (mirrors backend/pricing.py) ----------
  function poissonPmf(k, lam) {
    return Math.exp(-lam) * Math.pow(lam, k) / factorial(k);
  }
  function factorial(n) { var r = 1; for (var i = 2; i <= n; i++) r *= i; return r; }

  function modelProbability(marketKey, homeXg, awayXg) {
    var lam = homeXg + awayXg;
    if (marketKey === "over15") return 1 - Math.exp(-lam) * (1 + lam);
    if (marketKey === "over25") {
      return 1 - (poissonPmf(0, lam) + poissonPmf(1, lam) + poissonPmf(2, lam));
    }
    if (marketKey === "btts") {
      return (1 - poissonPmf(0, homeXg)) * (1 - poissonPmf(0, awayXg));
    }
    return scorelineGrid(homeXg, awayXg, function (h, a) {
      var total = h + a;
      if (marketKey === "double_chance_home_draw") return h >= a;
      if (marketKey === "double_chance_draw_away") return a >= h;
      if (marketKey === "home_draw_over15") return total >= 2 && h >= a;
      if (marketKey === "draw_away_over15") return total >= 2 && a >= h;
      return false;
    });
  }

  function scorelineGrid(homeXg, awayXg, predicate) {
    var total = 0;
    for (var h = 0; h <= 12; h++) {
      for (var a = 0; a <= 12; a++) {
        if (predicate(h, a)) total += poissonPmf(h, homeXg) * poissonPmf(a, awayXg);
      }
    }
    return total;
  }

  function priceLeg(probability, odds) {
    var edge = probability * odds - 1;
    var verdict = edge >= MIN_EDGE ? "consider" : "skip";
    var breakEven = 1 / odds;
    var reason;
    if (verdict === "consider") {
      reason = "Positive edge: " + pct(probability, 0) + " at " + odds.toFixed(2) +
        " vs " + pct(breakEven, 1) + " break-even.";
    } else if (edge < 0) {
      reason = "Negative edge: " + pct(probability, 0) + " at " + odds.toFixed(2) +
        " needs " + pct(breakEven, 1) + " to break even.";
    } else {
      reason = "Edge " + signedPct(edge) + " is below the 3% minimum (needs " +
        pct(breakEven, 1) + " to break even).";
    }
    return {
      probability: probability, odds: odds,
      fairPrice: probability > 0 ? 1 / probability : Infinity,
      breakEven: breakEven, edge: edge, verdict: verdict, reason: reason
    };
  }

  function stakeSuggestion(bankroll, slipEdge, mode) {
    var cap = mode === "lottery" ? 0.002 : 0.02;
    var maxStake = bankroll * cap;
    var label = mode === "lottery" ? "Lottery slip" : "Main slip";
    if (slipEdge <= 0) {
      return { stake: 0, maxStake: maxStake, text: label + ": do not stake — slip edge is not positive." };
    }
    var fraction = Math.min(cap, slipEdge * 0.25);
    var stake = bankroll * fraction;
    return {
      stake: stake, maxStake: maxStake,
      text: label + ": suggested stake " + money(stake) + " (" + pct(fraction, 2) +
        " of bankroll, capped at " + pct(cap, 1) + "). Human approval required."
    };
  }

  function buildSlip(candidates, count, targetOdds) {
    var qualifying = candidates.filter(function (c) {
      return c.edge != null && c.edge >= MIN_EDGE;
    });
    qualifying.sort(function (a, b) {
      var pa = MARKET_PREFERENCE[a.market_key];
      var pb = MARKET_PREFERENCE[b.market_key];
      if (pa !== pb) return pa - pb;
      return b.edge - a.edge;
    });
    var selected = [];
    var seen = {};
    var combinedOdds = 1;
    qualifying.forEach(function (leg) {
      if (seen[leg.match_id]) return;
      if (count != null && selected.length >= count) return;
      if (targetOdds != null && combinedOdds >= targetOdds) return;
      selected.push(leg);
      seen[leg.match_id] = true;
      combinedOdds *= leg.odds;
    });
    var message = "";
    if (targetOdds != null && combinedOdds < targetOdds) {
      message = "Only " + selected.length + " legs qualify — target not forced.";
    } else if (count != null && selected.length < count) {
      message = "Only " + selected.length + " legs qualify — not forced.";
    }
    return { legs: selected, message: message };
  }

  function combinedSlip(legs) {
    var odds = 1, prob = 1;
    legs.forEach(function (l) { odds *= l.odds; prob *= l.probability; });
    return {
      combinedOdds: odds, combinedProbability: prob,
      breakEven: odds ? 1 / odds : 0, slipEdge: prob * odds - 1
    };
  }

  function weakestIndex(legs) {
    var idx = -1;
    legs.forEach(function (l, i) {
      if (idx < 0 || l.edge < legs[idx].edge ||
          (l.edge === legs[idx].edge && l.probability < legs[idx].probability)) idx = i;
    });
    return idx;
  }

  // ---------- Formatting / helpers ----------
  function pct(v, digits) { return (v * 100).toFixed(digits == null ? 0 : digits) + "%"; }
  function signedPct(v) { return (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%"; }
  function money(v) { return Math.round(v).toLocaleString(); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function initials(name) {
    var words = String(name).replace(/[^A-Za-z ]/g, " ").trim().split(/\s+/).filter(Boolean);
    if (!words.length) return "?";
    if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  var AVATAR_COLORS = ["#2F7CFF", "#7C3AED", "#0EA5E9", "#22C55E", "#F59E0B", "#EF4444", "#EC4899", "#14B8A6"];
  function avatarColor(name) {
    var hash = 0;
    for (var i = 0; i < String(name).length; i++) hash = (hash * 31 + String(name).charCodeAt(i)) >>> 0;
    return AVATAR_COLORS[hash % AVATAR_COLORS.length];
  }
  function teamChip(name) {
    return '<span class="avatar" style="background:' + avatarColor(name) + '">' + initials(name) + "</span>";
  }
  function edgePill(edge) {
    if (edge == null) return '<span class="pill warn">needs odds</span>';
    return '<span class="pill ' + (edge >= MIN_EDGE ? "good" : "bad") + '">' + signedPct(edge) + "</span>";
  }
  function toast(msg) {
    var el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { el.classList.add("hidden"); }, 2400);
  }
  function isoDate(offsetDays) {
    var d = new Date();
    d.setDate(d.getDate() + offsetDays);
    var m = String(d.getMonth() + 1).padStart(2, "0");
    var day = String(d.getDate()).padStart(2, "0");
    return d.getFullYear() + "-" + m + "-" + day;
  }
  var DAY_OFFSETS = { yesterday: -1, today: 0, tomorrow: 1 };
  var DAY_LABELS = { yesterday: "Yesterday", today: "Today", tomorrow: "Tomorrow" };

  // ---------- State ----------
  var state = {
    matchesByDay: {},       // day -> [matches with .priced]
    day: "today",
    league: "All",
    slip: [],
    bankroll: 10000,
    slipMode: "main",
    manualOdds: {},         // "matchId|market" -> {odds, source, time}
    savedSlips: [],         // [{id, label}]
    liveSlipId: "",
    buildMessage: "",
    backendError: "",
    calibrated: null,
    topMarket: "all", topLeague: "all", topKickoff: "all"
  };
  var liveTimer = null;
  var liveData = null;

  function loadPersisted() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      var p = JSON.parse(raw);
      if (p && Array.isArray(p.slip)) state.slip = p.slip;
      if (p && typeof p.bankroll === "number") state.bankroll = p.bankroll;
      if (p && p.slipMode) state.slipMode = p.slipMode;
      if (p && p.manualOdds) state.manualOdds = p.manualOdds;
      if (p && Array.isArray(p.savedSlips)) state.savedSlips = p.savedSlips;
      if (p && p.liveSlipId) state.liveSlipId = p.liveSlipId;
    } catch (e) { /* in-memory */ }
  }
  function persist() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        slip: state.slip, bankroll: state.bankroll, slipMode: state.slipMode,
        manualOdds: state.manualOdds, savedSlips: state.savedSlips,
        liveSlipId: state.liveSlipId
      }));
    } catch (e) { /* ignore */ }
  }

  // ---------- Backend data ----------
  function apiFetch(path, options) {
    return fetch(API_BASE + path, options).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (body) {
        if (!resp.ok) {
          var detail = body && body.detail;
          var err = new Error(
            (detail && detail.message) || ("Backend error " + resp.status));
          err.status = resp.status;
          err.code = detail && detail.error;
          throw err;
        }
        return body;
      });
    });
  }

  function effectiveOddsEntry(match, marketKey) {
    var manual = state.manualOdds[match.id + "|" + marketKey];
    if (manual) return manual;
    var entry = match.markets && match.markets[marketKey];
    return entry || null;
  }

  function priceMatch(match) {
    var hx = match.home_xg == null ? 1.35 : match.home_xg;
    var ax = match.away_xg == null ? 1.35 : match.away_xg;
    match.priced = MARKETS.map(function (mk) {
      var prob = modelProbability(mk.key, hx, ax);
      var entry = effectiveOddsEntry(match, mk.key);
      var odds = entry && entry.odds != null ? Number(entry.odds) : null;
      var base = {
        key: mk.key, label: mk.label, probability: prob,
        odds: odds, fairPrice: prob > 0 ? 1 / prob : Infinity,
        oddsSource: entry ? entry.source : null,
        oddsTime: entry ? entry.time : null
      };
      if (odds == null) {
        base.edge = null; base.breakEven = null; base.verdict = "needs odds";
        base.reason = "Needs odds — enter odds to price this leg.";
        return base;
      }
      var priced = priceLeg(prob, odds);
      base.edge = priced.edge; base.breakEven = priced.breakEven;
      base.verdict = priced.verdict; base.reason = priced.reason;
      return base;
    });
  }

  function loadDay(dayKey) {
    if (state.matchesByDay[dayKey]) return Promise.resolve(state.matchesByDay[dayKey]);
    var offset = DAY_OFFSETS[dayKey] || 0;
    return apiFetch("/fixtures?date=" + isoDate(offset)).then(function (data) {
      var matches = (data.matches || []).map(function (m) {
        m.day = dayKey;
        priceMatch(m);
        return m;
      });
      state.matchesByDay[dayKey] = matches;
      state.backendError = "";
      setDataBadge(data);
      return matches;
    });
  }

  function setDataBadge(data) {
    var badge = document.getElementById("dataBadge");
    var note = document.getElementById("dataNote");
    if (data && data.sample) {
      badge.textContent = "SAMPLE";
      badge.className = "sample-badge";
      note.textContent = "Sample data — fixtures, xG and odds are illustrative, not live. Probabilities are estimates.";
    } else {
      badge.textContent = "LIVE";
      badge.className = "sample-badge live-badge";
      note.textContent = "Live fixtures · probabilities are model estimates from recent form, not certainties.";
    }
    badge.classList.remove("hidden");
  }

  function backendErrorCard(context) {
    var msg = state.backendError || "Backend unreachable.";
    var hint = /Connect API key/.test(msg)
      ? msg
      : msg + " Start the backend with: cd backend && uvicorn main:app --reload";
    return '<div class="card empty-state"><strong>Live data unavailable</strong><br>' +
      esc(hint) + '<br><br><button type="button" class="add-btn" id="retryLoad">Retry</button></div>';
  }

  function findMatch(matchId) {
    var found = null;
    Object.keys(state.matchesByDay).forEach(function (day) {
      state.matchesByDay[day].forEach(function (m) {
        if (String(m.id) === String(matchId)) found = m;
      });
    });
    return found;
  }

  function allPricedLegs() {
    var legs = [];
    Object.keys(state.matchesByDay).forEach(function (day) {
      state.matchesByDay[day].forEach(function (m) {
        m.priced.forEach(function (p) {
          legs.push({
            match_id: String(m.id), match: m.home + " vs " + m.away,
            home: m.home, away: m.away, league: m.league, day: m.day,
            kickoff: m.kickoff, status: m.status, score: m.score,
            market_key: p.key, market: p.label,
            probability: p.probability, odds: p.odds, edge: p.edge,
            verdict: p.verdict, fair_price: p.fairPrice,
            break_even: p.breakEven, reason: p.reason,
            odds_source: p.oddsSource, odds_time: p.oddsTime
          });
        });
      });
    });
    return legs;
  }

  // ---------- Slip ----------
  function slipHas(matchId, marketKey) {
    return state.slip.some(function (l) {
      return String(l.match_id) === String(matchId) && l.market_key === marketKey;
    });
  }

  function addToSlip(leg) {
    if (leg.odds == null) { toast("Needs odds first — enter odds on the match"); return; }
    if (slipHas(leg.match_id, leg.market_key)) { toast("Already in your slip"); return; }
    state.slip.push({
      match_id: String(leg.match_id), match: leg.match, home: leg.home, away: leg.away,
      league: leg.league, day: leg.day, kickoff: leg.kickoff,
      market_key: leg.market_key, market: leg.market,
      probability: leg.probability, odds: leg.odds, edge: leg.edge, verdict: leg.verdict
    });
    state.buildMessage = "";
    persist(); updateBadge(); renderSlip(); refreshAddButtons();
    toast("Added to slip");
  }

  function removeFromSlip(index) {
    state.slip.splice(index, 1);
    state.buildMessage = "";
    persist(); updateBadge(); renderSlip(); refreshAddButtons();
  }

  function refreshAddButtons() {
    document.querySelectorAll("[data-add]").forEach(function (btn) {
      var parts = btn.getAttribute("data-add").split("|");
      var added = slipHas(parts[0], parts[1]);
      btn.textContent = added ? "Added ✓" : "Add to slip";
      btn.classList.toggle("added", added);
    });
  }

  function updateBadge() {
    var badge = document.getElementById("slipBadge");
    if (!state.slip.length) { badge.classList.add("hidden"); return; }
    var c = combinedSlip(state.slip);
    document.getElementById("slipBadgeText").textContent =
      "Slip · " + state.slip.length + (state.slip.length === 1 ? " leg" : " legs") +
      " · " + c.combinedOdds.toFixed(2);
    badge.classList.remove("hidden");
  }

  // ---------- Principles (mirror of backend checks, for display) ----------
  function principlesFor(match, priced) {
    var checks = [];
    function add(rule, passed, detail) {
      checks.push({ rule: rule, passed: passed, detail: detail });
    }
    if (priced.odds == null) {
      add("priced with odds", false, "Needs odds before it can be priced.");
    } else if (priced.edge >= MIN_EDGE) {
      add("edge ≥ 3%", true, "Edge " + signedPct(priced.edge) + " meets the 3% minimum.");
    } else {
      add("edge ≥ 3%", false, "Edge " + signedPct(priced.edge) + " is below the 3% minimum - skip.");
    }
    if (priced.key === "over15" || priced.key === "over25") {
      add("total-goals preferred", true, "Total-goals market - preferred by GB Rules.");
    } else if (priced.key === "home_draw_over15" || priced.key === "draw_away_over15") {
      add("total-goals preferred", true, "Double Chance & Over 1.5 keeps a total-goals core.");
    } else if (priced.key === "btts") {
      var over15 = match.priced.find(function (p) { return p.key === "over15"; });
      if (over15 && over15.edge != null && priced.edge != null) {
        var muchBetter = priced.edge >= over15.edge + 0.10;
        add("prefer Over 1.5 over BTTS", muchBetter,
          "BTTS edge " + signedPct(priced.edge) + " vs Over 1.5 edge " + signedPct(over15.edge) +
          (muchBetter ? " - BTTS is clearly much better." : " - Over 1.5 preferred unless BTTS is much better."));
      } else {
        add("prefer Over 1.5 over BTTS", false,
          "BTTS is a team-goals market; Over 1.5 preferred unless BTTS odds are clearly much better.");
      }
    } else if (priced.key.indexOf("double_chance") === 0) {
      add("no straight win on shaky teams", true, "Double Chance used instead of a straight win.");
    }
    return checks;
  }

  // ---------- Rendering ----------
  function showScreen(name) {
    document.querySelectorAll(".screen").forEach(function (s) {
      s.classList.toggle("active", s.id === "screen-" + name);
    });
    document.querySelectorAll(".nav-btn").forEach(function (b) {
      b.classList.toggle("active", b.getAttribute("data-screen") === name);
    });
    stopLivePolling();
    if (name === "top") renderTop();
    if (name === "slip") renderSlip();
    if (name === "live") {
      renderLive();
      startLivePolling();
      if (state.liveSlipId) loadLive(true);
    }
    window.scrollTo(0, 0);
  }

  function renderToday() {
    var strip = document.getElementById("dateStrip");
    strip.innerHTML = ["yesterday", "today", "tomorrow"].map(function (k) {
      var sample = (state.matchesByDay[k] || [])[0];
      var sub = sample ? sample.dateLabel : isoDate(DAY_OFFSETS[k]);
      return '<button type="button" class="date-btn' + (state.day === k ? " active" : "") +
        '" data-day="' + k + '">' + DAY_LABELS[k] + "<small>" + esc(sub) + "</small></button>";
    }).join("");

    var container = document.getElementById("todayMatches");
    if (state.backendError) { container.innerHTML = backendErrorCard(); bindRetry(); return; }
    var matches = (state.matchesByDay[state.day] || []).filter(function (m) {
      return state.league === "All" || m.league === state.league;
    });
    var leaguesPresent = [];
    (state.matchesByDay[state.day] || []).forEach(function (m) {
      if (leaguesPresent.indexOf(m.league) < 0) leaguesPresent.push(m.league);
    });
    document.getElementById("leagueChips").innerHTML =
      ["All"].concat(leaguesPresent).map(function (l) {
        return '<button type="button" class="chip' + (state.league === l ? " active" : "") +
          '" data-league="' + esc(l) + '">' + esc(l) + "</button>";
      }).join("");

    if (!matches.length) {
      container.innerHTML = '<div class="card empty-state">No live matches for this filter.</div>';
      return;
    }
    var html = "";
    leaguesPresent.forEach(function (league) {
      var inLeague = matches.filter(function (m) { return m.league === league; });
      if (!inLeague.length) return;
      html += '<h3 class="section-title">' + esc(league) + "</h3>";
      inLeague.forEach(function (m) {
        var withOdds = m.priced.filter(function (p) { return p.odds != null; });
        var best = withOdds.length
          ? withOdds.reduce(function (a, b) { return b.edge > a.edge ? b : a; })
          : null;
        var when = m.score
          ? "FT " + m.score.home + " - " + m.score.away
          : (m.minute != null ? m.minute + "' · " + m.kickoff : m.kickoff);
        html +=
          '<article class="match-card" data-match="' + esc(m.id) + '">' +
            '<div class="match-top"><span class="kickoff">' + esc(when) + " · " + esc(m.dateLabel) + "</span>" +
            '<span class="pill neutral">xG ' + m.home_xg.toFixed(1) + " - " + m.away_xg.toFixed(1) + "</span></div>" +
            '<div class="teams-row">' +
              '<div class="team">' + teamChip(m.home) + '<span class="team-name">' + esc(m.home) + "</span></div>" +
              '<span class="vs">VS</span>' +
              '<div class="team away"><span class="team-name">' + esc(m.away) + "</span>" + teamChip(m.away) + "</div>" +
            "</div>" +
            '<div class="match-bottom">' +
            (best
              ? '<span class="best-label">Best: ' + esc(best.label) + "</span>" + edgePill(best.edge)
              : '<span class="best-label">No odds yet</span><span class="pill warn">needs odds</span>') +
            "</div></article>";
      });
    });
    container.innerHTML = html;
  }

  function bindRetry() {
    var btn = document.getElementById("retryLoad");
    if (btn) btn.addEventListener("click", function () { init(); });
  }

  function ringSvg(probability, good) {
    var c = 2 * Math.PI * 22;
    var filled = Math.max(0, Math.min(1, probability)) * c;
    var color = good ? "var(--green)" : "var(--red)";
    return '<span class="ring"><svg width="52" height="52" viewBox="0 0 52 52">' +
      '<circle cx="26" cy="26" r="22" fill="none" stroke="#232B36" stroke-width="5"/>' +
      '<circle cx="26" cy="26" r="22" fill="none" stroke="' + color + '" stroke-width="5" ' +
      'stroke-linecap="round" stroke-dasharray="' + filled.toFixed(1) + " " + c.toFixed(1) + '"/>' +
      '</svg><span class="ring-center">' + pct(probability, 0) + "</span></span>";
  }

  function populateTopFilters() {
    var dayMatches = state.matchesByDay[state.day] || [];
    var leagues = [];
    dayMatches.forEach(function (m) {
      if (leagues.indexOf(m.league) < 0) leagues.push(m.league);
    });
    var marketSel = document.getElementById("topMarketFilter");
    var leagueSel = document.getElementById("topLeagueFilter");
    marketSel.innerHTML = '<option value="all">All markets</option>' +
      MARKETS.map(function (mk) { return '<option value="' + mk.key + '">' + mk.label + "</option>"; }).join("");
    leagueSel.innerHTML = '<option value="all">All leagues</option>' +
      leagues.map(function (l) { return '<option value="' + esc(l) + '">' + esc(l) + "</option>"; }).join("");
    marketSel.value = state.topMarket;
    leagueSel.value = state.topLeague;
    document.getElementById("topKickoffFilter").value = state.topKickoff;
  }

  function kickoffBucket(kickoff) {
    if (!kickoff || kickoff.indexOf(":") < 0) return "evening";
    var hour = parseInt(kickoff.split(":")[0], 10);
    return hour < 16 ? "early" : "evening";
  }

  function renderTop() {
    populateTopFilters();
    var box = document.getElementById("topLegs");
    var stats = document.getElementById("topStats");
    if (state.backendError) {
      stats.innerHTML = "";
      box.innerHTML = backendErrorCard(); bindRetry(); return;
    }
    var all = allPricedLegs().filter(function (l) { return l.day === state.day; });
    var qualifyingAll = all.filter(function (l) { return l.edge != null && l.edge >= MIN_EDGE; });
    var avgEdge = qualifyingAll.length
      ? qualifyingAll.reduce(function (s, l) { return s + l.edge; }, 0) / qualifyingAll.length
      : 0;
    stats.innerHTML =
      '<div><div class="stat-num">' + all.length + '</div><div class="stat-label">legs priced today</div></div>' +
      '<div><div class="stat-num" style="color:var(--green)">' + qualifyingAll.length + '</div><div class="stat-label">legs that qualify (edge ≥ 3%)</div></div>' +
      '<div><div class="stat-num">' + signedPct(avgEdge) + '</div><div class="stat-label">average edge of qualifying legs</div></div>';

    var legs = all.filter(function (l) {
      if (state.topMarket !== "all" && l.market_key !== state.topMarket) return false;
      if (state.topLeague !== "all" && l.league !== state.topLeague) return false;
      if (state.topKickoff !== "all" && kickoffBucket(l.kickoff) !== state.topKickoff) return false;
      return true;
    });
    legs.sort(function (a, b) {
      if (a.edge == null && b.edge == null) return 0;
      if (a.edge == null) return 1;
      if (b.edge == null) return -1;
      return b.edge - a.edge;
    });
    if (!legs.length) {
      box.innerHTML = '<div class="card empty-state">No legs match these filters.</div>';
      return;
    }
    box.innerHTML = legs.map(function (l) {
      var good = l.edge != null && l.edge >= MIN_EDGE;
      var needsOdds = l.odds == null;
      return '<article class="leg-card' + (good ? "" : " skip") + '">' +
        '<div class="leg-main">' +
          '<div class="leg-match">' + esc(l.match) + "</div>" +
          '<div class="leg-market">' + esc(l.market) + "</div>" +
          '<div class="leg-meta">' +
            (needsOdds
              ? "Fair price " + l.fair_price.toFixed(2) + " · no odds yet"
              : "Odds " + l.odds.toFixed(2) + " (" + esc(l.odds_source || "manual") + ") · fair " + l.fair_price.toFixed(2)) +
          "</div>" +
          '<p class="reason">' + esc(l.reason) + "</p>" +
        "</div>" +
        '<div class="leg-side">' + ringSvg(l.probability, good) + edgePill(l.edge) +
          (needsOdds
            ? '<button type="button" class="add-btn muted-add" data-needs-odds="' + esc(l.match_id) + '">Enter odds</button>'
            : '<button type="button" class="add-btn' + (good ? "" : " muted-add") + '" data-add="' +
              esc(l.match_id) + "|" + esc(l.market_key) + '">Add to slip</button>') +
        "</div></article>";
    }).join("");
    refreshAddButtons();
  }

  function formLine(label, form) {
    if (!form) return label + ": league-average fallback (no recent data)";
    return label + ": scored " + form.gf10 + "/game, conceded " + form.ga10 +
      "/game (last " + form.played + "; last 5: " + form.gf5 + " for, " + form.ga5 + " against)";
  }

  function openDetail(matchId) {
    var m = findMatch(matchId);
    if (!m) return;
    var rows = m.priced.map(function (p) {
      var good = p.verdict === "consider";
      var needsOdds = p.odds == null;
      var checks = principlesFor(m, p).map(function (c) {
        return '<span class="check ' + (c.passed ? "pass" : "fail") + '">' +
          (c.passed ? "✓ " : "✗ ") + esc(c.rule) + "</span>";
      }).join(" ");
      return '<div class="market-row' + (good ? "" : " skip") + '">' +
        '<div class="market-main">' +
          '<div class="market-name">' + esc(p.label) + (needsOdds ? ' <span class="pill warn">needs odds</span>' : "") + "</div>" +
          '<div class="market-numbers">Prob ' + pct(p.probability, 1) + " · Fair " + p.fairPrice.toFixed(2) +
          (needsOdds ? "" : " · Odds " + p.odds.toFixed(2) + " · Break-even " + pct(p.breakEven, 1) +
            " · " + esc(p.oddsSource || "manual") + (p.oddsTime ? " · " + esc(p.oddsTime) : "")) +
          "</div>" +
          '<p class="reason">' + esc(p.reason) + "</p>" +
          '<div class="checks">' + checks + "</div>" +
          '<div class="odds-entry"><label>Odds</label>' +
          '<input class="odds-input" type="number" step="0.01" min="1.01" inputmode="decimal" placeholder="e.g. 1.75" ' +
          'data-odds-input="' + esc(m.id) + "|" + esc(p.key) + '" value="' + (p.odds == null ? "" : p.odds) + '">' +
          "</div>" +
        "</div>" + edgePill(p.edge) +
        '<button type="button" class="add-btn' + (good ? "" : " muted-add") +
        '" data-add="' + esc(m.id) + "|" + esc(p.key) + '" ' + (needsOdds ? "disabled" : "") + ">Add</button></div>";
    }).join("");
    document.getElementById("detailContent").innerHTML =
      '<h3 class="sheet-title" id="detailTitle">' + esc(m.home) + " vs " + esc(m.away) + "</h3>" +
      '<p class="sheet-sub">' + esc(m.league) + " · " + esc(m.dateLabel) + " · " +
      (m.score ? "FT " + m.score.home + " - " + m.score.away : esc(m.kickoff)) +
      " · xG " + m.home_xg.toFixed(2) + " - " + m.away_xg.toFixed(2) + " (model estimate)</p>" +
      '<p class="reason form-line">' + esc(formLine(m.home, m.home_form)) + "<br>" +
      esc(formLine(m.away, m.away_form)) + "<br>League average goals/team/game: " +
      (m.form_inputs ? m.form_inputs.league_avg : "?") + ". Probabilities are model estimates.</p>" + rows;
    document.getElementById("detailOverlay").classList.remove("hidden");
    refreshAddButtons();
  }

  function renderBuilderControls() {
    document.getElementById("builderMarkets").innerHTML = MARKETS.map(function (mk) {
      var checked = mk.key === "over15" ? " checked" : "";
      return '<label><input type="checkbox" value="' + mk.key + '"' + checked + "> " + mk.label + "</label>";
    }).join("");
    var sel = document.getElementById("builderLeague");
    var current = sel.value || "All";
    sel.innerHTML = '<option value="All">All leagues</option>' +
      ALL_LEAGUES.map(function (l) { return '<option value="' + esc(l) + '">' + esc(l) + "</option>"; }).join("");
    sel.value = current && (current === "All" || ALL_LEAGUES.indexOf(current) >= 0) ? current : "All";
    var modeRadio = document.querySelector('input[name="slipMode"][value="' + state.slipMode + '"]');
    if (modeRadio) modeRadio.checked = true;
  }

  function runBuilder() {
    var day = document.getElementById("builderDay").value;
    var league = document.getElementById("builderLeague").value;
    var chosenMarkets = Array.prototype.map.call(
      document.querySelectorAll("#builderMarkets input:checked"),
      function (i) { return i.value; }
    );
    var mode = document.querySelector('input[name="builderMode"]:checked').value;
    var count = null, target = null;
    if (mode === "count") {
      count = Math.max(1, Math.min(30, parseInt(document.getElementById("builderCount").value, 10) || 3));
    } else {
      target = parseFloat(document.getElementById("builderTarget").value) || 5.0;
    }
    state.slipMode = document.querySelector('input[name="slipMode"]:checked').value;

    loadDay(day).then(function () {
      var candidates = allPricedLegs().filter(function (l) {
        return l.day === day && l.odds != null &&
          (league === "All" || l.league === league) &&
          chosenMarkets.indexOf(l.market_key) >= 0;
      });
      var built = buildSlip(candidates, count, target);
      state.slip = built.legs.map(function (l) {
        return {
          match_id: String(l.match_id), match: l.match, home: l.home, away: l.away,
          league: l.league, day: l.day, kickoff: l.kickoff,
          market_key: l.market_key, market: l.market,
          probability: l.probability, odds: l.odds, edge: l.edge, verdict: l.verdict
        };
      });
      state.buildMessage = built.message;
      persist();
      updateBadge();
      showScreen("slip");
      toast(built.message || ("Built slip: " + state.slip.length + " legs"));
    }).catch(function (err) {
      state.backendError = err.message;
      toast("Backend unavailable — cannot build from live data");
    });
  }

  function slipText() {
    var c = combinedSlip(state.slip);
    var stake = stakeSuggestion(state.bankroll, c.slipEdge, state.slipMode);
    var lines = ["GB Leg Pricer slip" + (state.slipMode === "lottery" ? " (LOTTERY)" : "") +
      " - probabilities are estimates:"];
    state.slip.forEach(function (l, i) {
      lines.push((i + 1) + ". " + l.match + " - " + l.market + " @" + l.odds.toFixed(2) +
        " | prob " + pct(l.probability, 1) + " | edge " + signedPct(l.edge));
    });
    lines.push("Combined odds: " + c.combinedOdds.toFixed(2) +
      " | Combined probability: " + pct(c.combinedProbability, 1) +
      " | Break-even: " + pct(c.breakEven, 1) + " | Slip edge: " + signedPct(c.slipEdge));
    lines.push(stake.stake > 0
      ? "Suggested stake: " + money(stake.stake) + " (" + state.slipMode + ", human approval required)"
      : "Suggested stake: 0 - do not stake");
    return lines.join("\n");
  }

  function renderSlip() {
    var notice = document.getElementById("buildNotice");
    notice.innerHTML = state.buildMessage
      ? '<div class="warn-banner">' + esc(state.buildMessage) + "</div>" : "";

    var body = document.getElementById("slipBody");
    if (!state.slip.length) {
      body.innerHTML = '<div class="card empty-state">Your slip is empty.<br>' +
        "Add legs from Today or Top Legs — only positive-edge legs are<br>recommended. Nothing is forced.</div>";
      return;
    }

    var seen = {}, overlap = false;
    state.slip.forEach(function (l) {
      if (seen[l.match_id]) overlap = true;
      seen[l.match_id] = true;
    });
    var negative = state.slip.some(function (l) { return l.edge < MIN_EDGE; });
    var weakIdx = state.slip.length > 1 ? weakestIndex(state.slip) : -1;

    var html = "";
    if (overlap) html += '<div class="warn-banner">Warning: two legs share the same match. Combined probability assumes independence, so true risk is higher.</div>';
    if (negative) html += '<div class="warn-banner">This slip includes a leg below the 3% edge minimum. It is shown honestly — consider removing it.</div>';
    if (state.slipMode === "lottery") html += '<div class="warn-banner">LOTTERY slip — long-shot combination with a tiny stake only. Not the main slip.</div>';

    html += state.slip.map(function (l, i) {
      var weakCls = i === weakIdx ? (l.edge < MIN_EDGE ? " weakest weakest-bad" : " weakest") : "";
      var flag = i === weakIdx ? '<span class="pill warn">weakest</span>' : "";
      return '<article class="card slip-leg' + weakCls + '">' +
        '<div class="leg-main">' +
          '<div class="leg-match">' + esc(l.match) + " " + flag + "</div>" +
          '<div class="leg-market">' + esc(l.market) + "</div>" +
          '<div class="leg-meta">Odds ' + l.odds.toFixed(2) + " · Prob " + pct(l.probability, 1) +
          " · Edge " + signedPct(l.edge) + "</div>" +
        "</div>" + edgePill(l.edge) +
        '<button type="button" class="remove-btn" data-remove="' + i + '">Remove</button></article>';
    }).join("");

    if (state.slip.length > 1) {
      html += '<button type="button" class="ghost-btn" id="removeWeakest">Remove weakest leg</button>';
    }

    var c = combinedSlip(state.slip);
    var stake = stakeSuggestion(state.bankroll, c.slipEdge, state.slipMode);
    html += '<div class="card summary-card"><div class="summary-grid">' +
      '<div class="summary-item"><div class="s-label">Combined odds</div><div class="s-value">' + c.combinedOdds.toFixed(2) + "</div></div>" +
      '<div class="summary-item"><div class="s-label">Combined probability</div><div class="s-value">' + pct(c.combinedProbability, 1) + "</div></div>" +
      '<div class="summary-item"><div class="s-label">Break-even probability</div><div class="s-value">' + pct(c.breakEven, 1) + "</div></div>" +
      '<div class="summary-item"><div class="s-label">Slip edge</div><div class="s-value" style="color:' +
        (c.slipEdge >= 0 ? "var(--green)" : "var(--red)") + '">' + signedPct(c.slipEdge) + "</div></div>" +
      "</div>" +
      '<label class="field-label" for="bankrollInput">Bankroll</label>' +
      '<input id="bankrollInput" class="input" type="number" min="0" step="10" value="' + state.bankroll + '" inputmode="numeric">' +
      '<p class="reason" id="stakeText">' + esc(stake.text) +
      (stake.stake > 0 ? " Suggested stake: <strong>" + money(stake.stake) + "</strong> of max " + money(stake.maxStake) + "." : "") +
      "</p></div>";

    html += '<div class="slip-actions">' +
      '<button type="button" class="primary-btn" id="copySlip">Copy slip</button>' +
      '<button type="button" class="ghost-btn" id="clearSlip">Clear</button></div>';
    html += '<div class="slip-actions">' +
      '<button type="button" class="primary-btn" id="shareSlip">Share slip</button>' +
      '<button type="button" class="ghost-btn" id="trackLive">Save for live tracking</button></div>';
    html += '<p class="bookie-note">Booking codes are created on the bookmaker site — this slip is priced and ready to enter. Probabilities are estimates; no bet is placed for you.</p>';

    body.innerHTML = html;

    document.getElementById("bankrollInput").addEventListener("input", function (e) {
      var v = parseFloat(e.target.value);
      state.bankroll = isNaN(v) || v < 0 ? 0 : v;
      persist();
      var s2 = stakeSuggestion(state.bankroll, c.slipEdge, state.slipMode);
      document.getElementById("stakeText").textContent = s2.text +
        (s2.stake > 0 ? " Suggested stake: " + money(s2.stake) + " of max " + money(s2.maxStake) + "." : "");
    });
    var clearBtn = document.getElementById("clearSlip");
    if (clearBtn) clearBtn.addEventListener("click", function () {
      state.slip = []; state.buildMessage = "";
      persist(); updateBadge(); renderSlip(); refreshAddButtons();
      toast("Slip cleared");
    });
    var copyBtn = document.getElementById("copySlip");
    if (copyBtn) copyBtn.addEventListener("click", copySlipText);
    var shareBtn = document.getElementById("shareSlip");
    if (shareBtn) shareBtn.addEventListener("click", shareSlip);
    var trackBtn = document.getElementById("trackLive");
    if (trackBtn) trackBtn.addEventListener("click", saveSlipForLive);
    var weakBtn = document.getElementById("removeWeakest");
    if (weakBtn) weakBtn.addEventListener("click", function () {
      var idx = weakestIndex(state.slip);
      if (idx >= 0) removeFromSlip(idx);
    });
  }

  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (e) { /* ignore */ }
    document.body.removeChild(ta);
  }

  function copySlipText() {
    if (!state.slip.length) { toast("Slip is empty"); return; }
    var text = slipText();
    function done() { toast("Slip copied"); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else { fallbackCopy(text); done(); }
  }

  function shareSlip() {
    if (!state.slip.length) { toast("Slip is empty"); return; }
    var url = "https://t.me/share/url?url=" + encodeURIComponent(window.location.href) +
      "&text=" + encodeURIComponent(slipText());
    if (tg && tg.openTelegramLink) tg.openTelegramLink(url);
    else window.open(url, "_blank");
  }

  function saveSlipForLive() {
    if (!state.slip.length) { toast("Slip is empty"); return; }
    var payload = {
      legs: state.slip.map(function (l) {
        return {
          match_id: String(l.match_id), match: l.match, home: l.home, away: l.away,
          market: l.market, market_key: l.market_key,
          probability: l.probability, odds: l.odds, edge: l.edge
        };
      })
    };
    apiFetch("/slips", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (res) {
      state.savedSlips.push({
        id: res.slip_id,
        label: state.slip.length + " legs · " + new Date().toLocaleString()
      });
      state.liveSlipId = res.slip_id;
      persist();
      toast("Saved for live tracking");
      showScreen("live");
    }).catch(function (err) {
      toast("Backend unavailable: " + err.message);
    });
  }

  // ---------- Live view + calibration ----------
  function statePill(stateValue) {
    var map = {
      landed: "good", on_track: "neutral", weakening: "warn",
      danger: "bad", dead: "bad", scheduled: "neutral", not_found: "bad"
    };
    var label = {
      landed: "Landed ✓", on_track: "On track", weakening: "Weakening",
      danger: "In danger", dead: "Dead", scheduled: "Scheduled", not_found: "Not found"
    }[stateValue] || stateValue;
    return '<span class="pill ' + (map[stateValue] || "neutral") + '">' + esc(label) + "</span>";
  }

  function startLivePolling() {
    stopLivePolling();
    liveTimer = setInterval(function () {
      if (document.getElementById("screen-live").classList.contains("active") && state.liveSlipId) {
        loadLive(false);
      }
    }, 60000);
  }
  function stopLivePolling() {
    if (liveTimer) { clearInterval(liveTimer); liveTimer = null; }
  }

  function loadLive(render) {
    if (!state.liveSlipId) { renderLive(); return Promise.resolve(null); }
    return apiFetch("/live?slip_id=" + encodeURIComponent(state.liveSlipId))
      .then(function (data) {
        liveData = data;
        state.backendError = "";
        if (render !== false) renderLive();
        return data;
      })
      .catch(function (err) {
        state.backendError = err.message;
        liveData = null;
        if (render !== false) renderLive();
        return null;
      });
  }

  function loadCalibration() {
    return apiFetch("/log").then(function (data) {
      state.calibrated = data;
      return data;
    }).catch(function () { return null; });
  }

  function calibrationHtml() {
    var cal = state.calibrated && state.calibrated.calibration;
    if (!cal || !cal.n) {
      return '<div class="card summary-card"><h3 class="sheet-title">Calibration</h3>' +
        '<p class="reason">No finished legs logged yet. Use “Save finished legs to log” on a live slip after matches finish, then calibration (hit rate by probability band + Brier score) appears here.</p></div>';
    }
    var bands = cal.bands.map(function (b) {
      return '<div class="cal-row"><span>' + esc(b.band) + "</span><span>n=" + b.n +
        "</span><span>hit " + (b.hit_rate == null ? "—" : pct(b.hit_rate, 0)) +
        "</span><span>avg prob " + (b.avg_probability == null ? "—" : pct(b.avg_probability, 0)) + "</span></div>";
    }).join("");
    return '<div class="card summary-card"><h3 class="sheet-title">Calibration</h3>' +
      '<p class="reason">Logged legs: ' + cal.n + " · Wins: " + cal.wins +
      " · Hit rate: " + (cal.hit_rate == null ? "n/a" : pct(cal.hit_rate, 1)) +
      " · Brier score: " + cal.brier_score + " (lower is better)</p>" +
      '<div class="cal-head"><span>Probability band</span><span>Legs</span><span>Hit rate</span><span>Avg prob</span></div>' +
      bands + "</div>";
  }

  function renderLive() {
    var body = document.getElementById("liveBody");
    var html = "";
    if (state.savedSlips.length) {
      html += '<label class="field-label" for="liveSlipSelect">Saved slip</label>' +
        '<select id="liveSlipSelect" class="select">' +
        state.savedSlips.map(function (s) {
          return '<option value="' + esc(s.id) + '"' +
            (s.id === state.liveSlipId ? " selected" : "") + ">" + esc(s.label) + "</option>";
        }).join("") + "</select>";
    }
    if (state.backendError) {
      html += backendErrorCard();
    } else if (!state.savedSlips.length) {
      html += '<div class="card empty-state">No slip saved for live tracking yet.<br>' +
        "Build or add legs in My Slip, then tap “Save for live tracking”.</div>";
    } else if (!liveData) {
      html += '<div class="card empty-state">Press Refresh to load live scores (polls every 60s while this screen is open).</div>';
    } else {
      var advice = liveData.advice || {};
      var adviceCls = advice.advice === "dead" ? "bad"
        : advice.advice === "consider_cash_out" ? "warn" : "good";
      html += '<div class="warn-banner advice-' + adviceCls + '"><strong>Slip advice: ' +
        esc(advice.advice || "hold") + "</strong> — " + esc(advice.reason || "") +
        "<br><span class='reason'>Advice only — never auto cash-out, never place or modify a bet.</span></div>";
      html += (liveData.legs || []).map(function (l) {
        return '<article class="card slip-leg">' +
          '<div class="leg-main">' +
            '<div class="leg-match">' + esc(l.match) + "</div>" +
            '<div class="leg-market">' + esc(l.market) + "</div>" +
            '<div class="leg-meta">' + esc(l.detail || "") +
            (l.minute != null && l.score ? " · " + l.minute + "'" : "") + "</div>" +
          "</div>" + statePill(l.state) + "</article>";
      }).join("");
    }
    html += '<div class="slip-actions">' +
      '<button type="button" class="primary-btn" id="liveRefresh">Refresh now</button>' +
      '<button type="button" class="ghost-btn" id="saveFinished">Save finished legs to log</button></div>';
    html += calibrationHtml();
    body.innerHTML = html;

    var sel = document.getElementById("liveSlipSelect");
    if (sel) sel.addEventListener("change", function () {
      state.liveSlipId = sel.value;
      liveData = null;
      persist();
      loadLive(true);
    });
    bindRetry();
    var refreshBtn = document.getElementById("liveRefresh");
    if (refreshBtn) refreshBtn.addEventListener("click", function () { loadLive(true); });
    var saveBtn = document.getElementById("saveFinished");
    if (saveBtn) saveBtn.addEventListener("click", saveFinishedLegs);
    loadCalibration().then(function () {
      var calEls = body.querySelectorAll(".summary-card");
      if (calEls.length && document.getElementById("screen-live").classList.contains("active")) {
        calEls[calEls.length - 1].outerHTML = calibrationHtml();
      }
    });
  }

  function saveFinishedLegs() {
    if (!liveData || !liveData.legs) { toast("Refresh live scores first"); return; }
    var finished = liveData.legs.filter(function (l) {
      return l.state === "landed" || l.state === "dead";
    });
    if (!finished.length) { toast("No finished legs yet"); return; }
    var payload = {
      legs: finished.map(function (l) {
        return {
          match: l.match, market: l.market, market_key: l.market_key,
          probability: l.probability, odds: l.odds, edge: l.edge,
          outcome: l.state === "landed" ? "win" : "loss"
        };
      })
    };
    apiFetch("/log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (res) {
      toast("Saved " + res.saved + " finished leg(s) to log");
      return loadCalibration();
    }).then(function () { renderLive(); })
      .catch(function (err) { toast("Could not save: " + err.message); });
  }

  // ---------- Events ----------
  document.querySelectorAll(".nav-btn").forEach(function (btn) {
    btn.addEventListener("click", function () { showScreen(btn.getAttribute("data-screen")); });
  });
  document.getElementById("slipBadge").addEventListener("click", function () { showScreen("slip"); });
  document.getElementById("detailClose").addEventListener("click", function () {
    document.getElementById("detailOverlay").classList.add("hidden");
  });
  document.getElementById("detailOverlay").addEventListener("click", function (e) {
    if (e.target === e.currentTarget) e.currentTarget.classList.add("hidden");
  });
  document.getElementById("buildButton").addEventListener("click", runBuilder);
  document.querySelectorAll('input[name="builderMode"]').forEach(function (r) {
    r.addEventListener("change", function () {
      var isTarget = document.querySelector('input[name="builderMode"]:checked').value === "target";
      document.getElementById("builderCount").classList.toggle("hidden", isTarget);
      document.getElementById("builderTarget").classList.toggle("hidden", !isTarget);
    });
  });
  document.getElementById("topMarketFilter").addEventListener("change", function (e) {
    state.topMarket = e.target.value; renderTop();
  });
  document.getElementById("topLeagueFilter").addEventListener("change", function (e) {
    state.topLeague = e.target.value; renderTop();
  });
  document.getElementById("topKickoffFilter").addEventListener("change", function (e) {
    state.topKickoff = e.target.value; renderTop();
  });

  document.addEventListener("click", function (e) {
    var needsBtn = e.target.closest("[data-needs-odds]");
    if (needsBtn) { openDetail(needsBtn.getAttribute("data-needs-odds")); return; }
    var addBtn = e.target.closest("[data-add]");
    if (addBtn && !addBtn.disabled) {
      var parts = addBtn.getAttribute("data-add").split("|");
      var leg = allPricedLegs().find(function (l) {
        return String(l.match_id) === parts[0] && l.market_key === parts[1];
      });
      if (leg) addToSlip(leg);
      return;
    }
    var removeBtn = e.target.closest("[data-remove]");
    if (removeBtn) { removeFromSlip(parseInt(removeBtn.getAttribute("data-remove"), 10)); return; }
    var dayBtn = e.target.closest("[data-day]");
    if (dayBtn) {
      state.day = dayBtn.getAttribute("data-day");
      loadDay(state.day).then(function () {
        renderToday();
        if (document.getElementById("screen-top").classList.contains("active")) renderTop();
      }).catch(function (err) {
        state.backendError = err.message;
        renderToday();
      });
      return;
    }
    var chipBtn = e.target.closest("[data-league]");
    if (chipBtn) {
      state.league = chipBtn.getAttribute("data-league");
      renderToday();
      return;
    }
    var card = e.target.closest("[data-match]");
    if (card) openDetail(card.getAttribute("data-match"));
  });

  document.addEventListener("change", function (e) {
    var input = e.target.closest("[data-odds-input]");
    if (!input) return;
    var parts = input.getAttribute("data-odds-input").split("|");
    var key = parts[0] + "|" + parts[1];
    var value = parseFloat(input.value);
    if (input.value.trim() === "") {
      delete state.manualOdds[key];
    } else if (!isNaN(value) && value > 1.0) {
      state.manualOdds[key] = {
        odds: value, source: "manual",
        time: new Date().toISOString()
      };
    } else {
      toast("Odds must be a number above 1.0");
      return;
    }
    persist();
    var match = findMatch(parts[0]);
    if (match) {
      priceMatch(match);
      openDetail(match.id);
      renderToday();
    }
  });

  // ---------- Init ----------
  function init() {
    state.backendError = "";
    loadPersisted();
    renderBuilderControls();
    updateBadge();
    loadDay(state.day).then(function () {
      renderToday();
      renderTop();
      renderSlip();
      populateTopFilters();
    }).catch(function (err) {
      state.backendError = err.message;
      renderToday();
      renderTop();
      renderSlip();
    });
    loadCalibration();
  }
  init();
})();
