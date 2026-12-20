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
  * My trades  – positions you add on the page. Each run works out a trailing stop from the price action
                 since your entry: breakeven at +1R, then a chandelier stop (highest high − k × ATR) from
                 +1.5R; k = 1.5 × 15-min ATR intraday, 2 × 15-min ATR for BTST, 3 × daily ATR positional.
                 The stop only ever moves up.

It reads the end-of-day files published on the GitHub Pages site plus 15-minute bars from Yahoo Finance,
so it needs no local data.

    python pipeline/claude_live.py --out /tmp/kestrel-live.json [--positions DIR]
    python pipeline/claude_live.py --out x.json --now "2026-12-18 14:20"   # replay a past session (test)
    python pipeline/claude_live.py --out x.json --force                   # end-of-day view outside hours

DIR holds one JSON file per position, as saved from the page's "positions" collection.
The first printed line is "SKIP: <reason>" (nothing to write) or "OK <doc_id> <summary>".
The levels are private: never publish this file on the public site.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import time as dtime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import intraday  # noqa: E402  (shared candidate rules, levels, 15-min fetch and confirmation logic)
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
    return sum(1 for _, ok in checks if ok), len(checks), [c for c, ok in checks if not ok]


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
        n, of, failed = finish([
            ("RS 80+", (r.get("rs") or 0) >= 80),
            ("Sector in today's top 5", r["sector"] in strong),
            ("Volume 2x+ normal for this time", s["rvol"] >= 2),
            ("Nifty green today", market.get("chg", 0) > 0),
            ("Above yesterday's high", s["last"] > s["prevHigh"]),
            ("Risk 1.5% or less", risk / entry * 100 <= 1.5),
        ])
        out.append({**base_card(r, strong), "mode": "intraday", "status": status, "note": note,
                    "score": n, "of": of, "failed": failed,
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
        n, of, failed = finish([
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
                    "score": n, "of": of, "failed": failed, "warn": [],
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
    n, of, failed = finish([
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
    return n, of, failed, warn


ORDER = {"confirmed": 0, "ready": 0, "triggered": 1, "early": 1, "watching": 2, "eod": 3, "invalidated": 4}


def positional_picks(cands, bars, data, now, live, market, v, strong, session):
    by = {}
    for kind, rows in cands.items():
        for r in rows:
            lv = levels(r, kind, bars.get(r["ticker"]))
            n, of, failed, warn = swing_score(r, kind, lv, v, strong, session)
            opt = {"kind": kind, "score": n, "failed": failed, "warn": warn}
            if lv:
                opt.update({k: lv[k] for k in ("entry", "stop", "maxBuy", "t1", "t2", "riskPct", "basis")})
                df = data.get(r["ticker"] + ".NS")
                if live and df is not None:
                    ev = intraday.evaluate(df, lv, kind, now, bool(market.get("paused")))
                    opt.update({"status": ev["status"], "note": ev.get("note"), "at": ev.get("at"), "final": ev.get("final")})
                else:
                    opt.update({"status": "eod", "note": "Levels for the next session"})
            else:
                opt.update({"status": "eod", "note": "Levels unavailable: price history missing"})
            card = by.setdefault(r["ticker"], {**base_card(r, strong), "mode": "positional", "price": r["price"], "options": []})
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
def load_positions(folder):
    out = []
    if not folder:
        return out
    for f in sorted(Path(folder).glob("*.json")):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(p, dict) and p.get("status", "open") == "open" and p.get("t"):
            p["id"] = f.stem
            out.append(p)
    return out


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


# ---------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--positions", help="folder of position JSON files saved from the page")
    ap.add_argument("--force", action="store_true", help="write an end-of-day snapshot even outside market hours")
    ap.add_argument("--now", help='replay as of an IST time, e.g. "2026-12-18 14:20" (testing)')
    a = ap.parse_args()

    now = pd.Timestamp(a.now, tz=IST) if a.now else pd.Timestamp.now(tz=IST)
    src = intraday.Source(SITE)
    daily = src.json("data/IN-daily.json")
    session = daily["session"]
    after_session = str(now.date()) > session
    trading = now.weekday() < 5 and (after_session or bool(a.now))
    if not trading and not a.force:
        print(f"SKIP: {now:%a %d %b} is not a trading day after the last session ({session})")
        return
    if trading and now.time() < dtime(9, 30) and not a.force:
        print("SKIP: market not open yet")
        return
    in_hours = trading and dtime(9, 30) <= now.time()

    rows = daily["rows"]
    by_t = {r["ticker"]: r for r in rows}
    v = verdict(daily)
    secs = strong_sectors(rows)
    strong = {s["name"] for s in secs}
    cands = intraday.candidates(rows)
    fo = [r for r in rows if r.get("fo") and r.get("series", "EQ") == "EQ"]
    positions = load_positions(a.positions)

    swing_t = sorted({r["ticker"] for k in cands for r in cands[k]})
    pos_t = sorted({str(p["t"]).upper().strip() for p in positions})
    need_bars = sorted(set(swing_t) | {t for p in positions if p.get("mode") == "positional" for t in [str(p["t"]).upper().strip()]})

    def get_bars(t):
        try:
            return t, src.json(f"data/charts/IN/{intraday.chart_file(t)}")
        except Exception:
            return t, None
    with ThreadPoolExecutor(max_workers=8) as ex:
        bars = dict(ex.map(get_bars, need_bars))

    data, market = {}, {}
    if in_hours or positions:
        syms = sorted({r["ticker"] + ".NS" for r in fo} | {t + ".NS" for t in swing_t + pos_t} | {"^NSEI"})
        data = intraday.fetch_15m(syms)
        market = market_check(data.get("^NSEI"), now)
        if in_hours and not market and now.time() >= dtime(9, 50) and not a.force:
            print("SKIP: no Nifty bars today (market holiday?)")
            return
    live = in_hours and bool(market)

    notes = {}
    intra, btst = [], []
    if live:
        stats = {r["ticker"]: day_stats(data.get(r["ticker"] + ".NS"), now) for r in fo}
        intra, notes["intraday"] = intraday_picks(fo, stats, now, market, strong)
        btst, notes["btst"] = btst_picks(fo, stats, now, market, strong)
    else:
        notes["intraday"] = notes["btst"] = "Intraday and BTST picks appear during market hours on trading days."
    swing_live = live and after_session
    pos = positional_picks(cands, bars, data, now, swing_live, market, v, strong, session)
    trades = [manage(p, data, bars, now) for p in positions] if data else []

    counts = {"intraday": len(intra), "btst": len(btst), "positional": len(pos), "trades": len(trades),
              "confirmed": sum(1 for c in pos if c["status"] == "confirmed")}
    doc = {
        "v": 2, "asOf": now.isoformat(timespec="minutes"), "asOfLabel": now.strftime("%d %b, %H:%M IST"),
        "session": session, "mode": "intraday" if live else "eod", "closed": now.time() >= intraday.MARKET_CLOSE,
        "nifty": market, "verdict": v, "sectors": [{k: s[k] for k in ("name", "n", "rs", "p20")} for s in secs],
        "notes": notes, "counts": counts,
        "intraday": intra, "btst": btst, "positional": pos, "trades": {x["id"]: x for x in trades},
    }
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    doc_id = now.strftime("%Y-%m-%d_%H%M")
    print(f"OK {doc_id} {doc['mode']} · {counts} · {Path(a.out).stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
