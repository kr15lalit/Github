#!/usr/bin/env python3
"""Decide whether a scheduled run needs to rebuild the site, so backup runs can exit in a minute.

Rebuild when the published data is missing the latest completed trading day for India or the US,
or when that day is still marked provisional (built from hourly bars). Prints the reason and, inside
GitHub Actions, writes `refresh=true|false` to $GITHUB_OUTPUT. Any error means "refresh" (fail safe).

Usage:  python pipeline/needs_refresh.py --site https://<user>.github.io/<repo>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

import pandas as pd

MARKETS = {  # index symbol, exchange time zone, time after which today's bar is final
    "IN": ("^NSEI", "Asia/Kolkata", (15, 45)),
    "US": ("^GSPC", "America/New_York", (16, 15)),
}


def published(site: str, market: str):
    req = urllib.request.Request(f"{site}/data/{market}-daily.json", headers={"User-Agent": "kestrel-check"})
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read().decode())
    return d["session"], bool(d.get("provisional"))


def latest_session(symbol: str, tz: str, close_hm) -> str:
    """Last completed trading day with any trades, from hourly bars (they appear before the daily bar)."""
    import yfinance as yf
    h = yf.Ticker(symbol).history(period="7d", interval="1h")
    if h.empty:
        raise RuntimeError(f"no hourly data for {symbol}")
    idx = pd.to_datetime(h.index)
    idx = idx.tz_convert(tz) if idx.tz is not None else idx.tz_localize(tz)
    days = sorted({d for d in idx.date})
    now = pd.Timestamp.now(tz=tz)
    if days and days[-1] == now.date() and (now.hour, now.minute) < close_hm:
        days = days[:-1]  # today's session isn't finished yet
    if not days:
        raise RuntimeError(f"no completed sessions for {symbol}")
    return str(days[-1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True)
    a = ap.parse_args()
    reasons = []
    try:
        for m, (sym, tz, close_hm) in MARKETS.items():
            pub, prov = published(a.site.rstrip("/"), m)
            latest = latest_session(sym, tz, close_hm)
            if pub < latest:
                reasons.append(f"{m}: site has {pub}, market has {latest}")
            elif prov:
                reasons.append(f"{m}: {pub} is still provisional")
            else:
                print(f"{m}: up to date ({pub})")
    except Exception as e:  # fail safe: if we can't tell, rebuild
        reasons.append(f"check failed ({e})")
    refresh = bool(reasons)
    print("REFRESH: " + "; ".join(reasons) if refresh else "SKIP: site already has the latest data")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"refresh={'true' if refresh else 'false'}\n")


if __name__ == "__main__":
    sys.exit(main())
