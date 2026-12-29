#!/usr/bin/env python3
"""Mutual fund holdings: who owns each stock, and who bought or sold last month.

Every fund house must publish each scheme's full portfolio monthly (SEBI). This job:
  1. collects the links on each fund house's portfolio page (mf_links.js, headless browser);
  2. downloads the latest monthly workbook (and the month before, the first time);
  3. reads every actively managed equity/hybrid scheme's listed Indian equity holdings by ISIN;
  4. keeps a compact snapshot per month in pipeline/mf_state/ (so next month only needs one file);
  5. writes data/IN-mf.json (per-stock summary), data/IN-mf-detail.json (schemes per stock) and
     data/IN-mf-funds.json (each scheme's buys and sells).

Index funds, ETFs, arbitrage, debt and fund-of-funds are left out: their trades follow inflows or
an index, not a manager's view. Fund houses whose sites refuse automated visitors are skipped.
"""
from __future__ import annotations

import argparse
import datetime
import gzip
import json
import re
import statistics
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import mf_parse  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "pipeline" / "mf_state"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
EQUITY_L = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"

# url: the fund house's monthly portfolio page. pick: a link counts when its text, address or the
# text around it matches. skip: never these. multi: one workbook per scheme (take every match for the month).
AMCS = {
    "SBI": {"url": "https://www.sbimf.com/portfolios", "pick": r"all.schemes.monthly.portfolio", "skip": r"fortnight|debt"},
    "Nippon India": {"url": "https://mf.nipponindiaim.com/investor-service/downloads/factsheet-portfolio-and-other-disclosures",
                     "pick": r"NIMF-MONTHLY-PORTFOLIO", "skip": r"fortnight"},
    "Aditya Birla Sun Life": {"url": "https://mutualfund.adityabirlacapital.com/forms-and-downloads/portfolio",
                              "pick": r"monthly-?portfolio.*abslmf|abslmf.*monthly-?disclosure|monthlydisclosure", "skip": r"fortnight|debt"},
    "Motilal Oswal": {"url": "https://www.motilaloswalmf.com/downloads/scheme-portfolio-details",
                      "pick": r"month-end-portfolio.*scheme.portfolio.details", "skip": r"fortnight"},
    "DSP": {"url": "https://www.dspim.com/mandatory-disclosures/portfolio-disclosures", "pick": r"monthend-portfolio", "skip": r"fortnight|debt"},
    "Axis": {"url": "https://www.axismf.com/statutory-disclosures", "custom": "axis", "pick": r"Monthly_Portfolio_\d", "skip": r"fortnight|debt|daily|weekly"},
    "Bank of India": {"url": "https://www.boimf.in/investor-corner#t2", "pick": r"monthly-portfolio---", "skip": r"fortnight|debt"},
    "Mirae Asset": {"url": "https://www.miraeassetmf.co.in/downloads/portfolio", "pick": r"/portfolios/[a-z0-9]+_[a-z]{3}20\d\d\.xlsx",
                    "skip": r"fortnight|half", "multi": True, "pages": 14, "next": "li.page-item.next a", "guess_prev": True},
    "WhiteOak Capital": {"url": "https://mf.whiteoakamc.com/regulatory-disclosures/scheme-portfolios", "pick": r"content\.whiteoakamc\.com/WOC_",
                         "skip": r"fortnight|liquid|overnight|duration|money|gilt|bond", "multi": True, "custom": "whiteoak"},
    "Franklin Templeton": {"api": "franklin", "pick": r"monthly-portfolio-dsclr/.*Monthly-Portfolio-ISIN", "skip": r"fortnight|half", "any_ext": True},
    "Groww": {"api": "groww", "pick": r"/Portfolio/.*Monthly ?Portfolio", "skip": r"fortnight|half"},
    "PGIM India": {"api": "pgim", "pick": r"PGIM", "skip": r"liquid|overnight|money|gilt|bond|duration|debt|arbitrage|fund of fund|fof|global|emerging markets|income|banking and psu|credit", "multi": True},
    "Quantum": {"url": "https://www.quantumamc.com/portfolio/combined/-1/1/0/0", "pick": r"All Funds", "skip": r"fortnight",
                "form": [{"sel": "#ddlProductScheme", "label": "All Funds"}, {"sel": "#ddlYear", "label": "{YEAR}"}, {"sel": "#ddlMonth", "label": "{MONTH}"}],
                "submit": "Submit", "formOnce": True},
    "JM Financial": {"url": "https://www.jmfinancialmf.com/downloads/Portfolio-Disclosure", "pick": r"Monthly Portfolio of Schemes/", "skip": r"fortnight|liquid|overnight|money|duration|bond|credit|gilt|arbitrage",
                     "form": [{"sel": "#subcategory-select", "label": "Monthly Portfolio of Schemes", "wait": 5000}], "formOnce": True, "multi": True},
    "Samco": {"url": "https://www.samcomf.com/StatutoryDisclosure", "pick": r"media\.samcomf\.com/.*IN_MF_MONTHLY_PORTFOLIO_", "skip": r"overnight|liquid|arbitrage|fortnight", "multi": True},
    "quant": {"api": "quant", "pick": r"monthly.?portfolio|portfolio.?monthly", "skip": r"fortnight|half"},
    "NJ": {"url": "https://downloads.njmutualfund.com/njmf_download.php?nme=127", "pick": r"NJ-MF-Monthly-Portfolio", "skip": r"OVERFD|fortnight", "multi": True},
    "Unifi": {"url": "https://unifimf.com/statutorydocuments/#monthly-portfolio-disclosure", "pick": r"/MP-Unifi-", "skip": r"liquid|overnight", "multi": True},
    "Helios": {"url": "https://www.heliosmf.in/portfolio-disclosure", "pick": r"monthly-portfolio-as-on", "skip": r"fortnight|overnight|liquid", "multi": True},
    "PPFAS": {"url": "https://amc.ppfas.com/downloads/portfolio-disclosure/", "pick": r"/PPFAS_Monthly_Portfolio_Report_", "skip": r"fortnight"},
}

MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MON_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"


def parse_month(s: str):
    """'30th November 2026', 'November_30_2026', '30-Nov-26', '30112026', 'nov2026' -> '2026-11' (or None)."""
    s = s.replace("%20", " ")
    pats = [
        (rf"\b\d{{1,2}}(?:st|nd|rd|th)?[\s_\-.]*{MON_RE}[\s_\-.,]*(20\d\d)\b", 1, 2),
        (rf"{MON_RE}[\s_\-.]*\d{{1,2}}(?:st|nd|rd|th)?[\s_\-.,]+(20\d\d)", 1, 2),
        (rf"{MON_RE}[\s_\-.,']*(20\d\d)", 1, 2),
        (rf"\b\d{{1,2}}[\s_\-]{MON_RE}[\s_\-](\d\d)\b", 1, 2),
    ]
    for p, mi, yi in pats:
        m = re.search(p, s, re.I)
        if m:
            y = m.group(yi)
            y = int(y) if len(y) == 4 else 2000 + int(y)
            return f"{y:04d}-{MONTHS[m.group(mi)[:3].lower()]:02d}"
    m = re.search(r"(?<!\d)(0[1-9]|[12]\d|3[01])[_\-.]?(0[1-9]|1[0-2])[_\-.]?(20\d\d)(?!\d)", s)  # ddmmyyyy, dd_mm_yyyy
    if m:
        return f"{m.group(3)}-{m.group(2)}"
    return None


def prev_month(m: str) -> str:
    y, mo = map(int, m.split("-"))
    return f"{y - 1}-12" if mo == 1 else f"{y}-{mo - 1:02d}"


def fetch(url: str, tries=3, limit=150_000_000) -> bytes:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read(limit + 1)
            if len(data) > limit:
                raise ValueError("file too large")
            return data
        except Exception as e:  # network hiccups: back off and retry
            last = e
            time.sleep(4 * (i + 1))
    raise last


def norm_scheme(s: str) -> str:
    s = re.sub(r"\(.*?(erstwhile|formerly|earlier).*?\)", "", s, flags=re.I)
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def load_state(month: str) -> dict:
    p = STATE / f"{month}.json.gz"
    return json.loads(gzip.decompress(p.read_bytes())) if p.exists() else {}


def save_state(month: str, st: dict):
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / f"{month}.json.gz").write_bytes(gzip.compress(json.dumps(st, separators=(",", ":")).encode(), 9))


def api_links(kind: str) -> list:
    """Link lists that a site serves as data (no browser needed)."""
    out = []
    if kind == "quant":
        for y in {str(datetime.date.today().year), str(datetime.date.today().year - 1)}:
            req = urllib.request.Request("https://quantmutual.com/statutorydisclosures.aspx/displaydisclouser",
                                         data=json.dumps({"id": y, "cat": "Monthly Portfolio"}).encode(),
                                         headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": UA})
            try:
                html = json.loads(urllib.request.urlopen(req, timeout=60).read())["d"]
            except Exception as e:
                print(f"! quant list {y}: {e}", file=sys.stderr)
                continue
            for h, t in re.findall(r"href='([^']+)'[^>]*>([^<]+)<", html):
                out.append({"text": t, "href": urllib.parse.urljoin("https://quantmutual.com/", h), "context": t})
    elif kind == "franklin":
        try:
            t = urllib.request.urlopen(urllib.request.Request(
                "https://www.franklintempletonindia.com/api/literature/v1/responseLitJson?type=report", headers={"User-Agent": UA}), timeout=90).read().decode()
            for h, d in re.findall(r'"literatureHref":"(/en-in/monthly-portfolio-dsclr/[^"]+)".{0,200}?"description":"([^"]*)"', t):
                out.append({"text": d, "href": "https://www.franklintempletonindia.com/download" + h, "context": d})
        except Exception as e:
            print(f"! franklin list: {e}", file=sys.stderr)
    elif kind == "groww":
        try:
            t = urllib.request.urlopen(urllib.request.Request("https://mapi.growwmf.in/v1/api/mf-data/v2/files", headers={"User-Agent": UA}), timeout=90).read().decode()
            for h in set(re.findall(r'https://[^"]+?\.xlsx?', t)):
                out.append({"text": "", "href": h, "context": ""})
        except Exception as e:
            print(f"! groww list: {e}", file=sys.stderr)
    elif kind == "pgim":
        try:
            req = urllib.request.Request("https://www.pgimindia.com/api/v1/brochure/published/disclosure",
                                         data=json.dumps({"headerId": 2, "sectionId": "SECTION_747960037", "source": "W", "branchCode": None}).encode(),
                                         headers={"Content-Type": "application/json", "User-Agent": UA})
            t = urllib.request.urlopen(req, timeout=120).read().decode()
            for h, d in re.findall(r'"pdfPath":"([^"]+)","dateMonthYear":"([^"]+)"', t):
                out.append({"text": d, "href": urllib.parse.quote(h, safe=":/"), "context": d})
        except Exception as e:
            print(f"! pgim list: {e}", file=sys.stderr)
    return out


def files_by_month(amc: str, cfg: dict, links: list) -> dict:
    pick, skip = re.compile(cfg["pick"], re.I), re.compile(cfg.get("skip") or r"^\b$", re.I)
    out = defaultdict(list)
    for l in links:
        href = urllib.parse.unquote(l["href"])
        hay = f"{l['text']} {href} {l.get('context', '')}"
        if not re.search(r"\.(xlsx?|xlsm|zip)(\?|$)", l["href"], re.I) and not cfg.get("any_ext"):
            continue
        if not pick.search(hay) or skip.search(href + " " + l["text"]):
            continue
        m = parse_month(href.split("?")[0].rsplit("/", 1)[-1]) or parse_month(l["text"]) or parse_month(l.get("context", ""))
        if m and l["href"] not in out[m]:
            out[m].append(l["href"])
    return out


MON_FULL = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
MON_END = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]


def guess_prev_url(u: str, m: str, pm: str):
    """Swap the month in a file name ('alpha_nov2026.xlsx' -> 'alpha_oct2026.xlsx'); None if no month token found."""
    y, mo = int(m[:4]), int(m[5:])
    py, pmo = int(pm[:4]), int(pm[5:])
    base = u.rsplit("/", 1)
    name = base[-1]
    subs = [
        (f"{MON_FULL[mo-1]}{y}", f"{MON_FULL[pmo-1]}{py}"), (f"{MON_FULL[mo-1][:3]}{y}", f"{MON_FULL[pmo-1][:3]}{py}"),
        (f"{MON_FULL[mo-1][:3].lower()}{y}", f"{MON_FULL[pmo-1][:3].lower()}{py}"),
        (f"{MON_FULL[mo-1].lower()}{y}", f"{MON_FULL[pmo-1].lower()}{py}"),
    ]
    for a, b in subs:
        if a in name:
            return base[0] + "/" + name.replace(a, b) if len(base) == 2 else name.replace(a, b)
    return None


def parse_files(urls: list, tolerant: bool = False) -> dict:
    """{scheme name: [[isin, qty, pct], ...]} for active equity/hybrid schemes in these workbooks."""
    schemes = {}
    for u in urls:
        try:
            content = fetch(u)
        except Exception as e:
            if not tolerant:
                raise
            print(f"   skip {u.rsplit('/', 1)[-1][:60]}: {str(e)[:60]}", file=sys.stderr)
            continue
        found = list(mf_parse.parse_workbook(content, u.split("?")[0]))
        for name, rows in found:
            if len(found) == 1 and " " not in name.strip():  # a sheet code like 'Samflex': name it from the file
                stem = re.sub(r"\.(xlsx?|xlsm)$", "", urllib.parse.unquote(u.split("?")[0].rsplit("/", 1)[-1]), flags=re.I)
                stem = re.sub(r"^.*?20\d\d[_\- ]+", "", stem)          # drop '..._November_2026_'
                stem = re.sub(r"[_\- ]+\d{6,}$", "", stem)             # drop '_1796878962'
                stem = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", stem.replace("_", " "))
                if re.search(r"\bfund\b", stem, re.I):
                    name = re.sub(r"\s+", " ", stem).strip()
            if not mf_parse.is_active_equity(name):
                continue
            agg = {}
            for r in rows:  # a stock can appear twice (e.g. partly paid); add them up
                a = agg.setdefault(r["isin"], [r["isin"], 0.0, 0.0])
                a[1] += r["qty"]
                a[2] += r["pct"] or 0.0
            key = name if name not in schemes else f"{name} ({len(schemes)})"
            schemes[key] = [[i, round(q), round(p, 3)] for i, q, p in agg.values()]
    return schemes


def isin_map(universe: dict) -> dict:
    sys.path.insert(0, str(ROOT / "pipeline"))
    from update_universe import fetch_csv
    rows = fetch_csv(EQUITY_L)
    out = {}
    for r in rows:
        sym, isin = r.get("SYMBOL", ""), r.get("ISIN NUMBER", "")
        if sym in universe and isin:
            out[isin] = sym
    return out


def read_universe():
    import csv
    with open(ROOT / "pipeline" / "universe_in.csv", newline="", encoding="utf-8") as f:
        return {r["ticker"]: r for r in csv.DictReader(f)}


def split_factor(pairs):
    """Detect bonus issues and splits: most holders' share counts jump by the same ratio."""
    ratios = [c / p for p, c in pairs if p > 0 and c > 0]
    if len(ratios) < 3:
        return 1.0
    med = statistics.median(ratios)
    if med < 1.4 and med > 0.75:
        return 1.0
    close = sum(1 for r in ratios if abs(r / med - 1) < 0.02)
    return med if close >= 0.6 * len(ratios) else 1.0


def build_outputs(cur: dict, prev: dict, month: str, pmonth: str, universe: dict, imap: dict, out_dir: Path):
    schemes, sidx = [], {}

    def sid(amc, name):
        k = (amc, norm_scheme(name))
        if k not in sidx:
            sidx[k] = len(schemes)
            schemes.append([name, amc])
        return sidx[k]

    hold = defaultdict(dict)     # ticker -> {scheme id: (qty, pct)}
    phold = defaultdict(dict)    # previous month, only for fund houses with both months
    both = [a for a in cur if a in prev]
    cur_schemes = set()
    for amc, st in cur.items():
        for name, rows in st["schemes"].items():
            i = sid(amc, name)
            cur_schemes.add(i)
            for isin, q, p in rows:
                t = imap.get(isin)
                if t:
                    hold[t][i] = (q, p)
    prev_schemes = set()
    for amc in both:
        for name, rows in prev[amc]["schemes"].items():
            i = sid(amc, name)
            prev_schemes.add(i)
            for isin, q, p in rows:
                t = imap.get(isin)
                if t:
                    phold[t][i] = (q, p)
    comparable = cur_schemes & prev_schemes  # schemes present in both months' files

    amc_names = sorted(cur)
    amc_ix = {a: k for k, a in enumerate(amc_names)}
    rows, detail, by_amc = {}, {}, {}
    fund_moves = defaultdict(lambda: {"new": [], "exit": [], "add": [], "trim": []})
    for t in set(hold) | set(phold):
        h, ph = hold.get(t, {}), phold.get(t, {})
        f = split_factor([(ph[i][0], h[i][0]) for i in comparable if i in h and i in ph])
        qty = sum(q for q, _ in h.values())
        shares = float(universe.get(t, {}).get("shares") or 0)
        cq = sum(h[i][0] / f for i in comparable if i in h)
        pq = sum(ph[i][0] for i in comparable if i in ph)
        new = [i for i in comparable if i in h and i not in ph]
        exit_ = [i for i in comparable if i in ph and i not in h]
        add, trim = [], []
        for i in comparable:
            if i in h and i in ph and ph[i][0] > 0:
                ch = (h[i][0] / f / ph[i][0] - 1) * 100
                if ch >= 1:
                    add.append((i, ch))
                elif ch <= -1:
                    trim.append((i, ch))
        for i in new:
            fund_moves[i]["new"].append(t)
        for i in exit_:
            fund_moves[i]["exit"].append(t)
        for i, ch in add:
            fund_moves[i]["add"].append([t, round(ch, 1)])
        for i, ch in trim:
            fund_moves[i]["trim"].append([t, round(ch, 1)])
        if not h and not exit_:
            continue
        chg = round((cq / pq - 1) * 100, 1) if pq > 0 else (None if not cq else 100.0)
        # What each fund house did: [house, schemes holding, shares now, shares now (compared schemes), shares before, new, sold out, added, trimmed, largest % of a scheme]
        per = {}
        new_s, exit_s = set(new), set(exit_)
        add_s, trim_s = {i for i, _ in add}, {i for i, _ in trim}
        for i in set(h) | set(i for i in ph if i in comparable):
            a = schemes[i][1]
            x = per.setdefault(a, [amc_ix[a], 0, 0.0, 0.0, 0.0, 0, 0, 0, 0, 0.0, False])
            if i in h:
                x[1] += 1
                x[2] += h[i][0]
                x[9] = max(x[9], h[i][1] or 0)
            if i in comparable:
                x[10] = True
                if i in h:
                    x[3] += h[i][0]          # in today's shares
                if i in ph:
                    x[4] += ph[i][0] * f     # last month, adjusted for bonus issues and splits
            x[5] += i in new_s
            x[6] += i in exit_s
            x[7] += i in add_s
            x[8] += i in trim_s
        houses = []
        buy = sell = 0
        for a, x in per.items():
            cmp_ = x.pop()
            if cmp_:
                if x[4] == 0 and x[3] > 0 or x[4] > 0 and x[3] >= x[4] * 1.02:
                    buy += 1
                elif x[4] > 0 and x[3] <= x[4] * 0.98:
                    sell += 1
            houses.append([x[0], x[1], round(x[2]), round(x[3]) if cmp_ else None, round(x[4]) if cmp_ else None, x[5], x[6], x[7], x[8], round(x[9], 2)])
        houses.sort(key=lambda x: -x[2])
        by_amc[t] = houses
        max_pct = max((x[9] for x in houses), default=0)
        rows[t] = [len(h), round(qty), round(qty / shares * 100, 2) if shares else None, chg, len(new), len(exit_), len(add), len(trim),
                   sum(1 for x in houses if x[1]), buy, sell, max_pct, round(cq * f), round(pq * f)]
        top = sorted(h.items(), key=lambda kv: -kv[1][0])[:30]
        det = [[i, round(q), round(p, 2), round(ph[i][0] * f) if i in ph else (-1 if i in comparable else None)] for i, (q, p) in top]
        det += [[i, 0, 0, round(ph[i][0] * f)] for i in sorted(exit_, key=lambda i: -ph[i][0])[:10]]
        detail[t] = det

    amcs = [{"name": a, "month": cur[a]["month"], "schemes": len(cur[a]["schemes"]), "compared": a in both} for a in sorted(cur)]
    summary = {"month": month, "prev": pmonth, "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "amcs": amcs, "schemes": len(cur_schemes), "fields": ["schemes", "qty", "stakePct", "chgPct", "new", "exit", "added", "trimmed", "houses", "housesBuy", "housesSell", "maxPct", "cmpQty", "prevQty"],
               "rows": rows}
    (out_dir / "IN-mf.json").write_text(json.dumps(summary, separators=(",", ":")), encoding="utf-8")
    (out_dir / "IN-mf-detail.json").write_text(json.dumps({"month": month, "prev": pmonth, "schemes": schemes, "rows": detail}, separators=(",", ":")), encoding="utf-8")
    (out_dir / "IN-mf-amc.json").write_text(json.dumps({"month": month, "prev": pmonth, "amcs": amc_names,
        "fields": ["house", "schemes", "qty", "cmpQty", "prevQty", "new", "exit", "added", "trimmed", "maxPct"], "rows": by_amc}, separators=(",", ":")), encoding="utf-8")
    funds = []
    for i in sorted(cur_schemes, key=lambda i: (schemes[i][1], schemes[i][0])):
        mv = fund_moves.get(i, {"new": [], "exit": [], "add": [], "trim": []})
        n_hold = sum(1 for t in hold if i in hold[t])
        funds.append({"n": schemes[i][0], "a": schemes[i][1], "h": n_hold, "cmp": i in comparable,
                      "new": mv["new"], "exit": mv["exit"],
                      "add": sorted(mv["add"], key=lambda x: -x[1]), "trim": sorted(mv["trim"], key=lambda x: x[1])})
    (out_dir / "IN-mf-funds.json").write_text(json.dumps({"month": month, "prev": pmonth, "funds": funds}, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {len(rows)} stocks, {len(funds)} schemes from {len(amcs)} fund houses ({len(both)} compared with {pmonth})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "data"))
    ap.add_argument("--only", nargs="*", help="limit to these fund houses (names as in AMCS)")
    ap.add_argument("--links", help="reuse a saved links file instead of opening the pages")
    a = ap.parse_args()
    out_dir = Path(a.out)
    amcs = {k: v for k, v in AMCS.items() if not a.only or k in a.only}

    if a.links:
        links = json.loads(Path(a.links).read_text())
    else:
        cfg = STATE / "_links_cfg.json"
        STATE.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({k: {**{x: v[x] for x in ("url", "clicks", "pages", "next", "custom", "form", "submit", "formOnce") if x in v}, "expect": v["pick"]} for k, v in amcs.items() if "url" in v}))
        lp = STATE / "_links.json"
        subprocess.run(["node", str(ROOT / "pipeline" / "mf_links.js"), str(cfg), str(lp)], check=True)
        links = json.loads(lp.read_text())
        cfg.unlink(missing_ok=True)
        lp.unlink(missing_ok=True)

    states = {}

    def st(m):
        if m not in states:
            states[m] = load_state(m)
        return states[m]

    latest = {}
    for amc, cfg in amcs.items():
        found = api_links(cfg["api"]) if cfg.get("api") else links.get(amc, {}).get("links", [])
        by = files_by_month(amc, cfg, found)
        if not by:
            print(f"! {amc}: no monthly portfolio links found ({links.get(amc, {}).get('error', '')})", file=sys.stderr)
            continue
        months = sorted(by)[::-1][:2]
        if len(months) == 1 and cfg.get("guess_prev"):
            pm = prev_month(months[0])
            guessed = [g for g in (guess_prev_url(u, months[0], pm) for u in by[months[0]]) if g]
            if guessed:
                by[pm] = guessed
                months.append(pm)
        latest[amc] = months[0]
        for m in months:
            if amc in st(m):
                continue
            urls = by[m] if cfg.get("multi") else by[m][:1]
            try:
                sch = parse_files(urls, tolerant=bool(cfg.get("multi")))
            except Exception as e:
                print(f"! {amc} {m}: {e}", file=sys.stderr)
                continue
            if not sch:
                print(f"! {amc} {m}: no equity schemes read", file=sys.stderr)
                continue
            st(m)[amc] = {"month": m, "files": urls, "schemes": sch}
            print(f"{amc} {m}: {len(sch)} schemes, {sum(len(v) for v in sch.values())} holdings")
    # Files dropped by hand into pipeline/mf_manual/<Fund house>/ (for sites that refuse automated visitors).
    manual = ROOT / "pipeline" / "mf_manual"
    for f in sorted(manual.glob("*/*")) if manual.exists() else []:
        if f.suffix.lower() not in (".xls", ".xlsx", ".xlsm", ".zip"):
            continue
        amc, m = f.parent.name, parse_month(f.name)
        if not m:
            print(f"! manual file {f.name}: put the month in the file name, e.g. 'November 2026'", file=sys.stderr)
            continue
        if amc in st(m) and f.name in [Path(u).name for u in st(m)[amc].get("files", [])]:
            continue
        sch = {}
        for name, rows in mf_parse.parse_workbook(f.read_bytes(), f.name):
            if mf_parse.is_active_equity(name):
                agg = {}
                for r in rows:
                    x = agg.setdefault(r["isin"], [r["isin"], 0.0, 0.0])
                    x[1] += r["qty"]
                    x[2] += r["pct"] or 0.0
                sch[name] = [[i, round(q), round(p, 3)] for i, q, p in agg.values()]
        if sch:
            prev = st(m).get(amc, {"month": m, "files": [], "schemes": {}})
            prev["schemes"].update(sch)
            prev["files"] = prev.get("files", []) + [f.name]
            st(m)[amc] = prev
            print(f"{amc} {m} (manual): {len(sch)} schemes")
    for m, s in states.items():
        if s:
            save_state(m, s)

    # Report the newest month that most fund houses have published.
    have = sorted({p.name[:7] for p in STATE.glob("20??-??.json.gz")})
    if not have:
        print("no holdings collected", file=sys.stderr)
        return 1
    counts = {m: len(load_state(m)) for m in have}
    best = max(counts.values())
    month = max(m for m in have if counts[m] >= max(1, best // 2))
    pmonth = prev_month(month)
    for old in have:  # keep three months of snapshots
        if old < prev_month(pmonth):
            (STATE / f"{old}.json.gz").unlink()
    universe = read_universe()
    imap = isin_map(universe)
    build_outputs(load_state(month), load_state(pmonth), month, pmonth, universe, imap, out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
