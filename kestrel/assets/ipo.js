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
    const who = c.who && (c.who.fii || c.who.dii || c.who.mf) ? `<div class="ipo-who"><small>Who is bidding in the QIB portion</small>
        <div class="ipo-stack">${[["fii", "Foreign funds"], ["mf", "Mutual funds"], ["dii", "Banks & insurers"], ["qibo", "Other QIBs"]].map(([k, l]) => c.who[k] ? `<i class="w-${k}" style="width:${c.who[k]}%" title="${l}: ${c.who[k]}%"></i>` : "").join("")}</div>
        <div class="ipo-legend">${[["fii", "Foreign funds"], ["mf", "Mutual funds"], ["dii", "Banks & insurers"], ["qibo", "Other QIBs"]].map(([k, l]) => c.who[k] ? `<span><i class="w-${k}"></i>${l} ${c.who[k]}%</span>` : "").join("")}</div></div>` : "";
    const trail = c.trail && c.trail.length > 1 ? `<details class="ipo-more"><summary>Demand day by day</summary><table class="grid mini-t"><thead><tr class="cols"><th class="l">Day</th>${c.sme ? "" : "<th>QIB</th><th>Big HNI</th><th>Small HNI</th><th>Retail</th>"}<th>Total</th></tr></thead><tbody>${c.trail.map((t) => `<tr><td class="l">${dt(t.d)}</td>${c.sme ? "" : `<td>${xs(t.qib)}</td><td>${xs(t.bnii)}</td><td>${xs(t.snii)}</td><td>${xs(t.rii)}</td>`}<td>${xs(t.tot)}</td></tr>`).join("")}</tbody></table></details>` : "";
    const b = bucketFor(c);
    const past = b && b[0] && b[0].median != null ? `<div class="ipo-past"><b>History, not a forecast:</b> ${b[0].n} ${b[2]} IPOs in the last two years had ${b[1]} of ${esc(b[0].label)}. Their median listing-day gain was <b class="${cls(b[0].median)}">${pct(b[0].median)}</b>, and ${b[0].pos}% closed the listing day above the issue price.</div>` : "";
    return `<article class="ipo-card">
      <header><div><h3>${esc(c.company.replace(/ Limited$/i, ""))}</h3><div class="ipo-sub">${board(c)}<span class="caption">${esc(c.symbol)}${c.type ? " · " + esc(c.type) : ""}</span></div></div>${closing}</header>
      <div class="ipo-facts"><div><small>Price band</small><b>₹${nf(c.bandLo)}${c.bandHi !== c.bandLo ? "–" + nf(c.bandHi) : ""}</b></div><div><small>Lot</small><b>${c.lot ? nf(c.lot) + " sh" : "--"}</b>${c.minAmt ? `<span>₹${nf(c.minAmt)}</span>` : ""}</div><div title="Shares open for bidding, at the top of the band. Excludes the part already given to anchor investors."><small>On offer</small><b>${c.sizeCr ? "₹" + nf(c.sizeCr, 0) + " Cr" : "--"}</b></div></div>
      <ol class="ipo-steps">${stepHtml}</ol>
      ${c.x.tot != null || c.xAll != null ? `<div class="ipo-demand"><small>${c.phase === "closed" ? "Final demand" : "Demand so far"}, in times the shares on offer${c.sme ? " (SMEs report the total only)" : " · big HNIs bid over ₹10 L, small ₹2–10 L, retail up to ₹2 L"}</small>${rows}${tot}</div>` : `<p class="caption">Bidding hasn't started.</p>`}
      ${who}${past}${trail}
      <details class="ipo-more"><summary>Issue details</summary><dl>${c.sizeText ? `<dt>Issue</dt><dd>${esc(c.sizeText)}</dd>` : ""}${c.lead ? `<dt>Lead managers</dt><dd>${esc(c.lead)}</dd>` : ""}${c.empDiscount ? `<dt>Employee discount</dt><dd>${esc(c.empDiscount)}</dd>` : ""}${c.rhp ? `<dt>Prospectus</dt><dd><a href="${esc(c.rhp)}" rel="noopener" target="_blank">Red herring prospectus (NSE)</a></dd>` : ""}</dl></details>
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
      <h3 class="ipo-h">Mainboard: listing-day gain by institutional (QIB) demand</h3>${histTable(h.main.byQib, "QIB demand")}
      <h3 class="ipo-h">SME: listing-day gain by total demand</h3>${histTable(h.sme.byTot, "Total demand")}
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
    return `<li class="ipo-li"><a href="screener.html?stock=${encodeURIComponent(x.symbol)}">
        <span class="l"><small>${esc(x.company.replace(/ Limited$/i, ""))}</small><b>${esc(x.symbol)}${x.sme ? ' <i class="sme">SME</i>' : ""}</b><span>Issue ₹${nf(x.price)} · ${x.sme ? "total " + xs(x.totX) : "QIB " + xs(x.qibX)}</span></span>
        <span class="r"><em class="${x.gain >= 0 ? "st-gain" : "st-loss"}">${pct(x.gain)}</em><span>Listed ${dt(x.listed)}</span><small>open ${pct(x.gainOpen)}</small></span>
      </a></li>`;
  }

  function render() {
    if (!J) return;
    const ongoing = J.ongoing || J.open || [];
    const counts = { ongoing: ongoing.length, upcoming: J.upcoming.length, past: J.history.recent.length };
    $("#ipoTabs").innerHTML = [["ongoing", "Ongoing"], ["upcoming", "Upcoming"], ["past", "Past"]]
      .map(([k, l]) => `<button type="button" class="chip" role="tab" data-tab="${k}" aria-selected="${tab === k}" aria-pressed="${tab === k}">${l} <small>${counts[k]}</small></button>`).join("");
    const body = $("#ipoBody");
    if (tab === "ongoing") body.innerHTML = ongoing.length ? `<ul class="ipo-list">${ongoing.map(row).join("")}</ul><p class="caption">Tap an IPO for demand by category, who is bidding, dates and how similar IPOs listed. Allotment and listing dates follow SEBI's T+3 timeline; holidays can move them.</p>` : `<p class="caption">No IPOs are open or waiting to list on NSE right now.</p>`;
    else if (tab === "upcoming") body.innerHTML = J.upcoming.length ? `<ul class="ipo-list">${J.upcoming.map(row).join("")}</ul>` : `<p class="caption">No upcoming NSE issues have been announced yet. NSE usually lists an IPO a few days before it opens.</p>`;
    else body.innerHTML = (J.history.recent.length ? `<ul class="ipo-list">${J.history.recent.map(pastRow).join("")}</ul><p class="caption">Gain = listing-day close against the issue price; "open" is the listing-day opening price. Last 75 days.</p>` : `<p class="caption">No listings in the last 75 days.</p>`)
      + `<h2 class="ipo-h2">How IPOs listed</h2>` + historyHtml();
  }

  document.addEventListener("click", (e) => {
    const r = e.target.closest("[data-row]");
    if (r) { const k = r.dataset.row; opened.has(k) ? opened.delete(k) : opened.add(k); render(); return; }
  });
  document.addEventListener("click", (e) => { const t = e.target.closest("[data-tab]"); if (t) { tab = t.dataset.tab; render(); } });
  fetch("data/IN-ipo.json", { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error(); return r.json(); }).then((j) => {
    J = j;
    const g = new Date(j.generated);
    $("#ipoDate").textContent = "updated " + g.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }) + " IST";
    const on = (j.ongoing || j.open || []), o = on.filter((c) => c.phase !== "closed").length, w = on.length - o;
    $("#ipoCover").textContent = (o ? `${o} IPO${o > 1 ? "s" : ""} open for bidding` : "No IPOs open for bidding") + (w ? `, ${w} waiting to list.` : ".") + " See who is bidding, when they list, and how past IPOs with similar demand did.";
    if (!on.length) tab = j.upcoming.length ? "upcoming" : "past";
    render();
  }).catch(() => { $("#ipoBody").innerHTML = `<p class="caption">IPO data isn't available yet. It is refreshed a few times each weekday.</p>`; });
})();
