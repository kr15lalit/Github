/* Kestrel — Today's plan. Everything here is from the last close (end-of-day data), never live prices.
 * Charts and stock details open in a panel on this page; the Screener stays one link away. */
(async function () {
  "use strict";
  const D = Kestrel.data, K = Kestrel.rules, $ = (s) => document.querySelector(s), $$ = (s) => [...document.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const nf = (n, d = 1) => Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const sg = (n, d = 1) => (n > 0 ? "+" : n < 0 ? "−" : "") + nf(Math.abs(n), d) + "%";
  const pc = (n) => n >= 0 ? "pos-t" : "neg-t";
  const dShort = (iso) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  const N500 = new Set(["Nifty 50", "Next 50", "Midcap 150", "Smallcap 250"]);
  const LIST_TURN = 5 * 1e7; // ₹5 Cr: the quality floor for the breadth lists

  let d;
  try { d = await D.load("IN", "daily"); }
  catch (e) { $("#verdict").innerHTML = "<p>Couldn't load market data. Please refresh the page.</p>"; return; }
  const BR = d.breadth500 || d.breadth, B = Object.fromEntries(BR.map((b) => [b.key, b]));
  const byT = Object.fromEntries(d.rows.map((r) => [r.ticker, r]));
  const asOf = D.asOf(d);
  $("#kDate").hidden = false; $("#kDate").textContent = "Close of " + d.session.toLocaleDateString("en-IN", { day: "numeric", month: "short" }) + (d.provisional ? " · provisional" : "");
  $("#kDate").title = asOf.close + (asOf.updated ? " · " + asOf.updated : "");

  // ---- what this page is based on: the last close, never live prices ----
  const ist = new Date(Date.now() + (330 + new Date().getTimezoneOffset()) * 60000);
  const istDay = ist.toISOString().slice(0, 10), mins = ist.getHours() * 60 + ist.getMinutes(), wk = ist.getDay() > 0 && ist.getDay() < 6;
  const sessISO = D.fmtISO ? D.fmtISO(d.session) : d.session.toISOString().slice(0, 10);
  const closeLbl = d.session.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  const nextUpd = wk && sessISO < istDay ? (mins < 16 * 60 + 45 ? "next update after 4:45 PM today" : "today's update is due shortly") : "next update after 4:45 PM on the next trading day";
  const open = wk && sessISO < istDay && mins >= 9 * 60 + 15 && mins <= 15 * 60 + 30;
  const basis = `<p class="t-basis">Today's plan · based on the ${closeLbl} close · ${nextUpd}</p>`;
  if (open) {
    const bn = document.createElement("div"); bn.className = "t-open"; bn.setAttribute("role", "note");
    bn.innerHTML = `<b>Market is open.</b> Prices here are from the ${esc(closeLbl)} close; check the live price in your broker app before you act.`;
    $("#verdict").before(bn);
  }

  // ---- market verdict ----
  const mood = K.moodOf(d), M = d.mood && d.mood.now;
  const ICON = { red: '<path d="M12 3 2 20h20L12 3z"/><path d="M12 10v4M12 17h.01"/>', yellow: '<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/>', green: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>' };
  const e20v = M ? M.e20 : B.e20.value, e200v = M ? M.e200 : B.e200.value, fall = (M ? M.d20 : B.e20.delta) < 0 ? "falling" : "rising";
  const TXT = {
    red: ["Weak market: be careful", `Only ${nf(e20v)}% of Nifty 500 stocks are above their 20-day average and breadth is ${fall}. New swing trades are risky: trade small, or wait.`],
    yellow: ["Mixed market: be selective", `${nf(e200v)}% of Nifty 500 stocks are in long-term uptrends. Trade smaller and stick to the strongest stocks in the strongest sectors.`],
    green: ["Healthy market: good for swing trades", `${nf(e200v)}% of Nifty 500 stocks are in long-term uptrends, breadth is improving and the Nifty is above its 50-day average. Good setups can be acted on normally.`],
  };
  const NAME = { red: "Red", yellow: "Amber", green: "Green" };
  function whatChanges() {
    if (!M) return "";
    const two = " for 2 sessions in a row";
    if (mood === "green") {
      const w = [];
      if (M.e200 < 55) w.push("fewer than 50% of Nifty 500 stocks stay above their 200-day average");
      w.push("the Nifty closes below its 50-day average");
      w.push("India VIX jumps");
      return `Turns amber if ${w.slice(0, 2).join(" or ")}${two}.`;
    }
    if (mood === "yellow") {
      const need = [];
      if (M.e200 < 50) need.push(`over 50% of Nifty 500 stocks get back above their 200-day average (now ${nf(M.e200)}%)`);
      if (M.d200 < 0 || M.d20 < 0) need.push("the share above their 20- and 200-day averages rises over the week");
      if (!M.niftyUp) need.push("the Nifty closes above its 50-day average");
      if (M.vixSpike) need.push("India VIX calms down");
      return need.length ? `Turns green if ${need.slice(0, 2).join(" and ")}${two}.` : `Turns green if today's readings hold${two}.`;
    }
    const need = [];
    if (M.d200 < 0) need.push("the share of stocks above their 200-day average stops falling");
    if (M.e200 < 40) need.push(`it climbs back above 40% (now ${nf(M.e200)}%)`);
    return need.length ? `Turns amber once ${need.slice(0, 2).join(" and ")}${two}.` : `Turns amber if today's readings hold${two}.`;
  }
  const since = d.mood && d.mood.since ? `<span class="v-since">${NAME[mood]} since ${dShort(d.mood.since)}</span>` : "";
  const chg = whatChanges();
  $("#verdict").className = "verdict " + mood;
  $("#verdict").innerHTML = `${basis}<div class="vh"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[mood]}</svg><h1>${TXT[mood][0]}</h1>${since}</div>
    <p>${TXT[mood][1]}</p>${chg ? `<p class="v-next">${esc(chg)}</p>` : ""}`;

  // ---- 5-day line ----
  const spark5 = (v, up) => {
    if (!v || v.length < 2) return "";
    const lo = Math.min(...v), hi = Math.max(...v), sp = hi - lo || 1, W = 72, H = 24;
    const pts = v.map((x, i) => `${(i / (v.length - 1) * W).toFixed(1)},${(H - 2 - (x - lo) / sp * (H - 4)).toFixed(1)}`).join(" ");
    return `<svg class="sp5" viewBox="0 0 ${W} ${H}" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="${up ? "var(--pos)" : "var(--neg)"}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
  };
  const up5 = (r) => r.s5 && r.s5.length > 1 ? r.s5[r.s5.length - 1] >= r.s5[0] : r.chg >= 0;

  // ---- indices: the chart opens on this page ----
  $("#idx").innerHTML = (d.indices || []).map((x, i) => `<button type="button" data-idx="${i}" aria-label="Open the ${esc(x.name)} chart"><span>${esc(x.name)}</span><b>${nf(x.value, 0)}</b><small class="${pc(x.chg)}">${sg(x.chg, 2)}</small></button>`).join("");

  // ---- breadth: tap a card for the stocks behind the number ----
  const NAMES = { e20: "Above 20-day average", e200: "Above 200-day average", ad: "Advance / decline", hi52: "Near 52-week high" };
  const spark = (h, c) => { const v = h.slice(-40), lo = Math.min(...v), hi = Math.max(...v), sp = hi - lo || 1;
    return `<svg viewBox="0 0 150 28" preserveAspectRatio="none" aria-hidden="true"><polyline points="${v.map((x, i) => `${(i / (v.length - 1) * 150).toFixed(1)},${(26 - (x - lo) / sp * 24).toFixed(1)}`).join(" ")}" fill="none" stroke="${c}" stroke-width="1.8" vector-effect="non-scaling-stroke"/></svg>`; };
  const BKEYS = ["e20", "e200", "ad", "hi52"].filter((k) => B[k]);
  $("#breadth").innerHTML = BKEYS.map((k) => { const b = B[k], c = b.delta >= 0 ? "var(--pos)" : "var(--neg)";
    return `<button type="button" class="bstat" data-bkey="${k}" aria-expanded="false" aria-controls="brPanel"><span>${NAMES[k]}</span><b class="${b.delta >= 0 ? "pos-t" : "neg-t"}">${k === "ad" && b.value > 0 ? "+" : ""}${nf(b.value)}%</b><small>${b.delta >= 0 ? "+" : "−"}${nf(Math.abs(b.delta))} pts in 5 days</small>${spark(b.history, c)}</button>`; }).join("");
  $("#brScope").textContent = d.breadth500 ? "Nifty 500 stocks" : "All stocks";

  const pool = d.rows.filter((r) => N500.has(r.idx) && (r.turnover || 0) >= LIST_TURN && Math.abs(r.chg || 0) < 20); // ±20%+ in a day is usually a split or bonus
  const byRs = (a, b) => (b.rs || 0) - (a.rs || 0);
  const at = (v) => v >= 0 ? `${nf(v)}% above` : `${nf(-v)}% below`;
  const LISTS = {
    e20: () => [["", pool.filter((r) => r.emas && r.emas[20]).sort(byRs).slice(0, 10), (r) => at(r.from20) + " 20-day"]],
    e200: () => [["", pool.filter((r) => r.emas && r.emas[200]).sort(byRs).slice(0, 10), (r) => r.from200 != null ? at(r.from200) + " 200-day" : ""]],
    hi52: () => [["", pool.filter((r) => r.from52 != null && r.from52 >= -5).sort(byRs).slice(0, 10), (r) => r.from52 >= -0.5 ? "At the high" : `${nf(-r.from52)}% from high`]],
    ad: () => { const vol = (r) => r.volSpike != null ? `${nf(r.volSpike)}× volume` : "";
      return [["Top gainers", pool.filter((r) => r.chg > 0).sort((a, b) => b.chg - a.chg).slice(0, 5), vol],
              ["Top losers", pool.filter((r) => r.chg < 0).sort((a, b) => a.chg - b.chg).slice(0, 5), vol]]; },
  };
  const rowBtn = (r, metric) => `<button type="button" class="t-row" data-stock="${esc(r.ticker)}"><span class="id"><b>${esc(r.ticker)}</b><small>${esc(r.name)}</small></span>${spark5(r.s5, up5(r))}<span class="px"><b>₹${nf(r.price, r.price >= 1000 ? 0 : 1)}</b><small class="${pc(r.chg)}">${sg(r.chg)}</small></span><span class="mt">${esc(metric(r))}</span></button>`;
  function histChart(b, key) {
    const h = b.history || [], n = h.length; if (n < 2) return "";
    const W = 420, H = 130, P = { l: 4, r: 38, t: 8, b: 18 }, ref = key === "ad" ? 0 : 50;
    let lo = Math.min(ref, ...h), hi = Math.max(ref, ...h); const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
    const x = (i) => P.l + i / (n - 1) * (W - P.l - P.r), y = (v) => P.t + (1 - (v - lo) / (hi - lo)) * (H - P.t - P.b);
    const c = b.delta >= 0 ? "var(--pos)" : "var(--neg)";
    return `<svg class="t-hist" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(NAMES[key])}: last ${n} sessions">
      <line x1="${P.l}" x2="${W - P.r}" y1="${y(ref)}" y2="${y(ref)}" stroke="var(--border-strong)" stroke-dasharray="3 3"/>${Math.abs(y(ref) - y(h[n - 1])) > 12 ? `<text x="${W - P.r + 6}" y="${y(ref) + 4}">${ref}%</text>` : ""}
      <text x="${W - P.r + 6}" y="${y(h[n - 1]) + 4}" fill="${c}" font-weight="700">${nf(h[n - 1], 0)}%</text>
      <polyline points="${h.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}" fill="none" stroke="${c}" stroke-width="2" vector-effect="non-scaling-stroke"/>
      <text x="${P.l}" y="${H - 4}">${n} sessions ago</text><text x="${W - P.r}" y="${H - 4}" text-anchor="end">latest</text></svg>`;
  }
  let openKey = null;
  function showBreadth(key) {
    const panel = $("#brPanel");
    openKey = openKey === key ? null : key;
    $$("[data-bkey]").forEach((x) => x.setAttribute("aria-expanded", String(x.dataset.bkey === openKey)));
    if (!openKey) { panel.hidden = true; panel.innerHTML = ""; return; }
    const b = B[key], groups = LISTS[key]();
    panel.innerHTML = `<div class="t-ph"><b>${NAMES[key]}</b><button type="button" class="btn icon ghost" data-bclose aria-label="Close">✕</button></div>${histChart(b, key)}
      ${groups.map(([title, list, metric]) => `${title ? `<h3 class="t-gh">${title}</h3>` : ""}<div class="t-list">${list.length ? list.map((r) => rowBtn(r, metric)).join("") : `<p class="t-note">No stocks right now.</p>`}</div>`).join("")}`;
    panel.hidden = false;
  }

  // ---- strongest sectors: NSE sector indices, ranked against the Nifty 500 over 3 months ----
  const secLink = "screener.html?view=sectors";
  fetch("data/IN-sectoridx.json", { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error(); return r.json(); }).then((j) => {
    const rows = (j.rows || []).filter((x) => x.kind === "sector" && x.gap && x.gap["3M"] != null).sort((a, b) => b.gap["3M"] - a.gap["3M"]).slice(0, 5);
    const max = Math.max(1, ...rows.map((x) => Math.abs(x.gap["3M"])));
    $("#secs").innerHTML = rows.map((x) => `<a href="${secLink}"><span class="sn">${esc(x.short || x.name.replace(/^Nifty /, ""))}</span><span class="bar"><i style="width:${Math.max(4, Math.abs(x.gap["3M"]) / max * 100).toFixed(0)}%;${x.gap["3M"] < 0 ? "background:var(--neg)" : ""}"></i></span><span class="rs ${pc(x.gap["3M"])}">${sg(x.gap["3M"])}</span></a>`).join("")
      + `<p class="t-note">NSE sector indices, ranked by how far each beat the Nifty 500 over the last 3 months.</p>`;
  }).catch(() => { $("#secs").innerHTML = `<p class="t-note">Sector data isn't available right now. <a href="${secLink}">Open Sectors</a></p>`; });

  // ---- setups ----
  const strong = K.strongSet(K.sectors(d.rows));
  const cands = {}, counts = {};
  for (const kind of ["pull", "bo"]) {
    cands[kind] = d.rows.filter(K.rules[kind].test).map((r) => ({ r, n: K.score(r, kind, mood, strong, d.session) })).sort((a, b) => b.n - a.n || (b.r.rs || 0) - (a.r.rs || 0));
    counts[kind] = cands[kind].length;
  }
  $("#nPull").textContent = counts.pull; $("#nBo").textContent = counts.bo;
  const CAP = { LC: "Large cap", MC: "Mid cap", SC: "Small cap", MI: "Micro cap" };
  function why(r, kind) {
    const bits = [];
    if (kind === "bo" && r.bo) {
      const s = r.bo.ago === 1 ? "" : "s", lvl = r.bo.level ? `above ₹${nf(r.bo.level, r.bo.level >= 1000 ? 0 : 1)} ` : "";
      bits.push(r.bo.ago === 0 ? `Broke out ${lvl}today on ${nf(r.bo.vol)}x volume` : `Broke out ${lvl}${r.bo.ago} session${s} ago on ${nf(r.bo.vol)}x volume and has held above it since, now ${sg(r.bo.gain)} from the breakout`);
    } else bits.push(`${r.from20 >= 0 ? nf(r.from20) + "% above" : nf(-r.from20) + "% below"} its 20-day average in a Stage 2 uptrend`);
    bits.push(r.from52 >= -0.5 ? "at its 52-week high" : `${nf(-r.from52)}% below its 52-week high`);
    if (strong.has(r.sector)) bits.push("in one of today's strongest sectors");
    return bits.join(", ") + ".";
  }
  let tab = "pull";
  function render() {
    $$("[data-tab]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.tab === tab));
    $("#allLink").href = "screener.html?preset=" + (tab === "pull" ? "pull" : "bosetup");
    $("#allLink").textContent = `See all ${counts[tab]} in the Screener`;
    $("#setSub").textContent = (tab === "pull" ? "Strong stocks pulling back towards support." : "Stocks that broke out of a tight base on big volume and are holding above it.") + (mood === "red" ? " Shown with a warning: the market is weak, so most setups fail more often." : mood === "yellow" ? " The market is mixed, so be choosy." : "");
    const list = cands[tab].slice(0, 4);
    $("#setups").innerHTML = list.length ? list.map(({ r }) => { const ed = K.earnDays(r, d.session);
      return `<button type="button" class="setup" data-stock="${esc(r.ticker)}">
        <span class="r1"><span class="id"><span class="tk">${esc(r.ticker)}</span><span class="nm">${esc(r.name)} · ${esc(r.sector)}</span></span>
        ${spark5(r.s5, up5(r))}<span class="px">₹${nf(r.price, 1)}<small class="${pc(r.chg)}">${sg(r.chg)}</small></span></span>
        <span class="tags"><span class="ktag">RS ${r.rs ?? "--"}</span><span class="ktag">${CAP[r.cap] || ""}</span>${ed != null && ed >= 0 && ed <= 14 ? `<span class="ktag w">Results in ${ed} day${ed === 1 ? "" : "s"}</span>` : ""}</span>
        <span class="why">${esc(why(r, tab))}</span></button>`; }).join("")
      : `<div class="t-empty">No stock passes the ${tab === "pull" ? "pullback" : "breakout"} rules today. That's useful too: waiting is a position.</div>`;
  }
  render();
  // The private laptop copy (pipeline/private_live.py) keeps the old Cheat Filter with levels.
  fetch("data/private.json", { cache: "no-store" }).then((r) => { if (r.ok) $("#setSub").insertAdjacentHTML("afterend", '<a class="kchip" href="cheat.html" style="justify-self:start">Private copy: open levels and intraday checks</a>'); }).catch(() => {});

  // ---- scan tiles: quality-filtered, with the change from a week ago ----
  const TILES = ["s2lead", "high52", "volspike", "tight"].map((id) => K.scans.find((s) => s.id === id)).filter(Boolean);
  $("#scans").innerHTML = TILES.map((s) => {
    const c = d.scans && d.scans[s.id], n = c ? c.n : d.rows.filter(s.test).length, dv = c && c.prev != null ? n - c.prev : null;
    return `<a href="screener.html?preset=${s.id}"><b>${n.toLocaleString("en-IN")}</b><span>${esc(s.label)}</span><small>${esc(s.short)}</small>${dv != null ? `<small class="dlt ${dv >= 0 ? "pos-t" : "neg-t"}">${dv >= 0 ? "+" : "−"}${Math.abs(dv)} vs last week</small>` : ""}</a>`;
  }).join("");

  // ---- chart panel (indices and stocks) ----
  const store = { get: (k, f) => { try { return JSON.parse(localStorage.getItem("kestrel-t-" + k)) ?? f; } catch (e) { return f; } }, set: (k, v) => { try { localStorage.setItem("kestrel-t-" + k, JSON.stringify(v)); } catch (e) { /* ignore */ } } };
  const cs = { type: "candles", range: "6M", ema20: true, ema50: true, ema200: true, volume: true, rsi: true, ...store.get("chart", {}) };
  let tf = "daily", handle = null, cur = null, lastFocus = null;
  const destroy = () => { if (handle) { handle.destroy(); handle = null; } };
  function tools() {
    const seg = (key, opts) => `<div class="seg" role="group">${opts.map(([v, l]) => `<button type="button" data-cset="${key}" data-cval="${v}" aria-pressed="${(key === "tf" ? tf : cs[key]) === v}">${l}</button>`).join("")}</div>`;
    const tog = (key, label, color) => `<button type="button" class="chip" data-ctog="${key}" aria-pressed="${!!cs[key]}">${color ? `<i style="display:inline-block;width:10px;height:3px;border-radius:2px;background:${color}"></i>` : ""}${label}</button>`;
    return `<div class="chart-tools">${seg("type", [["candles", "Candles"], ["line", "Line"]])}${seg("tf", [["daily", "Daily"], ["weekly", "Weekly"]])}${seg("range", [["3M", "3M"], ["6M", "6M"], ["1Y", "1Y"], ["ALL", "All"]])}
      <span class="chart-toggles">${tog("ema20", "EMA 20", "#2f9e6b")}${tog("ema50", "EMA 50", "#2563d9")}${tog("ema200", "EMA 200", "#e0912f")}${tog("volume", "Volume")}${tog("rsi", "RSI")}</span></div>`;
  }
  async function draw() {
    destroy();
    const box = $("#tChart"); if (!box || !cur) return;
    box.innerHTML = '<div class="chart-loading">Loading chart…</div>';
    try {
      const h = await Kestrel.chart.render(box, { market: "IN", row: cur.row, tf, sessionDate: d.session, settings: cs, legendEl: $("#tLegend") });
      if ($("#tChart") !== box || !cur) { h.destroy(); return; }
      const ld = box.querySelector(".chart-loading"); if (ld) ld.remove();
      handle = h;
    } catch (e) { box.innerHTML = `<div class="chart-loading">Couldn't load the chart (${esc(e.message)}). Check your internet connection.</div>`; }
  }
  function checkHtml(r) {
    const c = K.checklist(r, d.session), pl = K.plain(r, c, mood, d.session);
    return `<section class="s-check" aria-label="What this means"><div class="s-plain ${pl.tone}"><div class="a">${esc(pl.answer)}</div><p>${esc(pl.why)}</p>${pl.change ? `<p>${esc(pl.change)}</p>` : ""}<p class="todo"><b>Playbook:</b> ${esc(pl.todo)}${pl.link ? ` <a href="${pl.link[0]}">${esc(pl.link[1])} →</a>` : ""}</p></div>
      <div class="h"><b>Swing checklist</b><span class="v ${pl.tone}">Passes ${c.n} of ${c.of}</span></div><ul>${c.items.map((x) => `<li class="${x.warn ? "wn" : x.ok ? "ok" : "no"}"><i aria-hidden="true">${x.warn ? "!" : x.ok ? "✓" : "✕"}</i><span>${esc(x.t)}</span><small>${esc(x.v)}</small></li>`).join("")}</ul></section>`;
  }
  function openPanel(o) {
    lastFocus = document.activeElement; cur = o; tf = "daily";
    const m = $("#tModal"), box = $("#tModalBox");
    box.innerHTML = `<div class="modal-head"><div><h3 id="tModalTitle">${esc(o.title)} <span style="font-weight:800;margin-left:8px">${o.price}</span> <span class="${pc(o.chg)}" style="font-weight:600">${sg(o.chg, 2)}</span></h3><p>${esc(o.sub)}</p></div><button type="button" class="btn icon ghost" data-tclose aria-label="Close">✕</button></div>
      <div class="modal-body">${tools()}<div class="chart-legend" id="tLegend"></div><div class="stock-chart" id="tChart"></div>${o.extra || ""}</div>
      <div class="modal-foot"><span class="caption" style="margin-right:auto">Pinch or scroll to zoom · drag to pan</span><button type="button" class="btn" data-tclose>Close</button></div>`;
    m.hidden = false; document.body.classList.add("t-noscroll");
    setTimeout(() => box.querySelector("[data-tclose]").focus(), 0);
    draw();
  }
  function closePanel() { destroy(); cur = null; $("#tModal").hidden = true; document.body.classList.remove("t-noscroll"); if (lastFocus && lastFocus.focus) lastFocus.focus(); }
  function openStock(t) {
    const r = byT[t]; if (!r) return;
    const ed = K.earnDays(r, d.session);
    const stats = `<div class="stats"><div><span>RSI (14)</span><b>${r.rsi}</b></div><div><span>RS rank</span><b>${r.rs ?? "--"}</b></div><div><span>Stage 2</span><b>${r.stage2}/7</b></div><div><span>From 52W high</span><b>${sg(r.from52)}</b></div>
      <div><span>Vol spike</span><b>${r.volSpike == null ? "--" : nf(r.volSpike) + "x"}</b></div><div><span>Breakout</span><b>${r.bo ? sg(r.bo.gain) + " since" : "None"}</b></div><div><span>Turnover</span><b>₹${nf((r.turnover || 0) / 1e7, 0)} Cr</b></div><div><span>Next results</span><b>${ed != null && ed >= 0 ? ed + " days" : "--"}</b></div></div>`;
    openPanel({ row: r, title: r.ticker, price: "₹" + nf(r.price, 2), chg: r.chg, sub: `${r.name} · ${r.sector} · ${CAP[r.cap] || ""}`, extra: checkHtml(r) + stats });
  }
  function openIndex(i) {
    const x = d.indices[i]; if (!x) return;
    openPanel({ row: { ticker: x.symbol, name: x.name, sector: "Index", isIndex: true }, title: x.name, price: nf(x.value, 2), chg: x.chg, sub: "Index · close of " + closeLbl });
  }

  // ---- one click handler for the page ----
  document.addEventListener("click", (e) => {
    const t = e.target;
    let el;
    if ((el = t.closest("[data-tab]"))) { tab = el.dataset.tab; render(); return; }
    if ((el = t.closest("[data-bkey]"))) { showBreadth(el.dataset.bkey); return; }
    if (t.closest("[data-bclose]")) { const k = openKey; showBreadth(k); const c = document.querySelector(`[data-bkey="${k}"]`); if (c) c.focus(); return; }
    if ((el = t.closest("[data-idx]"))) { openIndex(+el.dataset.idx); return; }
    if ((el = t.closest("[data-stock]"))) { openStock(el.dataset.stock); return; }
    if (t.closest("[data-tclose]") || t.id === "tModal") { closePanel(); return; }
    if ((el = t.closest("[data-cset]"))) { const k = el.dataset.cset, v = el.dataset.cval; if (k === "tf") tf = v; else { cs[k] = v; store.set("chart", cs); }
      $$(`[data-cset="${k}"]`).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.cval === v))); draw(); return; }
    if ((el = t.closest("[data-ctog]"))) { const k = el.dataset.ctog; cs[k] = !cs[k]; store.set("chart", cs); el.setAttribute("aria-pressed", String(cs[k])); draw(); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("#tModal").hidden) { e.preventDefault(); closePanel(); }
    if (e.key === "Tab" && !$("#tModal").hidden) { // keep focus inside the panel
      const f = [...$("#tModalBox").querySelectorAll("button, a[href], input")].filter((x) => !x.disabled && x.offsetParent);
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
    }
  });
})();
