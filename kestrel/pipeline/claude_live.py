#!/usr/bin/env python3
"""Kestrel private live snapshot (Indian market only), for the hourly Claude scheduled task.

One run builds one JSON snapshot for the private "Kestrel live setups" page, with three trade styles
and a trade tracker:

  * Intraday   – opening-range breakouts in F&O stocks that are above VWAP on strong volume.
                 Buy above the 9:15–9:45 high, stop under the range (max ½ daily ATR), targets 1R and 2R.
                 No new entries after 1:30 PM; square off by 3:15 PM.
  * BTST       – F&O stocks closing strong (up 1.5–7%, in the top 30% of the day's range, above VWAP,
                 on above-normal volume, in an uptrend). Buy in the last 15 minutes, sell tomorrow at a target
                 or the stop, or by tomorrow's close. Shown from the 2:20 PM run; the 3:20 PM run is final.
  * Positional – the Cheat Filter pullback / breakout swing setups (one card per stock; both stop choices
                 when a stock is in both scans), with live 15/30-minute confirmations.
  * Board      – every F&O stock ranked by one-directional strength (move from the open ÷ average daily
                 range), bullish and bearish, with the top 3 picks per side and 15-minute order-block levels
                 (zone, stop, liquidity targets, reward:risk), plus a market X-ray, breadth and sector flow.
                 See pipeline/orderblock.py.
  * My trades  – positions you add on the page. Each run works out a trailing stop from the price action
                 since your entry: breakeven at +1R, then a chandelier stop (highest high − k × ATR) from
                 +1.5R; k = 1.5 × 15-min ATR intraday, 2 × 15-min ATR for BTST, 3 × daily ATR positional.
                 The stop only ever moves up.

It reads the end-of-day files published on the GitHub Pages site plus 15-minute bars from Yahoo Finance,
so it needs no local data.

    python pipeline/claude_live.py --out /tmp/kestrel-live.json [--positions DIR]
    python pipeline/claude_live.py --out x.json --now "2026-12-18 14:20"   # replay a past session (test)
    python pipeline/claude_live.py --out x.json --force                   # end-of-day view outside hours

DIR holds one JSON file per position, as saved from the page's "positions" collection (a db_list file works too).
Family members keep their own trades under people/<id>/; pass each with --person ID POS_FILE OPT_FILE LIVE_FILE.
Each run also writes shared/now (the update without anyone's trades, which family members read) and
people/<id>/live/now (that person's own trade status). The owner's snapshot keeps everyone's, keyed "<id>~<trade id>".
The first printed line is "SKIP: <reason>" (nothing to write) or "OK <doc_id> <summary>".
The levels are private: never publish this file on the public site.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import time as dtime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import intraday  # noqa: E402  (shared candidate rules, levels, 15-min fetch and confirmation logic)
import options_live  # noqa: E402  (NSE option chains, strategies, adjustments)
import orderblock  # noqa: E402  (strength board and order blocks)
from intraday import completed_15m, tick_dn, tick_up, volume_baseline  # noqa: E402

SITE = "https://kr15lalit.github.io/Github"
IST = "Asia/Kolkata"
OR_END = dtime(9, 45)               # opening range = first two 15-minute bars
LAST_INTRADAY_ENTRY = dtime(13, 30)
BTST_FROM = dtime(14, 0)
SQUARE_OFF = dtime(15, 10)
TRAIL_K = {"intraday": 1.5, "btst": 2.0, "positional": 3.0}
DEFAULT_T = {"intraday": (1, 2), "btst": (1, 2), "positional": (2, 3)}
MAX_PICKS = 15


def ema_last(v, p):
    k = 2 / (p + 1)
    e = v[0]
    for x in v:
        e = x * k + e * (1 - k)
    return e


def r2(x):
    return None if x is None else round(float(x), 2)


# ------------------------------------------------------------------------- market context
def verdict(daily):
    B = {b["key"]: b for b in daily["breadth"]}
    e200, e20 = B["e200"], B["e20"]
    if e200["value"] >= 50 and e200["delta"] >= 0 and e20["delta"] >= 0:
        mood = "green"
    elif (e200["value"] < 40 and e200["delta"] < 0) or (e200["value"] < 50 and e200["delta"] < 0 and e20["delta"] < 0):
        mood = "red"
    else:
        mood = "yellow"
    text = {
        "green": ("Market supportive", "Breadth is healthy and improving. Act on good setups normally."),
        "yellow": ("Mixed market: be selective", "Trade smaller, and only take setups scoring 8+ in the strongest sectors."),
        "red": ("Market not suitable for new swing trades", "Most stocks are below their long-term averages and breadth is falling. No new positional trades, or only very small ones. Intraday and BTST trades can still work on strong stocks, with small size."),
    }[mood]
    return {"mood": mood, "title": text[0], "text": text[1],
            "e200": e200["value"], "e200d": e200["delta"], "e20": e20["value"], "e20d": e20["delta"]}


def strong_sectors(rows):
    by = {}
    for r in rows:
        by.setdefault(r["sector"], []).append(r)
    out = []
    for name, rs in by.items():
        n = len(rs)
        rs_avg = sum((r.get("rs") or 0) for r in rs) / n
        p20 = sum(1 for r in rs if r["emas"]["20"]) / n * 100
        p200 = sum(1 for r in rs if r["emas"]["200"]) / n * 100
        cmf = sum((r.get("cmf") or 0) for r in rs) / n
        if n >= 3 and rs_avg > 60 and p20 > 60 and cmf > 0:
            out.append({"name": name, "n": n, "rs": round(rs_avg), "p20": round(p20), "score": rs_avg * 0.5 + p20 * 0.25 + p200 * 0.25})
    out.sort(key=lambda s: -s["score"])
    return out[:5]


def market_check(df, now):
    if df is None:
        return {}
    today = completed_15m(df[df.index.date == now.date()], now)
    prev = df[df.index.date < now.date()]
    if not len(today) or not len(prev):
        return {}
    last, pc, op = float(today["Close"].iloc[-1]), float(prev["Close"].iloc[-1]), float(today["Open"].iloc[0])
    chg = (last / pc - 1) * 100
    return {"nifty": round(last, 2), "chg": round(chg, 2), "aboveOpen": last >= op, "paused": chg <= intraday.PAUSE_NIFTY_PCT}


# ------------------------------------------------------------------------- sector pulse (intraday)
def sector_pulse(sidx, data, now):
    """Today's moves of the NSE sector indices against the Nifty 500, from completed 15-minute bars.

    For each index: change since yesterday's close, that change minus the Nifty 500's (relative), the
    change over the last hour, where the price sits in today's range, and its rotation quadrant at the
    last close (from the public sector file). Sorted strongest relative move first."""
    if not sidx or not sidx.get("rows"):
        return None

    def today(sym):
        df = data.get(sym)
        if df is None or df.empty:
            return None
        day = intraday.completed_15m(df[df.index.date == now.date()], now)
        prev = df[df.index.date < now.date()]
        if day.empty or prev.empty:
            return None
        last, pc = float(day["Close"].iloc[-1]), float(prev["Close"].iloc[-1])
        hi, lo = float(day["High"].max()), float(day["Low"].min())
        hour = float(day["Close"].iloc[-5]) if len(day) >= 5 else float(day["Open"].iloc[0])
        return {"last": last, "chg": (last / pc - 1) * 100, "hour": (last / hour - 1) * 100,
                "pos": (last - lo) / (hi - lo) if hi > lo else 0.5, "at": (day.index[-1] + pd.Timedelta(minutes=15)).strftime("%H:%M")}

    bench = today(RRG_BENCH) or today("^NSEI")
    if not bench:
        return None
    quad = lambda p: None if not p else ("Leading" if p[0] >= 100 and p[1] >= 100 else "Weakening" if p[0] >= 100
                                          else "Improving" if p[1] >= 100 else "Lagging")
    rows = []
    for r in sidx["rows"]:
        if r.get("kind") == "theme" or not _yf(r):
            continue            # intraday pulse covers the broad sectors; themes overlap them heavily
        t = today(_yf(r))
        if not t:
            continue
        rows.append({"name": r.get("short") or r["name"], "symbol": r["symbol"], "trend": r.get("trend"), "last": round(t["last"], 2), "chg": round(t["chg"], 2),
                     "rel": round(t["chg"] - bench["chg"], 2), "hour": round(t["hour"], 2), "pos": round(t["pos"], 2),
                     "quad": quad((r.get("rrg") or [None])[-1])})
    if not rows:
        return None
    rows.sort(key=lambda x: -x["rel"])
    return {"at": bench["at"], "bench": "Nifty 500" if data.get(RRG_BENCH) is not None else "Nifty 50",
            "benchChg": round(bench["chg"], 2), "rows": rows}


RRG_BENCH = "^CRSLDX"


def ipo_section(src, now, live_log=None):
    """Private IPO estimates (see ipo_private.py). Live NSE demand when reachable, else the site's IPO file."""
    import ipo_build
    import ipo_private
    try:
        site = src.json("data/IN-ipo.json")
    except Exception:
        site = {}
    cards = None
    try:
        import ipo_data
        cur = [c for c in ipo_data.current() if (c.get("status") or "").lower() == "active"]
        cards = [ipo_build.issue_card(c, []) for c in cur]
    except Exception as e:
        print(f"IPO live fetch failed, using the site file: {e}", file=sys.stderr)
    if cards is None:
        cards = site.get("open", [])
    # Bidding closed, not listed yet: keep them (final estimate on final demand) until they list.
    have = {c.get("symbol") for c in cards}
    today = str(now.date())
    cards = cards + [c for c in site.get("ongoing", []) if c.get("symbol") not in have and (c.get("phase") == "closed"
                     or (c.get("end") and c["end"] < today)) and (c.get("x") or {}).get("tot")]
    sec = ipo_private.section(cards, now=now)
    # Learn from our own live record: once 15+ live estimates of a board have listed, shift new estimates by half of
    # the typical live miss (actual minus estimate), so a lasting lean in the model gets corrected.
    bias = {}
    for sme in (0, 1):
        done = sorted((v for v in (live_log or {}).values() if int(v.get("sme") or 0) == sme and v.get("actualOpen") is not None
                       and v.get("mid") is not None), key=lambda v: v.get("listed") or "")[-30:]
        if len(done) >= 15:
            b = float(pd.Series([v["actualOpen"] - v.get("raw", v["mid"]) for v in done]).median())   # estimates target the open
            if abs(b) >= 1:
                bias[sme] = (round(b / 2, 1), len(done))
    for i in sec["issues"]:
        if i.get("mid") is not None and int(i.get("sme") or 0) in bias:
            adj, n = bias[int(i.get("sme") or 0)]
            price = i.get("price") or 0
            i["adj"], i["adjN"], i["raw"] = adj, n, i["mid"]
            for k in ("mid", "lo", "hi"):
                i[k] = round(i[k] + adj, 1)
            if price:
                i["estPrice"] = round(price * (1 + i["mid"] / 100), 1)
                i["gmp"], i["gmpLo"], i["gmpHi"] = (round(price * i[k] / 100, 1) for k in ("mid", "lo", "hi"))
                i["perLot"] = round((i.get("lot") or 0) * price * i["mid"] / 100)
    sec["liveBias"] = {("sme" if k else "main"): {"adj": v[0], "n": v[1]} for k, v in bias.items()}
    for i in sec["issues"]:
        i["phase"] = "open" if (i.get("end") or "") >= today and not (i.get("end") == today and now.hour >= 17) else "closed"
    sec["upcoming"] = [{k: c.get(k) for k in ("symbol", "company", "sme", "start", "end", "listing", "bandLo", "bandHi", "lot", "minAmt")}
                       for c in site.get("upcoming", [])]
    sec["recent"] = [{k: r.get(k) for k in ("symbol", "listed", "gain", "gainOpen")} for r in site.get("history", {}).get("recent", [])]
    # Listed in the last 7 days: shown beside our final estimate so it can be checked.
    wk = str((now - pd.Timedelta(days=7)).date())
    sec["listedWeek"] = [{k: r.get(k) for k in ("symbol", "company", "sme", "listed", "price", "open", "close", "gain", "gainOpen",
                                                "now", "nowDate", "gainNow", "totX", "qibX")}
                         for r in site.get("history", {}).get("recent", [])
                         if (r.get("listed") or "") >= wk and not str(r.get("symbol", "0"))[:1].isdigit()]   # digits first: debt issues
    # For listings without a live estimate, what the model would have said at close (trained only on earlier listings).
    try:
        import ipo_model as M
        d = M.load()
        for r in sec["listedWeek"]:
            row = d[d["symbol"] == r["symbol"]]
            if row.empty:
                continue
            row = row.iloc[-1]
            past = d[d["listed"] < row["end"]]
            if (past["sme"] == int(row["sme"])).sum() < 40:
                continue
            e = M.Model(past, bool(row["sme"])).estimate(row.to_dict())
            r["model"] = {"mid": e["mid"], "lo": e["lo"], "hi": e["hi"]}
    except Exception as e:
        print(f"IPO backfill skipped: {e}", file=sys.stderr)
    return sec


def ipo_log(prev_log, ipo, now):
    """Latest estimate per IPO, carried from snapshot to snapshot, for the estimate-vs-actual record (kept 400 days)."""
    log = dict(prev_log or {})
    for i in ipo.get("issues", []):
        if i.get("mid") is not None:
            log[i["symbol"]] = {k: i.get(k) for k in ("symbol", "company", "sme", "end", "listing", "price", "mid", "lo",
                                                      "hi", "gmp", "verdict")} | {"at": now.isoformat(timespec="minutes")}
    # Verify: once an IPO has listed, store the actual listing-day result next to our final estimate.
    actual = {r["symbol"]: r for r in ipo.get("recent", []) if r.get("gain") is not None}
    for k, v in log.items():
        if v.get("actual") is None and k in actual:
            v.update(actual=actual[k]["gain"], actualOpen=actual[k].get("gainOpen"), listed=actual[k].get("listed"))
    cut = str((now - pd.Timedelta(days=400)).date())
    return {k: v for k, v in log.items() if (v.get("end") or "9999") >= cut}


IPOLOG_KEEP = ("symbol", "company", "sme", "start", "end", "listing", "price", "lot", "mid", "lo", "hi", "reg", "gmp", "verdict",
               "odds", "mood", "x", "adj", "raw", "final")


def ipolog_writes(log_docs, ipo, now, seed=None):
    """The permanent IPO record (collection "ipolog", one document per IPO, never trimmed): every estimate while bidding
    was open (trail), the final one with its demand figures, and after listing the actual result and the price a week
    later. Returns (writes, log) where log is the whole record as {symbol: doc}."""
    log = {k: dict(v) for k, v in (log_docs or {}).items()}
    if not log and seed:                                       # first run: start from the snapshot's old ipoLog
        log = {k: {**v, "trail": []} for k, v in seed.items() if isinstance(v, dict)}
        changed = set(log)
    else:
        changed = set()
    at = now.isoformat(timespec="minutes")
    for i in ipo.get("issues", []):
        if i.get("mid") is None or not i.get("symbol"):
            continue
        sym = i["symbol"]
        d = log.get(sym, {"trail": []})
        new = {k: i.get(k) for k in IPOLOG_KEEP if i.get(k) is not None}
        if d.get("final") and d.get("mid") is not None and i.get("phase") == "closed" and d.get("x") == new.get("x"):
            continue                                           # already holds the final estimate on the final demand
        tr = list(d.get("trail") or [])
        if not tr or tr[-1].get("mid") != new.get("mid") or tr[-1].get("tot") != (new.get("x") or {}).get("tot"):
            tr.append({"at": at, "mid": new.get("mid"), "tot": (new.get("x") or {}).get("tot")})
        d.update(new, trail=tr[-80:], at=at, first=d.get("first", new.get("mid")))
        log[sym] = d
        changed.add(sym)
    recent = {r["symbol"]: r for r in ipo.get("listedWeek", []) + ipo.get("recent", []) if r.get("symbol")}
    today = str(now.date())
    for sym, d in log.items():
        r = recent.get(sym)
        if not r:
            continue
        if d.get("actual") is None and r.get("gain") is not None:
            d.update(actual=r["gain"], actualOpen=r.get("gainOpen"), listed=r.get("listed"), close=r.get("close"))
            changed.add(sym)
        if (d.get("listed") and d.get("week") is None and r.get("gainNow") is not None and r.get("nowDate")
                and str(pd.Timestamp(d["listed"]).date() + pd.Timedelta(days=7)) <= r["nowDate"] <= today):
            d.update(week=r["gainNow"], weekDate=r["nowDate"])
            changed.add(sym)
    return [("set", "ipolog", k, log[k]) for k in sorted(changed) if re.fullmatch(r"[A-Za-z0-9_\-&.]{1,40}", k)], log


def log_view(log):
    """The compact copy of the record kept in the snapshot for the page."""
    return {k: {f: v.get(f) for f in ("symbol", "company", "sme", "end", "listing", "price", "mid", "lo", "hi", "gmp", "verdict",
                                        "adj", "actual", "actualOpen", "listed", "week", "first")} for k, v in log.items()}


def latest_snap(folder):
    docs = load_docs(folder)
    return (max(docs), docs[max(docs)]) if docs else (None, None)


def _yf(r):
    """Yahoo symbol for a sector-index row (NSE-sourced rows carry it in 'yf'; theme-only ones have none)."""
    if "yf" in r:
        return r["yf"]
    return None if str(r.get("symbol", "")).startswith("IDX:") else r.get("symbol")


# ------------------------------------------------------------------------- per-stock stats
def daily_from_15m(df):
    return df.resample("1D").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna(subset=["Close"])


def atr(h, l, c, n=14):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    tr = tr[-n:]
    return sum(tr) / len(tr) if tr else None


def day_stats(df, now):
    """Today's picture for one stock from its 15-minute bars (completed bars only)."""
    if df is None or df.empty:
        return None
    day = completed_15m(df[df.index.date == now.date()], now)
    hist = df[df.index.date < now.date()]
    if len(day) < 2 or hist.empty:
        return None
    hd = daily_from_15m(hist)
    if len(hd) < 15:
        return None
    tp = (day["High"] + day["Low"] + day["Close"]) / 3
    vol = float(day["Volume"].sum())
    end = day.index[-1] + pd.Timedelta(minutes=15)
    base = volume_baseline(hist, end.time())
    orb = day[day.index.time < OR_END]
    h15 = pd.concat([hist.tail(60), day])
    return {
        "last": float(day["Close"].iloc[-1]), "prev": float(hd["Close"].iloc[-1]),
        "open": float(day["Open"].iloc[0]), "high": float(day["High"].max()), "low": float(day["Low"].min()),
        "vwap": float((tp * day["Volume"]).sum() / vol) if vol > 0 else None,
        "rvol": round(vol / base, 2) if base else None,
        "orh": float(orb["High"].max()) if len(orb) else None, "orl": float(orb["Low"].min()) if len(orb) else None,
        "datr": atr(list(hd["High"]), list(hd["Low"]), list(hd["Close"])),
        "atr15": atr(list(h15["High"]), list(h15["Low"]), list(h15["Close"]), 50),
        "hi20": float(hd["High"].tail(20).max()), "prevHigh": float(hd["High"].iloc[-1]),
        "adr": orderblock.adr(hd),
        "day": day, "end": end,
    }


def base_card(r, strong):
    return {"t": r["ticker"], "name": r["name"], "sector": r["sector"], "cap": r["cap"], "rs": r.get("rs"),
            "strong": r["sector"] in strong}


def earn_days(r, today):
    if not r.get("nextEarn"):
        return None
    return (pd.Timestamp(r["nextEarn"]).date() - today).days


def finish(checks):
    return sum(1 for _, ok in checks if ok), len(checks), [c for c, ok in checks if not ok], [c for c, _ in checks]


# ------------------------------------------------------------------------------ intraday
def intraday_picks(rows, stats, now, market, strong):
    if now.time() >= LAST_INTRADAY_ENTRY:
        return [], "No new intraday entries after 1:30 PM: too little time left in the day. Manage open trades only."
    if market.get("paused"):
        return [], "Nifty is down 1% or more: new intraday longs are paused."
    out = []
    for r in rows:
        s = stats.get(r["ticker"])
        if not s or not s["orh"] or not s["vwap"] or not s["datr"] or s["rvol"] is None:
            continue
        if not (r["emas"]["50"] and (r.get("rs") or 0) >= 60):
            continue
        chg = (s["last"] / s["prev"] - 1) * 100
        if not (0.3 <= chg <= 4) or s["last"] <= s["vwap"] or s["rvol"] < 1.5:
            continue
        entry = tick_up(s["orh"] * 1.001)
        stop = tick_dn(max(s["orl"], entry - 0.5 * s["datr"]) * 0.999)
        risk = entry - stop
        if risk <= 0 or risk / entry * 100 > 2.5:
            continue
        max_buy = tick_dn(entry + 0.5 * risk)
        after = s["day"][s["day"].index.time >= OR_END]
        broke = after[after["Close"] > s["orh"]]
        if len(broke):
            since = after[after.index >= broke.index[0]]
            if float(since["Low"].min()) <= stop or s["last"] > max_buy:
                continue                          # failed already, or too far to chase
            status, note = "ready", f"Broke the opening range at {(broke.index[0] + pd.Timedelta(minutes=15)):%H:%M}; buy between ₹{entry:,.2f} and ₹{max_buy:,.2f}"
        elif s["last"] >= s["orh"] * 0.99:
            status, note = "watching", f"Near the opening-range high; buy only above ₹{entry:,.2f}"
        else:
            continue
        ed = earn_days(r, now.date())
        n, of, failed, names = finish([
            ("RS 80+", (r.get("rs") or 0) >= 80),
            ("Sector in today's top 5", r["sector"] in strong),
            ("Volume 2x+ normal for this time", s["rvol"] >= 2),
            ("Nifty green today", market.get("chg", 0) > 0),
            ("Above yesterday's high", s["last"] > s["prevHigh"]),
            ("Risk 1.5% or less", risk / entry * 100 <= 1.5),
        ])
        out.append({**base_card(r, strong), "mode": "intraday", "status": status, "note": note,
                    "score": n, "of": of, "failed": failed, "checks": names,
                    "warn": [f"Results in {ed} day(s)"] if ed is not None and 0 <= ed <= 1 else [],
                    "price": r2(s["last"]), "chg": round(chg, 2), "rvol": s["rvol"], "vwap": r2(s["vwap"]),
                    "entry": entry, "stop": stop, "maxBuy": max_buy, "t1": r2(entry + risk), "t2": r2(entry + 2 * risk),
                    "riskPct": round(risk / entry * 100, 2),
                    "basis": f"Opening-range low ₹{s['orl']:,.2f}, capped at ½ daily ATR (₹{s['datr']:,.2f})",
                    "exit": "Square off by 3:15 PM whatever happens"})
    out.sort(key=lambda c: (c["status"] != "ready", -c["score"], -c["rvol"]))
    return out[:MAX_PICKS], ""


# ---------------------------------------------------------------------------------- BTST
def btst_picks(rows, stats, now, market, strong):
    if now.time() < BTST_FROM:
        return [], "BTST picks appear at the 2:20 PM update; the 3:20 PM update is the final list."
    out = []
    for r in rows:
        s = stats.get(r["ticker"])
        if not s or not s["vwap"] or not s["datr"] or s["rvol"] is None:
            continue
        if not (r["emas"]["20"] and r["emas"]["50"] and (r.get("rs") or 0) >= 60):
            continue
        rng = s["high"] - s["low"]
        chg = (s["last"] / s["prev"] - 1) * 100
        loc = (s["last"] - s["low"]) / rng if rng > 0 else 0
        if not (1.5 <= chg <= 7) or loc < 0.7 or s["last"] <= s["vwap"] or s["rvol"] < 1.3:
            continue
        ed = earn_days(r, now.date())
        if ed is not None and 0 <= ed <= 1:
            continue                              # results overnight: a gamble, not a BTST
        entry = r2(s["last"])
        stop = tick_dn(max(s["low"], entry - s["datr"]) * 0.998)
        risk = entry - stop
        if risk <= 0 or risk / entry * 100 > 4:
            continue
        n, of, failed, names = finish([
            ("Closing near the day's high (top 10%)", loc >= 0.9),
            ("At a 20-day high", s["high"] >= s["hi20"]),
            ("Volume 2x+ normal for this time", s["rvol"] >= 2),
            ("RS 80+", (r.get("rs") or 0) >= 80),
            ("Sector in today's top 5", r["sector"] in strong),
            ("Nifty green today", market.get("chg", 0) > 0),
        ])
        final = now.time() >= dtime(15, 0)
        out.append({**base_card(r, strong), "mode": "btst", "status": "ready" if final else "early",
                    "note": ("Buy in the last 15 minutes, up to ₹{:,.2f}".format(tick_dn(entry * 1.005)) if final
                             else "Early look: confirm at the 3:20 PM update before buying"),
                    "score": n, "of": of, "failed": failed, "checks": names, "warn": [],
                    "price": entry, "chg": round(chg, 2), "rvol": s["rvol"], "vwap": r2(s["vwap"]),
                    "entry": entry, "stop": stop, "maxBuy": tick_dn(entry * 1.005),
                    "t1": r2(entry + risk), "t2": r2(entry + 2 * risk), "riskPct": round(risk / entry * 100, 2),
                    "basis": f"Higher of today's low ₹{s['low']:,.2f} and 1 daily ATR (₹{s['datr']:,.2f}) below",
                    "exit": "Sell tomorrow at a target or the stop; if neither, sell before tomorrow's close"})
    out.sort(key=lambda c: (-c["score"], -c["rvol"]))
    return out[:MAX_PICKS], ""


# ---------------------------------------------------------------------------- positional
def levels(r, kind, b):
    lv = intraday.levels(r, kind, b)
    if not lv:
        return None
    risk = lv["entry"] - lv["stop"]
    basis = None
    if kind == "bo" and r.get("bo") and r["bo"].get("date") in b["t"]:
        i = b["t"].index(r["bo"]["date"])
        if i > 40 and abs(tick_dn(max(b["c"][i - 40:i]) * 0.98) - lv["stop"]) < 1e-9:
            basis = f"2% below the breakout level ₹{max(b['c'][i - 40:i]):,.2f}"
    if not basis:
        e20, low5 = ema_last(b["c"], 20), min(b["l"][-5:])
        basis = f"1% below the {'20-day EMA' if e20 <= low5 else '5-day low'} (₹{min(e20, low5):,.2f})"
    return {**lv, "basis": basis, "t1": round(lv["entry"] + 2 * risk, 2), "t2": round(lv["entry"] + 3 * risk, 2),
            "hi52": max(b["h"][-252:]), "close": b["c"][-1], "gapPct": round((lv["entry"] / b["c"][-1] - 1) * 100, 2)}


def swing_score(r, kind, lv, v, strong, session):
    h = r.get("rsHist") or []
    ed = None
    if r.get("nextEarn"):
        ed = (pd.Timestamp(r["nextEarn"]) - pd.Timestamp(session)).days
    n, of, failed, names = finish([
        ("Market: above 200 EMA ≥ 50% and rising", v["e200"] >= 50 and v["e200d"] >= 0),
        ("Sector in today's top 5", r["sector"] in strong),
        ("Stage 2 score 6–7", r["stage2"] >= 6),
        ("RS 80+ and rising", (r.get("rs") or 0) >= 80 and len(h) == 4 and h[3] is not None and h[0] is not None and h[3] >= h[0]),
        ("Within 15% of 52-week high", r["from52"] >= -15),
        ("0–5% above the 20 EMA", 0 <= r["from20"] <= 5),
        ("RSI 50–65 and turning up", 50 <= r["rsi"] <= 65 and r["rsiAboveMA"]),
        ("Breakout on 1.5x+ volume", ((r.get("bo") or {}).get("vol") or 0) >= 1.5) if kind == "bo"
        else ("Calm volume (not a high-volume day)", r.get("volSpike") is None or r["volSpike"] <= 1.3),
        ("No results within 2 weeks", ed is None or ed < 0 or ed > 14),
        ("Stop within 8% (2:1 reward-to-risk)", bool(lv) and lv["riskPct"] <= 8),
    ])
    warn = []
    if ed is not None and 0 <= ed <= 14:
        warn.append(f"Results in {ed} day{'s' if ed != 1 else ''}")
    if lv and lv["riskPct"] > 8:
        warn.append(f"Stop is {lv['riskPct']:.1f}% away: too wide, consider skipping")
    if lv and lv["entry"] * 1.005 < lv["hi52"] < lv["t1"]:
        warn.append(f"52-week high ₹{lv['hi52']:,.2f} sits before target 1")
    if lv and lv["gapPct"] > 2:
        warn.append(f"Trigger is {lv['gapPct']:.1f}% above the close (sold off from the high)")
    return n, of, failed, warn, names


ORDER = {"confirmed": 0, "ready": 0, "triggered": 1, "early": 1, "watching": 2, "eod": 3, "invalidated": 4}


def positional_picks(cands, bars, data, now, live, market, v, strong, session):
    by = {}
    for kind, rows in cands.items():
        for r in rows:
            lv = levels(r, kind, bars.get(r["ticker"]))
            n, of, failed, warn, names = swing_score(r, kind, lv, v, strong, session)
            opt = {"kind": kind, "score": n, "failed": failed, "checks": names, "warn": warn}
            if lv:
                opt.update({k: lv[k] for k in ("entry", "stop", "maxBuy", "t1", "t2", "riskPct", "basis")})
                df = data.get(r["ticker"] + ".NS")
                if live and df is not None:
                    ev = intraday.evaluate(df, lv, kind, now, bool(market.get("paused")))
                    opt.update({"status": ev["status"], "note": ev.get("note"), "at": ev.get("at"), "final": ev.get("final"),
                                "close30": ev.get("close30")})
                else:
                    opt.update({"status": "eod", "note": "Levels for the next session"})
            else:
                opt.update({"status": "eod", "note": "Levels unavailable: price history missing"})
            card = by.get(r["ticker"])
            if card is None:
                card = {**base_card(r, strong), "mode": "positional", "price": r["price"], "prevClose": r["price"], "options": []}
                df = data.get(r["ticker"] + ".NS")
                if live and df is not None:           # during market hours show the live price, not yesterday's close
                    day = completed_15m(df[df.index.date == now.date()], now)
                    if len(day):
                        last = float(day["Close"].iloc[-1])
                        card.update({"price": r2(last), "chg": round((last / r["price"] - 1) * 100, 2) if r["price"] else None,
                                     "priceAt": day.index[-1].strftime("%H:%M")})
                by[r["ticker"]] = card
            card["options"].append(opt)
    out = []
    for c in by.values():
        c["options"].sort(key=lambda o: (ORDER.get(o["status"], 5), -o["score"]))
        best = c["options"][0]
        c.update({"status": best["status"], "score": max(o["score"] for o in c["options"]), "of": 10,
                  "entry": best.get("entry"), "exit": "Hold for days to weeks; book part at target 1 and trail the rest"})
        out.append(c)
    out.sort(key=lambda c: (ORDER.get(c["status"], 5), -c["score"], -(c["rs"] or 0)))
    return out


# ---------------------------------------------------------------------------- my trades
def load_positions(folder, prefix=""):
    """Open stock trades from a db_list file or a folder of <id>.json files. prefix marks a family member's trades."""
    return [{**p, "id": prefix + k} for k, p in load_docs(folder).items()
            if isinstance(p, dict) and p.get("status", "open") == "open" and p.get("t")]


SEP = "~"   # family trade ids in the owner's snapshot: "<person id>~<trade id>"


def split_person(doc):
    """The shared copy (no one's trades) and each family member's own trade status, from the owner's snapshot."""
    shared = {k: v for k, v in doc.items() if k != "trades"}
    opt = doc.get("options")
    if isinstance(opt, dict):
        shared["options"] = {k: v for k, v in opt.items() if k != "trades"}
    shared["counts"] = {k: v for k, v in (doc.get("counts") or {}).items() if k != "trades"}
    people = {}
    for key, x in (doc.get("trades") or {}).items():
        if SEP in key:
            pid, tid = key.split(SEP, 1)
            people.setdefault(pid, {"trades": {}, "optTrades": {}})["trades"][tid] = {**x, "id": tid}
    for key, x in ((opt or {}).get("trades") or {}).items() if isinstance(opt, dict) else []:
        if SEP in key:
            pid, tid = key.split(SEP, 1)
            people.setdefault(pid, {"trades": {}, "optTrades": {}})["optTrades"][tid] = {**x, "id": tid}
    return shared, people


def person_writes(doc, pids, out_path):
    """Writes for the shared copy and each family member's live doc (members with nothing open get an empty one)."""
    shared, people = split_person(doc)
    sp = Path(out_path).with_name(Path(out_path).stem + "-shared.json")
    sp.write_text(json.dumps(shared, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    w = [("set", "shared", "now", str(sp.resolve()))]
    for pid in sorted(set(pids) | set(people)):
        w.append(("set", f"people/{pid}/live", "now", {"asOf": doc.get("asOf"), "asOfLabel": doc.get("asOfLabel"), **people.get(pid, {"trades": {}, "optTrades": {}})}))
    return w


def manage(p, data, bars, now):
    t = str(p["t"]).upper().strip()
    mode = p.get("mode") if p.get("mode") in TRAIL_K else "positional"
    res = {"id": p["id"], "t": t, "mode": mode}
    try:
        entry, stop0 = float(p["entry"]), float(p["stop"])
        qty = float(p.get("qty") or 0)
    except (KeyError, TypeError, ValueError):
        return {**res, "error": "Entry and stop must be numbers"}
    R = entry - stop0
    if R <= 0:
        return {**res, "error": "The stop must be below the entry price"}
    t1 = float(p.get("t1") or entry + DEFAULT_T[mode][0] * R)
    t2 = float(p.get("t2") or entry + DEFAULT_T[mode][1] * R)
    try:
        at = pd.Timestamp(p.get("entryAt") or now)
        at = at.tz_convert(IST) if at.tzinfo else at.tz_localize(IST)
    except Exception:
        at = now
    df = data.get(t + ".NS")
    if df is None:
        return {**res, "error": f"No price data for {t}: check the NSE symbol"}
    done = completed_15m(df, now)

    if mode == "positional":
        b = bars.get(t)
        rows = []
        if b:
            rows = [(pd.Timestamp(d).date(), h, l, c) for d, h, l, c in zip(b["t"], b["h"], b["l"], b["c"])]
        d15 = daily_from_15m(done)
        for d, row in d15.iterrows():                      # add sessions newer than the published file
            if not rows or d.date() > rows[-1][0]:
                rows.append((d.date(), float(row["High"]), float(row["Low"]), float(row["Close"])))
        hist = [x for x in rows if x[0] < at.date()]
        k_atr = atr([x[1] for x in hist], [x[2] for x in hist], [x[3] for x in hist]) if len(hist) > 15 else None
        seq = [(x[0], x[1], x[2], x[0] > at.date()) for x in rows if x[0] >= at.date()]
        last = rows[-1][3] if rows else None
    else:
        hist = done[done.index + pd.Timedelta(minutes=15) <= at]
        k_atr = atr(list(hist["High"].tail(60)), list(hist["Low"].tail(60)), list(hist["Close"].tail(60)), 50) if len(hist) > 20 else None
        after = done[done.index + pd.Timedelta(minutes=15) > at]
        seq = [(ts, float(x["High"]), float(x["Low"]), ts >= at) for ts, x in after.iterrows()]
        last = float(done["Close"].iloc[-1]) if len(done) else None
    if last is None:
        return {**res, "error": "No prices since your entry yet"}

    trail, hh, stopped = stop0, entry, None
    k = TRAIL_K[mode]
    for ts, hi, lo, check in seq:
        if check and lo <= trail:
            stopped = (trail, ts)
            break
        hh = max(hh, hi)
        gain = (hh - entry) / R
        if gain >= 1:
            trail = max(trail, entry)
        if gain >= 1.5 and k_atr:
            trail = max(trail, tick_dn(hh - k * k_atr))
    fmt = (lambda ts: ts.strftime("%d %b") if mode == "positional" else ts.strftime("%d %b %H:%M"))
    if stopped:
        px = stopped[0]
        action, state = f"Exit: the {'trailing ' if px > stop0 else ''}stop ₹{px:,.2f} was hit ({fmt(stopped[1])})", "stopped"
        last = px
    else:
        state = "open"
        if hh >= t2:
            action = f"Target 2 ₹{t2:,.2f} reached: book most of it, trail the rest with stop ₹{trail:,.2f}"
            state = "t2"
        elif hh >= t1:
            action = f"Target 1 ₹{t1:,.2f} reached: book half, keep the rest with stop ₹{trail:,.2f}"
            state = "t1"
        elif trail > stop0:
            action = f"Raise your stop to ₹{trail:,.2f}" + (" (breakeven: this trade can no longer lose)" if trail >= entry else "")
        else:
            action = f"Hold. Stop stays ₹{stop0:,.2f}; it starts trailing once price reaches ₹{entry + R:,.2f} (+1R)"
        today = now.date()
        if mode == "intraday" and (at.date() < today or now.time() >= SQUARE_OFF):
            action, state = "Square off now: intraday trades close by 3:15 PM", "exit"
        elif mode == "btst" and at.date() < today and now.time() >= dtime(14, 45):
            action, state = "Sell before the close: BTST trades don't carry past day 2", "exit"
        elif mode == "btst" and at.date() == today:
            action += " · hold overnight"
    return {**res, "last": r2(last), "trail": r2(trail), "stop0": r2(stop0), "entry": r2(entry), "qty": qty,
            "t1": r2(t1), "t2": r2(t2), "high": r2(hh), "rNow": round((last - entry) / R, 2),
            "pnl": round((last - entry) * qty, 2) if qty else None, "pnlPct": round((last / entry - 1) * 100, 2),
            "state": state, "action": action}



# ------------------------------------------------------------------------------ journal
# Every actionable recommendation is logged once ("open" collection) and scored against real prices
# by later runs. When its window ends it moves, with its outcome, to the permanent "recs" collection.
#   intraday   : logged when it is in the buy zone; fill = price then; window = the same day to 3:15 PM
#   btst       : logged at the final (3 PM+) list; fill = price then; window = the next trading day to 3:15 PM
#   positional : logged when a 30-min close confirms it; fill = that close; window = 20 trading days
# Fixed-target result: stop first = -1R, target 2 first = +2R/+3R, else exit at the window's last close.
# Trailing result: same trailing-stop rules as "My trades", no fixed target.
WINDOW_DAYS = 20


DOC_VERSIONS = {}           # (source, doc id) -> version, from db_list files


def load_docs(folder):
    """Documents by id, from a folder of <id>.json files or from a db_list file (one {"id", "data", ...} object a line)."""
    out = {}
    if folder and Path(folder).is_file():
        for line in Path(folder).read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
            except Exception:
                continue
            if isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("data"), dict):
                out[d["id"]] = d["data"]
                if isinstance(d.get("version"), int):
                    DOC_VERSIONS[(str(folder), d["id"])] = d["version"]
        return out
    if folder:
        for f in sorted(Path(folder).glob("*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(d, dict):
                out[f.stem] = d
    return out


def same_setup(a, b):
    """The same positional setup seen again (same kind, entry and stop within 0.5%), not a new one."""
    close = lambda x, y: x and y and abs(float(x) - float(y)) <= 0.005 * abs(float(y))
    return a.get("kind") == b.get("kind") and close(a.get("entry"), b.get("entry")) and close(a.get("stop"), b.get("stop"))


def new_recs(intra, btst, pos, now, v, market, known, open_pos=None):
    """open_pos: {stock: its open positional record}. One open positional record per stock: the same setup seen
    again isn't logged twice; a NEW confirmed setup (other kind, or new levels) is logged and the old record is
    closed as replaced (see replaced_by). At most one per stock per run, the best score first."""
    out = {}
    open_pos = {str(t).upper(): r for t, r in (open_pos or {}).items()}
    pos_seen = set()

    def add(c, o, mode, fill, kind=None):
        rid = f"{now:%Y-%m-%d}_{mode}_{c['t']}" + (f"_{kind}" if kind else "")
        if rid in known or rid in out or fill is None or o.get("stop") is None or fill <= o["stop"]:
            return
        out[rid] = {"id": rid, "date": str(now.date()), "time": now.strftime("%H:%M"), "at": now.isoformat(timespec="minutes"),
                    "mode": mode, "kind": kind, "t": c["t"], "name": c["name"], "sector": c["sector"], "cap": c["cap"],
                    "rs": c.get("rs"), "strong": c.get("strong"), "fill": r2(fill), "entry": o["entry"], "stop": o["stop"],
                    "t1": o["t1"], "t2": o["t2"], "riskPct": round((fill - o["stop"]) / fill * 100, 2),
                    "score": o["score"], "of": c.get("of") or 10, "failed": o.get("failed", []), "checks": o.get("checks", []),
                    "rvol": c.get("rvol"), "chg": c.get("chg"), "mood": v["mood"], "niftyChg": market.get("chg")}
    for c in intra:
        if c["status"] == "ready":
            add(c, c, "intraday", max(c["entry"], c["price"]))
    if now.time() >= dtime(15, 0):
        for c in btst:
            if c["status"] == "ready":
                add(c, c, "btst", c["entry"])
    for c in pos:
        T = str(c["t"]).upper()
        if T in pos_seen:
            continue
        old = open_pos.get(T)
        for o in sorted(c["options"], key=lambda o: -(o.get("score") or 0)):
            if o["status"] == "confirmed" and o.get("entry"):
                if old and (same_setup(o, old) or str(old.get("date")) == str(now.date())):
                    break                              # the open one is this setup, or was logged today: keep it
                n0 = len(out)
                add(c, o, "positional", o.get("close30") or o["entry"], o["kind"])
                if len(out) > n0:
                    pos_seen.add(T)
                    if old:
                        out[list(out)[-1]]["replaces"] = old.get("id")
                    break
    return out


def rec_path(rec, data, bars, now):
    """Price path after the signal: ([(ts, open, high, low, close, new_day)], atr, window_complete)."""
    at = pd.Timestamp(rec["at"])
    at = at.tz_convert(IST) if at.tzinfo else at.tz_localize(IST)
    df = data.get(rec["t"] + ".NS")
    done = completed_15m(df, now) if df is not None else None
    end_ok = lambda d: now.date() > d or now.time() >= dtime(15, 15)
    if rec["mode"] in ("intraday", "btst"):
        if done is None:
            return [], None, False
        hist = done[done.index < at].tail(60)
        k_atr = atr(list(hist["High"]), list(hist["Low"]), list(hist["Close"]), 50) if len(hist) > 20 else None
        after = done[done.index >= at]
        if rec["mode"] == "intraday":
            day = at.date()
        else:
            later = sorted({d for d in after.index.date if d > at.date()})
            if not later:
                return [], k_atr, False
            day = later[0]
        win = after[(after.index.date == day) & (after.index.time < dtime(15, 15))]
        seq, prev = [], None
        for ts, x in win.iterrows():
            seq.append((ts, float(x["Open"]), float(x["High"]), float(x["Low"]), float(x["Close"]), ts.date() != (prev or at.date())))
            prev = ts.date()
        return seq, k_atr, end_ok(day)
    b = bars.get(rec["t"])
    rows = [(pd.Timestamp(d).date(), o, h, l, c) for d, o, h, l, c in zip(b["t"], b["o"], b["h"], b["l"], b["c"])] if b else []
    if done is not None:
        for d, x in daily_from_15m(done).iterrows():
            if not rows or d.date() > rows[-1][0]:
                rows.append((d.date(), float(x["Open"]), float(x["High"]), float(x["Low"]), float(x["Close"])))
    hist = [x for x in rows if x[0] < at.date()]
    k_atr = atr([x[2] for x in hist], [x[3] for x in hist], [x[4] for x in hist]) if len(hist) > 15 else None
    seq = []
    if done is not None:                                  # rest of the signal day, on 15-minute bars
        for ts, x in done[(done.index >= at) & (done.index.date == at.date())].iterrows():
            seq.append((ts, float(x["Open"]), float(x["High"]), float(x["Low"]), float(x["Close"]), False))
    later = [x for x in rows if x[0] > at.date()][:WINDOW_DAYS]
    for d, o, h, l, c in later:
        seq.append((pd.Timestamp(d, tz=IST), o, h, l, c, True))
    return seq, k_atr, len(later) >= WINDOW_DAYS and end_ok(later[-1][0])


def score_rec(rec, data, bars, now):
    seq, k_atr, complete = rec_path(rec, data, bars, now)
    fill, stop, t2 = rec["fill"], rec["stop"], rec["t2"]
    R = fill - stop
    fixed = trail_x = None
    trail, hh, hi_all, lo_all, hit1, last = stop, fill, fill, fill, False, None
    k = TRAIL_K[rec["mode"]]
    for ts, o, h, l, c, new_day in seq:
        if fixed is None:
            if new_day and o <= stop:
                fixed = ("stop", o, ts)
            elif new_day and o >= t2:
                fixed = ("target", o, ts)
            elif l <= stop:
                fixed = ("stop", stop, ts)                 # stop and target in one bar: assume the stop
            elif h >= t2:
                fixed = ("target", t2, ts)
            else:
                hit1 = hit1 or h >= rec["t1"]
        if trail_x is None:
            if new_day and o <= trail:
                trail_x = (o, ts)
            elif l <= trail:
                trail_x = (trail, ts)
            else:
                hh = max(hh, h)
                g = (hh - fill) / R
                if g >= 1:
                    trail = max(trail, fill)
                if g >= 1.5 and k_atr:
                    trail = max(trail, tick_dn(hh - k * k_atr))
        hi_all, lo_all, last = max(hi_all, h), min(lo_all, l), (c, ts)
        if fixed and trail_x:
            break
    done_now = bool(fixed and trail_x) or complete
    at_day = str(pd.Timestamp(rec["at"]).date())
    if not done_now or (str(now.date()) == at_day and now.time() < dtime(15, 0)):
        tx = trail_x[0] if trail_x else (last[0] if last else None)
        return None, {"nowR": round((last[0] - fill) / R, 2) if last else None, "hitT1": hit1,
                      "last": r2(last[0]) if last else None,
                      "mfeR": round((hi_all - fill) / R, 2), "maeR": round((lo_all - fill) / R, 2),
                      "trailExit": r2(tx) if tx is not None else None, "trailR": round((tx - fill) / R, 2) if tx is not None else None}
    if last is None:
        return {"result": "nodata", "R": 0, "trailR": 0}, None
    fixed = fixed or ("time", last[0], last[1])
    trail_x = trail_x or (last[0], last[1])
    fmt = "%Y-%m-%d %H:%M" if rec["mode"] != "positional" else "%Y-%m-%d"
    return {"result": fixed[0], "exit": r2(fixed[1]), "exitAt": fixed[2].strftime(fmt), "R": round((fixed[1] - fill) / R, 2),
            "trailExit": r2(trail_x[0]), "trailR": round((trail_x[0] - fill) / R, 2), "hitT1": hit1,
            "mfeR": round((hi_all - fill) / R, 2), "maeR": round((lo_all - fill) / R, 2),
            "closedOn": str(now.date())}, None


def opt_expiry_ok(expiry, now):
    try:
        return pd.Timestamp(expiry).date() >= now.date()
    except Exception:
        return False


def write_batches(folder, writes, versions=None):
    """Plan files for the artifact database tools. files_N.json: entries for db_write_files (sets, at most 40 files and
    700 KB a call); deletes_N.json: ops for db_write (at most 40 a call). Apply every files_N first, then deletes_N:
    nothing is deleted before its replacement exists. Journal and snapshot documents are written once and never
    edited, so an existing one is always at version 1; adjusted option records are rewritten after an adjustment, so
    versions ("coll/id" -> version, from the db_list files) gives ifVersion for documents that already exist."""
    versions = versions or {}
    folder = Path(folder).resolve()
    (folder / "d").mkdir(parents=True, exist_ok=True)
    sets, dels = [], []
    for op, coll, doc_id, body in writes:
        path = f"{coll}/{doc_id}"
        if op == "set":
            f = folder / "d" / f"{coll.replace('/', '_')}__{doc_id}.json"
            if isinstance(body, str):
                f.write_bytes(Path(body).read_bytes())
            else:
                f.write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            e = {"op": "set", "path": path, "file_path": str(f)}
            if path in versions:
                e["ifVersion"] = versions[path]
            sets.append((e, f.stat().st_size))
        else:
            dels.append({"op": "delete", "path": path, "ifVersion": versions.get(path, 1)})
    out, group, size = [], [], 0
    for e, n in sets:
        if group and (len(group) >= 40 or size + n > 700_000):
            out.append(group); group, size = [], 0
        group.append(e); size += n
    if group:
        out.append(group)
    files = []
    for i, g in enumerate(out, 1):
        f = folder / f"files_{i}.json"
        f.write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
        files.append(str(f))
    for i in range(0, len(dels), 40):
        f = folder / f"deletes_{i // 40 + 1}.json"
        f.write_text(json.dumps(dels[i:i + 40], ensure_ascii=False), encoding="utf-8")
        files.append(str(f))
    return files


# ---------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--positions", help="folder of position JSON files saved from the page")
    ap.add_argument("--force", action="store_true", help="write an end-of-day snapshot even outside market hours")
    ap.add_argument("--options", help="folder of saved option trades (the page's \"options\" collection)")
    ap.add_argument("--no-options", action="store_true", help="skip the options section")
    ap.add_argument("--open", help="folder of open journal entries saved from the page's \"open\" collection")
    ap.add_argument("--iv", help="db_list file (or folder) of the page's \"iv\" collection: one document of ATM IVs per day")
    ap.add_argument("--snaps", help="folder of current snapshot documents (older ones are deleted after this run)")
    ap.add_argument("--writes", help="folder for the database write plan (files_N.json, then deletes_N.json) to apply after an OK")
    ap.add_argument("--person", nargs=4, action="append", default=[], metavar=("ID", "POSITIONS_FILE", "OPTIONS_FILE", "LIVE_FILE"),
                    help="a family member: their id and the db_list files of people/ID/positions, people/ID/options and people/ID/live")
    ap.add_argument("--ipolog", help="db_list file of the \"ipolog\" collection (the permanent IPO estimate record)")
    ap.add_argument("--shared", help="db_list file of the \"shared\" collection (for the version of shared/now)")
    ap.add_argument("--list-people", metavar="PEOPLE_FILE", help="print the family member ids in a db_list file of \"people\", one a line, and exit")
    ap.add_argument("--now", help='replay as of an IST time, e.g. "2026-12-18 14:20" (testing)')
    a = ap.parse_args()
    if a.list_people:
        for pid in sorted(load_docs(a.list_people)):
            if re.fullmatch(r"[A-Za-z0-9_\-.:@+]{1,200}", pid):
                print(pid)
        return
    pids = [x[0] for x in a.person]
    load_docs(a.shared)                                        # versions of documents rewritten every run
    ipolog_docs = load_docs(a.ipolog)
    for pid, _, _, lf in a.person:
        load_docs(lf)
    rewrite = {"shared/now": (str(a.shared), "now"), **{f"people/{x[0]}/live/now": (str(x[3]), "now") for x in a.person}}
    rewrite_v = {path: DOC_VERSIONS[k] for path, k in rewrite.items() if k in DOC_VERSIONS}
    rewrite_v.update({f"ipolog/{i}": v for (src, i), v in DOC_VERSIONS.items() if a.ipolog and src == str(a.ipolog)})

    now = pd.Timestamp(a.now, tz=IST) if a.now else pd.Timestamp.now(tz=IST)
    src = intraday.Source(SITE)
    if now.weekday() < 5 and now.time() >= dtime(17, 0) and not a.force:
        # Evening run: only the IPO estimates, on the final demand after bidding closes at 5 PM.
        try:
            ipo = ipo_section(src, now, ipolog_docs)
        except Exception as e:
            print(f"SKIP: IPO update failed: {str(e)[:120]}")
            return
        if not any(i.get("mid") is not None and i.get("end") == str(now.date()) for i in ipo["issues"]):
            print("SKIP: no IPO closed today")
            return
        last_id, last = latest_snap(a.snaps)
        if not last:
            print("SKIP: no snapshot to add the IPO update to")
            return
        lw, log = ipolog_writes(ipolog_docs, ipo, now, last.get("ipoLog"))
        doc = dict(last, ipo=ipo, ipoLog=log_view(log))         # same snapshot, fresh IPO numbers
        Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        doc_id = now.strftime("%Y-%m-%d_%H%M")
        old = [d for d in load_docs(a.snaps) if d[:10] == doc_id[:10] and d != doc_id]
        files = write_batches(a.writes, [("set", "snaps", doc_id, str(Path(a.out).resolve()))] + person_writes(doc, [], a.out) + lw
                              + [("delete", "snaps", d, None) for d in old], rewrite_v) if a.writes else []
        print(f"OK ipo-only {doc_id} · {len(ipo['issues'])} IPOs · apply in order: {' '.join(files) or 'none'}")
        return
    daily = src.json("data/IN-daily.json")
    session = daily["session"]
    after_session = str(now.date()) > session
    trading = now.weekday() < 5 and (after_session or bool(a.now))
    if not trading and not a.force:
        print(f"SKIP: {now:%a %d %b} is not a trading day after the last session ({session})")
        return
    if trading and now.time() < dtime(9, 17) and not a.force:
        print("SKIP: market not open yet")
        return
    in_hours = trading and dtime(9, 17) <= now.time()

    rows = daily["rows"]
    by_t = {r["ticker"]: r for r in rows}
    v = verdict(daily)
    secs = strong_sectors(rows)
    strong = {s["name"] for s in secs}
    cands = intraday.candidates(rows)
    fo = [r for r in rows if r.get("fo") and r.get("series", "EQ") == "EQ"]
    positions = load_positions(a.positions)
    own_open = len(positions)                                    # reported in the OK line, so a run that reads no trades shows up
    open_recs = load_docs(a.open)
    opt_trades = [{**d, "id": k} for k, d in load_docs(a.options).items() if d.get("status", "open") == "open"]
    for pid, pf, of, _ in a.person:                               # family members' own trades, tracked the same way
        positions += load_positions(pf, pid + SEP)
        opt_trades += [{**d, "id": pid + SEP + k} for k, d in load_docs(of).items() if d.get("status", "open") == "open"]
    iv_docs = load_docs(a.iv)                                  # {"2026-12-28": {"NIFTY": 12.9, ...}, ...}
    iv_hist = {}
    for day in sorted(iv_docs)[-260:]:
        for u, x in (iv_docs[day].get("iv") or {}).items():
            if isinstance(x, (int, float)) and x > 0:
                iv_hist.setdefault(u, []).append(float(x))
    snaps_prev = load_docs(a.snaps)
    last_snap = snaps_prev[max(snaps_prev)] if snaps_prev else {}
    today = str(now.date())
    # one positional option idea per underlying and expiry: keys already used, carried from snapshot to snapshot
    prev_peaks = {k: v.get("peak") for k, v in ((last_snap.get("options") or {}).get("trades") or {}).items() if isinstance(v, dict) and v.get("peak") is not None}
    for t_ in opt_trades:
        if t_["id"] in prev_peaks:
            t_["_peak"] = prev_peaks[t_["id"]]
    opt_seen = {k for k in (last_snap.get("optSeen") or []) if isinstance(k, str) and opt_expiry_ok(k.split("|")[-1], now)}
    opt_seen |= {f"{r.get('t')}|{r.get('expiry')}" for r in open_recs.values() if r.get("mode") == "opt"}

    swing_t = sorted({r["ticker"] for k in cands for r in cands[k]})
    pos_t = sorted({str(p["t"]).upper().strip() for p in positions})
    rec_t = sorted({r["t"] for r in open_recs.values() if r.get("t") and r.get("mode") not in ("opt", "optx", "opta", "optt")})
    rec_t += sorted({r["t"] for r in open_recs.values() if r.get("mode") in ("optx", "optt") and r.get("t") not in options_live.INDICES})
    need_bars = sorted(set(swing_t) | set(rec_t) | {str(p["t"]).upper().strip() for p in positions if p.get("mode") == "positional"})

    def get_bars(t):
        try:
            return t, src.json(f"data/charts/IN/{intraday.chart_file(t)}")
        except Exception:
            return t, None
    with ThreadPoolExecutor(max_workers=8) as ex:
        bars = dict(ex.map(get_bars, need_bars))

    data, market, sidx = {}, {}, None
    if in_hours or positions or open_recs:
        syms = sorted({r["ticker"] + ".NS" for r in fo} | {t + ".NS" for t in swing_t + pos_t + rec_t} | {"^NSEI", "^NSEBANK"}
                      | {v[1] for v in options_live.INDICES.values()})   # index candles: option exits are checked on them
        if in_hours:
            try:
                sidx = src.json("data/IN-sectoridx.json")
                syms = sorted(set(syms) | {y for y in map(_yf, sidx.get("rows", [])) if y} | {RRG_BENCH})
            except Exception:
                sidx = None
        data = intraday.fetch_15m(syms)
        market = market_check(data.get("^NSEI"), now)
        if in_hours and not market and now.time() >= dtime(9, 50) and not a.force:
            print("SKIP: no Nifty bars today (market holiday?)")
            return
    live = in_hours and bool(market)

    notes = {}
    intra, btst, board = [], [], None
    pulse = None
    if live:
        try:
            pulse = sector_pulse(sidx, data, now)
        except Exception as e:
            print(f"sector pulse failed: {e}", file=sys.stderr)
    if live:
        stats = {r["ticker"]: day_stats(data.get(r["ticker"] + ".NS"), now) for r in fo}
        intra, notes["intraday"] = intraday_picks(fo, stats, now, market, strong)
        btst, notes["btst"] = btst_picks(fo, stats, now, market, strong)
        prev = load_docs(a.snaps)
        prev_board = next((prev[k].get("board") for k in sorted(prev, reverse=True)
                           if k < now.strftime("%Y-%m-%d_%H%M") and k[:10] == str(now.date()) and prev[k].get("board")), None)
        try:
            board = orderblock.build_board(fo, stats, data, now, prev_board, earn_days)
            if board:
                board["asOf"] = now.strftime("%H:%M")
        except Exception as e:                                 # the board must never break the stock update
            board = {"error": f"Board update failed: {e}"}
    else:
        notes["intraday"] = notes["btst"] = "Intraday and BTST picks appear during market hours on trading days."
    swing_live = live and after_session
    pos = positional_picks(cands, bars, data, now, swing_live, market, v, strong, session)
    trades = [manage(p, data, bars, now) for p in positions] if data else []

    # journal: log new recommendations, score open ones, close those whose window has ended
    fresh = new_recs(intra, btst, pos, now, v, market, set(open_recs),
                     {r.get("t"): {**r, "id": k} for k, r in open_recs.items() if r.get("mode") == "positional"}) if live else {}
    replaced = {r["replaces"]: r["id"] for r in fresh.values() if r.get("replaces")}
    writes, journal, closed = [], [], []
    for rid, rec in sorted(open_recs.items()):
        if rec.get("mode") in ("opt", "optx", "opta", "optt"):
            continue                                           # scored by the options section below
        if not data:
            journal.append({**rec, "id": rid})
            continue
        try:
            outcome, progress = score_rec({**rec, "id": rid}, data, bars, now)
        except Exception as e:                                 # never let one bad entry block the run
            outcome, progress = None, {"note": f"scoring error: {e}"}
        if not outcome and rid in replaced and progress and progress.get("last") is not None:
            # a new confirmed setup on this stock replaces it: close it at the latest price
            outcome = {"result": "replaced", "exit": progress["last"], "exitAt": now.strftime("%Y-%m-%d"), "R": progress.get("nowR") or 0,
                       "trailExit": progress.get("trailExit", progress["last"]), "trailR": progress.get("trailR", progress.get("nowR") or 0),
                       "hitT1": progress.get("hitT1"), "mfeR": progress.get("mfeR"), "maeR": progress.get("maeR"),
                       "closedOn": str(now.date()), "replacedBy": replaced[rid]}
        if outcome:
            closed.append(rid)
            writes += [("set", "recs", rid, {**rec, "id": rid, **outcome}), ("delete", "open", rid, None)]
        else:
            journal.append({**rec, "id": rid, **(progress or {})})
    for rid, rec in fresh.items():
        writes.append(("set", "open", rid, rec))
        journal.append(rec)

    # options: strategies, intraday learning ideas, saved option trades, option journal
    opt_section = None
    if not a.no_options and (live or a.force) and not a.now:
        opt_open = {k: v for k, v in open_recs.items() if v.get("mode") in ("opt", "optx", "opta", "optt")}
        try:
            opt_section, onew, oclosed, oprog = options_live.build_options(
                rows, lambda t: bars.get(t) or get_bars(t)[1], data, now, intra, opt_trades, opt_open, live, iv_hist)
        except Exception as e:                                 # options must never break the stock update
            opt_section, onew, oclosed, oprog = {"error": f"Options update failed: {e}"}, {}, {}, {}
        for rid, out in oclosed.items():
            closed.append(rid)
            body = {k: v for k, v in out.items() if k != "closed"}
            writes += [("set", "recs", rid, {**opt_open[rid], "id": rid, **body}), ("delete", "open", rid, None)]
        for rid, rec in opt_open.items():
            if rid in oclosed:
                continue
            pg = dict(oprog.get(rid, {}))
            upd = pg.pop("update", None)
            if upd:                                            # adjusted iron condor: save its new legs
                upd = {k: v for k, v in upd.items() if k not in ("nowR", "pnlShare", "spotNow")}
                writes.append(("set", "open", rid, upd))
                rec = upd
            journal.append({**rec, "id": rid, **pg})
        if live:
            for rid in [r for r, rec in onew.items() if rec.get("mode") == "opt"]:
                key = f"{onew[rid]['t']}|{onew[rid]['expiry']}"
                if key in opt_seen:
                    del onew[rid]                              # already had an idea for this underlying and expiry
                    onew.pop(rid.replace("_opt_", "_opta_", 1), None)   # and its adjusted and trailed twins
                    onew.pop(rid.replace("_opt_", "_optt_", 1), None)
                else:
                    opt_seen.add(key)
            for rid, rec in onew.items():
                writes.append(("set", "open", rid, rec))
                journal.append(rec)
                fresh[rid] = rec

    ipo = None
    try:
        ipo = ipo_section(src, now, ipolog_docs)
    except Exception as e:
        print(f"IPO section failed: {e}", file=sys.stderr)
        ipo = {"error": str(e)[:200], "issues": []}
    counts = {"intraday": len(intra), "btst": len(btst), "positional": len(pos), "trades": len(trades),
              "confirmed": sum(1 for c in pos if c["status"] == "confirmed")}
    doc = {
        "v": 2, "asOf": now.isoformat(timespec="minutes"), "asOfLabel": now.strftime("%d %b, %H:%M IST"),
        "session": session, "mode": "intraday" if live else "eod", "closed": now.time() >= intraday.MARKET_CLOSE,
        "nifty": market, "verdict": v, "sectors": [{k: s[k] for k in ("name", "n", "rs", "p20")} for s in secs],
        "notes": notes, "counts": counts,
        "intraday": intra, "btst": btst, "positional": pos, "trades": {x["id"]: x for x in trades},
        "journal": [{k: x for k, x in j.items() if k != "checks"} for j in journal],
        "options": opt_section,
        "board": board,
        "sectorPulse": pulse,
        "ipo": ipo,
        "loaded": {"positions": own_open, "allPositions": len(positions), "optTrades": len(opt_trades)},
    }
    # Yesterday's final BTST list: those trades are sold during the next session, so the page keeps showing
    # them (marked "sell today") until that session's close. Taken from the last snapshot of the previous day.
    prev_days = sorted(k for k in snaps_prev if k[:10] < today)
    if prev_days and not doc["closed"]:
        pb = [c for c in (snaps_prev[prev_days[-1]].get("btst") or []) if c.get("status") == "ready"]
        if pb:
            doc["btstPrev"] = {"day": prev_days[-1][:10], "rows": pb}
    ipo_w, ipo_full = ipolog_writes(ipolog_docs, ipo or {}, now, (latest_snap(a.snaps)[1] or {}).get("ipoLog"))
    doc["ipoLog"] = log_view(ipo_full)
    for c in intra + btst:                                     # check names live in the journal, not the snapshot
        c.pop("checks", None)
    for c in pos:
        for o in c["options"]:
            o.pop("checks", None)
    doc["optSeen"] = sorted(opt_seen)
    if isinstance(opt_section, dict) and not opt_section.get("error") and now.time() >= dtime(15, 0) and today not in iv_docs:
        ivs = {it["u"]: it["overview"]["atmIV"] for it in (opt_section.get("indices") or []) + (opt_section.get("stocks") or [])
               if it.get("overview") and it["overview"].get("atmIV")}
        if ivs:
            writes.append(("set", "iv", today, {"date": today, "at": now.strftime("%H:%M"), "iv": ivs}))
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    doc_id = now.strftime("%Y-%m-%d_%H%M")
    # Keep the last snapshot of every earlier day as history (nothing is lost); within today only the newest stays.
    prev = sorted(d for d in load_docs(a.snaps) if d != doc_id)
    day_last = {}
    for d in prev:
        day_last[d[:10]] = d
    old_snaps = [d for d in prev if d[:10] == doc_id[:10] or day_last[d[:10]] != d]
    writes = [("set", "snaps", doc_id, str(Path(a.out).resolve()))] + person_writes(doc, pids, a.out) + ipo_w + writes + [("delete", "snaps", d, None) for d in old_snaps]
    versions = {**{f"open/{i}": v for (src, i), v in DOC_VERSIONS.items() if a.open and src == str(a.open)}, **rewrite_v}
    files = write_batches(a.writes, writes, versions) if a.writes else []
    print(f"OK {doc_id} {doc['mode']} · {counts} · open trades read: {own_open} stock, {len(opt_trades)} option · journal: {len(fresh)} new, {len(closed)} closed, {len(journal)} open"
          f" · {Path(a.out).stat().st_size // 1024} KB · apply in order: {' '.join(files) or 'none'}")


if __name__ == "__main__":
    main()
