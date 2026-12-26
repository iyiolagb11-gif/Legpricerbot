/*
 * GB Leg Pricer - Telegram Mini App (v1 shell, sample data)
 *
 * Plain JS, no build step. Pricing mirrors backend/pricing.py exactly:
 *   fair_price = 1 / probability, edge = probability * odds - 1,
 *   verdict "consider" only if edge >= 0.03.
 *   P(Over 1.5) = 1 - e^-lambda * (1 + lambda), lambda = home_xg + away_xg.
 *
 * Data comes from sample_data.json now; real API data can replace it
 * later without touching this UI (same shape).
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
  var MIN_EDGE = 0.03;
  var MAX_STAKE_FRACTION = 0.02;
  var STORAGE_KEY = "gblegpricer.slip.v1";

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
      probability: probability,
      odds: odds,
      fairPrice: probability > 0 ? 1 / probability : Infinity,
      breakEven: breakEven,
      edge: edge,
      verdict: verdict,
      reason: reason
    };
  }

  function stakeSuggestion(bankroll, slipEdge) {
    var maxStake = bankroll * MAX_STAKE_FRACTION;
    if (slipEdge <= 0) {
      return { stake: 0, maxStake: maxStake, text: "Do not stake — slip edge is not positive." };
    }
    var fraction = Math.min(MAX_STAKE_FRACTION, slipEdge * 0.25);
    var stake = bankroll * fraction;
    return {
      stake: stake, maxStake: maxStake,
      text: "Suggested stake " + money(stake) + " (" + pct(fraction, 2) +
        " of bankroll, capped at 2%). Human approval required."
    };
  }

  // GB Rules: qualifying only, one per match, total-goals preferred,
  // never force a target.
  function buildSlip(candidates, count, targetOdds) {
    var qualifying = candidates.filter(function (c) { return c.edge >= MIN_EDGE; });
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
      message = "Only " + selected.length + " legs qualify.";
    }
    return { legs: selected, message: message };
  }

  function combinedSlip(legs) {
    var odds = 1, prob = 1;
    legs.forEach(function (l) { odds *= l.odds; prob *= l.probability; });
    return {
      combinedOdds: odds,
      combinedProbability: prob,
      breakEven: odds ? 1 / odds : 0,
      slipEdge: prob * odds - 1
    };
  }

  // ---------- Formatting / helpers ----------
  function pct(v, digits) { return (v * 100).toFixed(digits == null ? 0 : digits) + "%"; }
  function signedPct(v) { return (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%"; }
  function money(v) { return Math.round(v).toLocaleString(); }
  function initials(name) {
    var words = name.replace(/[^A-Za-z ]/g, " ").trim().split(/\s+/).filter(Boolean);
    if (!words.length) return "?";
    if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  var AVATAR_COLORS = ["#2F7CFF", "#7C3AED", "#0EA5E9", "#22C55E", "#F59E0B", "#EF4444", "#EC4899", "#14B8A6"];
  function avatarColor(name) {
    var hash = 0;
    for (var i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
    return AVATAR_COLORS[hash % AVATAR_COLORS.length];
  }
  function teamChip(name) {
    return '<span class="avatar" style="background:' + avatarColor(name) + '">' + initials(name) + "</span>";
  }
  function edgePill(edge) {
    var cls = edge >= MIN_EDGE ? "good" : "bad";
    return '<span class="pill ' + cls + '">' + signedPct(edge) + "</span>";
  }
  function toast(msg) {
    var el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { el.classList.add("hidden"); }, 2200);
  }

  // ---------- State ----------
  var state = {
    data: null,
    day: "today",
    league: "All",
    slip: [],
    bankroll: 10000,
    buildMessage: ""
  };

  function loadPersisted() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      var parsed = JSON.parse(raw);
      if (parsed && Array.isArray(parsed.slip)) state.slip = parsed.slip;
      if (parsed && typeof parsed.bankroll === "number") state.bankroll = parsed.bankroll;
    } catch (e) { /* storage unavailable - run in-memory */ }
  }
  function persist() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        slip: state.slip, bankroll: state.bankroll
      }));
    } catch (e) { /* ignore */ }
  }

  function allPricedLegs() {
    var legs = [];
    state.data.matches.forEach(function (m) {
      m.priced.forEach(function (p) {
        legs.push({
          match_id: m.id, match: m.home + " vs " + m.away,
          league: m.league, day: m.day, kickoff: m.kickoff,
          market_key: p.key, market: p.label,
          probability: p.probability, odds: p.odds, edge: p.edge,
          verdict: p.verdict, fair_price: p.fairPrice, reason: p.reason
        });
      });
    });
    return legs;
  }

  function slipHas(matchId, marketKey) {
    return state.slip.some(function (l) {
      return l.match_id === matchId && l.market_key === marketKey;
    });
  }

  function addToSlip(leg) {
    if (slipHas(leg.match_id, leg.market_key)) {
      toast("Already in your slip");
      return;
    }
    state.slip.push({
      match_id: leg.match_id, match: leg.match, league: leg.league,
      market_key: leg.market_key, market: leg.market,
      probability: leg.probability, odds: leg.odds, edge: leg.edge,
      verdict: leg.verdict
    });
    state.buildMessage = "";
    persist();
    updateBadge();
    renderSlip();
    toast("Added to slip");
    refreshAddButtons();
  }

  function removeFromSlip(index) {
    state.slip.splice(index, 1);
    state.buildMessage = "";
    persist();
    updateBadge();
    renderSlip();
    refreshAddButtons();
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

  // ---------- Rendering ----------
  function showScreen(name) {
    document.querySelectorAll(".screen").forEach(function (s) {
      s.classList.toggle("active", s.id === "screen-" + name);
    });
    document.querySelectorAll(".nav-btn").forEach(function (b) {
      b.classList.toggle("active", b.getAttribute("data-screen") === name);
    });
    if (name === "top") renderTop();
    if (name === "slip") renderSlip();
    window.scrollTo(0, 0);
  }

  function renderToday() {
    var strip = document.getElementById("dateStrip");
    strip.innerHTML = state.data.days.map(function (d) {
      var sample = state.data.matches.find(function (m) { return m.day === d.key; });
      var sub = sample ? sample.dateLabel : d.label;
      return '<button type="button" class="date-btn' + (state.day === d.key ? " active" : "") +
        '" data-day="' + d.key + '">' + d.label + "<small>" + sub + "</small></button>";
    }).join("");

    var leagues = ["All"].concat(state.data.leagues);
    document.getElementById("leagueChips").innerHTML = leagues.map(function (l) {
      return '<button type="button" class="chip' + (state.league === l ? " active" : "") +
        '" data-league="' + l + '">' + l + "</button>";
    }).join("");

    var container = document.getElementById("todayMatches");
    var matches = state.data.matches.filter(function (m) {
      return m.day === state.day && (state.league === "All" || m.league === state.league);
    });
    if (!matches.length) {
      container.innerHTML = '<div class="card empty-state">No sample matches for this filter.</div>';
      return;
    }
    var html = "";
    state.data.leagues.forEach(function (league) {
      var inLeague = matches.filter(function (m) { return m.league === league; });
      if (!inLeague.length) return;
      html += '<h3 class="section-title">' + league + "</h3>";
      inLeague.forEach(function (m) {
        var best = m.priced.reduce(function (a, b) { return b.edge > a.edge ? b : a; });
        var when = m.score ? "FT " + m.score.home + " - " + m.score.away : m.kickoff;
        html +=
          '<article class="match-card" data-match="' + m.id + '">' +
            '<div class="match-top"><span class="kickoff">' + when + " · " + m.dateLabel + "</span>" +
            '<span class="pill neutral">xG ' + m.home_xg.toFixed(1) + " - " + m.away_xg.toFixed(1) + "</span></div>" +
            '<div class="teams-row">' +
              '<div class="team">' + teamChip(m.home) + '<span class="team-name">' + m.home + "</span></div>" +
              '<span class="vs">VS</span>' +
              '<div class="team away"><span class="team-name">' + m.away + "</span>" + teamChip(m.away) + "</div>" +
            "</div>" +
            '<div class="match-bottom"><span class="best-label">Best: ' + best.label + "</span>" +
            edgePill(best.edge) + "</div>" +
          "</article>";
      });
    });
    container.innerHTML = html;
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

  function renderTop() {
    var legs = allPricedLegs().filter(function (l) { return l.day === state.day; });
    legs.sort(function (a, b) { return b.edge - a.edge; });
    var qualifying = legs.filter(function (l) { return l.edge >= MIN_EDGE; });
    var avgEdge = qualifying.length
      ? qualifying.reduce(function (s, l) { return s + l.edge; }, 0) / qualifying.length
      : 0;
    document.getElementById("topStats").innerHTML =
      '<div><div class="stat-num">' + legs.length + '</div><div class="stat-label">legs priced today</div></div>' +
      '<div><div class="stat-num" style="color:var(--green)">' + qualifying.length + '</div><div class="stat-label">legs that qualify (edge ≥ 3%)</div></div>' +
      '<div><div class="stat-num">' + signedPct(avgEdge) + '</div><div class="stat-label">average edge of qualifying legs</div></div>';

    document.getElementById("topLegs").innerHTML = legs.map(function (l) {
      var good = l.edge >= MIN_EDGE;
      return '<article class="leg-card' + (good ? "" : " skip") + '">' +
        '<div class="leg-main">' +
          '<div class="leg-match">' + l.match + "</div>" +
          '<div class="leg-market">' + l.market + "</div>" +
          '<div class="leg-meta">Odds ' + l.odds.toFixed(2) + " · fair " + l.fair_price.toFixed(2) + "</div>" +
          '<p class="reason">' + l.reason + "</p>" +
        "</div>" +
        '<div class="leg-side">' + ringSvg(l.probability, good) + edgePill(l.edge) +
          '<button type="button" class="add-btn' + (good ? "" : " muted-add") + '" data-add="' +
          l.match_id + "|" + l.market_key + '">Add to slip</button></div>' +
        "</article>";
    }).join("");
    refreshAddButtons();
  }

  function openDetail(matchId) {
    var m = state.data.matches.find(function (x) { return x.id === matchId; });
    if (!m) return;
    var rows = m.priced.map(function (p) {
      var good = p.verdict === "consider";
      return '<div class="market-row' + (good ? "" : " skip") + '">' +
        '<div class="market-main">' +
          '<div class="market-name">' + p.label + "</div>" +
          '<div class="market-numbers">Odds ' + p.odds.toFixed(2) + " · Prob " + pct(p.probability, 1) +
          " · Fair " + p.fairPrice.toFixed(2) + " · Break-even " + pct(p.breakEven, 1) + "</div>" +
          '<p class="reason">' + p.reason + "</p>" +
        "</div>" + edgePill(p.edge) +
        '<button type="button" class="add-btn' + (good ? "" : " muted-add") + '" data-add="' +
        m.id + "|" + p.key + '">Add</button></div>';
    }).join("");
    document.getElementById("detailContent").innerHTML =
      '<h3 class="sheet-title" id="detailTitle">' + m.home + " vs " + m.away + "</h3>" +
      '<p class="sheet-sub">' + m.league + " · " + m.dateLabel + " · " + (m.score ? "FT " + m.score.home + " - " + m.score.away : m.kickoff) +
      " · xG " + m.home_xg.toFixed(2) + " - " + m.away_xg.toFixed(2) + " (sample)</p>" + rows;
    document.getElementById("detailOverlay").classList.remove("hidden");
    refreshAddButtons();
  }

  function renderBuilderControls() {
    document.getElementById("builderMarkets").innerHTML = MARKETS.map(function (mk) {
      var checked = mk.key === "over15" ? " checked" : "";
      return '<label><input type="checkbox" value="' + mk.key + '"' + checked + "> " + mk.label + "</label>";
    }).join("");
    document.getElementById("builderLeague").innerHTML =
      '<option value="All" selected>All leagues</option>' +
      state.data.leagues.map(function (l) { return '<option value="' + l + '">' + l + "</option>"; }).join("");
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
      count = parseInt(document.getElementById("builderCount").value, 10) || 3;
    } else {
      target = parseFloat(document.getElementById("builderTarget").value) || 5.0;
    }
    var candidates = allPricedLegs().filter(function (l) {
      return l.day === day &&
        (league === "All" || l.league === league) &&
        chosenMarkets.indexOf(l.market_key) >= 0;
    });
    var built = buildSlip(candidates, count, target);
    state.slip = built.legs.map(function (l) {
      return {
        match_id: l.match_id, match: l.match, league: l.league,
        market_key: l.market_key, market: l.market,
        probability: l.probability, odds: l.odds, edge: l.edge, verdict: l.verdict
      };
    });
    state.buildMessage = built.message;
    persist();
    updateBadge();
    showScreen("slip");
    toast(built.message || ("Built slip: " + state.slip.length + " legs"));
  }

  function renderSlip() {
    var notice = document.getElementById("buildNotice");
    notice.innerHTML = state.buildMessage
      ? '<div class="warn-banner">' + state.buildMessage + "</div>" : "";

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

    var html = "";
    if (overlap) html += '<div class="warn-banner">Warning: two legs share the same match. Combined probability assumes independence, so true risk is higher.</div>';
    if (negative) html += '<div class="warn-banner">This slip includes a leg below the 3% edge minimum. It is shown honestly — consider removing it.</div>';

    html += state.slip.map(function (l, i) {
      return '<article class="card slip-leg">' +
        '<div class="leg-main">' +
          '<div class="leg-match">' + l.match + "</div>" +
          '<div class="leg-market">' + l.market + "</div>" +
          '<div class="leg-meta">Odds ' + l.odds.toFixed(2) + " · Prob " + pct(l.probability, 1) +
          " · Edge " + signedPct(l.edge) + "</div>" +
        "</div>" + edgePill(l.edge) +
        '<button type="button" class="remove-btn" data-remove="' + i + '">Remove</button></article>';
    }).join("");

    var c = combinedSlip(state.slip);
    var stake = stakeSuggestion(state.bankroll, c.slipEdge);
    html += '<div class="card summary-card"><div class="summary-grid">' +
      '<div class="summary-item"><div class="s-label">Combined odds</div><div class="s-value">' + c.combinedOdds.toFixed(2) + "</div></div>" +
      '<div class="summary-item"><div class="s-label">Combined probability</div><div class="s-value">' + pct(c.combinedProbability, 1) + "</div></div>" +
      '<div class="summary-item"><div class="s-label">Break-even probability</div><div class="s-value">' + pct(c.breakEven, 1) + "</div></div>" +
      '<div class="summary-item"><div class="s-label">Slip edge</div><div class="s-value" style="color:' +
        (c.slipEdge >= 0 ? "var(--green)" : "var(--red)") + '">' + signedPct(c.slipEdge) + "</div></div>" +
      "</div>" +
      '<label class="field-label" for="bankrollInput">Bankroll</label>' +
      '<input id="bankrollInput" class="input" type="number" min="0" step="10" value="' + state.bankroll + '" inputmode="numeric">' +
      '<p class="reason" id="stakeText">' + stake.text +
      (stake.stake > 0 ? " Suggested stake: <strong>" + money(stake.stake) + "</strong> of max " + money(stake.maxStake) + "." : "") +
      "</p></div>";

    html += '<div class="slip-actions">' +
      '<button type="button" class="primary-btn" id="copySlip">Copy slip</button>' +
      '<button type="button" class="ghost-btn" id="clearSlip">Clear</button></div>';
    html += '<p class="bookie-note">Booking codes are created on the bookmaker site — this slip is priced and ready to enter. Probabilities are estimates on sample data; no bet is placed for you.</p>';

    body.innerHTML = html;

    document.getElementById("bankrollInput").addEventListener("input", function (e) {
      var v = parseFloat(e.target.value);
      state.bankroll = isNaN(v) || v < 0 ? 0 : v;
      persist();
      var s2 = stakeSuggestion(state.bankroll, c.slipEdge);
      document.getElementById("stakeText").textContent = s2.text +
        (s2.stake > 0 ? " Suggested stake: " + money(s2.stake) + " of max " + money(s2.maxStake) + "." : "");
    });
    document.getElementById("clearSlip").addEventListener("click", function () {
      state.slip = [];
      state.buildMessage = "";
      persist();
      updateBadge();
      renderSlip();
      refreshAddButtons();
      toast("Slip cleared");
    });
    document.getElementById("copySlip").addEventListener("click", copySlipText);
  }

  function copySlipText() {
    if (!state.slip.length) { toast("Slip is empty"); return; }
    var c = combinedSlip(state.slip);
    var stake = stakeSuggestion(state.bankroll, c.slipEdge);
    var lines = ["GB Leg Pricer slip (probabilities are estimates):"];
    state.slip.forEach(function (l, i) {
      lines.push((i + 1) + ". " + l.match + " - " + l.market + " @" + l.odds.toFixed(2) +
        " (" + pct(l.probability, 1) + ", edge " + signedPct(l.edge) + ")");
    });
    lines.push("Combined odds: " + c.combinedOdds.toFixed(2));
    lines.push("Combined probability: " + pct(c.combinedProbability, 1));
    lines.push("Break-even probability: " + pct(c.breakEven, 1));
    lines.push("Slip edge: " + signedPct(c.slipEdge));
    lines.push(stake.stake > 0
      ? "Suggested stake: " + money(stake.stake) + " (max " + money(stake.maxStake) + ", human approval required)"
      : "Suggested stake: 0 - do not stake");
    var text = lines.join("\n");
    function done() { toast("Slip copied"); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else { fallbackCopy(text); done(); }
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

  document.addEventListener("click", function (e) {
    var addBtn = e.target.closest("[data-add]");
    if (addBtn) {
      var parts = addBtn.getAttribute("data-add").split("|");
      var leg = allPricedLegs().find(function (l) {
        return l.match_id === parts[0] && l.market_key === parts[1];
      });
      if (leg) addToSlip(leg);
      return;
    }
    var removeBtn = e.target.closest("[data-remove]");
    if (removeBtn) { removeFromSlip(parseInt(removeBtn.getAttribute("data-remove"), 10)); return; }
    var dayBtn = e.target.closest("[data-day]");
    if (dayBtn) {
      state.day = dayBtn.getAttribute("data-day");
      renderToday();
      if (document.getElementById("screen-top").classList.contains("active")) renderTop();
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

  // ---------- Init ----------
  loadPersisted();
  fetch("sample_data.json", { cache: "no-store" })
    .then(function (r) {
      if (!r.ok) throw new Error("sample_data.json HTTP " + r.status);
      return r.json();
    })
    .then(function (data) {
      state.data = data;
      state.data.matches.forEach(function (m) {
        m.priced = MARKETS.map(function (mk) {
          var prob = modelProbability(mk.key, m.home_xg, m.away_xg);
          var priced = priceLeg(prob, m.markets[mk.key].odds);
          priced.key = mk.key;
          priced.label = mk.label;
          return priced;
        });
      });
      renderToday();
      renderBuilderControls();
      renderSlip();
      updateBadge();
    })
    .catch(function (err) {
      document.getElementById("todayMatches").innerHTML =
        '<div class="card empty-state">Could not load sample_data.json (' + err.message +
        "). Serve this folder over HTTP, e.g. <b>python -m http.server</b>, then reopen.</div>";
    });
})();
