#!/usr/bin/env python3
"""Kestrel private live snapshot (Indian market only), for the hourly Claude scheduled task.

Builds one small JSON snapshot of the private Cheat Filter view, so a phone can see it without
your computer being on:

  * market verdict (same rules as cheat.html) and today's strongest sectors
  * every pullback / breakout candidate with its rule-based levels (entry, stop, don't-buy-above,
    2x / 3x targets), its 10-point score and warnings
  * during NSE hours, the intraday status of each setup from pipeline/intraday.py
    (watching / triggered / confirmed / invalidated, on 15- and 30-minute bars)

It reads the end-of-day files already published on the GitHub Pages site, so it needs no local data.

    python pipeline/claude_live.py --out /tmp/kestrel-live.json
    python pipeline/claude_live.py --out x.json --force        # also outside market hours (end-of-day view)

The first printed line is either "SKIP: <reason>" (nothing to publish: weekend, holiday, too early)
or "OK <doc_id> <summary>". The snapshot is written only on OK.
The levels are private: never publish this file on the public site.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import time as dtime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import intraday  # noqa: E402  (same candidate rules and level maths as the Cheat Filter)

SITE = "https://kr15lalit.github.io/Github"
IST = "Asia/Kolkata"


def ema_last(v, p):
    k = 2 / (p + 1)
    e = v[0]
    for x in v:
        e = x * k + e * (1 - k)
    return e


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
        "red": ("Market not suitable for new swing trades", "Most stocks are below their long-term averages and breadth is falling. No new trades, or only very small ones."),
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
        avg = lambda f: sum((f(r) or 0) for r in rs) / n
        rs_avg, p20 = avg(lambda r: r.get("rs")), sum(1 for r in rs if r["emas"]["20"]) / n * 100
        p200 = sum(1 for r in rs if r["emas"]["200"]) / n * 100
        cmf = avg(lambda r: r.get("cmf"))
        if n >= 3 and rs_avg > 60 and p20 > 60 and cmf > 0:
            out.append({"name": name, "n": n, "rs": round(rs_avg), "p20": round(p20), "score": rs_avg * 0.5 + p20 * 0.25 + p200 * 0.25})
    out.sort(key=lambda s: -s["score"])
    return out[:5]


def levels(r, kind, b):
    """Same as cheat.html's levels(), plus the extra fields its warnings use."""
    lv = intraday.levels(r, kind, b)
    if not lv:
        return None
    n = len(b["c"])
    risk = lv["entry"] - lv["stop"]
    basis = None
    if kind == "bo" and r.get("bo") and r["bo"].get("date") in b["t"]:
        i = b["t"].index(r["bo"]["date"])
        if i > 40 and abs(intraday.tick_dn(max(b["c"][i - 40:i]) * 0.98) - lv["stop"]) < 1e-9:
            basis = f"2% below the breakout level ₹{max(b['c'][i - 40:i]):,.2f}"
    if not basis:
        e20, low5 = ema_last(b["c"], 20), min(b["l"][-5:])
        basis = f"1% below the {'20-day EMA' if e20 <= low5 else '5-day low'} (₹{min(e20, low5):,.2f})"
    return {**lv, "basis": basis, "t1": round(lv["entry"] + 2 * risk, 2), "t2": round(lv["entry"] + 3 * risk, 2),
            "hi52": max(b["h"][-252:]), "close": b["c"][n - 1], "gapPct": round((lv["entry"] / b["c"][n - 1] - 1) * 100, 2)}


def score(r, kind, lv, v, strong, session):
    h = r.get("rsHist") or []
    ed = None
    if r.get("nextEarn"):
        ed = (pd.Timestamp(r["nextEarn"]) - pd.Timestamp(session)).days
    checks = [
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
    ]
    warn = []
    if ed is not None and 0 <= ed <= 14:
        warn.append(f"Results in {ed} day{'s' if ed != 1 else ''}")
    if lv and lv["riskPct"] > 8:
        warn.append(f"Stop is {lv['riskPct']:.1f}% away: too wide, consider skipping")
    if lv and lv["entry"] * 1.005 < lv["hi52"] < lv["t1"]:
        warn.append(f"52-week high ₹{lv['hi52']:,.2f} sits before target 1")
    if lv and lv["gapPct"] > 2:
        warn.append(f"Trigger is {lv['gapPct']:.1f}% above the close (sold off from the high)")
    return sum(1 for _, ok in checks if ok), [c for c, ok in checks if not ok], warn


def run_intraday(now):
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "IN.json"
        cmd = [sys.executable, str(ROOT / "pipeline" / "intraday.py"), "--source", SITE, "--out", str(out)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if out.exists():
            return json.loads(out.read_text(encoding="utf-8")), ""
        return None, (p.stdout + p.stderr).strip().splitlines()[-1:] or ["intraday step failed"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--force", action="store_true", help="write an end-of-day snapshot even outside market hours")
    a = ap.parse_args()

    now = pd.Timestamp.now(tz=IST)
    src = intraday.Source(SITE)
    daily = src.json("data/IN-daily.json")
    session = daily["session"]
    trading = now.weekday() < 5 and str(now.date()) > session
    if not trading and not a.force:
        print(f"SKIP: {now:%a %d %b} is not a trading day after the last session ({session})")
        return
    if trading and now.time() < dtime(9, 30) and not a.force:
        print("SKIP: market not open yet")
        return

    live, live_err = (run_intraday(now) if trading and now.time() >= dtime(9, 30) else (None, ""))
    if trading and live is not None and not live.get("market") and now.time() >= dtime(9, 50) and not a.force:
        print("SKIP: no Nifty bars today (market holiday?)")
        return

    v = verdict(daily)
    secs = strong_sectors(daily["rows"])
    strong = {s["name"] for s in secs}
    cands = intraday.candidates(daily["rows"])
    tickers = sorted({r["ticker"] for k in cands for r in cands[k]})

    def get_bars(t):
        try:
            return t, src.json(f"data/charts/IN/{intraday.chart_file(t)}")
        except Exception:
            return t, None
    with ThreadPoolExecutor(max_workers=8) as ex:
        bars = dict(ex.map(get_bars, tickers))

    setups = []
    for kind, rows in cands.items():
        for r in rows:
            lv = levels(r, kind, bars.get(r["ticker"]))
            n, failed, warn = score(r, kind, lv, v, strong, session)
            s = {"t": r["ticker"], "name": r["name"], "sector": r["sector"], "cap": r["cap"], "kind": kind,
                 "score": n, "failed": failed, "warn": warn, "rs": r.get("rs"), "price": r["price"],
                 "strong": r["sector"] in strong}
            if lv:
                s.update({k: lv[k] for k in ("entry", "stop", "maxBuy", "t1", "t2", "riskPct", "basis")})
            st = (live or {}).get("setups", {}).get(kind, {}).get(r["ticker"]) if live else None
            if st:
                s.update({"status": st["status"], "note": st.get("note"), "at": st.get("at"), "final": st.get("final")})
            else:
                s.update({"status": "eod", "note": "Levels for the next session" if lv else "Levels unavailable: price history missing"})
            setups.append(s)
    order = {"confirmed": 0, "triggered": 1, "watching": 2, "eod": 3, "invalidated": 4}
    setups.sort(key=lambda s: (order.get(s["status"], 5), -s["score"], -(s["rs"] or 0)))

    counts = {}
    for s in setups:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    doc = {
        "asOf": now.isoformat(timespec="minutes"), "asOfLabel": now.strftime("%d %b, %H:%M IST"),
        "session": session, "mode": "intraday" if live else "eod",
        "closed": bool(live and live.get("closed")), "liveNote": " ".join(live_err) if (trading and not live) else "",
        "nifty": (live or {}).get("market") or {}, "verdict": v, "sectors": [{k: s[k] for k in ("name", "n", "rs", "p20")} for s in secs],
        "counts": counts, "setups": setups,
    }
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    doc_id = now.strftime("%Y-%m-%d_%H%M")
    conf = [s["t"] for s in setups if s["status"] == "confirmed"]
    print(f"OK {doc_id} {doc['mode']} · {len(setups)} setups · {counts} · confirmed: {', '.join(conf) or 'none'} · {Path(a.out).stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
