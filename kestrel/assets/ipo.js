/* Kestrel · IPO desk: open and upcoming NSE issues, demand by category, recent listings and history.
   Facts from NSE only. No grey-market premium (GMP) and no forecasts. */
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const nf = (v, d = 0) => v == null ? "--" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const pct = (v, d = 1) => v == null ? "--" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(d) + "%";
  const cls = (v) => v > 0 ? "pos" : v < 0 ? "neg" : "";
  const dt = (iso, y) => iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-GB", y ? { day: "numeric", month: "short", year: "numeric" } : { day: "numeric", month: "short" }) : "--";
  const xs = (v) => v == null ? "--" : (v >= 100 ? nf(v, 0) : v >= 10 ? nf(v, 1) : nf(v, 2)) + "x";
  const today = new Date(new Date().toLocaleString("en-US", { timeZone: "Asia/Kolkata" })).toISOString().slice(0, 10);
  const CAT = [["qib", "Institutions", "Mutual funds, insurers, banks and foreign funds. Usually the most informed money."],
    ["bnii", "Big HNIs", "Wealthy individuals and companies bidding more than ₹10 lakh."],
    ["snii", "Small HNIs", "Individuals bidding ₹2 lakh to ₹10 lakh."],
    ["rii", "Retail", "Individual investors bidding up to ₹2 lakh."],
    ["emp", "Employees", "The company's own employees."]];
  let J = null, tab = "ongoing";
  const opened = new Set();

  function bar(v) {
    if (v == null) return `<span class="ipo-bar"><i style="width:0"></i></span>`;
    const w = Math.min(100, Math.log10(1 + v) / Math.log10(301) * 100);   // log scale up to 300x
    return `<span class="ipo-bar ${v >= 1 ? "full" : ""}"><i style="width:${w.toFixed(1)}%"></i></span>`;
  }
  const board = (c) => `<span class="pill ${c.sme ? "amber" : "brand"} soft">${c.sme ? "SME" : "Mainboard"}</span>`;

  function bucketFor(c) {
    const h = J.history; if (!h) return null;
    if (c.sme) { const v = c.x.tot; if (v == null) return null; return [h.sme.byTot.find((b, i) => v < [10, 50, 200, 1e9][i]), "total demand", "SME"]; }
    const v = c.x.qib; if (v == null) return null;
    return [h.main.byQib.find((b, i) => v < [1, 10, 50, 100, 1e9][i]), "institutional (QIB) demand", "mainboard"];
  }

  function card(c) {
    const closing = c.phase === "closed" ? `<span class="pill soft">Bidding closed</span>` : c.end === today ? `<span class="pill neg soft">Closes today</span>` : c.end ? `<span class="caption">Closes ${dt(c.end)}</span>` : "";
    const steps = [["Opens", c.start], ["Closes", c.end], ["Allotment*", c.allot], ["Listing*", c.listing]];
    const stepHtml = steps.map(([l, d]) => `<li class="${d && d < today ? "done" : d === today ? "now" : ""}"><b>${l}</b><span>${dt(d)}</span></li>`).join("");
    const rows = (c.sme ? [] : CAT).filter(([k]) => k !== "emp" || c.x.emp != null).map(([k, l, help]) => `<div class="ipo-row" title="${esc(help)}"><span>${l}</span>${bar(c.x[k])}<b>${xs(c.x[k])}</b></div>`).join("");
    const tot = `<div class="ipo-row tot"><span>Total</span>${bar(c.xAll || c.x.tot)}<b>${xs(c.xAll || c.x.tot)}</b></div>`;
    const named = c.who ? (c.who.fii || 0) + (c.who.dii || 0) + (c.who.mf || 0) : 0;   // "other QIBs" alone says little
    const who = named >= 40 ? `<div class="ipo-who"><small>Who is bidding in the QIB portion</small>
        <div class="ipo-stack">${[["fii", "Foreign funds"], ["mf", "Mutual funds"], ["dii", "Banks & insurers"], ["qibo", "Other QIBs"]].map(([k, l]) => c.who[k] ? `<i class="w-${k}" style="width:${c.who[k]}%" title="${l}: ${c.who[k]}%"></i>` : "").join("")}</div>
        <div class="ipo-legend">${[["fii", "Foreign funds"], ["mf", "Mutual funds"], ["dii", "Banks & insurers"], ["qibo", "Other QIBs"]].map(([k, l]) => c.who[k] ? `<span><i class="w-${k}"></i>${l} ${c.who[k]}%</span>` : "").join("")}</div></div>` : "";
    const trail = c.trail && c.trail.length > 1 ? `<details class="ipo-more"><summary>Demand day by day</summary><table class="grid mini-t"><thead><tr class="cols"><th class="l">Day</th>${c.sme ? "" : "<th>QIB</th><th>Big HNI</th><th>Small HNI</th><th>Retail</th>"}<th>Total</th></tr></thead><tbody>${c.trail.map((t) => `<tr><td class="l">${dt(t.d)}</td>${c.sme ? "" : `<td>${xs(t.qib)}</td><td>${xs(t.bnii)}</td><td>${xs(t.snii)}</td><td>${xs(t.rii)}</td>`}<td>${xs(t.tot)}</td></tr>`).join("")}</tbody></table></details>` : "";
    const b = bucketFor(c);
    const past = b && b[0] && b[0].median != null ? `<div class="ipo-past"><b>History, not a forecast:</b> ${b[0].n} ${b[2]} IPOs in the last two years had ${b[1]} of ${esc(b[0].label)}. Their median listing-day gain was <b class="${cls(b[0].median)}">${pct(b[0].median)}</b>, and ${b[0].pos}% closed the listing day above the issue price.</div>` : "";
    const allot = c.phase === "closed" && c.allotLink && /^https:\/\//.test(c.allotLink) ? `<a class="ipo-allot" href="${esc(c.allotLink)}" target="_blank" rel="noopener">Check your allotment${c.registrar ? " with " + esc(c.registrar.replace(/ (Private )?Limited$/i, "")) : ""} →</a>` : "";
    return `<article class="ipo-card">
      <header><div><h3>${esc(c.company.replace(/ Limited$/i, ""))}</h3><div class="ipo-sub">${board(c)}<span class="caption">${esc(c.symbol)}${c.type ? " · " + esc(c.type) : ""}</span></div></div>${closing}</header>
      ${c.x.tot != null || c.xAll != null ? `<div class="ipo-demand"><small>${c.phase === "closed" ? "Final demand" : "Demand so far"}, in times the shares on offer${c.sme ? " (SMEs report the total only)" : " · big HNIs bid over ₹10 L, small ₹2–10 L, retail up to ₹2 L"}</small>${rows}${tot}</div>` : `<p class="caption">Bidding hasn't started.</p>`}
      ${who}${past}${allot}
      <div class="ipo-facts"><div><small>Price band</small><b>₹${nf(c.bandLo)}${c.bandHi !== c.bandLo ? "–" + nf(c.bandHi) : ""}</b></div><div><small>Lot</small><b>${c.lot ? nf(c.lot) + " sh" : "--"}</b>${c.minAmt ? `<span>₹${nf(c.minAmt)}</span>` : ""}</div><div title="Shares open for bidding, at the top of the band. Excludes the part already given to anchor investors."><small>On offer</small><b>${c.sizeCr ? "₹" + nf(c.sizeCr, 0) + " Cr" : "--"}</b></div></div>
      <ol class="ipo-steps">${stepHtml}</ol>
      ${trail}
      <details class="ipo-more"><summary>Issue details</summary><dl>${c.sizeText ? `<dt>Issue</dt><dd>${esc(c.sizeText)}</dd>` : ""}${c.lead ? `<dt>Lead managers</dt><dd>${esc(c.lead)}</dd>` : ""}${c.registrar ? `<dt>Registrar</dt><dd>${esc(c.registrar)}</dd>` : ""}${c.empDiscount ? `<dt>Employee discount</dt><dd>${esc(c.empDiscount)}</dd>` : ""}${c.rhp ? `<dt>Prospectus</dt><dd><a href="${esc(c.rhp)}" rel="noopener" target="_blank">Red herring prospectus (NSE)</a></dd>` : ""}</dl></details>
    </article>`;
  }

  function recentHtml() {
    const r = J.history.recent;
    if (!r.length) return `<p class="caption">No listings in the last 75 days.</p>`;
    return `<div class="table-wrap"><table class="grid ipo-t"><thead><tr class="cols"><th class="l">IPO</th><th>Listed</th><th>Issue price</th><th>Listing open</th><th>Listing-day close</th><th>QIB demand</th><th>Total demand</th></tr></thead><tbody>
      ${r.map((x) => `<tr><td class="l"><b>${esc(x.company.replace(/ Limited$/i, ""))}</b> ${x.sme ? '<span class="pill amber soft">SME</span>' : ""}</td><td>${dt(x.listed)}</td><td>₹${nf(x.price)}</td><td class="${cls(x.gainOpen)}">${pct(x.gainOpen)}</td><td class="${cls(x.gain)}"><b>${pct(x.gain)}</b></td><td>${x.sme ? "--" : xs(x.qibX)}</td><td>${xs(x.totX)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function histTable(rows, head) {
    return `<div class="table-wrap"><table class="grid ipo-t"><thead><tr class="cols"><th class="l">${head}</th><th>IPOs</th><th>Median gain</th><th>Middle half</th><th>Closed higher</th></tr></thead><tbody>
      ${rows.map((b) => `<tr><td class="l">${esc(b.label)}</td><td>${b.n}</td><td class="${cls(b.median)}"><b>${b.median == null ? "--" : pct(b.median)}</b></td><td>${b.q1 == null ? "--" : pct(b.q1, 0) + " to " + pct(b.q3, 0)}</td><td>${b.pos == null ? "--" : b.pos + "%"}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function historyHtml() {
    const h = J.history, m = h.main.mood, s = h.sme.mood;
    return `<div class="ipo-mood">
        <div class="sc-kpi"><small>Last 10 mainboard listings</small><b class="${cls(m && m.avg)}">${m ? pct(m.avg) : "--"}</b><span>${m ? `average listing-day gain · ${m.pos} of ${m.n} closed higher` : ""}</span></div>
        <div class="sc-kpi"><small>Last 10 SME listings</small><b class="${cls(s && s.avg)}">${s ? pct(s.avg) : "--"}</b><span>${s ? `average listing-day gain · ${s.pos} of ${s.n} closed higher` : ""}</span></div>
        <div class="sc-kpi"><small>Mainboard, last 2 years</small><b>${h.main.n}</b><span>median ${pct(h.main.median)} · ${h.main.pos}% closed higher</span></div>
      </div>
      <h3 class="ipo-h">Mainboard: listing-day gain by institutional (QIB) demand</h3>${reading(h.main.byQib, "QIB demand")}${histTable(h.main.byQib, "QIB demand")}
      <h3 class="ipo-h">SME: listing-day gain by total demand</h3>${reading(h.sme.byTot, "total demand")}${histTable(h.sme.byTot, "Total demand")}
      <p class="caption">Listing-day gain = listing-day close against the issue price. Issues that closed since ${dt(h.since, true)}. Strong demand has gone with better listings, but there are big losers in every row: check the middle-half range.</p>`;
  }

  const dRange = (a, b) => a && b ? (a.slice(0, 7) === b.slice(0, 7) ? new Date(a + "T00:00:00").getDate() + " – " + dt(b) : dt(a) + " – " + dt(b)) : a ? "from " + dt(a) : "Dates soon";
  function status(c) {
    if (c.phase === "closed") return ["Closed", "st-closed", c.listing ? "Lists " + dt(c.listing) : ""];
    if (c.phase === "open") return [c.end === today ? "Closes today" : "Open", "st-open", ""];
    return ["Upcoming", "st-up", ""];
  }
  function row(c) {
    const [st, sc, sub] = status(c), on = opened.has(c.symbol);
    const band = c.bandLo ? `₹${nf(c.bandLo)}${c.bandHi !== c.bandLo ? " – ₹" + nf(c.bandHi) : ""}` : "Price band soon";
    return `<li class="ipo-li${on ? " on" : ""}"><button type="button" data-row="${esc(c.symbol)}" aria-expanded="${on}">
        <span class="l"><small>${esc(c.company.replace(/ Limited$/i, ""))}</small><b>${esc(c.symbol)}${c.sme ? ' <i class="sme">SME</i>' : ""}</b><span>${band}</span></span>
        <span class="r"><em class="${sc}">${st}</em><span>${dRange(c.start, c.end)}</span>${sub ? `<small>${sub}</small>` : ""}</span>
      </button>${on ? `<div class="ipo-x">${card(c)}</div>` : ""}</li>`;
  }
  function pastRow(x) {
    const now = x.gainNow != null ? `<em class="${x.gainNow >= 0 ? "st-gain" : "st-loss"}">${pct(x.gainNow)}</em><small>now · listing day ${pct(x.gain)}</small>` : `<em class="${x.gain >= 0 ? "st-gain" : "st-loss"}">${pct(x.gain)}</em><small>listing day</small>`;
    return `<li class="ipo-li"><button type="button" data-past="${esc(x.symbol)}" aria-haspopup="dialog">
        <span class="l"><small>${esc(x.company.replace(/ Limited$/i, ""))}</small><b>${esc(x.symbol)}${x.sme ? ' <i class="sme">SME</i>' : ""}</b><span>Issue ₹${nf(x.price)} · listed ${dt(x.listed)}</span></span>
        <span class="r">${now}</span>
      </button></li>`;
  }

  // ---- a past IPO in a full-screen panel: chart since listing, demand, listing day, gain now ----
  function since(x) {
    const v = x.s || []; if (v.length < 2) return `<p class="caption">The price chart appears after a couple of trading days.</p>`;
    const W = Math.round(Math.max(300, Math.min(820, window.innerWidth - 64))), H = W < 500 ? 170 : 230, P = { l: 4, r: 86, t: 10, b: 20 };
    let lo = Math.min(x.price, ...v), hi = Math.max(x.price, ...v); const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
    const X = (i) => P.l + i / (v.length - 1) * (W - P.l - P.r), Y = (p) => P.t + (1 - (p - lo) / (hi - lo)) * (H - P.t - P.b);
    const c = v[v.length - 1] >= x.price ? "var(--pos)" : "var(--neg)";
    const far = Math.abs(Y(x.price) - Y(v[v.length - 1])) > 14;
    return `<svg class="ipo-since" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(x.symbol)} closing prices since listing">
      <line x1="${P.l}" x2="${W - P.r}" y1="${Y(x.price)}" y2="${Y(x.price)}" stroke="var(--border-strong)" stroke-dasharray="4 3"/>${far ? `<text x="${W - P.r + 6}" y="${Y(x.price) + 4}">Issue ₹${nf(x.price)}</text>` : ""}
      <polyline points="${v.map((p, i) => X(i).toFixed(1) + "," + Y(p).toFixed(1)).join(" ")}" fill="none" stroke="${c}" stroke-width="2" stroke-linejoin="round"/>
      <text x="${W - P.r + 6}" y="${Y(v[v.length - 1]) + 4}" fill="${c}" font-weight="700">₹${nf(v[v.length - 1])}</text>
      <text x="${P.l}" y="${H - 5}">${dt(x.sFrom)}</text><text x="${W - P.r}" y="${H - 5}" text-anchor="end">${dt(x.nowDate)}</text></svg>`;
  }
  let lastFocus = null;
  function openPast(sym) {
    const x = J.history.recent.find((r) => r.symbol === sym); if (!x) return;
    if ($("#ipoModal").hidden) lastFocus = document.activeElement;
    const kv = (l, v, c) => `<div><small>${l}</small><b class="${c || ""}">${v}</b></div>`;
    $("#ipoModalBox").innerHTML = `<div class="modal-head"><div><h3 id="ipoModalTitle">${esc(x.company.replace(/ Limited$/i, ""))} ${x.sme ? '<span class="pill amber soft">SME</span>' : '<span class="pill brand soft">Mainboard</span>'}</h3><p>${esc(x.symbol)} · listed ${dt(x.listed, true)}</p></div><button type="button" class="btn icon ghost" data-pclose aria-label="Close">✕</button></div>
      <div class="modal-body ipo-pb">
        <div class="ipo-facts">${kv("Issue price", "₹" + nf(x.price))}${kv("Gain now", x.gainNow != null ? pct(x.gainNow) : "--", cls(x.gainNow))}${kv("Last close", x.now != null ? "₹" + nf(x.now) + ` <span>${dt(x.nowDate)}</span>` : "--")}</div>
        ${since(x)}
        <div class="ipo-facts">${kv("Listing-day open", x.open != null ? "₹" + nf(x.open) + ` <span class="${cls(x.gainOpen)}">${pct(x.gainOpen)}</span>` : "--")}${kv("Listing-day close", x.close != null ? "₹" + nf(x.close) + ` <span class="${cls(x.gain)}">${pct(x.gain)}</span>` : "--")}${kv(x.sme ? "Total demand" : "QIB demand", x.sme ? xs(x.totX) : xs(x.qibX))}${x.sme ? "" : kv("Total demand", xs(x.totX))}</div>
        <p class="caption">Daily closing prices from NSE's end-of-day files. Gain now = last close against the issue price.</p>
      </div><div class="modal-foot"><button type="button" class="btn" data-pclose>Close</button></div>`;
    $("#ipoModal").hidden = false; document.body.classList.add("t-noscroll");
    setTimeout(() => $("#ipoModalBox [data-pclose]").focus(), 0);
  }
  function closePast() { $("#ipoModal").hidden = true; document.body.classList.remove("t-noscroll"); if (lastFocus && lastFocus.focus) lastFocus.focus(); }

  // Mainboard or SME: one choice for every list, remembered on this device.
  let pick = (() => { try { return localStorage.getItem("ipo-board") === "sme" ? "sme" : "main"; } catch (e) { return "main"; } })(), shown = 20;
  const onBoard = (x) => pick === "sme" ? !!x.sme : !x.sme;
  const boardChips = (all) => `<div class="ipo-boards" role="group" aria-label="Board">${[["main", "Mainboard"], ["sme", "SME"]].map(([k, l]) => `<button type="button" class="chip" data-board="${k}" aria-pressed="${pick === k}">${l} <small>${all.filter((x) => k === "sme" ? !!x.sme : !x.sme).length}</small></button>`).join("")}</div>`;
  const boardName = () => pick === "sme" ? "SME" : "mainboard";
  function pastHtml() {
    const all = J.history.recent, list = all.filter(onBoard);
    const chips = boardChips(all);
    if (!list.length) return chips + `<p class="caption">No ${boardName()} listings in the last 75 days.</p>`;
    return chips + `<ul class="ipo-list">${list.slice(0, shown).map(pastRow).join("")}</ul>`
      + (list.length > shown ? `<button type="button" class="btn ipo-moreb" data-more>Show more (${list.length - shown} left)</button>` : "")
      + `<p class="caption">Tap an IPO for its chart since listing. Gain now = last close against the issue price; listing day = listing-day close against it. Last 75 days.</p>`;
  }
  function reading(rows, what) {   // one plain line above a table
    const ok = rows.filter((b) => b.n >= 5 && b.median != null); if (ok.length < 2) return "";
    const lo = ok[0], hi = ok[ok.length - 1];
    return `<p class="ipo-read">IPOs with ${esc(hi.label.toLowerCase())} ${what}: median listing-day gain <b class="${cls(hi.median)}">${pct(hi.median)}</b>, ${hi.pos}% closed higher. With ${esc(lo.label.toLowerCase())}: median <b class="${cls(lo.median)}">${pct(lo.median)}</b>, ${lo.pos}% closed higher.</p>`;
  }

  function render() {
    if (!J) return;
    const ongoing = J.ongoing || J.open || [];
    const counts = { ongoing: ongoing.filter(onBoard).length, upcoming: J.upcoming.filter(onBoard).length, past: J.history.recent.filter(onBoard).length };
    const tabs = [["ongoing", "Ongoing"], ["upcoming", "Upcoming"], ["past", "Past"], ["stats", "Stats"]].filter(([k]) => k !== "upcoming" || J.upcoming.length);
    if (!tabs.some(([k]) => k === tab)) tab = "ongoing";
    $("#ipoTabs").innerHTML = tabs.map(([k, l]) => `<button type="button" class="chip" role="tab" data-tab="${k}" aria-selected="${tab === k}" aria-pressed="${tab === k}">${l}${counts[k] != null ? ` <small>${counts[k]}</small>` : ""}</button>`).join("");
    const body = $("#ipoBody");
    if (tab === "ongoing") {
      const mine = ongoing.filter(onBoard), op = mine.filter((c) => c.phase !== "closed"), wait = mine.filter((c) => c.phase === "closed");
      body.innerHTML = (ongoing.length ? boardChips(ongoing) : "") + (mine.length ? (op.length ? `<h2 class="ipo-h2">Open for bidding</h2><ul class="ipo-list">${op.map(row).join("")}</ul>` : "")
        + (wait.length ? `<h2 class="ipo-h2">Waiting to list</h2><ul class="ipo-list">${wait.map(row).join("")}</ul>` : "")
        + `<p class="caption">Tap an IPO for demand by category, who is bidding, dates and how similar IPOs listed. Allotment and listing dates follow SEBI's T+3 timeline; holidays can move them.${counts.upcoming ? "" : " No upcoming NSE issues have been announced yet."}</p>`
        : `<p class="caption">No ${boardName()} IPOs are open or waiting to list on NSE right now${counts.upcoming ? "" : ", and none have been announced yet"}.</p>`);
    } else if (tab === "upcoming") { const mine = J.upcoming.filter(onBoard); body.innerHTML = boardChips(J.upcoming) + (mine.length ? `<ul class="ipo-list">${mine.map(row).join("")}</ul>` : `<p class="caption">No upcoming ${boardName()} IPOs announced yet.</p>`); }
    else if (tab === "past") body.innerHTML = pastHtml();
    else body.innerHTML = historyHtml();
  }

  document.addEventListener("click", (e) => {
    const r = e.target.closest("[data-row]");
    if (r) { const k = r.dataset.row; opened.has(k) ? opened.delete(k) : opened.add(k); render(); return; }
    let el;
    if ((el = e.target.closest("[data-past]"))) { openPast(el.dataset.past); return; }
    if (e.target.closest("[data-pclose]") || e.target.id === "ipoModal") { closePast(); return; }
    if ((el = e.target.closest("[data-board]"))) { pick = el.dataset.board === "sme" ? "sme" : "main"; try { localStorage.setItem("ipo-board", pick); } catch (_) {} shown = 20; render(); return; }
    if (e.target.closest("[data-more]")) { shown += 20; render(); return; }
  });
  document.addEventListener("click", (e) => { const t = e.target.closest("[data-tab]"); if (t) { tab = t.dataset.tab; render(); } });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#ipoModal").hidden) closePast(); });
  fetch("data/IN-ipo.json", { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error(); return r.json(); }).then((j) => {
    J = j;
    const g = new Date(j.generated);
    $("#ipoDate").textContent = "· updated " + g.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }) + " IST";
    const on = (j.ongoing || j.open || []);
    if (!on.length) tab = j.upcoming.length ? "upcoming" : "past";
    render();
  }).catch(() => { $("#ipoBody").innerHTML = `<p class="caption">IPO data isn't available yet. It is refreshed a few times each weekday.</p>`; });
})();
