"""Build data/IN-ipo.json for the public IPO page from NSE data (no grey-market prices, no estimates).

  - Open and upcoming issues with dates, price band, lot, demand by category and who is bidding.
  - A day-by-day demand trail for open issues, saved in archive/ipo/live.csv.gz on every run.
  - Recently listed issues with their listing-day result.
  - History tables: how past IPOs listed at each level of demand (facts, not a forecast).

  python ipo_build.py --out kestrel/data
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

import ipo_data as I

LIVE = I.ROOT / "archive" / "ipo" / "live.csv.gz"
CATS = ["qib", "bnii", "snii", "rii", "emp"]


def wd_add(day: pd.Timestamp, n: int) -> pd.Timestamp:
    """Add n weekdays (exchange holidays aren't counted, so dates are marked 'expected')."""
    d = day
    while n > 0:
        d += pd.Timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def r1(x, d=2):
    try:
        x = float(x)
        return None if x != x or math.isinf(x) else round(x, d)
    except (TypeError, ValueError):
        return None


# Registrars' own public allotment-status pages (plain links); BSE's page works for any issue.
REGISTRARS = [("mufg", "https://in.mpms.mufg.com/Initial_Offer/public-issues.html"), ("link intime", "https://in.mpms.mufg.com/Initial_Offer/public-issues.html"),
              ("kfin", "https://ipostatus.kfintech.com/"), ("bigshare", "https://ipo.bigshareonline.com/IPO_Status.html"),
              ("skyline", "https://www.skylinerta.com/ipo.php"), ("cameo", "https://ipo.cameoindia.com/"),
              ("purva", "https://www.purvashare.com/investor-service/ipo-query"), ("maashitla", "https://maashitla.com/allotment-status/public-issues")]
BSE_ALLOT = "https://www.bseindia.com/investors/appli_check.aspx"


def allot_link(reg) -> str:
    r = (reg or "").lower()
    return next((u for k, u in REGISTRARS if k in r), BSE_ALLOT)


CLOSES = I.ROOT / "archive" / "ipo" / "closes.csv.gz"


def update_closes(h: pd.DataFrame, days=80, keep=130) -> pd.DataFrame:
    """Daily NSE closing prices of recently listed IPOs (from NSE's free end-of-day file), kept in the archive."""
    old = pd.read_csv(CLOSES, dtype={"symbol": str}) if CLOSES.exists() else pd.DataFrame(columns=["date", "symbol", "close"])
    now = pd.Timestamp.now("Asia/Kolkata").tz_localize(None)
    start = (now - pd.Timedelta(days=days)).normalize()
    syms = set(h.loc[h["listed"].fillna("") >= start.strftime("%Y-%m-%d"), "symbol"])
    have = set(old["date"])
    new = []
    for d in pd.bdate_range(start, now.normalize()):
        k = d.strftime("%Y-%m-%d")
        if k in have or (d == now.normalize() and now.hour < 18):   # today's file is out in the evening
            continue
        df = I.bhav(d)
        if df is None:
            continue
        m = df[df["SYMBOL"].isin(syms) & df["SERIES"].isin(["EQ", "BE", "BZ", "SM", "ST"])]
        new += [{"date": k, "symbol": r["SYMBOL"], "close": I.num(r["CLOSE_PRICE"])} for _, r in m.iterrows()]
    out = pd.concat([old, pd.DataFrame(new)], ignore_index=True) if new else old
    out = out[out["date"] >= (now - pd.Timedelta(days=keep)).strftime("%Y-%m-%d")].drop_duplicates(["date", "symbol"], keep="last")
    if new:
        CLOSES.parent.mkdir(parents=True, exist_ok=True)
        out.sort_values(["date", "symbol"]).to_csv(CLOSES, index=False, compression="gzip")
    return out


def issue_card(c: dict, trail: list) -> dict:
    end = pd.to_datetime(c.get("end"), format="%d-%b-%Y", errors="coerce")
    start = pd.to_datetime(c.get("start"), format="%d-%b-%Y", errors="coerce")
    qb = c.get("qibBid") or 0
    who = None
    if qb > 0:
        who = {k: r1((c.get(k + "Bid") or 0) / qb * 100, 0) for k in ("fii", "dii", "mf", "qibo")}
    shares = c.get("totOff") or c.get("issueShares")
    size = shares * c["bandHi"] / 1e7 if shares and c.get("bandHi") else None
    return {
        "symbol": c["symbol"], "company": c["company"], "sme": c["sme"], "type": c.get("type"),
        "status": c.get("status"), "start": start.strftime("%Y-%m-%d") if start == start else None,
        "end": end.strftime("%Y-%m-%d") if end == end else None,
        "allot": wd_add(end, 1).strftime("%Y-%m-%d") if end == end else None,
        "listing": wd_add(end, 3).strftime("%Y-%m-%d") if end == end else None,
        "bandLo": c.get("bandLo"), "bandHi": c.get("bandHi"), "lot": c.get("lot"),
        "minAmt": r1(c["lot"] * c["bandHi"], 0) if c.get("lot") and c.get("bandHi") else None,
        "sizeCr": r1(size, 1), "sizeText": c.get("sizeText"), "lead": c.get("lead"), "rhp": c.get("rhp"),
        "empDiscount": c.get("empDiscount"), "registrar": c.get("registrar"), "allotLink": allot_link(c.get("registrar")),
        "x": {k: r1(c.get(k + "X")) for k in CATS + ["tot"]}, "xAll": r1(c.get("totXcons")),
        "who": who, "trail": trail,
    }


def save_trail(cur: list) -> pd.DataFrame:
    now = pd.Timestamp.now("Asia/Kolkata").strftime("%Y-%m-%d %H:%M")
    rows = [{"ts": now, "symbol": c["symbol"], **{k: c.get(k + "X") for k in CATS + ["tot"]}, "xAll": c.get("totXcons")}
            for c in cur if c.get("totX") is not None]
    old = pd.read_csv(LIVE) if LIVE.exists() else pd.DataFrame()
    df = pd.concat([old, pd.DataFrame(rows)], ignore_index=True) if rows else old
    if len(df):
        LIVE.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(LIVE, index=False, compression="gzip")
    return df


def trail_of(live: pd.DataFrame, sym: str) -> list:
    if live is None or not len(live):
        return []
    t = live[live["symbol"] == sym].copy()
    t["day"] = t["ts"].str[:10]
    t = t.sort_values("ts").groupby("day").tail(1)          # last reading of each day
    return [{"d": r["day"], **{k: r1(r[k]) for k in CATS + ["tot"]}} for _, r in t.iterrows()]


def buckets(h: pd.DataFrame, col: str, edges: list, labels: list) -> list:
    out = []
    for (lo, hi), lab in zip(zip(edges[:-1], edges[1:]), labels):
        g = h[(h[col] >= lo) & (h[col] < hi)]["gain"].dropna()
        if len(g) < 3:
            out.append({"label": lab, "n": int(len(g))})
            continue
        out.append({"label": lab, "n": int(len(g)), "median": r1(g.median(), 1), "avg": r1(g.mean(), 1),
                    "pos": r1((g > 0).mean() * 100, 0), "q1": r1(g.quantile(.25), 1), "q3": r1(g.quantile(.75), 1)})
    return out


def history_block(h: pd.DataFrame, closes: pd.DataFrame = None) -> dict:
    h = h.copy()
    by = {s: g.sort_values("date") for s, g in closes.groupby("symbol")} if closes is not None and len(closes) else {}

    def since(r):   # closes since listing, and the gain from the issue price to the latest close
        g = by.get(r["symbol"])
        if g is None or not len(g) or not r["price"]:
            return {}
        g = g[g["date"] >= r["listed"]]
        if not len(g):
            return {}
        last = float(g["close"].iloc[-1])
        return {"now": r1(last), "nowDate": g["date"].iloc[-1], "gainNow": r1((last / r["price"] - 1) * 100, 1),
                "s": [r1(float(x)) for x in g["close"]], "sFrom": g["date"].iloc[0]}
    h["gain"] = (h["lClose"] / h["price"] - 1) * 100
    h["gainOpen"] = (h["lOpen"] / h["price"] - 1) * 100
    h = h[h["price"] > 0]
    cut = (pd.Timestamp.now() - pd.DateOffset(years=2)).strftime("%Y-%m-%d")
    two = h[h["end"] >= cut]
    main, sme = two[two["sme"] == 0], two[two["sme"] == 1]
    sme_x = sme["totX"].where(sme["totX"] > 0, sme["allBids"] / sme["totOff"].where(sme["totOff"] > 0))
    sme = sme.assign(tx=sme_x)
    recent = h[h["listed"] >= (pd.Timestamp.now() - pd.Timedelta(days=75)).strftime("%Y-%m-%d")].sort_values("listed", ascending=False)

    def mood(df):
        g = df.sort_values("listed")["gain"].dropna().tail(10)
        return {"avg": r1(g.mean(), 1), "pos": int((g > 0).sum()), "n": int(len(g))} if len(g) else None

    return {
        "since": cut,
        "main": {"byQib": buckets(main, "qibX", [0, 1, 10, 50, 100, 1e9], ["Under 1x", "1–10x", "10–50x", "50–100x", "100x and more"]),
                 "n": int(main["gain"].notna().sum()), "median": r1(main["gain"].median(), 1),
                 "pos": r1((main["gain"] > 0).mean() * 100, 0), "mood": mood(main)},
        "sme": {"byTot": buckets(sme, "tx", [0, 10, 50, 200, 1e9], ["Under 10x", "10–50x", "50–200x", "200x and more"]),
                "n": int(sme["gain"].notna().sum()), "median": r1(sme["gain"].median(), 1),
                "pos": r1((sme["gain"] > 0).mean() * 100, 0), "mood": mood(sme)},
        "recent": [{"symbol": r["symbol"], "company": r["company"], "sme": int(r["sme"]), "listed": r["listed"],
                    "price": r1(r["price"]), "open": r1(r["lOpen"]), "close": r1(r["lClose"]),
                    "gainOpen": r1(r["gainOpen"], 1), "gain": r1(r["gain"], 1), "qibX": r1(r.get("qibX")),
                    "totX": r1(r.get("totX")), **since(r)} for _, r in recent.iterrows()],
    }


def closed_awaiting(skip: set, days=12) -> list:
    """Issues whose bidding has closed but that haven't listed yet (allotment and listing still ahead)."""
    df = I.past_list()
    today = pd.Timestamp.now("Asia/Kolkata").tz_localize(None).normalize()
    df = df[df["securityType"].isin(["Equity", "SME"]) & (df["end"] >= today - pd.Timedelta(days=days))
            & (df["list"].isna() | (df["list"] > today))]
    df = df[~df["company"].str.contains(r"\bFPO\b|- FPO", case=False, regex=True) & ~df["symbol"].isin(skip)]
    out = []
    for _, r in df.iterrows():
        sym, sme = str(r["symbol"]), r["securityType"] == "SME"
        lo, hi = I.band(r["priceRange"])
        b = (I.detail(sym, "SME") or I.detail(sym, "SM") or {}) if sme else (I.detail(sym, "EQ") or {})
        if sme and not b.get("totX") and b.get("allBids") and b.get("allIssue"):
            b["totX"] = b["allBids"] / b["allIssue"]
        out.append({"symbol": sym, "company": r["company"], "sme": int(sme), "type": r.get("issueType"), "status": "Closed",
                    "start": r["ipoStartDate"], "end": r["ipoEndDate"], "bandLo": lo, "bandHi": hi,
                    "listingDate": r["list"].strftime("%Y-%m-%d") if r["list"] == r["list"] else None, **b})
    return out


def phase(c: dict, now: pd.Timestamp) -> str:
    """open / closed (allotment or listing still ahead) / upcoming, by the dates and the 5 PM bidding close."""
    today = str(now.date())
    if (c.get("status") or "").lower() == "closed" or (c.get("end") and (c["end"] < today or (c["end"] == today and now.hour >= 17))):
        return "closed"
    if c.get("start") and c["start"] <= today:
        return "open"
    return "upcoming"


def build(out_dir: Path, history=True):
    if history:
        I.build_history()                      # picks up newly listed issues (a few requests)
    cur = I.current()
    live = save_trail([c for c in cur if (c.get("status") or "").lower() == "active"])
    h = pd.read_csv(I.HIST)
    try:
        cur += closed_awaiting({c["symbol"] for c in cur})
    except Exception as e:
        print(f"closed-issue lookup failed: {e}", flush=True)
    try:
        closes = update_closes(h)
    except Exception as e:
        print(f"IPO closes not updated: {e}", flush=True)
        closes = pd.read_csv(CLOSES, dtype={"symbol": str}) if CLOSES.exists() else None
    now = pd.Timestamp.now("Asia/Kolkata")
    cards = []
    for c in cur:
        card = issue_card(c, trail_of(live, c["symbol"]))
        if c.get("listingDate"):
            card["listing"] = c["listingDate"]                 # NSE's announced date beats our T+3 estimate
        card["phase"] = phase(card, now)
        cards.append(card)
    rank = {"open": 0, "closed": 1}
    ongoing = sorted([c for c in cards if c["phase"] != "upcoming"], key=lambda c: (rank[c["phase"]], c.get("end") or ""))
    payload = {"generated": pd.Timestamp.now("UTC").isoformat(), "source": "NSE",
               "ongoing": ongoing, "open": [c for c in ongoing if c["phase"] == "open"],
               "upcoming": [c for c in cards if c["phase"] == "upcoming"],
               "history": history_block(h, closes)}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "IN-ipo.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"IPO: {len(payload['ongoing'])} ongoing ({len(payload['open'])} open), {len(payload['upcoming'])} upcoming, "
          f"{len(payload['history']['recent'])} recently listed", flush=True)
    return payload


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(I.ROOT / "kestrel" / "data"))
    ap.add_argument("--no-history", action="store_true", help="don't fetch newly listed issues")
    a = ap.parse_args()
    build(Path(a.out), not a.no_history)
