"""NSE sector and theme indices from NSE's free end-of-day index file.

NSE publishes one CSV per trading day (ind_close_all_DDMMYYYY.csv) with open, high, low, close, volume,
P/E, P/B and dividend yield for every Nifty index. This module keeps a compact history of the indices we
use in archive/indices/nse_indices.csv.gz, fills in any missing days, and hands back one daily
frame per index. It's the source for the Sectors page because Yahoo has no history for most theme indices.

  python nse_indices.py            # fill in missing days (about 25 months on first run)
"""
from __future__ import annotations

import argparse
import io
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import requests

# Kept under archive/ (outside kestrel/) so saving it doesn't trigger a site redeploy.
STATE = Path(__file__).resolve().parents[2] / "archive" / "indices" / "nse_indices.csv.gz"
URLS = ["https://nsearchives.nseindia.com/content/indices/ind_close_all_{d}.csv",
        "https://archives.nseindia.com/content/indices/ind_close_all_{d}.csv"]
HEAD = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Accept": "text/csv,*/*"}
BENCH, BENCH50 = "Nifty 500", "Nifty 50"

# (NSE name, short label, kind, Yahoo symbol for intraday quotes or None).
# kind "sector" = broad sector indices; "theme" = thematic and narrower industry indices.
INDICES = [
    ("Nifty Bank", "Bank", "sector", "^NSEBANK"),
    ("Nifty Private Bank", "Private Bank", "sector", "NIFTY_PVT_BANK.NS"),
    ("Nifty PSU Bank", "PSU Bank", "sector", "^CNXPSUBANK"),
    ("Nifty Financial Services", "Financial Services", "sector", "NIFTY_FIN_SERVICE.NS"),
    ("Nifty IT", "IT", "sector", "^CNXIT"),
    ("Nifty Pharma", "Pharma", "sector", "^CNXPHARMA"),
    ("Nifty Healthcare Index", "Healthcare", "sector", "NIFTY_HEALTHCARE.NS"),
    ("Nifty Auto", "Auto", "sector", "^CNXAUTO"),
    ("Nifty FMCG", "FMCG", "sector", "^CNXFMCG"),
    ("Nifty India Consumption", "Consumption", "sector", "^CNXCONSUM"),
    ("Nifty Consumer Durables", "Consumer Durables", "sector", "NIFTY_CONSR_DURBL.NS"),
    ("Nifty Metal", "Metal", "sector", "^CNXMETAL"),
    ("Nifty Realty", "Realty", "sector", "^CNXREALTY"),
    ("Nifty Energy", "Energy", "sector", "^CNXENERGY"),
    ("Nifty Oil & Gas", "Oil & Gas", "sector", "NIFTY_OIL_AND_GAS.NS"),
    ("Nifty Infrastructure", "Infrastructure", "sector", "^CNXINFRA"),
    ("Nifty Media", "Media", "sector", "^CNXMEDIA"),
    ("Nifty Chemicals", "Chemicals", "sector", "NIFTY_CHEMICALS.NS"),
    ("Nifty Capital Goods", "Capital Goods", "sector", None),
    ("Nifty Telecommunications", "Telecom", "sector", None),
    ("Nifty Capital Markets", "Capital Markets", "theme", "NIFTY_CAPITAL_MKT.NS"),
    ("Nifty India Defence", "Defence", "theme", "NIFTY_IND_DEFENCE.NS"),
    ("Nifty India Railways PSU", "Railways PSU", "theme", None),
    ("Nifty PSE", "PSE", "theme", "^CNXPSE"),
    ("Nifty CPSE", "CPSE", "theme", "NIFTY_CPSE.NS"),
    ("Nifty MNC", "MNC", "theme", "^CNXMNC"),
    ("Nifty Services Sector", "Services", "theme", "^CNXSERVICE"),
    ("Nifty Commodities", "Commodities", "theme", "^CNXCMDT"),
    ("Nifty EV & New Age Automotive", "EV & New Age Auto", "theme", "NIFTY_EV.NS"),
    ("Nifty Mobility", "Mobility", "theme", "NIFTY_MOBILITY.NS"),
    ("Nifty Housing", "Housing", "theme", "NIFTY_HOUSING.NS"),
    ("Nifty Transportation & Logistics", "Transport & Logistics", "theme", "NIFTY_TRANS_LOGIS.NS"),
    ("Nifty India Digital", "Digital", "theme", "NIFTY_IND_DIGITAL.NS"),
    ("Nifty India Internet", "Internet", "theme", None),
    ("Nifty India Tourism", "Tourism", "theme", "NIFTY_IND_TOURISM.NS"),
    ("Nifty India Manufacturing", "Manufacturing", "theme", None),
    ("Nifty Power", "Power", "theme", None),
    ("Nifty Cement", "Cement", "theme", None),
    ("Nifty Construction", "Construction", "theme", None),
    ("Nifty Hospitals", "Hospitals", "theme", None),
    ("Nifty Insurance", "Insurance", "theme", None),
    ("Nifty NBFC", "NBFC", "theme", None),
    ("Nifty Retail", "Retail", "theme", None),
    ("Nifty Rural", "Rural", "theme", None),
]
KEEP = {n for n, *_ in INDICES} | {BENCH, BENCH50}
COLS = ["date", "name", "o", "h", "l", "c", "v", "pe", "pb", "dy"]


def _num(s):
    return pd.to_numeric(s.astype(str).str.strip().replace({"-": None, "": None}), errors="coerce")


def fetch_day(day: pd.Timestamp, session=None) -> pd.DataFrame | None:
    """One day's file for our indices, or None if NSE has none (holiday) or can't be reached."""
    s = session or requests
    for url in URLS:
        try:
            r = s.get(url.format(d=day.strftime("%d%m%Y")), headers=HEAD, timeout=20)
        except requests.RequestException:
            continue
        if r.status_code == 404:
            return None
        if r.status_code != 200 or not r.text.startswith("Index Name"):
            continue
        df = pd.read_csv(io.StringIO(r.text))
        df.columns = [c.strip() for c in df.columns]
        df["Index Name"] = df["Index Name"].str.strip()
        df = df[df["Index Name"].isin(KEEP)]
        out = pd.DataFrame({
            "date": day.strftime("%Y-%m-%d"), "name": df["Index Name"],
            "o": _num(df["Open Index Value"]), "h": _num(df["High Index Value"]), "l": _num(df["Low Index Value"]),
            "c": _num(df["Closing Index Value"]), "v": _num(df["Volume"]),
            "pe": _num(df["P/E"]), "pb": _num(df["P/B"]), "dy": _num(df["Div Yield"])})
        return out.dropna(subset=["c"])
    raise ConnectionError("NSE index file unreachable")


def load() -> pd.DataFrame:
    if STATE.exists():
        return pd.read_csv(STATE, dtype={"date": str})
    return pd.DataFrame(columns=COLS)


def update(months=25, max_days=None, workers=4) -> pd.DataFrame:
    """Add any missing trading days up to today (IST). Returns the full history."""
    hist = load()
    today = pd.Timestamp.now("Asia/Kolkata").normalize().tz_localize(None)
    start = (pd.Timestamp(hist["date"].max()) + pd.Timedelta(days=1)) if len(hist) else today - pd.DateOffset(months=months)
    have_names = set(hist["name"]) if len(hist) else set()
    missing = sorted(KEEP - have_names) if len(hist) else []
    days = [d for d in pd.date_range(start, today) if d.weekday() < 5]
    if max_days:
        days = days[-max_days:]
    got = []
    if days:
        sess = requests.Session()
        with ThreadPoolExecutor(workers) as ex:
            for df in ex.map(lambda d: _safe(fetch_day, d, sess), days):
                if df is not None and len(df):
                    got.append(df)
    if missing:
        # An index added to INDICES later: refetch its history from the full window (cheap: same files).
        print(f"NSE indices: backfilling {len(missing)} newly added indices", flush=True)
        back = [d for d in pd.date_range(today - pd.DateOffset(months=months), start - pd.Timedelta(days=1)) if d.weekday() < 5]
        sess = requests.Session()
        with ThreadPoolExecutor(workers) as ex:
            for df in ex.map(lambda d: _safe(fetch_day, d, sess), back):
                if df is not None and len(df):
                    got.append(df[df["name"].isin(missing)])
    if got:
        hist = pd.concat([hist] + got, ignore_index=True).drop_duplicates(["date", "name"], keep="last")
        cut = (today - pd.DateOffset(months=months + 1)).strftime("%Y-%m-%d")
        hist = hist[hist["date"] >= cut].sort_values(["name", "date"])
        STATE.parent.mkdir(parents=True, exist_ok=True)
        hist.to_csv(STATE, index=False, compression="gzip")
    print(f"NSE indices: {len(got)} new day files, {hist['date'].nunique() if len(hist) else 0} days stored, "
          f"last {hist['date'].max() if len(hist) else '-'}", flush=True)
    return hist


def _safe(fn, *a):
    for i in range(3):
        try:
            return fn(*a)
        except ConnectionError:
            time.sleep(2 + 3 * i)
    return None


def frames(hist: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Index name -> daily frame with Open, High, Low, Close, Volume, pe, pb, dy (date index)."""
    out = {}
    for name, g in hist.groupby("name"):
        g = g.sort_values("date")
        df = pd.DataFrame({"Open": g["o"].values, "High": g["h"].values, "Low": g["l"].values, "Close": g["c"].values,
                           "Volume": g["v"].fillna(0).values, "pe": g["pe"].values, "pb": g["pb"].values,
                           "dy": g["dy"].values}, index=pd.to_datetime(g["date"].values))
        # NSE leaves open/high/low blank for some indices on some days: fall back to the close.
        for k in ("Open", "High", "Low"):
            df[k] = df[k].fillna(df["Close"])
        out[name] = df
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=25)
    a = ap.parse_args()
    update(a.months)
