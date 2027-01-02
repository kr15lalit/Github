/* Kestrel screener — application logic (vanilla JS, no build step). */
(function () {
  "use strict";
  const D = window.Kestrel.data;
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // ---------- persistent user store (browser storage; swap for a backend if you add accounts) ----------
  const store = {
    get(k, d) { try { const v = localStorage.getItem("kestrel-" + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("kestrel-" + k, JSON.stringify(v)); } catch (e) { /* storage unavailable */ } },
  };
  const WL_COLORS = ["#2f9e6b", "#2463b8", "#e0912f"];
  let lists = store.get("lists", [{ name: "Watchlist 1", items: [] }, { name: "Watchlist 2", items: [] }, { name: "Watchlist 3", items: [] }]);
  let notes = store.get("notes", {});
  let templates = store.get("templates", []);

  // ---------- state ----------
  const DEFAULT_FILTERS = { priceMin: "", priceMax: "", chgMin: "", chgMax: "", rsiMin: "", rsiMax: "", volMin: "", from52Min: "", from20Max: "", stageMin: "", rsMin: "", turnMin: "",
    mcapMin: "", mcapMax: "", seg: "", mfMin: "", mfStakeMin: "", rsiXMax: "", rsT30: "", rsT15: "", rsT5: "", pats: "",
    above50: false, above200: false, wAbove: false, wRsiMA: false, crossRecent: false, nearEarn: false, avoidEarn7: false, onlyNotes: false };
  const state = {
    market: "IN", tf: "daily", view: "stocks", cap: [], sector: [], q: "",
    presets: [], filters: { ...DEFAULT_FILTERS }, list: -1,
    sort: { key: "rs", dir: -1 }, limit: 100, liquid: store.get("liquidOnly", true), vw: store.get("vw", null), secTab: "idx", flowMode: "ad",
    hidden: store.get("hiddenGroups", ["add"]), order: store.get("groupOrder2", []), health: store.get("health2", false),
  };
  let data = null;

  // ---------- display settings (Columns panel → Display settings) ----------
  const SETTINGS_DEF = { chgP: "", emaP: 20, crossP: "10x20", volW: 9, since: "" };
  const CROSS_PAIRS = ["5x20", "9x20", "10x20", "10x50", "20x50", "20x100", "20x200", "50x200"];
  const VOL_WINDOWS = [3, 5, 7, 9, 10, 14, 20, 30];
  let settings = { ...SETTINGS_DEF, ...store.get("settings", {}) };
  const chgOf = (r) => settings.chgP ? r["chg" + settings.chgP] ?? null : r.chg;
  const chgLabel = () => ({ 1: "1D%", 5: "1W%", 22: "1M%" })[settings.chgP] || (state.tf === "weekly" ? "1W%" : "1D%");
  const fromEma = (r) => +settings.emaP === 20 ? r.from20 : r["from" + settings.emaP] ?? null;
  const crossOf = (r) => settings.crossP === "10x20" ? r.crossAgo : r.cross ? r.cross[settings.crossP] ?? null : null;
  const volOf = (r) => +settings.volW === 9 ? r.volSpike : r.volW ? r.volW[settings.volW] ?? null : null;
  const barU = () => state.tf === "weekly" ? "W" : "D";
  const isoDay = (d) => D.fmtISO(d);
  // Closing prices for "Gain% since" (data/<MKT>-closes.json, loaded only when a date is chosen)
  const closesData = {};
  function ensureCloses() {
    const m = state.market;
    if (!closesData[m]) closesData[m] = fetch(`data/${m}-closes.json`, { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error("missing"); return r.json(); })
      .then((j) => { closesData[m] = j; return j; }).catch(() => { closesData[m] = { dates: [], c: {} }; return closesData[m]; });
    return Promise.resolve(closesData[m]);
  }
  function sinceIdx() {
    const cd = closesData[state.market]; if (!cd || !cd.dates || !settings.since) return -1;
    if (cd._k !== settings.since) { let i = -1; cd.dates.forEach((d, j) => { if (d <= settings.since) i = j; }); cd._k = settings.since; cd._i = i; }
    return cd._i;
  }
  const histOf = (r) => { const i = sinceIdx(); if (i < 0) return null; const a = closesData[state.market].c[r.ticker]; return a ? a[i] ?? null : null; };
  const gainOf = (r) => { const h = histOf(r); return h ? +((r.price / h - 1) * 100).toFixed(1) : null; };
  const PATS = { bull_engulfing: "Bullish engulfing", hammer: "Hammer", morning_star: "Morning star", piercing: "Piercing line", bull_marubozu: "Bullish marubozu", inside_bar: "Inside bar", nr7: "NR7", doji: "Doji", shooting_star: "Shooting star", bear_engulfing: "Bearish engulfing" };
  const BEARISH = ["shooting_star", "bear_engulfing"];
  const SEGS = { "": "All stocks", fo: "Only F&O stocks", nofo: "Exclude F&O stocks", nobe: "Exclude BE (trade-to-trade)" };
  const wlMeta = (i) => (lists[i].meta = lists[i].meta || {});

  // Market-cap multi-select: state.cap is a list of buckets; empty means all.
  const CAPS = ["LC", "MC", "SC", "MI"];
  const CAP_NAMES = { LC: "Large", MC: "Mid", SC: "Small", MI: "Micro" };
  const normCap = (v) => {
    const list = (Array.isArray(v) ? v : v ? [v] : []).filter((x, i, a) => CAPS.includes(x) && a.indexOf(x) === i);
    return list.length === CAPS.length ? [] : CAPS.filter((c) => list.includes(c));
  };
  const capLabel = (list) => !list.length ? "All caps" : list.length === 1 ? CAP_NAMES[list[0]] + " cap" : list.map((c) => CAP_NAMES[c]).join(" + ");
  function renderCap() {
    $$("#capMenu [data-cap]").forEach((b) => { b.checked = !state.cap.length || state.cap.includes(b.dataset.cap); });
    $("#capSummary").textContent = capLabel(state.cap);
    $("#capBtn").classList.toggle("on", state.cap.length > 0);
  }
  function setSecMenu(open) {
    const m = $("#secMenu"); if (!m) return;
    m.hidden = !open; $("#secBtn").setAttribute("aria-expanded", open);
    if (open) {
      m.style.left = "0px";
      const over = m.getBoundingClientRect().right - (window.innerWidth - 8);
      if (over > 0) m.style.left = -over + "px";
      setTimeout(() => $("#secFind")?.focus(), 0);
    }
  }
  function renderSecSummary() {
    const n = state.sector.length;
    $("#secSummary").textContent = !n ? "All sectors" : n === 1 ? state.sector[0] : `${n} sectors`;
    $("#secBtn").classList.toggle("on", n > 0);
    $$("#secList [data-sec]").forEach((b) => { b.checked = state.sector.includes(b.dataset.sec); });
  }
  function setCapMenu(open) {
    const m = $("#capMenu"); if (!m) return;
    m.hidden = !open; $("#capBtn").setAttribute("aria-expanded", open);
    if (open) { // keep the menu on screen (on phones the button can sit near the right edge)
      m.style.left = "0px";
      const over = m.getBoundingClientRect().right - (window.innerWidth - 8);
      if (over > 0) m.style.left = -over + "px";
    }
  }

  // Weekly values joined onto daily rows (r.w), so daily and weekly conditions can be combined
  const wUp = (r) => !!(r.w && r.w.emas && r.w.emas[10] && r.w.emas[20] && r.w.emas[50]);
  const wChips = (e) => e ? `<span class="emas">${[10, 20, 50, 200].map((p) => `<span class="${e[p] ? "up" : "dn"}" title="${p}-week EMA">${p}</span>`).join("")}</span>` : "--";
  // ---------- presets (recommended scans) ----------
  const FEATURED = (window.Kestrel.rules ? Kestrel.rules.scans : []).map((x) => ({ id: x.id, label: x.label, help: x.help, test: x.test, featured: true }));
  const EXTRA = (window.Kestrel.rules && Kestrel.rules.extraScans || []).map((x) => ({ id: x.id, label: x.label, help: x.help, test: x.test }));
  const PRESETS = [
    ...FEATURED, ...EXTRA,
    { id: "aligned", label: "EMAs Aligned", help: "Price > 10 > 20 > 50 > 200 EMA", test: (r) => r.aligned },
    { id: "converge", label: "EMAs Converge", help: "10/20/50 EMAs within 2.5% of each other — a coiled spring", test: (r) => r.converge },
    { id: "rsima", label: "RSI > MA", help: "RSI above its 14-period average and above 50", test: (r) => r.rsiAboveMA && r.rsi > 50 },
    { id: "pivot", label: "Crossed Pivot", help: "Trading above the daily pivot point", test: (r) => /PP-R1|R1|R2/.test(r.dPivot) },
    { id: "ipo", label: "IPO stocks", help: "Listed within roughly the last year", test: (r) => r.ipo },
    { id: "fractal", label: "Fractal Breakout", help: "Closed above the most recent up-fractal high", test: (r) => r.fractal },
    { id: "darvas", label: "Darvas Box", help: "Broke above a tight 20-bar box near 52-week highs", test: (r) => r.darvas },
    { id: "stage2", label: "Stage 2 (6+/7)", help: "Scores 6 or 7 on the Stage 2 checklist", test: (r) => r.stage2 >= 6 },
    { id: "leaders", label: "RS Leaders", help: "Relative strength rank 80 or above", test: (r) => r.rs >= 80 },
    { id: "flag", label: "Breakout Hold", help: "A big-volume breakout candle in the last 6 bars, followed by a tight hold above its open, while the stock stays near highs and above its EMAs and pivots", test: (r) => !!r.flag },
    { id: "dwalign", label: "Daily + weekly trend", help: "EMAs aligned on the daily chart and price above the 10, 20 and 50 weekly EMAs, with weekly RSI above its average", test: (r) => r.aligned && wUp(r) && r.w && r.w.rsiAboveMA },
    { id: "emaup", label: "+ve EMA slope", help: "The 100 and 200 EMAs are both rising, with the 100 above the 200: a healthy long-term uptrend", test: (r) => r.emaUp },
    { id: "mtight", label: "Monthly tight setup", help: "A strong bullish month (8%+ gain, closing near its high) followed by 1–3 quiet months holding its upper half", test: (r) => r.mTight != null },
    { id: "mfbuy", label: "Funds buying", help: "Mutual funds added to the stock last month: shares held by the funds we track rose 3% or more, and more schemes bought or added than sold or trimmed", test: (r) => !!r.mf && r.mf.chg != null && r.mf.chg >= 3 && r.mf.new + r.mf.add >= r.mf.exit + r.mf.trim + 2 },
    { id: "mfnew", label: "New fund entries", help: "Two or more mutual fund schemes bought the stock for the first time last month", test: (r) => !!r.mf && r.mf.new >= 2 },
    { id: "mfsell", label: "Funds selling", help: "Shares held by the funds we track fell 3% or more last month, with more schemes selling or trimming than buying", test: (r) => !!r.mf && r.mf.chg != null && r.mf.chg <= -3 && r.mf.exit + r.mf.trim >= r.mf.new + r.mf.add + 2 },
    { id: "earnwin", label: "Earnings winners", help: "Rose 5% or more on the day before, the day of, or the day after the latest results", test: (r) => [r.e1, r.e0, r.e2].some((v) => v != null && v >= 5) },
  ];

  const PGROUP = { aligned: "trend", emaup: "trend", dwalign: "trend", stage2: "trend", leaders: "str", rsima: "str", near52: "str",
    flag: "pat", darvas: "pat", fractal: "pat", converge: "pat", mtight: "pat", mfbuy: "mf", mfnew: "mf", mfsell: "mf", earnwin: "mf", ipo: "other", pivot: "other" };
  const PGROUPS = [["trend", "Trend"], ["str", "Strength"], ["pat", "Patterns"], ["mf", "Funds & results"], ["other", "Other"]];
  // Liquid only: no micro caps, ₹10 Cr+ traded (India; the US list is large caps only)
  const liqOK = (r) => state.market !== "IN" || !state.liquid || !window.Kestrel.rules || Kestrel.rules.good(r);
  const baseOK = (r) => (!state.cap.length || state.cap.includes(r.cap)) && (!state.sector.length || state.sector.includes(r.sector)) && liqOK(r);

  // ---------- formatting ----------
  const nf = (n, d = 1) => n == null ? "--" : Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const sgn = (n, d = 1) => n == null ? "--" : (n > 0 ? "+" : n < 0 ? "−" : "") + nf(Math.abs(n), d) + "%";
  const cls = (n) => n == null ? "" : n > 0 ? "pos" : n < 0 ? "neg" : "";
  const pill = (n) => `<span class="pill ${n == null ? "flat" : n > 0 ? "pos" : n < 0 ? "neg" : "flat"}">${sgn(n)}</span>`;
  const cur = () => (state.market === "US" ? "$" : "₹");
  const rankCls = (v) => v == null ? "" : v >= 70 ? "r-hi" : v >= 40 ? "r-mid" : "r-lo";
  const fmtDate = (d) => d ? D.fmtShort(d) : "--";
  const crore = (v) => state.market === "US" ? "$" + nf(v / 1e6, 1) + "M" : "₹" + nf(v / 1e7, 1) + " Cr";

  // ---------- column definitions ----------
  const COLS = [
    { k: "idx", g: "core", label: "#", cls: "c num-idx", sticky: true, w: 44, render: (r, i) => i + 1 },
    { k: "wl", g: "core", label: "Watch", sub: "lists", cls: "c", sticky: true, w: 76, render: (r) => `<span class="wl">${lists.map((l, i) => `<button style="--wc:${WL_COLORS[i]}" data-wl="${i}" data-t="${esc(r.ticker)}" aria-pressed="${l.items.includes(r.ticker)}" title="${esc(l.name)}" aria-label="Toggle ${esc(r.ticker)} in ${esc(l.name)}"></button>`).join("")}</span>` },
    { k: "cap", g: "core", label: "Cap", cls: "c", sticky: true, w: 54, sort: (r) => ({ LC: 4, MC: 3, SC: 2, MI: 1 }[r.cap]), render: (r) => `<span class="cap ${r.cap}">${r.cap === "MI" ? "Mic" : r.cap}</span>`, help: "Market-cap bucket" },
    { k: "ticker", g: "core", label: "Ticker", cls: "l", sticky: true, last: true, w: 150, sort: (r) => r.ticker, render: (r) => `<button class="tk" data-open="${esc(r.ticker)}" title="${esc(r.name)}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 20V10M10 20V4M16 20v-8M22 20H2"/></svg>${esc(r.ticker)}</button>${r.ipo ? '<span class="tag">IPO</span>' : ""}` },
    { k: "sector", g: "core", label: "Sector", cls: "l", sort: (r) => r.sector, render: (r) => `<div class="sector-cell">${esc(r.sector)}</div>` },
    { k: "price", g: "pv", label: () => `Price (${cur()})`, sub: () => data ? D.fmtShort(data.session) : "", sort: (r) => r.price, render: (r) => nf(r.price, r.price >= 1000 ? 1 : 2) },
    { k: "chg", g: "pv", label: () => chgLabel(), sort: chgOf, render: (r) => pill(chgOf(r)), help: "Price change over the period chosen in Columns → Display settings" },
    { k: "volSpike", g: "pv", label: "Vol spike", sub: () => `1${barU()} / ${settings.volW}${barU()} avg`, sort: volOf, render: (r) => { const v = volOf(r); return v == null ? `<span class="caption" title="Not available (provisional volume or too little history)">--</span>` : `<span class="${v >= 2 ? "pos" : ""}">${nf(v)}x</span>`; }, help: "Latest volume ÷ average of the prior bars (window set in Display settings)" },
    { k: "gap", g: "pv", label: "Gap", sub: "opening", sort: (r) => r.gap, render: (r) => `<span class="pill outline">${sgn(r.gap)}</span>` },
    { k: "turnover", g: "pv", label: "Turnover", sub: "last bar", sort: (r) => r.turnover, render: (r) => crore(r.turnover) },
    { k: "hist", g: "since", show: () => !!settings.since, label: "Hist. price", sub: () => settings.since ? D.fmtShort(new Date(settings.since + "T00:00:00")) : "", sort: histOf, render: (r) => { const h = histOf(r); return h == null ? "--" : nf(h, h >= 1000 ? 1 : 2); }, help: "Close on the chosen date (or the last trading day before it)" },
    { k: "gainSince", g: "since", show: () => !!settings.since, label: "Gain%", sub: "since date", sort: gainOf, render: (r) => pill(gainOf(r)) },
    { k: "rs", g: "str", label: "RS", sub: "rank 1–99", cls: "c", sort: (r) => r.rs, render: (r) => `<span class="pill ${rankCls(r.rs)}">${r.rs ?? "--"}</span>`, help: "Percentile rank of weighted 3/6/12-month return across the universe" },
    { k: "rsHist", g: "str", label: "RS history", sub: "T-30 → T-15 → T-5 → T0", cls: "c", sort: (r) => (r.rsHist[3] ?? 0) - (r.rsHist[0] ?? 0), render: (r) => `<span class="rsh">${r.rsHist.map((v, i) => `${i ? "<em>→</em>" : ""}<span class="${rankCls(v)}">${v ?? "--"}</span>`).join("")}</span>` },
    { k: "stage2", g: "str", label: "Stage 2", sub: "score /7", cls: "c", sort: (r) => r.stage2, render: (r) => `<span class="stage" title="${r.stage2}/7">${Array.from({ length: 7 }, (_, i) => `<i class="${i < r.stage2 ? "on" : ""}"></i>`).join("")}</span> ${r.stage2}`, help: "7-point checklist: price>50EMA, price>200EMA, 50>200, 200 EMA rising, 30% above 52W low, within 25% of 52W high, RSI>50" },
    { k: "from52", g: "str", label: "52W high", sub: "distance", sort: (r) => r.from52, render: (r) => `<span class="${r.from52 > -5 ? "pos" : ""}">${sgn(r.from52)}</span>` },
    { k: "rsi", g: "str", label: "RSI", sort: (r) => r.rsi, render: (r) => `${r.rsi}<span class="dot ${r.rsiAboveMA ? "up" : "dn"}" title="RSI ${r.rsiAboveMA ? "above" : "below"} its average"></span>`, help: "14-period Wilder RSI. Dot: green when above its 14-period average." },
    { k: "emas", g: "str", label: "EMAs", sub: "price above?", cls: "c", sort: (r) => Object.values(r.emas).filter(Boolean).length, render: (r) => `<span class="emas">${[10, 20, 50, 200].map((p) => `<span class="${r.emas[p] ? "up" : "dn"}">${p}</span>`).join("")}</span>`, help: "Green = price above that EMA" },
    { k: "from20", g: "str", label: "% from", sub: () => settings.emaP + " EMA", sort: fromEma, render: (r) => sgn(fromEma(r)) },
    { k: "crossAgo", g: "str", label: "EMA cross", sub: () => settings.crossP.replace("x", " × "), cls: "c", sort: (r) => crossOf(r) ?? 9999, render: (r) => { const c = crossOf(r); return c == null ? '<span class="pill flat" title="Fast EMA is below the slow EMA">--</span>' : c >= 999 ? '<span class="badge-days" title="Bullish for over 250 bars">250+</span>' : `<span class="badge-days">${c === 0 ? "today" : c + (state.tf === "weekly" ? " wk" : " days")}</span>`; }, help: "Bars since the fast EMA crossed above the slow EMA (pair set in Display settings). -- means the fast EMA is below." },
    { k: "boGain", g: "bo", label: "BO gain%", sort: (r) => r.bo ? r.bo.gain : -999, render: (r) => r.bo ? `${pill(r.bo.gain)} <small class="caption">${r.bo.ago === 0 ? "today" : r.bo.ago + " ago"}</small>` : '<span class="pill flat">--</span>' },
    { k: "boVol", g: "bo", label: "BO vol", sub: "vs 20 avg", sort: (r) => r.bo ? r.bo.vol : -1, render: (r) => r.bo ? nf(r.bo.vol) + "x" : "--" },
    { k: "boCandle", g: "bo", label: "BO candle", sub: "% move", sort: (r) => r.bo?.candle ?? -999, render: (r) => r.bo && r.bo.candle != null ? sgn(r.bo.candle) : "--", help: "How much the breakout candle itself moved" },
    { k: "boDry", g: "bo", label: "Vol dry", sub: "since BO", sort: (r) => r.bo ? r.bo.dry ?? 0 : 99, render: (r) => !r.bo ? "--" : r.bo.dry == null ? '<span class="caption">fresh</span>' : `<span class="${r.bo.dry < 0.6 ? "pos" : ""}">${nf(r.bo.dry, 2)}x</span>`, help: "Average volume since the breakout ÷ breakout-day volume. Low (under 0.6x) = volume drying up while price holds, often healthy. BO gain% is the retrace / extension since the breakout close." },
    { k: "flag", g: "bo", label: "BO hold", sub: "breakout candle", cls: "c", sort: (r) => r.flag ? 10 - r.flag.ago : -1, render: (r) => r.flag ? `<span class="badge-days" title="Breakout candle ${r.flag.ago} bars ago">${pill(r.flag.candle)} ${r.flag.ago} ago</span>` : '<span class="caption">--</span>', help: "Breakout Hold pattern: a strong high-volume candle followed by a tight hold" },
    { k: "pat", g: "bo", label: "Candles", sub: "latest bar", cls: "l", sort: (r) => (r.pat || []).length, render: (r) => (r.pat || []).length ? `<span class="pats">${r.pat.map((p) => `<span class="pat ${BEARISH.includes(p) ? "bear" : ""}">${esc(PATS[p] || p)}</span>`).join("")}</span>` : '<span class="caption">--</span>', help: "Candlestick patterns on the latest bar" },
    { k: "wEmas", g: "wk", show: () => state.tf === "daily", label: "Weekly EMAs", sub: "10 · 20 · 50 · 200", cls: "c", sort: (r) => r.w && r.w.emas ? [10, 20, 50, 200].filter((p) => r.w.emas[p]).length : -1, render: (r) => wChips(r.w && r.w.emas), help: "Price versus the 10/20/50/200-week EMAs: green above, red below" },
    { k: "wRsi", g: "wk", show: () => state.tf === "daily", label: "Weekly RSI", sub: "dot: vs MA", cls: "c", sort: (r) => r.w ? r.w.rsi : -1, render: (r) => r.w ? `${r.w.rsi} <span class="dot ${r.w.rsiAboveMA ? "up" : "dn"}" title="${r.w.rsiAboveMA ? "Above" : "Below"} its 14-week average"></span>` : "--", help: "14-week RSI; the dot shows whether it is above (green) or below (red) its own average" },
    { k: "wStage", g: "wk", show: () => state.tf === "daily", label: "W-Stage 2", sub: "score /7", cls: "c", sort: (r) => r.w ? r.w.stage2 : -1, render: (r) => r.w ? `${r.w.stage2}/7` : "--", help: "Stage 2 checklist score on weekly candles" },
    { k: "lastEarn", g: "earn", label: "Last earn.", sort: (r) => r.lastEarn ? +r.lastEarn : 0, render: (r) => (r.eHist || []).length ? `<span class="ehist" tabindex="0" title="${esc("E-day move, last " + r.eHist.length + " results:\n" + r.eHist.map(([d, v]) => D.fmtShort(new Date(d + "T00:00:00")) + "  " + sgn(v)).join("\n"))}">${fmtDate(r.lastEarn)} <span aria-hidden="true">🕘</span></span>` : fmtDate(r.lastEarn), help: "Most recent results date. Hover the clock for the move on each of the last five results days" },
    { k: "e1", g: "earn", label: "−1D%", sort: (r) => r.e1, render: (r) => `<span class="${cls(r.e1)}">${sgn(r.e1)}</span>` },
    { k: "e0", g: "earn", label: "E-day%", sort: (r) => r.e0, render: (r) => pill(r.e0) },
    { k: "e2", g: "earn", label: "+1D%", sort: (r) => r.e2, render: (r) => `<span class="${cls(r.e2)}">${sgn(r.e2)}</span>` },
    { k: "nextEarn", g: "earn", label: "Next earn.", sort: (r) => r.nextEarn ? +r.nextEarn : 9e15, render: (r) => r.nextEarn ? `<b>${fmtDate(r.nextEarn)}</b>` : "--" },
    { k: "mfSchemes", g: "mf", show: () => state.market === "IN" && !!mfData, label: "Fund schemes", sub: "holding", cls: "c", sort: (r) => r.mf ? r.mf.schemes : -1, render: (r) => r.mf ? `<button class="tk mf-open" data-mf="${esc(r.ticker)}" title="See which funds hold ${esc(r.ticker)}">${r.mf.schemes}</button>` : "--", help: "How many actively managed mutual fund schemes held the stock at the last month-end (fund houses we track)" },
    { k: "mfStake", g: "mf", show: () => state.market === "IN" && !!mfData, label: "Fund stake", sub: "% of company", sort: (r) => r.mf ? r.mf.stake ?? -1 : -1, render: (r) => r.mf && r.mf.stake != null ? nf(r.mf.stake, 2) + "%" : "--", help: "Shares held by those schemes as a % of the company's shares" },
    { k: "mfChg", g: "mf", show: () => state.market === "IN" && !!mfData, label: "Fund shares", sub: "1M change", sort: (r) => r.mf ? r.mf.chg ?? -1e9 : -1e9, render: (r) => r.mf && r.mf.chg != null ? `<span class="${cls(r.mf.chg)}">${Math.abs(r.mf.chg) > 999 ? (r.mf.chg > 0 ? "> +999%" : "< −999%") : sgn(r.mf.chg)}</span>` : "--", help: "Change in shares held by the tracked schemes since the previous month-end (adjusted for bonus issues and splits)" },
    { k: "mfFlow", g: "mf", show: () => state.market === "IN" && !!mfData, label: "Bought / sold", sub: "schemes", cls: "c", sort: (r) => r.mf ? r.mf.new + r.mf.add - r.mf.exit - r.mf.trim : -999, render: (r) => r.mf ? `<span class="mf-flow" title="${r.mf.new} new, ${r.mf.add} added, ${r.mf.trim} trimmed, ${r.mf.exit} sold out"><span class="pos">▲${r.mf.new + r.mf.add}</span> <span class="neg">▼${r.mf.exit + r.mf.trim}</span></span>` : "--", help: "Schemes that bought or added (▲) versus trimmed or sold out (▼) last month" },
    { k: "mfNew", g: "mf", show: () => state.market === "IN" && !!mfData, label: "New / exits", sub: "schemes", cls: "c", sort: (r) => r.mf ? r.mf.new - r.mf.exit : -999, render: (r) => r.mf ? `${r.mf.new ? `<b class="pos">+${r.mf.new}</b>` : "0"} / ${r.mf.exit ? `<b class="neg">−${r.mf.exit}</b>` : "0"}` : "--", help: "Schemes that bought the stock for the first time / sold their whole holding last month" },
    { k: "mcap", g: "size", label: () => state.market === "US" ? "M.Cap ($B)" : "M.Cap (₹ Cr)", sort: (r) => r.mcap, render: (r) => r.mcap == null ? "--" : nf(r.mcap, state.market === "US" ? 1 : 0), help: "Market capitalisation: latest close × shares outstanding" },
    { k: "index", g: "size", label: "Index", cls: "l", sort: (r) => r.idx || "", render: (r) => `<span class="idx-cell">${r.idx ? esc(r.idx) : '<span class="caption">--</span>'}${r.fo ? ' <span class="tag fo" title="Has futures &amp; options on NSE">F&amp;O</span>' : ""}${r.series === "BE" ? ' <span class="tag be" title="Trade-to-trade (BE) segment: every trade must be settled by delivery">BE</span>' : ""}</span>`, help: "The most specific Nifty index the stock belongs to" },
    { k: "cmf", g: "size", label: "CMF", sub: "20", sort: (r) => r.cmf, render: (r) => `<span class="${cls(r.cmf)}">${nf(r.cmf, 2)}</span>`, help: "Chaikin Money Flow (20)" },
    { k: "dPivot", g: "piv", label: () => state.tf === "weekly" ? "W-pivot" : "D-pivot", cls: "l", sort: (r) => pivRank(r.dPivot), render: (r) => pivCell(r.dPivot) },
    { k: "wPivot", g: "piv", label: () => state.tf === "weekly" ? "M-pivot" : "W-pivot", cls: "l", sort: (r) => pivRank(r.wPivot), render: (r) => pivCell(r.wPivot) },
    { k: "avgVol", g: "add", label: "Avg vol", sub: "5 ÷ 20 bars", sort: (r) => r.avgVol, render: (r) => r.avgVol == null ? "--" : `<span class="${r.avgVol >= 1.5 ? "pos" : ""}">${nf(r.avgVol, 2)}x</span>`, help: "Average volume of the last 5 bars ÷ last 20 bars" },
    { k: "e200Slope", g: "add", label: "200 EMA", sub: "slope (10 bars)", sort: (r) => r.e200Slope, render: (r) => `<span class="${cls(r.e200Slope)}">${sgn(r.e200Slope, 2)}</span>`, help: "% change of the 200 EMA over 10 bars — positive means the long-term trend is rising" },
    { k: "e100Slope", g: "add", label: "100 EMA", sub: "slope (10 bars)", sort: (r) => r.e100Slope, render: (r) => r.e100Slope == null ? "--" : `<span class="${cls(r.e100Slope)}">${sgn(r.e100Slope, 2)}</span>${r.emaUp ? ' <span class="pill pos" title="100 and 200 EMAs both rising, 100 above 200">+ve</span>' : ""}`, help: "% change of the 100 EMA over 10 bars. '+ve' means the 100 and 200 EMAs are both rising and the 100 is above the 200" },
    { k: "mTight", g: "add", label: "M-tight", sub: "quiet months", cls: "c", sort: (r) => r.mTight ?? -1, render: (r) => r.mTight == null ? "--" : `<span class="badge-days" title="Strong month, then ${r.mTight} tight month${r.mTight > 1 ? "s" : ""}">${r.mTight} mo</span>`, help: "Monthly tight setup: a strong bullish month followed by 1–3 quiet months holding its upper half. Shows how many quiet months so far" },
    { k: "rsSlope", g: "add", label: "RS slope", sub: "20 bars", sort: (r) => r.rsSlope, render: (r) => `<span class="${cls(r.rsSlope)}">${sgn(r.rsSlope)}</span>`, help: "% change over 20 bars of the stock's price relative to its benchmark index" },
    { k: "rsiX", g: "add", label: "RSI > MA", sub: "bars since", cls: "c", sort: (r) => r.rsiX ?? 999, render: (r) => r.rsiX == null ? "--" : r.rsiX === 0 ? '<span class="badge-days">today</span>' : `<span class="badge-days">${r.rsiX} ago</span>`, help: "Bars since RSI crossed above its 14-period average (within the last 30)" },
    { k: "added", g: "wl", show: () => state.list >= 0, label: "Added", sort: (r) => wlMeta(state.list)[r.ticker]?.d || "", render: (r) => { const m = wlMeta(state.list)[r.ticker]; return m ? D.fmtShort(new Date(m.d + "T00:00:00")) : "--"; } },
    { k: "sinceAdded", g: "wl", show: () => state.list >= 0, label: "Since added", sub: "% change", sort: (r) => { const m = wlMeta(state.list)[r.ticker]; return m && m.p ? (r.price / m.p - 1) * 100 : null; }, render: (r) => { const m = wlMeta(state.list)[r.ticker]; return m && m.p ? pill(+((r.price / m.p - 1) * 100).toFixed(1)) : "--"; }, help: "Change since the stock was added to this watchlist" },
    { k: "notes", g: "notes", label: "Notes", cls: "l", sort: (r) => notes[r.ticker] || "", render: (r) => `<button class="note-btn ${notes[r.ticker] ? "has" : ""}" data-note="${esc(r.ticker)}">${notes[r.ticker] ? esc(notes[r.ticker]) : "+ Add note"}</button>` },
  ];
  const GROUPS = { core: "", pv: "Today", since: () => "Since " + (settings.since ? D.fmtShort(new Date(settings.since + "T00:00:00")) : "date"), wl: "Watchlist", str: "Strength & trend", bo: "Breakout", wk: "Weekly (in daily view)", earn: "Earnings reaction", mf: () => "Mutual funds" + (mfData ? " · " + monthName(mfData.month) : ""), size: "Size & flow", piv: "Pivots", add: "Additional", notes: "Research" };
  const GJUMP = { pv: "Today", str: "Strength", bo: "Breakout", wk: "Weekly", earn: "Earnings", mf: "Funds", size: "Size", piv: "Pivots", add: "More", notes: "Notes" };
  const AUTO_GROUPS = ["since", "wl"]; // shown automatically when a date / watchlist is chosen
  const PIV = ["Below S2", "S2-S1", "S1-PP", "PP-R1", "R1-R2", "Above R2"];
  const pivRank = (z) => PIV.indexOf(z);
  const pivCell = (z) => z ? `<span class="${pivRank(z) >= 3 ? "pos" : "neg"}">${z}</span>` : "--";
  const val = (v, r) => typeof v === "function" ? v(r) : v || "";

  // ---------- filtering ----------
  const numOr = (v) => (v === "" || v == null || isNaN(+v) ? null : +v);
  function filtered() {
    const f = state.filters, q = state.q.trim().toLowerCase();
    const n = Object.fromEntries(Object.entries(f).map(([k, v]) => [k, typeof v === "boolean" ? v : numOr(v)]));
    const listSet = state.list >= 0 ? new Set(lists[state.list].items) : null;
    const today = data.session;
    const pats = f.pats ? f.pats.split(",") : null;
    let rows = data.rows.filter((r) => {
      if (!baseOK(r)) return false;
      if (listSet && !listSet.has(r.ticker)) return false;
      if (q && !(r.ticker.toLowerCase().includes(q) || r.name.toLowerCase().includes(q) || r.sector.toLowerCase().includes(q))) return false;
      for (const id of state.presets) { const p = PRESETS.find((x) => x.id === id); if (p && !p.test(r)) return false; }
      if (n.priceMin != null && r.price < n.priceMin) return false;
      if (n.priceMax != null && r.price > n.priceMax) return false;
      if (n.chgMin != null && !(chgOf(r) >= n.chgMin)) return false;
      if (n.chgMax != null && !(chgOf(r) <= n.chgMax)) return false;
      if (n.rsiMin != null && r.rsi < n.rsiMin) return false;
      if (n.rsiMax != null && r.rsi > n.rsiMax) return false;
      if (n.volMin != null && !(volOf(r) >= n.volMin)) return false;
      if (n.from52Min != null && r.from52 < n.from52Min) return false;
      if (n.from20Max != null && !(fromEma(r) <= n.from20Max)) return false;
      if (n.stageMin != null && r.stage2 < n.stageMin) return false;
      if (n.rsMin != null && (r.rs ?? 0) < n.rsMin) return false;
      if (n.turnMin != null && r.turnover < n.turnMin * (state.market === "US" ? 1e6 : 1e7)) return false;
      if (f.above50 && !r.emas[50]) return false;
      if (f.above200 && !r.emas[200]) return false;
      if (f.wAbove && !wUp(r)) return false;
      if (n.mfMin != null && !((r.mf ? r.mf.schemes : 0) >= n.mfMin)) return false;
      if (n.mfStakeMin != null && !((r.mf ? r.mf.stake ?? 0 : 0) >= n.mfStakeMin)) return false;
      if (f.wRsiMA && !(r.w && r.w.rsiAboveMA)) return false;
      if (f.crossRecent && !(crossOf(r) != null && crossOf(r) <= 5)) return false;
      if (f.nearEarn && !(r.nextEarn && (r.nextEarn - today) / 864e5 <= 14)) return false;
      if (n.mcapMin != null && !(r.mcap >= n.mcapMin)) return false;
      if (n.mcapMax != null && !(r.mcap <= n.mcapMax)) return false;
      if (f.seg === "fo" && !r.fo) return false;
      if (f.seg === "nofo" && r.fo) return false;
      if (f.seg === "nobe" && r.series === "BE") return false;
      if (n.rsiXMax != null && !(r.rsiX != null && r.rsiX <= n.rsiXMax)) return false;
      if (n.rsT30 != null && !((r.rsHist?.[0] ?? -1) >= n.rsT30)) return false;
      if (n.rsT15 != null && !((r.rsHist?.[1] ?? -1) >= n.rsT15)) return false;
      if (n.rsT5 != null && !((r.rsHist?.[2] ?? -1) >= n.rsT5)) return false;
      if (pats && !(r.pat || []).some((p) => pats.includes(p))) return false;
      if (f.avoidEarn7 && r.nextEarn && (r.nextEarn - today) / 864e5 <= 7 && r.nextEarn >= today) return false;
      if (f.onlyNotes && !notes[r.ticker]) return false;
      return true;
    });
    const col = COLS.find((c) => c.k === state.sort.key) || COLS.find((c) => c.k === "rs");
    const dir = state.sort.dir;
    rows.sort((a, b) => {
      const x = col.sort(a), y = col.sort(b);
      if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1;
      return (typeof x === "string" ? x.localeCompare(y) : x - y) * dir;
    });
    return rows;
  }

  // ---------- rendering: header bits ----------
  function renderIndices() {
    if (!$("#indices")) return;
    $("#indices").innerHTML = data.indices.map((x, i) => `<${x.file ? `button type="button" data-index="${i}" title="Open the ${esc(x.name)} chart"` : "div"}><span>${esc(x.name)}</span><span><b>${nf(x.value, 2)}</b><small class="${cls(x.chg)}">${sgn(x.chg, 2)}</small></span></${x.file ? "button" : "div"}>`).join("");
  }
  function spark(hist, color) {
    const w = 120, h = 22, min = Math.min(...hist), max = Math.max(...hist), span = max - min || 1;
    const pts = hist.map((v, i) => `${(i / (hist.length - 1)) * w},${h - 2 - ((v - min) / span) * (h - 4)}`).join(" ");
    return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;
  }
  function breadthColor(b) {
    const v = b.key === "ad" ? b.value + 50 : b.value;
    return v >= 60 ? "var(--pos)" : v >= 40 ? "var(--amber)" : "var(--neg)";
  }
  function renderBreadth() {
    const el = $("#breadth");
    el.hidden = !state.health;
    $("#healthBtn").classList.toggle("active", state.health);
    $("#healthBtn").setAttribute("aria-expanded", state.health);
    el.innerHTML = data.breadth.map((b) => {
      const c = breadthColor(b);
      return `<button class="tile" style="--c:${c}" data-breadth="${b.key}" title="${esc(b.help)}">
        <div class="l">${esc(b.label)}</div>
        <div><span class="v">${b.value > 0 && b.key === "ad" ? "+" : ""}${nf(b.value)}%</span><span class="d ${cls(b.delta)}">${b.delta >= 0 ? "↗" : "↘"} ${nf(Math.abs(b.delta))} pts</span></div>
        ${spark(b.history, c)}</button>`;
    }).join("");
  }
  function renderSectorsSelect() {
    const count = {};
    data.rows.forEach((r) => { count[r.sector] = (count[r.sector] || 0) + 1; });
    const secs = Object.keys(count).sort();
    state.sector = state.sector.filter((s) => secs.includes(s));
    $("#secList").innerHTML = secs.map((s) => `<label class="check" data-name="${esc(s.toLowerCase())}"><input type="checkbox" data-sec="${esc(s)}" ${state.sector.includes(s) ? "checked" : ""}/> ${esc(s)} <small>${count[s]}</small></label>`).join("");
    renderSecSummary(); renderCap();
  }
  function renderPresets() {
    const box = $("#presets");
    const base = data ? data.rows.filter(baseOK) : [];
    const n = (p) => base.filter(p.test).length.toLocaleString("en-IN");
    const more = $("#moreScans").open;
    $("#feat").innerHTML = FEATURED.map((p) => `<button type="button" class="kchip" data-preset="${p.id}" aria-pressed="${state.presets.includes(p.id)}" title="${esc(p.help)}">${esc(p.label)} ${data ? `<small>${n(p)}</small>` : ""}</button>`).join("")
      + `<button type="button" class="kchip more-chip" id="moreChip" aria-expanded="${more}" aria-controls="moreScans">More scans ${more ? "▴" : "▾"}</button>`;
    const act = state.presets.map((id) => PRESETS.find((x) => x.id === id)).filter(Boolean);
    const sec = state.view === "sectors";
    $("#presetHelp").hidden = sec || !act.length;
    $("#presetHelp").innerHTML = act.map((p) => `<b>${esc(p.label)}:</b> ${esc(p.help)}`).join("<br>") + (act.length ? " Tap a stock for its chart and checklist." : "");
    $("#scrTitle").textContent = sec ? "Sectors" : act.length === 1 ? act[0].label : act.length ? act.length + " scans combined" : "Screener";
    $("#scrSub").textContent = sec ? "· where money is flowing" : act.length ? "" : "Every " + (state.market === "US" ? "US" : "NSE") + " stock, scored on trend, momentum and strength. Start with a one-tap scan.";
    $("#feat").hidden = sec;
    if (act.some((p) => !p.featured) && !$("#moreScans").open) { $("#moreScans").open = true; return renderPresets(); }
    document.body.dataset.page = sec ? "sectors" : "screener";
    $$("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === document.body.dataset.page));
    const chip = (p) => `<button class="chip" data-preset="${p.id}" aria-pressed="${state.presets.includes(p.id)}" title="${esc(p.help)}">${esc(p.label)}${data ? ` <small class="cnt">${n(p)}</small>` : ""}</button>`;
    const rest = PRESETS.filter((p) => !p.featured);
    box.innerHTML = PGROUPS.map(([g, label]) => { const ks = Object.keys(PGROUP), ps = rest.filter((p) => (PGROUP[p.id] || "other") === g).sort((x, y) => ks.indexOf(x.id) - ks.indexOf(y.id)); return ps.length ? `<div class="pgrp"><span class="pg-l">${label}</span>${ps.map(chip).join("")}</div>` : ""; }).join("")
      + `<div class="pgrp"><span style="flex:1"></span><button class="chip" id="shareBtn" title="Copy a link to this exact screen">🔗 Share active filters</button></div>`;
  }

  // ---------- rendering: main table ----------
  function groupOrder() { const all = Object.keys(GROUPS).filter((g) => g !== "core"); return [...state.order.filter((g) => all.includes(g)), ...all.filter((g) => !state.order.includes(g))]; }
  function visibleCols() {
    const ord = groupOrder(), rank = (g) => g === "core" ? -1 : ord.indexOf(g);
    return COLS.filter((c) => (c.g === "core" || !state.hidden.includes(c.g)) && (!c.show || c.show()))
      .map((c, i) => [c, i]).sort((a, b) => rank(a[0].g) - rank(b[0].g) || a[1] - b[1]).map((x) => x[0]);
  }
  function renderStocks() {
    $("#secTabs").hidden = true; $("#secExtra").hidden = true; $("#tableWrap").hidden = false;
    const rows = filtered();
    const cols = visibleCols();
    // group header
    let groupRow = "", prev = null, span = 0;
    const flush = () => { if (prev !== null) groupRow += `<th colspan="${span}" data-g="${prev}" ${prev === "core" ? `class="sticky" style="--left:0"` : ""}>${prev === "core" ? "" : esc(val(GROUPS[prev]))}</th>`; };
    cols.forEach((c) => { if (c.g !== prev) { flush(); prev = c.g; span = 0; } span++; });
    flush();
    // sticky offsets
    let left = 0; const lefts = {};
    cols.forEach((c) => { if (c.sticky) { lefts[c.k] = left; left += c.w; } });
    const thCls = (c) => [c.cls || "", c.sort ? "sortable" : "", state.sort.key === c.k ? "sorted" : "", c.sticky ? "sticky" : "", c.last ? "sticky-last" : ""].join(" ");
    const stickyStyle = (c) => c.sticky ? `style="--left:${lefts[c.k]}px;min-width:${c.w}px;max-width:${c.w}px"` : "";
    const head = `<thead><tr class="groups">${groupRow}</tr><tr class="cols">${cols.map((c) => `<th class="${thCls(c)}" ${stickyStyle(c)} ${c.sort ? `data-sort="${c.k}" tabindex="0" aria-sort="${state.sort.key === c.k ? (state.sort.dir > 0 ? "ascending" : "descending") : "none"}"` : ""} ${c.help ? `title="${esc(c.help)}"` : ""}>${c.sort ? `<span class="arrow">${state.sort.key === c.k ? (state.sort.dir > 0 ? "↑" : "↓") : "⇅"}</span>` : ""}${esc(val(c.label))}${c.sub ? `<span class="sub">${esc(val(c.sub))}</span>` : ""}</th>`).join("")}</tr></thead>`;
    const body = rows.slice(0, state.limit).map((r, i) => `<tr>${cols.map((c) => `<td class="${c.cls || ""} ${c.sticky ? "sticky" : ""} ${c.last ? "sticky-last" : ""}" ${stickyStyle(c)}>${c.render(r, i)}</td>`).join("")}</tr>`).join("");
    const mob = matchMedia("(max-width: 760px)").matches, cardsOn = state.vw ? state.vw === "cards" : mob;
    document.body.classList.toggle("cards-on", cardsOn);
    $$("[data-vw]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.vw === (cardsOn ? "cards" : "table"))));
    const gs = [...new Set(cols.map((c) => c.g))].filter((g) => GJUMP[g]);
    $("#gJump").hidden = cardsOn || gs.length < 3;
    $("#gJump").innerHTML = `<span class="pg-l">Jump to</span>` + gs.map((g) => `<button type="button" class="chip" data-jump="${g}">${GJUMP[g]}</button>`).join("");
    if (cardsOn) $("#scards").innerHTML = rows.slice(0, state.limit).map((r) => `<a href="?stock=${encodeURIComponent(r.ticker)}" data-open="${esc(r.ticker)}"><span class="t">${esc(r.ticker)} <span class="cap ${r.cap}">${r.cap === "MI" ? "Mic" : r.cap}</span></span><span class="p">${cur()}${nf(r.price, 1)}</span><span class="m">${esc(r.sector)} · RS ${r.rs ?? "--"} · Stage 2 ${r.stage2 ?? "--"}/7 · RSI ${r.rsi}${r.from52 == null ? "" : " · " + sgn(r.from52) + " from high"}</span><span class="c ${cls(r.chg)}">${sgn(r.chg)}</span></a>`).join("") || `<div class="empty">No stocks match these filters. Try removing a scan or widening a range.</div>`;
    $("#grid").innerHTML = head + `<tbody>${body || `<tr><td class="l" colspan="${cols.length}" style="height:80px;color:var(--muted)">No stocks match these filters. Try removing a scan or widening a range.</td></tr>`}</tbody>`;
    $("#metaLeft").innerHTML = `<b>${rows.length.toLocaleString("en-IN")}</b> stocks · sorted by ${esc(val(COLS.find((c) => c.k === state.sort.key)?.label))} ${state.sort.dir > 0 ? "↑" : "↓"}${data.source === "demo" ? ` <span class="demo-flag" title="No data/*.json found — showing synthetic values. Run pipeline/build_data.py.">DEMO DATA</span>` : ""}`;
    $("#metaRight").innerHTML = `<button class="chip" id="copyBtn">⧉ Copy tickers</button> <button class="chip" id="xlsBtn" title="Download this screen as an Excel file">⤓ Excel</button>`;
    $("#showing").textContent = `Showing ${Math.min(state.limit, rows.length)} of ${rows.length}`;
    $("#moreBtn").hidden = rows.length <= state.limit;
    renderActiveFilters();
    return rows;
  }

  const liquidRow = (r) => !window.Kestrel.rules || Kestrel.rules.good(r);
  function sectorAgg() {
    const base = data.rows.filter((r) => liquidRow(r) && r.sector && r.sector !== "Unclassified");
    const by = {};
    base.forEach((r) => { (by[r.sector] = by[r.sector] || []).push(r); });
    const out = Object.entries(by).filter(([, rs]) => rs.length >= 3).map(([sector, rs]) => {
      const n = rs.length, avg = (f) => rs.reduce((s, r) => s + (f(r) ?? 0), 0) / n;
      const h = rs.filter((r) => r.rsHist && r.rsHist[2] != null && r.rsHist[3] != null);
      const adv = rs.filter((r) => r.chg > 0).length, dec = rs.filter((r) => r.chg < 0).length;
      return { sector, n, chg: avg((r) => r.chg), rs: avg((r) => r.rs), rsChg: h.length ? h.reduce((a, r) => a + r.rsHist[3] - r.rsHist[2], 0) / h.length : 0,
        e20: (rs.filter((r) => r.emas[20]).length / n) * 100, e200: (rs.filter((r) => r.emas[200]).length / n) * 100, adv, dec, bo: rs.filter((r) => r.bo).length,
        leaders: [...rs].sort((a, b) => (b.rs ?? 0) - (a.rs ?? 0)).slice(0, 3).map((r) => r.ticker) };
    });
    out.forEach((s) => { s.score = s.rs * 0.5 + s.e20 * 0.25 + s.e200 * 0.25; });
    out.sort((a, b) => b.score - a.score).forEach((s, i) => (s.rank = i + 1));
    return out;
  }
  const SECTOR_COLS = [
    { k: "rank", label: "Rank", cls: "c" }, { k: "sector", label: "Industry", cls: "l" }, { k: "n", label: "Stocks" },
    { k: "chg", label: "1D%" }, { k: "rs", label: "Avg RS" }, { k: "rsChg", label: "RS change 1W", help: "Change in the average RS rank of the group's stocks over the last 5 sessions" },
    { k: "e20", label: "% above 20 EMA" }, { k: "e200", label: "% above 200 EMA" },
    { k: "adv", label: "Adv / Dec", cls: "c" }, { k: "bo", label: "Breakouts" }, { k: "leaders", label: "Leaders by RS", cls: "l" },
  ];
  let sectorSort = { key: "rank", dir: 1 };
  function asOfHtml() {
    const a = D.asOf(data);
    return `<span title="Every figure is from this day's market close">${esc(a.close)}</span>${provBadge()}${a.updated ? ` · <span class="meta-upd">${esc(a.updated)}</span>` : ""}`;
  }
  function provBadge() {
    return data.provisional ? ` <span class="demo-flag" title="Yahoo hasn't published the official daily bar for ${esc(data.provisional.date)} yet, so it was built from hourly data. Closes may differ slightly from the official close and volume is incomplete. It is replaced automatically on the next refresh.">PROVISIONAL</span>` : "";
  }
  // ---------- sector dashboards: money flow, CMF heatmap, RS leadership ----------
  const SEC_GROUPS = [["NSE sectors", [["idx", "Scorecard"], ["rrg", "Rotation chart"]]], ["Industries <small>(from our stocks)</small>", [["table", "Table"], ["flow", "Money flow"]]]];
  // ---------- sectoral indices (data/IN-sectoridx.json) ----------
  let secIdx = null, secIdxSort = { k: "chg66", dir: -1 };
  const loadSecIdx = () => secIdx || (secIdx = fetch(`data/${state.market}-sectoridx.json`, { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error("missing"); return r.json(); }).catch((e) => { secIdx = null; throw e; }));
  const idxTrend = (x) => x.stage2 >= 6 && x.emas[50] ? ["pos", "Uptrend"] : x.stage2 <= 2 && !x.emas[200] ? ["neg", "Downtrend"] : !x.emas[50] && x.emas[200] ? ["amber", "Pulling back"] : ["", "Mixed"];
  const relSpark = (v) => { if (!v || v.length < 5) return ""; const lo = Math.min(...v), hi = Math.max(...v), W = 90, H = 26; const pts = v.map((x, i) => `${(i * W / (v.length - 1)).toFixed(1)},${(H - 2 - ((x - lo) / (hi - lo || 1)) * (H - 4)).toFixed(1)}`).join(" "); const up = v[v.length - 1] >= v[0]; return `<svg class="rel-sp" viewBox="0 0 ${W} ${H}" aria-hidden="true"><polyline fill="none" stroke="var(${up ? "--pos" : "--neg"})" stroke-width="1.6" points="${pts}"/></svg>`; };
  const IDX_COLS = [
    ["name", "Index", "l"], ["price", "Value"], ["chg", "1D"], ["chg5", "1W"], ["chg22", "1M"], ["chg66", "3M"], ["chg250", "1Y"],
    ["rel20", "vs market", "c", "Change in the index relative to the benchmark (Nifty 500) over 20 sessions; the line shows the last 60"], ["rsi", "RSI", "c"], ["emas", "EMAs", "c", "Price above the 10/20/50/200-day EMAs: green above, red below"],
    ["from20", "% from 20 EMA"], ["from52", "From 52W high"], ["stage2", "Stage 2", "c"], ["trend", "Trend", "c"],
  ];
  // Sector scorecard (NSE data): trend vs the Nifty 500 over 3M and 1Y, weekly rotation, valuation.
  const TREND = {
    Strong: ["pos", "Beat the Nifty 500 over both 3 months and 1 year."],
    Rising: ["impr", "Beat the Nifty 500 over 3 months, not yet over 1 year: new strength."],
    Fading: ["amber", "Beat the Nifty 500 over 1 year, but not the last 3 months: strength fading."],
    Weak: ["neg", "Trailed the Nifty 500 over both 3 months and 1 year."],
  };
  const PERIODS = ["1D", "1W", "1M", "3M", "6M", "1Y"];
  const sc = { per: "3M", kind: "sector", mode: "gap", view: "perf", trend: "all" };
  const trendPill = (t) => t ? `<span class="pill ${TREND[t][0]}" title="${esc(TREND[t][1])}">${t}</span>` : `<span class="caption" title="Less than a year of history">New</span>`;
  const quadPill = (x) => { const p = x.rrg && x.rrg[x.rrg.length - 1]; if (!p) return "--"; const q = QUAD[quadOf(p)]; return `<span class="pill ${q[1]} soft" title="${esc(q[2])}">${q[0]}</span>`; };
  const fx = (v, d = 2) => v == null ? "--" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(d);
  const pp = (v, d = 1) => v == null ? "--" : `<span class="${cls(v)}">${fx(v, d)}</span>`;
  const monYr = (iso) => new Date(iso + "T00:00:00").toLocaleDateString("en-GB", { month: "short", year: "numeric" });
  const peTxt = (x) => x.peDev == null ? "" : Math.abs(x.peDev) < 1 ? "near usual" : `${nf(Math.abs(x.peDev), 0)}% ${x.peDev > 0 ? "above" : "below"} usual`;
  const peCell = (x) => x.pe == null ? "--" : `${nf(x.pe, 1)}${x.peDev == null ? "" : ` <small class="${x.peDev > 20 ? "warnc" : x.peDev < -20 ? "pos" : "faint"}" title="P/E vs its median of ${nf(x.peMed, 1)} over ${x.peN} sessions since ${esc(monYr(x.peFrom))}">· ${peTxt(x)}</small>`}`;
  const sName = (x) => x.short || x.name.replace(/^Nifty (India )?/, "");
  function scoreHtml(j) {
    if (!j.bench || !j.rows[0] || !j.rows[0].gap) return secIdxTech(j);
    const all = j.rows.filter((x) => sc.kind === "all" || x.kind === sc.kind);
    const changed = all.filter((x) => x.trend && x.trendPrev && x.trend !== x.trendPrev).sort((a, b) => (b.gap["3M"] ?? -1e9) - (a.gap["3M"] ?? -1e9));
    let rows = sc.trend === "all" ? all : sc.trend === "changed" ? changed : all.filter((x) => x.trend === sc.trend);
    const v = (x, k = sc.per) => sc.mode === "gap" ? x.gap[k] : x.ret[k];
    const key = (x, k) => k === "name" ? sName(x) : k === "trend" ? ["Weak", "Fading", "Rising", "Strong"].indexOf(x.trend) : k === "pe" ? x.peDev : k === "per" ? v(x) : k.startsWith("g") ? x.gap[k.slice(1)] : null;
    const sk = secIdxSort.k in { name: 1, trend: 1, pe: 1, per: 1, g1M: 1, g3M: 1, g1Y: 1 } ? secIdxSort : { k: "per", dir: -1 };
    rows = [...rows].sort((a, b) => sk.k === "name" ? sName(a).localeCompare(sName(b)) * sk.dir : ((key(a, sk.k) ?? -1e9) - (key(b, sk.k) ?? -1e9)) * sk.dir);
    const withP = all.filter((x) => v(x) != null), beat = withP.filter((x) => x.gap[sc.per] > 0).length;
    const top = [...withP].sort((a, b) => v(b) - v(a))[0], low = [...withP].sort((a, b) => v(a) - v(b))[0];
    const max = Math.max(1, ...rows.map((x) => Math.abs(v(x) ?? 0)));
    const bar = (val) => val == null ? "--" : `<span class="sbar"><span class="sbar-t"><i class="${val >= 0 ? "p" : "n"}" style="${val >= 0 ? "left:50%" : `right:50%`};width:${(Math.abs(val) / max * 50).toFixed(1)}%"></i></span><b class="${cls(val)}">${fx(val, 2)}</b></span>`;
    const cnt = (t) => all.filter((x) => x.trend === t).length;
    const seg = (name, opts, cur) => `<div class="seg sm" role="group">${opts.map(([k, l]) => `<button type="button" data-sc-${name}="${k}" aria-pressed="${cur === k}">${l}</button>`).join("")}</div>`;
    const th = (k, l, c = "", help = "") => `<th class="${c} sortable ${sk.k === k ? "sorted" : ""}" data-sidx-sort="${k}" tabindex="0" ${help ? `title="${esc(help)}"` : ""} aria-sort="${sk.k === k ? (sk.dir > 0 ? "ascending" : "descending") : "none"}">${l}</th>`;
    const br = j.bench.ret;
    return `<div class="sc-kpis">
        <div class="sc-kpi dark"><small>Nifty 500</small><b>${nf(j.bench.price, 0)}</b><span>${sc.per} ${fx(br[sc.per], 2)}% · P/E ${nf(j.bench.pe, 1)}</span></div>
        <div class="sc-kpi"><small>Top over ${sc.per}</small><b>${top ? esc(sName(top)) : "--"}</b><span>${top ? `${fx(top.ret[sc.per], 2)}% return` : ""}</span></div>
        <div class="sc-kpi"><small>Beating the market</small><b>${beat} / ${withP.length}</b><span>over ${sc.per}</span></div>
        <div class="sc-kpi"><small>Weakest over ${sc.per}</small><b>${low ? esc(sName(low)) : "--"}</b><span>${low ? `${fx(low.ret[sc.per], 2)}% return` : ""}</span></div>
      </div>
      <div class="sc-ctl">${seg("kind", [["sector", "Sectors"], ["theme", "Themes"], ["all", "All"]], sc.kind)}${seg("per", PERIODS.map((p) => [p, p]), sc.per)}${seg("mode", [["gap", "vs Nifty 500"], ["ret", "Returns"]], sc.mode)}</div>
      <div class="sc-bar"><b class="sc-ttl">${rows.length} ${sc.kind === "theme" ? "themes" : sc.kind === "all" ? "indices" : "sectors"}</b><div class="sc-chips" role="group" aria-label="Filter by trend">
        <button type="button" class="chip" data-sc-trend="all" aria-pressed="${sc.trend === "all"}">All <small>${all.length}</small></button>
        ${Object.keys(TREND).map((t) => `<button type="button" class="chip tr-${TREND[t][0]}" data-sc-trend="${t}" aria-pressed="${sc.trend === t}" title="${esc(TREND[t][1])}">${t} <small>${cnt(t)}</small></button>`).join("")}
        <button type="button" class="chip" data-sc-trend="changed" aria-pressed="${sc.trend === "changed"}" title="Trend different from ${esc(j.prevAsOf ? shortD(j.prevAsOf) : "a month ago")}">Changed <small>${changed.length}</small></button>
      </div></div>
      ${changed.length && sc.trend !== "changed" ? `<div class="sc-changed"><b>Changed since ${esc(shortD(j.prevAsOf))}</b>${changed.map((x) => `<button type="button" class="sc-mv" data-sidx="${esc(x.symbol)}">${esc(sName(x))} ${trendPill(x.trendPrev)}<span class="arr">→</span>${trendPill(x.trend)}</button>`).join("")}</div>` : ""}
      <div class="table-wrap"><table class="grid sidx sc-t"><thead><tr class="cols">${th("name", "Index", "l sticky")}${th("trend", "Trend", "c", "3-month and 1-year return vs the Nifty 500")}<th class="c" title="Weekly rotation from the Rotation chart">Rotation</th>${th("per", `${sc.per} ${sc.mode === "gap" ? "vs Nifty 500 (pp)" : "return (%)"}`, "c")}${th("g1M", "1M", "", "Lead over the Nifty 500, percentage points")}${th("g3M", "3M", "", "Lead over the Nifty 500, percentage points")}${th("g1Y", "1Y", "", "Lead over the Nifty 500, percentage points")}${th("pe", "P/E vs its usual", "", "Today's P/E, and how far it is from its own median over the last 2 years")}</tr></thead>
      <tbody>${rows.map((x) => `<tr><td class="l sticky"><button class="tk" data-sidx="${esc(x.symbol)}">${esc(sName(x))}</button></td><td class="c">${trendPill(x.trend)}</td><td class="c">${quadPill(x)}</td><td class="c">${bar(v(x))}</td><td>${pp(x.gap["1M"])}</td><td>${pp(x.gap["3M"])}</td><td>${pp(x.gap["1Y"])}</td><td>${peCell(x)}</td></tr>`).join("") || `<tr><td colspan="8" class="caption" style="padding:16px">No indices in this group.</td></tr>`}</tbody></table></div>
      <div class="sc-cards">${rows.map((x) => `<button type="button" class="sc-card" data-sidx="${esc(x.symbol)}"><b>${esc(sName(x))}</b><span class="tp">${trendPill(x.trend)} ${quadPill(x)}</span>
        <span class="m"><span class="${cls(v(x))}">${fx(v(x), 1)}</span> ${sc.mode === "gap" ? "vs Nifty 500" : "return"} (${sc.per})${x.pe != null ? ` · P/E ${nf(x.pe, 1)}${x.peDev != null ? ", " + peTxt(x) : ""}` : ""}</span></button>`).join("") || '<p class="caption" style="padding:12px">No indices in this group.</p>'}</div>
      <div class="sc-foot">${seg("view", [["perf", "Performance"], ["tech", "Technicals"]], sc.view)}<span class="caption">NSE closing data, ${esc(shortD(j.asOf))}. pp = percentage points ahead of the Nifty 500. Tap a sector for its card and chart. Indices under a year old show “New”.</span></div>`;
  }
  function secIdxHtml(j) {
    if (sc.view === "perf" && j.bench) return scoreHtml(j);
    return secIdxTech(j) + (j.bench ? `<div class="sc-foot"><div class="seg sm" role="group"><button type="button" data-sc-view="perf" aria-pressed="false">Performance</button><button type="button" data-sc-view="tech" aria-pressed="true">Technicals</button></div></div>` : "");
  }
  function secIdxTech(j) {
    const val_ = (x, k) => k === "rel20" ? (x.rel ? x.rel["20"] : null) : k === "trend" ? x.stage2 : k === "emas" ? Object.values(x.emas).filter(Boolean).length : x[k];
    const rows = [...j.rows].sort((a, b) => { const k = secIdxSort.k; if (k === "name") return a.name.localeCompare(b.name) * secIdxSort.dir; return ((val_(a, k) ?? -1e9) - (val_(b, k) ?? -1e9)) * secIdxSort.dir; });
    const lead = rows.filter((x) => x.rel && x.rel["20"] > 0).length;
    const dates = [...new Set(j.rows.map((x) => x.date))].sort();
    const cell = (x, k) => {
      switch (k) {
        case "name": return `<button class="tk" data-sidx="${esc(x.symbol)}" title="Open the ${esc(x.name)} chart">${esc(x.short || x.name)}</button>`;
        case "price": return nf(x.price, 0);
        case "chg": return pill(x.chg);
        case "rel20": return x.rel ? `<span class="rel"><span class="${cls(x.rel["20"])}">${sgn(x.rel["20"])}</span>${relSpark(x.relHist)}</span>` : "--";
        case "rsi": return `${x.rsi} <span class="dot ${x.rsiAboveMA ? "up" : "dn"}" title="${x.rsiAboveMA ? "Above" : "Below"} its 14-day average"></span>`;
        case "emas": return `<span class="emas">${[10, 20, 50, 200].map((p) => `<span class="${x.emas[p] ? "up" : "dn"}">${p}</span>`).join("")}</span>`;
        case "stage2": return `${x.stage2}/7`;
        case "trend": { const t = idxTrend(x); return `<span class="pill ${t[0]}">${t[1]}</span>`; }
        default: return `<span class="${cls(x[k])}">${sgn(x[k])}</span>`;
      }
    };
    return `<div class="sec-help"><b>Nifty's sector indices, read like stocks.</b> ${lead} of ${rows.length} are beating the ${esc(j.benchmark || "Nifty 50")} over the last month. Tap an index for its chart, or a header to sort.${dates.length ? ` <span class="caption">Index prices from ${j.source === "NSE" ? "NSE" : "Yahoo Finance"}, to ${esc(shortD(dates[dates.length - 1]))}.</span>` : ""}</div>
      <div class="table-wrap"><table class="grid sidx"><thead><tr class="cols">${IDX_COLS.map(([k, l, c, help]) => `<th class="${c || ""} sortable ${secIdxSort.k === k ? "sorted" : ""}" data-sidx-sort="${k}" tabindex="0" ${help ? `title="${esc(help)}"` : ""} aria-sort="${secIdxSort.k === k ? (secIdxSort.dir > 0 ? "ascending" : "descending") : "none"}">${l}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((x) => `<tr>${IDX_COLS.map(([k, , c]) => `<td class="${c || ""}">${cell(x, k)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  async function renderSecIdx(box) {
    if (state.market !== "IN") { box.innerHTML = `<p class="caption" style="padding:16px">Sectoral indices are available for India only.</p>`; return; }
    box.innerHTML = '<p class="caption" style="padding:16px">Loading sectoral indices…</p>';
    try { const j = await loadSecIdx(); if (state.secTab === "idx") box.innerHTML = secIdxHtml(j); }
    catch (e) { box.innerHTML = `<p class="caption" style="padding:16px">Sectoral index data isn't available yet. It is written by the data pipeline on its next run.</p>`; }
  }
  // ---------- rotation chart (relative rotation graph) from data/IN-sectoridx.json ----------
  const QUAD = {
    lead: ["Leading", "pos", "Beating the market and still gaining."],
    weak: ["Weakening", "amber", "Still ahead of the market, but losing pace: often where rallies tire."],
    lag: ["Lagging", "neg", "Behind the market and still slipping."],
    impr: ["Improving", "impr", "Behind the market but turning up: where new leaders often appear first."],
  };
  const quadOf = (p) => p[0] >= 100 ? (p[1] >= 100 ? "lead" : "weak") : (p[1] >= 100 ? "impr" : "lag");
  let rrgOnly = null, rrgKind = "sector";
  function rrgHtml(j) {
    const kinds = j.rows.some((x) => x.kind);
    const rows = j.rows.filter((x) => x.rrg && x.rrg.length >= 2 && (!kinds || rrgKind === "all" || x.kind === rrgKind));
    if (!rows.length) return `<p class="caption" style="padding:16px">The rotation chart appears after the next evening data update.</p>`;
    const shown = rows.map((x) => ({...x, rrg: x.rrg.slice(-5)}));
    const all = shown.flatMap((x) => rrgOnly && x.symbol === rrgOnly ? x.rrg : [x.rrg[x.rrg.length - 1]]);
    const span = (k) => Math.max(1.5, ...all.map((p) => Math.abs(p[k] - 100))) * 1.12;
    const sx = span(0), sy = span(1), W = 640, H = 520, P = 34;
    const X = (v) => P + (v - (100 - sx)) / (2 * sx) * (W - 2 * P), Y = (v) => H - P - (v - (100 - sy)) / (2 * sy) * (H - 2 * P);
    const hue = (i) => `hsl(${Math.round(i * 360 / rows.length * 7 % 360)} 62% 45%)`;
    // Dots and names only; a sector's 5-week path shows when it is tapped. Names that would overlap are nudged apart.
    const pts = shown.map((x) => { const i = rows.findIndex((y) => y.symbol === x.symbol), last = x.rrg[x.rrg.length - 1]; return { x, col: hue(i), px: X(last[0]), py: Y(last[1]), ly: Y(last[1]) + 4, nm: sName(x) }; });
    const placed = [];
    [...pts].sort((a, b) => a.py - b.py).forEach((p) => {
      const w = p.nm.length * 6.6 + 8;
      for (let k = 0; k < 40; k++) {
        const hit = placed.find((q) => Math.abs(q.ly - p.ly) < 13 && p.px + 8 < q.px + 8 + q.w && q.px + 8 < p.px + 8 + w);
        if (!hit) break; p.ly = hit.ly + 13;
      }
      p.w = w; placed.push(p);
    });
    const tails = pts.map((p) => {
      const { x, col } = p, path = rrgOnly === x.symbol ? x.rrg : null;
      return `<g class="rrg-s${rrgOnly && rrgOnly !== x.symbol ? " dim" : ""}" data-rrg="${esc(x.symbol)}" style="--c:${col}">${path ? `<polyline points="${path.map((q) => `${X(q[0]).toFixed(1)},${Y(q[1]).toFixed(1)}`).join(" ")}" fill="none" stroke="${col}" stroke-width="1.8" stroke-opacity=".85"/>
        ${path.slice(0, -1).map((q) => `<circle cx="${X(q[0]).toFixed(1)}" cy="${Y(q[1]).toFixed(1)}" r="2.4" fill="${col}" fill-opacity=".6"/>`).join("")}` : ""}
        <circle cx="${p.px.toFixed(1)}" cy="${p.py.toFixed(1)}" r="6" fill="${col}" stroke="var(--surface)" stroke-width="1.5"><title>${esc(x.name)}: ${QUAD[quadOf(x.rrg[x.rrg.length - 1])][0]}</title></circle>
        ${Math.abs(p.ly - 4 - p.py) > 3 ? `<line x1="${(p.px + 5).toFixed(1)}" y1="${p.py.toFixed(1)}" x2="${(p.px + 9).toFixed(1)}" y2="${(p.ly - 4).toFixed(1)}" stroke="${col}" stroke-width=".8"/>` : ""}
        <text x="${(p.px + 10).toFixed(1)}" y="${p.ly.toFixed(1)}" fill="${col}">${esc(p.nm)}</text></g>`;
    }).join("");
    const cx = X(100), cy = Y(100);
    const svg = `<svg class="rrg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Relative rotation graph of NSE sector indices against the ${esc(j.benchmark || "market")}">
      <rect x="${cx}" y="${P}" width="${W - P - cx}" height="${cy - P}" class="q lead"/><rect x="${cx}" y="${cy}" width="${W - P - cx}" height="${H - P - cy}" class="q weak"/>
      <rect x="${P}" y="${cy}" width="${cx - P}" height="${H - P - cy}" class="q lag"/><rect x="${P}" y="${P}" width="${cx - P}" height="${cy - P}" class="q impr"/>
      <line x1="${cx}" y1="${P}" x2="${cx}" y2="${H - P}" class="ax"/><line x1="${P}" y1="${cy}" x2="${W - P}" y2="${cy}" class="ax"/>
      <text x="${W - P - 6}" y="${P + 16}" text-anchor="end" class="ql pos">Leading</text><text x="${W - P - 6}" y="${H - P - 8}" text-anchor="end" class="ql amber">Weakening</text>
      <text x="${P + 6}" y="${H - P - 8}" class="ql neg">Lagging</text><text x="${P + 6}" y="${P + 16}" class="ql impr">Improving</text>
      <text x="${W / 2}" y="${H - 8}" text-anchor="middle" class="al">Relative strength vs ${esc(j.benchmark || "market")} →</text>
      <text x="12" y="${H / 2}" transform="rotate(-90 12 ${H / 2})" text-anchor="middle" class="al">Momentum of relative strength →</text>
      ${tails}</svg>`;
    const lastPt = (x) => x.rrg[x.rrg.length - 1];
    const byRrg = (a, b) => lastPt(b)[0] - lastPt(a)[0] || lastPt(b)[1] - lastPt(a)[1];
    const groups = Object.keys(QUAD).map((q) => {
      const xs = rows.filter((x) => quadOf(x.rrg[x.rrg.length - 1]) === q).sort(byRrg);
      // Weeks in the current quadrant, counted back along the tail.
      const wk = (x) => { let n = 0; for (let i = x.rrg.length - 1; i >= 0 && quadOf(x.rrg[i]) === q; i--) n++; return n; };
      return `<div class="rrg-q"><h4><span class="pill ${QUAD[q][1]}">${QUAD[q][0]}</span> <small>${esc(QUAD[q][2])}</small></h4>
        <div class="rrg-chips">${xs.length ? xs.map((x) => { const n = wk(x); return `<button type="button" class="chip" data-rrg="${esc(x.symbol)}" aria-pressed="${rrgOnly === x.symbol}">${esc(sName(x))} <small>${n >= x.rrg.length ? n + "+ wk" : n === 1 ? "new this week" : n + " wk"}</small></button>`; }).join("") : '<span class="caption">None</span>'}</div></div>`;
    }).join("");
    const moved = rows.filter((x) => quadOf(x.rrg[x.rrg.length - 1]) !== quadOf(x.rrg[x.rrg.length - 2])).sort(byRrg);
    const kindSeg = kinds ? `<div class="sc-ctl"><div class="seg sm" role="group" aria-label="Which indices">${[["sector", "Sectors"], ["theme", "Themes"], ["all", "All"]].map(([k, l]) => `<button type="button" data-rrg-kind="${k}" aria-pressed="${rrgKind === k}">${l}</button>`).join("")}</div></div>` : "";
    const movedHtml = moved.length ? `<div class="sc-changed"><b>Moved this week</b>${moved.map((x) => { const a = QUAD[quadOf(x.rrg[x.rrg.length - 2])], b = QUAD[quadOf(x.rrg[x.rrg.length - 1])]; return `<button type="button" class="sc-mv" data-rrg="${esc(x.symbol)}">${esc(sName(x))} <span class="pill ${a[1]} soft">${a[0]}</span><span class="arr">→</span><span class="pill ${b[1]} soft">${b[0]}</span></button>`; }).join("")}</div>` : "";
    return kindSeg + `<div class="sec-help"><span>Right = stronger than the ${esc(j.benchmark || "market")} · Up = gaining strength · Sectors usually move clockwise. Tap a sector to see its 5-week path.</span><details class="how"><summary>How to read this</summary><p>Each dot is an NSE sector index. Across: its strength relative to the ${esc(j.benchmark || "market")}. Up and down: whether that relative strength is growing or shrinking. Sectors tend to travel clockwise: Improving → Leading → Weakening → Lagging. End-of-day data, updated each evening.</p></details></div>
      ${movedHtml}<div class="rrg-wrap">${svg}</div><div class="rrg-list">${groups}</div>
      ${rrgOnly ? `<p class="caption"><button type="button" class="linkbtn" data-sidx="${esc(rrgOnly)}">Open the ${esc((rows.find((x) => x.symbol === rrgOnly) || {}).name || "")} chart</button></p>` : ""}`;
  }
  async function renderRrg(box) {
    if (state.market !== "IN") { box.innerHTML = `<p class="caption" style="padding:16px">The rotation chart is available for India only.</p>`; return; }
    box.innerHTML = '<p class="caption" style="padding:16px">Loading the rotation chart…</p>';
    try { const j = await loadSecIdx(); if (state.secTab === "rrg") box.innerHTML = rrgHtml(j); }
    catch (e) { box.innerHTML = `<p class="caption" style="padding:16px">Sector index data isn't available yet.</p>`; }
  }
  function secCard(x, j) {
    const max = Math.max(5, ...PERIODS.map((k) => Math.abs(x.gap[k] ?? 0)));
    const nm = sName(x), g3 = x.gap["3M"], g1 = x.gap["1Y"];
    const say = (g, p) => g == null ? "" : `${g >= 0 ? "beat" : "trailed"} the Nifty 500 by ${nf(Math.abs(g), 2)} points over ${p}`;
    const lines = [say(g3, "3 months"), say(g1, "1 year")].filter(Boolean);
    const q = x.rrg && x.rrg.length ? QUAD[quadOf(x.rrg[x.rrg.length - 1])] : null;
    return `<div class="sec-card">
      <div class="sec-card-h">${trendPill(x.trend)}${q ? `<span class="pill ${q[1]} soft">${q[0]} this week</span>` : ""}${x.trendPrev && x.trendPrev !== x.trend ? `<span class="caption">was ${x.trendPrev} on ${esc(shortD(j.prevAsOf))}</span>` : ""}</div>
      ${lines.length ? `<p>${esc(nm)} ${lines.join(", and ")}.${q ? ` On the weekly rotation it is <b>${q[0]}</b>: ${esc(q[2].charAt(0).toLowerCase() + q[2].slice(1))}` : ""}</p>` : ""}
      <div class="sec-card-g"><div class="sec-bars"><b>Lead over the Nifty 500 (pp)</b>${PERIODS.map((k) => { const g = x.gap[k]; return `<div class="sb-row"><span>${k}</span><span class="sbar-t"><i class="${g >= 0 ? "p" : "n"}" style="${g >= 0 ? "left:50%" : "right:50%"};width:${g == null ? 0 : (Math.abs(g) / max * 50).toFixed(1)}%"></i></span><b class="${cls(g)}">${g == null ? "--" : fx(g, 2)}</b></div>`; }).join("")}</div>
      <div class="sec-val"><div><small>P/E</small><b>${x.pe == null ? "--" : nf(x.pe, 1)}</b></div><div><small>P/B</small><b>${x.pb == null ? "--" : nf(x.pb, 2)}</b></div><div><small>Div. yield</small><b>${x.dy == null ? "--" : nf(x.dy, 2) + "%"}</b></div>
      ${x.peDev != null ? `<p class="caption">P/E is <b class="${x.peDev > 20 ? "warnc" : x.peDev < -20 ? "pos" : ""}">${nf(Math.abs(x.peDev), 0)}% ${x.peDev >= 0 ? "above" : "below"}</b> its usual level (median ${nf(x.peMed, 1)} over ${x.peN} sessions since ${esc(monYr(x.peFrom))}). Compare a sector with its own history, not with other sectors.</p>` : ""}</div></div>
    </div>`;
  }
  async function openSecIdx(sym) {
    const j = await loadSecIdx(); const x = j.rows.find((r) => r.symbol === sym); if (!x) return;
    openIndex(-1, { name: x.name, symbol: x.symbol, file: x.file, value: x.price, chg: x.chg, sub: x.gap ? `${x.kind === "theme" ? "Theme" : "Sector"} index · NSE close ${shortD(x.date)}` : "Sectoral index · " + x.symbol, extra: x.gap ? secCard(x, j) : "" });
  }
  const secFlowCache = {};
  function loadSecFlows() {
    const m = state.market;
    if (!secFlowCache[m]) secFlowCache[m] = fetch(`data/${m}-sectors.json`, { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error("missing"); return r.json(); }).catch((e) => { delete secFlowCache[m]; throw e; });
    return secFlowCache[m];
  }
  const heat = (v, max) => v == null ? "" : `background:color-mix(in srgb, var(${v >= 0 ? "--pos" : "--neg"}) ${Math.round(Math.min(1, Math.abs(v) / max) * 65)}%, transparent)`;
  const shortD = (iso) => D.fmtShort(new Date(iso + "T00:00:00"));
  function renderSecTabs() {
    const el = $("#secTabs"); el.hidden = false;
    if (!["idx", "rrg", "table", "flow"].includes(state.secTab)) state.secTab = state.secTab === "cmf" ? "flow" : "idx";
    el.innerHTML = SEC_GROUPS.map(([g, tabs]) => `<div class="stab-g"><span class="stab-l">${g}</span><div class="seg" role="group" aria-label="${esc(g.replace(/<[^>]+>/g, ""))}">${tabs.map(([k, l]) => `<button data-stab="${k}" aria-pressed="${state.secTab === k}">${l}</button>`).join("")}</div></div>`).join("");
    const extra = state.secTab !== "table";
    $("#secExtra").hidden = !extra; $("#tableWrap").hidden = extra;
  }
  async function renderSecExtra() {
    const box = $("#secExtra");
    if (state.secTab === "idx") return renderSecIdx(box);
    if (state.secTab === "rrg") return renderRrg(box);
    box.innerHTML = '<p class="caption" style="padding:16px">Loading sector flows…</p>';
    let j;
    try { j = await loadSecFlows(); }
    catch (e) { box.innerHTML = `<p class="caption" style="padding:16px">Sector money-flow data isn't available yet. It is written each evening by the data pipeline.</p>`; return; }
    if (state.view !== "sectors" || state.secTab !== "flow") return;
    const secs = Object.entries(j.sectors).filter(([sec, x]) => x.n >= 3 && sec !== "Unclassified");
    const turnTxt = (t) => "₹" + nf(t, 0) + " Cr";
    const name = (sec, x) => `<td class="l sticky" style="--left:0"><button class="tk" data-sector="${esc(sec)}" title="${x.n} stocks">${esc(sec)}</button></td>`;
    const mode = ["ad", "rel", "cmf"].includes(state.flowMode) ? state.flowMode : "ad";
    const sw = `<div class="seg" role="group" aria-label="Money-flow measure">${[["ad", "Net turnover"], ["rel", "Turnover vs usual"], ["cmf", "CMF (20)"]].map(([k, l]) => `<button data-flow="${k}" aria-pressed="${mode === k}">${l}</button>`).join("")}</div>`;
    const HOW = {
      ad: ["+100 = all of the day's money went into rising stocks; −100 = all into falling ones.", "Per session: (turnover in rising stocks − turnover in falling stocks) ÷ the group's turnover. “5-day net” weights each day by its turnover, so a quiet day counts less. Rows are sorted by 5-day net."],
      rel: ["1.5x = the group traded 50% more than usual that day.", "Per session: the group's turnover ÷ its average over the 9 sessions before. “5-day” is the average of the last 5 sessions. Unusual activity often comes before a move, in either direction."],
      cmf: ["Positive = closes near the day's highs on volume (buying); negative = selling.", "Chaikin Money Flow (20), averaged across the group's stocks: today and 1 week, 2 weeks and 1 month ago. Trend compares today with 2 weeks ago."],
    };
    const help = `<div class="sec-help">${sw}<span>${HOW[mode][0]}</span><details class="how"><summary>How to read this</summary><p>${HOW[mode][1]}</p></details></div>`;
    const sq = (v, st) => `<i class="fsq" style="${st}" title="${v}"></i>`;
    if (mode !== "cmf") {
      const ad = mode === "ad", key = ad ? "adnet" : "rel", N = 10, dates = j.dates.slice(-N);
      const net = (x) => { if (ad) { const v = x.adnet.slice(-5), t = x.turn.slice(-5); const T = t.reduce((a, b) => a + (b || 0), 0) || 1; return v.reduce((a, q, i) => a + (q || 0) * (t[i] || 0), 0) / T; } const r = x.rel.slice(-5).filter((q) => q != null); return r.length ? r.reduce((a, b) => a + b, 0) / r.length : null; };
      const fmt = (v) => v == null ? "--" : ad ? (v > 0 ? "+" : "") + Math.round(v * 100) : nf(v, 2) + "x";
      const st = (v) => v == null ? "" : ad ? heat(v, 1) : heat(v - 1, 1);
      secs.sort((a, b) => (net(b[1]) ?? -9) - (net(a[1]) ?? -9));
      box.innerHTML = help + `<div class="table-wrap heat-wrap"><table class="grid heat"><thead><tr class="cols"><th class="l sticky" style="--left:0">Industry</th><th class="c">5-day ${ad ? "net" : "avg"}</th>${dates.map((d) => `<th class="c">${shortD(d)}</th>`).join("")}</tr></thead><tbody>
        ${secs.map(([sec, x]) => { const n5 = net(x); return `<tr>${name(sec, x)}<td class="c hc b5" style="${st(n5)}">${fmt(n5)}</td>${x[key].slice(-N).map((v, i) => `<td class="c hc" style="${st(v)}" title="${esc(sec)} · ${shortD(dates[i])} · turnover ${turnTxt(x.turn.slice(-N)[i])}">${fmt(v)}</td>`).join("")}</tr>`; }).join("")}</tbody></table></div>
        <div class="fcards">${secs.map(([sec, x]) => { const n5 = net(x); return `<button type="button" class="fcard" data-sector="${esc(sec)}"><b>${esc(sec)}</b><span class="v ${ad ? cls(n5) : n5 > 1 ? "pos" : ""}">${fmt(n5)}</span><span class="q">${x[key].slice(-5).map((v) => sq(fmt(v), st(v))).join("")}<small>last 5 days</small></span></button>`; }).join("")}</div>`;
    } else {
      secs.sort((a, b) => (b[1].cmf[0] ?? -9) - (a[1].cmf[0] ?? -9));
      const trendCls = { Rising: "pos", Falling: "neg", Flat: "flat" };
      box.innerHTML = help + `<div class="table-wrap heat-wrap"><table class="grid heat"><thead><tr class="cols"><th class="l sticky" style="--left:0">Industry</th><th class="c">Today</th><th class="c">1W ago</th><th class="c">2W ago</th><th class="c">1M ago</th><th class="c">Trend</th></tr></thead><tbody>
        ${secs.map(([sec, x]) => `<tr>${name(sec, x)}${x.cmf.map((v) => `<td class="c hc" style="${heat(v, 0.25)}">${v == null ? "--" : nf(v, 2)}</td>`).join("")}<td class="c"><span class="pill ${trendCls[x.cmfTrend] || "flat"}">${esc(x.cmfTrend || "--")}</span></td></tr>`).join("")}</tbody></table></div>
        <div class="fcards">${secs.map(([sec, x]) => `<button type="button" class="fcard" data-sector="${esc(sec)}"><b>${esc(sec)}</b><span class="v ${cls(x.cmf[0])}">${x.cmf[0] == null ? "--" : nf(x.cmf[0], 2)} <span class="pill ${trendCls[x.cmfTrend] || "flat"}">${esc(x.cmfTrend || "--")}</span></span><span class="q"><small>1W ${x.cmf[1] == null ? "--" : nf(x.cmf[1], 2)} · 2W ${x.cmf[2] == null ? "--" : nf(x.cmf[2], 2)} · 1M ${x.cmf[3] == null ? "--" : nf(x.cmf[3], 2)}</small></span></button>`).join("")}</div>`;
    }
  }
  function secMeta(n) {
    $("#metaLeft").innerHTML = `${n != null ? `<b>${n}</b> industries · ` : ""}close of ${esc(D.fmtShort(data.session))}${data.provisional ? ' <span class="demo-flag sm" title="Built from hourly data until the official daily bar is published">provisional</span>' : ""}`;
    $("#metaRight").textContent = state.secTab === "table" || state.secTab === "flow" ? "Tap an industry to screen its stocks" : "Tap a sector for its chart";
    $("#showing").textContent = ""; $("#moreBtn").hidden = true; $("#activeFilters").innerHTML = "";
  }
  function renderSectors() {
    renderSecTabs();
    if (state.secTab !== "table") { secMeta(null); renderSecExtra(); return; }
    const rows = sectorAgg();
    rows.sort((a, b) => { const x = a[sectorSort.key], y = b[sectorSort.key]; return (typeof x === "string" ? x.localeCompare(y) : x - y) * sectorSort.dir; });
    const bar = (v, c) => `<span style="display:inline-flex;align-items:center;gap:6px"><span style="width:60px;height:6px;border-radius:3px;background:var(--neutral-bg);overflow:hidden"><span style="display:block;height:100%;width:${Math.max(0, Math.min(100, v))}%;background:${c}"></span></span>${nf(v, 0)}%</span>`;
    const dl = (v) => `<span class="${cls(v)}">${v > 0.05 ? "▲" : v < -0.05 ? "▼" : ""}${nf(Math.abs(v), 1)}</span>`;
    const lead = (s) => s.leaders.map((t) => `<button class="chip" data-open="${esc(t)}" style="height:22px">${esc(t)}</button>`).join(" ");
    $("#grid").innerHTML = `<thead><tr class="cols">${SECTOR_COLS.map((c) => `<th class="sortable ${c.cls || ""} ${sectorSort.key === c.k ? "sorted" : ""}" data-ssort="${c.k}" ${c.help ? `title="${esc(c.help)}"` : ""}><span class="arrow">${sectorSort.key === c.k ? (sectorSort.dir > 0 ? "↑" : "↓") : "⇅"}</span>${c.label}</th>`).join("")}</tr></thead><tbody>${rows.map((s) => `<tr>
      <td class="c num-idx">${s.rank}</td><td class="l"><button class="tk" data-sector="${esc(s.sector)}">${esc(s.sector)}</button></td><td>${s.n}</td>
      <td>${pill(+s.chg.toFixed(2))}</td><td><span class="pill ${rankCls(s.rs)}">${nf(s.rs, 0)}</span></td><td>${dl(s.rsChg)}</td><td>${bar(s.e20, "var(--pos)")}</td><td>${bar(s.e200, "var(--brand)")}</td>
      <td class="c"><span class="pos">${s.adv}</span> / <span class="neg">${s.dec}</span></td><td>${s.bo}</td>
      <td class="l">${lead(s)}</td></tr>`).join("")}</tbody>`;
    $("#scards").innerHTML = rows.map((s) => `<div class="icard"><button type="button" class="ih" data-sector="${esc(s.sector)}"><span class="r">${s.rank}</span><b>${esc(s.sector)}</b><span class="pill ${rankCls(s.rs)}">RS ${nf(s.rs, 0)}</span>${dl(s.rsChg)}</button>
      <span class="im">${s.n} stocks · ${nf(s.e200, 0)}% above 200 EMA · ${s.bo} breakout${s.bo === 1 ? "" : "s"}</span><span class="il">Leaders: ${lead(s)}</span></div>`).join("");
    document.body.classList.toggle("cards-on", matchMedia("(max-width: 760px)").matches);
    secMeta(rows.length);
  }

  function renderActiveFilters() {
    const labels = { priceMin: "Price ≥", priceMax: "Price ≤", chgMin: "Chg ≥", chgMax: "Chg ≤", rsiMin: "RSI ≥", rsiMax: "RSI ≤", volMin: "Vol spike ≥", from52Min: "From 52W high ≥", from20Max: "From 20 EMA ≤", stageMin: "Stage 2 ≥", rsMin: "RS ≥", turnMin: "Turnover ≥", above50: "Above 50 EMA", above200: "Above 200 EMA", crossRecent: "EMA cross ≤ 5 bars", nearEarn: "Earnings ≤ 14 days",
      mcapMin: "M.Cap ≥", mcapMax: "M.Cap ≤", seg: "", rsiXMax: "RSI>MA within", rsT30: "RS T-30 ≥", rsT15: "RS T-15 ≥", rsT5: "RS T-5 ≥", pats: "Candles:", avoidEarn7: "No earnings in 7 days", mfMin: "Fund schemes ≥", mfStakeMin: "Fund stake ≥", wAbove: "Above weekly EMAs", wRsiMA: "Weekly RSI > MA", above50: "Above 50 EMA", above200: "Above 200 EMA", crossRecent: "Recent EMA cross", nearEarn: "Earnings in 14 days", onlyNotes: "Only stocks with notes" };
    const shown = (k, v) => k === "seg" ? SEGS[v] : k === "pats" ? v.split(",").map((p) => PATS[p] || p).join(" / ") : v;
    const chips = Object.entries(state.filters).filter(([, v]) => v !== "" && v !== false).map(([k, v]) => `<button class="chip" data-clear="${k}">${labels[k]}${v === true ? "" : " " + esc(shown(k, v))} ✕</button>`);
    if (state.sector.length) chips.unshift(`<button class="chip" data-clear="__sec">${esc(state.sector.length === 1 ? state.sector[0] : state.sector.length + " sectors")} ✕</button>`);
    if (state.list >= 0) chips.unshift(`<button class="chip" data-clear="__list">${esc(lists[state.list].name)} ✕</button>`);
    if (state.q) chips.unshift(`<button class="chip" data-clear="__q">“${esc(state.q)}” ✕</button>`);
    if (chips.length > 1) chips.push(`<button class="chip" data-clear="__all">Clear all</button>`);
    $("#activeFilters").innerHTML = chips.join("");
  }

  // ---------- panels ----------
  function renderFiltersPanel() {
    const f = state.filters, unit = state.market === "US" ? "$M" : "₹ Cr";
    const num = (k, ph) => `<input type="number" step="any" data-f="${k}" value="${esc(f[k])}" placeholder="${ph}" />`;
    $("#panel-filters").innerHTML = `<h4>Custom filters <span class="caption">— applied live, combined with scans above</span></h4>
      <div class="grid-form">
        <label class="field">Price<div class="pair">${num("priceMin", "min")}${num("priceMax", "max")}</div></label>
        <label class="field">Change % (${chgLabel()})<div class="pair">${num("chgMin", "min")}${num("chgMax", "max")}</div></label>
        <label class="field">RSI (14)<div class="pair">${num("rsiMin", "min")}${num("rsiMax", "max")}</div></label>
        <label class="field">Volume spike ≥ (x)${num("volMin", "e.g. 2")}</label>
        <label class="field">Within % of 52W high${num("from52Min", "e.g. -10")}</label>
        <label class="field">Max % above ${settings.emaP} EMA${num("from20Max", "e.g. 8")}</label>
        <label class="field">Stage 2 score ≥${num("stageMin", "0–7")}</label>
        <label class="field">RS rank ≥${num("rsMin", "1–99")}</label>
        <label class="field">Turnover ≥ (${unit})${num("turnMin", "e.g. 10")}</label>
        <label class="field">Market cap (${state.market === "US" ? "$ B" : "₹ Cr"})<div class="pair">${num("mcapMin", "min")}${num("mcapMax", "max")}</div></label>
        ${state.market === "IN" ? `<label class="field">Segment<select data-fs="seg">${Object.entries(SEGS).map(([v, l]) => `<option value="${v}" ${f.seg === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>` : ""}
        ${state.market === "IN" && mfData ? `<label class="field">Held by at least (fund schemes)${num("mfMin", "e.g. 5")}</label><label class="field">Fund stake ≥ (% of company)${num("mfStakeMin", "e.g. 2")}</label>` : ""}
        <label class="field">RSI crossed above its MA within (bars)${num("rsiXMax", "e.g. 3")}</label>
        <label class="field">RS rank ≥ at T-30 / T-15 / T-5<div class="pair three">${num("rsT30", "T-30")}${num("rsT15", "T-15")}${num("rsT5", "T-5")}</div></label>
      </div>
      <div class="field-lbl">Candlestick pattern on the latest bar <span class="caption">(any of the selected)</span></div>
      <div class="pat-chips">${Object.entries(PATS).map(([k, l]) => `<button class="chip ${BEARISH.includes(k) ? "bear" : ""}" data-pat="${k}" aria-pressed="${(f.pats || "").split(",").includes(k)}">${l}</button>`).join("")}</div>
      <div class="grid-form" style="margin-top:12px">
        ${[["above50", "Above 50 EMA"], ["above200", "Above 200 EMA"], ...(state.tf === "daily" ? [["wAbove", "Weekly: above 10/20/50-week EMAs"], ["wRsiMA", "Weekly: RSI above its average"]] : []), ["crossRecent", `${settings.crossP.replace("x", "×")} EMA cross in last 5 bars`], ["nearEarn", "Earnings in next 14 days"], ["avoidEarn7", "Avoid earnings in next 7 days"], ["onlyNotes", "Only stocks with my notes"]].map(([k, l]) => `<label class="check"><input type="checkbox" data-f="${k}" ${f[k] ? "checked" : ""}/> ${l}</label>`).join("")}
      </div>
      <div class="panel-actions"><button class="btn" data-act="reset-filters">Reset filters</button><button class="btn primary" data-act="save-template">Save as template…</button></div>`;
  }
  function renderColumnsPanel() {
    const sel = (k, opts) => `<select data-set="${k}">${opts.map(([v, l]) => `<option value="${v}" ${String(settings[k]) === String(v) ? "selected" : ""}>${l}</option>`).join("")}</select>`;
    const ord = groupOrder().filter((g) => !AUTO_GROUPS.includes(g));
    $("#panel-columns").innerHTML = `<h4>Column groups <span class="caption">— tick to show; use the arrows or drag to change the order</span></h4><ol class="col-order">${ord.map((g, i) => `<li draggable="true" data-grp="${g}"><span class="grip" aria-hidden="true">⠿</span><label class="check"><input type="checkbox" data-group="${g}" ${state.hidden.includes(g) ? "" : "checked"}/> ${val(GROUPS[g])}</label><span class="mv"><button class="btn icon ghost" data-mv="${g}" data-dir="-1" aria-label="Move ${esc(val(GROUPS[g]))} left" ${i ? "" : "disabled"}>↑</button><button class="btn icon ghost" data-mv="${g}" data-dir="1" aria-label="Move ${esc(val(GROUPS[g]))} right" ${i < ord.length - 1 ? "" : "disabled"}>↓</button></span></li>`).join("")}</ol>
      <h4 style="margin-top:16px">Display settings <span class="caption">— change what some columns and filters measure</span></h4>
      <div class="grid-form">
        <label class="field">Change period${sel("chgP", [["", `Per bar (${state.tf === "weekly" ? "1 week" : "1 day"})`], ["1", "1 day"], ["5", "1 week"], ["22", "1 month"]])}</label>
        <label class="field">“% from” EMA${sel("emaP", [10, 20, 50, 200].map((p) => [p, p + " EMA"]))}</label>
        <label class="field">EMA cross pair${sel("crossP", CROSS_PAIRS.map((p) => [p, p.replace("x", " × ")]))}</label>
        <label class="field">Volume spike window${sel("volW", VOL_WINDOWS.map((w) => [w, `${w} bars`]))}</label>
        <label class="field">Gain since date<span class="pair"><input type="date" data-set="since" value="${esc(settings.since)}" max="${isoDay(data.session)}"/>${settings.since ? `<button class="btn ghost" data-act="clear-since" title="Remove the date columns">✕</button>` : ""}</span></label>
      </div>
      <p class="caption">“Gain since date” adds Hist. price and Gain% columns, using daily closes from the last year.</p>
      <div class="panel-actions"><button class="btn" data-act="reset-settings">Reset display settings</button><button class="btn" data-act="reset-order">Default column order</button></div>`;
  }
  function renderSavedPanel() {
    $("#panel-saved").innerHTML = `<h4>Saved filter templates</h4>${templates.length ? `<div class="list-rows">${templates.map((t, i) => `<div class="row"><button class="btn" data-load-tpl="${i}">${esc(t.name)}</button><span class="caption">${t.presets.length} scans · ${Object.values(t.filters).filter((v) => v !== "" && v !== false).length} filters${normCap(t.cap).length ? " · " + capLabel(normCap(t.cap)) : ""}${[].concat(t.sector || []).length ? " · " + esc([].concat(t.sector).join(", ")) : ""}</span><button class="btn ghost" data-del-tpl="${i}" aria-label="Delete ${esc(t.name)}">✕</button></div>`).join("")}</div>` : `<p class="empty">No templates yet. Set up scans and filters, then use “Save as template” in the Filters panel or below.</p>`}
      <div class="panel-actions"><button class="btn primary" data-act="save-template">Save current screen…</button></div>`;
  }
  function renderListsPanel() {
    $("#panel-lists").innerHTML = `<h4>Watchlists <span class="caption">— tap the coloured dots in the Watch column to add stocks. “Show” adds Added and Since-added columns.</span></h4><div class="list-rows">${lists.map((l, i) => `<div class="row wl-row"><span class="wl"><button style="--wc:${WL_COLORS[i]}" aria-pressed="true" tabindex="-1"></button></span><input data-rename="${i}" value="${esc(l.name)}" aria-label="Rename watchlist ${i + 1}"/><button class="btn ${state.list === i ? "active" : ""}" data-show-list="${i}">Show (${l.items.length})</button><span class="wl-acts"><button class="btn ghost" data-copy-list="${i}" title="Copy tickers">Copy</button><button class="btn ghost" data-share-list="${i}" title="Copy a link anyone can open">Share</button><button class="btn ghost" data-xls-list="${i}" title="Download as Excel">Excel</button><label class="btn ghost" title="Add tickers from a CSV or Excel file">Import<input type="file" data-import-list="${i}" accept=".csv,.txt,.xlsx,.xls" hidden/></label><button class="btn ghost" data-clear-list="${i}">Clear</button></span></div>`).join("")}</div>
      <div class="panel-actions"><button class="btn primary" data-act="health-check">Holdings health check…</button><button class="btn" id="dataBtn" title="Back up or restore your watchlists, notes and saved filters">Back up or restore my data…</button></div>`;
  }
  function togglePanel(name) {
    $$(".panel").forEach((p) => { if (p.id !== "panel-" + name) p.hidden = true; });
    const p = $("#panel-" + name); p.hidden = !p.hidden;
    $$("[data-panel]").forEach((b) => b.classList.toggle("active", b.dataset.panel === name && !p.hidden));
    if (!p.hidden) ({ filters: renderFiltersPanel, columns: renderColumnsPanel, saved: renderSavedPanel, lists: renderListsPanel })[name]();
  }

  // ---------- render all ----------
  function render() {
    document.body.classList.toggle("sec-mode", state.view === "sectors");
    if (state.view === "sectors") { state.market = "IN"; document.body.classList.remove("cards-on"); }
    const nF = Object.values(state.filters).filter((v) => v !== "" && v !== false).length;
    $("#fBadge").hidden = !nF; $("#fBadge").textContent = nF;
    $("#liqTg").setAttribute("aria-pressed", String(state.liquid)); $("#liqTg").hidden = state.market !== "IN";
    $$("[data-market]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.market === state.market));
    $$("[data-tf]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.tf === state.tf));
    $$("[data-view]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.view === state.view));
    renderSecSummary(); renderCap();
    renderPresets();
    if (state.view === "sectors") renderSectors(); else renderStocks();
    writeHash();
  }

  async function reload() {
    $("#metaLeft").textContent = "Loading…";
    data = await D.load(state.market, state.tf);
    if (state.tf === "daily" && !data._wJoined) {
      try { const w = await D.load(state.market, "weekly"); const by = new Map(w.rows.map((x) => [x.ticker, x]));
        data.rows.forEach((r) => { const x = by.get(r.ticker); if (x) r.w = { rsi: x.rsi, rsiAboveMA: x.rsiAboveMA, emas: x.emas, stage2: x.stage2 }; }); } catch (e) { /* weekly file missing: weekly columns show -- */ }
      data._wJoined = true;
    }
    if (settings.since) await ensureCloses();
    if (state.market === "IN") { await ensureMF(); if (mfData && data && !data._mfJoined) await ensureMF(); }
    renderIndices(); renderBreadth(); renderSectorsSelect(); render();
    const kd = $("#kDate"); if (kd) { kd.hidden = false; kd.textContent = "Close of " + data.session.toLocaleDateString("en-IN", { day: "numeric", month: "short" }) + (data.provisional ? " · provisional" : ""); }
  }

  // ---------- mutual fund holdings (data/IN-mf*.json, monthly) ----------
  let mfData = null, mfDetail = null, mfFunds = null;
  const monthName = (m) => m ? new Date(m + "-15T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" }) : "";
  async function ensureMF() {
    if (state.market !== "IN") return null;
    if (mfData === null) mfData = fetch("data/IN-mf.json", { cache: "no-cache" }).then((r) => r.ok ? r.json() : false).catch(() => false);
    mfData = await mfData;
    if (mfData && data && !data._mfJoined) {
      data.rows.forEach((r) => { const v = mfData.rows[r.ticker]; if (v) r.mf = { schemes: v[0], qty: v[1], stake: v[2], chg: v[3], new: v[4], exit: v[5], add: v[6], trim: v[7] }; });
      data._mfJoined = true;
    }
    return mfData || null;
  }
  const mfJson = (f) => fetch(f, { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error("missing"); return r.json(); });
  const mfSource = () => mfData ? `From the ${monthName(mfData.month)} month-end portfolios of ${mfData.amcs.length} fund houses (${mfData.amcs.map((a) => a.name).join(", ")}), compared with ${monthName(mfData.prev)}. Actively managed equity and hybrid schemes only; index funds, ETFs and arbitrage funds are left out. Other fund houses are not included yet.` : "";
  const qtyFmt = (q) => q >= 1e7 ? nf(q / 1e7, 2) + " Cr" : q >= 1e5 ? nf(q / 1e5, 2) + " L" : Number(q).toLocaleString("en-IN");
  async function mfSectionHtml(r) {
    if (!mfData || state.market !== "IN") return "";
    if (!r.mf) return `<section class="mf-sec"><h4>Mutual funds</h4><p class="caption">None of the ${mfData.schemes} tracked fund schemes held ${esc(r.ticker)} at the end of ${monthName(mfData.month)}.</p></section>`;
    try { mfDetail = mfDetail || await mfJson("data/IN-mf-detail.json"); } catch (e) { return ""; }
    const d = mfDetail.rows[r.ticker] || [], S = mfDetail.schemes, m = r.mf;
    const val = (q) => r.price ? "₹" + nf(q * r.price / 1e7, 1) + " Cr" : "";
    const ch = ([, q, , pq]) => pq == null ? '<span class="caption">--</span>' : pq === -1 ? '<span class="pill pos">New</span>' : q === 0 ? '<span class="pill neg">Sold out</span>' : pq > 0 ? `<span class="${cls(q - pq)}">${sgn((q / pq - 1) * 100)}</span>` : "--";
    const lead = m.chg == null ? "" : m.chg >= 3 ? `Funds <b class="pos">added</b> to it in ${monthName(mfData.month)}: shares held ${sgn(m.chg)}.` : m.chg <= -3 ? `Funds <b class="neg">reduced</b> it in ${monthName(mfData.month)}: shares held ${sgn(m.chg)}.` : `Fund holdings were steady in ${monthName(mfData.month)} (${sgn(m.chg)}).`;
    return `<section class="mf-sec"><h4>Mutual funds <span class="caption">· ${monthName(mfData.month)}</span></h4>
      <div class="mf-kpis"><div><b>${m.schemes}</b><span>schemes hold it</span></div><div><b>${m.stake != null ? nf(m.stake, 2) + "%" : "--"}</b><span>of the company</span></div><div><b class="pos">▲${m.new + m.add}</b><span>bought or added</span></div><div><b class="neg">▼${m.exit + m.trim}</b><span>trimmed or sold</span></div></div>
      <p>${lead} ${m.new ? `${m.new} scheme${m.new > 1 ? "s" : ""} bought it for the first time.` : ""} ${m.exit ? `${m.exit} sold out.` : ""}</p>
      <div class="table-wrap"><table class="grid mf-t"><thead><tr class="cols"><th class="l">Scheme</th><th class="l">Fund house</th><th>Shares</th><th>Value</th><th>% of scheme</th><th>1M change</th></tr></thead><tbody>
      ${d.map((x) => `<tr><td class="l">${esc(S[x[0]][0])}</td><td class="l">${esc(S[x[0]][1])}</td><td>${x[1] ? qtyFmt(x[1]) : "--"}</td><td>${x[1] ? val(x[1]) : "--"}</td><td>${x[1] ? nf(x[2], 2) + "%" : "--"}</td><td>${ch(x)}</td></tr>`).join("")}
      </tbody></table></div><p class="caption">${esc(mfSource())} Value uses today's price. <a href="funds.html?stock=${encodeURIComponent(r.ticker)}">See what each fund house did on Fund Flows →</a></p></section>`;
  }
  // ---------- column group order ----------
  function moveGroup(g, dir, to) {
    const ord = groupOrder(); const i = ord.indexOf(g); if (i < 0) return;
    ord.splice(i, 1); ord.splice(to != null ? to : Math.max(0, Math.min(ord.length, i + dir)), 0, g);
    state.order = ord; store.set("groupOrder2", ord); renderColumnsPanel(); render();
    $(`[data-grp="${g}"] [data-mv]`)?.focus();
  }
  let dragGrp = null;
  document.addEventListener("dragstart", (e) => { const li = e.target.closest && e.target.closest("[data-grp]"); if (li) { dragGrp = li.dataset.grp; e.dataTransfer.effectAllowed = "move"; } });
  document.addEventListener("dragover", (e) => { if (dragGrp && e.target.closest && e.target.closest("[data-grp]")) e.preventDefault(); });
  document.addEventListener("drop", (e) => { const li = e.target.closest && e.target.closest("[data-grp]"); if (!dragGrp || !li) return; e.preventDefault(); const to = groupOrder().indexOf(li.dataset.grp); const g = dragGrp; dragGrp = null; if (g !== li.dataset.grp) moveGroup(g, 0, to); });
  document.addEventListener("dragend", () => { dragGrp = null; });

  // ---------- chart grid: every stock on screen as a small chart ----------
  const GRID_N = 12;
  async function openGrid(page) {
    const rows = filtered(), pages = Math.max(1, Math.ceil(rows.length / GRID_N));
    page = Math.max(0, Math.min(page, pages - 1));
    openModal(modalHead("Chart grid", `${rows.length} stocks on screen · last 6 months of daily closes · tap a chart for the full view`) + `<div class="cgrid" id="cgrid"><p class="caption">Loading charts…</p></div>`, "xl");
    const cd = await ensureCloses();
    const n = 125, dates = cd.dates || [];
    const spark = (arr) => {
      const v = (arr || []).slice(-n).filter((x) => x != null); if (v.length < 5) return '<p class="caption">No chart data</p>';
      const lo = Math.min(...v), hi = Math.max(...v), W = 300, H = 110, sx = W / (v.length - 1), sy = (x) => H - 6 - ((x - lo) / (hi - lo || 1)) * (H - 12);
      const pts = v.map((x, i) => `${(i * sx).toFixed(1)},${sy(x).toFixed(1)}`).join(" ");
      const up = v[v.length - 1] >= v[0];
      return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Price line, ${up ? "up" : "down"} ${sgn((v[v.length - 1] / v[0] - 1) * 100)} over the period"><polyline fill="none" stroke="var(${up ? "--pos" : "--neg"})" stroke-width="2" vector-effect="non-scaling-stroke" points="${pts}"/></svg>`;
    };
    const slice = rows.slice(page * GRID_N, page * GRID_N + GRID_N);
    const box = $("#cgrid"); if (!box) return;
    box.innerHTML = slice.length ? slice.map((r) => { const a = cd.c ? cd.c[r.ticker] : null; const v = (a || []).slice(-n).filter((x) => x != null); const ch = v.length > 1 ? (v[v.length - 1] / v[0] - 1) * 100 : null;
      return `<button class="cg" data-open="${esc(r.ticker)}"><span class="h"><b>${esc(r.ticker)}</b><span>${cur()}${nf(r.price, 1)} ${pill(r.chg)}</span></span>${spark(a)}<span class="f"><span>${esc(r.sector)}</span><span>6M ${sgn(ch)} · RS ${r.rs ?? "--"}</span></span></button>`; }).join("")
      : '<p class="caption">No stocks match these filters.</p>';
    box.insertAdjacentHTML("afterend", pages > 1 ? `<div class="cg-pager"><button class="btn" data-grid-page="${page - 1}" ${page ? "" : "disabled"}>← Previous</button><span>Page ${page + 1} of ${pages}${dates.length ? " · to " + esc(D.fmtShort(new Date(dates[dates.length - 1] + "T00:00:00"))) : ""}</span><button class="btn" data-grid-page="${page + 1}" ${page < pages - 1 ? "" : "disabled"}>Next →</button></div>` : "");
  }

  // ---------- URL hash (share) ----------
  function writeHash() {
    const s = { m: state.market, t: state.tf, v: state.view, c: state.cap, s: state.sector, p: state.presets, f: Object.fromEntries(Object.entries(state.filters).filter(([, v]) => v !== "" && v !== false)), o: state.sort };
    const x = Object.fromEntries(Object.entries(settings).filter(([k, v]) => String(v) !== String(SETTINGS_DEF[k])));
    if (Object.keys(x).length) s.x = x;
    // Keep the address clean on the default screen; only encode settings worth sharing.
    const isDefault = s.m === "IN" && s.t === "daily" && s.v === "stocks" && !s.c.length && !s.s.length && !s.p.length && !s.x
      && !Object.keys(s.f).length && s.o.key === "chg" && s.o.dir === -1;
    history.replaceState(null, "", isDefault ? location.pathname : "#" + encodeURIComponent(JSON.stringify(s)));
  }
  function readHash() {
    if (!location.hash) return;
    try {
      const s = JSON.parse(decodeURIComponent(location.hash.slice(1)));
      if (s.m) state.market = s.m === "US" ? "US" : "IN";
      if (s.t) state.tf = s.t === "weekly" ? "weekly" : "daily";
      if (s.v) state.view = s.v === "sectors" ? "sectors" : "stocks";
      state.cap = normCap(s.c); state.sector = [].concat(s.s || []).filter(Boolean);
      if (s.x && typeof s.x === "object") settings = { ...SETTINGS_DEF, ...s.x };
      state.presets = Array.isArray(s.p) ? s.p : [];
      state.filters = { ...DEFAULT_FILTERS, ...(s.f || {}) };
      if (s.o && COLS.some((c) => c.k === s.o.key)) state.sort = s.o;
    } catch (e) { /* ignore malformed links */ }
  }

  // ---------- modal helpers ----------
  function openModal(html, small) {
    const box = $("#modalBox"); box.className = "modal" + (small === "xl" ? " xl" : small ? " sm" : ""); box.innerHTML = html;
    $("#modal").hidden = false;
    setTimeout(() => (box.querySelector("[autofocus]") || box.querySelector("button, input, textarea"))?.focus(), 0);
  }
  function closeModal() { destroyChart(); $("#modal").hidden = true; endTour(); if (/[?&]stock=/.test(location.search)) try { history.replaceState(null, "", location.pathname + location.hash); } catch (e) { /* ignore */ } }
  const modalHead = (title, sub) => `<div class="modal-head"><div><h3 id="modalTitle">${title}</h3>${sub ? `<p>${sub}</p>` : ""}</div><button class="btn icon ghost" data-close aria-label="Close">✕</button></div>`;
  function toast(msg) { const t = document.createElement("div"); t.className = "toast"; t.textContent = msg; document.body.appendChild(t); setTimeout(() => t.remove(), 1800); }
  async function copy(text, msg) { try { await navigator.clipboard.writeText(text); toast(msg); } catch (e) { prompt("Copy:", text); } }

  // ---------- charts ----------
  function lineChart(series, opts = {}) {
    const W = 760, H = 300, P = { l: 8, r: 54, t: 10, b: 22 };
    const all = series.flatMap((s) => s.data.filter((v) => v != null));
    let min = Math.min(...all), max = Math.max(...all);
    if (opts.min != null) min = Math.min(min, opts.min); if (opts.max != null) max = Math.max(max, opts.max);
    const pad = (max - min) * 0.06 || 1; min -= pad; max += pad;
    const n = series[0].data.length;
    const x = (i) => P.l + (i / (n - 1)) * (W - P.l - P.r), y = (v) => P.t + (1 - (v - min) / (max - min)) * (H - P.t - P.b);
    const ticks = 5, grid = Array.from({ length: ticks }, (_, i) => min + ((max - min) * i) / (ticks - 1));
    const lines = series.map((s) => `<polyline fill="none" stroke="${s.color}" stroke-width="${s.w || 1.5}" ${s.dash ? 'stroke-dasharray="4 3"' : ""} points="${s.data.map((v, i) => v == null ? "" : `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}"/>`).join("");
    const area = opts.area ? `<path d="M${x(0)},${y(series[0].data[0])} ${series[0].data.map((v, i) => `L${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ")} L${x(n - 1)},${H - P.b} L${x(0)},${H - P.b}Z" fill="${series[0].color}" opacity=".08"/>` : "";
    const ref = (opts.refs || []).map((v) => `<line x1="${P.l}" x2="${W - P.r}" y1="${y(v)}" y2="${y(v)}" stroke="var(--border-strong)" stroke-dasharray="3 3"/>`).join("");
    return `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${esc(opts.label || "chart")}">
      ${grid.map((g) => `<line x1="${P.l}" x2="${W - P.r}" y1="${y(g)}" y2="${y(g)}" stroke="var(--border)"/><text x="${W - P.r + 6}" y="${y(g) + 3}">${nf(g, g > 100 ? 0 : 1)}</text>`).join("")}
      ${ref}${area}${lines}
      <text x="${P.l}" y="${H - 6}">${esc(opts.startLabel || "")}</text><text x="${W - P.r}" y="${H - 6}" text-anchor="end">${esc(opts.endLabel || "")}</text></svg>`;
  }
  // ---------- stock chart popup ----------
  let chartSettings = { type: "candles", range: "6M", ema20: true, ema50: true, ema200: true, volume: true, rsi: true, pivots: false, darvas: false, ob: false, ...store.get("chart", {}) };
  let indexRow = null;
  const currentRow = () => { const t = $("#modalBox").dataset.ticker; return data.rows.find((x) => x.ticker === t) || (indexRow && indexRow.ticker === t ? indexRow : null); };
  const DRAW_TOOLS = [["trend", "╱", "Trend line (drag)"], ["hline", "―", "Horizontal line (click)"], ["rect", "▭", "Rectangle (drag)"], ["text", "T", "Text label (click)"], ["erase", "⌫", "Eraser: click a drawing to delete it"]];
  const drawBar = () => `<div class="draw-bar" role="toolbar" aria-label="Drawing tools"><span class="caption">Draw</span>${DRAW_TOOLS.map(([k, i, l]) => `<button class="chip" data-draw="${k}" aria-pressed="false" title="${l}" aria-label="${l}">${i}</button>`).join("")}<button class="chip" data-draw="undo" title="Undo the last drawing change">↶ Undo</button><button class="chip" data-draw="clear" title="Remove all drawings on this chart">Clear</button><span style="flex:1"></span><button class="chip" data-act="copy-chart" title="Copy the chart (with your drawings) as an image">⧉ Copy image</button></div>`;
  let chartHandle = null, chartList = [], chartTf = "daily";
  function destroyChart() { if (chartHandle) { chartHandle.destroy(); chartHandle = null; } }
  function chartToolbar() {
    const seg = (key, opts) => `<div class="seg" role="group">${opts.map(([v, l]) => `<button data-cset="${key}" data-cval="${v}" aria-pressed="${(key === "tf" ? chartTf : chartSettings[key]) === v}">${l}</button>`).join("")}</div>`;
    const tog = (key, label, color) => `<button class="chip" data-ctog="${key}" aria-pressed="${!!chartSettings[key]}">${color ? `<i style="display:inline-block;width:10px;height:3px;border-radius:2px;background:${color}"></i>` : ""}${label}</button>`;
    return `<div class="chart-tools">${seg("type", [["candles", "Candles"], ["line", "Line"]])}${seg("tf", [["daily", "Daily"], ["weekly", "Weekly"]])}${seg("range", [["3M", "3M"], ["6M", "6M"], ["1Y", "1Y"], ["ALL", "All"]])}
      <span class="chart-toggles">${tog("ema20", "EMA 20", "#2f9e6b")}${tog("ema50", "EMA 50", "#2563d9")}${tog("ema200", "EMA 200", "#e0912f")}${tog("volume", "Volume")}${tog("rsi", "RSI")}${tog("pivots", "Pivots", "#8b5cf6")}${tog("darvas", "Darvas", "#0ea5a4")}${tog("ob", "Order blocks", "#8a8f98")}</span></div>`;
  }
  async function drawChart(r) {
    destroyChart();
    const box = $("#stockChart"); if (!box) return;
    box.innerHTML = '<div class="chart-loading">Loading chart…</div>';
    try {
      const h = await window.Kestrel.chart.render(box, { market: state.market, row: r, tf: chartTf, sessionDate: data.session, settings: chartSettings, legendEl: $("#chartLegend"),
        drawKey: `${state.market}:${r.ticker}:${chartTf}`, onTool: (tool) => $$("[data-draw]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.draw === tool)) });
      if ($("#stockChart") !== box) { h.destroy(); return; } // popup changed while loading
      const ld = box.querySelector(".chart-loading"); if (ld) ld.parentNode.removeChild(ld);
      chartHandle = h;
    } catch (e) {
      box.innerHTML = `<div class="chart-loading">Couldn't load the interactive chart (${esc(e.message)}). Check your internet connection.</div>`;
    }
  }
  function openStock(t, list) {
    const r = data.rows.find((x) => x.ticker === t); if (!r) return;
    const wasOpen = !$("#modal").hidden && !!$("#stockChart");
    if (list) chartList = list;
    else if (!wasOpen || !chartList.includes(t)) chartList = state.view === "stocks" ? filtered().map((x) => x.ticker) : [t];
    if (!chartList.includes(t)) chartList = [t];
    if (!wasOpen) chartTf = state.tf;
    const i = chartList.indexOf(t), prev = chartList[i - 1], next = chartList[i + 1];
    const tvSym = state.market === "US" ? r.ticker : "NSE:" + r.ticker.replace("&", "_").replace("-", "_");
    destroyChart();
    openModal(`<div class="modal-head"><div><h3 id="modalTitle">${esc(r.ticker)} <span class="cap ${r.cap}" style="vertical-align:2px">${r.cap === "MI" ? "Mic" : r.cap}</span> <span style="font-weight:800;margin-left:8px">${cur()}${nf(r.price, 2)}</span> ${pill(r.chg)}</h3><p>${esc(r.name)} · ${esc(r.sector)}</p></div>
      <div style="display:flex;gap:6px;align-items:center"><span class="caption">${i + 1} / ${chartList.length}</span><button class="btn icon" data-nav="${esc(prev || "")}" data-dir="prev" ${prev ? "" : "disabled"} aria-label="Previous stock" title="Previous (←)">‹</button><button class="btn icon" data-nav="${esc(next || "")}" data-dir="next" ${next ? "" : "disabled"} aria-label="Next stock" title="Next (→)">›</button><button class="btn icon ghost" data-close aria-label="Close">✕</button></div></div>
      <div class="modal-body">
        ${chartToolbar()}${drawBar()}
        <div class="chart-legend" id="chartLegend"></div>
        <div class="stock-chart" id="stockChart"></div>
        ${checkHtml(r)}
        <div class="ai-bar"><button class="btn ai-btn" data-ai="${esc(r.ticker)}" aria-expanded="false" aria-controls="aiPanel"><span aria-hidden="true">✨</span> Detailed chart read</button><span class="caption">Trend, levels and risks in more detail. Educational, not investment advice</span></div>
        <section class="ai-panel" id="aiPanel" hidden aria-live="polite"></section>
        <div class="stats">
          <div><span>RSI (14)</span><b>${r.rsi}</b></div><div><span>RS rank</span><b>${r.rs ?? "--"}</b></div><div><span>Stage 2</span><b>${r.stage2}/7</b></div><div><span>From 52W high</span><b>${sgn(r.from52)}</b></div>
          <div><span>Vol spike</span><b>${r.volSpike == null ? "--" : nf(r.volSpike) + "x"}</b></div><div><span>Daily pivot</span><b>${r.dPivot}</b></div><div><span>Breakout</span><b>${r.bo ? sgn(r.bo.gain) + " since" : "None"}</b></div><div><span>Next earnings</span><b>${fmtDate(r.nextEarn)}</b></div>
        </div>
        <div id="mfSec"></div>
        <h4 style="margin:16px 0 6px">Notes</h4><textarea class="note" id="noteText" placeholder="Your thesis, levels to watch, reasons to exit…">${esc(notes[r.ticker] || "")}</textarea>
      </div><div class="modal-foot"><span class="caption" style="margin-right:auto">Scroll to zoom · drag to pan · ← → for previous / next stock</span><a class="btn" href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(tvSym)}" target="_blank" rel="noopener">TradingView ↗</a><button class="btn primary" data-save-note="${esc(r.ticker)}">Save note</button></div>`, "xl");
    $("#modalBox").dataset.ticker = r.ticker;
    try { history.replaceState(null, "", location.pathname + "?" + (state.market === "US" ? "market=US&" : "") + "stock=" + encodeURIComponent(r.ticker) + location.hash); } catch (e) { /* ignore */ }
    drawChart(r);
    mfSectionHtml(r).then((h) => { const el = $("#mfSec"); if (el && $("#modalBox").dataset.ticker === r.ticker) el.innerHTML = h; });
  }
  function checkHtml(r) {
    if (state.market !== "IN" || state.tf !== "daily" || !window.Kestrel.rules) return "";
    const c = Kestrel.rules.checklist(r, data.session);
    const pl = Kestrel.rules.plain(r, c, Kestrel.rules.moodOf(data), data.session);
    const box = `<div class="s-plain ${pl.tone}"><div class="a">${esc(pl.answer)}</div><p>${esc(pl.why)}</p>${pl.change ? `<p>${esc(pl.change)}</p>` : ""}<p class="todo"><b>Playbook:</b> ${esc(pl.todo)}${pl.link ? ` <a href="${pl.link[0]}">${esc(pl.link[1])} →</a>` : ""}</p></div>`;
    return `<section class="s-check" aria-label="What this means">${box}<div class="h"><b>Swing checklist</b><span class="v ${pl.tone}">Passes ${c.n} of ${c.of}</span></div><ul>${c.items.map((x) => `<li class="${x.warn ? "wn" : x.ok ? "ok" : "no"}"><i aria-hidden="true">${x.warn ? "!" : x.ok ? "✓" : "✕"}</i><span>${esc(x.t)}</span><small>${esc(x.v)}</small></li>`).join("")}</ul></section>`;
  }
  function openIndex(i, obj) {
    const x = obj || data.indices[i]; if (!x || !x.file) return;
    indexRow = { ticker: x.symbol, name: x.name, sector: "Index", isIndex: true };
    chartTf = state.tf;
    destroyChart();
    openModal(`<div class="modal-head"><div><h3 id="modalTitle">${esc(x.name)} <span style="font-weight:800;margin-left:8px">${nf(x.value, 2)}</span> ${pill(x.chg)}</h3><p>${esc(x.sub || "Benchmark index · " + x.symbol)}</p></div><button class="btn icon ghost" data-close aria-label="Close">✕</button></div>
      <div class="modal-body">${x.extra || ""}${chartToolbar()}${drawBar()}<div class="chart-legend" id="chartLegend"></div><div class="stock-chart" id="stockChart"></div></div>
      <div class="modal-foot"><span class="caption" style="margin-right:auto">Scroll to zoom · drag to pan</span><button class="btn" data-close>Close</button></div>`, "xl");
    $("#modalBox").dataset.ticker = x.symbol;
    drawChart(indexRow);
  }
  function openBreadth(key, scope = "ALL") {
    const base = data.breadth.find((x) => x.key === key), bc = data.breadthByCap || {};
    const caps = CAPS.filter((c) => bc[c] && bc[c][key]);
    if (scope !== "ALL" && !caps.includes(scope)) scope = "ALL";
    const b = scope === "ALL" ? base : { ...base, ...bc[scope][key] };
    const refs = key === "ad" ? [0] : [50];
    const capRow = (c, x) => `<tr><td class="l">${c === "ALL" ? "All stocks" : CAP_NAMES[c] + " cap"}</td><td>${nf(x.value)}%</td><td class="${cls(x.delta)}">${x.delta >= 0 ? "+" : ""}${nf(x.delta)} pts</td></tr>`;
    const scopeBar = caps.length ? `<div class="seg" role="group" aria-label="Market cap" style="margin-bottom:10px">${[["ALL", "All"], ...caps.map((c) => [c, CAP_NAMES[c]])].map(([c, l]) => `<button data-bkey="${key}" data-bscope="${c}" aria-pressed="${scope === c}">${l}</button>`).join("")}</div>` : "";
    openModal(modalHead(esc(b.label), esc(b.help)) + `<div class="modal-body">${scopeBar}
      <div style="display:flex;gap:12px;align-items:baseline"><span style="font-size:28px;font-weight:800">${nf(b.value)}%</span><span class="${cls(b.delta)}">${b.delta >= 0 ? "+" : ""}${nf(b.delta)} pts vs 5 bars ago</span></div>
      ${lineChart([{ data: b.history, color: breadthColor(b), w: 2 }], { area: true, refs, label: b.label + " history", startLabel: `${b.history.length} ${state.tf === "weekly" ? "weeks" : "sessions"} ago`, endLabel: "latest" })}
      <p class="caption">Readings above 60% generally indicate broad participation; below 40% suggests a narrow or weak market.</p>
      ${caps.length ? `<table class="grid mini-t"><thead><tr class="cols"><th class="l">By market cap</th><th>Latest</th><th>vs 5 bars ago</th></tr></thead><tbody>${capRow("ALL", base)}${caps.map((c) => capRow(c, bc[c][key])).join("")}</tbody></table>` : ""}</div>`);
  }
  function openEye() {
    const rows = state.view === "stocks" ? filtered() : data.rows;
    const pts = rows.filter((r) => r.rsHist && r.rsHist[3] != null && r.rsHist[2] != null);
    const W = 760, H = 460, P = 36;
    const x = (v) => P + (v / 100) * (W - 2 * P);
    const dmax = Math.max(10, ...pts.map((r) => Math.abs(r.rsHist[3] - r.rsHist[2])));
    const y = (v) => H / 2 - (v / dmax) * (H / 2 - P);
    const color = (r) => r.chg > 0 ? "var(--pos)" : r.chg < 0 ? "var(--neg)" : "var(--faint)";
    const svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Relative strength map">
      <rect x="${x(50)}" y="${P}" width="${x(100) - x(50)}" height="${H / 2 - P}" fill="var(--pos-bg)" opacity=".6"/>
      <rect x="${P}" y="${H / 2}" width="${x(50) - P}" height="${H / 2 - P}" fill="var(--neg-bg)" opacity=".6"/>
      <line x1="${x(50)}" x2="${x(50)}" y1="${P}" y2="${H - P}" stroke="var(--border-strong)"/><line x1="${P}" x2="${W - P}" y1="${H / 2}" y2="${H / 2}" stroke="var(--border-strong)"/>
      <text class="q" x="${W - P - 6}" y="${P + 16}" text-anchor="end">LEADING</text><text class="q" x="${W - P - 6}" y="${H - P - 8}" text-anchor="end">WEAKENING</text>
      <text class="q" x="${P + 6}" y="${H - P - 8}">LAGGING</text><text class="q" x="${P + 6}" y="${P + 16}">IMPROVING</text>
      <text class="q" x="${W / 2}" y="${H - 8}" text-anchor="middle" style="font-weight:600">RS rank →</text>
      <text class="q" x="12" y="${H / 2}" transform="rotate(-90 12 ${H / 2})" text-anchor="middle" style="font-weight:600">RS change (5 bars) →</text>
      ${pts.map((r) => `<circle cx="${x(r.rsHist[3]).toFixed(1)}" cy="${y(r.rsHist[3] - r.rsHist[2]).toFixed(1)}" r="${4 + Math.min(6, Math.abs(r.chg))}" fill="${color(r)}" fill-opacity=".55" stroke="${color(r)}" data-open="${esc(r.ticker)}" data-tip="${esc(`${r.ticker} · RS ${r.rs} (${r.rsHist[3] - r.rsHist[2] >= 0 ? "+" : ""}${r.rsHist[3] - r.rsHist[2]}) · ${sgn(r.chg)}`)}"/>`).join("")}
    </svg>`;
    openModal(modalHead("Kestrel Eye", `Relative-strength map of the ${pts.length} stocks in your current screen. Top-right = strong and getting stronger. Click a bubble to open it.`) + `<div class="modal-body eye">${svg}</div>`);
  }
  // ---------- AI analysis (pre-generated nightly by pipeline/analysis.py) ----------
  const analysisCache = {};
  const fileName = (t) => t.replace(/[^A-Za-z0-9-]/g, "_") + ".json";
  async function loadAnalysis(t) {
    const k = state.market + ":" + t;
    if (!analysisCache[k]) {
      analysisCache[k] = fetch(`data/analysis/${state.market}/${fileName(t)}`, { cache: "no-cache" })
        .then((r) => { if (!r.ok) throw new Error("missing"); return r.json(); })
        .catch((e) => { delete analysisCache[k]; throw e; });
    }
    return analysisCache[k];
  }
  const levelChips = (lv) => lv.map((l) => `<span class="lvl ${l.role === "resistance" ? "res" : "sup"}" title="${esc(l.why || l.label || "")}"><b>${cur()}${nf(l.price, 2)}</b> ${esc(l.why || l.label || l.role)}</span>`).join("");
  const list = (items) => items && items.length ? `<ul>${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
  function ruleHtml(rule) {
    const lv = [...(rule.supports || []).map((x) => ({ ...x, role: "support" })), ...(rule.resistances || []).map((x) => ({ ...x, role: "resistance" }))];
    return `<h4>${esc(rule.headline)}</h4>${list(rule.points)}
      ${lv.length ? `<div class="ai-sub">Key levels</div><div class="lvls">${levelChips(lv.map((l) => ({ ...l, why: `${l.role === "support" ? "Support" : "Resistance"}: ${l.label}` })))}</div>` : ""}
      ${rule.risks && rule.risks.length ? `<div class="ai-sub">Risks</div>${list(rule.risks)}` : ""}`;
  }
  async function showAnalysis(t, btn) {
    const panel = $("#aiPanel"); if (!panel) return;
    const open = panel.hidden;
    panel.hidden = !open; btn.setAttribute("aria-expanded", open);
    if (!open) return;
    panel.innerHTML = `<div class="ai-loading"><span class="ai-spin"></span> Reading the chart…</div>`;
    let a;
    try { a = await loadAnalysis(t); }
    catch (e) {
      panel.innerHTML = `<p class="caption">No analysis has been generated for ${esc(t)} yet. It's created each evening by the data pipeline (<code>pipeline/analysis.py</code>).</p>`;
      return;
    }
    if ($("#modalBox").dataset.ticker !== t) return; // user moved to another stock meanwhile
    const ai = a.ai, rule = a.rule;
    const when = D.fmtShort(new Date(a.session + "T00:00:00"));
    if (ai) {
      panel.innerHTML = `<div class="ai-head"><span class="ai-badge">✨ AI analysis</span><span class="caption">Based on data to ${when} · ${esc(ai.model || "AI")}</span></div>
        <p class="ai-summary">${esc(ai.summary)}</p>
        <div class="ai-grid">
          <div><div class="ai-sub">Trend</div><p>${esc(ai.trend)}</p></div>
          <div><div class="ai-sub">Setup</div><p>${esc(ai.setup)}</p></div>
          <div><div class="ai-sub">Volume &amp; momentum</div><p>${esc(ai.volume_momentum)}</p></div>
        </div>
        ${ai.key_levels && ai.key_levels.length ? `<div class="ai-sub">Key levels</div><div class="lvls">${levelChips(ai.key_levels)}</div>` : ""}
        <div class="ai-grid two">
          ${ai.risks && ai.risks.length ? `<div><div class="ai-sub">Risks</div>${list(ai.risks)}</div>` : ""}
          ${ai.watch_for && ai.watch_for.length ? `<div><div class="ai-sub">What to watch</div>${list(ai.watch_for)}</div>` : ""}
        </div>
        <details class="ai-rule"><summary>Kestrel's rule-based read</summary>${ruleHtml(rule)}</details>
        <p class="ai-disclaimer">AI-generated from Kestrel's indicators for education only. It can be wrong. Not a recommendation to buy or sell; do your own research.</p>`;
    } else {
      panel.innerHTML = `<div class="ai-head"><span class="ai-badge rule">Kestrel read</span><span class="caption">Based on data to ${when} · rule-based</span></div>
        ${ruleHtml(rule)}
        <p class="ai-disclaimer">The AI write-up isn't available for this stock today, so this is Kestrel's rule-based read, built directly from the indicators. Educational only, not investment advice.</p>`;
    }
  }

  // ---------- Excel / CSV export and ticker import (SheetJS loaded only when needed) ----------
  let xlsxP = null;
  function loadXLSX() {
    if (window.XLSX) return Promise.resolve(window.XLSX);
    if (!xlsxP) xlsxP = new Promise((res, rej) => { const sc = document.createElement("script"); sc.src = "https://cdnjs.cloudflare.com/ajax/libs/xlsx/0.18.5/xlsx.full.min.js"; sc.onload = () => res(window.XLSX); sc.onerror = () => { xlsxP = null; rej(new Error("xlsx")); }; document.head.appendChild(sc); });
    return xlsxP;
  }
  function saveBlob(blob, name) { const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 5000); }
  async function downloadTable(aoa, name) {
    try { const X = await loadXLSX(); const wb = X.utils.book_new(); X.utils.book_append_sheet(wb, X.utils.aoa_to_sheet(aoa), "Kestrel"); X.writeFile(wb, name + ".xlsx"); toast("Excel file downloaded"); }
    catch (e) {
      const csv = aoa.map((r) => r.map((v) => { const c = v == null ? "" : String(v); return /[",\n]/.test(c) ? '"' + c.replace(/"/g, '""') + '"' : c; }).join(",")).join("\n");
      saveBlob(new Blob([csv], { type: "text/csv" }), name + ".csv"); toast("Saved as CSV (Excel library unavailable)");
    }
  }
  const exportHead = () => ["Ticker", "Name", "Sector", "Cap", state.market === "US" ? "M.Cap ($B)" : "M.Cap (Rs Cr)", "Index", "Price", chgLabel(), "RSI", "RS rank", "Stage 2", "% from 52W high", "Vol spike (x)", "Next earnings"];
  const exportRow = (r) => [r.ticker, r.name, r.sector, r.cap, r.mcap ?? "", r.idx || "", r.price, chgOf(r), r.rsi, r.rs ?? "", r.stage2, r.from52, volOf(r) ?? "", r.nextEarn ? isoDay(r.nextEarn) : ""];
  function exportScreen() { const rows = filtered(); downloadTable([exportHead(), ...rows.map(exportRow)], `kestrel-${state.market}-screen-${isoDay(data.session)}`); }
  function exportList(i) {
    const meta = wlMeta(i), rows = lists[i].items.map((t) => data.rows.find((r) => r.ticker === t)).filter(Boolean);
    if (!rows.length) return toast("This watchlist has no stocks from this market");
    downloadTable([[...exportHead(), "Added on", "Price when added", "% since added"], ...rows.map((r) => { const m = meta[r.ticker] || {}; return [...exportRow(r), m.d || "", m.p ?? "", m.p ? +((r.price / m.p - 1) * 100).toFixed(2) : ""]; })], `kestrel-${lists[i].name.replace(/[^A-Za-z0-9]+/g, "-")}`);
  }
  const SYM_HEAD = /^(symbol|ticker|instrument|scrip|stock|stock name|security|trading ?symbol|tradingsymbol|scrip name|company)$/i;
  async function readTickerFile(file) {
    let rows;
    if (/\.(xlsx|xls)$/i.test(file.name)) { const X = await loadXLSX(); const wb = X.read(await file.arrayBuffer()); rows = X.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { header: 1, raw: false }); }
    else rows = (await file.text()).split(/\r?\n/).map((l) => l.split(/[,;\t]/).map((c) => c.replace(/^\s*"|"\s*$/g, "").trim()));
    rows = rows.filter((r) => r && r.some((c) => String(c ?? "").trim()));
    const hi = rows.slice(0, 15).findIndex((r) => r.some((c) => SYM_HEAD.test(String(c ?? "").trim())));
    let col = 0, start = 0;
    if (hi >= 0) { col = rows[hi].findIndex((c) => SYM_HEAD.test(String(c ?? "").trim())); start = hi + 1; }
    return rows.slice(start).map((r) => r[col]).filter(Boolean);
  }
  function matchTickers(raw) {
    const byT = new Map(data.rows.map((r) => [r.ticker.toUpperCase(), r.ticker])), byN = new Map(data.rows.map((r) => [r.name.toUpperCase(), r.ticker]));
    const ok = [], bad = [];
    raw.forEach((x) => {
      const s0 = String(x).trim().toUpperCase().replace(/^(NSE|BSE|NASDAQ|NYSE)\s*:\s*/, "").replace(/(\.NS|\.BO|-EQ|-BE)$/, "").trim();
      const t = byT.get(s0) || byN.get(s0) || byT.get(s0.replace(/\s+/g, ""));
      if (t) { if (!ok.includes(t)) ok.push(t); } else if (s0 && !bad.includes(String(x).trim())) bad.push(String(x).trim());
    });
    return { ok, bad };
  }
  function addToList(i, tickers) {
    const L = lists[i].items, meta = wlMeta(i); let n = 0;
    tickers.forEach((t) => { if (!L.includes(t)) { L.push(t); n++; const r = data.rows.find((x) => x.ticker === t); meta[t] = { d: isoDay(data.session), p: r ? r.price : null }; } });
    store.set("lists", lists); return n;
  }
  let sharedPending = null;
  function openSharedList(name, raw) {
    const { ok, bad } = matchTickers(raw); sharedPending = ok;
    openModal(modalHead("Shared watchlist" + (name ? " · " + esc(name) : ""), `${ok.length} stock${ok.length === 1 ? "" : "s"} someone shared with you. Tap a ticker for its chart, or save the list into one of your watchlists (stored in this browser).`) + `<div class="modal-body">
      <div class="shared-chips">${ok.map((t) => `<button class="chip" data-open="${esc(t)}">${esc(t)}</button>`).join("") || '<p class="caption">None of these tickers are in the current market.</p>'}</div>
      ${bad.length ? `<p class="caption">Not found: ${esc(bad.slice(0, 20).join(", "))}${bad.length > 20 ? "…" : ""}</p>` : ""}</div>
      <div class="modal-foot"><span class="caption" style="margin-right:auto">Save into:</span>${lists.map((l, i) => `<button class="btn ${i ? "" : "primary"}" data-save-shared="${i}" ${ok.length ? "" : "disabled"}>${esc(l.name)}</button>`).join("")}</div>`);
  }
  // ---------- holdings health check ----------
  const HC_RULES = [
    ["50 EMA", "Price above its 50 EMA", (r) => !!r.emas[50]],
    ["200 EMA", "Price above its 200 EMA (long-term uptrend)", (r) => !!r.emas[200]],
    ["Stage 2", "Stage 2 score of 5 or more out of 7", (r) => r.stage2 >= 5],
    ["RS", "Relative strength rank 50 or more", (r) => (r.rs ?? 0) >= 50],
    ["52W high", "Within 25% of its 52-week high", (r) => r.from52 >= -25],
    ["RSI", "RSI (14) at 40 or above", (r) => r.rsi >= 40],
    ["CMF", "Positive money flow (CMF 20 above 0)", (r) => r.cmf > 0],
  ];
  function openHealth() {
    openModal(modalHead("Holdings health check", "See how the stocks you hold or watch score on simple trend rules. Files are read in your browser only; nothing is uploaded.") + `<div class="modal-body">
      <div class="hc-src">
        <label class="field">From a watchlist<span class="pair"><select id="hcList">${lists.map((l, i) => `<option value="${i}">${esc(l.name)} (${l.items.length})</option>`).join("")}</select><button class="btn" data-act="hc-list">Check</button></span></label>
        <label class="field">From your broker's holdings file (CSV or Excel)<input type="file" id="hcFile" accept=".csv,.txt,.xlsx,.xls" /></label>
        <label class="field">Or type tickers<span class="pair"><input type="text" id="hcText" placeholder="e.g. TCS, INFY, PRINCEPIPE" /><button class="btn" data-act="hc-text">Check</button></span></label>
      </div><div id="hcOut"></div></div>`, "xl");
  }
  function runHealth(raw) {
    const { ok, bad } = matchTickers(raw), out = $("#hcOut"); if (!out) return;
    if (!ok.length) { out.innerHTML = `<p class="caption">No recognisable ${state.market === "US" ? "US" : "NSE"} tickers found${bad.length ? ": " + esc(bad.slice(0, 15).join(", ")) : ""}. Switch market at the top if these are ${state.market === "US" ? "Indian" : "US"} stocks.</p>`; return; }
    const label = (n) => n >= 6 ? ["Healthy trend", "pos"] : n >= 4 ? ["Mixed", "amber"] : ["Weak trend", "neg"];
    const sc = ok.map((t) => data.rows.find((r) => r.ticker === t)).map((r) => { const res = HC_RULES.map(([, , f]) => f(r)); return { r, res, n: res.filter(Boolean).length }; }).sort((a, b) => a.n - b.n);
    const tally = { pos: 0, amber: 0, neg: 0 }; sc.forEach((x) => tally[label(x.n)[1]]++);
    out.innerHTML = `<div class="hc-sum"><span class="pill pos">${tally.pos} healthy</span><span class="pill amber">${tally.amber} mixed</span><span class="pill neg">${tally.neg} weak</span><span class="caption">${sc.length} stocks checked · weakest first</span></div>
      <div class="table-wrap"><table class="grid hc"><thead><tr class="cols"><th class="l">Stock</th>${HC_RULES.map(([s, l]) => `<th class="c" title="${esc(l)}">${s}</th>`).join("")}<th class="c">Score</th><th class="l">Read</th></tr></thead><tbody>
      ${sc.map((x) => { const [lb, c] = label(x.n); return `<tr><td class="l"><button class="tk" data-open="${esc(x.r.ticker)}">${esc(x.r.ticker)}</button></td>${x.res.map((ok2, i) => `<td class="c" title="${esc(HC_RULES[i][1])}"><span class="hc-${ok2 ? "y" : "n"}">${ok2 ? "✓" : "✗"}</span></td>`).join("")}<td class="c"><b>${x.n}</b>/7</td><td class="l"><span class="pill ${c}">${lb}</span></td></tr>`; }).join("")}</tbody></table></div>
      ${bad.length ? `<p class="caption">Not recognised: ${esc(bad.slice(0, 25).join(", "))}${bad.length > 25 ? "…" : ""}</p>` : ""}
      <p class="ai-disclaimer">An educational read of chart rules only. It ignores fundamentals, valuation and your own plan, and is not advice to buy, hold or sell.</p>`;
  }
  // ---------- feedback (opens a pre-filled GitHub issue; nothing is sent from this page) ----------
  function openFeedback() {
    openModal(modalHead("Send feedback", "Report a bug or a data problem, or suggest an idea. This opens a pre-filled issue on Kestrel's GitHub page (a free GitHub account is needed). Issues are public, so don't include personal details.") + `<div class="modal-body fb">
      <label class="field">Type<select id="fbType"><option>Idea</option><option>Bug</option><option>Data issue</option><option>Other</option></select></label>
      <label class="field">Title<input type="text" id="fbTitle" autofocus maxlength="120" placeholder="Short summary" /></label>
      <label class="field">Details<textarea class="note" id="fbBody" placeholder="What happened, or what would you like to see?"></textarea></label>
      <label class="check"><input type="checkbox" id="fbLink" checked /> Include a link to the current screen</label></div>
      <div class="modal-foot"><button class="btn" data-close>Cancel</button><button class="btn primary" data-act="send-feedback">Open GitHub issue ↗</button></div>`, true);
  }

  function openNote(t) {
    openModal(modalHead("Note · " + esc(t)) + `<div class="modal-body"><textarea class="note" id="noteText" autofocus placeholder="Your thesis, levels to watch, reasons to exit…">${esc(notes[t] || "")}</textarea></div><div class="modal-foot"><button class="btn" data-close>Cancel</button><button class="btn primary" data-save-note="${esc(t)}">Save note</button></div>`, true);
  }
  function saveTemplate() {
    openModal(modalHead("Save filter template", "Stores the current scans, filters, cap, sector and sort in this browser.") + `<div class="modal-body"><label class="field">Template name<input type="text" id="tplName" autofocus placeholder="e.g. Pullbacks in leaders" /></label></div><div class="modal-foot"><button class="btn" data-close>Cancel</button><button class="btn primary" data-act="confirm-template">Save</button></div>`, true);
  }
  function openDataModal() {
    openModal(modalHead("My data", "Watchlists, notes and filter templates are stored in this browser only. Back them up or move them to another device here.") + `<div class="modal-body">
      <p class="caption">${lists.reduce((s, l) => s + l.items.length, 0)} watchlist entries · ${Object.keys(notes).length} notes · ${templates.length} templates</p>
      <div class="panel-actions"><button class="btn primary" data-act="export">Download backup (.json)</button><label class="btn">Restore from file<input type="file" accept="application/json" id="importFile" hidden/></label></div></div>`, true);
  }

  // ---------- tour ----------
  const TOUR = [
    ["#feat", "Start from a one-tap scan", "Pullbacks, Breakouts and the other scans each show how many stocks pass today. Tap one, or several to combine them."],
    ["#toolbar", "Narrow the universe", "Filters, market cap and sector. “Hide illiquid” (on by default) leaves out micro caps and thinly traded stocks; More holds the timeframe, views, columns and watchlists."],
    ["#healthBtn", "Read market participation", "Market Health shows breadth tiles: how much of the market supports new setups. Click any tile to see its history."],
    ["#tableWrap", "Sort and research", "Click any column header to sort. Click a ticker for its chart and notes; the coloured dots add it to a watchlist."],
    ["#eyeBtn", "Spot leaders fast", "View → Map plots your current screen on a strength map: leaders gaining strength sit top-right."],
  ];
  let tourStep = -1;
  function showTour(i) {
    endTour(true); tourStep = i;
    const [sel, title, body] = TOUR[i]; const el = $(sel);
    if (sel === "#breadth" && !state.health) { state.health = true; renderBreadth(); }
    if (el.closest("#tbSec")) document.body.classList.add("tb-open");
    el.classList.add("highlight"); el.scrollIntoView({ block: "center", behavior: "smooth" });
    openModal(`<div class="modal-head"><h3 id="modalTitle" style="font-size:12px;letter-spacing:.06em;color:var(--muted)">SCREENER TOUR</h3><span class="caption">${i + 1} / ${TOUR.length}</span></div>
      <div class="modal-body"><div class="tour-dots">${TOUR.map((_, j) => `<i class="${j <= i ? "on" : ""}"></i>`).join("")}</div><h3 style="margin:0 0 6px">${title}</h3><p style="color:var(--muted);margin:0">${body}</p></div>
      <div class="modal-foot" style="justify-content:space-between"><button class="btn ghost" data-close>Skip</button><span style="display:flex;gap:8px"><button class="btn" data-tour="${i - 1}" ${i === 0 ? "disabled" : ""}>Back</button><button class="btn primary" data-tour="${i + 1}" autofocus>${i === TOUR.length - 1 ? "Done" : "Next"}</button></span></div>`, true);
    $("#modal").style.background = "transparent";
    $("#modal").style.alignItems = "end";
  }
  function endTour(keep) {
    $$(".highlight").forEach((e) => e.classList.remove("highlight"));
    $("#modal").style.background = ""; $("#modal").style.alignItems = "";
    if (!keep && tourStep >= 0) { tourStep = -1; store.set("toured", true); }
  }

  // ---------- search suggest ----------
  let hl = -1;
  /** Open a stock picked from search: clear the search so the table isn't left filtered to it. */
  function openFromSearch(ticker) {
    $("#suggest").hidden = true; hl = -1;
    $("#search").value = ""; $("#search").blur();
    if (state.q) { state.q = ""; render(); }
    openStock(ticker);
  }
  function renderSuggest() {
    const q = state.q.trim().toLowerCase(), box = $("#suggest");
    if (!q) { box.hidden = true; return; }
    // Rank: exact ticker, ticker prefix, a word of the name starting with the query, then any substring.
    const squash = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, "");
    const qs = squash(q);
    const score = (r) => {
      const t = r.ticker.toLowerCase(), n = r.name.toLowerCase();
      if (t === q) return 0;
      if (t.startsWith(q)) return 1;
      if (n.startsWith(q) || n.includes(" " + q)) return 2;
      if (n.includes(q) || (qs.length > 2 && (squash(n).includes(qs) || squash(t).includes(qs)))) return 3;
      return -1;
    };
    const m = data.rows.map((r) => [score(r), r]).filter(([s]) => s >= 0)
      .sort((a, b) => a[0] - b[0] || b[1].turnover - a[1].turnover).slice(0, 8).map(([, r]) => r);
    box.innerHTML = m.length
      ? m.map((r, i) => `<button data-open="${esc(r.ticker)}" class="${i === hl ? "hl" : ""}"><span class="t">${esc(r.ticker)}</span><span class="n">${esc(r.name)}</span><span class="${cls(r.chg)}">${sgn(r.chg)}</span></button>`).join("")
      : `<div class="suggest-empty">No stock matches “${esc(state.q.trim())}” among ${data.rows.length.toLocaleString()} ${state.market === "US" ? "US" : "NSE"} stocks. Very new listings appear after about 60 trading days.</div>`;
    box.hidden = false;
  }

  // ---------- events ----------
  function bind() {
    document.addEventListener("click", async (e) => {
      if (!e.target.closest("#capMs")) setCapMenu(false);
      if (!e.target.closest("#secMs")) setSecMenu(false);
      if (e.target.closest("#secBtn")) return setSecMenu($("#secMenu").hidden);
      if (e.target.closest("[data-sec-all]")) { state.sector = []; state.limit = 100; renderSecSummary(); return render(); }
      if (e.target.closest("[data-sec-done]")) return setSecMenu(false);
      if (e.target.closest("#capBtn")) return setCapMenu($("#capMenu").hidden);
      if (e.target.closest("[data-cap-all]")) { state.cap = []; state.limit = 100; renderCap(); return render(); }
      if (e.target.closest("[data-cap-done]")) return setCapMenu(false);
      const t = e.target.closest("button, [data-open], [data-sort], [data-ssort], [data-sidx-sort], [data-rrg], a, label"); if (!t) { $("#suggest").hidden = true; return; }
      const d = t.dataset;
      if (!t.closest(".search")) $("#suggest").hidden = true;
      if (d.market && d.market !== state.market) { state.market = d.market; state.sector = []; state.limit = 100; state.list = -1; return reload(); }
      if (d.tf && d.tf !== state.tf) { state.tf = d.tf; return reload(); }
      if (d.view) { state.view = d.view; return render(); }
      if (d.preset) { const i = state.presets.indexOf(d.preset); i >= 0 ? state.presets.splice(i, 1) : state.presets.push(d.preset); state.limit = 100; return render(); }
      if (d.panel) return togglePanel(d.panel);
      if (d.sort) { state.sort = state.sort.key === d.sort ? { key: d.sort, dir: -state.sort.dir } : { key: d.sort, dir: ["ticker", "sector", "crossAgo", "nextEarn"].includes(d.sort) ? 1 : -1 }; return render(); }
      if (d.ssort) { sectorSort = sectorSort.key === d.ssort ? { key: d.ssort, dir: -sectorSort.dir } : { key: d.ssort, dir: ["rank", "sector"].includes(d.ssort) ? 1 : -1 }; return renderSectors(); }
      if (d.sector) { state.sector = [d.sector]; state.view = "stocks"; return render(); }
      if (d.pat) { const cur0 = state.filters.pats ? state.filters.pats.split(",") : [], i = cur0.indexOf(d.pat); i >= 0 ? cur0.splice(i, 1) : cur0.push(d.pat); state.filters.pats = cur0.join(","); t.setAttribute("aria-pressed", i < 0); return render(); }
      if (d.open) {
        if (t.tagName === "A") e.preventDefault();
        if ($("#modal").hidden === false && !t.closest(".eye")) closeModal();
        if (t.closest("#suggest")) return openFromSearch(d.open);
        $("#suggest").hidden = true; return openStock(d.open);
      }
      if (d.index != null) return openIndex(+d.index);
      if (d.sidx) return openSecIdx(d.sidx);
      if (d.mf) { openStock(d.mf); setTimeout(() => $("#mfSec")?.scrollIntoView({ block: "start" }), 900); return; }
      if (d.scKind || d.scPer || d.scMode || d.scView || d.scTrend) { for (const k of ["Kind", "Per", "Mode", "View", "Trend"]) if (d["sc" + k]) sc[k.toLowerCase()] = d["sc" + k]; if (d.scKind) sc.trend = "all"; return renderSecExtra(); }
      if (d.rrgKind) { rrgKind = d.rrgKind; rrgOnly = null; return renderSecExtra(); }
      if (d.rrg) { rrgOnly = rrgOnly === d.rrg ? null : d.rrg; return renderSecExtra(); }
      if (d.sidxSort) { const k = d.sidxSort; secIdxSort = secIdxSort.k === k ? { k, dir: -secIdxSort.dir } : { k, dir: k === "name" ? 1 : -1 }; return renderSecExtra(); }
      if (d.stab) { state.secTab = d.stab; return render(); }
      if (d.flow) { state.flowMode = d.flow; return renderSecExtra(); }
      if (d.bscope) return openBreadth(d.bkey, d.bscope);
      if (d.draw) {
        if (!chartHandle || !chartHandle.setTool) return;
        if (d.draw === "undo") return chartHandle.undo();
        if (d.draw === "clear") { if (confirm("Remove all drawings on this chart?")) chartHandle.clear(); return; }
        return chartHandle.setTool(t.getAttribute("aria-pressed") === "true" ? null : d.draw);
      }
      if (d.shareList != null) { const l = lists[+d.shareList]; if (!l.items.length) return toast("This watchlist is empty"); const u = new URL("screener.html", location.href); u.hash = ""; u.search = new URLSearchParams({ wl: l.name, t: l.items.join(","), ...(state.market === "US" ? { market: "US" } : {}) }).toString(); return copy(u.toString(), "Share link copied"); }
      if (d.xlsList != null) return exportList(+d.xlsList);
      if (d.saveShared != null) { const i = +d.saveShared, n = addToList(i, sharedPending || []); closeModal(); toast(`${n} stock${n === 1 ? "" : "s"} added to ${lists[i].name}`); state.list = i; state.view = "stocks"; return render(); }
      if (d.wl != null) { const L = lists[+d.wl].items, i = L.indexOf(d.t); if (i >= 0) { L.splice(i, 1); delete wlMeta(+d.wl)[d.t]; } else { L.push(d.t); const rr = data.rows.find((x) => x.ticker === d.t); wlMeta(+d.wl)[d.t] = { d: isoDay(data.session), p: rr ? rr.price : null }; } store.set("lists", lists); t.setAttribute("aria-pressed", i < 0); if (state.list >= 0) render(); return; }
      if (d.nav) return openStock(d.nav);
      if (d.ai) return showAnalysis(d.ai, t);
      if (d.cset) { if (d.cset === "tf") chartTf = d.cval; else { chartSettings[d.cset] = d.cval; store.set("chart", chartSettings); } $$(`[data-cset="${d.cset}"]`).forEach((b) => b.setAttribute("aria-pressed", b.dataset.cval === d.cval)); const r = currentRow(); return r && drawChart(r); }
      if (d.ctog) { chartSettings[d.ctog] = !chartSettings[d.ctog]; store.set("chart", chartSettings); t.setAttribute("aria-pressed", chartSettings[d.ctog]); const r = currentRow(); return r && drawChart(r); }
      if (d.note) return openNote(d.note);
      if (d.saveNote) { const v = $("#noteText").value.trim(); if (v) notes[d.saveNote] = v; else delete notes[d.saveNote]; store.set("notes", notes); closeModal(); toast("Note saved"); return render(); }
      if (d.breadth) return openBreadth(d.breadth);
      if (d.close != null) return closeModal();
      if (d.tour != null) { const i = +d.tour; if (i >= TOUR.length) return closeModal(); return showTour(Math.max(0, i)); }
      if (d.clear) { if (d.clear === "__all") { state.filters = { ...DEFAULT_FILTERS }; state.list = -1; state.q = ""; $("#search").value = ""; state.presets = []; state.sector = []; } else if (d.clear === "__list") state.list = -1; else if (d.clear === "__sec") state.sector = []; else if (d.clear === "__q") { state.q = ""; $("#search").value = ""; } else state.filters[d.clear] = DEFAULT_FILTERS[d.clear]; if (!$("#panel-filters").hidden) renderFiltersPanel(); return render(); }
      if (d.showList != null) { const i = +d.showList; state.list = state.list === i ? -1 : i; state.view = "stocks"; renderListsPanel(); return render(); }
      if (d.copyList != null) return copy(lists[+d.copyList].items.join(","), "Watchlist copied");
      if (d.clearList != null) { if (confirm(`Remove all stocks from ${lists[+d.clearList].name}?`)) { lists[+d.clearList].items = []; lists[+d.clearList].meta = {}; store.set("lists", lists); renderListsPanel(); render(); } return; }
      if (d.loadTpl != null) { const tp = templates[+d.loadTpl]; Object.assign(state, { presets: [...tp.presets], filters: { ...DEFAULT_FILTERS, ...tp.filters }, cap: normCap(tp.cap), sector: [].concat(tp.sector || []).filter(Boolean), sort: tp.sort || state.sort, view: "stocks" }); if (tp.hidden) { state.hidden = [...tp.hidden]; store.set("hiddenGroups", state.hidden); } if (tp.order) { state.order = [...tp.order]; store.set("groupOrder2", state.order); } toast(`Loaded “${tp.name}”`); return render(); }
      if (d.delTpl != null) { templates.splice(+d.delTpl, 1); store.set("templates", templates); return renderSavedPanel(); }
      switch (d.act) {
        case "reset-order": state.order = []; store.set("groupOrder2", []); renderColumnsPanel(); return render();
        case "chart-grid": return openGrid(0);
        case "reset-filters": state.filters = { ...DEFAULT_FILTERS }; renderFiltersPanel(); return render();
        case "reset-settings": settings = { ...SETTINGS_DEF }; store.set("settings", settings); renderColumnsPanel(); return render();
        case "clear-since": settings.since = ""; store.set("settings", settings); renderColumnsPanel(); return render();
        case "save-template": return saveTemplate();
        case "confirm-template": { const name = $("#tplName").value.trim() || `Template ${templates.length + 1}`; templates.push({ name, presets: [...state.presets], filters: { ...state.filters }, cap: [...state.cap], sector: [...state.sector], sort: { ...state.sort }, hidden: [...state.hidden], order: [...state.order] }); store.set("templates", templates); closeModal(); toast("Template saved"); if (!$("#panel-saved").hidden) renderSavedPanel(); return; }
        case "copy-chart": if (chartHandle && chartHandle.copyImage) chartHandle.copyImage().then((how) => toast(how === "copied" ? "Chart image copied" : "Chart image downloaded")).catch(() => toast("Couldn't capture the chart")); return;
        case "health-check": return openHealth();
        case "hc-list": return runHealth(lists[+$("#hcList").value].items);
        case "hc-text": return runHealth($("#hcText").value.split(/[\s,;]+/).filter(Boolean));
        case "send-feedback": {
          const ty = $("#fbType").value, ti = $("#fbTitle").value.trim(); if (!ti) { toast("Add a short title"); $("#fbTitle").focus(); return; }
          writeHash();
          const body = `**Type:** ${ty}\n\n${$("#fbBody").value.trim() || "(no details)"}\n\n${$("#fbLink").checked ? "**Screen:** " + location.href + "\n" : ""}**Browser:** ${navigator.userAgent}\n\n_Sent from Kestrel's feedback form_`;
          window.open(`https://github.com/kr15lalit/Github/issues/new?title=${encodeURIComponent(`[${ty}] ${ti}`)}&body=${encodeURIComponent(body)}`, "_blank", "noopener");
          closeModal(); return;
        }
        case "export": { const blob = new Blob([JSON.stringify({ lists, notes, templates }, null, 2)], { type: "application/json" }); const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "kestrel-backup.json"; a.click(); return; }
      }
      if (t.id === "xlsBtn") return exportScreen();
      if (t.id === "feedbackBtn") return openFeedback();
      if (d.mv) { moveGroup(d.mv, +d.dir); return; }
      if (d.gridPage != null) return openGrid(+d.gridPage);
      if (t.id === "copyBtn") { const rows = filtered(); return copy(rows.map((r) => state.market === "US" ? r.ticker : "NSE:" + r.ticker).join(","), `${rows.length} tickers copied (TradingView format)`); }
      if (t.id === "shareBtn") { writeHash(); return copy(location.href, "Link to this screen copied"); }
      if (t.id === "moreBtn") { state.limit += 100; return renderStocks(); }
      if (t.id === "healthBtn") { state.health = !state.health; store.set("health2", state.health); return renderBreadth(); }
      if (t.id === "eyeBtn") return openEye();
      if (t.id === "themeBtn") { const n = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; document.documentElement.dataset.theme = n; try { localStorage.setItem("kestrel-theme", n); } catch (er) { /* ignore */ } return; }
      if (t.id === "tourBtn") return showTour(0);
      if (d.vw) { state.vw = d.vw; store.set("vw", d.vw); return render(); }
      if (t.id === "liqTg") { state.liquid = !state.liquid; store.set("liquidOnly", state.liquid); return render(); }
      if (t.id === "tbMore") { const o = !document.body.classList.contains("tb-open"); document.body.classList.toggle("tb-open", o); t.setAttribute("aria-expanded", String(o)); t.textContent = o ? "Less ▴" : "More ▾"; return; }
      if (t.id === "moreChip") { $("#moreScans").open = !$("#moreScans").open; return renderPresets(); }
      if (d.jump) { const th = $(`#grid th[data-g="${d.jump}"]`), w = $("#tableWrap"); if (th) { const stick = $$("#grid tr.cols th.sticky").reduce((a, x) => a + x.offsetWidth, 0); w.scrollTo({ left: Math.max(0, th.offsetLeft - stick), behavior: "smooth" }); } return; }
      if (t.id === "dataBtn") return openDataModal();
    });
    $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
    document.addEventListener("change", (e) => {
      const t = e.target;
      if (t.dataset.cap) {
        const picked = $$("#capMenu [data-cap]").filter((b) => b.checked).map((b) => b.dataset.cap);
        if (!picked.length) { t.checked = true; toast("Pick at least one market cap"); return; }
        state.cap = normCap(picked); state.limit = 100; renderCap(); return render();
      }
      if (t.dataset.sec) { state.sector = $$("#secList [data-sec]").filter((b) => b.checked).map((b) => b.dataset.sec); state.limit = 100; renderSecSummary(); return render(); }
      if (t.dataset.fs) { state.filters[t.dataset.fs] = t.value; return render(); }
      if (t.dataset.set) {
        const k = t.dataset.set; settings[k] = ["emaP", "volW"].includes(k) ? +t.value : t.value; store.set("settings", settings);
        if (k === "since" && t.value) { $("#metaLeft").textContent = "Loading closing prices…"; return ensureCloses().then(() => { renderColumnsPanel(); render(); }); }
        if (!$("#panel-filters").hidden) renderFiltersPanel();
        renderColumnsPanel(); return render();
      }
      if (t.dataset.group) { const g = t.dataset.group; state.hidden = t.checked ? state.hidden.filter((x) => x !== g) : [...state.hidden, g]; store.set("hiddenGroups", state.hidden); return render(); }
      if (t.dataset.f && t.type === "checkbox") { state.filters[t.dataset.f] = t.checked; return render(); }
      if (t.dataset.rename != null) { lists[+t.dataset.rename].name = t.value.trim() || `Watchlist ${+t.dataset.rename + 1}`; store.set("lists", lists); return render(); }
      if (t.dataset.importList != null && t.files[0]) {
        const i = +t.dataset.importList;
        readTickerFile(t.files[0]).then((raw) => { const { ok, bad } = matchTickers(raw); const n = addToList(i, ok); toast(`${n} added to ${lists[i].name}${bad.length ? ` · ${bad.length} not recognised` : ""}`); renderListsPanel(); render(); }).catch(() => toast("Couldn't read that file"));
        t.value = ""; return;
      }
      if (t.id === "hcFile" && t.files[0]) { readTickerFile(t.files[0]).then(runHealth).catch(() => toast("Couldn't read that file")); return; }
      if (t.id === "importFile" && t.files[0]) {
        t.files[0].text().then((txt) => {
          try { const j = JSON.parse(txt); if (Array.isArray(j.lists)) lists = j.lists.slice(0, 3); if (j.notes && typeof j.notes === "object") notes = j.notes; if (Array.isArray(j.templates)) templates = j.templates; store.set("lists", lists); store.set("notes", notes); store.set("templates", templates); closeModal(); toast("Backup restored"); render(); }
          catch (er) { toast("That file is not a Kestrel backup"); }
        });
      }
    });
    let deb;
    document.addEventListener("input", (e) => {
      const t = e.target;
      if (t.id === "search") { state.q = t.value; hl = -1; renderSuggest(); clearTimeout(deb); deb = setTimeout(() => { state.limit = 100; if (state.view === "stocks") render(); }, 150); }
      if (t.id === "secFind") { const q = t.value.trim().toLowerCase(); $$("#secList label").forEach((l) => { l.hidden = !!q && !l.dataset.name.includes(q); }); }
      if (t.dataset.f && t.type === "number") { state.filters[t.dataset.f] = t.value; clearTimeout(deb); deb = setTimeout(render, 250); }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); $("#search").focus(); }
      if (e.key === "Escape") { setCapMenu(false); setSecMenu(false); if (!$("#modal").hidden) closeModal(); $("#suggest").hidden = true; }
      if ((e.key === "ArrowLeft" || e.key === "ArrowRight") && $("#stockChart") && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
        const b = $(`[data-dir="${e.key === "ArrowLeft" ? "prev" : "next"}"]`); if (b && b.dataset.nav) { e.preventDefault(); openStock(b.dataset.nav); }
      }
      if (document.activeElement.id === "search") {
        const items = $$("#suggest button");
        if (e.key === "ArrowDown") { e.preventDefault(); hl = Math.min(items.length - 1, hl + 1); renderSuggest(); }
        if (e.key === "ArrowUp") { e.preventDefault(); hl = Math.max(-1, hl - 1); renderSuggest(); }
        const pick = items[hl] || items[0];  // Enter opens the highlighted match, or the top one
        if (e.key === "Enter" && pick) { e.preventDefault(); openFromSearch(pick.dataset.open); }
      }
      if (e.key === "Enter" && e.target.dataset && (e.target.dataset.sort || e.target.dataset.sidxSort)) e.target.click();
      if (e.key === "Enter" && e.target.id === "tplName") $('[data-act="confirm-template"]').click();
      if (e.key === "Enter" && e.target.id === "hcText") $('[data-act="hc-text"]').click();
    });
    document.addEventListener("mouseover", (e) => {
      const t = e.target.closest("[data-tip]"), tip = $("#tip");
      if (!t) { tip.hidden = true; return; }
      tip.textContent = t.dataset.tip; tip.hidden = false;
      const r = t.getBoundingClientRect(); tip.style.left = r.left + r.width / 2 + 10 + "px"; tip.style.top = r.top - 34 + "px";
    });
  }

  // ---------- boot ----------
  const hadHash = !!location.hash;
  readHash();
  const qs = new URLSearchParams(location.search);
  if (qs.get("view") === "sectors") state.view = "sectors";
  if (state.view === "sectors") state.market = "IN";
  if (qs.get("market") === "US") state.market = "US";
  if (qs.get("open") === "health") state.health = true;
  bind();
  reload().then(() => {
    const open = qs.get("open"), stock = qs.get("stock"), wlT = qs.get("t");
    if (qs.toString()) history.replaceState(null, "", location.pathname + location.hash);
    if (stock) return openStock(stock.toUpperCase());
    const ix = qs.get("index");                          // ?index=NIFTY or BANKNIFTY opens that index chart
    if (ix) { const sym = { NIFTY: "^NSEI", BANKNIFTY: "^NSEBANK", NIFTY100: "^CNX100", MIDCAP50: "^NSEMDCP50" }[ix.toUpperCase()] || ix; const i = (data.indices || []).findIndex((x) => x.symbol === sym); if (i >= 0) return openIndex(i); }
    if (qs.get("wl") != null && wlT) return openSharedList(qs.get("wl"), wlT.split(","));
    if (open === "feedback") return openFeedback();
    if (open === "checkup") return openHealth();
    if (qs.get("preset")) { state.presets = qs.get("preset").split(",").filter((id) => PRESETS.some((p) => p.id === id)); render(); return; }
    if (open === "eye") return openEye();
    if (open === "lists") return togglePanel("lists");
    if (open === "health") return $("#breadth").scrollIntoView({ block: "center" });
    // The tour opens only from the "?" button.
  });
})();
