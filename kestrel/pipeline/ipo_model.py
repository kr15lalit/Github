"""Estimated listing gain for IPOs, from official NSE subscription data (no grey-market prices).

Two views, both trained only on IPOs that had listed before the one being estimated:
  - similar(): the past IPOs most like this one (same board, similar demand mix and size) and how they
    actually listed: median and middle-half range. Easy to explain and check.
  - Ridge regression on the same features, for a point estimate.

Features: log demand multiples for QIB, big NII, small NII and retail; how much of the QIB demand came
from foreign institutions and mutual funds; issue size; whether the issue is only promoters selling;
and the mood of the market for IPOs (average listing gain of the previous 10 listings on that board).

  python ipo_model.py              # walk-forward backtest report
"""
from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd

from ipo_data import HIST

FEATS = ["lqib", "lbnii", "lsnii", "lrii", "inst", "lsize", "ofs", "mood", "lprice"]
FEATS_SME = ["ltot", "lsize", "mood"]


def _l(x):
    return math.log1p(max(0.0, float(x))) if x is not None and x == x else 0.0


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    # The target is the listing-day OPENING price vs the issue price: that is what GMP quotes and when most
    # allottees sell. The close is kept as gainClose for reference.
    d["gainClose"] = (d["lClose"] / d["price"] - 1) * 100
    d["gainOpen"] = (d["lOpen"] / d["price"] - 1) * 100
    d["gain"] = d["gainOpen"]
    tot = d["totX"].where(d["totX"] > 0, d["allBids"] / d["totOff"].where(d["totOff"] > 0))
    d["ltot"] = tot.map(_l)
    d["lqib"], d["lbnii"], d["lsnii"], d["lrii"] = (d[c].map(_l) for c in ("qibX", "bniiX", "sniiX", "riiX"))
    # NII wasn't split into big and small before 2022 on some issues: fall back to the NII total.
    d.loc[d["lbnii"] == 0, "lbnii"] = d["niiX"].map(_l)
    d.loc[d["lsnii"] == 0, "lsnii"] = d["niiX"].map(_l)
    qb = d["qibBid"].where(d["qibBid"] > 0)
    d["inst"] = ((d["fiiBid"].fillna(0) + d["mfBid"].fillna(0)) / qb).clip(0, 1).fillna(0)
    shares = d["totOff"].where(d["totOff"] > 0, d.get("issueShares"))
    d["sizeCr"] = d["price"] * shares / 1e7
    d["lsize"] = d["sizeCr"].map(lambda v: math.log(v) if v and v == v and v > 0 else 0.0)
    d["lprice"] = d["price"].map(lambda v: math.log(v) if v and v == v and v > 0 else 0.0)
    d["ofs"] = d["type"].fillna("").str.strip().eq("Offer for Sale").astype(float)
    return d


def add_mood(d: pd.DataFrame, n=10) -> pd.DataFrame:
    """Average listing gain of the previous n listings on the same board, known before this issue closed."""
    d = d.sort_values("end").copy()
    moods = []
    for _, r in d.iterrows():
        prev = d[(d["sme"] == r["sme"]) & (d["listed"] < r["end"]) & d["gain"].notna()].sort_values("listed").tail(n)
        moods.append(float(prev["gain"].mean()) if len(prev) >= 3 else 0.0)
    d["mood"] = moods
    return d


def load(path=HIST) -> pd.DataFrame:
    d = prepare(pd.read_csv(path))
    d = d[d["price"] > 0]
    return add_mood(d)


def _xy(d, feats):
    X = d[feats].astype(float).values
    return X


PARAMS_FILE = HIST.parent / "backtest.json"
DEFAULT = {"lam": 3.0, "w": 0.5}


def params(sme: bool) -> dict:
    """Settings chosen by the last self-tuning run (see tune()), else the defaults."""
    try:
        p = json.loads(PARAMS_FILE.read_text())["params"]["sme" if sme else "main"]
        return {"lam": float(p["lam"]), "w": float(p["w"])}
    except Exception:
        return dict(DEFAULT)


class Model:
    def __init__(self, train: pd.DataFrame, sme: bool, lam=None, w=None):
        p = params(sme)
        lam = p["lam"] if lam is None else lam
        self.w = p["w"] if w is None else w
        self.sme = sme
        self.feats = FEATS_SME if sme else FEATS
        t = train[(train["sme"] == int(sme)) & train["gain"].notna()]
        t = t[t["gain"].between(-60, 400)]
        self.train = t
        X = _xy(t, self.feats)
        self.mu, self.sd = X.mean(0), X.std(0) + 1e-9
        Z = (X - self.mu) / self.sd
        y = t["gain"].values
        self.ym = y.mean()
        A = Z.T @ Z + lam * np.eye(Z.shape[1])
        self.coef = np.linalg.solve(A, Z.T @ (y - self.ym))
        self.Z = Z

    def predict(self, row: dict) -> float:
        z = (np.array([float(row.get(f) or 0) for f in self.feats]) - self.mu) / self.sd
        return float(z @ self.coef + self.ym)

    def similar(self, row: dict, k=15):
        z = (np.array([float(row.get(f) or 0) for f in self.feats]) - self.mu) / self.sd
        dist = np.sqrt(((self.Z - z) ** 2).sum(1))
        idx = np.argsort(dist)[:k]
        s = self.train.iloc[idx]
        g = s["gain"].values
        return {"median": float(np.median(g)), "q1": float(np.percentile(g, 25)), "q3": float(np.percentile(g, 75)),
                "neg": int((g < 0).sum()), "n": int(len(g)),
                "peers": [{"symbol": r["symbol"], "company": r["company"], "listed": r["listed"],
                           "gain": round(float(r["gain"]), 1), "qibX": _r(r.get("qibX")), "totX": _r(r.get("totX"))}
                          for _, r in s.iterrows()]}

    def estimate(self, row: dict) -> dict:
        sim = self.similar(row)
        pt = self.predict(row)
        # Blend: the regression and the neighbours' median (weight tuned on recent listings), range from the neighbours.
        mid = self.w * pt + (1 - self.w) * sim["median"]
        return {"mid": round(mid, 1), "reg": round(pt, 1), "lo": round(sim["q1"], 1), "hi": round(sim["q3"], 1),
                "similar": sim}


def _r(x, d=1):
    try:
        return round(float(x), d) if x == x else None
    except (TypeError, ValueError):
        return None


def walk(d: pd.DataFrame, sme: bool, start="2024-07-01", lam=None):
    """Walk forward: each IPO estimated by a model trained only on IPOs that listed before it closed."""
    rows = d[(d["sme"] == int(sme)) & d["gain"].notna() & (d["end"] >= start)].sort_values("end")
    out = []
    for _, r in rows.iterrows():
        past = d[d["listed"] < r["end"]]
        if (past["sme"] == int(sme)).sum() < 40:
            continue
        m = Model(past, sme, lam=lam, w=0.5)
        sim = m.similar(r.to_dict())
        out.append({"symbol": r["symbol"], "end": r["end"], "actual": r["gain"], "reg": m.predict(r.to_dict()),
                    "med": sim["median"], "lo": sim["q1"], "hi": sim["q3"], "mood": r["mood"]})
    return pd.DataFrame(out)


def score(b: pd.DataFrame, w: float) -> dict:
    if b.empty:
        return {}
    est = w * b["reg"] + (1 - w) * b["med"]
    err = (est - b["actual"]).abs()
    return {"n": len(b), "mae": round(float(err.mean()), 1), "medae": round(float(err.median()), 1),
            "naiveMae": round(float((b["mood"] - b["actual"]).abs().mean()), 1),
            "corr": round(float(np.corrcoef(est, b["actual"])[0, 1]), 2),
            "dirHit": round(float(((est > 0) == (b["actual"] > 0)).mean() * 100), 0),
            "inRange": round(float(((b["actual"] >= b["lo"]) & (b["actual"] <= b["hi"])).mean() * 100), 0)}


def backtest(d: pd.DataFrame, sme: bool, start="2024-07-01"):
    p = params(sme)
    b = walk(d, sme, start, p["lam"])
    return b, score(b, p["w"])


def tune(d: pd.DataFrame, sme: bool, start="2024-07-01", recent_days=365):
    """Self-tuning: pick the settings that predicted the last year's listings best, then report the full test."""
    cut = (pd.Timestamp.now() - pd.Timedelta(days=recent_days)).strftime("%Y-%m-%d")
    best = None
    for lam in (1.0, 3.0, 10.0, 30.0):
        b = walk(d, sme, start, lam)
        rec = b[b["end"] >= cut]
        for w in (0.0, 0.25, 0.5, 0.75, 1.0):
            m = score(rec, w).get("mae", 1e9)
            if best is None or m < best[0]:
                best = (m, lam, w, b)
    _, lam, w, b = best
    return {"lam": lam, "w": w}, score(b, w), score(b[b["end"] >= cut], w)


if __name__ == "__main__":
    d = load()
    print(f"{len(d)} IPOs, {d['gain'].notna().sum()} with listing prices")
    out = {"asOf": pd.Timestamp.now("Asia/Kolkata").strftime("%Y-%m-%d"), "params": {}, "lastYear": {}}
    for sme in (False, True):
        k = "sme" if sme else "main"
        p, st, last = tune(d, sme)
        print("SME" if sme else "Mainboard", p, st, "last 12 months:", last)
        out["params"][k], out[k], out["lastYear"][k] = p, st, last
    PARAMS_FILE.write_text(json.dumps(out, indent=1))
