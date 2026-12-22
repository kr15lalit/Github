"""Strength board and order blocks for the private live page (Indian F&O stocks, 15-minute bars).

Strength score (the same yardstick for every stock):
    strength = today's move from the open ÷ the stock's average daily range (last 20 sessions)
A move counts only when it is one-sided: the distance travelled on its side of the open must be more
than twice the distance on the other side. Otherwise the score is 0 ("choppy") and the stock is left off.
Positive scores go on the Bullish board, negative ones on the Bearish board.

Picks: the top 3 per side, at most 2 from one sector, skipping event-risk stocks (results today or
tomorrow, or a move bigger than 3 average daily ranges, which usually means news).

Order block (bullish; the bearish one is the same with prices flipped), on finished 15-minute candles:
  * break of structure: a candle closes above an earlier swing high (a high with lower highs two bars
    either side) or above the first 15-minute candle's high;
  * the order block is the last red candle before that break (in the 8 candles before it, which can
    reach back into yesterday's close for a gap-and-go move);
  * Z  = the top of the block (the zone price the setup is built around);
  * S1 = just below the block: a 15-minute close below it means the setup has failed;
  * R1, R2 = the next liquidity above price: unbroken swing highs, the day's high, yesterday's high,
    the highs of the last 5 sessions and the 20-day high;
  * R:R = (R2, or R1 if there is only one, − Z) ÷ (Z − S1);
  * extra levels beyond the stop: today's swing lows not closed through, the day's open, yesterday's close.
A setup only forms today; earlier setups of the day are kept (marked failed if their zone broke).
"""
from __future__ import annotations

import math

import pandas as pd

TOP_PICKS = 3
SECTOR_CAP = 2
BOARD_SIZE = 15          # rows kept per side
CHART_ROWS = 10          # rows per side that carry chart bars and an order block
EVENT_ADR = 3.0


def _tick_up(p):
    return math.ceil(round(p * 20, 6)) / 20


def _tick_dn(p):
    return math.floor(round(p * 20, 6)) / 20


def _r2(x):
    return None if x is None else round(float(x), 2)


def adr(hist_daily, n=20):
    rng = (hist_daily["High"] - hist_daily["Low"]).tail(n)
    return float(rng.mean()) if len(rng) else None


def strength(s):
    """Signed strength score from day_stats(): >0 bullish, <0 bearish, 0 choppy."""
    a = s.get("adr")
    if not a:
        return 0.0
    up, dn, mv = s["high"] - s["open"], s["open"] - s["low"], s["last"] - s["open"]
    if mv > 0 and up > 2 * dn:
        return mv / a
    if mv < 0 and dn > 2 * up:
        return mv / a
    return 0.0


# ------------------------------------------------------------------------------ order blocks
def _swings(h, l, k=2):
    """Indexes of swing highs / lows (k bars either side); a swing at i is known at bar i + k."""
    sh, sl = [], []
    for i in range(k, len(h) - k):
        if all(h[i] > h[i - j] for j in range(1, k + 1)) and all(h[i] >= h[i + j] for j in range(1, k + 1)):
            sh.append(i)
        if all(l[i] < l[i - j] for j in range(1, k + 1)) and all(l[i] <= l[i + j] for j in range(1, k + 1)):
            sl.append(i)
    return sh, sl


def _bull_blocks(o, h, l, c, start):
    """Bullish setups formed from bar `start` (today's first bar) on. Prices may be flipped for bearish."""
    n = len(c)
    sh, _ = _swings(h, l)
    broken, setups = set(), []
    for i in range(start, n):
        refs = [k for k in sh if k + 2 < i and k not in broken and c[i] > h[k]]
        orb = i > start and c[i] > h[start] and "or" not in broken
        if not refs and not orb:
            continue
        broken.update(refs)
        if orb:
            broken.add("or")
        j = next((x for x in range(i - 1, max(-1, i - 9), -1) if c[x] < o[x]), None)
        if j is None:
            continue
        if setups and setups[-1]["j"] == j:
            continue
        setups.append({"j": j, "i": i, "lo": l[j], "hi": h[j]})
    for s in setups:                                    # failed = a later close below the block
        s["failed_at"] = next((x for x in range(s["i"] + 1, n) if c[x] < s["lo"]), None)
    return setups


def _levels_ahead(h, l, c, start, last, z, htf=()):
    """Untouched highs above price: swing highs never closed above, the day's high, yesterday's high."""
    n = len(c)
    sh, _ = _swings(h, l)
    out = []
    for k in sh:
        if k + 2 < n and not any(c[x] > h[k] for x in range(k + 1, n)):
            out.append(h[k])
    out.append(max(h[start:]))
    if start > 0:
        out.append(max(h[:start]))
    out += list(htf)
    out = sorted({round(x, 2) for x in out if x > max(last, z) + abs(max(last, z)) * 0.001})
    merged = []
    for x in out:                                       # merge levels within 0.15% of each other
        if not merged or x > merged[-1] + abs(merged[-1]) * 0.0015:
            merged.append(x)
    return merged


def order_block(day, prev_day, side, vwap=None, prev_close=None, day_open=None, htf=None):
    """Current order-block setup on finished 15-minute bars. side = "bull" | "bear"."""
    if day is None or len(day) < 3:
        return None
    bars = pd.concat([prev_day, day]) if prev_day is not None and len(prev_day) else day
    start = len(bars) - len(day)
    f = 1 if side == "bull" else -1
    O = [f * x for x in bars["Open"]]
    C = [f * x for x in bars["Close"]]
    H = [f * x for x in (bars["High"] if f == 1 else bars["Low"])]
    L = [f * x for x in (bars["Low"] if f == 1 else bars["High"])]
    times = list(bars.index)
    setups = _bull_blocks(O, H, L, C, start)
    live = [s for s in setups if s["failed_at"] is None]
    if not live:
        return {"none": True, "state": "Last zone broke: no live setup", "past": _past(setups, times, f, start)} if setups else None
    cur = live[-1]
    last = C[-1]
    z, s1 = cur["hi"], cur["lo"] - abs(cur["lo"]) * 0.001
    ahead = _levels_ahead(H, L, C, start, last, z, [f * x for x in (htf or {}).get(side, [])])
    risk = z - s1
    tgt = ahead[1] if len(ahead) > 1 else (ahead[0] if ahead else None)
    rr = round((tgt - z) / risk, 1) if tgt and risk > 0 else None

    # levels behind the zone: today's swing lows not closed through, the open, yesterday's close
    n = len(C)
    _, sl = _swings(H, L)
    behind = [L[k] for k in sl if k >= start and k + 2 < n and not any(C[x] < L[k] for x in range(k + 1, n))]
    if day_open is not None:
        behind.append(f * day_open)
    if prev_close is not None:
        behind.append(f * prev_close)
    behind = sorted({round(x, 2) for x in behind if x < s1 - abs(s1) * 0.001}, reverse=True)[:3]

    away = abs(last - z) / abs(z) * 100
    state = "In the zone" if last <= z + abs(z) * 0.003 else f"{away:.1f}% away from the zone"
    return {
        "z": _r2(f * z), "s1": _tick_dn(s1) if f == 1 else _tick_up(-s1),
        "r1": _r2(f * ahead[0]) if ahead else None, "r2": _r2(f * ahead[1]) if len(ahead) > 1 else None,
        "rr": rr, "risk": _r2(risk), "riskPct": round(risk / abs(z) * 100, 2),
        "lo": _r2(min(f * cur["lo"], f * cur["hi"])), "hi": _r2(max(f * cur["lo"], f * cur["hi"])),
        "from": times[cur["j"]].strftime("%H:%M"), "formed": (times[cur["i"]] + pd.Timedelta(minutes=15)).strftime("%H:%M"),
        "fromIdx": cur["j"] - start, "formedIdx": cur["i"] - start,
        "extra": [_r2(f * x) for x in behind], "state": state, "vwap": _r2(vwap),
        "past": _past([x for x in setups if x is not cur], times, f, start),
    }


def _past(setups, times, f, start):
    out = []
    for s in setups[-4:]:
        out.append({"lo": _r2(min(f * s["lo"], f * s["hi"])), "hi": _r2(max(f * s["lo"], f * s["hi"])),
                    "fromIdx": s["j"] - start, "toIdx": (s["failed_at"] if s["failed_at"] is not None else len(times) - 1) - start,
                    "failed": s["failed_at"] is not None})
    return out


# ------------------------------------------------------------------------------ the board
def build_board(fo, stats, data, now, prev_board=None, earn_days=None):
    """Everything for the Board tab. fo = F&O rows, stats = day_stats per ticker (with "adr")."""
    items = []
    for r in fo:
        s = stats.get(r["ticker"])
        if not s or not s.get("adr") or not s.get("prev"):
            continue
        sc = strength(s)
        chg = (s["last"] / s["prev"] - 1) * 100
        ed = earn_days(r, now.date()) if earn_days else None
        big = abs(s["last"] - s["prev"]) > EVENT_ADR * s["adr"]
        event = ("Results today or tomorrow" if ed is not None and 0 <= ed <= 1 else
                 "Very large move (likely news)" if big else None)
        items.append({"r": r, "s": s, "score": sc, "chg": chg, "event": event})
    if not items:
        return None

    scores = sorted(x["score"] for x in items)
    def pct(v):
        below = sum(1 for x in scores if x < v)
        return round(below / max(1, len(scores) - 1) * 100, 1)

    sectors = sorted({x["r"]["sector"] for x in items if x["r"].get("sector")})
    sidx = {n: i for i, n in enumerate(sectors)}
    dots = [[x["r"]["ticker"], round(x["chg"], 2), round(x["score"], 2), sidx.get(x["r"].get("sector"), -1)] for x in items]
    up = sum(1 for x in items if x["chg"] > 0.05)
    down = sum(1 for x in items if x["chg"] < -0.05)

    flow = []
    for name in sectors:
        g = [x for x in items if x["r"].get("sector") == name]
        if len(g) >= 3:
            flow.append({"name": name, "n": len(g), "strength": round(sum(x["score"] for x in g) / len(g), 2),
                         "chg": round(sum(x["chg"] for x in g) / len(g), 2),
                         "bull": sum(1 for x in g if x["score"] > 0), "bear": sum(1 for x in g if x["score"] < 0)})
    flow.sort(key=lambda x: -x["strength"])

    prev_rank = {}
    if prev_board:
        for side in ("bull", "bear"):
            for e in prev_board.get(side, []):
                prev_rank[(side, e["t"])] = e["rank"]

    board = {"n": len(items), "up": up, "down": down, "flat": len(items) - up - down,
             "bullN": sum(1 for x in items if x["score"] > 0), "bearN": sum(1 for x in items if x["score"] < 0),
             "choppy": sum(1 for x in items if x["score"] == 0),
             "sectors": sectors, "dots": dots, "flow": flow, "bull": [], "bear": [],
             "prevAt": prev_board.get("asOf") if prev_board else None}

    for side in ("bull", "bear"):
        g = sorted([x for x in items if (x["score"] > 0 if side == "bull" else x["score"] < 0)],
                   key=lambda x: -abs(x["score"]))
        picks, per_sector = 0, {}
        for rank, x in enumerate(g[:BOARD_SIZE], 1):
            r, s = x["r"], x["s"]
            sec = r.get("sector") or "?"
            if x["event"]:
                rule = "NOT PICKED · event risk"
            elif picks >= TOP_PICKS:
                rule = f"NOT PICKED · outside top {TOP_PICKS}"
            elif per_sector.get(sec, 0) >= SECTOR_CAP:
                rule = "NOT PICKED · sector cap"
            else:
                picks += 1
                per_sector[sec] = per_sector.get(sec, 0) + 1
                rule = f"PICK · {'BULLISH' if side == 'bull' else 'BEARISH'} #{picks}"
            before = prev_rank.get((side, r["ticker"]))
            e = {"t": r["ticker"], "name": r.get("name"), "sector": sec, "price": _r2(s["last"]), "chg": round(x["chg"], 2),
                 "score": round(x["score"], 2), "pct": pct(x["score"]), "rank": rank, "of": len(g),
                 "move": (before - rank) if before else None, "fresh": before is None or (before > 10 and rank <= 10),
                 "rule": rule, "pick": rule.startswith("PICK"), "event": x["event"],
                 "vwap": _r2(s.get("vwap")), "open": _r2(s["open"]), "adr": _r2(s["adr"])}
            if rank <= CHART_ROWS:
                df = data.get(r["ticker"] + ".NS")
                day = s["day"]
                prev_day, hist = None, []
                if df is not None:
                    hist = df[df.index.date < now.date()]
                    if len(hist):
                        prev_day = hist[hist.index.date == hist.index[-1].date()]
                htf = None
                if df is not None and len(hist):
                    dd = hist.resample("1D").agg({"High": "max", "Low": "min"}).dropna().tail(20)
                    htf = {"bull": sorted(set(dd["High"].tail(5)) | {dd["High"].max()}),
                           "bear": sorted(set(dd["Low"].tail(5)) | {dd["Low"].min()})}
                e["ob"] = None if x["event"] else order_block(day, prev_day, side, s.get("vwap"), s["prev"], s["open"], htf)
                e["bars"] = _bars(prev_day, day)
            board[side].append(e)
    return board


def _bars(prev_day, day):
    """Compact 15-minute bars for the chart: yesterday's last 8 candles, then today's."""
    p = prev_day.tail(8) if prev_day is not None else day.iloc[0:0]
    b = pd.concat([p, day])
    return {"n0": len(p), "t": [x.strftime("%H:%M") for x in b.index],
            "o": [_r2(x) for x in b["Open"]], "h": [_r2(x) for x in b["High"]],
            "l": [_r2(x) for x in b["Low"]], "c": [_r2(x) for x in b["Close"]]}
