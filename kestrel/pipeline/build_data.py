#!/usr/bin/env python3
"""Kestrel data pipeline.

Downloads end-of-day OHLCV for every symbol in the universe CSVs, computes all screener
metrics, and writes one JSON file per market/timeframe into ../data/ for the static site:

    data/IN-daily.json   data/IN-weekly.json   data/US-daily.json   data/US-weekly.json

Usage:
    pip install -r pipeline/requirements.txt
    python pipeline/build_data.py                 # both markets, with earnings
    python pipeline/build_data.py --market IN --no-earnings

Data source is Yahoo Finance via `yfinance` (free, delayed EOD). To use a paid vendor, replace
`download_ohlcv()` and `fetch_earnings()` — everything downstream only needs OHLCV DataFrames.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except ImportError:  # pragma: no cover
    sys.exit("yfinance is not installed: pip install -r pipeline/requirements.txt")

ROOT = Path(__file__).resolve().parent.parent
MARKETS = {
    "IN": {
        "universe": ROOT / "pipeline" / "universe_in.csv",
        "suffix": ".NS",
        "tz": "Asia/Kolkata", "close": "15:45",
        "indices": [("Nifty 50", "^NSEI"), ("Nifty 100", "^CNX100"),
                    ("Nifty Midcap 50", "^NSEMDCP50"), ("Nifty Bank", "^NSEBANK")],
    },
    "US": {
        "universe": ROOT / "pipeline" / "universe_us.csv",
        "suffix": "",
        "tz": "America/New_York", "close": "16:15",
        "indices": [("S&P 500", "^GSPC"), ("Nasdaq 100", "^NDX"),
                    ("Dow Jones", "^DJI"), ("Russell 2000", "^RUT")],
    },
}
MIN_BARS = {"daily": 60, "weekly": 30}

# Nifty sectoral and thematic indices that Yahoo Finance serves with full daily history
# (checked Dec 2026; others such as Media, Healthcare, Oil & Gas return only today's price).
SECTOR_INDICES_IN = [
    ("Nifty Bank", "^NSEBANK", "Banks"), ("Nifty PSU Bank", "^CNXPSUBANK", "Banks"),
    ("Nifty Financial Services", "NIFTY_FIN_SERVICE.NS", "Financials"), ("Nifty IT", "^CNXIT", "IT"),
    ("Nifty Pharma", "^CNXPHARMA", "Pharma"), ("Nifty Auto", "^CNXAUTO", "Auto"),
    ("Nifty FMCG", "^CNXFMCG", "Consumer"), ("Nifty Consumption", "^CNXCONSUM", "Consumer"),
    ("Nifty Metal", "^CNXMETAL", "Metals"), ("Nifty Realty", "^CNXREALTY", "Realty"),
    ("Nifty Energy", "^CNXENERGY", "Energy"), ("Nifty Infrastructure", "^CNXINFRA", "Infra"),
    ("Nifty PSE", "^CNXPSE", "PSU"),
]

BREADTH_LEN = 60        # bars of breadth history for drill-down charts


# --------------------------------------------------------------------------- utilities
def rnd(x, d=1):
    if x is None:
        return None
    try:
        if math.isnan(x) or math.isinf(x):
            return None
    except TypeError:
        return x
    return round(float(x), d)


def ema(s: pd.Series | pd.DataFrame, span: int):
    return s.ewm(span=span, adjust=False).mean()


def wilder_rsi(close, period=14):
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100)


def pivot_zone(price, h, l, c):
    pp = (h + l + c) / 3
    r1, s1 = 2 * pp - l, 2 * pp - h
    r2, s2 = pp + (h - l), pp - (h - l)
    if price > r2: return "Above R2"
    if price > r1: return "R1-R2"
    if price > pp: return "PP-R1"
    if price > s1: return "S1-PP"
    if price > s2: return "S2-S1"
    return "Below S2"


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Aggregate to weekly/monthly bars, labelled with the last real trading day in each period."""
    out = df.resample(rule).agg({"Open": "first", "High": "max", "Low": "min",
                                 "Close": "last", "Volume": "sum"})
    last_day = df.index.to_series().resample(rule).max()
    out.index = last_day.reindex(out.index).values
    return out.dropna(subset=["Close"])


def momentum(close: pd.Series, i: int, weekly: bool) -> float | None:
    """Weighted 3/6/12-month return ending at positional index i (negative from end)."""
    lens = (13, 26, 52) if weekly else (63, 126, 250)
    n = len(close)
    end = n - 1 + i
    if end < 0:
        return None
    parts, weights = [], (0.4, 0.3, 0.3)
    for L, w in zip(lens, weights):
        start = max(0, end - L)
        if end - start < 10:
            return None
        parts.append(w * (close.iloc[end] / close.iloc[start] - 1))
    return sum(parts)


# ------------------------------------------------------------------------- data access
def read_universe(path: Path):
    with open(path, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("ticker")]


def download_ohlcv(symbols: list[str], period="2y", retries=2, chunk=200) -> dict[str, pd.DataFrame]:
    out = {}
    for i in range(0, len(symbols), chunk):  # batches keep Yahoo from throttling large universes
        out.update(_download(symbols[i:i + chunk], period))
        if len(symbols) > chunk:
            print(f"  downloaded {min(i + chunk, len(symbols))}/{len(symbols)}", flush=True)
    for _ in range(retries):  # Yahoo drops a few symbols per batch at random; retry those
        missing = [s for s in symbols if s not in out]
        if not missing:
            break
        out.update(_download(missing, period, threads=False))
    fill_from_intraday(out)
    return out


# symbol -> set of dates whose daily bar was built from hourly data (Yahoo had not published it yet)
PROVISIONAL: dict[str, set] = {}


def fill_from_intraday(frames: dict[str, pd.DataFrame]):
    """Yahoo sometimes leaves the latest daily bar empty for hours after the close while its hourly
    bars are complete. Build any missing recent daily bars from hourly data; later runs replace them
    with the official daily bar automatically (every run rebuilds from scratch)."""
    if not frames:
        return
    syms, parts = list(frames), []
    for i in range(0, len(syms), 200):
        try:
            parts.append(yf.download(syms[i:i + 200], period="5d", interval="1h", group_by="ticker",
                                     auto_adjust=True, threads=True, progress=False))
        except Exception as e:
            print(f"  ! hourly fallback unavailable for a batch: {e}", file=sys.stderr)
    filled = 0
    for sym, daily in frames.items():
        try:
            raw = next(p for p in parts if isinstance(p.columns, pd.MultiIndex) and sym in p.columns.get_level_values(0)) if len(syms) > 1 else parts[0]
            h = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
            h = h[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
        except (KeyError, StopIteration, IndexError):
            continue
        if h.empty or daily.empty:
            continue
        idx = pd.to_datetime(h.index)
        h.index = idx.tz_localize(None) if idx.tz is not None else idx  # exchange-local wall time
        last = daily.index[-1].normalize()
        new = h[h.index.normalize() > last]
        if new.empty:
            continue
        bars = new.groupby(new.index.normalize()).agg(
            {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
        frames[sym] = pd.concat([daily, bars]).sort_index()
        PROVISIONAL.setdefault(sym, set()).update(bars.index)
        filled += 1
    if filled:
        print(f"  built {filled} provisional daily bars from hourly data (official daily bar not published yet)", flush=True)


def _download(symbols, period, threads=True):
    raw = yf.download(symbols, period=period, interval="1d", group_by="ticker",
                      auto_adjust=True, threads=threads, progress=False)
    out = {}
    for s in symbols:
        try:
            df = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
            df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
            if len(df):
                df.index = pd.to_datetime(df.index).tz_localize(None)
                out[s] = df
        except KeyError:
            pass
    return out


def fetch_earnings(symbol: str):
    """Returns (last_date, next_date) or (None, None). Yahoo's endpoint is flaky — never fatal."""
    try:
        ed = yf.Ticker(symbol).get_earnings_dates(limit=8)
        if ed is None or ed.empty:
            return None, None, []
        days = sorted({pd.Timestamp(d).tz_localize(None).normalize() for d in ed.index})
        today = pd.Timestamp(date.today())
        past = [d for d in days if d <= today]
        fut = [d for d in days if d > today]
        return (past[-1] if past else None), (fut[0] if fut else None), past[-5:]
    except Exception:
        return None, None, []


# ----------------------------------------------------------------------- per-stock math
CROSS_PAIRS = [(5, 20), (9, 20), (10, 20), (10, 50), (20, 50), (20, 100), (20, 200), (50, 200)]
VOL_WINDOWS = [3, 5, 7, 9, 10, 14, 20, 30]


def candle_patterns(o, h, l, c):
    """Candlestick patterns on the latest closed candle (uses up to 7 prior candles)."""
    if len(c) < 8:
        return []
    O, H, L, C = (float(x.iloc[-1]) for x in (o, h, l, c))
    o1, h1, l1, c1 = (float(x.iloc[-2]) for x in (o, h, l, c))
    o2, c2 = float(o.iloc[-3]), float(c.iloc[-3])
    rng = H - L
    if rng <= 0:
        return []
    body, upper, lower = abs(C - O), H - max(O, C), min(O, C) - L
    body1 = abs(c1 - o1)
    out = []
    if body <= 0.1 * rng:
        out.append("doji")
    if body > 0 and lower >= 2 * body and upper <= 0.5 * body and body <= 0.35 * rng:
        out.append("hammer")
    if body > 0 and upper >= 2 * body and lower <= 0.5 * body and body <= 0.35 * rng:
        out.append("shooting_star")
    if c1 < o1 and C > O and C >= o1 and O <= c1 and body > body1:
        out.append("bull_engulfing")
    if c1 > o1 and C < O and C <= o1 and O >= c1 and body > body1:
        out.append("bear_engulfing")
    if H < h1 and L > l1:
        out.append("inside_bar")
    ranges = (h - l).iloc[-7:]
    if len(ranges) == 7 and float(ranges.iloc[-1]) <= float(ranges.min()) + 1e-12:
        out.append("nr7")
    if c2 < o2 and abs(c2 - o2) > 0 and abs(c1 - o1) <= 0.3 * abs(c2 - o2) and C > O and C > (o2 + c2) / 2:
        out.append("morning_star")
    if c1 < o1 and C > O and O < c1 and (o1 + c1) / 2 < C < o1:
        out.append("piercing")
    if C > O and body >= 0.9 * rng:
        out.append("bull_marubozu")
    return out


def breakout_hold(o, c, v, price, hi52, ema_vals, d_pp, w_pp):
    """Breakout-hold ('bull flag') pattern: a strong breakout candle in the last 6 bars (5%+ on 2x
    its 20-bar average volume, with at least 2 bars after it) whose follow-up closes all hold between
    the breakout candle's open and 5% above its close; the latest bar is up no more than 5%; price is
    within 25% of the 52-week high and above the 10/20/50 EMAs and the daily and weekly pivot points."""
    last = len(c) - 1
    if last < 30 or price < hi52 * 0.75 or not all(price > e for e in ema_vals):
        return None
    if d_pp is not None and price <= d_pp or w_pp is not None and price <= w_pp:
        return None
    if (price / float(c.iloc[-2]) - 1) > 0.05:
        return None
    for i in range(last - 2, max(21, last - 6) - 1, -1):
        gain = float(c.iloc[i]) / float(c.iloc[i - 1]) - 1
        avg_v = float(v.iloc[i - 20:i].mean())
        if gain >= 0.05 and avg_v > 0 and float(v.iloc[i]) >= 2 * avg_v:
            lo, hi = float(o.iloc[i]), float(c.iloc[i]) * 1.05
            if all(lo <= float(x) <= hi for x in c.iloc[i + 1:]):
                return {"ago": last - i, "candle": rnd(gain * 100)}
            return None
    return None


def compute_stock(meta: dict, df: pd.DataFrame, daily: pd.DataFrame, tf: str, earn, bench=None):
    weekly = tf == "weekly"
    if len(df) < MIN_BARS[tf]:
        return None
    o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume"))
    price = float(c.iloc[-1])
    e10, e20, e50, e200 = ema(c, 10), ema(c, 20), ema(c, 50), ema(c, 200)
    rsi = wilder_rsi(c)
    rsi_ma = ema(rsi, 14)
    look = 52 if weekly else 252
    hi52 = float(h.iloc[-look:].max())
    lo52 = float(l.iloc[-look:].min())
    last = len(c) - 1

    cross_ago = None
    if e10.iloc[-1] > e20.iloc[-1]:
        for i in range(last, max(1, last - 60), -1):
            if e10.iloc[i - 1] <= e20.iloc[i - 1]:
                cross_ago = last - i
                break

    vals = [e10.iloc[-1], e20.iloc[-1], e50.iloc[-1]]
    spread = (max(vals) - min(vals)) / price

    d_piv = pivot_zone(price, h.iloc[-2], l.iloc[-2], c.iloc[-2])
    higher = resample(daily, "ME" if weekly else "W-FRI")
    w_piv = pivot_zone(price, *higher[["High", "Low", "Close"]].iloc[-2]) if len(higher) > 2 else None

    bo = None
    for i in range(last, max(41, last - 20), -1):
        base_hi, base_lo = c.iloc[i - 40:i].max(), c.iloc[i - 40:i].min()
        if c.iloc[i] > base_hi and c.iloc[i - 1] <= base_hi and (base_hi - base_lo) / base_hi < 0.35:
            avg_v = v.iloc[i - 20:i].mean()
            after = v.iloc[i + 1:]
            bo = {"ago": last - i, "gain": rnd((price / c.iloc[i] - 1) * 100),
                  "vol": rnd(v.iloc[i] / avg_v if avg_v else None),
                  "candle": rnd((c.iloc[i] / c.iloc[i - 1] - 1) * 100),
                  # volume dry-up: average volume since the breakout ÷ breakout-day volume (None = fresh)
                  "dry": rnd(after.mean() / v.iloc[i], 2) if len(after) and v.iloc[i] else None,
                  "date": c.index[i].strftime("%Y-%m-%d")}
            # structure checks: resistance from the base's intraday highs, and how the breakout has held since
            lvl, low_b = float(h.iloc[i - 40:i].max()), float(l.iloc[i - 40:i].min())
            since = c.iloc[i + 1:]
            bo.update({"level": rnd(lvl, 2), "range": rnd((lvl - low_b) / lvl * 100) if lvl else None,
                       "clear": bool(c.iloc[i] > lvl),                                  # closed above the wicks too
                       "held": bool(since.empty or float(since.min()) >= lvl * 0.99),    # no close back inside the base
                       "low": rnd(float(l.iloc[i]), 2),
                       "aboveLow": bool(price >= float(l.iloc[i])),
                       "aboveEma": bool(price > e10.iloc[-1] and price > e20.iloc[-1])})
            break

    e200_prev = e200.iloc[-21] if len(e200) > 21 else e200.iloc[0]
    stage2 = sum([price > e50.iloc[-1], price > e200.iloc[-1], e50.iloc[-1] > e200.iloc[-1],
                  e200.iloc[-1] > e200_prev, price > lo52 * 1.3, price > hi52 * 0.75, rsi.iloc[-1] > 50])

    box_hi = h.iloc[-21:-1].max()
    box_lo = l.iloc[-21:-1].min()
    darvas = bool(price > box_hi and (box_hi - box_lo) / box_hi < 0.15 and price > hi52 * 0.9)

    fractal = False
    for i in range(last - 2, max(2, last - 30), -1):
        if h.iloc[i] > max(h.iloc[i - 2], h.iloc[i - 1], h.iloc[i + 1], h.iloc[i + 2]):
            fractal = bool(c.iloc[-1] > h.iloc[i] >= c.iloc[-2])
            break

    mfm = ((c - l) - (h - c)) / (h - l).replace(0, np.nan)
    cmf = (mfm * v).iloc[-20:].sum() / v.iloc[-20:].sum() if v.iloc[-20:].sum() else 0
    avg9 = v.iloc[-10:-1].mean()

    # Earnings reaction (always measured on daily bars)
    last_e, next_e = earn[0], earn[1]
    past_e = earn[2] if len(earn) > 2 else []
    e1 = e0 = e2 = None
    if last_e is not None:
        dc = daily["Close"]
        pos = dc.index.searchsorted(last_e)
        if 2 <= pos < len(dc):
            e1 = rnd((dc.iloc[pos - 1] / dc.iloc[pos - 2] - 1) * 100)
            e0 = rnd((dc.iloc[pos] / dc.iloc[pos - 1] - 1) * 100)
            if pos + 1 < len(dc):
                e2 = rnd((dc.iloc[pos + 1] / dc.iloc[pos] - 1) * 100)

    # E-day % for each of the last results (newest first), for the earnings-history tooltip
    e_hist = []
    dc_all = daily["Close"]
    for d_ in reversed(past_e):
        pos = dc_all.index.searchsorted(d_)
        if 1 <= pos < len(dc_all):
            e_hist.append([d_.strftime("%Y-%m-%d"), rnd((dc_all.iloc[pos] / dc_all.iloc[pos - 1] - 1) * 100)])

    # Monthly tight setup: a strong bullish month, then 1-3 tight months holding its upper half
    m_tight = None
    mo = resample(daily, "ME")
    if len(mo) >= 6:
        mo_o, mo_h, mo_l, mo_c = mo["Open"], mo["High"], mo["Low"], mo["Close"]
        n_mo = len(mo)
        for k in range(1, 4):  # anchor is k months before the latest
            a = n_mo - 1 - k
            if a < 1:
                break
            gain = mo_c.iloc[a] / mo_c.iloc[a - 1] - 1
            a_rng = mo_h.iloc[a] - mo_l.iloc[a]
            body = mo_c.iloc[a] - mo_o.iloc[a]
            if gain < 0.08 or a_rng <= 0 or body < 0.5 * a_rng:
                continue
            mid = mo_l.iloc[a] + a_rng / 2
            ok = all((mo_h.iloc[j] - mo_l.iloc[j]) <= 0.6 * a_rng and mo_l.iloc[j] >= mid and mo_c.iloc[j] >= mid
                     for j in range(a + 1, n_mo))
            if ok:
                m_tight = k
            break

    # EMA slope: 100 and 200 EMAs both rising over 10 bars, 100 above 200
    e100 = ema(c, 100)
    e100_slope = rnd((e100.iloc[-1] - e100.iloc[-11]) / e100.iloc[-1] * 100, 2) if len(c) > 110 else None
    e200_slope = (e200.iloc[-1] - e200.iloc[-11]) / e200.iloc[-1] * 100 if len(c) > 210 else None
    ema_up = bool(e100_slope is not None and e200_slope is not None and e100_slope > 0 and e200_slope > 0
                  and e100.iloc[-1] > e200.iloc[-1])

    # extra settings-driven fields
    ema_cache = {10: e10, 20: e20, 50: e50, 200: e200}
    def ema_p(n):
        if n not in ema_cache:
            ema_cache[n] = ema(c, n)
        return ema_cache[n]
    cross = {}
    for f_, s_ in CROSS_PAIRS:
        if len(c) <= s_:
            continue
        fast, slow = ema_p(f_), ema_p(s_)
        if fast.iloc[-1] > slow.iloc[-1]:
            ago = 999  # bullish, crossed longer ago than the lookback
            for i in range(last, max(1, last - 250), -1):
                if fast.iloc[i - 1] <= slow.iloc[i - 1]:
                    ago = last - i
                    break
            cross[f"{f_}x{s_}"] = ago
    vol_w = {}
    for n in VOL_WINDOWS:
        prev = v.iloc[-n - 1:-1].mean() if len(v) > n else None
        vol_w[str(n)] = rnd(v.iloc[-1] / prev) if prev else None
    rsi_x = None
    if rsi.iloc[-1] > rsi_ma.iloc[-1]:
        for i in range(last, max(1, last - 30), -1):
            if rsi.iloc[i - 1] <= rsi_ma.iloc[i - 1]:
                rsi_x = last - i
                break
    rs_slope = None
    if bench is not None and len(bench):
        b = bench.reindex(c.index, method="ffill")
        rel = (c / b).dropna()
        if len(rel) > 21:
            rs_slope = rnd((rel.iloc[-1] / rel.iloc[-21] - 1) * 100)
    dcl = daily["Close"]
    chg_n = lambda n: rnd((dcl.iloc[-1] / dcl.iloc[-1 - n] - 1) * 100) if len(dcl) > n else None
    d_pp = (h.iloc[-2] + l.iloc[-2] + c.iloc[-2]) / 3
    w_pp = (higher["High"].iloc[-2] + higher["Low"].iloc[-2] + higher["Close"].iloc[-2]) / 3 if len(higher) > 2 else None

    dec = 1 if price > 1000 else 2
    return {
        "ticker": meta["ticker"], "name": meta["name"], "sector": meta["sector"], "cap": meta["cap"],
        "price": rnd(price, dec),
        "chg": rnd((price / c.iloc[-2] - 1) * 100),
        "rsi": int(round(rsi.iloc[-1])),
        "rsiAboveMA": bool(rsi.iloc[-1] > rsi_ma.iloc[-1]),
        "volSpike": rnd(v.iloc[-1] / avg9 if avg9 else None),
        "gap": rnd((o.iloc[-1] / c.iloc[-2] - 1) * 100),
        "from52": rnd((price / hi52 - 1) * 100),
        "emas": {"10": bool(price > e10.iloc[-1]), "20": bool(price > e20.iloc[-1]),
                 "50": bool(price > e50.iloc[-1]), "200": bool(price > e200.iloc[-1])},
        "aligned": bool(price > e10.iloc[-1] > e20.iloc[-1] > e50.iloc[-1] > e200.iloc[-1]),
        "converge": bool(spread < 0.025),
        "from20": rnd((price / e20.iloc[-1] - 1) * 100),
        "crossAgo": cross_ago,
        "dPivot": d_piv, "wPivot": w_piv,
        "bo": bo,
        "stage2": int(stage2),
        "lastEarn": last_e.strftime("%Y-%m-%d") if last_e is not None else None,
        "nextEarn": next_e.strftime("%Y-%m-%d") if next_e is not None else None,
        "e1": e1, "e0": e0, "e2": e2,
        "ipo": bool(len(daily) < 250),
        "darvas": darvas, "fractal": fractal,
        "turnover": rnd(price * float(v.iloc[-1]), 0),
        "cmf": rnd(cmf, 2),
        "chg1": chg_n(1), "chg5": chg_n(5), "chg22": chg_n(22),  # 1D / 1W / 1M, always from daily closes
        "from10": rnd((price / e10.iloc[-1] - 1) * 100), "from50": rnd((price / e50.iloc[-1] - 1) * 100),
        "from200": rnd((price / e200.iloc[-1] - 1) * 100),
        "cross": cross, "volW": vol_w, "rsiX": rsi_x,
        "avgVol": rnd(v.iloc[-5:].mean() / v.iloc[-20:].mean()) if v.iloc[-20:].mean() else None,
        "e200Slope": rnd((e200.iloc[-1] - e200.iloc[-11]) / e200.iloc[-1] * 100, 2) if len(c) > 210 else None,
        "rsSlope": rs_slope,
        "e100Slope": e100_slope, "emaUp": ema_up, "mTight": m_tight, "eHist": e_hist,
        "pat": candle_patterns(o, h, l, c),
        "flag": breakout_hold(o, c, v, price, hi52, [e10.iloc[-1], e20.iloc[-1], e50.iloc[-1]], d_pp, w_pp),
        "s5": [rnd(float(x), 2) for x in c.iloc[-6:]],   # last 6 closes: the 5-day line on Today's lists
        "_close": c,  # removed before writing
    }


def rank_rs(rows, weekly):
    """RS = percentile rank (1–99) of weighted momentum; history at T-30/T-15/T-5/T0 bars."""
    offsets = (-30, -15, -5, 0)
    for k, off in enumerate(offsets):
        scored = [(r, momentum(r["_close"], off, weekly)) for r in rows]
        scored = [(r, m) for r, m in scored if m is not None]
        scored.sort(key=lambda x: x[1])
        n = len(scored)
        for i, (r, _) in enumerate(scored):
            r.setdefault("rsHist", [None] * 4)[k] = max(1, round((i + 1) / n * 99))
    for r in rows:
        r.setdefault("rsHist", [None] * 4)
        r["rs"] = r["rsHist"][3]


def breadth(frames: dict[str, pd.DataFrame], weekly: bool, raw=False):
    C = pd.DataFrame({t: f["Close"] for t, f in frames.items()}).sort_index()
    H = pd.DataFrame({t: f["High"] for t, f in frames.items()}).reindex(C.index)
    L = pd.DataFrame({t: f["Low"] for t, f in frames.items()}).reindex(C.index)
    valid = C.notna()
    n = valid.sum(axis=1).replace(0, np.nan)
    chg = C.pct_change(fill_method=None)
    rsi = C.apply(wilder_rsi)
    pp = ((H + L + C) / 3).shift(1)
    hi52 = H.rolling(52 if weekly else 252, min_periods=20).max()
    base_hi = C.shift(1).rolling(40, min_periods=40).max()
    base_lo = C.shift(1).rolling(40, min_periods=40).min()
    event = (C > base_hi) & (C.shift(1) <= base_hi.shift(1)) & ((base_hi - base_lo) / base_hi < 0.35)
    recent_bo = event.astype(float).rolling(20, min_periods=1).max() > 0

    def share(mask):
        return ((mask & valid).sum(axis=1) / n * 100)

    series = {
        "ad": ((chg > 0).sum(axis=1) - (chg < 0).sum(axis=1)) / n * 100,
        "e20": share(C > ema(C, 20)),
        "e200": share(C > ema(C, 200)),
        "rsi60": share(rsi > 60),
        "piv": share(C > pp),
        "hi52": share(C >= hi52 * 0.95),
        "bo": share(recent_bo),
    }
    if raw:
        return series
    meta = [
        ("ad", "Advance / decline", "(Advancers − decliners) ÷ total stocks in the universe."),
        ("e20", "Above 20 EMA", "Share of stocks closing above their 20-period EMA."),
        ("e200", "Above 200 EMA", "Share of stocks above their 200-period EMA — the long-term trend filter."),
        ("rsi60", "RSI above 60", "Share of stocks with 14-period RSI above 60 (strong momentum)."),
        ("piv", "Above daily pivot", "Share of stocks trading above the classic floor pivot point."),
        ("hi52", "Near 52-week high", "Share of stocks within 5% of their 52-week high."),
        ("bo", "Recent breakout", "Share of stocks with a qualified base breakout in the last 20 sessions."),
    ]
    out = []
    for key, label, help_ in meta:
        hist = [rnd(x) for x in series[key].dropna().iloc[-BREADTH_LEN:]]
        if not hist:
            continue
        out.append({"key": key, "label": label, "help": help_, "unit": "%", "value": hist[-1],
                    "history": hist, "delta": rnd(hist[-1] - hist[-6]) if len(hist) > 5 else 0})
    return out


def indices(defs, tz, close):
    """Index tiles plus their 2-year daily bars (for index charts and the RS benchmark)."""
    syms = [s for _, s in defs]
    data = download_ohlcv(syms, period="2y")
    drop_unfinished_bar(data, tz, close)
    out = []
    for name, s in defs:
        df = data.get(s)
        if df is None or len(df) < 2:
            continue
        c = df["Close"]
        out.append({"name": name, "symbol": s, "file": chart_file_name(s),
                    "value": rnd(c.iloc[-1], 2), "chg": rnd((c.iloc[-1] / c.iloc[-2] - 1) * 100, 2)})
    return out, data


def write_index_charts(market, defs, data, out_dir):
    folder = out_dir / "charts" / market
    folder.mkdir(parents=True, exist_ok=True)
    for _, s in defs:
        df = data.get(s)
        if df is None or len(df) < 2:
            continue
        payload = {"t": [d.strftime("%Y-%m-%d") for d in df.index],
                   "o": [rnd(x, 2) for x in df["Open"]], "h": [rnd(x, 2) for x in df["High"]],
                   "l": [rnd(x, 2) for x in df["Low"]], "c": [rnd(x, 2) for x in df["Close"]],
                   "v": [int(x) if x == x else 0 for x in df["Volume"]]}
        (folder / chart_file_name(s)).write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")


RRG_BENCH = "^CRSLDX"   # Nifty 500


def rrg(rs, tail=8, step=5):
    """Relative rotation: (RS-Ratio, RS-Momentum) points, one a week, for the last `tail` weeks.

    RS is the index divided by the benchmark. RS-Ratio = 100 x its 10-day EMA over its 50-day EMA, so above
    100 means the index is outperforming its own recent trend vs the market. RS-Momentum = 100 x the
    RS-Ratio now over 10 sessions ago: above 100 means that outperformance is picking up.
    Quadrants: Leading (both > 100), Weakening (ratio > 100, momentum < 100), Lagging (both < 100),
    Improving (ratio < 100, momentum > 100)."""
    if rs is None or len(rs) < 80:
        return None
    ratio = 100 * rs.ewm(span=10, adjust=False).mean() / rs.ewm(span=50, adjust=False).mean()
    mom = 100 * ratio / ratio.shift(10)
    pts = []
    for k in range(tail - 1, -1, -1):
        i = len(rs) - 1 - k * step
        if i < 60 or mom.iloc[i] != mom.iloc[i]:
            continue
        pts.append([round(float(ratio.iloc[i]), 2), round(float(mom.iloc[i]), 2)])
    return pts or None


def sector_indices(market, bench_close, tz, close, out_dir):
    """Sectoral and theme indices analysed like stocks. NSE's own daily index file is the main source
    (all themes, plus P/E); Yahoo is the fallback if NSE can't be reached and no stored history exists."""
    if market != "IN":
        return
    try:
        import nse_indices
        hist = nse_indices.update()
        if hist["date"].nunique() >= 120:
            return sector_indices_nse(nse_indices, hist, out_dir)
        print("[IN] NSE index history too short; using Yahoo", flush=True)
    except Exception as e:
        print(f"::warning::NSE sector indices failed ({e}); using Yahoo", flush=True)
    defs = [(n, s_) for n, s_, _ in SECTOR_INDICES_IN]
    group = {s_: g for _, s_, g in SECTOR_INDICES_IN}
    data = download_ohlcv([s_ for _, s_ in defs] + [RRG_BENCH], period="2y")
    drop_unfinished_bar(data, tz, close)
    # Rotation and relative strength are measured against the broad market (Nifty 500) when available.
    bench_name = "Nifty 50"
    nb = data.pop(RRG_BENCH, None)
    if nb is not None and len(nb) >= 210:
        bench_close, bench_name = nb["Close"], "Nifty 500"
    write_index_charts(market, defs, data, out_dir)
    rows = []
    for name, s_ in defs:
        df = data.get(s_)
        if df is None or len(df) < 210:
            continue
        c, h, l = df["Close"], df["High"], df["Low"]
        price = float(c.iloc[-1])
        e10, e20, e50, e200 = ema(c, 10), ema(c, 20), ema(c, 50), ema(c, 200)
        rsi = wilder_rsi(c)
        rsi_ma = ema(rsi, 14)
        hi52, lo52 = float(h.iloc[-252:].max()), float(l.iloc[-252:].min())
        e200_prev = e200.iloc[-21]
        stage2 = sum([price > e50.iloc[-1], price > e200.iloc[-1], e50.iloc[-1] > e200.iloc[-1],
                      e200.iloc[-1] > e200_prev, price > lo52 * 1.3, price > hi52 * 0.75, rsi.iloc[-1] > 50])
        ret = lambda n: rnd((price / c.iloc[-1 - n] - 1) * 100) if len(c) > n else None
        rel = rel_hist = rrg_tail = None
        if bench_close is not None and len(bench_close):
            b = bench_close.reindex(c.index, method="ffill")
            r_ = (c / b).dropna()
            if len(r_) > 63:
                rel = {"20": rnd((r_.iloc[-1] / r_.iloc[-21] - 1) * 100), "63": rnd((r_.iloc[-1] / r_.iloc[-64] - 1) * 100)}
                rel_hist = [sig4(x / r_.iloc[-60]) for x in r_.iloc[-60:].tolist()]
                rrg_tail = rrg(r_)
        rows.append({
            "name": name, "symbol": s_, "group": group[s_], "file": chart_file_name(s_),
            "date": c.index[-1].strftime("%Y-%m-%d"), "price": rnd(price, 2),
            "chg": ret(1), "chg5": ret(5), "chg22": ret(22), "chg66": ret(66), "chg250": ret(250),
            "rsi": int(round(rsi.iloc[-1])), "rsiAboveMA": bool(rsi.iloc[-1] > rsi_ma.iloc[-1]),
            "emas": {"10": bool(price > e10.iloc[-1]), "20": bool(price > e20.iloc[-1]),
                     "50": bool(price > e50.iloc[-1]), "200": bool(price > e200.iloc[-1])},
            "from20": rnd((price / e20.iloc[-1] - 1) * 100), "from52": rnd((price / hi52 - 1) * 100),
            "stage2": int(stage2), "rel": rel, "relHist": rel_hist, "rrg": rrg_tail,
        })
    if rows:
        payload = {"generated": pd.Timestamp.now("UTC").isoformat(), "benchmark": bench_name, "rows": rows}
        (out_dir / f"{market}-sectoridx.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        print(f"[{market}] wrote {len(rows)} sectoral indices", flush=True)


def _close_on(c, day):
    """Close on or before a calendar date (within 5 days), with its date, like NSE's own lookbacks."""
    s = c[c.index <= day]
    if not len(s) or (day - s.index[-1]).days > 5:
        return None, None
    return float(s.iloc[-1]), s.index[-1]


LOOKBACK = {"1W": pd.DateOffset(weeks=1), "1M": pd.DateOffset(months=1), "3M": pd.DateOffset(months=3),
            "6M": pd.DateOffset(months=6), "1Y": pd.DateOffset(years=1)}


def _rets(c, asof):
    """Returns (%) over 1D, 1W, 1M, 3M, 6M and 1Y measured from the close on `asof`."""
    c = c[c.index <= asof]
    if len(c) < 2:
        return {}
    last = float(c.iloc[-1])
    out = {"1D": (last / float(c.iloc[-2]) - 1) * 100}
    for k, off in LOOKBACK.items():
        base, _ = _close_on(c, c.index[-1] - off)
        out[k] = (last / base - 1) * 100 if base else None
    return out


def trend_label(g3, g1):
    """3-month and 1-year return vs the Nifty 500: Strong (beats both), Rising (3M only),
    Fading (1Y only), Weak (neither)."""
    if g3 is None or g1 is None:
        return None
    return ("Strong" if g1 > 0 else "Rising") if g3 > 0 else ("Fading" if g1 > 0 else "Weak")


def sector_indices_nse(N, hist, out_dir, market="IN"):
    F = N.frames(hist)
    bench = F.get(N.BENCH)
    if bench is None or len(bench) < 120:
        raise ValueError("no Nifty 500 history")
    bc = bench["Close"]
    asof = bc.index[-1]
    b_now = _rets(bc, asof)
    m1_day = _close_on(bc, asof - LOOKBACK["1M"])[1]
    b_prev = _rets(bc, m1_day) if m1_day is not None else {}
    defs, data, rows = [], {}, []
    for name, short, kind, yf in N.INDICES:
        df = F.get(name)
        if df is None or len(df) < 80 or df.index[-1] < asof - pd.Timedelta(days=5):
            continue
        sym = yf or "IDX:" + short
        defs.append((name, sym)); data[sym] = df
        c, h, l = df["Close"], df["High"], df["Low"]
        price = float(c.iloc[-1])
        long_ = len(c) >= 200
        e10, e20, e50 = ema(c, 10), ema(c, 20), ema(c, 50)
        e200 = ema(c, 200) if long_ else None
        rsi = wilder_rsi(c)
        rsi_ma = ema(rsi, 14)
        hi52, lo52 = float(h.iloc[-252:].max()), float(l.iloc[-252:].min())
        stage2 = sum([price > e50.iloc[-1], long_ and price > e200.iloc[-1], long_ and e50.iloc[-1] > e200.iloc[-1],
                      long_ and e200.iloc[-1] > e200.iloc[-21], price > lo52 * 1.3, price > hi52 * 0.75, rsi.iloc[-1] > 50])
        ret = lambda n: rnd((price / c.iloc[-1 - n] - 1) * 100) if len(c) > n else None
        b = bc.reindex(c.index, method="ffill")
        r_ = (c / b).dropna()
        rel = {"20": rnd((r_.iloc[-1] / r_.iloc[-21] - 1) * 100), "63": rnd((r_.iloc[-1] / r_.iloc[-64] - 1) * 100)}
        rel_hist = [sig4(x / r_.iloc[-60]) for x in r_.iloc[-60:].tolist()]
        now = _rets(c, asof)
        gap = {k: rnd(now[k] - b_now[k], 2) if now.get(k) is not None and b_now.get(k) is not None else None for k in b_now}
        prev = _rets(c, m1_day) if m1_day is not None else {}
        gp = lambda k: prev[k] - b_prev[k] if prev.get(k) is not None and b_prev.get(k) is not None else None
        # Valuation: today's P/E against its own median over the stored history (up to 2 years).
        pe = df["pe"].dropna()
        pe_now = float(pe.iloc[-1]) if len(pe) and pe.index[-1] == c.index[-1] else None
        pe_hist = pe.iloc[:-1] if len(pe) > 1 else pe
        pe_med = float(pe_hist.median()) if len(pe_hist) >= 120 else None
        last = df.iloc[-1]
        rows.append({
            "name": name, "short": short, "kind": kind, "symbol": sym, "yf": yf, "group": short,
            "file": chart_file_name(sym), "date": c.index[-1].strftime("%Y-%m-%d"), "price": rnd(price, 2),
            "chg": ret(1), "chg5": ret(5), "chg22": ret(22), "chg66": ret(66), "chg250": ret(250),
            "rsi": int(round(rsi.iloc[-1])), "rsiAboveMA": bool(rsi.iloc[-1] > rsi_ma.iloc[-1]),
            "emas": {"10": bool(price > e10.iloc[-1]), "20": bool(price > e20.iloc[-1]),
                     "50": bool(price > e50.iloc[-1]), "200": bool(long_ and price > e200.iloc[-1])},
            "from20": rnd((price / e20.iloc[-1] - 1) * 100), "from52": rnd((price / hi52 - 1) * 100),
            "stage2": int(stage2), "rel": rel, "relHist": rel_hist, "rrg": rrg(r_),
            "ret": {k: rnd(v, 2) for k, v in now.items()}, "gap": gap,
            "trend": trend_label(gap.get("3M"), gap.get("1Y")), "trendPrev": trend_label(gp("3M"), gp("1Y")),
            "pe": rnd(pe_now, 2), "pb": rnd(last["pb"], 2), "dy": rnd(last["dy"], 2),
            "peMed": rnd(pe_med, 2), "peN": int(len(pe_hist)) if pe_med else None,
            "peFrom": pe_hist.index[0].strftime("%Y-%m-%d") if pe_med else None,
            "peDev": rnd((pe_now / pe_med - 1) * 100) if pe_now and pe_med else None,
        })
    write_index_charts(market, defs, data, out_dir)
    bl = bench.iloc[-1]
    payload = {"generated": pd.Timestamp.now("UTC").isoformat(), "source": "NSE", "benchmark": "Nifty 500",
               "asOf": asof.strftime("%Y-%m-%d"), "prevAsOf": m1_day.strftime("%Y-%m-%d") if m1_day is not None else None,
               "bench": {"price": rnd(float(bc.iloc[-1]), 2), "ret": {k: rnd(v, 2) for k, v in b_now.items()},
                         "pe": rnd(bl["pe"], 2), "pb": rnd(bl["pb"], 2), "dy": rnd(bl["dy"], 2)},
               "rows": rows}
    (out_dir / f"{market}-sectoridx.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"[{market}] wrote {len(rows)} sector and theme indices from NSE (as of {payload['asOf']})", flush=True)


def sig4(x):
    """Round to 4 significant digits (enough for % changes, keeps the closes file small)."""
    if x is None or x != x:
        return None
    x = float(x)
    if x == 0:
        return 0
    return round(x, max(0, 3 - int(math.floor(math.log10(abs(x))))))


def write_closes(market, frames, out_dir, sessions=250):
    """One file with ~1 year of daily closes per stock, for 'Hist. price / Gain % since'."""
    C = pd.DataFrame({t: f["Close"] for t, f in frames.items()}).sort_index().iloc[-sessions:]
    payload = {"dates": [d.strftime("%Y-%m-%d") for d in C.index],
               "c": {t: [sig4(x) for x in C[t].tolist()] for t in C.columns}}
    (out_dir / f"{market}-closes.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")


def sector_flows(market, frames, sector_of, out_dir, sessions=15):
    """Sector money-flow heatmaps: turnover, net advancing-vs-declining turnover, turnover vs the
    sector's own 9-session average, and average Chaikin Money Flow today / 1W / 2W / 1M ago."""
    C = pd.DataFrame({t: f["Close"] for t, f in frames.items()}).sort_index()
    H = pd.DataFrame({t: f["High"] for t, f in frames.items()}).reindex(C.index)
    L = pd.DataFrame({t: f["Low"] for t, f in frames.items()}).reindex(C.index)
    V = pd.DataFrame({t: f["Volume"] for t, f in frames.items()}).reindex(C.index)
    turn = C * V
    chg = C.pct_change(fill_method=None)
    mfm = ((C - L) - (H - C)) / (H - L).replace(0, np.nan)
    cmf = (mfm * V).rolling(20, min_periods=20).sum() / V.rolling(20, min_periods=20).sum()
    total = turn.sum(axis=1)
    out = {}
    for sec in sorted({sector_of[t] for t in C.columns if t in sector_of}):
        cols = [t for t in C.columns if sector_of.get(t) == sec]
        if len(cols) < 3:
            continue
        st = turn[cols].sum(axis=1)
        adv = turn[cols].where(chg[cols] > 0).sum(axis=1)
        dec = turn[cols].where(chg[cols] < 0).sum(axis=1)
        adnet = (adv - dec) / st.replace(0, np.nan)
        rel = st / st.rolling(9, min_periods=5).mean()
        share = st / total.replace(0, np.nan) * 100
        cm = cmf[cols].mean(axis=1)
        pick = lambda s_, n: rnd(s_.iloc[-1 - n], 3) if len(s_) > n and pd.notna(s_.iloc[-1 - n]) else None
        c0, cm1 = pick(cm, 0), pick(cm, 22)
        trend = None if c0 is None or cm1 is None else ("Rising" if c0 - cm1 > 0.05 else "Falling" if c0 - cm1 < -0.05 else "Flat")
        out[sec] = {
            "n": len(cols),
            "turn": [rnd(x / 1e7, 1) for x in st.iloc[-sessions:]],          # ₹ Cr (IN) / $10M (US)
            "adnet": [rnd(x, 3) for x in adnet.iloc[-sessions:]],
            "rel": [rnd(x, 2) for x in rel.iloc[-sessions:]],
            "share": rnd(share.iloc[-1], 2), "share5": rnd(share.iloc[-6], 2) if len(share) > 5 else None,
            "cmf": [c0, pick(cm, 5), pick(cm, 10), cm1], "cmfTrend": trend,
        }
    payload = {"dates": [d.strftime("%Y-%m-%d") for d in C.index[-sessions:]], "sectors": out}
    (out_dir / f"{market}-sectors.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")


# --------------------------------------------------------------------------------- main
def drop_unfinished_bar(frames: dict, tz: str, close_hhmm: str):
    """If the market is still open, today's bar is partial — drop it so signals use completed bars."""
    now = pd.Timestamp.now(tz)
    hh, mm = map(int, close_hhmm.split(":"))
    if now.hour * 60 + now.minute >= hh * 60 + mm:
        return
    today = now.normalize().tz_localize(None)
    for k, df in frames.items():
        if len(df) and df.index[-1] >= today:
            frames[k] = df.iloc[:-1]


def chart_file_name(ticker: str) -> str:
    """Filesystem/URL-safe name; must match chartFile() in assets/app.js (e.g. M&M -> M_M)."""
    return re.sub(r"[^A-Za-z0-9-]", "_", ticker) + ".json"


def write_charts(market: str, universe, sym, daily, out_dir: Path):
    """One small OHLCV file per stock for the in-site candlestick chart (loaded on demand)."""
    folder = out_dir / "charts" / market
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    n = 0
    for u in universe:
        df = daily.get(sym[u["ticker"]])
        if df is None or len(df) < 2:
            continue
        dec = 1 if df["Close"].iloc[-1] > 1000 else 2
        payload = {
            "t": [d.strftime("%Y-%m-%d") for d in df.index],
            "o": [rnd(x, dec) for x in df["Open"]], "h": [rnd(x, dec) for x in df["High"]],
            "l": [rnd(x, dec) for x in df["Low"]], "c": [rnd(x, dec) for x in df["Close"]],
            "v": [int(x) if x == x else 0 for x in df["Volume"]],
        }
        (folder / chart_file_name(u["ticker"])).write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        n += 1
    print(f"[{market}] wrote {n} chart files → {folder}", flush=True)


REPO = Path(__file__).resolve().parents[2]   # the repository (archive/ lives here)
NIFTY500 = {"Nifty 50", "Next 50", "Midcap 150", "Smallcap 250"}
TURN_Q = 10 * 1e7          # ₹10 Cr: the quality filter for Today's scan tiles


def mood_raw(e20, e200, d20, d200, nifty_up, vix_spike):
    """Green / yellow / red from Nifty 500 breadth, Nifty vs its 50-day EMA and India VIX (same rule as the site text)."""
    if e200 >= 50 and d200 >= 0 and d20 >= 0 and nifty_up and not vix_spike:
        return "green"
    if (e200 < 40 and d200 < 0) or (e200 < 50 and d200 < 0 and d20 < 0):
        return "red"
    return "yellow"


def market_mood(series, nifty_close, days=60):
    """The Today banner: a daily mood that changes only after 2 sessions in a row agree, with the date it began."""
    e20, e200 = series["e20"].dropna(), series["e200"].dropna()
    vix = None
    try:
        vd = download_ohlcv(["^INDIAVIX"], period="1y").get("^INDIAVIX")
        vix = vd["Close"] if vd is not None else None
    except Exception as e:
        print(f"  ! India VIX: {e}", file=sys.stderr)
    nc = nifty_close.copy() if nifty_close is not None else None
    if nc is not None:
        nc.index = nc.index.tz_localize(None) if getattr(nc.index, "tz", None) else nc.index
    e50 = ema(nc, 50) if nc is not None else None
    if vix is not None:
        vix.index = vix.index.tz_localize(None) if getattr(vix.index, "tz", None) else vix.index
    dates = list(e200.index[-days:])
    hist, cur, since, run = [], None, None, []
    for d in dates:
        i = e200.index.get_loc(d)
        if i < 5:
            continue
        v20, v200 = float(e20.loc[d]), float(e200.loc[d])
        d20, d200 = v20 - float(e20.iloc[i - 5]), v200 - float(e200.iloc[i - 5])
        dn = d.tz_localize(None) if getattr(d, "tzinfo", None) else d
        up = True
        if nc is not None:
            sub = nc[nc.index <= dn]
            up = bool(len(sub) and float(sub.iloc[-1]) > float(e50[e50.index <= dn].iloc[-1]))
        vx, spike = None, False
        if vix is not None:
            vs = vix[vix.index <= dn]
            if len(vs) >= 21:
                vx = float(vs.iloc[-1])
                spike = vx >= 1.2 * float(vs.iloc[-21:-1].median()) or vx >= 22
        r = mood_raw(v20, v200, d20, d200, up, spike)
        run = run + [r] if run and run[-1] == r else [r]
        if cur is None:
            cur, since = r, d
        elif r != cur and len(run) >= 2:
            cur, since = r, dates[dates.index(d) - 1]
        hist.append({"date": d.strftime("%Y-%m-%d"), "raw": r, "mood": cur,
                     "e20": rnd(v20), "e200": rnd(v200), "d20": rnd(d20), "d200": rnd(d200), "niftyUp": up,
                     "vix": rnd(vx, 2) if vx is not None else None, "vixSpike": spike})
    last = hist[-1]
    return {"mood": last["mood"], "since": since.strftime("%Y-%m-%d"), "raw": last["raw"], "now": last,
            "history": [{"date": h["date"], "mood": h["mood"]} for h in hist[-20:]]}


SCAN_RULES = {   # Today's scan tiles (the same tests as assets/rules.js), all with the quality filter
    "s2lead": lambda r: r["stage2"] >= 6 and (r.get("rs") or 0) >= 80,
    "volspike": lambda r: r.get("volSpike") is not None and r["volSpike"] >= 2 and (r.get("chg") or 0) > 0,
    "high52": lambda r: r.get("from52") is not None and r["from52"] >= -0.5 and (r.get("chg") or 0) > 0,
    "tight": lambda r: r["stage2"] >= 5 and bool({"nr7", "inside_bar"} & set(r.get("pat") or [])),
}


def scan_counts(rows, session, out_dir, back=5):
    """Today's scan tile counts, and the same counts from the archived data `back` sessions earlier."""
    q = lambda r: r.get("cap") != "MI" and (r.get("turnover") or 0) >= TURN_Q
    now = {k: sum(1 for r in rows if q(r) and f(r)) for k, f in SCAN_RULES.items()}
    out = {k: {"n": n} for k, n in now.items()}
    arch = REPO / "archive" / "market"
    days = sorted(p.name for p in arch.iterdir() if p.is_dir() and p.name < session.strftime("%Y-%m-%d")) if arch.exists() else []
    if len(days) >= back:
        f = arch / days[-back] / "IN-daily.json.gz"
        if f.exists():
            import gzip
            old = json.loads(gzip.decompress(f.read_bytes()))["rows"]
            for k, fn in SCAN_RULES.items():
                try:
                    out[k].update({"prev": sum(1 for r in old if q(r) and fn(r)), "prevDate": days[-back]})
                except Exception:
                    pass
    return out


def build_market(market: str, with_earnings: bool, out_dir: Path):
    cfg = MARKETS[market]
    universe = read_universe(cfg["universe"])
    sym = {u["ticker"]: (u.get("yahoo") or u["ticker"] + cfg["suffix"]) for u in universe}
    print(f"[{market}] downloading {len(sym)} symbols …", flush=True)
    daily = download_ohlcv(list(sym.values()))
    print(f"[{market}] got data for {len(daily)} / {len(sym)}", flush=True)
    drop_unfinished_bar(daily, cfg["tz"], cfg["close"])
    write_charts(market, universe, sym, daily, out_dir)

    earnings = {}
    if with_earnings:
        # Earnings dates are one slow, rate-limited request per stock: fetch them for index
        # members (large/mid/small cap) only; micro caps show "--" in the earnings columns.
        targets = {u["ticker"]: sym[u["ticker"]] for u in universe if u["cap"] != "MI"}
        print(f"[{market}] fetching earnings dates for {len(targets)} stocks …", flush=True)
        with ThreadPoolExecutor(max_workers=4) as ex:
            for t, res in zip(targets, ex.map(fetch_earnings, targets.values())):
                earnings[t] = res
    idx, idx_data = indices(cfg["indices"], cfg["tz"], cfg["close"])
    write_index_charts(market, cfg["indices"], idx_data, out_dir)
    bench_df = idx_data.get(cfg["indices"][0][1])
    bench_close = bench_df["Close"] if bench_df is not None else None
    try:
        sector_indices(market, bench_close, cfg["tz"], cfg["close"], out_dir)
    except Exception as e:  # never block the main build
        print(f"  ! sectoral indices: {e}", file=sys.stderr)
    sector_of = {u["ticker"]: u["sector"] for u in universe}
    mcap_div = 1e7 if market == "IN" else 1e9   # ₹ crore / $ billion

    for tf in ("daily", "weekly"):
        weekly = tf == "weekly"
        frames, rows = {}, []
        for u in universe:
            d = daily.get(sym[u["ticker"]])
            if d is None:
                continue
            df = resample(d, "W-FRI") if weekly else d
            bench = None
            if bench_close is not None:
                bench = resample(bench_df, "W-FRI")["Close"] if weekly else bench_close
            try:
                row = compute_stock(u, df, d, tf, earnings.get(u["ticker"], (None, None, [])), bench)
            except Exception as e:  # keep going on bad symbols
                print(f"  ! {u['ticker']}: {e}", file=sys.stderr)
                continue
            if row:
                shares = float(u.get("shares") or 0)
                row["mcap"] = rnd(float(d["Close"].iloc[-1]) * shares / mcap_div, 0 if market == "IN" else 1) if shares else None
                row["idx"] = u.get("index") or None
                row["fo"] = u.get("fo") == "1"
                row["series"] = u.get("series") or "EQ"
                rows.append(row)
                frames[u["ticker"]] = df
        if not rows:
            print(f"[{market}/{tf}] no rows — skipping", file=sys.stderr)
            continue
        rank_rs(rows, weekly)
        session = max(r["_close"].index[-1] for r in rows)
        for r in rows:
            del r["_close"]
        payload = {"session": session.strftime("%Y-%m-%d"), "generated": pd.Timestamp.now("UTC").isoformat(),
                   "indices": idx, "breadth": breadth(frames, weekly), "rows": rows}
        # breadth history per market-cap bucket (Market Health tile charts can switch scope)
        caps, cap_of = {}, {r["ticker"]: r["cap"] for r in rows}
        for cap in ("LC", "MC", "SC", "MI"):
            sub = {t: f for t, f in frames.items() if cap_of.get(t) == cap}
            if len(sub) >= 20:
                caps[cap] = {b["key"]: {"value": b["value"], "delta": b["delta"], "history": b["history"]} for b in breadth(sub, weekly)}
        payload["breadthByCap"] = caps
        if market == "IN" and not weekly:
            idx_of = {r["ticker"]: r.get("idx") for r in rows}
            n500 = {t: f for t, f in frames.items() if idx_of.get(t) in NIFTY500}
            if len(n500) >= 300:
                payload["breadth500"] = breadth(n500, weekly)
                try:
                    payload["mood"] = market_mood(breadth(n500, weekly, raw=True), bench_close)
                except Exception as e:
                    print(f"  ! market mood: {e}", file=sys.stderr)
        if not weekly:
            write_closes(market, frames, out_dir)
            sector_flows(market, frames, sector_of, out_dir)
        prov_tickers = {u["ticker"] for u in universe if session.normalize() in PROVISIONAL.get(sym[u["ticker"]], set())}
        for r in rows:
            if r["ticker"] in prov_tickers:
                r["volSpike"] = None  # hourly volume undercounts the day; don't show a misleading ratio
        if market == "IN" and not weekly:   # after the provisional fix-up, so counts match what the site shows
            try:
                payload["scans"] = scan_counts(rows, session, out_dir)
            except Exception as e:
                print(f"  ! scan counts: {e}", file=sys.stderr)
        prov = len(prov_tickers)
        if prov:  # latest session partly built from hourly data; the site shows a "provisional" badge
            payload["provisional"] = {"date": session.strftime("%Y-%m-%d"), "stocks": prov}
        path = out_dir / f"{market}-{tf}.json"
        path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        print(f"[{market}/{tf}] wrote {len(rows)} stocks → {path}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", choices=["IN", "US", "all"], default="all")
    ap.add_argument("--no-earnings", action="store_true", help="skip the (slow) earnings-date lookup")
    ap.add_argument("--out", default=str(ROOT / "data"))
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for m in (["IN", "US"] if a.market == "all" else [a.market]):
        build_market(m, not a.no_earnings, out)


if __name__ == "__main__":
    main()
