/* Kestrel: the swing rules in one place, shared by Today, the Screener and the stock view.
   Rule output only: no entry, stop or target levels are shown on the public site. */
(function () {
  "use strict";
  var TURN_MIN = 10 * 1e7; // ₹10 Cr traded in the last session
  var big = function (r) { return r.cap !== "MI"; };
  var good = function (r) { return big(r) && (r.turnover || 0) >= TURN_MIN; };   // quality filter for scan tiles
  // breakout structure (fields from the pipeline; older data without them passes)
  var intact = function (b) { return b.held !== false && b.aboveLow !== false && b.aboveEma !== false && b.clear !== false && (b.range == null || b.range < 25); };
  var rules = {
    pull: {
      label: "Pullbacks",
      help: "Strong stocks resting near support: Stage 2 uptrend (6+ of 7), RS 80+, at most 5% above the 20-day average, within 15% of the 52-week high, RSI 50–70, turnover ₹10 Cr+, no micro caps.",
      test: function (r) { return big(r) && r.stage2 >= 6 && (r.rs || 0) >= 80 && r.turnover >= TURN_MIN && r.from20 <= 5 && r.from52 >= -15 && r.rsi >= 50 && r.rsi <= 70; }
    },
    bo: {
      label: "Breakouts",
      help: "Fresh breakouts with the structure intact: broke above a tight base (under 25% deep, resistance from its intraday highs) in the last 20 sessions on 1.5x+ volume; no close back inside the base since, still above the breakout candle's low and the 10- and 20-day averages; less than 5% above the breakout; RS 70+, Stage 2 5+, turnover ₹10 Cr+.",
      test: function (r) { var b = r.bo; return big(r) && !!b && (r.rs || 0) >= 70 && r.stage2 >= 5 && r.turnover >= TURN_MIN && (b.vol || 0) >= 1.5 && b.gain >= -1 && b.gain < 5 && intact(b); }
    }
  };
  // The featured scans (Today tiles and Screener chips), in the order shown.
  var scans = [
    { id: "pull", label: "Pullbacks", short: "Strong stocks resting at support", help: rules.pull.help, test: rules.pull.test },
    { id: "bosetup", label: "Breakouts", short: "Fresh breakouts on big volume that still hold", help: rules.bo.help, test: rules.bo.test },
    { id: "tight", label: "Tight ranges", short: "A quiet day inside an uptrend", help: "An inside day or the narrowest range of the last 7 days (NR7) in a stock with a Stage 2 score of 5+: the stock is coiling, and moves often follow. No micro caps, ₹10 Cr+ traded.", test: function (r) { return good(r) && r.stage2 >= 5 && (r.pat || []).some(function (p) { return p === "nr7" || p === "inside_bar"; }); } },
    { id: "s2lead", label: "Stage 2 leaders", short: "Uptrends (6+ of 7) that beat 80% of stocks", help: "Stage 2 score 6 or 7 and RS rank 80 or more: confirmed uptrends that are also among the market's strongest stocks. No micro caps, ₹10 Cr+ traded.", test: function (r) { return good(r) && r.stage2 >= 6 && (r.rs || 0) >= 80; } },
    { id: "high52", label: "Fresh 52-week highs", short: "Closed up today at the yearly high", help: "Closed higher today within 0.5% of its 52-week high: new highs are where leaders live. No micro caps, ₹10 Cr+ traded.", test: function (r) { return good(r) && r.from52 != null && r.from52 >= -0.5 && r.chg > 0; } },
    { id: "volspike", label: "Volume spikes", short: "Up today on 2x normal volume", help: "Closed higher on at least twice its normal volume: big buyers may be stepping in. Check the chart for a breakout or news. No micro caps, ₹10 Cr+ traded.", test: function (r) { return good(r) && r.volSpike != null && r.volSpike >= 2 && r.chg > 0; } }
  ];
  // Also in the Screener's More scans (not a featured chip).
  var extraScans = [
    { id: "near52", label: "Near 52-week high", short: "Within 5% of the yearly high", help: "Trading within 5% of the 52-week high. Leaders spend most of their time near their highs. No micro caps, ₹10 Cr+ traded.", test: function (r) { return good(r) && r.from52 != null && r.from52 >= -5; } }
  ];
  function mood(breadth) {
    var B = {}; (breadth || []).forEach(function (b) { B[b.key] = b; });
    var e200 = B.e200 || { value: 50, delta: 0 }, e20 = B.e20 || { value: 50, delta: 0 };
    if (e200.value >= 50 && e200.delta >= 0 && e20.delta >= 0) return "green";
    if ((e200.value < 40 && e200.delta < 0) || (e200.value < 50 && e200.delta < 0 && e20.delta < 0)) return "red";
    return "yellow";
  }
  // The Today banner's mood: from the pipeline (Nifty 500 breadth, Nifty trend, VIX, 2-day rule) when present.
  function moodOf(d) { return d && d.mood && d.mood.mood ? d.mood.mood : mood(d && (d.breadth500 || d.breadth)); }
  function sectors(rows) {
    var by = {};
    rows.forEach(function (r) { (by[r.sector] = by[r.sector] || []).push(r); });
    return Object.keys(by).map(function (name) {
      var rs = by[name], n = rs.length, avg = function (f) { return rs.reduce(function (s, r) { return s + (f(r) || 0); }, 0) / n; };
      var p20 = rs.filter(function (r) { return r.emas && r.emas[20]; }).length / n * 100;
      var p200 = rs.filter(function (r) { return r.emas && r.emas[200]; }).length / n * 100;
      var rsAvg = avg(function (r) { return r.rs; });
      return { name: name, n: n, rsAvg: rsAvg, p20: p20, p200: p200, cmf: avg(function (r) { return r.cmf; }), score: rsAvg * 0.5 + p20 * 0.25 + p200 * 0.25 };
    }).filter(function (s) { return s.n >= 3 && s.name; }).sort(function (a, b) { return b.score - a.score; });
  }
  // A sector counts as "strong" with the playbook's three rules.
  function strongSet(secs) { return new Set(secs.filter(function (s) { return s.rsAvg > 60 && s.p20 > 60 && s.cmf > 0; }).slice(0, 5).map(function (s) { return s.name; })); }
  function earnDays(r, session) { return r.nextEarn ? Math.round((r.nextEarn - session) / 864e5) : null; }
  // Plain-language checklist for one stock (used on the stock view).
  function checklist(r, session) {
    var ed = earnDays(r, session);
    var pct = function (v) { return v == null ? "--" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(1) + "%"; };
    var c = [
      { t: "Uptrend (Stage 2)", v: r.stage2 + " of 7 checks", ok: r.stage2 >= 6 },
      { t: "Stronger than most stocks", v: "RS " + (r.rs == null ? "--" : r.rs), ok: (r.rs || 0) >= 80 },
      { t: "Above the 200-day average", v: r.emas && r.emas[200] ? "Yes" : "No", ok: !!(r.emas && r.emas[200]) },
      { t: "Near the 20-day average", v: pct(r.from20), ok: r.from20 != null && r.from20 >= -3 && r.from20 <= 5 },
      { t: "Close to its 52-week high", v: pct(r.from52), ok: r.from52 >= -15 },
      { t: "Healthy momentum (RSI 50–70)", v: "RSI " + r.rsi, ok: r.rsi >= 50 && r.rsi <= 70 },
      { t: ed != null && ed >= 0 && ed <= 14 ? "Results coming soon" : "No results in the next 2 weeks", v: r.nextEarn ? r.nextEarn.toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "--", ok: !(ed != null && ed >= 0 && ed <= 14), warn: ed != null && ed >= 0 && ed <= 14 }
    ];
    var n = c.filter(function (x) { return x.ok; }).length;
    var kind = rules.pull.test(r) ? "pull" : rules.bo.test(r) ? "bo" : null;
    return { items: c, n: n, of: c.length, kind: kind };
  }
  // Plain-language read for one stock: the answer, why, what would change it, and a next step.
  // Fixed rules only; conditions to watch, never buy or sell calls.
  function plain(r, c, m, session) {
    var f1 = function (v) { return Math.abs(v).toFixed(1); };
    var inr = function (v) { return "₹" + Number(v).toLocaleString("en-IN", { maximumFractionDigits: v >= 100 ? 0 : 2 }); };
    var ema20 = r.from20 != null && r.price ? r.price / (1 + r.from20 / 100) : null;
    var ed = earnDays(r, session), soon = ed != null && ed >= 0 && ed <= 14;
    var answer = c.kind === "pull" ? "Fits the pullback rules today" : c.kind === "bo" ? "Fits the breakout rules today" : c.n >= 5 ? "Close, but not a setup yet" : "Not a setup right now";
    var good = [], bad = [], watch = [];
    if (r.stage2 >= 6) good.push("in a clean uptrend"); else bad.push(r.stage2 >= 4 ? "the trend is mixed (" + r.stage2 + " of 7 trend checks)" : "it is not in an uptrend (" + r.stage2 + " of 7 trend checks)");
    if ((r.rs || 0) >= 80) good.push("stronger than " + r.rs + "% of stocks"); else if (r.rs != null && r.rs < 50) bad.push("it has done worse than most stocks (RS " + r.rs + ")");
    if (r.bo && r.bo.gain < -1 && r.bo.ago <= 20) bad.push("it slipped back below its recent breakout");
    if (r.from20 != null && r.from20 > 5) bad.push("it is stretched " + f1(r.from20) + "% above its 20-day average");
    else if (r.from20 != null && r.from20 < -3) bad.push("it is " + f1(r.from20) + "% below its 20-day average");
    else if (r.from20 != null) good.push("close to its 20-day average");
    if (r.from52 != null && r.from52 < -25) bad.push("it is " + f1(r.from52) + "% below its 52-week high");
    if (r.rsi > 75) bad.push("momentum is overheated (RSI " + r.rsi + ")");
    if (soon) bad.push("results are due in " + ed + " day" + (ed === 1 ? "" : "s"));
    if (m === "red") bad.push("the overall market is weak");
    var why;
    if (c.kind) why = "It is " + good.slice(0, 3).join(", ") + "." + (bad.length ? " But " + bad.slice(0, 2).join(" and ") + "." : "");
    else why = (good.length ? "It is " + good.slice(0, 2).join(" and ") + ", but " : "") + (bad.length ? bad.slice(0, 2).join(" and ") : "it misses some of the checks below") + ".";
    why = why.charAt(0).toUpperCase() + why.slice(1);
    if (ema20 && r.from20 < 0) watch.push("a close back above its 20-day average (about " + inr(ema20) + ")");
    if (ema20 && r.from20 > 5) watch.push("a calm dip back towards its 20-day average (about " + inr(ema20) + ")");
    if (r.stage2 < 6) watch.push("the trend score reaching 6 of 7");
    if ((r.rs || 0) < 80) watch.push("its RS rank rising to 80 or more");
    if (soon) watch.push("the results on " + r.nextEarn.toLocaleDateString("en-IN", { day: "numeric", month: "short" }) + " passing");
    if (m === "red") watch.push("the market banner turning amber or green");
    var change = watch.length ? (c.kind ? "Watch for: " : "It would look better with ") + watch.slice(0, 2).join(" and ") + "." : "";
    var todo, link = null;
    if (c.kind && m === "green" && !soon) { todo = "The playbook's next step is planning: a stop and a position size come before any trade."; link = ["learn.html#plan", "How to plan it"]; }
    else if (c.kind) { todo = m === "red" ? "The rules pass, but in a weak market the playbook waits or uses very small size." : soon ? "The rules pass, but the playbook avoids new trades this close to results." : "The rules pass; in a mixed market the playbook uses smaller size."; link = ["learn.html#plan", "How to plan it"]; }
    else if (c.n >= 5) { todo = "The playbook would keep it on a watchlist and check again in a few days."; }
    else { todo = "The playbook would pass on it for now. The Pullbacks scan lists stocks that meet more checks."; link = ["screener.html?preset=pull", "Open Pullbacks"]; }
    return { answer: answer, tone: c.kind ? "ok" : c.n >= 5 ? "mid" : "no", why: why, change: change, todo: todo, link: link };
  }
  // Score a candidate on the 9 checks Today uses to sort setups.
  function score(r, kind, m, strong, session) {
    var h = r.rsHist || [], ed = earnDays(r, session);
    var checks = [
      m === "green", strong.has(r.sector), r.stage2 >= 6,
      (r.rs || 0) >= 80 && h[3] != null && h[0] != null && h[3] >= h[0],
      r.from52 >= -15, r.from20 >= 0 && r.from20 <= 5,
      r.rsi >= 50 && r.rsi <= 65 && r.rsiAboveMA,
      kind === "bo" ? !!r.bo && (r.bo.dry == null || r.bo.dry <= 0.8) : (r.volSpike == null || r.volSpike <= 1.3),   // quiet volume after a breakout or into a pullback
      ed == null || ed < 0 || ed > 14
    ];
    return checks.filter(Boolean).length;
  }
  window.Kestrel = window.Kestrel || {};
  window.Kestrel.rules = { TURN_MIN: TURN_MIN, rules: rules, scans: scans, extraScans: extraScans, good: good, mood: mood, moodOf: moodOf, sectors: sectors, strongSet: strongSet, checklist: checklist, plain: plain, score: score, earnDays: earnDays };
})();
