"""Save a gzipped copy of each day's published data into archive/ (run by kestrel-archive.yml).

archive/market/<session date>/   the site's daily stock data, sectors, indices, US list, mutual fund holdings
archive/market/<date>/IN-closes  250-day closes, saved on the first session of each month only (it repeats)
archive/amfi/<NAV date>.txt.gz    AMFI's NAV for every mutual fund scheme that day

Existing files are never overwritten, so a re-run can't replace history with a worse copy.
"""
import argparse
import datetime as dt
import gzip
import json
import re
from pathlib import Path

import requests

DAILY = ["IN-daily", "IN-weekly", "IN-sectors", "IN-sectoridx", "US-daily", "US-weekly",
         "IN-mf", "IN-mf-detail", "IN-mf-funds", "IN-mf-amc"]
UA = {"User-Agent": "kestrel-screener/1.0"}


def get(url):
    r = requests.get(url, headers=UA, timeout=120)
    r.raise_for_status()
    return r.content


def save(path: Path, data: bytes):
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(data, 9))
    print("saved", path, f"{len(data) // 1024} KB")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True)
    ap.add_argument("--out", default="archive")
    a = ap.parse_args()
    out = Path(a.out)

    daily = get(f"{a.site}/data/IN-daily.json")
    session = json.loads(daily).get("session") or dt.date.today().isoformat()
    day = out / "market" / session
    save(day / "IN-daily.json.gz", daily)
    for name in DAILY[1:]:
        try:
            save(day / f"{name}.json.gz", get(f"{a.site}/data/{name}.json"))
        except requests.RequestException as e:
            print("skip", name, e)
    month = session[:7]
    if not any(p.name.startswith(month) and (p / "IN-closes.json.gz").exists() for p in (out / "market").glob("*")):
        try:
            save(day / "IN-closes.json.gz", get(f"{a.site}/data/IN-closes.json"))
        except requests.RequestException as e:
            print("skip closes", e)

    try:
        nav = get("https://portal.amfiindia.com/spages/NAVAll.txt")
        dates = re.findall(rb";(\d{2}-[A-Za-z]{3}-\d{4})\s*$", nav[:400000], re.M)
        if dates:
            d = max(dt.datetime.strptime(x.decode(), "%d-%b-%Y").date() for x in dates)
            save(out / "amfi" / f"{d.isoformat()}.txt.gz", nav)
    except requests.RequestException as e:
        print("skip AMFI", e)


if __name__ == "__main__":
    main()
