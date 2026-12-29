"""Parse SEBI-format monthly mutual fund portfolio workbooks into equity holdings.

Every fund house publishes one workbook a month (sometimes a zip of workbooks) with a sheet per
scheme. Layouts differ in details, but each scheme sheet has a header row naming the ISIN,
the quantity and the share of the scheme's assets. This module finds that header on each sheet
and returns the listed Indian equity rows.
"""
from __future__ import annotations

import io
import re
import zipfile

import pandas as pd

EQ_ISIN = re.compile(r"^INE[0-9A-Z]{4}01[0-9A-Z]{3}$")  # INE + issuer(4) + 01 (equity shares) + serial(2) + check digit
PASSIVE = re.compile(r"(?:etf|bees)\b|\b(index|nifty|sensex|bse ?\d|fund of funds?|fof|arbitrage|exchange traded|nasdaq|s&p|"
                     r"gold|silver|overnight|liquid|gilt|money market|debt|bond|income|credit|duration|treasury|"
                     r"psu bond|banking (?:&|and) psu|floater|fixed maturity|fmp|interval|capital protection|sif)\b", re.I)


def _clean(x) -> str:
    return re.sub(r"\s+", " ", str(x)).strip() if x is not None and x == x else ""


def _num(x):
    if x is None or (isinstance(x, float) and x != x):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = re.sub(r"[,\s%$]", "", str(x))
    try:
        return float(s)
    except ValueError:
        return None


NOT_TITLE = re.compile(r"asset management|investment manager|registered office|\bcin\b|e-?mail|www\.|portfolio statement|statement of|"
                       r"back to index|^\(|^an? open|as on|^name of|^sr\.? ?no|^isin$|^index$|limited$|ltd\.?$|mutual fund$", re.I)


def _scheme_name(df: pd.DataFrame, header_row: int, sheet: str) -> str:
    """The scheme name sits in a 'Scheme Name' cell above the table header, or is the first title-like line."""
    titles = []
    for r in range(0, min(header_row, 14)):
        cells = [_clean(c) for c in df.iloc[r].tolist() if _clean(c)]
        for i, c in enumerate(cells):
            if re.search(r"scheme\s*name|name of (the )?scheme", c, re.I):
                rest = re.sub(r".*?(scheme\s*name|name of (the )?scheme)\s*:?\s*", "", c, flags=re.I).strip(" :-")
                if len(rest) > 3:
                    return rest
                if i + 1 < len(cells):
                    return cells[i + 1]
            if len(c) > 6 and not NOT_TITLE.search(c) and re.search(r"[a-z]", c, re.I) and not re.fullmatch(r"[A-Z0-9]{2,8}", c):
                titles.append(c)
    for t in titles:
        if re.search(r"\b(fund|plan|scheme|etf|portfolio|fof)\b", t, re.I):
            return t
    return titles[0] if titles else sheet


def parse_sheet(df: pd.DataFrame, sheet: str):
    """Returns (scheme_name, [ {isin, name, qty, pct, value} ]) or None if the sheet has no equity table."""
    header = cols = None
    for r in range(min(len(df), 40)):
        row = [_clean(c).lower() for c in df.iloc[r].tolist()]
        isin = next((i for i, c in enumerate(row) if c == "isin" or c.startswith("isin")), None)
        qty = next((i for i, c in enumerate(row) if "quantity" in c or c in ("qty", "no. of shares", "shares")), None)
        pct = next((i for i, c in enumerate(row) if re.search(r"% ?(to|of)? ?(the )?(net assets?|aum|nav|net asset value)|% to aum|% of aum|% to nav|% of nav|% to net", c)), None)
        if isin is not None and qty is not None:
            name = next((i for i, c in enumerate(row) if re.search(r"name of (the )?instrument|instrument|issuer|security|company|name", c) and i != isin), 0)
            val = next((i for i, c in enumerate(row) if "market" in c and "value" in c or "fair value" in c), None)
            header, cols = r, (name, isin, qty, pct, val)
            break
    if header is None:
        return None
    name_c, isin_c, qty_c, pct_c, val_c = cols
    rows = []
    for r in range(header + 1, len(df)):
        vals = df.iloc[r].tolist()
        isin = _clean(vals[isin_c]).upper() if isin_c < len(vals) else ""
        if not EQ_ISIN.match(isin):
            continue
        qty = _num(vals[qty_c]) if qty_c < len(vals) else None
        if not qty or qty <= 0:
            continue
        rows.append({"isin": isin, "name": _clean(vals[name_c]) if name_c < len(vals) else "",
                     "qty": qty, "pct": _num(vals[pct_c]) if pct_c is not None and pct_c < len(vals) else None,
                     "value": _num(vals[val_c]) if val_c is not None and val_c < len(vals) else None})
    if not rows:
        return None
    # some files state % as a fraction (0.0889) rather than a percent (8.89)
    pcts = [x["pct"] for x in rows if x["pct"] is not None]
    if pcts and max(pcts) <= 1.0 and sum(pcts) <= 1.5:
        for x in rows:
            if x["pct"] is not None:
                x["pct"] = x["pct"] * 100
    return clean_scheme(_scheme_name(df, header, sheet)), rows


def parse_workbook(content: bytes, fname: str = ""):
    """Yields (scheme_name, rows) for each scheme sheet in an .xls/.xlsx (or a .zip of them)."""
    if content[:2] == b"PK" and (fname.lower().endswith(".zip") or not _is_xlsx(content)):
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            for n in z.namelist():
                if n.lower().endswith((".xls", ".xlsx", ".xlsm")):
                    yield from parse_workbook(z.read(n), n)
        return
    engine = "openpyxl" if content[:2] == b"PK" else "xlrd"
    try:
        sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None, engine=engine, dtype=object)
    except Exception as e:
        raise ValueError(f"unreadable workbook {fname}: {e}")
    for sheet, df in sheets.items():
        res = parse_sheet(df, str(sheet))
        if res:
            yield res


def _is_xlsx(content: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            return any(n.startswith("xl/") for n in z.namelist())
    except zipfile.BadZipFile:
        return False


def clean_scheme(name: str) -> str:
    """Drop bracketed descriptions ('(An open ended equity scheme ...)', '(Erstwhile known as ...)')."""
    n = re.sub(r"\s+", " ", name or "").strip()
    n = re.sub(r"^[A-Z]{1,4}\d{1,3}\s*[-:]\s*", "", n)  # 'IB01-Groww Large Cap Fund'
    m = re.search(r"\s*\((?=\s*(an?\s|open|erstwhile|formerly|earlier|ex[:\s.]|investing|replicating|the\s))", n, re.I)
    if m:
        n = n[:m.start()]
    n = n.strip(" -:)")
    n = re.sub(r"\bPgim\b", "PGIM", n)
    ACR = {"ELSS", "ETF", "MNC", "PSU", "ESG", "FOF", "BSE", "TIGER", "PGIM", "HDFC", "ICICI", "BFSI", "SBI", "DSP", "UTI", "LIC", "HSBC"}
    if not n.isupper():  # mixed case with a shouted word: 'Bank Of India Multi Cap FUND'
        n = re.sub(r"\b[A-Z]{3,}\b", lambda m: m.group(0) if m.group(0) in ACR else m.group(0).title(), n)
    n = re.sub(r"\bOf\b", "of", n) if re.match(r"Bank Of India", n) else n
    for w in ACR:
        n = re.sub(rf"\b{w.title()}\b", w, n)
    if n.isupper():
        n = n.title()
        for w in ("ELSS", "ETF", "MNC", "PSU", "IT", "ESG", "FOF", "BSE", "TIGER", "PGIM", "JM", "SBI", "DSP", "HDFC", "ICICI", "UTI", "LIC", "NJ", "HSBC", "BOI", "BFSI"):
            n = re.sub(rf"\b{w.title()}\b", w, n)
    return n or (name or "").strip()


def is_active_equity(scheme: str) -> bool:
    return not PASSIVE.search(clean_scheme(scheme))
