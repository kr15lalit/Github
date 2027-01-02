"""Options part of the private Kestrel live page (Indian market only). Imported by claude_live.py.

Data: NSE's free option chain (premiums, bid/ask, open interest, implied volatility), NSE's F&O lot-size
list, India VIX and index history from Yahoo Finance.

What it builds each run:
  * Index overview  – Nifty (weekly), Bank Nifty, Fin Nifty, Midcap Nifty (monthly): trend, IV level,
                      expected move, put-call ratio, open-interest support / resistance, max pain.
  * Strategies      – one recommended defined-risk strategy per index and for a shortlist of F&O stocks
                      (monthly), picked from market view × IV level, plus the alternative:
                          neutral : iron condor (IV high/normal)  · long call butterfly (IV low)
                          bullish : bull put spread (IV high)     · bull call spread (otherwise)
                          bearish : bear call spread (IV high)    · bear put spread (otherwise)
                      Real premiums (bid/ask mid), max profit / loss per lot, breakevens, probability of
                      profit, exit rules and an adjustment plan. Selling is always hedged.
  * Intraday ideas  – learning only (not for trading): ATM option buys on index / stock breakouts and a
                      hedged index sell when Nifty is range-bound; scored by the last update of the day.
  * My option trades – live P&L, Greeks, and exit / adjustment alerts for multi-leg positions you save.
  * Journal scoring – recommended strategies and intraday ideas are tracked hourly with the same exit rules.

Hourly updates only: premiums can move a lot within an hour, so treat levels as a guide and use your
broker's live prices.
"""
from __future__ import annotations

import csv
import io
import math
import time
from datetime import datetime, time as dtime

import pandas as pd
import requests

IST = "Asia/Kolkata"
NSE = "https://www.nseindia.com"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9", "Referer": NSE + "/option-chain"}
LOTS_CSV = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
INDICES = {   # symbol: (display name, Yahoo symbol for daily history, weekly expiries?)
    "NIFTY": ("Nifty 50", "^NSEI", True),
    "BANKNIFTY": ("Bank Nifty", "^NSEBANK", False),
    "FINNIFTY": ("Fin Nifty", "NIFTY_FIN_SERVICE.NS", False),
    "MIDCPNIFTY": ("Midcap Nifty", "NIFTY_MID_SELECT.NS", False),
}
RATE = 0.065
TICK = 0.05                 # NSE option price step
MIN_PREMIUM = 2.0           # ₹ per share: skip strategies whose net credit or debit is smaller
MAX_SLIP_SHARE = 0.20       # skip when one tick per leg, in and out, costs more than this share of the max profit
IV_MIN_DAYS = 60            # days of saved IV before a stock's own IV percentile replaces the IV/HV ratio
LATE_BUY = dtime(12, 30)
ADJ_KINDS = {"ic"}          # neutral strategies also recorded with mechanical adjustments (mode "opta")
ADJ_DELTA = 0.35            # a short leg past this delta is "tested"
ADJ_TARGET_DELTA = 0.25     # the safe side is rolled in to about this delta
TRAIL_KINDS = {"bcs", "bput", "buyce", "buype"}   # debit spreads and option buys also get a trailed copy (mode "optt")
TRAIL_ARM = 0.30            # trailing starts once P&L reaches 30% of the max profit
TRAIL_KEEP = 0.50           # then exit if P&L falls to half of its best
ADJ_MIN_DTE = 2.5           # with fewer days left, exit instead of adjusting    # no new intraday option buys after this
MAX_STOCKS = 18
STRAT_NAME = {"ic": "Iron condor", "fly": "Long call butterfly", "bps": "Bull put spread", "bcs": "Bull call spread",
              "bcall": "Bear call spread", "bput": "Bear put spread", "buyce": "Buy call", "buype": "Buy put", "icx": "Intraday iron condor"}
CREDIT = {"ic", "bps", "bcall", "icx"}


# ------------------------------------------------------------------------------- maths
def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_delta(spot, strike, t, iv, typ):
    if t <= 0 or iv <= 0 or spot <= 0:
        return (1.0 if spot > strike else 0.0) if typ == "CE" else (-1.0 if spot < strike else 0.0)
    d1 = (math.log(spot / strike) + (RATE + iv * iv / 2) * t) / (iv * math.sqrt(t))
    return ncdf(d1) if typ == "CE" else ncdf(d1) - 1


def bs_price(spot, strike, t, iv, typ):
    if t <= 0 or iv <= 0 or spot <= 0:
        return intrinsic(typ, strike, spot)
    v = iv * math.sqrt(t)
    d1 = (math.log(spot / strike) + (RATE + iv * iv / 2) * t) / v
    d2 = d1 - v
    df = math.exp(-RATE * t)
    if typ == "CE":
        return spot * ncdf(d1) - strike * df * ncdf(d2)
    return strike * df * ncdf(-d2) - spot * ncdf(-d1)


def implied_vol(price, spot, strike, t, typ):
    """IV that reproduces the leg's entry price (bisection). None when the price is at or below intrinsic."""
    if price is None or price <= intrinsic(typ, strike, spot) + 0.01 or t <= 0:
        return None
    lo, hi = 0.01, 3.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(spot, strike, t, mid, typ) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def intrinsic(typ, strike, s):
    return max(0.0, s - strike) if typ == "CE" else max(0.0, strike - s)


def payoff(legs, s):
    """Expiry P&L per share (lot multiplier applied by the caller). legs: side, type, strike, price, n."""
    v = 0.0
    for l in legs:
        x = intrinsic(l["type"], l["strike"], s) - l["price"]
        v += x * l.get("n", 1) * (1 if l["side"] == "buy" else -1)
    return v


def payoff_stats(legs, spot, iv, t, off=0.0):
    """off: P&L per share already booked on legs closed earlier (after an adjustment)."""
    ks = sorted({l["strike"] for l in legs})
    lo, hi = min(ks + [spot]) * 0.5, max(ks + [spot]) * 1.5
    grid = sorted(set([lo, hi] + ks + [k + d for k in ks for d in (-1e-6, 1e-6)]))
    # dense grid for breakevens and probability
    pts = []
    for i in range(len(grid) - 1):
        a, b = grid[i], grid[i + 1]
        for j in range(20):
            pts.append(a + (b - a) * j / 20)
    pts.append(grid[-1])
    vals = [payoff(legs, p) + off for p in pts]
    bes = []
    for i in range(1, len(pts)):
        if (vals[i - 1] < 0 <= vals[i]) or (vals[i - 1] >= 0 > vals[i]):
            a, b, va, vb = pts[i - 1], pts[i], vals[i - 1], vals[i]
            bes.append(round(a + (b - a) * (-va) / (vb - va) if vb != va else a, 2))
    pop = None
    if iv > 0 and t > 0:
        sd = iv * math.sqrt(t)
        mu = math.log(spot) + (RATE - iv * iv / 2) * t
        cdf = lambda x: ncdf((math.log(x) - mu) / sd) if x > 0 else 0.0
        pop = 0.0
        for i in range(1, len(pts)):
            if (vals[i - 1] + vals[i]) / 2 > 0:
                pop += cdf(pts[i]) - cdf(pts[i - 1])
        pop = round(pop * 100)
    return {"maxProfit": max(vals), "maxLoss": -min(vals), "breakevens": bes, "pop": pop}


# ------------------------------------------------------------------------------ NSE data
class NSEClient:
    def __init__(self):
        self.s = requests.Session()
        self.ok = False
        self.calls = 0
        try:
            self.s.get(NSE + "/option-chain", headers=UA, timeout=20)
            self.ok = True
        except Exception:
            pass

    def _get(self, path):
        for attempt in range(2):
            try:
                time.sleep(0.25)
                self.calls += 1
                r = self.s.get(NSE + path, headers=UA, timeout=20)
                if r.status_code == 200 and len(r.content) > 2:
                    return r.json()
                if r.status_code in (401, 403):
                    self.s.get(NSE + "/option-chain", headers=UA, timeout=20)
            except Exception:
                pass
        return None

    def expiries(self, symbol):
        d = self._get(f"/api/option-chain-contract-info?symbol={symbol}")
        return (d or {}).get("expiryDates") or []

    def chain(self, symbol, expiry, is_index):
        d = self._get(f"/api/option-chain-v3?type={'Indices' if is_index else 'Equity'}&symbol={symbol}&expiry={expiry}")
        if not d or not d.get("records"):
            return None
        return parse_chain(d, symbol, expiry)


def lot_sizes():
    try:
        r = requests.get(LOTS_CSV, headers={"User-Agent": UA["User-Agent"]}, timeout=20)
        out = {}
        for row in csv.reader(io.StringIO(r.text)):
            if len(row) > 2 and row[2].strip().isdigit():
                out[row[1].strip()] = int(row[2].strip())
        return out
    except Exception:
        return {}


def exp_dt(expiry):
    return pd.Timestamp(datetime.strptime(expiry, "%d-%b-%Y").replace(hour=15, minute=30), tz=IST)


def parse_chain(d, symbol, expiry):
    rec = d["records"]
    spot = float(rec.get("underlyingValue") or 0)
    rows = {}
    for x in rec.get("data") or []:
        for typ in ("CE", "PE"):
            o = x.get(typ) or {}
            k = float(o.get("strikePrice") or 0)
            if not k:
                continue
            bid, ask, ltp = float(o.get("buyPrice1") or 0), float(o.get("sellPrice1") or 0), float(o.get("lastPrice") or 0)
            mid = (bid + ask) / 2 if bid > 0 and ask >= bid else (ltp if ltp > 0 else None)
            rows.setdefault(k, {})[typ] = {"bid": bid, "ask": ask, "ltp": ltp, "mid": mid, "iv": float(o.get("impliedVolatility") or 0) / 100,
                                          "oi": float(o.get("openInterest") or 0), "doi": float(o.get("changeinOpenInterest") or 0),
                                          "vol": float(o.get("totalTradedVolume") or 0)}
    strikes = sorted(rows)
    if not strikes or spot <= 0:
        return None
    diffs = [b - a for a, b in zip(strikes, strikes[1:]) if b > a]
    near = sorted(strikes, key=lambda k: abs(k - spot))[:8]
    step = min((abs(a - b) for a in near for b in near if a != b), default=min(diffs or [1]))
    return {"symbol": symbol, "expiry": expiry, "spot": spot, "rows": rows, "strikes": strikes, "step": step,
            "time": rec.get("timestamp"), "expiries": rec.get("expiryDates") or []}


def quote(ch, k, typ):
    return (ch["rows"].get(k) or {}).get(typ)


# --------------------------------------------------------------------------- analytics
def years_to(expiry, now):
    return max((exp_dt(expiry) - now).total_seconds() / (365 * 86400), 1 / (365 * 24))


def atm_strike(ch):
    return min(ch["strikes"], key=lambda k: abs(k - ch["spot"]))


def atm_iv(ch):
    k = atm_strike(ch)
    ivs = [q["iv"] for typ in ("CE", "PE") for q in [quote(ch, k, typ)] if q and q["iv"] > 0]
    if ivs:
        return sum(ivs) / len(ivs)
    ivs = sorted(q["iv"] for r in ch["rows"].values() for q in r.values() if q["iv"] > 0)
    return ivs[len(ivs) // 2] if ivs else 0.2


def leg_iv(ch, k, typ, fallback):
    q = quote(ch, k, typ)
    return q["iv"] if q and q["iv"] > 0 else fallback


def overview(ch, now):
    k = atm_strike(ch)
    ce, pe = quote(ch, k, "CE") or {}, quote(ch, k, "PE") or {}
    straddle = (ce.get("mid") or 0) + (pe.get("mid") or 0)
    ivv = atm_iv(ch)
    t = years_to(ch["expiry"], now)
    em = straddle * 0.85 if straddle else ch["spot"] * ivv * math.sqrt(t)
    call_oi = {k2: (r.get("CE") or {}).get("oi", 0) for k2, r in ch["rows"].items()}
    put_oi = {k2: (r.get("PE") or {}).get("oi", 0) for k2, r in ch["rows"].items()}
    above = {k2: v for k2, v in call_oi.items() if k2 >= ch["spot"]}
    below = {k2: v for k2, v in put_oi.items() if k2 <= ch["spot"]}
    tot_c, tot_p = sum(call_oi.values()), sum(put_oi.values())
    pain = None
    if tot_c + tot_p > 0:
        pain = min(ch["strikes"], key=lambda s: sum(v * max(0, s - k2) for k2, v in call_oi.items()) + sum(v * max(0, k2 - s) for k2, v in put_oi.items()))
    return {"spot": round(ch["spot"], 2), "expiry": ch["expiry"], "dte": round((exp_dt(ch["expiry"]) - now).total_seconds() / 86400, 1),
            "atm": k, "atmIV": round(ivv * 100, 1), "straddle": round(straddle, 2), "em": round(em, 2),
            "emPct": round(em / ch["spot"] * 100, 2), "pcr": round(tot_p / tot_c, 2) if tot_c else None,
            "resistance": max(above, key=above.get) if above else None, "support": max(below, key=below.get) if below else None,
            "maxPain": pain, "step": ch["step"], "asOf": ch.get("time")}


def hv20(closes):
    c = [x for x in closes if x][-21:]
    if len(c) < 15:
        return None
    r = [math.log(b / a) for a, b in zip(c, c[1:])]
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252)


def ema(vals, p):
    k, e = 2 / (p + 1), vals[0]
    for v in vals:
        e = v * k + e * (1 - k)
    return e


def trend_view(closes):
    if len(closes) < 55:
        return "neutral", "Not enough history"
    c, e20, e50 = closes[-1], ema(closes, 20), ema(closes, 50)
    chg5 = (c / closes[-6] - 1) * 100
    if c > e20 > e50 and chg5 > 0:
        return "bullish", f"Above its 20 and 50-day averages and up {chg5:.1f}% in 5 days"
    if c < e20 < e50 and chg5 < 0:
        return "bearish", f"Below its 20 and 50-day averages and down {abs(chg5):.1f}% in 5 days"
    return "neutral", "No clear trend: price is mixed around its 20 and 50-day averages"


def iv_level(ivv, hv, vix_pct=None, iv_hist=None):
    """'rich' | 'normal' | 'cheap' plus a plain reason. iv_hist: this underlying's saved daily ATM IVs (%)."""
    if vix_pct is not None:
        lvl = "rich" if vix_pct >= 60 else "cheap" if vix_pct <= 30 else "normal"
        return lvl, f"India VIX is higher than {vix_pct:.0f}% of the past year"
    if iv_hist and len(iv_hist) >= IV_MIN_DAYS:
        pct = round(sum(1 for x in iv_hist if x <= ivv * 100) / len(iv_hist) * 100)
        lvl = "rich" if pct >= 60 else "cheap" if pct <= 30 else "normal"
        return lvl, f"Option IV {ivv * 100:.0f}% is higher than {pct}% of its last {len(iv_hist)} saved days"
    if hv:
        ratio = ivv / hv
        lvl = "rich" if ratio >= 1.15 else "cheap" if ratio <= 0.9 else "normal"
        return lvl, f"Option IV {ivv * 100:.0f}% vs actual 20-day volatility {hv * 100:.0f}% ({ratio:.2f}x)"
    return "normal", "No volatility history"


# --------------------------------------------------------------------------- strategies
def mk_leg(ch, side, typ, k, now, fallback_iv, n=1):
    q = quote(ch, k, typ)
    if not q or not q["mid"] or q["mid"] <= 0:
        return None
    t = years_to(ch["expiry"], now)
    ivv = leg_iv(ch, k, typ, fallback_iv)
    spread = (q["ask"] - q["bid"]) / q["mid"] if q["bid"] > 0 and q["ask"] > 0 else None
    return {"side": side, "type": typ, "strike": k, "price": round(q["mid"], 2), "n": n, "iv": round(ivv * 100, 1),
            "delta": round(bs_delta(ch["spot"], k, t, ivv, typ), 2), "oi": q["oi"], "thin": spread is None or spread > 0.3}


def snap(ch, x):
    """Nearest listed strike to x."""
    return min(ch["strikes"], key=lambda k: abs(k - x))


def by_delta(ch, typ, target, now, ivv, side_of_spot):
    t = years_to(ch["expiry"], now)
    best = None
    for k in ch["strikes"]:
        if (typ == "CE" and k <= ch["spot"]) or (typ == "PE" and k >= ch["spot"]):
            continue
        q = quote(ch, k, typ)
        if not q or not q["mid"]:
            continue
        d = abs(bs_delta(ch["spot"], k, t, leg_iv(ch, k, typ, ivv), typ))
        if d <= target and (best is None or d > best[1]):
            best = (k, d)
    return best[0] if best else None


def build(kind, ch, ov, now):
    ivv = ov["atmIV"] / 100
    step, spot, em = ch["step"], ch["spot"], ov["em"]
    w = max(step, round(em * 0.5 / step) * step)
    wide = max(step, round(em / step) * step)
    L = lambda side, typ, k, n=1: mk_leg(ch, side, typ, k, now, ivv, n) if k is not None else None
    if kind == "ic":
        sc, sp = by_delta(ch, "CE", 0.20, now, ivv, 1), by_delta(ch, "PE", 0.20, now, ivv, -1)
        legs = [L("sell", "CE", sc), L("buy", "CE", sc + w if sc else None), L("sell", "PE", sp), L("buy", "PE", sp - w if sp else None)]
    elif kind == "bps":
        sp = by_delta(ch, "PE", 0.30, now, ivv, -1)
        legs = [L("sell", "PE", sp), L("buy", "PE", sp - w if sp else None)]
    elif kind == "bcall":
        sc = by_delta(ch, "CE", 0.30, now, ivv, 1)
        legs = [L("sell", "CE", sc), L("buy", "CE", sc + w if sc else None)]
    elif kind == "bcs":
        a = ov["atm"]
        legs = [L("buy", "CE", a), L("sell", "CE", snap(ch, a + wide))]
    elif kind == "bput":
        a = ov["atm"]
        legs = [L("buy", "PE", a), L("sell", "PE", snap(ch, a - wide))]
    elif kind == "fly":
        a = ov["atm"]
        legs = [L("buy", "CE", snap(ch, a - wide)), L("sell", "CE", a, 2), L("buy", "CE", snap(ch, a + wide))]
    else:
        return None
    if any(l is None for l in legs) or len({(l["type"], l["strike"]) for l in legs}) < len(legs):
        return None
    return finish_strategy(kind, legs, ch, ov, now)


def finish_strategy(kind, legs, ch, ov, now, lot=None):
    t = years_to(ch["expiry"], now)
    st = payoff_stats(legs, ch["spot"], ov["atmIV"] / 100, t)
    net = sum(l["price"] * l.get("n", 1) * (1 if l["side"] == "sell" else -1) for l in legs)  # + credit / - debit
    if st["maxLoss"] <= 0 or st["maxProfit"] <= 0:
        return None
    credit = kind in CREDIT
    if abs(net) < MIN_PREMIUM:
        return None                                   # premium too small to trade: a tick or two is the whole edge
    if TICK * 2 * sum(l.get("n", 1) for l in legs) > MAX_SLIP_SHARE * st["maxProfit"]:
        return None                                   # a tick of slippage per leg, in and out, would eat 20%+ of the profit
    if credit and net < 0.15 * st["maxLoss"]:
        return None                                   # too little premium for the risk
    if not credit and -net > 0.65 * (st["maxProfit"] - net) and kind != "fly":
        return None
    return {"kind": kind, "name": STRAT_NAME[kind], "expiry": ch["expiry"], "legs": legs,
            "net": round(net, 2), "credit": credit, "maxProfit": round(st["maxProfit"], 2), "maxLoss": round(st["maxLoss"], 2),
            "breakevens": st["breakevens"], "pop": st["pop"], "rr": round(st["maxProfit"] / st["maxLoss"], 2),
            "delta": round(sum(l["delta"] * l.get("n", 1) * (1 if l["side"] == "buy" else -1) for l in legs), 2),
            "thin": any(l["thin"] for l in legs), "exit": exit_rule(kind), "adjust": adjust_plan(kind)}


def exit_rule(kind):
    if kind in CREDIT:
        return "Book at 50% of the max profit. Exit if the loss reaches 1.5× the credit. Close the day before expiry."
    if kind == "fly":
        return "Book at 50% of the max profit (it rarely pays in full). Exit if the debit halves. Close the day before expiry."
    return "Book at 60% of the max profit. Exit if the debit halves. Close the day before expiry."


def adjust_plan(kind):
    return {
        "ic": "If the price closes near a short strike, or a short leg's delta passes 0.35: roll the untested side closer (to about delta 0.25) for extra credit. If tested again, move the untested short to the same strike as the tested one (iron fly) or exit. Never leave a short leg unhedged.",
        "bps": "If the price closes below the short put: roll down and out to the next expiry for a net credit, or exit at the stop. Don't add to a losing spread.",
        "bcall": "If the price closes above the short call: roll up and out to the next expiry for a net credit, or exit at the stop.",
        "bcs": "No adjustment: it's a defined-risk buy. If it moves fast in your favour, book half and let the rest run to the short strike.",
        "bput": "No adjustment: it's a defined-risk buy. If it moves fast in your favour, book half and let the rest run to the short strike.",
        "fly": "If the price leaves the breakeven zone with 3+ days left, close it and re-centre a new butterfly at the current price, or exit. It works best in the last week before expiry.",
    }.get(kind, "")


CHOICE = {("neutral", "rich"): ("ic", "fly"), ("neutral", "normal"): ("ic", "fly"), ("neutral", "cheap"): ("fly", "ic"),
          ("bullish", "rich"): ("bps", "bcs"), ("bullish", "normal"): ("bcs", "bps"), ("bullish", "cheap"): ("bcs", "bps"),
          ("bearish", "rich"): ("bcall", "bput"), ("bearish", "normal"): ("bput", "bcall"), ("bearish", "cheap"): ("bput", "bcall")}


def strategies_for(ch, ov, view, ivl, now, lot):
    first, alt = CHOICE[(view, ivl)]
    out = []
    for k in (first, alt):
        s = build(k, ch, ov, now)
        if s:
            s["lot"] = lot
            for f in ("maxProfit", "maxLoss"):
                s[f + "Lot"] = round(s[f] * lot, 0) if lot else None
            s["role"] = "recommended" if k == first else "alternative"
            out.append(s)
    return out


# ------------------------------------------------------------------------------ position value
def legs_value(ch, legs):
    """Current net value per share to CLOSE the position (+ means you receive). None if a leg has no price."""
    v = 0.0
    for l in legs:
        q = quote(ch, float(l["strike"]), l["type"])
        if not q or not q["mid"]:
            return None
        v += q["mid"] * l.get("n", 1) * (1 if l["side"] == "buy" else -1)
    return v


def pnl_per_share(legs, close_value):
    opened = sum(float(l["price"]) * l.get("n", 1) * (1 if l["side"] == "sell" else -1) for l in legs)
    return opened + close_value


def _key(l):
    return (l["side"], l["type"], round(float(l["strike"]), 2))


def follow_plan(legs, target, ch, now, why):
    """Close the legs not in `target`, open those missing, all at this run's mid prices.
    Returns the exact change and the new leg list, or None if nothing changes or a price is missing."""
    have = {_key(l): l for l in legs}
    want = {_key(l): l for l in target}
    close = [l for k, l in have.items() if k not in want]
    opn = [l for k, l in want.items() if k not in have]
    if not close and not opn:
        return None
    out_c, out_o, booked, cash = [], [], 0.0, 0.0
    for l in close:
        q = quote(ch, float(l["strike"]), l["type"])
        if not q or not q["mid"]:
            return None
        sg = 1 if l["side"] == "sell" else -1
        booked += (float(l["price"]) - q["mid"]) * l["n"] * sg
        cash += -q["mid"] * l["n"] * sg
        out_c.append({"side": l["side"], "type": l["type"], "strike": float(l["strike"]), "lots": l["n"], "price": l["price"], "exit": round(q["mid"], 2)})
    for l in opn:
        q = quote(ch, float(l["strike"]), l["type"])
        if not q or not q["mid"]:
            return None
        n = float(l.get("n") or l.get("lots") or 1)
        sg = 1 if l["side"] == "sell" else -1
        cash += q["mid"] * n * sg
        out_o.append({"side": l["side"], "type": l["type"], "strike": float(l["strike"]), "lots": n, "price": round(q["mid"], 2)})
    keep = [{"side": l["side"], "type": l["type"], "strike": float(l["strike"]), "lots": l["n"], "price": l["price"]}
            for k, l in have.items() if k in want]
    return {"why": why, "at": now.strftime("%Y-%m-%d %H:%M"), "close": out_c, "open": out_o,
            "legs": keep + out_o, "booked": round(booked, 2), "cash": round(cash, 2)}


def roll_plan(legs, u, nk, ch, now):
    """Roll the untested short `u` to strike nk and move its hedge (the bought leg beyond it) by the same distance."""
    far = (lambda k: k > u["strike"]) if u["type"] == "CE" else (lambda k: k < u["strike"])
    hedges = sorted([l for l in legs if l["side"] == "buy" and l["type"] == u["type"] and far(l["strike"])],
                    key=lambda l: abs(l["strike"] - u["strike"]))
    target = [l for l in legs if l is not u]
    target.append({**u, "strike": nk})
    if hedges:
        h = hedges[0]
        nh = h["strike"] + (nk - u["strike"])
        ks = [k for k in ch["rows"] if (quote(ch, k, u["type"]) or {}).get("mid")]
        if not ks:
            return None
        nh = min(ks, key=lambda k: abs(k - nh))
        target = [l for l in target if l is not h] + [{**h, "strike": nh}]
    return follow_plan(legs, target, ch, now, f"Roll the untested {u['type']} side from {u['strike']:g} to {nk:g}")


def manage_option_trade(p, chains, now, lots_map, twin_legs=None):
    """Alerts for one saved multi-leg position. p: {u, expiry, legs:[{side,type,strike,lots,price}], lotSize}."""
    res = {"id": p["id"], "u": p.get("u")}
    ch = chains.get((p.get("u"), p.get("expiry")))
    lot = float(p.get("lotSize") or lots_map.get(p.get("u")) or 0)
    try:
        legs = [{"side": l["side"], "type": l["type"], "strike": float(l["strike"]), "price": float(l["price"]),
                 "n": float(l.get("lots") or 1)} for l in p["legs"]]
    except Exception:
        return {**res, "error": "Each leg needs side, CE/PE, strike, lots and price"}
    if not legs:
        return {**res, "error": "No legs"}
    if ch is None:
        if exp_dt(p["expiry"]) < now:
            return {**res, "state": "expired", "action": "Expired: record your settlement and close this trade."}
        return {**res, "error": f"No option data for {p.get('u')} {p.get('expiry')} this hour"}
    cv = legs_value(ch, legs)
    ov = overview(ch, now)
    booked = float(p.get("booked") or 0)            # ₹/share already locked in on legs closed by an adjustment
    st = payoff_stats(legs, ch["spot"], ov["atmIV"] / 100, years_to(ch["expiry"], now), booked)
    opened = float(p["basis"]) if p.get("basis") is not None else sum(l["price"] * l["n"] * (1 if l["side"] == "sell" else -1) for l in legs)
    credit = opened > 0
    pnl = pnl_per_share(legs, cv) + booked if cv is not None else None
    t = years_to(ch["expiry"], now)
    greeks = []
    for l in legs:
        ivv = leg_iv(ch, l["strike"], l["type"], ov["atmIV"] / 100)
        greeks.append(bs_delta(ch["spot"], l["strike"], t, ivv, l["type"]))
    net_delta = sum(d * l["n"] * (1 if l["side"] == "buy" else -1) for d, l in zip(greeks, legs))
    dte = (exp_dt(ch["expiry"]) - now).total_seconds() / 86400
    alerts, state, adjust_to = [], "open", None
    mp, ml = st["maxProfit"], st["maxLoss"]
    if pnl is not None:
        if mp > 0 and pnl >= (0.5 if credit else 0.6) * mp:
            alerts.append(f"Book profit: {pnl / mp * 100:.0f}% of the max profit is in hand"); state = "target"
        elif credit and pnl <= -1.5 * opened:
            alerts.append("Exit: the loss has reached 1.5× the credit"); state = "stop"
        elif not credit and pnl <= 0.5 * opened:
            alerts.append("Exit: the debit has halved"); state = "stop"
    peak = None
    if not credit and pnl is not None and state == "open":
        peak = max(float(p.get("_peak") or 0), pnl)
        if mp > 0 and peak >= TRAIL_ARM * mp:
            floor = TRAIL_KEEP * peak
            if pnl <= floor:
                alerts.append(f"Trailing stop hit: P&L has fallen to half of its best (best ₹{peak * lot:,.0f}). Lock in what is left: exit."); state = "exit"
            else:
                alerts.append(f"Trailing stop: exit if P&L falls below ₹{floor * lot:,.0f} (half of the best so far, ₹{peak * lot:,.0f})")
    if dte <= 1.2 and state == "open":
        alerts.append("Close before expiry: less than a day left"); state = "exit"
    tested = [(l, d) for l, d in zip(legs, greeks) if l["side"] == "sell" and abs(d) >= 0.35]
    if tested and state == "open" and credit:              # a debit spread's short leg in the money is good news
        for l, d in tested:
            alerts.append(f"{l['type']} {l['strike']:g} short is being tested (delta {abs(d):.2f}).")
        untested = [l for l in legs if l["side"] == "sell" and l["type"] not in {x[0]['type'] for x in tested}]
        for u in untested:
            nk = by_delta(ch, u["type"], 0.25, now, ov["atmIV"] / 100, 0)
            q = quote(ch, nk, u["type"]) if nk else None
            if nk and q and q["mid"] and nk != u["strike"]:
                alerts.append(f"Adjust: roll the untested {u['type']} short from {u['strike']:g} to {nk:g} (about ₹{q['mid']:,.2f}), and move its hedge by the same amount.")
                if adjust_to is None:
                    adjust_to = roll_plan(legs, u, nk, ch, now)
        if not untested:
            alerts.append("No untested side to roll: exit, or roll the whole spread out to the next expiry for a credit.")
        state = "adjust"
    if twin_legs and state in ("open", "adjust"):          # the tool's adjusted copy rolled: offer to follow it
        adjust_to = follow_plan(legs, twin_legs, ch, now, "Follow the tool's adjusted copy") or adjust_to
    return {**res, "spot": round(ch["spot"], 2), "expiry": ch["expiry"], "dte": round(dte, 1), "lot": lot,
            **({"adjustTo": adjust_to} if adjust_to else {}), **({"booked": round(booked, 2)} if booked else {}),
            "pnl": round(pnl * lot, 0) if pnl is not None and lot else None, "pnlShare": round(pnl, 2) if pnl is not None else None,
            "maxProfit": round(mp * lot, 0) if lot else None, "maxLoss": round(ml * lot, 0) if lot else None,
            "breakevens": st["breakevens"], "delta": round(net_delta, 2), "state": state,
            **({"peak": round(peak, 2)} if peak is not None else {}),
            "alerts": alerts or ["Hold: inside the plan"],
            "legsNow": [{"type": l["type"], "strike": l["strike"], "side": l["side"],
                         "now": (quote(ch, l["strike"], l["type"]) or {}).get("mid")} for l in legs]}


# ---------------------------------------------------------------------------- the run
def pick_expiry(exps, now, min_days):
    for e in exps:
        try:
            if (exp_dt(e) - now).total_seconds() / 86400 >= min_days:
                return e
        except Exception:
            continue
    return exps[0] if exps else None


def stock_shortlist(rows, now):
    fo = [r for r in rows if r.get("fo") and r.get("series", "EQ") == "EQ" and r.get("rs") is not None]
    bull = sorted([r for r in fo if r["stage2"] >= 5 and r["rs"] >= 75 and r["emas"]["20"] and r["emas"]["50"] and r["from20"] <= 6],
                  key=lambda r: -r["rs"])[:7]
    bear = sorted([r for r in fo if r["rs"] <= 25 and not r["emas"]["50"] and not r["emas"]["200"] and r["from20"] < 0],
                  key=lambda r: r["rs"])[:5]
    neut = sorted([r for r in fo if 40 <= r["rs"] <= 70 and abs(r.get("chg22") or 0) <= 4 and abs(r["from20"]) <= 2 and r["emas"]["200"]],
                  key=lambda r: -r["turnover"])[:6]
    out = [(r, "bullish", "Strong uptrend: RS {}, stage-2 score {}".format(r["rs"], r["stage2"])) for r in bull]
    out += [(r, "bearish", f"Weak downtrend: RS {r['rs']}, below its 50 and 200-day averages") for r in bear]
    out += [(r, "neutral", f"Sideways: within 2% of its 20-day average, {(r.get('chg22') or 0):+.1f}% over a month") for r in neut]
    return out[:MAX_STOCKS]


def daily_closes(yahoo_syms):
    import yfinance as yf
    out = {}
    try:
        raw = yf.download(yahoo_syms, period="1y", interval="1d", group_by="ticker", auto_adjust=True, progress=False, threads=True)
        for s in yahoo_syms:
            try:
                df = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
                out[s] = [float(x) for x in df["Close"].dropna()]
            except Exception:
                pass
    except Exception:
        pass
    return out


def build_options(rows, bars, data15, now, intra_stock_picks, open_trades, open_recs, intraday_rules, iv_hist=None):
    """Returns (section for the snapshot, new journal recs, closed recs with outcome, progress for open recs).
    iv_hist: {underlying: [daily ATM IV %, ...]} saved by earlier runs."""
    iv_hist = iv_hist or {}
    nse = NSEClient()
    if not nse.ok:
        return {"error": "NSE option data could not be reached this hour."}, {}, {}, {}
    lots = lot_sizes()
    hist = daily_closes([v[1] for v in INDICES.values()] + ["^INDIAVIX"])
    vix = hist.get("^INDIAVIX") or []
    vix_pct = round(sum(1 for v in vix if v <= vix[-1]) / len(vix) * 100) if len(vix) > 100 else None
    chains, exp_cache = {}, {}

    def get_chain(sym, expiry, is_index):
        key = (sym, expiry)
        if key not in chains:
            chains[key] = nse.chain(sym, expiry, is_index)
        return chains[key]

    def expiries(sym, is_index):
        key = sym if is_index else "_stock"
        if key not in exp_cache:
            exp_cache[key] = nse.expiries(sym if is_index else (sym or "RELIANCE"))
        return exp_cache[key]

    # ---- indices
    index_out = []
    for sym, (name, ysym, weekly) in INDICES.items():
        exps = expiries(sym, True)
        e = pick_expiry(exps, now, 2 if weekly else 7)
        ch = get_chain(sym, e, True) if e else None
        if not ch:
            index_out.append({"u": sym, "name": name, "error": "No option data this hour"})
            continue
        ov = overview(ch, now)
        closes = hist.get(ysym) or []
        view, why = trend_view(closes) if closes else ("neutral", "No price history")
        hv = hv20(closes)
        ivl, ivwhy = iv_level(ov["atmIV"] / 100, hv, vix_pct if sym == "NIFTY" else None, iv_hist.get(sym))
        lot = lots.get(sym)
        item = {"u": sym, "name": name, "weekly": weekly, "lot": lot, "view": view, "viewWhy": why, "iv": ivl, "ivWhy": ivwhy,
                "overview": ov, "strategies": strategies_for(ch, ov, view, ivl, now, lot or 0), "expiries": exps[:4]}
        if sym == "NIFTY" and vix:
            item["vix"] = round(vix[-1], 2)
        index_out.append(item)

    # ---- stocks (monthly)
    stock_out = []
    exps = expiries(None, False)
    e_stock = pick_expiry(exps, now, 7)
    for r, view, why in stock_shortlist(rows, now):
        t = r["ticker"]
        ne = r.get("nextEarn")
        if ne and e_stock and pd.Timestamp(ne) <= exp_dt(e_stock).tz_localize(None) and pd.Timestamp(ne).date() >= now.date():
            continue                                    # results before expiry: skip option strategies
        ch = get_chain(t, e_stock, False) if e_stock else None
        if not ch:
            continue
        ov = overview(ch, now)
        b = bars(t) if callable(bars) else bars.get(t)
        hv = hv20(b["c"]) if b else None
        ivl, ivwhy = iv_level(ov["atmIV"] / 100, hv, None, iv_hist.get(t))
        lot = lots.get(t)
        strats = strategies_for(ch, ov, view, ivl, now, lot or 0)
        if strats:
            stock_out.append({"u": t, "name": r["name"], "sector": r["sector"], "lot": lot, "view": view, "viewWhy": why,
                              "iv": ivl, "ivWhy": ivwhy, "overview": ov, "strategies": strats})

    # ---- intraday learning ideas
    ideas = intraday_ideas(index_out, intra_stock_picks, data15, now, get_chain, expiries, lots) if intraday_rules else \
        {"note": "Intraday option ideas appear during market hours, until 1:30 PM.", "buy": [], "sell": []}

    # ---- user trades: fetch any chains not loaded yet
    for p in open_trades:
        u, e = p.get("u"), p.get("expiry")
        if u and e:
            get_chain(u, e, u in INDICES)
    def twin_of(p):                      # the tool's adjusted copy of the same iron condor, if it has rolled since you opened
        if "iron condor" not in str(p.get("strategy") or "").lower():
            return None
        since = str(p.get("adjustedAt") or p.get("entryAt") or "").replace("T", " ")
        for r in open_recs.values():
            if r.get("mode") == "opta" and r.get("t") == p.get("u") and r.get("expiry") == p.get("expiry") \
                    and any(str(a.get("at") or "") >= since for a in r.get("adj") or []):
                ever = {_key(l) for l in r.get("legsAll") or r.get("legs") or []}
                mine = {_key({**l, "strike": float(l["strike"])}) for l in p.get("legs") or [] if l.get("strike") not in (None, "")}
                if mine and mine <= ever:        # only when you hold the same strikes the tool's copy started with
                    return r.get("legs")
        return None
    trades = {p["id"]: manage_option_trade(p, chains, now, lots, twin_of(p)) for p in open_trades}

    # ---- journal: new recs + scoring of open ones
    new = {}
    for it in index_out + stock_out:
        for s in it.get("strategies") or []:
            if s["role"] != "recommended" or s["thin"]:
                continue
            rid = f"{now:%Y-%m-%d}_opt_{it['u']}_{s['expiry']}_{s['kind']}"
            new[rid] = {"id": rid, "date": str(now.date()), "time": now.strftime("%H:%M"), "at": now.isoformat(timespec="minutes"),
                        "mode": "opt", "kind": s["kind"], "t": it["u"], "name": it["name"], "strategy": s["name"],
                        "expiry": s["expiry"], "legs": [{k: l[k] for k in ("side", "type", "strike", "price", "n")} for l in s["legs"]],
                        "spot": it["overview"]["spot"], "view": it["view"], "ivl": it["iv"], "atmIV": it["overview"]["atmIV"],
                        "maxProfit": s["maxProfit"], "maxLoss": s["maxLoss"], "pop": s["pop"], "lot": it.get("lot"),
                        "score": s["pop"] or 0, "of": 100, "checks": [], "failed": [], "rules": 2}
            if s["kind"] in ADJ_KINDS:
                base = new[rid]
                credit0 = round(sum(float(l["price"]) * l.get("n", 1) * (1 if l["side"] == "sell" else -1) for l in base["legs"]), 2)
                aid = rid.replace("_opt_", "_opta_", 1)
                new[aid] = {**base, "id": aid, "mode": "opta", "credit0": credit0, "credit": credit0, "realized": 0.0, "adjN": 0, "adj": [],
                            "legsAt": base["at"], "legsSpot": base["spot"], "legsAll": [dict(l) for l in base["legs"]]}
            if s["kind"] in TRAIL_KINDS:
                tid = rid.replace("_opt_", "_optt_", 1)
                new[tid] = {**new[rid], "id": tid, "mode": "optt", "base": "opt", "peak": 0.0}
    for lst, label in ((ideas.get("buy") or [], "buy"), (ideas.get("sell") or [], "sell")):
        for idea in lst:
            rid = f"{now:%Y-%m-%d}_optx_{idea['u']}_{idea['kind']}"
            new[rid] = {"id": rid, "date": str(now.date()), "time": now.strftime("%H:%M"), "at": now.isoformat(timespec="minutes"),
                        "mode": "optx", "kind": idea["kind"], "t": idea["u"], "name": idea.get("name", idea["u"]), "strategy": STRAT_NAME.get(idea["kind"], idea["name"]),   # the strategy, not the underlying's name
                        "expiry": idea["expiry"], "legs": [{k: l[k] for k in ("side", "type", "strike", "price", "n")} for l in idea["legs"]],
                        "spot": idea["spot"], "uStop": idea.get("uStop"), "maxLoss": idea["risk"], "maxProfit": idea.get("reward"),
                        "lot": idea.get("lot"), "score": 0, "of": 0, "checks": [], "failed": [], "learning": True, "rules": 2}
            if idea["kind"] in TRAIL_KINDS:
                tid = rid.replace("_optx_", "_optxt_", 1)
                new[tid] = {**new[rid], "id": tid, "mode": "optt", "base": "optx", "peak": 0.0}
    live_keys = {(r.get("mode"), r.get("t"), r.get("expiry"), r.get("kind")) for r in open_recs.values() if r.get("mode") in ("opt", "optx", "opta", "optt")}
    new = {k: v for k, v in new.items() if k not in open_recs and (v["mode"], v["t"], v["expiry"], v["kind"]) not in live_keys}

    closed, progress = {}, {}
    for rid, rec in open_recs.items():
        if rec.get("mode") not in ("opt", "optx", "opta", "optt"):
            continue
        ch = get_chain(rec["t"], rec["expiry"], rec["t"] in INDICES)
        out = (score_adjusted_rec if rec["mode"] == "opta" else score_trailed_rec if rec["mode"] == "optt" else score_option_rec)(rec, ch, data15, now)
        if out is None:
            continue
        if out.get("closed"):
            closed[rid] = out
        else:
            progress[rid] = out

    section = {"asOf": now.strftime("%H:%M"), "vix": round(vix[-1], 2) if vix else None, "vixPct": vix_pct,
               "indices": index_out, "stocks": stock_out, "stockExpiry": e_stock, "ideas": ideas,
               "trades": trades, "lots": {k: v for k, v in lots.items() if k in INDICES or k in {s["u"] for s in stock_out}},
               "nseCalls": nse.calls}
    return section, new, closed, progress


def intraday_ideas(index_out, stock_picks, data15, now, get_chain, expiries, lots):
    from intraday import completed_15m
    ideas = {"buy": [], "sell": [], "note": ""}
    if now.time() >= LATE_BUY:
        ideas["note"] = "No new intraday option buys after 12:30 PM. Earlier ideas are scored at the 3:20 PM update."
    if now.time() >= dtime(13, 30):
        ideas["note"] = "No new intraday option ideas after 1:30 PM. Earlier ideas are scored at the 3:20 PM update."
        return ideas
    nifty_ok = False                                    # stock call buys need the Nifty breaking out with them
    for sym, ysym in (("NIFTY", "^NSEI"), ("BANKNIFTY", "^NSEBANK")):
        df = data15.get(ysym)
        if df is None:
            continue
        day = completed_15m(df[df.index.date == now.date()], now)
        prev = df[df.index.date < now.date()]
        if len(day) < 3 or prev.empty:
            continue
        orb = day[day.index.time < dtime(9, 45)]
        orh, orl, last = float(orb["High"].max()), float(orb["Low"].min()), float(day["Close"].iloc[-1])
        chg = (last / float(prev["Close"].iloc[-1]) - 1) * 100
        e = pick_expiry(expiries(sym, True), now, 0)
        ch = get_chain(sym, e, True) if e else None
        if not ch:
            continue
        ov = overview(ch, now)
        name = INDICES[sym][0]
        if sym == "NIFTY":
            nifty_ok = last > orh and chg >= 0.3
        late = now.time() >= LATE_BUY
        if last > orh and chg > 0.3 and not late:
            ideas["buy"].append(option_buy(ch, ov, now, "CE", orl, name, sym, lots.get(sym), f"{name} broke above its opening range ({orh:,.0f}), up {chg:.1f}%"))
        elif last < orl and chg < -0.3 and not late:
            ideas["buy"].append(option_buy(ch, ov, now, "PE", orh, name, sym, lots.get(sym), f"{name} broke below its opening range ({orl:,.0f}), down {abs(chg):.1f}%"))
        elif sym == "NIFTY" and orl <= last <= orh and abs(chg) < 0.4:
            day_em = ch["spot"] * ov["atmIV"] / 100 * math.sqrt(1 / 365)
            sc, sp = snap(ch, ch["spot"] + day_em), snap(ch, ch["spot"] - day_em)
            w = ch["step"] * 2
            legs = [mk_leg(ch, "sell", "CE", sc, now, ov["atmIV"] / 100), mk_leg(ch, "buy", "CE", sc + w, now, ov["atmIV"] / 100),
                    mk_leg(ch, "sell", "PE", sp, now, ov["atmIV"] / 100), mk_leg(ch, "buy", "PE", sp - w, now, ov["atmIV"] / 100)]
            if all(legs):
                s = finish_strategy("icx", legs, ch, ov, now)
                if s:
                    lot = lots.get(sym) or 0
                    ideas["sell"].append({**s, "u": sym, "name": name, "spot": round(ch["spot"], 2), "lot": lot,
                                          "risk": s["maxLoss"], "reward": s["maxProfit"],
                                          "why": f"{name} is inside its opening range ({orl:,.0f}–{orh:,.0f}) and flat ({chg:+.1f}%)",
                                          "exit": "Exit by 3:15 PM, or when the Nifty closes a 15-minute bar outside the opening range.",
                                          "maxProfitLot": round(s["maxProfit"] * lot), "maxLossLot": round(s["maxLoss"] * lot)})
    for c in (stock_picks[:5] if nifty_ok and now.time() < LATE_BUY else []):
        t = c["t"]
        exps = expiries(None, False)
        e = pick_expiry(exps, now, 3)
        ch = get_chain(t, e, False) if e else None
        if not ch:
            continue
        ov = overview(ch, now)
        idea = option_buy(ch, ov, now, "CE", c["stop"], c["name"], t, lots.get(t), f"Stock intraday pick: {c['note']}")
        if idea:
            ideas["buy"].append(idea)
    ideas["buy"] = [x for x in ideas["buy"] if x]
    return ideas


def option_buy(ch, ov, now, typ, u_stop, name, sym, lot, why):
    k = ov["atm"]
    leg = mk_leg(ch, "buy", typ, k, now, ov["atmIV"] / 100)
    if not leg or u_stop is None:
        return None
    dist = abs(ch["spot"] - u_stop)
    stop_p = max(leg["price"] - abs(leg["delta"]) * dist, leg["price"] * 0.5)
    risk = leg["price"] - stop_p
    if risk <= 0:
        return None
    lot = lot or 0
    return {"kind": "buy" + typ.lower(), "name": STRAT_NAME["buy" + typ.lower()], "u": sym, "label": name, "expiry": ch["expiry"],
            "legs": [leg], "spot": round(ch["spot"], 2), "uStop": round(u_stop, 2), "entry": leg["price"],
            "stop": round(stop_p, 2), "t1": round(leg["price"] + risk, 2), "t2": round(leg["price"] + 2 * risk, 2),
            "risk": round(risk, 2), "reward": round(2 * risk, 2), "lot": lot, "riskLot": round(risk * lot), "why": why,
            "exit": f"Exit if the {('index' if sym in INDICES else 'stock')} trades {'below' if typ == 'CE' else 'above'} {u_stop:,.2f}, at target 2, or by 3:15 PM."}


def _ysym(u):
    return INDICES[u][1] if u in INDICES else u + ".NS"


def path_marks(rec, data15, now):
    """Completed 15-minute candles of the underlying since the signal, each as (end, high, low, [P&L per share at the
    candle's high, low, close and any short strike inside it]). None when there is no price data."""
    df = data15.get(_ysym(rec["t"]))
    if df is None or not len(df):
        return None
    try:
        at = pd.Timestamp(rec["at"])
        at = at.tz_convert(IST) if at.tzinfo else at.tz_localize(IST)
        spot0 = float(rec["spot"])
    except Exception:
        return None
    legs = rec["legs"]
    t0 = years_to(rec["expiry"], at.to_pydatetime())
    ivs = []
    for l in legs:
        iv = implied_vol(float(l["price"]), spot0, float(l["strike"]), t0, l["type"])
        ivs.append(iv if iv else (rec.get("atmIV") or 15) / 100)
    opened = _signed_open(legs)
    exp_at = exp_dt(rec["expiry"])
    shorts = [float(l["strike"]) for l in legs if l["side"] == "sell"]
    out = []
    for ts, row in df.iterrows():
        end = ts + pd.Timedelta(minutes=15)
        if end <= at or end > now:
            continue
        if end > exp_at:
            break
        h, lo_, c = float(row["High"]), float(row["Low"]), float(row["Close"])
        t = years_to(rec["expiry"], end.to_pydatetime())
        pts = [h, lo_, c] + [k for k in shorts if lo_ <= k <= h]
        pnls = [opened + sum(bs_price(x, float(l["strike"]), t, iv, l["type"]) * l.get("n", 1) * (1 if l["side"] == "buy" else -1)
                             for l, iv in zip(legs, ivs)) for x in pts]
        out.append((end, h, lo_, pnls))
    return out


def path_exit(rec, data15, now, target_pnl, stop_pnl, u_stop=None):
    """Walk the underlying's completed 15-minute candles since the signal and estimate the position's P&L per share
    at each candle's high, low and close (and at short strikes inside the candle's range), pricing every leg with
    Black-Scholes at the IV implied by its own entry price. The first candle that reaches the target or the stop
    decides (both in one candle: the stop, the worse case). Returns (result, pnl, time) or None."""
    df = data15.get(_ysym(rec["t"]))
    if df is None or not len(df):
        return None
    try:
        at = pd.Timestamp(rec["at"])
        at = at.tz_convert(IST) if at.tzinfo else at.tz_localize(IST)
        spot0 = float(rec["spot"])
    except Exception:
        return None
    legs = rec["legs"]
    t0 = years_to(rec["expiry"], at.to_pydatetime())
    ivs = []
    for l in legs:
        iv = implied_vol(float(l["price"]), spot0, float(l["strike"]), t0, l["type"])
        ivs.append(iv if iv else (rec.get("atmIV") or 15) / 100)
    opened = sum(float(l["price"]) * l.get("n", 1) * (1 if l["side"] == "sell" else -1) for l in legs)
    exp_at = exp_dt(rec["expiry"])
    shorts = [float(l["strike"]) for l in legs if l["side"] == "sell"]
    for ts, row in df.iterrows():
        end = ts + pd.Timedelta(minutes=15)
        if end <= at or end > now:
            continue
        if end > exp_at:
            break
        h, lo_, c = float(row["High"]), float(row["Low"]), float(row["Close"])
        if u_stop is not None and ((rec["kind"] == "buyce" and lo_ <= u_stop) or (rec["kind"] == "buype" and h >= u_stop)):
            return ("stop", None, end)
        t = years_to(rec["expiry"], end.to_pydatetime())
        pts = {h, lo_, c} | {k for k in shorts if lo_ <= k <= h}
        pnls = [opened + sum(bs_price(x, float(l["strike"]), t, iv, l["type"]) * l.get("n", 1) * (1 if l["side"] == "buy" else -1)
                             for l, iv in zip(legs, ivs)) for x in pts]
        if stop_pnl is not None and min(pnls) <= stop_pnl:
            return ("stop", stop_pnl, end)
        if target_pnl is not None and max(pnls) >= target_pnl:
            return ("target", target_pnl, end)
    return None


def score_option_rec(rec, ch, data15, now):
    """Hourly mark-to-market with the same exit rules shown on the page. Returns progress or a closed outcome."""
    legs = rec["legs"]
    if ch is None:
        if exp_dt(rec["expiry"]) < now:
            return {"closed": True, "result": "nodata", "R": 0, "closedOn": str(now.date())}
        return None
    cv = legs_value(ch, legs)
    if cv is None:
        return None
    pnl = pnl_per_share(legs, cv)
    risk = rec.get("maxLoss") or 0
    R = round(pnl / risk, 2) if risk else 0
    out = {"nowR": R, "pnlShare": round(pnl, 2), "spotNow": round(ch["spot"], 2)}
    opened = sum(float(l["price"]) * l.get("n", 1) * (1 if l["side"] == "sell" else -1) for l in legs)
    at_day = str(pd.Timestamp(rec["at"]).date())
    res = None
    if rec["mode"] == "optx":
        u_stop = rec.get("uStop") if rec["kind"] in ("buyce", "buype") else None
        hit = path_exit(rec, data15, now, rec.get("maxProfit"), None, u_stop)
        if hit and hit[0] == "stop" and hit[1] is None:
            res = ("stop", -1.0, hit[2], False)
        elif hit:
            res = (hit[0], round(hit[1] / risk, 2) if risk else 0, hit[2], True, hit[1])
        if res is None and rec.get("maxProfit") and pnl >= rec["maxProfit"]:
            res = ("target", R)
        if res is None and (str(now.date()) > at_day or now.time() >= dtime(15, 10)):
            res = ("time", R)
    else:
        mp = rec.get("maxProfit") or 0
        credit = opened > 0
        dte = (exp_dt(rec["expiry"]) - now).total_seconds() / 86400
        tgt = (0.5 if credit else 0.6) * mp if mp else None
        stp = -1.5 * opened if credit else -0.5 * abs(opened)
        hit = path_exit(rec, data15, now, tgt, stp)
        if hit:
            res = (hit[0], round(hit[1] / risk, 2) if risk else 0, hit[2], True, hit[1])
        elif tgt is not None and pnl >= tgt:
            res = ("target", R)
        elif pnl <= stp:
            res = ("stop", R)
        elif dte <= 1.2:
            res = ("time", R)
        if res and str(now.date()) == at_day and now.time() < dtime(15, 0):
            res = None                                  # never close on the day it was logged (avoids re-logging)
    if res:
        when = res[2] if len(res) > 2 else now
        est = len(res) > 3 and res[3]
        if len(res) > 4:
            pnl_x = res[4]
        elif res[0] == "stop" and len(res) > 2:          # intraday buy stopped by the underlying: lose the planned risk
            pnl_x = -risk
        else:
            pnl_x = pnl
        return {"closed": True, "result": res[0], "R": res[1], "trailR": res[1],
                "exit": round(cv, 2) if not est else None, "exitAt": when.strftime("%Y-%m-%d %H:%M"), "est": bool(est),
                "pnlShare": round(pnl_x, 2), "pnlLot": round(pnl_x * (rec.get("lot") or 0)), "spotExit": round(ch["spot"], 2),
                "hitT1": res[0] == "target", "closedOn": str(now.date())}
    return out


# ------------------------------------------------------------------------------ adjusted iron condors (mode "opta")
def _signed_open(legs):
    return sum(float(l["price"]) * l.get("n", 1) * (1 if l["side"] == "sell" else -1) for l in legs)


def _mid(ch, k, typ):
    q = quote(ch, float(k), typ)
    return q["mid"] if q and q["mid"] else None


def score_adjusted_rec(rec, ch, data15, now):
    """The same iron condor as its "opt" twin, managed the way the card says: one adjustment, then out.
    Hourly: book at 50% of all credit collected; exit if the whole position loses 1.5x the ORIGINAL credit (losses are
    cut as early as the plain version, never later); close the day before expiry. When a short leg's delta passes 0.35,
    roll the safe side in to about 0.25 delta (same width) if that collects at least MIN_PREMIUM and 2.5+ days remain;
    otherwise, or when tested a second time, exit. Between updates the 1.5x stop and the target are checked on every
    15-minute candle. P&L is one trade: every leg opened and closed, per share. Returns progress, {"update": rec} after
    an adjustment, or a closed outcome."""
    if ch is None:
        if exp_dt(rec["expiry"]) < now:
            return {"closed": True, "result": "nodata", "R": 0, "closedOn": str(now.date())}
        return None
    legs = rec["legs"]
    cv = legs_value(ch, legs)
    if cv is None:
        return None
    realized = float(rec.get("realized") or 0)
    credit0 = float(rec.get("credit0") or _signed_open(legs))
    credit = float(rec.get("credit") or credit0)
    risk = rec.get("maxLoss") or 0
    total = realized + pnl_per_share(legs, cv)
    R = round(total / risk, 2) if risk else 0
    tgt, stp = 0.5 * credit, -1.5 * credit0
    dte = (exp_dt(rec["expiry"]) - now).total_seconds() / 86400
    at_day = str(pd.Timestamp(rec["at"]).date())
    may_close = not (str(now.date()) == at_day and now.time() < dtime(15, 0))
    log = list(rec.get("adj") or [])

    def closed(result, pnl_total, when=None, est=False, note=None):
        if note:
            log.append({"at": now.strftime("%Y-%m-%d %H:%M"), "do": note, "spot": round(ch["spot"], 2)})
        return {"closed": True, "result": result, "R": round(pnl_total / risk, 2) if risk else 0, "trailR": round(pnl_total / risk, 2) if risk else 0,
                "exit": None if est else round(cv, 2), "exitAt": (when or now).strftime("%Y-%m-%d %H:%M"), "est": bool(est),
                "pnlShare": round(pnl_total, 2), "pnlLot": round(pnl_total * (rec.get("lot") or 0)), "spotExit": round(ch["spot"], 2),
                "hitT1": result == "target", "closedOn": str(now.date()), "adj": log, "adjN": rec.get("adjN", 0), "legsAll": rec.get("legsAll") or legs}

    if may_close:
        seg = {**rec, "at": rec.get("legsAt") or rec["at"], "spot": rec.get("legsSpot") or rec["spot"], "legs": legs}
        hit = path_exit(seg, data15, now, tgt - realized, stp - realized)
        if hit:
            return closed(hit[0], realized + hit[1], hit[2], True)
        if total >= tgt:
            return closed("target", total)
        if total <= stp:
            return closed("stop", total)
        if dte <= 1.2:
            return closed("time", total)

    # is a short leg tested?
    t = years_to(rec["expiry"], now)
    atm = atm_iv(ch) or 0.15
    tested = None
    for l in legs:
        if l["side"] != "sell":
            continue
        d = abs(bs_delta(ch["spot"], float(l["strike"]), t, leg_iv(ch, float(l["strike"]), l["type"], atm), l["type"]))
        if d > ADJ_DELTA and (tested is None or d > tested[1]):
            tested = (l["type"], d)
    out = {"nowR": R, "pnlShare": round(total, 2), "spotNow": round(ch["spot"], 2)}
    if not tested:
        return out
    if not may_close:
        return out
    if rec.get("adjN", 0) >= 1:
        return closed("exit", total, note=f"{tested[0]} side tested again: exit the whole position")
    if dte < ADJ_MIN_DTE:
        return closed("exit", total, note=f"{tested[0]} side tested with {dte:.1f} days left: too close to expiry to adjust, exit")
    safe = "PE" if tested[0] == "CE" else "CE"
    old = [l for l in legs if l["type"] == safe]
    old_short = next((l for l in old if l["side"] == "sell"), None)
    old_long = next((l for l in old if l["side"] == "buy"), None)
    tested_short = next((l for l in legs if l["type"] == tested[0] and l["side"] == "sell"), None)
    if not (old_short and old_long and tested_short):
        return closed("exit", total, note="Position shape not recognised: exit")
    width = abs(float(old_short["strike"]) - float(old_long["strike"]))
    k = by_delta(ch, safe, ADJ_TARGET_DELTA, now, atm, None)
    if k is None:
        return closed("exit", total, note="No strike to roll to: exit")
    kl = snap(ch, k - width if safe == "PE" else k + width)
    crossed = (safe == "PE" and k >= float(tested_short["strike"])) or (safe == "CE" and k <= float(tested_short["strike"]))
    ms, ml = _mid(ch, k, safe), _mid(ch, kl, safe)
    cs, cl = _mid(ch, old_short["strike"], safe), _mid(ch, old_long["strike"], safe)
    if None in (ms, ml, cs, cl) or crossed or kl == k:
        return closed("exit", total, note=f"{tested[0]} side tested; no sensible roll available: exit")
    extra = (ms - ml) - (cs - cl)                       # new spread's credit minus the cost to close the old one
    if extra < MIN_PREMIUM or (float(old_short["strike"]) == k):
        return closed("exit", total, note=f"{tested[0]} side tested; rolling would add only {inr_plain(extra)} a share: exit instead")
    # re-mark every leg at today's mid so the position restarts from here (P&L so far moves into realized)
    new_legs = []
    for l in legs:
        if l["type"] == safe:
            continue
        m = _mid(ch, l["strike"], l["type"])
        new_legs.append({**l, "price": round(m, 2)})
    n = old_short.get("n", 1)
    new_legs += [{"side": "sell", "type": safe, "strike": k, "price": round(ms, 2), "n": n},
                 {"side": "buy", "type": safe, "strike": kl, "price": round(ml, 2), "n": n}]
    log.append({"at": now.strftime("%Y-%m-%d %H:%M"), "spot": round(ch["spot"], 2),
                "do": f"{tested[0]} side tested (delta {tested[1]:.2f}): rolled the {safe} spread from {old_short['strike']:g}/{old_long['strike']:g} "
                      f"to {k:g}/{kl:g} for {inr_plain(extra)} a share extra credit"})
    upd = {**rec, "legs": new_legs, "realized": round(total, 2), "credit": round(credit + extra, 2), "adjN": rec.get("adjN", 0) + 1, "adj": log,
           "legsAt": now.isoformat(timespec="minutes"), "legsSpot": round(ch["spot"], 2),
           "legsAll": (rec.get("legsAll") or [dict(l) for l in legs]) + new_legs[-2:]}
    return {**out, "update": upd}


def inr_plain(v):
    return f"₹{v:,.2f}"


# ------------------------------------------------------------------- trailed debit spreads and option buys (mode "optt")
def score_trailed_rec(rec, ch, data15, now):
    """The same trade as its plain twin, with no fixed target: once P&L reaches 30% of the max profit, exit if it falls
    back to half of its best. The loss exit is the plain one (debit halved; for intraday buys the underlying's stop),
    and so is the time exit (day before expiry; 3:10 PM for intraday buys). Checked on every 15-minute candle (stop
    first, the worse case), and hourly on real option prices; the best P&L is saved on the record between runs."""
    if ch is None:
        if exp_dt(rec["expiry"]) < now:
            return {"closed": True, "result": "nodata", "R": 0, "closedOn": str(now.date())}
        return None
    legs = rec["legs"]
    cv = legs_value(ch, legs)
    if cv is None:
        return None
    pnl = pnl_per_share(legs, cv)
    risk = float(rec.get("maxLoss") or 0)
    debit = abs(_signed_open(legs))
    intraday = rec.get("base") == "optx"
    mp = float(rec.get("maxProfit") or 0) or debit
    arm = TRAIL_ARM * mp
    stop_pnl = None if intraday else -0.5 * debit
    u_stop = rec.get("uStop") if intraday else None
    at_day = str(pd.Timestamp(rec["at"]).date())
    peak0 = float(rec.get("peak") or 0)
    res, peak = None, 0.0
    marks = path_marks(rec, data15, now)
    if marks is None:
        peak = peak0
    else:
        for end, h, lo_, pnls in marks:
            if u_stop is not None and ((rec["kind"] == "buyce" and lo_ <= u_stop) or (rec["kind"] == "buype" and h >= u_stop)):
                res = ("stop", -risk, end, True); break
            if stop_pnl is not None and min(pnls) <= stop_pnl:
                res = ("stop", stop_pnl, end, True); break
            if peak >= arm and peak > 0 and min(pnls) <= TRAIL_KEEP * peak:
                res = ("trail", TRAIL_KEEP * peak, end, True); break
            peak = max(peak, max(pnls))
            if intraday and end.time() >= dtime(15, 10):
                res = ("time", pnls[2], end, True); break
        peak = max(peak, peak0) if res is None else peak
    if res is None:
        peak = max(peak, pnl)
        if peak >= arm and peak > 0 and pnl <= TRAIL_KEEP * peak:
            res = ("trail", pnl, now, False)
        elif stop_pnl is not None and pnl <= stop_pnl:
            res = ("stop", pnl, now, False)
        elif intraday and (str(now.date()) > at_day or now.time() >= dtime(15, 10)):
            res = ("time", pnl, now, False)
        elif not intraday and (exp_dt(rec["expiry"]) - now).total_seconds() / 86400 <= 1.2:
            res = ("time", pnl, now, False)
    if res and not intraday and str(now.date()) == at_day and now.time() < dtime(15, 0):
        res = None                                      # never close on the day it was logged (avoids re-logging)
    if res:
        kind, v, when, est = res
        R = round(v / risk, 2) if risk else 0
        return {"closed": True, "result": kind, "R": R, "trailR": R, "exit": None if est else round(cv, 2),
                "exitAt": when.strftime("%Y-%m-%d %H:%M"), "est": bool(est), "pnlShare": round(v, 2),
                "pnlLot": round(v * (rec.get("lot") or 0)), "spotExit": round(ch["spot"], 2), "hitT1": peak >= arm,
                "peak": round(peak, 2), "closedOn": str(now.date())}
    out = {"nowR": round(pnl / risk, 2) if risk else 0, "pnlShare": round(pnl, 2), "spotNow": round(ch["spot"], 2),
           "peak": round(peak, 2), "armed": peak >= arm, "floor": round(TRAIL_KEEP * peak, 2) if peak >= arm else None}
    if peak > peak0 + 0.01:
        out["update"] = {**rec, "peak": round(peak, 2)}
    return out
