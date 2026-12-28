// Collects the links on each fund house's monthly-portfolio page with a headless browser
// (many of these pages build their link lists with scripts).
// Usage: node mf_links.js config.json out.json
// config: { "<AMC>": { "url": "...", "clicks": ["text to click", ...], "pages": <next-page clicks> } }
const fs = require("fs");
const { chromium } = require("playwright");

const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36";

// Axis lists its files through the page's own document service; ask it for the last three months
// with the same headers the page sends.
async function axisDocs(page, seen) {
  let headers = null;
  page.on("request", (r) => { if (!headers && r.url().includes("/cms/get-scheme-documents")) headers = r.headers(); });
  const el = await page.$("text=8. Portfolios");
  if (el) { await el.click().catch(() => {}); await page.waitForTimeout(4000); }
  if (!headers) return;
  const MON = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  const now = new Date();
  for (let k = 0; k < 4; k++) {
    const d = new Date(now.getFullYear(), now.getMonth() - k, 1);
    const body = { sdType: "yearMonthSchemeDocs", sdID: "sdMonthSchemePortfolio", year: String(d.getFullYear()), month: MON[d.getMonth()], schemeCode: "Consolidated" };
    const res = await page.evaluate(async ([h, b]) => {
      const hh = { ...h }; delete hh["content-length"];
      const r = await fetch("/cms/get-scheme-documents", { method: "POST", headers: hh, body: JSON.stringify(b), credentials: "include" });
      return r.ok ? r.json() : null;
    }, [headers, body]).catch(() => null);
    const docs = (res && res.data && res.data.documentList) || [];
    for (const x of docs) {
      const u = x.docuementURL || x.documentURL || x.url;
      if (u && !seen.has(u)) seen.set(u, { text: x.documentName || x.docuementName || x.title || "", href: u, context: `${body.month} ${body.year}` });
    }
    await page.waitForTimeout(800);
  }
}

// Pages with Year / Month (or category) dropdowns: pick last month, then the month before, collecting links each time.
// form: [{sel: css, label: "Monthly Portfolio" | "{MONTH}" | "{YEAR}" | "{MON}"}], submit: optional css/text to click.
async function fillForms(page, cfg, grab) {
  const MON = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  const now = new Date();
  for (const back of [1, 2, 3]) {
    const d = new Date(now.getFullYear(), now.getMonth() - back, 1);
    const val = (l) => l.replace("{MONTH}", MON[d.getMonth()]).replace("{MON}", MON[d.getMonth()].slice(0, 3)).replace("{YEAR}", String(d.getFullYear()));
    for (const f of cfg.form) {
      const want = val(f.label);
      const ok = await page.evaluate(([sel, w]) => {
        const s = document.querySelector(sel); if (!s) return false;
        const o = [...s.options].find((x) => x.text.trim().toLowerCase() === w.toLowerCase()) || [...s.options].find((x) => x.text.trim().toLowerCase().startsWith(w.toLowerCase()));
        if (!o) return false;
        s.value = o.value; s.dispatchEvent(new Event("input", { bubbles: true })); s.dispatchEvent(new Event("change", { bubbles: true }));
        if (window.jQuery) window.jQuery(s).trigger("change");
        return true;
      }, [f.sel, want]).catch(() => false);
      if (!ok) await page.selectOption(f.sel, { label: want }, { timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(f.wait || 2500);
    }
    if (cfg.submit) {
      const el = (await page.$(cfg.submit).catch(() => null)) || (await page.$(`text=${cfg.submit}`).catch(() => null));
      if (el) await el.click({ timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(4000);
    }
    await grab();
    if (cfg.formOnce) break;
  }
}

async function collect(browser, name, cfg) {
  const ctx = await browser.newContext({ userAgent: UA, viewport: { width: 1300, height: 1000 } });
  const page = await ctx.newPage();
  const seen = new Map();
  const grab = async () => {
    const links = await page.$$eval("a", (a) => a.map((x) => [x.innerText.trim().replace(/\s+/g, " ").slice(0, 160), x.href, (x.closest("tr,li,div") || x).innerText.trim().replace(/\s+/g, " ").slice(0, 200)]));
    for (const [t, h, ctxText] of links) if (h && /^https?:/.test(h) && !seen.has(h)) seen.set(h, { text: t, href: h, context: ctxText });
  };
  // Some sites only list their files in data the page fetches: keep spreadsheet links seen in those responses too.
  page.on("response", async (r) => {
    const ct = r.headers()["content-type"] || "";
    if (!/json|text\/plain|javascript/.test(ct)) return;
    try {
      const t = await r.text();
      const m = t.match(/https?:(?:\\?\/){2}[^"'\s<>]+?\.(?:xlsx?|xlsm|zip)\b/gi);
      if (m) for (let h of m.slice(0, 2000)) { h = h.replace(/\\\//g, "/"); if (!seen.has(h)) seen.set(h, { text: "", href: h, context: "" }); }
    } catch (e) { /* ignore */ }
  });
  let error = "";
  try {
    await page.goto(cfg.url, { waitUntil: "networkidle", timeout: 60000 });
  } catch (e) { error = String(e.message || e).slice(0, 120); }
  await page.waitForTimeout(3000);
  if (cfg.expect) {  // slow pages: wait (up to ~45 s, scrolling) until a matching file link shows up
    const re = new RegExp(cfg.expect, "i");
    for (let i = 0; i < 15; i++) {
      const ok = await page.$$eval("a", (a, src) => { const r = new RegExp(src, "i"); return a.some((x) => r.test(x.href + " " + x.innerText)); }, re.source).catch(() => false);
      if (ok) break;
      await page.mouse.wheel(0, 1200).catch(() => {});
      await page.waitForTimeout(3000);
    }
  }
  for (const c of cfg.clicks || []) {
    const el = await page.$(`text=${c}`);
    if (el) { await el.click().catch(() => {}); await page.waitForTimeout(3000); }
  }
  await grab();
  if (cfg.form) await fillForms(page, cfg, grab);
  if (cfg.custom === "axis") await axisDocs(page, seen);
  if (cfg.custom === "whiteoak") {  // the page shows 10 files at a time; ask its file list for more
    const t = await page.evaluate(async () => {
      const r = await fetch("https://cms.whiteoakamc.com/api/scheme-portfolios?pagination%5Bpage%5D=1&pagination%5BpageSize%5D=100&sort%5B0%5D=published_date:desc&sort%5B1%5D=id:desc&populate=*");
      return r.ok ? r.text() : "";
    }).catch(() => "");
    for (const h of t.match(/https?:\/\/[^"'\s<>]+?\.xlsx?\b/gi) || []) if (!seen.has(h)) seen.set(h, { text: "", href: h, context: "" });
  }
  for (let i = 0; i < (cfg.pages || 0); i++) {
    const next = await page.$(cfg.next || "text=Next");
    if (!next) break;
    await next.click().catch(() => {});
    await page.waitForTimeout(2500);
    await grab();
  }
  await ctx.close();
  return { url: cfg.url, error, links: [...seen.values()] };
}

(async () => {
  const [cfgPath, outPath] = process.argv.slice(2);
  const cfg = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
  const browser = await chromium.launch();
  const out = {};
  const names = Object.keys(cfg);
  for (let i = 0; i < names.length; i += 4) {
    await Promise.all(names.slice(i, i + 4).map(async (n) => {
      for (let attempt = 0; attempt < 2; attempt++) {
        try { out[n] = await collect(browser, n, cfg[n]); } catch (e) { out[n] = { url: cfg[n].url, error: String(e).slice(0, 120), links: [] }; }
        const re = cfg[n].expect ? new RegExp(cfg[n].expect, "i") : null;
        if (!re || out[n].links.some((l) => re.test(l.href + " " + l.text))) break;
      }
      console.log(`${n}: ${out[n].links.length} links${out[n].error ? " (" + out[n].error + ")" : ""}`);
    }));
  }
  await browser.close();
  fs.writeFileSync(outPath, JSON.stringify(out));
})();
