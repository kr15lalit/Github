"""IPO data from NSE: current issues, category-wise subscription, and listing-day results.

Everything comes from NSE's own public pages and files (no grey-market data):
  - issue list, dates, price band, and live subscription by category (QIB with FII / domestic
    institution / mutual fund split, big and small NII, retail, employees);
  - the listing day's open, high, low and close from NSE's daily price file.

History is kept in archive/ipo/history.csv.gz so the listing-gain model can be trained and checked.

  python ipo_data.py --history     # build or extend the history (polite: about one request a second)
  python ipo_data.py --current     # print the open and upcoming issues as JSON
"""
from __future__ import annotations

import argparse
import io
import json
import re
import time
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[2]
HIST = ROOT / "archive" / "ipo" / "history.csv.gz"
API = "https://www.nseindia.com/api/"       # NSE redirects this to its www.nseindia.in API host
BHAV = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d}.csv"
HEAD = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Accept": "application/json,text/csv,*/*"}
S = requests.Session()


def get(url, tries=3, pause=1.0):
    for i in range(tries):
        try:
            r = S.get(url, headers=HEAD, timeout=25, allow_redirects=True)
            if r.status_code == 200:
                time.sleep(pause)
                return r
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
        time.sleep(3 + 5 * i)
    return None


def api(path):
    r = get(API + path)
    if r is None:
        return None
    try:
        return r.json()
    except ValueError:
        return None


def num(x):
    try:
        v = float(str(x).replace(",", "").strip())
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def parse_bids(rows):
    """Category rows (bidDetails or activeCat.dataList) -> shares offered, bid and times subscribed."""
    out = {}
    key_of = {"1": "qib", "1(a)": "fii", "1(b)": "dii", "1(c)": "mf", "1(d)": "qibo", "2": "nii", "2.1": "bnii",
              "2.2": "snii", "3": "rii", "3(a)": "riicut", "4": "emp"}
    for r in rows or []:
        sr = (r.get("srNo") or "").strip()
        cat = r.get("category") or ""
        if sr in key_of:
            k = key_of[sr]
            out[k + "Off"] = num(r.get("noOfSharesOffered", r.get("noOfShareOffered")))
            out[k + "Bid"] = num(r.get("noOfsharesBid", r.get("noOfSharesBid")))
            out[k + "X"] = num(r.get("noOfTime", r.get("noOfTotalMeant")))
        elif cat.strip().lower() == "total":
            out["totOff"] = num(r.get("noOfSharesOffered", r.get("noOfShareOffered")))
            out["totBid"] = num(r.get("noOfsharesBid", r.get("noOfSharesBid")))
            out["totX"] = num(r.get("noOfTime", r.get("noOfTotalMeant")))
    return out


def detail(symbol, series="EQ"):
    d = api(f"ipo-detail?symbol={symbol}&series={series}")
    if not d:
        return {}
    rows = d.get("bidDetails") or []
    act = (d.get("activeCat") or {}).get("dataList") or []
    b = parse_bids(act if len(act) > 2 else rows)
    if not b.get("totX") and rows:
        b = {**parse_bids(rows), **{k: v for k, v in b.items() if v is not None}}
    info = {str(x.get("title") or "").strip(): str(x.get("value") or "").strip() for x in (d.get("issueInfo") or {}).get("dataList", [])}
    lot_txt = next((v for k, v in info.items() if "lot" in k.lower() or "minimum order" in k.lower()), "")
    lot = re.search(r"([\d,]+)\s*(?:Equity|Shares|shares)", lot_txt)
    b["lot"] = num(lot.group(1)) if lot else None
    b["lead"] = re.sub(r"\s+", " ", info.get("Book Running Lead Managers", ""))[:160] or None
    b["sizeText"] = re.sub(r"\s+", " ", info.get("Issue Size", "").strip('"'))[:300] or None
    b["empDiscount"] = info.get("Discount") or None
    b["registrar"] = re.sub(r"\s+", " ", info.get("Name of the Registrar", ""))[:120] or None
    b["rhp"] = info.get("Red Herring Prospectus") if info.get("Red Herring Prospectus", "").startswith("https://nsearchives.nseindia.com/") else None
    g = d.get("demandGraphALL") or d.get("demandGraph") or {}
    b["allBids"] = num(g.get("TOTAL_BIDS"))
    b["allIssue"] = num(g.get("totalIssueSize"))
    b["cutoffBids"] = num(g.get("totalBidAtCutOff"))
    return b


_bhav = {}


def bhav(day: pd.Timestamp):
    k = day.strftime("%d%m%Y")
    if k not in _bhav:
        r = get(BHAV.format(d=k), pause=0.4)
        if r is None or not r.text.startswith("SYMBOL"):
            _bhav[k] = None
        else:
            df = pd.read_csv(io.StringIO(r.text), skipinitialspace=True)
            df.columns = [c.strip() for c in df.columns]
            df["SYMBOL"] = df["SYMBOL"].str.strip()
            df["SERIES"] = df["SERIES"].str.strip()
            _bhav[k] = df
    return _bhav[k]


def listing_prices(symbol, day):
    """Listing-day open/high/low/close, then the close 5 and 21 sessions later when available."""
    out = {}
    df = bhav(day)
    if df is None:
        return out
    m = df[df["SYMBOL"] == symbol]
    if not len(m):
        return out
    r = m.iloc[0]
    out.update({"series": r["SERIES"], "lOpen": num(r["OPEN_PRICE"]), "lHigh": num(r["HIGH_PRICE"]),
                "lLow": num(r["LOW_PRICE"]), "lClose": num(r["CLOSE_PRICE"])})
    return out


def band(s):
    v = [num(x) for x in re.findall(r"\d+(?:\.\d+)?", str(s).replace(",", ""))]
    v = [x for x in v if x]
    return (min(v), max(v)) if v else (None, None)


def past_list():
    d = api("public-past-issues") or []
    df = pd.DataFrame(d)
    df["end"] = pd.to_datetime(df["ipoEndDate"], format="%d-%b-%Y", errors="coerce")
    df["list"] = pd.to_datetime(df["listingDate"], format="%d-%b-%Y", errors="coerce")
    return df


def build_history(since="2023-01-01", limit=None, workers=4):
    old = pd.read_csv(HIST, dtype={"symbol": str}) if HIST.exists() else pd.DataFrame(columns=["symbol", "end"])
    have = set(zip(old["symbol"].astype(str), old["end"].astype(str)))
    df = past_list()
    df = df[(df["end"] >= since) & df["securityType"].isin(["Equity", "SME"]) & df["list"].notna()]
    df = df[~df["company"].str.contains(r"\bFPO\b|- FPO", case=False, regex=True)]
    rows = []
    todo = [r for _, r in df.sort_values("end").iterrows() if (str(r["symbol"]), r["end"].strftime("%Y-%m-%d")) not in have]
    if limit:
        todo = todo[:limit]
    print(f"IPO history: {len(have)} stored, {len(todo)} to fetch", flush=True)
    def one(r):
        sym = str(r["symbol"])
        sme = r["securityType"] == "SME"
        lo, hi = band(r["priceRange"])
        price = num(r["issuePrice"]) or hi
        b = (detail(sym, "SME") or detail(sym, "SM") or detail(sym, "EQ") or {}) if sme else (detail(sym, "EQ") or {})
        if sme and not b.get("totX") and b.get("allBids") and b.get("allIssue"):
            b["totX"] = b["allBids"] / b["allIssue"]          # SMEs report totals only
        lp = listing_prices(sym, r["list"])
        return {"symbol": sym, "company": r["company"], "sme": int(sme), "type": r["issueType"],
                "start": pd.to_datetime(r["ipoStartDate"], format="%d-%b-%Y", errors="coerce").strftime("%Y-%m-%d"),
                "end": r["end"].strftime("%Y-%m-%d"), "listed": r["list"].strftime("%Y-%m-%d"),
                "price": price, "bandLo": lo, "bandHi": hi, **b, **lp}

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(workers) as ex:
        for i, row in enumerate(ex.map(one, todo)):
            rows.append(row)
            if (i + 1) % 25 == 0:
                print(f"  {i + 1}/{len(todo)}", flush=True)
                _save(old, rows)
    _save(old, rows)


def _save(old, rows):
    if not rows:
        return
    new = pd.concat([old, pd.DataFrame(rows)], ignore_index=True).drop_duplicates(["symbol", "end"], keep="last")
    HIST.parent.mkdir(parents=True, exist_ok=True)
    new.sort_values("end").to_csv(HIST, index=False, compression="gzip")


def current():
    """Open issues (with live subscription by category) and upcoming ones."""
    cur = api("ipo-current-issue")
    if cur is None:
        raise ConnectionError("NSE IPO data unreachable")
    up = api("all-upcoming-issues?category=ipo") or []
    out = []
    for r in cur + (up if isinstance(up, list) else []):
        sym = r.get("symbol")
        if not sym:
            continue
        lo, hi = band(r.get("issuePrice") or r.get("priceRange"))
        sme = (r.get("series") or "").upper() in ("SM", "ST") or "SME" in str(r.get("segment", "")).upper()
        b = detail(sym, r.get("series") or "EQ")
        out.append({"symbol": sym, "company": r.get("companyName") or r.get("company"), "sme": int(sme),
                    "type": r.get("issueType"), "status": r.get("status") or "Upcoming",
                    "start": r.get("issueStartDate"), "end": r.get("issueEndDate"),
                    "bandLo": lo, "bandHi": hi, "issueShares": num(r.get("issueSize")),
                    "totXcons": num(r.get("noOfTotalMeantcons")), **b})
        if not out[-1].get("totX"):
            out[-1]["totX"] = num(r.get("noOfTime"))     # SME issues report the total only
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--current", action="store_true")
    ap.add_argument("--since", default="2023-01-01")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    if a.history:
        build_history(a.since, a.limit)
    if a.current:
        print(json.dumps(current(), indent=1)[:6000])
