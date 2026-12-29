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
    d["gain"] = (d["lClose"] / d["price"] - 1) * 100
    d["gainOpen"] = (d["lOpen"] / d["price"] - 1) * 100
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


class Model:
    def __init__(self, train: pd.DataFrame, sme: bool, lam=3.0):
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
        self.w = np.linalg.solve(A, Z.T @ (y - self.ym))
        self.Z = Z
        self.resid = np.abs(y - (Z @ self.w + self.ym))

    def predict(self, row: dict) -> float:
        z = (np.array([float(row.get(f) or 0) for f in self.feats]) - self.mu) / self.sd
        return float(z @ self.w + self.ym)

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
        # Blend: the regression and the neighbours' median, then a range from the neighbours.
        mid = 0.5 * pt + 0.5 * sim["median"]
        return {"mid": round(mid, 1), "reg": round(pt, 1), "lo": round(sim["q1"], 1), "hi": round(sim["q3"], 1),
                "similar": sim}


def _r(x, d=1):
    try:
        return round(float(x), d) if x == x else None
    except (TypeError, ValueError):
        return None


def backtest(d: pd.DataFrame, sme: bool, start="2024-07-01"):
    """Walk forward: estimate each IPO with a model trained only on IPOs listed before it closed."""
    rows = d[(d["sme"] == int(sme)) & d["gain"].notna() & (d["end"] >= start)].sort_values("end")
    out = []
    for _, r in rows.iterrows():
        past = d[d["listed"] < r["end"]]
        if (past["sme"] == int(sme)).sum() < 40:
            continue
        m = Model(past, sme)
        e = m.estimate(r.to_dict())
        out.append({"symbol": r["symbol"], "end": r["end"], "actual": r["gain"], "est": e["mid"], "lo": e["lo"],
                    "hi": e["hi"], "mood": r["mood"]})
    b = pd.DataFrame(out)
    if b.empty:
        return b, {}
    err = (b["est"] - b["actual"]).abs()
    naive = (b["mood"] - b["actual"]).abs()
    stats = {"n": len(b), "mae": round(float(err.mean()), 1), "medae": round(float(err.median()), 1),
             "naiveMae": round(float(naive.mean()), 1),
             "corr": round(float(np.corrcoef(b["est"], b["actual"])[0, 1]), 2),
             "dirHit": round(float(((b["est"] > 0) == (b["actual"] > 0)).mean() * 100), 0),
             "inRange": round(float(((b["actual"] >= b["lo"]) & (b["actual"] <= b["hi"])).mean() * 100), 0)}
    return b, stats


if __name__ == "__main__":
    d = load()
    print(f"{len(d)} IPOs, {d['gain'].notna().sum()} with listing prices")
    out = {"asOf": pd.Timestamp.now("Asia/Kolkata").strftime("%Y-%m-%d")}
    for sme in (False, True):
        b, st = backtest(d, sme)
        print("SME" if sme else "Mainboard", st)
        out["sme" if sme else "main"] = st
    (HIST.parent / "backtest.json").write_text(json.dumps(out, indent=1))
