/* Kestrel: the shared top bar. Marks the current page and, outside the Screener, runs the stock search. */
(function () {
  "use strict";
  var page = document.body.dataset.page || "";
  document.querySelectorAll("[data-nav]").forEach(function (a) { a.classList.toggle("on", a.dataset.nav === page); if (a.dataset.nav === page) a.setAttribute("aria-current", "page"); });
  if (page === "screener" || page === "sectors") return; // the Screener runs its own search
  var input = document.getElementById("search"), box = document.getElementById("suggest");
  if (!input || !box || !window.Kestrel || !Kestrel.data) return;
  var pool = null, hl = -1, items = [];
  var esc = function (s) { return String(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); };
  var squash = function (s) { return s.toLowerCase().replace(/[^a-z0-9]/g, ""); };
  function load() {
    if (pool) return pool;
    pool = Promise.all([Kestrel.data.load("IN", "daily").then(function (d) { return d.rows.map(function (r) { return { t: r.ticker, n: r.name, turn: r.turnover, m: "IN" }; }); }),
      Kestrel.data.load("US", "daily").then(function (d) { return d.rows.map(function (r) { return { t: r.ticker, n: r.name, turn: r.turnover / 100, m: "US" }; }); }).catch(function () { return []; })])
      .then(function (a) { return a[0].concat(a[1]); });
    return pool;
  }
  function go(x) { location.href = "screener.html?" + (x.m === "US" ? "market=US&" : "") + "stock=" + encodeURIComponent(x.t); }
  async function show() {
    var q = input.value.trim().toLowerCase();
    if (!q) { box.hidden = true; return; }
    var all = await load(), qs = squash(q);
    var sc = function (x) {
      var t = x.t.toLowerCase(), n = (x.n || "").toLowerCase();
      if (t === q) return 0; if (t.indexOf(q) === 0) return 1;
      if (n.indexOf(q) === 0 || n.indexOf(" " + q) >= 0) return 2;
      if (n.indexOf(q) >= 0 || (qs.length > 2 && (squash(n).indexOf(qs) >= 0 || squash(t).indexOf(qs) >= 0))) return 3;
      return -1;
    };
    items = all.map(function (x) { return [sc(x), x]; }).filter(function (p) { return p[0] >= 0; }).sort(function (a, b) { return a[0] - b[0] || b[1].turn - a[1].turn; }).slice(0, 8).map(function (p) { return p[1]; });
    box.innerHTML = items.length ? items.map(function (x, i) { return '<button type="button" data-i="' + i + '" class="' + (i === hl ? "hl" : "") + '"><span class="t">' + esc(x.t) + '</span><span class="n">' + esc(x.n || "") + '</span><span class="mk">' + (x.m === "US" ? "US" : "NSE") + "</span></button>"; }).join("")
      : '<div class="suggest-empty">No stock matches “' + esc(q) + '”. Very new listings appear after about 60 trading days.</div>';
    box.hidden = false;
  }
  input.addEventListener("focus", load);
  input.addEventListener("input", function () { hl = -1; show(); });
  input.addEventListener("keydown", function (e) {
    if (e.key === "ArrowDown") { e.preventDefault(); hl = Math.min(items.length - 1, hl + 1); show(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); hl = Math.max(-1, hl - 1); show(); }
    else if (e.key === "Enter" && items.length) { e.preventDefault(); go(items[hl >= 0 ? hl : 0]); }
    else if (e.key === "Escape") { box.hidden = true; input.blur(); }
  });
  box.addEventListener("click", function (e) { var b = e.target.closest("button[data-i]"); if (b) go(items[+b.dataset.i]); });
  document.addEventListener("click", function (e) { if (!e.target.closest(".k-search")) box.hidden = true; });
  document.addEventListener("keydown", function (e) { if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); input.focus(); } });
})();
