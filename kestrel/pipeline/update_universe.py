#!/usr/bin/env python3
"""Rebuild pipeline/universe_in.csv from NSE's official lists.

* Stocks:      every NSE main-board equity in series EQ or BE (EQUITY_L.csv from NSE archives).
* Market cap:  index membership, mirroring AMFI's buckets — Nifty 100 = LC, Midcap 150 = MC,
               Smallcap 250 = SC, everything else = MI (micro).
* Sector:      Yahoo Finance's industry classification. Looked up once per symbol and kept in the
               CSV, so later runs only look up newly listed companies (use --refresh-sectors to redo all).
* Extras:      trading series (EQ / BE), F&O membership (NSE's F&O lot-size list), the most specific
               Nifty index the stock belongs to, and shares outstanding (from Yahoo, re-checked every
               30 days, at most --max-shares lookups per run) so the screener can show market cap in ₹ Cr.
               The US list (universe_us.csv) gets its shares outstanding refreshed the same way.

If NSE can't be reached the existing CSV is left untouched, so the build never breaks.

Usage:  python pipeline/update_universe.py [--refresh-sectors] [--max-shares N]
"""
from __future__ import annotations

import argparse
import csv
import io
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "pipeline" / "universe_in.csv"
US_PATH = ROOT / "pipeline" / "universe_us.csv"
FO_LIST = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
# most specific index first: a Nifty 50 stock is also in the Nifty 100, but we label it "Nifty 50"
INDEX_LISTS = [("Nifty 50", "ind_nifty50list.csv"), ("Next 50", "ind_niftynext50list.csv"),
               ("Midcap 150", "ind_niftymidcap150list.csv"), ("Smallcap 250", "ind_niftysmallcap250list.csv"),
               ("Microcap 250", "ind_niftymicrocap250_list.csv")]
SHARES_MAX_AGE = timedelta(days=30)
FIELDS = ["ticker", "name", "sector", "cap", "yahoo", "sector_source", "series", "fo", "index", "shares", "shares_date"]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
EQUITY_L = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
INDEX = "https://www.niftyindices.com/IndexConstituent/{}"
CAP_LISTS = [("LC", "ind_nifty100list.csv"), ("MC", "ind_niftymidcap150list.csv"), ("SC", "ind_niftysmallcap250list.csv")]
BROAD = "ind_niftytotalmarket_list.csv"  # NSE's broad industry, used if Yahoo has none
SERIES = {"EQ", "BE"}


def fetch_csv(url: str) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/csv,*/*"})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = r.read().decode("utf-8-sig", errors="replace")
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(io.StringIO(text))]


def clean_name(n: str) -> str:
    for suf in (" Limited", " Ltd.", " Ltd"):
        if n.endswith(suf):
            n = n[: -len(suf)]
    return n.strip()


def yahoo_industry(symbol: str):
    import time
    import yfinance as yf
    for attempt in range(3):  # Yahoo rate-limits bursts; back off and retry
        try:
            info = yf.Ticker(symbol + ".NS").info
            return symbol, (info.get("industry") or "").strip() or None
        except Exception:
            time.sleep(3 * (attempt + 1))
    return symbol, None


def yahoo_shares(symbol: str):
    """Shares outstanding (None if Yahoo has none). `symbol` is the full Yahoo symbol."""
    import yfinance as yf
    for attempt in range(3):
        try:
            t = yf.Ticker(symbol)
            n = None
            try:
                n = t.fast_info.get("shares")
            except Exception:
                pass
            if not n:
                n = t.info.get("sharesOutstanding")
            return symbol, int(n) if n else None
        except Exception:
            time.sleep(3 * (attempt + 1))
    return symbol, None


def refresh_shares(rows, ysym, limit, label):
    """Fill/refresh the shares column in place for rows that are missing or older than 30 days."""
    today = date.today()
    def stale(r):
        try:
            return not r.get("shares") or today - date.fromisoformat(r.get("shares_date") or "2000-01-01") > SHARES_MAX_AGE
        except ValueError:
            return True
    todo = [r for r in rows if stale(r)]
    todo.sort(key=lambda r: (bool(r.get("shares")), r.get("shares_date") or ""))  # never-fetched first
    todo = todo[:limit]
    if not todo:
        return
    print(f"[{label}] looking up shares outstanding for {len(todo)} symbols …", flush=True)
    got = 0
    with ThreadPoolExecutor(max_workers=3) as ex:
        for r, (_, n) in zip(todo, ex.map(yahoo_shares, [ysym(r) for r in todo])):
            if n:
                r["shares"], r["shares_date"] = str(n), today.isoformat()
                got += 1
    print(f"[{label}] shares found for {got}/{len(todo)}", flush=True)


def update_us(limit):
    if not US_PATH.exists():
        return
    with open(US_PATH, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    fields = list(rows[0].keys()) if rows else []
    for extra in ("shares", "shares_date"):
        if extra not in fields:
            fields.append(extra)
    refresh_shares(rows, lambda r: r.get("yahoo") or r["ticker"], limit, "US")
    with open(US_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh-sectors", action="store_true", help="look up every stock's industry again")
    ap.add_argument("--max-shares", type=int, default=400, help="max shares-outstanding lookups per run")
    a = ap.parse_args()

    try:
        eq = [r for r in fetch_csv(EQUITY_L) if r.get("SERIES") in SERIES]
        caps = {}
        for cap, f in CAP_LISTS:
            for r in fetch_csv(INDEX.format(f)):
                caps.setdefault(r["Symbol"], cap)
        try:
            broad = {r["Symbol"]: r["Industry"] for r in fetch_csv(INDEX.format(BROAD))}
        except Exception:
            broad = {}
        index_of = {}
        for name, f in INDEX_LISTS:
            try:
                for r in fetch_csv(INDEX.format(f)):
                    index_of.setdefault(r["Symbol"], name)
            except Exception as e:
                print(f"  ! index list {f}: {e}", file=sys.stderr)
        try:
            fo = {(r.get("SYMBOL") or "").strip() for r in fetch_csv(FO_LIST)}
            fo = {x for x in fo if x and not x.startswith(("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"))}
        except Exception as e:
            print(f"  ! F&O list: {e}", file=sys.stderr)
            fo = None
    except Exception as e:
        print(f"Could not reach NSE ({e}); keeping existing {CSV_PATH.name}", file=sys.stderr)
        return

    if len(eq) < 1000:
        print(f"NSE list looks incomplete ({len(eq)} rows); keeping existing {CSV_PATH.name}", file=sys.stderr)
        return

    old = {}
    if CSV_PATH.exists():
        with open(CSV_PATH, newline="", encoding="utf-8") as f:
            old = {r["ticker"]: r for r in csv.DictReader(f)}

    need = [r["SYMBOL"] for r in eq if a.refresh_sectors or not old.get(r["SYMBOL"], {}).get("sector_source") == "yahoo"]
    found = {}
    if need:
        print(f"Looking up industry for {len(need)} symbols …", flush=True)
        with ThreadPoolExecutor(max_workers=3) as ex:
            for i, (s, ind) in enumerate(ex.map(yahoo_industry, need), 1):
                found[s] = ind
                if i % 250 == 0:
                    print(f"  {i}/{len(need)}", flush=True)

    rows = []
    for r in eq:
        s = r["SYMBOL"]
        prev = old.get(s, {})
        if s in found and found[s]:
            sector, src = found[s], "yahoo"
        elif prev.get("sector_source") == "yahoo":
            sector, src = prev["sector"], "yahoo"
        else:
            sector, src = broad.get(s) or "Unclassified", "nse"
        rows.append({"ticker": s, "name": clean_name(r.get("NAME OF COMPANY", s)), "sector": sector,
                     "cap": caps.get(s, "MI"), "yahoo": prev.get("yahoo", ""), "sector_source": src,
                     "series": r.get("SERIES", "EQ"),
                     "fo": ("1" if s in fo else "0") if fo is not None else prev.get("fo", "0"),
                     "index": index_of.get(s, ""),
                     "shares": prev.get("shares", ""), "shares_date": prev.get("shares_date", "")})
    rows.sort(key=lambda x: x["ticker"])
    refresh_shares(rows, lambda r: (r.get("yahoo") or r["ticker"] + ".NS"), a.max_shares, "IN")

    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    by_cap = {c: sum(1 for x in rows if x["cap"] == c) for c in ("LC", "MC", "SC", "MI")}
    print(f"Wrote {len(rows)} stocks to {CSV_PATH.relative_to(ROOT)} {by_cap}; "
          f"{sum(1 for x in rows if x['sector_source'] == 'yahoo')} with Yahoo industry, "
          f"{sum(1 for x in rows if x['fo'] == '1')} F&O, {sum(1 for x in rows if x['index'])} in a Nifty index, "
          f"{sum(1 for x in rows if x['shares'])} with shares outstanding", flush=True)
    update_us(a.max_shares)


if __name__ == "__main__":
    main()
