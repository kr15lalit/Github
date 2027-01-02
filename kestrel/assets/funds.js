/* Kestrel: Fund Flows page. Reads the monthly mutual fund holdings (data/IN-mf*.json) and joins them
 * with today's prices and chart rules. Educational: lists stocks matching fixed rules, not advice. */
(async function () {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const nf = (v, d = 1) => v == null || isNaN(v) ? "--" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const sgn = (v, d = 1) => v == null || isNaN(v) ? "--" : (v > 0 ? "+" : v < 0 ? "−" : "") + nf(Math.abs(v), d) + "%";
  const cls = (v) => v > 0 ? "pos" : v < 0 ? "neg" : "";
  const crore = (v) => v == null ? "--" : (v < 0 ? "−" : "") + "₹" + nf(Math.abs(v), Math.abs(v) >= 100 ? 0 : 1) + " Cr";
  const qtyFmt = (q) => q >= 1e7 ? nf(q / 1e7, 2) + " Cr" : q >= 1e5 ? nf(q / 1e5, 2) + " L" : Number(q).toLocaleString("en-IN");
  const monthName = (m) => m ? new Date(m + "-15T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" }) : "";
  const json = (f) => fetch(f, { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error(f); return r.json(); });
  const store = { get(k, d) { try { const v = localStorage.getItem("kestrel-" + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
                  set(k, v) { try { localStorage.setItem("kestrel-" + k, JSON.stringify(v)); } catch (e) {} } };

  // ---------- load ----------
  let daily, mf, amc, closes = null;
  try {
    [daily, mf, amc] = await Promise.all([Kestrel.data.load("IN", "daily"), json("data/IN-mf.json"), json("data/IN-mf-amc.json")]);
  } catch (e) {
    $("#ffBody").innerHTML = '<p class="warn">Couldn\'t load the fund data. Please refresh.</p>'; return;
  }
  closes = await json("data/IN-closes.json").catch(() => null);
  let detail = null, funds = null;
  const session = daily.session;
  const H = amc.amcs;

  // Price over the same month as the holdings (previous month-end to month-end), from daily closes.
  const pxMonth = (() => {
    if (!closes) return () => null;
    const end = (m) => { const [y, mo] = m.split("-").map(Number); return new Date(Date.UTC(y, mo, 0)).toISOString().slice(0, 10); };
    const idx = (d) => { let k = -1; closes.dates.forEach((x, i) => { if (x <= d) k = i; }); return k; };
    const a = idx(end(mf.prev)), b = idx(end(mf.month));
    if (a < 0 || b < 0 || b <= a) return () => null;
    return (t) => { const c = closes.c[t]; if (!c || !c[a] || !c[b]) return null; return (c[b] / c[a] - 1) * 100; };
  })();
  const spark = (t) => {
    const c = closes && closes.c[t]; if (!c) return "";
    const v = c.slice(-66).filter((x) => x != null); if (v.length < 5) return "";
    const lo = Math.min(...v), hi = Math.max(...v), w = 70, h = 22;
    const pts = v.map((x, i) => `${(i / (v.length - 1) * w).toFixed(1)},${(h - (hi === lo ? h / 2 : (x - lo) / (hi - lo) * h)).toFixed(1)}`).join(" ");
    return `<svg class="ff-spark ${v[v.length - 1] >= v[0] ? "up" : "dn"}" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true"><polyline points="${pts}" fill="none" stroke-width="1.5"/></svg>`;
  };

  // ---------- per-stock rows ----------
  const byT = new Map(daily.rows.map((r) => [r.ticker, r]));
  const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
  function score(m) {
    // Fund conviction score, 0-100: spread of buying across fund houses, size of the bets, fresh buying,
    // growth in shares held, and room to grow (a crowded stock scores lower). Selling takes points off.
    let s = 0;
    s += Math.min(m.hb, 6) / 6 * 30;
    s -= Math.min(m.hs, 6) / 6 * 15;
    s += m.maxPct >= 3 ? 15 : m.maxPct >= 1.5 ? 10 : m.maxPct >= 0.75 ? 5 : 0;
    s += Math.min(m.new, 4) / 4 * 15;
    if (m.chg != null) s += m.chg >= 0 ? clamp(m.chg, 0, 30) / 30 * 20 : -clamp(-m.chg, 0, 30) / 30 * 15;
    s += m.stake == null ? 5 : m.stake < 3 ? 15 : m.stake < 8 ? 10 : m.stake < 15 ? 5 : 0;
    return Math.round(clamp(s / 0.95, 0, 100));
  }
  const rows = [];
  for (const [t, v] of Object.entries(mf.rows)) {
    const r = byT.get(t); if (!r) continue;
    const m = { schemes: v[0], qty: v[1], stake: v[2], chg: v[3], new: v[4], exit: v[5], add: v[6], trim: v[7], houses: v[8], hb: v[9], hs: v[10], maxPct: v[11], cq: v[12], pq: v[13] };
    m.score = score(m);
    m.flow = r.price ? (m.cq - m.pq) * r.price / 1e7 : 0;
    m.px = pxMonth(t);
    let c = null; try { c = Kestrel.rules.checklist(r, session); } catch (e) {}
    m.kind = c ? c.kind : null;
    m.chart = m.kind === "pull" ? "Pullback setup" : m.kind === "bo" ? "Breakout setup" : r.stage2 >= 6 ? `Uptrend (${r.stage2}/7)` : r.stage2 >= 4 ? `Mixed (${r.stage2}/7)` : `Weak (${r.stage2}/7)`;
    m.chartTone = m.kind ? "ok" : r.stage2 >= 6 ? "mid" : "no";
    rows.push({ r, m });
  }

  // ---------- header ----------
  $("#ffDate").textContent = `${monthName(mf.month)} vs ${monthName(mf.prev)}`;
  const compared = mf.amcs.filter((a) => a.compared).length;
  $("#ffWho").innerHTML = `<b>Fund houses covered (${mf.amcs.length}, ${mf.schemes} schemes):</b> ${mf.amcs.map((a) => esc(a.name) + (a.compared ? "" : " (no comparison yet)")).join(", ")}.
    Not yet included: HDFC, ICICI Prudential, Kotak, UTI, Canara Robeco, Tata, Bandhan, Invesco, Edelweiss, HSBC and Sundaram, whose websites don't allow automated downloads, so some stocks show fewer fund houses than you might expect.`;
  void compared;

  // ---------- cards ----------
  const secAgg = new Map();
  for (const { r, m } of rows) {
    const k = r.sector || "Other"; const x = secAgg.get(k) || { name: k, flow: 0, buy: 0, sell: 0, n: 0, top: [] };
    x.flow += m.flow; x.n++; if (m.hb > m.hs) x.buy++; if (m.hs > m.hb) x.sell++; x.top.push([r.ticker, m.flow]); secAgg.set(k, x);
  }
  const sectors = [...secAgg.values()].filter((x) => x.n >= 3).sort((a, b) => b.flow - a.flow);
  const topBy = (f) => rows.slice().sort(f)[0];
  const mb = topBy((a, b) => (b.m.hb - b.m.hs) - (a.m.hb - a.m.hs) || b.m.flow - a.m.flow);
  const ms = topBy((a, b) => (b.m.hs - b.m.hb) - (a.m.hs - a.m.hb) || a.m.flow - b.m.flow);
  const card = (label, main, sub, tone, attr, name) => `<button type="button" ${attr} class="ff-card ${tone}"><span>${label}</span><b>${main}</b>${name ? `<em>${esc(name)}</em>` : ""}<small>${sub}</small></button>`;
  const secIn = sectors[0], secOut = sectors[sectors.length - 1];
  $("#ffCards").innerHTML =
    card("Most bought", esc(mb.r.ticker), `${mb.m.hb} fund houses added · ${sgn(mb.m.chg)} shares`, "pos", `data-open="${esc(mb.r.ticker)}"`) +
    card("Most sold", esc(ms.r.ticker), `${ms.m.hs} fund houses cut · ${sgn(ms.m.chg)} shares`, "neg", `data-open="${esc(ms.r.ticker)}"`) +
    card("Sector: money in", esc(secIn.name), `${crore(secIn.flow)} net bought`, "pos sec", `data-sec="${esc(secIn.name)}"`) +
    card("Sector: money out", esc(secOut.name), `${crore(Math.abs(secOut.flow))} net sold`, "neg sec", `data-sec="${esc(secOut.name)}"`);

  // ---------- tabs ----------
  const TABS = [
    { id: "picks", label: "Chart-ready buys", short: "Score 45+, more houses buying than selling, chart set up", help: "Fund conviction score 45 or more, more fund houses buying than selling, and the chart passes the pullback or breakout rules or is in a strong uptrend (6+ of 7 Stage 2 checks).",
      test: (m) => m.score >= 45 && m.hb > m.hs && (m.kind || m.chartTone === "mid"), sort: (a, b) => (b.m.kind ? 1 : 0) - (a.m.kind ? 1 : 0) || b.m.score - a.m.score },
    { id: "bought", label: "Most bought", short: "2+ houses added, more buying than selling", help: "Two or more fund houses increased their holding, and more bought than sold. Ranked by the number of fund houses buying.",
      test: (m) => m.hb >= 2 && m.hb > m.hs, sort: (a, b) => b.m.hb - a.m.hb || b.m.flow - a.m.flow },
    { id: "sold", label: "Most sold", short: "2+ houses cut, more selling than buying", help: "Two or more fund houses cut their holding, and more sold than bought. Ranked by the number of fund houses selling.",
      test: (m) => m.hs >= 2 && m.hs > m.hb, sort: (a, b) => b.m.hs - a.m.hs || a.m.flow - b.m.flow },
    { id: "new", label: "New entries", short: "2+ schemes bought it for the first time", help: "Two or more schemes bought the stock for the first time last month, often a sign that funds are discovering it.",
      test: (m) => m.new >= 2, sort: (a, b) => b.m.new - a.m.new || b.m.score - a.m.score },
    { id: "accum", label: "Buying the dip", short: "Funds added 3%+ while the price fell or went nowhere", help: "Funds added 3% or more to their shares while the price fell or went nowhere over the same month. Big money may be accumulating.",
      test: (m) => m.hb >= 2 && m.chg != null && m.chg >= 3 && m.px != null && m.px <= 0, sort: (a, b) => b.m.chg - a.m.chg },
    { id: "dist", label: "Selling into strength", short: "Funds cut 3%+ while the price rose 3%+", help: "Funds cut their shares by 3% or more while the price rose 3% or more over the same month. A warning sign even if the chart looks strong.",
      test: (m) => m.hs >= 2 && m.chg != null && m.chg <= -3 && m.px != null && m.px >= 3, sort: (a, b) => b.m.px - a.m.px },
    { id: "sectors", label: "Sector flows" },
    { id: "funds", label: "Fund moves" },
  ];
  const qTab = new URLSearchParams(location.search).get("tab");
  const state = { tab: qTab || store.get("ff-tab", "picks"), cap: store.get("ff-cap", "all"), liq: store.get("ff-liq", true), sort: null, dir: -1, limit: 50, hiSec: null };
  $("#ffRules").innerHTML = TABS.filter((t) => t.help).map((t) => `<dt>${esc(t.label)}</dt><dd>${esc(t.help)}</dd>`).join("")
    + "<dt>Sector flows</dt><dd>Net value of shares the tracked funds bought or sold in each sector (change in shares × today's price). Sectors with fewer than 3 stocks are left out.</dd>";
  if (!TABS.some((t) => t.id === state.tab)) state.tab = "picks";
  const good = (r) => !state.liq || !(window.Kestrel.rules && Kestrel.rules.good) || Kestrel.rules.good(r);
  const capOk = (r) => good(r) && (state.cap === "all" || (state.cap === "LC" ? r.cap === "LC" : state.cap === "MC" ? r.cap === "MC" : r.cap === "SC" || r.cap === "MI"));

  function renderTabs() {
    $("#ffTabs").innerHTML = TABS.map((t) => `<button type="button" role="tab" class="ff-tab" data-tab="${t.id}" aria-selected="${t.id === state.tab}">${t.label}${t.test ? ` <small>${rows.filter((x) => t.test(x.m) && capOk(x.r)).length}</small>` : ""}</button>`).join("");
  }
  const COLS = [
    ["stock", "Stock", (x) => x.r.ticker, "l"],
    ["score", "Fund score", (x) => x.m.score],
    ["chart", "Chart today", (x) => (x.m.kind ? 10 : 0) + x.r.stage2, "l"],
    ["houses", "Houses bought / sold", (x) => x.m.hb - x.m.hs, "c"],
    ["chg", "Shares held, 1M", (x) => x.m.chg ?? -1e9],
    ["flow", "Net bought", (x) => x.m.flow],
    ["stake", "Funds own", (x) => x.m.stake ?? -1],
    ["px", "Price, that month", (x) => x.m.px ?? -1e9],
    ["spark", "Price, 3M", null, "c"],
  ];
  const capTag = (r) => r.cap ? `<span class="cap ${r.cap}">${r.cap === "MI" ? "Mic" : r.cap}</span>` : "";
  const chgTxt = (m) => m.chg == null ? "--" : Math.abs(m.chg) > 999 ? (m.chg > 0 ? "> +999%" : "< −999%") : sgn(m.chg);
  const cardHtml = ({ r, m }) => `<button type="button" class="ff-scard" data-open="${esc(r.ticker)}">
      <span class="t"><b>${esc(r.ticker)}</b> ${capTag(r)}</span>${scorePill(m.score)}
      <span class="n">${esc(r.name || "")} · <span class="ff-chart ${m.chartTone}">${m.chart}</span></span>
      <span class="f"><span class="pos">▲${m.hb}</span> <span class="neg">▼${m.hs}</span> of ${m.houses} houses · <span class="${cls(m.chg)}">${chgTxt(m)}</span> shares · <span class="${cls(m.flow)}">${crore(Math.abs(m.flow))}</span> ${m.flow < 0 ? "sold" : "bought"}</span></button>`;
  const scorePill = (s) => `<span class="ff-score ${s >= 65 ? "hi" : s >= 45 ? "mid" : "lo"}">${s}</span>`;
  function rowHtml({ r, m }) {
    return `<tr data-open="${esc(r.ticker)}" tabindex="0">
      <td class="l"><b class="tk">${esc(r.ticker)}</b> ${capTag(r)}<small class="ff-name">${esc(r.name || "")}</small></td>
      <td>${scorePill(m.score)}</td>
      <td class="l"><span class="ff-chart ${m.chartTone}">${m.chart}</span></td>
      <td class="c"><span class="pos">▲${m.hb}</span> <span class="neg">▼${m.hs}</span> <small class="muted">of ${m.houses}</small></td>
      <td class="${cls(m.chg)}">${chgTxt(m)}</td>
      <td class="${cls(m.flow)}">${crore(m.flow)}</td>
      <td>${m.stake == null ? "--" : nf(m.stake, 1) + "%"}</td>
      <td class="${cls(m.px)}">${sgn(m.px)}</td>
      <td class="c">${spark(r.ticker)}</td></tr>`;
  }
  let lastList = [];
  function renderList(tab) {
    let list = rows.filter((x) => tab.test(x.m) && capOk(x.r));
    if (state.sort) { const c = COLS.find((c) => c[0] === state.sort); list.sort((a, b) => { const va = c[2](a), vb = c[2](b); return (va > vb ? 1 : va < vb ? -1 : 0) * state.dir; }); }
    else list.sort(tab.sort);
    lastList = list;
    const shown = list.slice(0, state.limit);
    return `<p class="ff-help">${esc(tab.short)} · <a href="#ffHow" data-how>how it's scored</a></p>
      ${list.length ? `<div class="ff-meta"><span><b>${list.length}</b> stocks</span><span><button type="button" class="chip" id="ffCopy">⧉ Copy tickers</button> <button type="button" class="chip" id="ffXls">⤓ Excel</button></span></div>
      <div class="table-wrap ff-tw"><table class="grid ff-grid"><thead><tr class="cols">${COLS.map((c) => `<th class="${c[3] || ""}">${c[2] ? `<button type="button" class="ff-sort" data-sort="${c[0]}">${c[1]}${state.sort === c[0] ? (state.dir > 0 ? " ▲" : " ▼") : ""}</button>` : c[1]}</th>`).join("")}</tr></thead>
      <tbody>${shown.map(rowHtml).join("")}</tbody></table></div>
      <div class="ff-scards">${shown.map(cardHtml).join("")}</div>
      ${list.length > shown.length ? `<p class="ff-more"><button type="button" class="btn" id="ffMore">Show more (${Math.min(50, list.length - shown.length)} of ${list.length - shown.length} left)</button></p>` : ""}
      <p class="caption">Tap a stock to see what each fund house did.</p>`
      : '<p class="ff-empty">No stocks match right now.</p>'}`;
  }
  function renderSectors() {
    const max = Math.max(...sectors.map((x) => Math.abs(x.flow)), 1);
    return `<p class="ff-help">Net value of shares the tracked funds bought or sold in each sector last month (change in shares × today's price). Tap a stock to see the fund houses behind it.</p>
      <div class="ff-secs">${sectors.map((x) => {
        const w = Math.abs(x.flow) / max * 50, top = x.top.sort((a, b) => x.flow >= 0 ? b[1] - a[1] : a[1] - b[1]).slice(0, 4);
        return `<div class="ff-sec${state.hiSec === x.name ? " hi" : ""}" data-secname="${esc(x.name)}"><div class="ff-sec-h"><b>${esc(x.name)}</b><span class="${cls(x.flow)}">${crore(x.flow)}</span></div>
          <div class="ff-bar"><i class="${x.flow >= 0 ? "pos" : "neg"}" style="${x.flow >= 0 ? "left:50%" : `left:${50 - w}%`};width:${w}%"></i></div>
          <div class="ff-sec-f"><small>▲${x.buy} stocks bought · ▼${x.sell} sold</small><span>${top.map(([t, f]) => `<button type="button" class="chip" data-open="${esc(t)}">${esc(t)} <small class="${cls(f)}">${crore(f)}</small></button>`).join("")}</span></div></div>`;
      }).join("")}</div>`;
  }
  async function renderFunds() {
    try { funds = funds || await json("data/IN-mf-funds.json"); } catch (e) { return '<p class="warn">Fund list isn\'t available.</p>'; }
    const F = funds.funds, houses = [...new Set(F.map((f) => f.a))];
    const h = houses.includes(state.house) ? state.house : houses[0];
    const list = F.map((f, i) => [f, i]).filter(([f]) => f.a === h);
    const idx = state.scheme != null && F[state.scheme] && F[state.scheme].a === h ? state.scheme : list[0][1];
    const f = F[idx];
    const rsOf = (t) => (byT.get(t) || {}).rs ?? -1, byRs = (a, b) => rsOf(b) - rsOf(a);
    const chip = (t, c) => `<button type="button" class="chip" data-open="${esc(t)}">${esc(t)}${c != null ? ` <small class="${cls(c)}">${sgn(c)}</small>` : ""}</button>`;
    const blk = (title, items, fn, tone) => `<div class="ff-blk"><h4 class="${tone}">${title} <small>${items.length}</small></h4><div class="ff-chips">${items.length ? items.slice(0, 80).map(fn).join("") : '<span class="caption">None</span>'}</div></div>`;
    return `<p class="ff-help">Pick a fund house and a scheme to see what it bought and sold in ${monthName(funds.month)}.</p>
      <div class="ff-pick"><label class="field">Fund house<select id="ffHouse">${houses.map((x) => `<option ${x === h ? "selected" : ""}>${esc(x)}</option>`).join("")}</select></label>
      <label class="field">Scheme<select id="ffScheme">${list.map(([x, i]) => `<option value="${i}" ${i === idx ? "selected" : ""}>${esc(x.n)}</option>`).join("")}</select></label></div>
      <p class="caption">${esc(f.n)} holds ${f.h} stocks.${f.cmp ? "" : " Not in last month's file, so there are no changes to compare yet."}</p>
      ${blk("New buys", [...f.new].sort(byRs), (t) => chip(t), "pos")}${blk("Added to", f.add, ([t, c]) => chip(t, c), "pos")}${blk("Trimmed", f.trim, ([t, c]) => chip(t, c), "neg")}${blk("Sold out", [...f.exit].sort(byRs), (t) => chip(t), "neg")}`;
  }
  async function render() {
    renderTabs();
    const tab = TABS.find((t) => t.id === state.tab);
    $("#ffOpts").hidden = !tab.test;
    $("#ffLiq").setAttribute("aria-pressed", String(state.liq));
    $$("#ffCaps button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.cap === state.cap)));
    $("#ffBody").innerHTML = tab.test ? renderList(tab) : tab.id === "sectors" ? renderSectors() : await renderFunds();
    if (tab.id === "sectors" && state.hiSec) { const el = $(`.ff-sec.hi`); if (el) el.scrollIntoView({ block: "center", behavior: "smooth" }); }
  }

  // ---------- one stock: what each fund house did ----------
  const modal = $("#ffModal"), box = $("#ffModalBox");
  function didLabel(x) { // x = [house, schemes, qty, cmpQty, prevQty, new, exit, added, trimmed, maxPct]
    if (x[3] == null) return ["Holds (no comparison yet)", ""];
    if (x[4] === 0 && x[3] > 0) return ["Bought (new)", "pos"];
    if (x[3] === 0 && x[4] > 0) return [x[1] ? "Sold out (in compared schemes)" : "Sold out", "neg"];
    const c = (x[3] / x[4] - 1) * 100;
    if (c >= 2) return [`Added ${sgn(c)}`, "pos"];
    if (c <= -2) return [`Trimmed ${sgn(c)}`, "neg"];
    return ["Held steady", ""];
  }
  async function openStock(t) {
    const x = rows.find((y) => y.r.ticker === t);
    const r = byT.get(t);
    if (!r) return;
    const houses = (amc.rows[t] || []).slice().sort((a, b) => (b[2] + b[4]) - (a[2] + a[4]));
    try { detail = detail || await json("data/IN-mf-detail.json"); } catch (e) { detail = { schemes: [], rows: {} }; }
    const det = detail.rows[t] || [], S = detail.schemes;
    const m = x ? x.m : null;
    const schemeLines = (hname) => det.filter((d) => S[d[0]] && S[d[0]][1] === hname).map((d) => {
      const ch = d[3] == null ? "" : d[3] === -1 ? '<span class="pill pos">New</span>' : d[1] === 0 ? '<span class="pill neg">Sold out</span>' : d[3] > 0 ? `<span class="${cls(d[1] - d[3])}">${sgn((d[1] / d[3] - 1) * 100)}</span>` : "";
      return `<li><span>${esc(S[d[0]][0])}</span><span>${d[1] ? qtyFmt(d[1]) + " sh · " + nf(d[2], 2) + "% of scheme" : ""} ${ch}</span></li>`;
    }).join("");
    box.innerHTML = `<div class="modal-head"><div><h3 id="ffModalTitle">${esc(t)} <small class="muted">${esc(r.name || "")}</small></h3>
        <p>₹${nf(r.price, 2)} · ${m ? `<span class="ff-chart ${m.chartTone}">${m.chart}</span>` : ""}</p></div>
        <button class="btn icon ghost" type="button" data-close aria-label="Close">✕</button></div>
      <div class="modal-body">
      ${m ? `<div class="ff-kpis">
        <div><b>${scorePill(m.score)}</b><span>fund score</span></div>
        <div><b>${m.houses}</b><span>fund houses hold it</span></div>
        <div><b><span class="pos">▲${m.hb}</span> <span class="neg">▼${m.hs}</span></b><span>houses ▲ bought ▼ sold</span></div>
        <div><b class="${cls(m.chg)}">${sgn(m.chg)}</b><span>shares held, 1M</span></div>
        <div><b>${m.stake == null ? "--" : nf(m.stake, 2) + "%"}</b><span>owned by funds</span></div>
        <div><b class="${cls(m.flow)}">${crore(m.flow)}</b><span>net bought</span></div></div>
        <p class="ff-read">${readOut(m, r)}</p>` : `<p>None of the tracked schemes held ${esc(t)} at the end of ${monthName(mf.month)}.</p>`}
      ${houses.length ? `<h4 class="ff-h4">What each fund house did in ${monthName(mf.month)}</h4>
      ${(() => { const one = (h) => { const [lab, tone] = didLabel(h); const name = H[h[0]]; const sl = schemeLines(name);
        return `<details class="ff-house"><summary><b>${esc(name)}</b><span class="ff-did ${tone}">${lab}</span>
          <span class="ff-hq">${h[2] ? qtyFmt(h[2]) + " shares" : "0 shares"}${h[4] != null && h[4] !== h[2] ? ` <small class="muted">(was ${qtyFmt(h[4])})</small>` : ""}</span>
          <span class="ff-hs">${h[1]} scheme${h[1] === 1 ? "" : "s"}${h[9] ? ` · up to ${nf(h[9], 2)}% of a scheme` : ""}${h[5] ? ` · ${h[5]} new` : ""}${h[6] ? ` · ${h[6]} sold out` : ""}</span></summary>
          ${sl ? `<ul>${sl}</ul>` : '<p class="caption">Scheme details are listed for the 30 largest holders only.</p>'}</details>`; };
        const grp = { pos: [], neg: [], "": [] }; houses.forEach((h) => grp[didLabel(h)[1]].push(h));
        return [["pos", "Bought"], ["neg", "Sold"]].map(([k, lab]) => grp[k].length ? `<h5 class="ff-grp ${k}">${lab} (${grp[k].length})</h5><div class="ff-houses">${grp[k].map(one).join("")}</div>` : "").join("")
          + (grp[""].length ? `<details class="ff-steady"><summary>Held steady (${grp[""].length})</summary><div class="ff-houses">${grp[""].map(one).join("")}</div></details>` : ""); })()}` : ""}
      <p class="caption">Changes only count schemes that appear in both months' files. Values use today's price.</p>
      </div><div class="modal-foot"><a class="btn primary" href="screener.html?stock=${encodeURIComponent(t)}">Open chart and checklist</a></div>`;
    modal.hidden = false;
    $("[data-close]", box).focus();
  }
  function readOut(m, r) {
    const bits = [];
    if (m.hb > m.hs) bits.push(`More fund houses bought (${m.hb}) than sold (${m.hs}).`);
    else if (m.hs > m.hb) bits.push(`More fund houses sold (${m.hs}) than bought (${m.hb}).`);
    else bits.push("Fund houses were split or steady.");
    if (m.new >= 2) bits.push(`${m.new} schemes bought it for the first time.`);
    if (m.maxPct >= 3) bits.push(`At least one scheme has a big bet on it (${nf(m.maxPct, 1)}% of the scheme).`);
    if (m.stake != null && m.stake >= 15) bits.push(`Funds already own ${nf(m.stake, 1)}% of the company, so it is crowded.`);
    if (m.px != null && m.chg != null) {
      if (m.chg >= 3 && m.px <= 0) bits.push("Funds added while the price fell that month.");
      if (m.chg <= -3 && m.px >= 3) bits.push("Funds sold while the price rose that month, a warning sign.");
    }
    bits.push(m.kind ? `Today the chart fits the ${m.kind === "pull" ? "pullback" : "breakout"} rules.` : r.stage2 >= 6 ? "Today the chart is in an uptrend but is not a setup yet." : "Today the chart is not in a strong uptrend.");
    return bits.join(" ");
  }
  const close = () => { modal.hidden = true; };

  // ---------- events ----------
  document.addEventListener("click", (e) => {
    const t = e.target;
    if (t.closest("[data-close]") || t === modal) return close();
    const tab = t.closest("[data-tab]"); if (tab) { state.tab = tab.dataset.tab; state.sort = null; state.limit = 50; state.hiSec = null; store.set("ff-tab", state.tab); return render(); }
    const sc = t.closest("[data-sec]"); if (sc) { state.tab = "sectors"; state.hiSec = sc.dataset.sec; render(); $("#ffTabs").scrollIntoView({ block: "start", behavior: "smooth" }); return; }
    if (t.closest("[data-how]")) { e.preventDefault(); $("#ffHow").open = true; $("#ffHow").scrollIntoView({ behavior: "smooth" }); return; }
    if (t.id === "ffLiq") { state.liq = !state.liq; store.set("ff-liq", state.liq); state.limit = 50; return render(); }
    if (t.id === "ffMore") { state.limit += 50; return render(); }
    if (t.id === "ffCopy") return copyText(lastList.map((x) => "NSE:" + x.r.ticker).join(","), `${lastList.length} tickers copied (TradingView format)`);
    if (t.id === "ffXls") return exportList();
    const sg = t.closest("[data-sug]"); if (sg) { hideSug(); look.value = sg.dataset.sug; return openStock(sg.dataset.sug); }
    const cap = t.closest("[data-cap]"); if (cap) { state.cap = cap.dataset.cap; state.limit = 50; store.set("ff-cap", state.cap); return render(); }
    if (!t.closest(".ff-look")) hideSug();
    const so = t.closest("[data-sort]"); if (so) { const k = so.dataset.sort; state.dir = state.sort === k ? -state.dir : -1; state.sort = k; return render(); }
    const op = t.closest("[data-open]"); if (op && !t.closest("a")) return openStock(op.dataset.open);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !modal.hidden) return close();
    if (e.key === "Enter" && e.target.matches("tr[data-open]")) openStock(e.target.dataset.open);
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "ffHouse") { state.house = e.target.value; state.scheme = null; render(); }
    if (e.target.id === "ffScheme") { state.scheme = +e.target.value; render(); }
  });
  const look = $("#ffLook");
  const sug = $("#ffSug");
  function hideSug() { sug.hidden = true; look.setAttribute("aria-expanded", "false"); }
  function matches(q) {
    q = q.trim().toUpperCase(); if (!q) return [];
    const a = rows.filter((x) => x.r.ticker.startsWith(q)), b = rows.filter((x) => !x.r.ticker.startsWith(q) && ((x.r.name || "").toUpperCase().includes(q) || x.r.ticker.includes(q)));
    return [...a.sort((x, y) => x.r.ticker.length - y.r.ticker.length), ...b].slice(0, 8);
  }
  look.addEventListener("input", () => {
    const m = matches(look.value);
    sug.innerHTML = m.map((x) => `<button type="button" role="option" data-sug="${esc(x.r.ticker)}"><span class="t">${esc(x.r.ticker)}</span><span>${esc(x.r.name || "")}</span></button>`).join("");
    sug.hidden = !m.length; look.setAttribute("aria-expanded", String(!!m.length));
  });
  look.addEventListener("keydown", (e) => {
    const bs = $$("button", sug); if (sug.hidden || !bs.length) return;
    let i = bs.findIndex((b) => b.classList.contains("hl"));
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); i = e.key === "ArrowDown" ? Math.min(bs.length - 1, i + 1) : Math.max(0, i - 1); bs.forEach((b, j) => b.classList.toggle("hl", j === i)); }
    else if (e.key === "Enter" && i >= 0) { e.preventDefault(); bs[i].click(); }
    else if (e.key === "Escape") hideSug();
  });
  function toast(msg) { const d = document.createElement("div"); d.className = "toast"; d.textContent = msg; document.body.appendChild(d); setTimeout(() => d.remove(), 1800); }
  async function copyText(text, msg) { try { await navigator.clipboard.writeText(text); toast(msg); } catch (e) { prompt("Copy:", text); } }
  let xlsxP = null;
  const loadXLSX = () => window.XLSX ? Promise.resolve(window.XLSX) : (xlsxP = xlsxP || new Promise((res, rej) => { const sc = document.createElement("script"); sc.src = "https://cdnjs.cloudflare.com/ajax/libs/xlsx/0.18.5/xlsx.full.min.js"; sc.onload = () => res(window.XLSX); sc.onerror = () => { xlsxP = null; rej(new Error("xlsx")); }; document.head.appendChild(sc); }));
  async function exportList() {
    const tab = TABS.find((t) => t.id === state.tab);
    const aoa = [["Ticker", "Company", "Cap", "Sector", "Fund score", "Chart today", "Houses bought", "Houses sold", "Houses holding", "Shares held 1M %", "Net bought (Rs Cr)", "Funds own %", "Price that month %", "Price (Rs)"],
      ...lastList.map(({ r, m }) => [r.ticker, r.name || "", r.cap || "", r.sector || "", m.score, m.chart, m.hb, m.hs, m.houses, m.chg == null ? "" : +m.chg.toFixed(2), +m.flow.toFixed(1), m.stake ?? "", m.px == null ? "" : +m.px.toFixed(2), r.price])];
    const name = `kestrel-funds-${tab ? tab.id : "list"}-${mf.month}`;
    try { const X = await loadXLSX(); const wb = X.utils.book_new(); X.utils.book_append_sheet(wb, X.utils.aoa_to_sheet(aoa), "Kestrel"); X.writeFile(wb, name + ".xlsx"); toast("Excel file downloaded"); }
    catch (e) {
      const csv = aoa.map((r) => r.map((v) => { const c = String(v ?? ""); return /[",\n]/.test(c) ? '"' + c.replace(/"/g, '""') + '"' : c; }).join(",")).join("\n");
      const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); a.download = name + ".csv"; document.body.appendChild(a); a.click(); a.remove(); toast("Saved as CSV");
    }
  }
  $("#ffLookForm").addEventListener("submit", (e) => {
    e.preventDefault(); hideSug();
    const q = look.value.trim().toUpperCase();
    const hit = byT.get(q) ? q : (rows.find((x) => (x.r.name || "").toUpperCase().includes(q)) || {}).r?.ticker;
    if (hit) openStock(hit); else look.setCustomValidity("No stock found"), look.reportValidity(), setTimeout(() => look.setCustomValidity(""), 1500);
  });
  await render();
  const q = new URLSearchParams(location.search).get("stock"); if (q && byT.get(q)) openStock(q);
})();
