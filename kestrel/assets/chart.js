/* Kestrel — interactive stock chart (candles, volume, EMAs, RSI, event markers, pivots, Darvas boxes,
 * and simple drawing tools saved per stock and timeframe in this browser).
 * Built on TradingView's open-source Lightweight Charts (Apache-2.0), loaded on first use.
 * Price history comes from data/charts/<MARKET>/<TICKER>.json written by pipeline/build_data.py. */
(function () {
  "use strict";
  const LIB = "https://unpkg.com/lightweight-charts@5.0.8/dist/lightweight-charts.standalone.production.js";
  let libPromise = null;
  const fileCache = {};

  function loadLib() {
    if (window.LightweightCharts) return Promise.resolve(window.LightweightCharts);
    if (!libPromise) {
      libPromise = new Promise((resolve, reject) => {
        const s = document.createElement("script");
        s.src = LIB; s.async = true;
        s.onload = () => resolve(window.LightweightCharts);
        s.onerror = () => { libPromise = null; reject(new Error("Chart library failed to load")); };
        document.head.appendChild(s);
      });
    }
    return libPromise;
  }

  /** Must match chart_file_name() in pipeline/build_data.py. */
  const chartFile = (ticker) => ticker.replace(/[^A-Za-z0-9-]/g, "_") + ".json";

  async function loadBars(market, ticker) {
    const key = market + ":" + ticker;
    if (!fileCache[key]) {
      fileCache[key] = fetch(`data/charts/${market}/${chartFile(ticker)}`, { cache: "no-cache" })
        .then((r) => { if (!r.ok) throw new Error("no chart file"); return r.json(); })
        .then((j) => j.t.map((t, i) => ({ time: t, open: j.o[i], high: j.h[i], low: j.l[i], close: j.c[i], volume: j.v[i] })))
        .catch((e) => { delete fileCache[key]; throw e; });
    }
    return fileCache[key];
  }

  /** Without a chart file (demo data), synthesise flat bars from the close series we already have. */
  function barsFromCloses(closes, endDate) {
    const out = []; const d = new Date(endDate);
    const dates = [];
    while (dates.length < closes.length) {
      if (d.getDay() !== 0 && d.getDay() !== 6) dates.unshift(new Date(d));
      d.setDate(d.getDate() - 1);
    }
    closes.forEach((c, i) => {
      const p = i ? closes[i - 1] : c;
      out.push({ time: iso(dates[i]), open: p, high: Math.max(p, c), low: Math.min(p, c), close: c, volume: 0 });
    });
    return out;
  }
  const iso = (d) => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");

  function toWeekly(bars) {
    const out = []; let cur = null, wk = null;
    for (const b of bars) {
      const d = new Date(b.time + "T00:00:00Z");
      const monday = new Date(d); monday.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
      const k = monday.toISOString().slice(0, 10);
      if (k !== wk) { if (cur) out.push(cur); wk = k; cur = { ...b }; }
      else { cur.high = Math.max(cur.high, b.high); cur.low = Math.min(cur.low, b.low); cur.close = b.close; cur.volume += b.volume; cur.time = b.time; }
    }
    if (cur) out.push(cur);
    return out;
  }

  function ema(values, p) {
    const k = 2 / (p + 1); let prev = values[0];
    return values.map((v) => (prev = v * k + prev * (1 - k)));
  }
  function rsi(values, p = 14) {
    const out = new Array(values.length).fill(null);
    let g = 0, l = 0;
    for (let i = 1; i < values.length; i++) {
      const d = values[i] - values[i - 1], up = Math.max(d, 0), dn = Math.max(-d, 0);
      if (i <= p) { g += up / p; l += dn / p; if (i === p) out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l); continue; }
      g = (g * (p - 1) + up) / p; l = (l * (p - 1) + dn) / p;
      out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l);
    }
    return out;
  }

  /** Darvas boxes: a top is a high not exceeded for the next 3 bars; the bottom is the lowest low after it
   *  that holds for 3 bars. The box runs until a close leaves it. Only tops within 10% of the 52-week high
   *  count, and very tall boxes (over 20%) are skipped. */
  function darvasBoxes(bars, look) {
    const out = [], n = bars.length;
    let i = Math.max(0, n - 500);
    while (i < n - 4) {
      const top = bars[i].high;
      if (!(bars[i + 1].high <= top && bars[i + 2].high <= top && bars[i + 3].high <= top)) { i++; continue; }
      let hi = 0; for (let m = Math.max(0, i - look); m <= i; m++) hi = Math.max(hi, bars[m].high);
      if (top < hi * 0.9) { i++; continue; } // Darvas only boxed stocks trading near their highs
      let bot = Infinity, k = i, conf = -1;
      for (let m = i; m < n; m++) {
        if (bars[m].high > top) break;
        if (bars[m].low < bot) { bot = bars[m].low; k = m; }
        if (m - k >= 3 && m >= i + 3) { conf = m; break; }
      }
      if (conf < 0 || (top - bot) / top > 0.2) { i++; continue; }
      let end = conf;
      while (end + 1 < n && bars[end + 1].close <= top && bars[end + 1].close >= bot) end++;
      const brk = end + 1 < n ? (bars[end + 1].close > top ? "up" : "down") : null;
      out.push({ from: i, to: brk ? end + 1 : end, top, bot, brk });
      i = end + 1;
    }
    return out;
  }
  /** Classic floor pivots from the previous period (week on a daily chart, month on a weekly chart). */
  function pivotLines(bars, tf) {
    const keyOf = tf === "weekly" ? (t) => t.slice(0, 7) : (t) => { const d = new Date(t + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7)); return d.toISOString().slice(0, 10); };
    const per = []; let cur = null;
    bars.forEach((b, i) => { const k = keyOf(b.time); if (!cur || cur.k !== k) { cur = { k, h: b.high, l: b.low, c: b.close, start: i }; per.push(cur); } else { cur.h = Math.max(cur.h, b.high); cur.l = Math.min(cur.l, b.low); cur.c = b.close; } });
    const L = { R1: [], PP: [], S1: [] };
    per.forEach((pd, j) => {
      const prev = per[j - 1], end = per[j + 1] ? per[j + 1].start : bars.length;
      for (let i = pd.start; i < end; i++) {
        const t = bars[i].time;
        if (!prev) { L.R1.push({ time: t }); L.PP.push({ time: t }); L.S1.push({ time: t }); continue; }
        const pp = (prev.h + prev.l + prev.c) / 3;
        L.PP.push({ time: t, value: pp }); L.R1.push({ time: t, value: 2 * pp - prev.l }); L.S1.push({ time: t, value: 2 * pp - prev.h });
      }
    });
    return L;
  }

  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const fmtVol = (v) => v >= 1e7 ? (v / 1e7).toFixed(2) + " Cr" : v >= 1e5 ? (v / 1e5).toFixed(2) + " L" : v >= 1e3 ? (v / 1e3).toFixed(1) + "K" : String(v);
  const fmtVolUS = (v) => v >= 1e9 ? (v / 1e9).toFixed(2) + "B" : v >= 1e6 ? (v / 1e6).toFixed(2) + "M" : v >= 1e3 ? (v / 1e3).toFixed(1) + "K" : String(v);

  /**
   * Render a chart into `el`. opts: { market, row, tf, sessionDate, settings, legendEl }
   * settings: { type: "candles"|"line", range: "3M"|"6M"|"1Y"|"ALL", ema20, ema50, ema200, volume, rsi }
   * Returns { destroy() }.
   */
  async function render(el, opts) {
    const LW = await loadLib();
    const { row, market, settings, legendEl } = opts;
    let bars, approx = false;
    try { bars = await loadBars(market, row.ticker); }
    catch (e) {
      if (!row.series) throw new Error("price history for this stock isn't available yet");
      bars = barsFromCloses(row.series, opts.sessionDate); approx = true;
    }
    if (opts.tf === "weekly") bars = toWeekly(bars);
    if (!bars.length) throw new Error("No price history");

    const pos = css("--pos") || "#0f8a52", neg = css("--neg") || "#d4231a";
    const chart = LW.createChart(el, {
      autoSize: true,
      layout: { background: { type: "solid", color: css("--surface") }, textColor: css("--muted"), fontFamily: css("--font"), panes: { separatorColor: css("--border"), separatorHoverColor: css("--border-strong") }, attributionLogo: false },
      grid: { vertLines: { color: css("--border") + "80" }, horzLines: { color: css("--border") + "80" } },
      rightPriceScale: { borderColor: css("--border") },
      timeScale: { borderColor: css("--border"), rightOffset: 4, minBarSpacing: 1 },
      crosshair: { mode: LW.CrosshairMode.Normal },
      localization: { priceFormatter: (p) => p.toLocaleString(market === "US" ? "en-US" : "en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) },
    });

    const closes = bars.map((b) => b.close);
    const main = settings.type === "line" || approx
      ? chart.addSeries(LW.AreaSeries, { lineColor: css("--brand"), topColor: css("--brand") + "33", bottomColor: css("--brand") + "00", lineWidth: 2 })
      : chart.addSeries(LW.CandlestickSeries, { upColor: pos, downColor: neg, wickUpColor: pos, wickDownColor: neg, borderVisible: false });
    main.setData(settings.type === "line" || approx ? bars.map((b) => ({ time: b.time, value: b.close })) : bars);

    // 52-week high reference line
    const look = opts.tf === "weekly" ? 52 : 252;
    const hi52 = Math.max(...bars.slice(-look).map((b) => b.high));
    main.createPriceLine({ price: hi52, color: css("--faint"), lineWidth: 1, lineStyle: LW.LineStyle.Dashed, axisLabelVisible: true, title: "52W high" });

    const emaDefs = [[20, "#2f9e6b", settings.ema20], [50, "#2563d9", settings.ema50], [200, "#e0912f", settings.ema200]];
    const emaSeries = {};
    emaDefs.forEach(([p, color, on]) => {
      if (!on || bars.length <= p) return; // not enough history for a meaningful EMA
      const s = chart.addSeries(LW.LineSeries, { color, lineWidth: p === 200 ? 2 : 1.5, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      const vals = ema(closes, p);
      s.setData(bars.map((b, i) => ({ time: b.time, value: vals[i] })).slice(p - 1));
      emaSeries[p] = { s, vals };
    });

    if (settings.pivots && !approx) {
      const L = pivotLines(bars, opts.tf), sfx = opts.tf === "weekly" ? " (M)" : " (W)";
      const pc = { R1: neg, PP: "#8b5cf6", S1: pos };
      Object.entries(L).forEach(([k, d]) => {
        const s = chart.addSeries(LW.LineSeries, { color: pc[k], lineWidth: 1, lineType: LW.LineType.WithSteps, lineStyle: k === "PP" ? LW.LineStyle.Solid : LW.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: true, title: k + sfx, crosshairMarkerVisible: false });
        s.setData(d);
      });
    }
    const boxes = settings.darvas && !approx ? darvasBoxes(bars, look) : [];

    let vol = null;
    if (settings.volume && !approx) {
      vol = chart.addSeries(LW.HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "vol", lastValueVisible: false, priceLineVisible: false });
      vol.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      vol.setData(bars.map((b, i) => ({ time: b.time, value: b.volume, color: (i && b.close < bars[i - 1].close ? neg : pos) + "66" })));
    }

    let rsiVals = null;
    if (settings.rsi) {
      rsiVals = rsi(closes);
      const r = chart.addSeries(LW.LineSeries, { color: css("--brand"), lineWidth: 1.5, priceLineVisible: false, lastValueVisible: true }, 1);
      r.setData(bars.map((b, i) => (rsiVals[i] == null ? { time: b.time } : { time: b.time, value: rsiVals[i] })));
      [70, 30].forEach((lvl) => r.createPriceLine({ price: lvl, color: css("--faint"), lineWidth: 1, lineStyle: LW.LineStyle.Dotted, axisLabelVisible: false, title: String(lvl) }));
      const panes = chart.panes();
      if (panes[1]) panes[1].setHeight(Math.round(el.clientHeight * 0.22));
    }

    // Event markers: breakout and last earnings
    const markers = [];
    const nearest = (date) => { if (!date) return null; let best = null; for (const b of bars) { if (b.time <= date) best = b.time; else break; } return best; };
    if (row.bo && row.bo.date) { const t = nearest(row.bo.date); if (t) markers.push({ time: t, position: "belowBar", color: css("--brand"), shape: "arrowUp", text: "Breakout" }); }
    if (row.lastEarn) { const t = nearest(iso(row.lastEarn)); if (t) markers.push({ time: t, position: "aboveBar", color: css("--accent"), shape: "circle", text: "E" }); }
    markers.sort((a, b) => (a.time < b.time ? -1 : 1));
    if (markers.length && LW.createSeriesMarkers) LW.createSeriesMarkers(main, markers);

    // Visible range
    const spans = { "3M": 63, "6M": 126, "1Y": 252, "ALL": Infinity };
    let n = spans[settings.range] || 126;
    if (opts.tf === "weekly") n = n === Infinity ? n : Math.ceil(n / 5);
    if (n !== Infinity && bars.length > n) chart.timeScale().setVisibleLogicalRange({ from: bars.length - n, to: bars.length + 3 });
    else chart.timeScale().fitContent();

    // Crosshair legend
    const vf = market === "US" ? fmtVolUS : fmtVol;
    const pf = (p) => p == null ? "--" : p.toLocaleString(market === "US" ? "en-US" : "en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const index = new Map(bars.map((b, i) => [b.time, i]));
    function legend(i) {
      if (!legendEl) return;
      const b = bars[i], p = i ? bars[i - 1].close : b.open, ch = ((b.close / p - 1) * 100);
      const parts = [`<b>${b.time}</b>`];
      if (!approx) parts.push(`O <b>${pf(b.open)}</b>`, `H <b>${pf(b.high)}</b>`, `L <b>${pf(b.low)}</b>`);
      parts.push(`C <b>${pf(b.close)}</b>`, `<b class="${ch >= 0 ? "pos" : "neg"}">${ch >= 0 ? "+" : ""}${ch.toFixed(2)}%</b>`);
      if (!approx) parts.push(`Vol <b>${vf(b.volume)}</b>`);
      Object.entries(emaSeries).forEach(([p2, { vals }]) => parts.push(`<span style="color:${{ 20: "#2f9e6b", 50: "#2563d9", 200: "#e0912f" }[p2]}">EMA${p2} <b>${pf(vals[i])}</b></span>`));
      if (rsiVals && rsiVals[i] != null) parts.push(`RSI <b>${rsiVals[i].toFixed(1)}</b>`);
      legendEl.innerHTML = parts.join('<span class="sep">·</span>') + (approx ? ' <span class="demo-flag">approximate · run the data pipeline for full OHLC</span>' : "");
    }
    legend(bars.length - 1);
    chart.subscribeCrosshairMove((param) => {
      const i = param && param.time != null ? index.get(typeof param.time === "string" ? param.time : iso(new Date(param.time.year, param.time.month - 1, param.time.day))) : undefined;
      legend(i == null ? bars.length - 1 : i);
    });

    // ---------- overlay layer: Darvas boxes + the user's drawings ----------
    const NS = "http://www.w3.org/2000/svg", brand = css("--brand") || "#c2185b", box = "#0ea5a4";
    const font = css("--font") || "sans-serif", textCol = css("--text") || "#222";
    const svg = document.createElementNS(NS, "svg"); svg.setAttribute("class", "draw-layer"); el.appendChild(svg);
    const clipId = "dclip" + Math.random().toString(36).slice(2);
    const ts = chart.timeScale();
    const storeKey = opts.drawKey ? "kestrel-draw-" + opts.drawKey : null;
    let shapes = []; try { shapes = storeKey ? JSON.parse(localStorage.getItem(storeKey) || "[]") : []; } catch (e) { shapes = []; }
    const save = () => { if (!storeKey) return; try { shapes.length ? localStorage.setItem(storeKey, JSON.stringify(shapes)) : localStorage.removeItem(storeKey); } catch (e) { /* storage full or blocked */ } };
    const undoStack = []; const pushUndo = () => { undoStack.push(JSON.stringify(shapes)); if (undoStack.length > 50) undoStack.shift(); };
    let tool = null, draft = null, raf = 0;
    const idxOf = (pt) => {
      let i = index.get(pt.t);
      if (i == null) { i = 0; for (let j = 0; j < bars.length && bars[j].time <= pt.t; j++) i = j; }
      return i + (pt.k || 0);
    };
    const X = (pt) => ts.logicalToCoordinate(idxOf(pt));
    const Y = (price) => main.priceToCoordinate(price);
    const toPoint = (x, y) => {
      const lg = ts.coordinateToLogical(x); const price = main.coordinateToPrice(y);
      if (lg == null || price == null) return null;
      let i = Math.round(lg), k = 0; const last = bars.length - 1;
      if (i > last) { k = i - last; i = last; } if (i < 0) i = 0;
      return { t: bars[i].time, k, p: +price.toPrecision(6) };
    };
    const ok = (...v) => v.every((x) => x != null && isFinite(x));
    const escT = (t) => String(t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    function shapeSvg(sh, i, pw) {
      const hit = i == null ? "" : ` data-i="${i}"`;
      if (sh.type === "hline") { const y = Y(sh.a.p); if (!ok(y)) return ""; return `<line x1="0" x2="${pw}" y1="${y}" y2="${y}" stroke="${brand}" stroke-width="1.5"/><text x="${pw - 4}" y="${y - 4}" text-anchor="end" font-size="11" font-family="${escT(font)}" fill="${brand}">${pf(sh.a.p)}</text><line class="hit"${hit} x1="0" x2="${pw}" y1="${y}" y2="${y}" stroke="transparent" stroke-width="10"/>`; }
      if (sh.type === "text") { const x = X(sh.a), y = Y(sh.a.p); if (!ok(x, y)) return ""; return `<text class="hit"${hit} x="${x}" y="${y}" font-size="13" font-weight="700" font-family="${escT(font)}" fill="${brand}" stroke="${css("--surface") || "#fff"}" stroke-width="3" paint-order="stroke">${escT(sh.text)}</text>`; }
      const x1 = X(sh.a), y1 = Y(sh.a.p), x2 = X(sh.b), y2 = Y(sh.b.p); if (!ok(x1, y1, x2, y2)) return "";
      if (sh.type === "rect") { const a = `x="${Math.min(x1, x2)}" y="${Math.min(y1, y2)}" width="${Math.abs(x2 - x1)}" height="${Math.abs(y2 - y1)}"`; return `<rect ${a} fill="${brand}" fill-opacity="0.1" stroke="${brand}" stroke-width="1.5"/><rect class="hit"${hit} ${a} fill="transparent" stroke="transparent" stroke-width="8"/>`; }
      return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${brand}" stroke-width="2" stroke-linecap="round"/><circle cx="${x1}" cy="${y1}" r="2.5" fill="${brand}"/><circle cx="${x2}" cy="${y2}" r="2.5" fill="${brand}"/><line class="hit"${hit} x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="transparent" stroke-width="12"/>`;
    }
    function paint() {
      raf = 0;
      const W = el.clientWidth, H = el.clientHeight;
      const pane = chart.panes()[0], ph = pane && pane.getHeight ? pane.getHeight() : H;
      const pw = Math.max(0, W - chart.priceScale("right").width());
      svg.setAttribute("width", W); svg.setAttribute("height", H); svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
      let out = `<defs><clipPath id="${clipId}"><rect x="0" y="0" width="${pw}" height="${ph}"/></clipPath></defs><g clip-path="url(#${clipId})">`;
      boxes.forEach((b) => {
        const x1 = ts.logicalToCoordinate(b.from), x2 = ts.logicalToCoordinate(b.to), yt = Y(b.top), yb = Y(b.bot);
        if (!ok(x1, x2, yt, yb)) return;
        out += `<rect x="${x1}" y="${yt}" width="${Math.max(1, x2 - x1)}" height="${Math.max(1, yb - yt)}" fill="${box}" fill-opacity="0.1" stroke="${box}" stroke-width="1"/>`;
        if (b.brk === "up") out += `<text x="${x2}" y="${yt - 4}" text-anchor="middle" font-size="10" font-family="${escT(font)}" fill="${box}">▲</text>`;
      });
      shapes.forEach((sh, i) => { out += shapeSvg(sh, i, pw); });
      if (draft) out += shapeSvg(draft, null, pw);
      svg.innerHTML = out + "</g>";
    }
    const schedule = () => { if (!raf) raf = requestAnimationFrame(() => { raf = requestAnimationFrame(paint); }); };
    ts.subscribeVisibleLogicalRangeChange(schedule);
    chart.subscribeCrosshairMove(schedule);
    const ro = window.ResizeObserver ? new ResizeObserver(schedule) : null; if (ro) ro.observe(el);
    schedule();

    function setTool(t) {
      tool = t; draft = null;
      svg.classList.toggle("active", !!t && t !== "erase"); svg.classList.toggle("erasing", t === "erase");
      if (opts.onTool) opts.onTool(tool);
    }
    const ptOf = (e) => { const r = svg.getBoundingClientRect(); return toPoint(e.clientX - r.left, e.clientY - r.top); };
    svg.addEventListener("pointerdown", (e) => {
      if (tool === "erase") { const h = e.target.closest && e.target.closest("[data-i]"); if (h) { pushUndo(); shapes.splice(+h.getAttribute("data-i"), 1); save(); paint(); } return; }
      if (!tool) return;
      e.preventDefault();
      const p = ptOf(e); if (!p) return;
      if (tool === "hline") { pushUndo(); shapes.push({ type: "hline", a: p }); save(); paint(); setTool(null); return; }
      if (tool === "text") { const txt = window.prompt("Label text:"); if (txt && txt.trim()) { pushUndo(); shapes.push({ type: "text", a: p, text: txt.trim().slice(0, 80) }); save(); } paint(); setTool(null); return; }
      draft = { type: tool, a: p, b: p };
      try { svg.setPointerCapture(e.pointerId); } catch (er) { /* ignore */ }
      paint();
    });
    svg.addEventListener("pointermove", (e) => { if (!draft) return; const p = ptOf(e); if (p) { draft.b = p; schedule(); } });
    const finish = () => {
      if (!draft) return; const d = draft; draft = null;
      const dx = Math.abs((X(d.a) || 0) - (X(d.b) || 0)), dy = Math.abs((Y(d.a.p) || 0) - (Y(d.b.p) || 0));
      if (dx + dy > 6) { pushUndo(); shapes.push(d); save(); }
      paint(); setTool(null);
    };
    svg.addEventListener("pointerup", finish);
    svg.addEventListener("pointercancel", () => { draft = null; paint(); });

    async function copyImage() {
      const base = chart.takeScreenshot();
      const c = document.createElement("canvas"); c.width = base.width; c.height = base.height;
      const ctx = c.getContext("2d"); ctx.drawImage(base, 0, 0);
      const ratio = base.width / el.clientWidth;
      const clone = svg.cloneNode(true); clone.setAttribute("xmlns", NS);
      clone.querySelectorAll(".hit").forEach((n) => { if (n.tagName.toLowerCase() !== "text") n.remove(); });
      const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(clone)], { type: "image/svg+xml" }));
      await new Promise((res) => { const img = new Image(); img.onload = () => { ctx.drawImage(img, 0, 0, el.clientWidth * ratio, el.clientHeight * ratio); res(); }; img.onerror = res; img.src = url; });
      URL.revokeObjectURL(url);
      ctx.font = `600 ${Math.round(12 * ratio)}px ${font}`; ctx.fillStyle = css("--muted") || "#666";
      ctx.fillText(`${row.ticker} · ${opts.tf === "weekly" ? "Weekly" : "Daily"} · ${bars[bars.length - 1].time} · Kestrel`, 10 * ratio, 18 * ratio);
      const blob = await new Promise((r) => c.toBlob(r, "image/png"));
      try {
        if (!navigator.clipboard || !window.ClipboardItem) throw new Error("no clipboard");
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        return "copied";
      } catch (e) {
        const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `${row.ticker.replace(/[^A-Za-z0-9-]/g, "_")}-${opts.tf}.png`; document.body.appendChild(a); a.click(); a.remove();
        return "downloaded";
      }
    }

    return {
      destroy() { if (ro) ro.disconnect(); if (raf) cancelAnimationFrame(raf); try { chart.remove(); } catch (e) { /* already gone */ } svg.remove(); },
      setTool, copyImage,
      undo() { if (!undoStack.length) return false; shapes = JSON.parse(undoStack.pop()); save(); paint(); return true; },
      clear() { if (!shapes.length) return; pushUndo(); shapes = []; save(); paint(); },
    };
  }

  window.Kestrel = window.Kestrel || {};
  window.Kestrel.chart = { render, loadLib };
})();
