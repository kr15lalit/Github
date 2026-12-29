"""Rank mutual funds for long-term monthly SIPs (private Kestrel page).

Sources (both free, no login): the AMFI daily NAV file for the list of schemes and their
SEBI category, and api.mfapi.in for each scheme's NAV history. Only Direct plans, Growth option.

For each fund with at least 5 years of history it works out, from month-end NAVs:
  - rolling 3-year returns (median) and how often the fund beat its category's median
    over the same 3-year windows (consistency),
  - the return of a 5-year monthly SIP (XIRR),
  - worst fall from a peak (max drawdown) over 7 years, and downside capture against
    a Nifty 50 index fund (how much of the index's bad months it took),
  - 1, 3, 5 and 10-year returns.
Funds are scored 0-100 within their category from these. The output is JSON for the
private page's database; it is never published on the public site.

Usage: python mf_sip.py --out mf-sip.json
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import json
import re
import statistics
import time

import requests

NAVALL = "https://portal.amfiindia.com/spages/NAVAll.txt"
API = "https://api.mfapi.in/mf/"
UA = {"User-Agent": "kestrel-screener/1.0"}

# Our buckets, matched against the AMFI category text.
CATS = [
    ("index50", "Nifty 50 index", None),
    ("large", "Large Cap", r"Large Cap Fund"),
    ("flexi", "Flexi Cap", r"Flexi Cap Fund"),
    ("multi", "Multi Cap", r"Multi Cap Fund"),
    ("largemid", "Large & Mid Cap", r"Large & Mid Cap Fund"),
    ("mid", "Mid Cap", r"Mid Cap Fund"),
    ("small", "Small Cap", r"Small Cap Fund"),
    ("value", "Value / Contra", r"Value Fund|Contra Fund"),
    ("focused", "Focused", r"Focused Fund"),
    ("elss", "ELSS (tax saver)", r"ELSS"),
    ("aggr", "Aggressive Hybrid", r"Aggressive Hybrid"),
    ("baf", "Balanced Advantage", r"Balanced Advantage|Dynamic Asset Allocation"),
]
GROWTH = re.compile(r"growth|cumulative", re.I)
NOT_GROWTH = re.compile(r"idcw|dividend|bonus|payout|reinvest", re.I)
NIFTY50 = re.compile(r"nifty\s*50\b(?!\s*(equal|value|quality|momentum|low|alpha|shariah))", re.I)


def amfi_schemes():
    txt = requests.get(NAVALL, headers=UA, timeout=90).text
    cat, house, out = None, None, []
    for raw in txt.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"Open Ended Schemes\((.*)\)$", line)
        if m:
            cat = m.group(1)
            continue
        p = line.split(";")
        if len(p) != 8:
            if line.endswith("Mutual Fund"):
                house = line[: -len(" Mutual Fund")].strip()
            continue
        if not p[0].isdigit() or not cat:
            continue
        code, name, plan, opt = int(p[0]), p[3].strip(), p[4], p[5]
        if "Direct" not in plan or not (GROWTH.search(opt) or (not opt and GROWTH.search(name))) or NOT_GROWTH.search(opt + " " + name):
            continue
        key = None
        if "Index Funds" in cat and ("Equity" in cat or "Other Scheme" in cat):
            if NIFTY50.search(name) and not re.search(r"next|midcap|smallcap|\b50\s*:|500|100|elss|tax", name, re.I):
                key = "index50"
        else:
            for k, _, pat in CATS[1:]:
                if pat and re.search(pat, cat) and ("Equity" in cat or "Hybrid" in cat):
                    key = k
                    break
        if key:
            out.append({"code": code, "name": clean(name), "house": house or "", "cat": key})
    return out


def clean(name):
    n = re.sub(r"\s*[-–(]\s*(direct|dir)\b.*$", "", name, flags=re.I)
    n = re.sub(r"\s+(direct plan|direct)\b.*$", "", n, flags=re.I)
    n = re.sub(r"\s*\((erstwhile|formerly|earlier)[^)]*\)", "", n, flags=re.I)
    n = re.sub(r"\s+", " ", n).strip(" -")
    if n.upper() == n:
        keep = {"SBI", "HDFC", "ICICI", "UTI", "DSP", "HSBC", "LIC", "ITI", "JM", "BNP", "ELSS", "PGIM", "IDBI", "NJ"}
        n = " ".join(w if w in keep else w.capitalize() for w in n.split())
    return n


def history(code, cache=None):
    if cache:
        import os
        f = os.path.join(cache, f"{code}.json")
        if os.path.exists(f) and time.time() - os.path.getmtime(f) < 20 * 3600:
            return [(dt.date.fromisoformat(d), v) for d, v in json.load(open(f))]
        pts = history(code)
        if pts:
            json.dump([(d.isoformat(), v) for d, v in pts], open(f, "w"))
        return pts
    for attempt in range(3):
        try:
            r = requests.get(API + str(code), headers=UA, timeout=40)
            if r.status_code == 200:
                d = r.json().get("data") or []
                pts = []
                for x in d:
                    try:
                        v = float(x["nav"])
                        if v > 0:
                            pts.append((dt.datetime.strptime(x["date"], "%d-%m-%Y").date(), v))
                    except (ValueError, KeyError):
                        pass
                pts.sort()
                return pts
        except (requests.RequestException, ValueError):
            pass
        time.sleep(1.5 * (attempt + 1))
    return []


def month_ends(pts):
    """Last NAV of each calendar month, as {(y, m): nav}."""
    me = {}
    for d, v in pts:
        if v > 0:
            me[(d.year, d.month)] = v
    return me


def add_months(ym, k):
    y, m = ym
    t = y * 12 + (m - 1) + k
    return (t // 12, t % 12 + 1)


def cagr(a, b, years):
    return ((b / a) ** (1 / years) - 1) * 100 if a and b and years > 0 else None


def point_return(pts, years):
    if not pts:
        return None
    end_d, end_v = pts[-1]
    target = end_d - dt.timedelta(days=round(365.25 * years))
    if pts[0][0] > target + dt.timedelta(days=10):
        return None
    lo = None
    for d, v in pts:
        if d <= target:
            lo = v
        else:
            break
    return cagr(lo, end_v, years) if years >= 1 else ((end_v / lo - 1) * 100 if lo else None)


def xirr(flows):
    """flows: [(date, amount)], negative = invested."""
    def npv(r):
        t0 = flows[0][0]
        return sum(a / (1 + r) ** ((d - t0).days / 365.25) for d, a in flows)
    lo, hi = -0.9, 3.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2 * 100


def sip_return(pts, years=5):
    """XIRR of investing the same amount on the first NAV day of each month for `years` years."""
    if not pts:
        return None
    end_d, end_v = pts[-1]
    start = dt.date(end_d.year - years, end_d.month, 1)
    if pts[0][0] > start + dt.timedelta(days=10):
        return None
    firsts, seen = [], set()
    for d, v in pts:
        if d >= start and (d.year, d.month) not in seen and (d.year, d.month) != (end_d.year, end_d.month):
            seen.add((d.year, d.month))
            firsts.append((d, v))
    if len(firsts) < years * 12 - 2:
        return None
    units = sum(1000 / v for _, v in firsts)
    flows = [(d, -1000.0) for d, _ in firsts] + [(end_d, units * end_v)]
    return xirr(flows)


def max_drawdown(pts, years=7):
    if not pts:
        return None
    start = pts[-1][0] - dt.timedelta(days=round(365.25 * years))
    peak, mdd = 0, 0
    for d, v in pts:
        if d < start:
            continue
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return mdd * 100


def monthly_returns(me, months):
    keys = sorted(me)[-months - 1:]
    return {k: me[k] / me[p] - 1 for p, k in zip(keys, keys[1:]) if add_months(p, 1) == k}


def downside_capture(fr, br):
    ks = [k for k in br if k in fr and br[k] < 0]
    if len(ks) < 8:
        return None
    return sum(fr[k] for k in ks) / sum(br[k] for k in ks) * 100


def rolling(me, years=3, lookback_years=10):
    """{end month: rolling CAGR} for windows ending in the last `lookback_years` years."""
    if not me:
        return {}
    last = max(me)
    first_end = add_months(last, -12 * lookback_years)
    out = {}
    for k in me:
        if k < first_end:
            continue
        s = add_months(k, -12 * years)
        if s in me:
            out[k] = cagr(me[s], me[k], years)
    return out


def pct_rank(vals, v, higher=True):
    xs = [x for x in vals if x is not None]
    if v is None or len(xs) < 2:
        return 0.5
    below = sum(1 for x in xs if (x < v if higher else x > v))
    eq = sum(1 for x in xs if x == v)
    return (below + 0.5 * (eq - 1)) / (len(xs) - 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="mf-sip.json")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--cache", help="folder to keep NAV histories between runs")
    a = ap.parse_args()
    if a.cache:
        import os
        os.makedirs(a.cache, exist_ok=True)

    schemes = amfi_schemes()
    # The same fund can appear twice (e.g. a renamed plan); keep one per (category, name).
    seen, uniq = set(), []
    for s in schemes:
        k = (s["cat"], s["name"].lower())
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    print(f"{len(uniq)} direct growth schemes in {len(CATS)} categories")

    hist = {}
    with cf.ThreadPoolExecutor(a.workers) as ex:
        for s, pts in zip(uniq, ex.map(lambda s: history(s["code"], a.cache), uniq)):
            hist[s["code"]] = pts
    today = max((p[-1][0] for p in hist.values() if p), default=dt.date.today())

    # Benchmark for downside capture: the oldest Nifty 50 index fund.
    idx = [s for s in uniq if s["cat"] == "index50" and hist.get(s["code"])]
    bench = min(idx, key=lambda s: hist[s["code"]][0][0]) if idx else None
    bme = month_ends(hist[bench["code"]]) if bench else {}
    bret = monthly_returns(bme, 60)

    funds = []
    for s in uniq:
        pts = hist.get(s["code"]) or []
        if len(pts) < 200 or (today - pts[-1][0]).days > 10:
            continue  # too new, or no longer reporting a NAV
        me = month_ends(pts)
        age = (pts[-1][0] - pts[0][0]).days / 365.25
        f = dict(s)
        f.update({
            "age": round(age, 1), "nav": pts[-1][1], "navDate": pts[-1][0].isoformat(),
            "r1": point_return(pts, 1), "r3": point_return(pts, 3), "r5": point_return(pts, 5), "r10": point_return(pts, 10),
            "sip5": sip_return(pts, 5), "sip3": sip_return(pts, 3),
            "mdd": max_drawdown(pts, 5), "dcap": downside_capture(monthly_returns(me, 60), bret),
            "roll": rolling(me, 3, 2),
        })
        vals = list(monthly_returns(me, 60).values())
        f["vol"] = statistics.pstdev(vals) * (12 ** 0.5) * 100 if len(vals) > 24 else None
        funds.append(f)

    out_cats = []
    for key, label, _ in CATS:
        fs = [f for f in funds if f["cat"] == key]
        if not fs:
            continue
        # Category median of each 3-year window, then how often each fund beat it.
        months = sorted({k for f in fs for k in f["roll"]})
        med = {k: statistics.median([f["roll"][k] for f in fs if k in f["roll"]]) for k in months
               if sum(1 for f in fs if k in f["roll"]) >= 3}
        for f in fs:
            ks = [k for k in f["roll"] if k in med]
            f["beat"] = sum(1 for k in ks if f["roll"][k] > med[k]) / len(ks) * 100 if len(ks) >= 12 else None
            f["rollMed"] = statistics.median([f["roll"][k] for k in ks]) if len(ks) >= 12 else None
            f["rollMin"] = min(f["roll"][k] for k in ks) if len(ks) >= 12 else None
        # Every ranked fund is judged on the same windows: rolling 3-year returns ending in the last
        # 2 years and the worst fall in the last 5, so a young fund that missed a crash isn't favoured.
        if key == "index50":
            ok = [f for f in fs if f["age"] >= 3 and f["r3"] is not None]
        else:
            ok = [f for f in fs if f["age"] >= 5 and f["sip5"] is not None and f["beat"] is not None]
        for f in fs:
            if f not in ok:
                f["score"] = None
                continue
            if key == "index50":
                # Index funds track the same index: the best one simply loses least to costs.
                s = 0.6 * pct_rank([x["r3"] for x in ok], f["r3"]) + 0.4 * pct_rank([x["r1"] for x in ok], f["r1"])
            else:
                s = (0.20 * pct_rank([x["rollMed"] for x in ok], f["rollMed"])
                     + 0.20 * pct_rank([x["beat"] for x in ok], f["beat"])
                     + 0.20 * pct_rank([x["sip5"] for x in ok], f["sip5"])
                     + 0.15 * pct_rank([x["mdd"] for x in ok], f["mdd"])            # less negative is better
                     + 0.15 * pct_rank([x["dcap"] for x in ok], f["dcap"], higher=False)
                     + 0.10 * min(f["age"], 10) / 10)                              # longer track record
            f["score"] = round(s * 100)
        fs.sort(key=lambda f: (f["score"] is None, -(f["score"] or 0), -(f["r3"] or -99)))
        rnd = lambda v, d=1: None if v is None else round(v, d)
        stat = lambda k: rnd(statistics.median([f[k] for f in ok if f[k] is not None])) if any(f[k] is not None for f in ok) else None
        out_cats.append({
            "key": key, "label": label, "n": len(fs), "ranked": len(ok),
            "median": {k: stat(k) for k in ("r1", "r3", "r5", "sip5", "mdd", "dcap", "rollMed")},
            "funds": [[f["code"], f["name"], f["house"], f["score"], rnd(f["age"]), rnd(f["r1"]), rnd(f["r3"]), rnd(f["r5"]), rnd(f["r10"]),
                       rnd(f["sip5"]), rnd(f["sip3"]), rnd(f["rollMed"]), rnd(f["rollMin"]), rnd(f["beat"], 0), rnd(f["mdd"]), rnd(f["dcap"], 0),
                       rnd(f["vol"]), round(f["nav"], 2)] for f in fs[:15]],
        })
        print(f"{label}: {len(fs)} funds, {len(ok)} ranked; top: {fs[0]['name'] if fs else '-'}")

    doc = {
        "asOf": today.isoformat(), "built": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "bench": bench["name"] if bench else None,
        "fields": ["code", "name", "house", "score", "age", "r1", "r3", "r5", "r10", "sip5", "sip3", "rollMed", "rollMin", "beat", "mdd", "dcap", "vol", "nav"],
        "cats": out_cats,
    }
    with open(a.out, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    print(f"OK wrote {a.out}: {sum(len(c['funds']) for c in out_cats)} funds in {len(out_cats)} categories, NAVs to {today}")


if __name__ == "__main__":
    main()
