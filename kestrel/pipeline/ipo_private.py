"""Private IPO section for the live page: our estimated listing gain (instead of GMP), a range from similar
past IPOs, allotment odds and a plain verdict. Used by claude_live.py; never written to the public site.

  python ipo_private.py            # print the section for the issues open now
"""
from __future__ import annotations

import json

import pandas as pd

import ipo_model as M


def _feat_row(c: dict, mood: float) -> dict:
    """Card from IN-ipo.json (or ipo_data.current()) -> model features."""
    x = c.get("x") or {}
    w = c.get("who") or {}
    row = {"qibX": x.get("qib"), "bniiX": x.get("bnii"), "sniiX": x.get("snii"), "riiX": x.get("rii"), "niiX": None,
           "totX": x.get("tot"), "price": c.get("bandHi"), "type": c.get("type"), "mood": mood}
    l = M._l
    row.update(lqib=l(row["qibX"]), lbnii=l(row["bniiX"]), lsnii=l(row["sniiX"]), lrii=l(row["riiX"]), ltot=l(row["totX"]),
               inst=((w.get("fii") or 0) + (w.get("mf") or 0)) / 100,
               lsize=__import__("math").log(c["sizeCr"]) if c.get("sizeCr") else 0.0,
               lprice=__import__("math").log(c["bandHi"]) if c.get("bandHi") else 0.0,
               ofs=1.0 if (c.get("type") or "").strip() == "Offer for Sale" else 0.0)
    return row


def _mood(d: pd.DataFrame, sme: int, n=10) -> float:
    g = d[(d["sme"] == sme) & d["gain"].notna()].sort_values("listed")["gain"].tail(n)
    return float(g.mean()) if len(g) else 0.0


def verdict(e: dict, c: dict, final: bool) -> tuple[str, str]:
    mid, lo = e["mid"], e["lo"]
    x = c.get("x") or {}
    note = "" if final else "Provisional: bidding is still open and institutions bid mostly on the last afternoon, so this usually rises; it firms up after 5 PM on the closing day."
    if c.get("sme"):
        note = ("SME listings swing more: in testing the typical miss was about twice the mainboard's. " + note).strip()
    if c.get("sme") and (x.get("tot") or 0) < 20:
        return "Skip", "SME with weak demand: thin trading, hard to exit." + (" " + note if note else "")
    if mid >= 25 and lo >= 0:
        return "Apply", ("Strong demand; similar past IPOs mostly listed well above the price. " + note).strip()
    if mid >= 8:
        return "Apply for listing gain", ("Positive estimate, but the range includes small or no gains. Plan to sell on listing day. " + note).strip()
    if mid >= 0:
        return "Optional", ("Small estimated gain; similar IPOs listed flat to slightly up. " + note).strip()
    return "Skip", ("Similar past IPOs mostly listed below the issue price. " + note).strip()


def section(cards: list, hist_path=M.HIST, now: pd.Timestamp | None = None) -> dict:
    d = M.load(hist_path)
    now = now or pd.Timestamp.now("Asia/Kolkata")
    today = str(now.date())
    out = []
    models = {}
    for c in cards:
        sme = int(bool(c.get("sme")))
        x = c.get("x") or {}
        if (x.get("tot") or 0) <= 0:
            out.append({"symbol": c["symbol"], "company": c["company"], "sme": sme, "end": c.get("end"),
                        "listing": c.get("listing"), "status": "waiting", "note": "Bidding hasn't started."})
            continue
        if sme not in models:
            models[sme] = M.Model(d, bool(sme))
        mood = _mood(d, sme)
        e = models[sme].estimate(_feat_row(c, mood))
        last = c.get("end") == today
        final = bool(c.get("end")) and (c["end"] < today or (last and now.hour >= 17))
        v, why = verdict(e, c, final)
        rii = x.get("rii") if not sme else x.get("tot")
        odds = None if not rii else (100.0 if rii <= 1 else round(100 / rii, 1))
        price = c.get("bandHi") or 0
        out.append({"symbol": c["symbol"], "company": c["company"], "sme": sme, "end": c.get("end"), "allot": c.get("allot"),
                    "listing": c.get("listing"), "price": price, "lot": c.get("lot"), "minAmt": c.get("minAmt"),
                    "x": x, "mid": e["mid"], "lo": e["lo"], "hi": e["hi"], "reg": e["reg"],
                    "estPrice": round(price * (1 + e["mid"] / 100), 1) if price else None,
                    # Our GMP: expected listing premium in rupees per share, the way grey-market quotes are given.
                    "gmp": round(price * e["mid"] / 100, 1) if price else None,
                    "gmpLo": round(price * e["lo"] / 100, 1) if price else None,
                    "gmpHi": round(price * e["hi"] / 100, 1) if price else None,
                    "perLot": round((c.get("lot") or 0) * price * e["mid"] / 100) if price else None,
                    "mood": round(mood, 1), "odds": odds, "verdict": v, "why": why, "lastDay": last, "final": final,
                    "similar": {k: e["similar"][k] for k in ("median", "q1", "q3", "neg", "n")},
                    "peers": e["similar"]["peers"][:8]})
    t = pd.Timestamp.now("Asia/Kolkata")
    return {"asOf": t.strftime("%d %b, %H:%M IST"), "at": t.isoformat(timespec="minutes"), "issues": out,
            "backtest": json.loads((M.HIST.parent / "backtest.json").read_text()) if (M.HIST.parent / "backtest.json").exists() else None}


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else str(M.HIST.parents[2] / "kestrel" / "data" / "IN-ipo.json")
    j = json.loads(open(path).read())
    s = section(j["open"])
    for i in s["issues"]:
        print(i["symbol"], i.get("verdict"), i.get("mid"), (i.get("lo"), i.get("hi")), i.get("odds"), i.get("why", "")[:80])
