"""NSE archive file formats: the bhavcopy (legacy and UDiFF), the daily index file and the symbol-change file, a port of the old
bhavcopy downloader and of the old backtest's symbol links (backtest/links.py nse_links).

URLs, column maps and quirks are those of the old downloader's config block and its parse(): the series kept, the earlier
kept series winning when a symbol trades in two, a two-digit year read as such (seen in the 2020-07-13 file), and the 2007 layout
without ISIN. A file's format is told from its header, so a cached or local file needs no date rule.
"""

import csv
import io
import re
from datetime import date, datetime

import numpy as np
import pandas as pd

from marketdata.core.models import BAR_COLS
from marketdata.providers.nse_common import SERIES_KEEP

ARCHIVE = "https://nsearchives.nseindia.com"
UDIFF_FROM = "2024-07-08"  # the first UDiFF day; the last legacy file is 2024-07-05
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
FORMATS = {
    "legacy": {
        "url": ARCHIVE + "/content/historical/EQUITIES/{yyyy}/{MON}/cm{dd}{MON}{yyyy}bhav.csv.zip",
        "date": ("TIMESTAMP", "%d-%b-%Y"),
        "columns": {
            "symbol": "SYMBOL",
            "series": "SERIES",
            "open": "OPEN",
            "high": "HIGH",
            "low": "LOW",
            "close": "CLOSE",
            "prev_close": "PREVCLOSE",
            "volume": "TOTTRDQTY",
            "value": "TOTTRDVAL",
            "isin": "ISIN",
        },
    },
    "udiff": {
        "url": ARCHIVE + "/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip",
        "date": ("TradDt", "%Y-%m-%d"),
        "columns": {
            "symbol": "TckrSymb",
            "series": "SctySrs",
            "open": "OpnPric",
            "high": "HghPric",
            "low": "LwPric",
            "close": "ClsPric",
            "prev_close": "PrvsClsgPric",
            "volume": "TtlTradgVol",
            "value": "TtlTrfVal",
            "isin": "ISIN",
        },
    },
}
OPTIONAL = ("isin",)  # the 2007 legacy files have no ISIN column
PRICES = ("open", "high", "low", "close", "prev_close", "volume", "value")
INDEX_URL = ARCHIVE + "/content/indices/ind_close_all_{ddmmyyyy}.csv"
INDEX_COLS = {
    "name": "Index Name",
    "date": "Index Date",
    "open": "Open Index Value",
    "high": "High Index Value",
    "low": "Low Index Value",
    "close": "Closing Index Value",
    "change": "Points Change",
    "volume": "Volume",
    "turnover": "Turnover (Rs. Cr.)",
}
CRORE = 1e7  # the index file gives turnover in crores of rupees; bars hold rupees
# NSE's symbol-change file, read as the old backtest read it (its config universe.symbolChange): no header row is relied on, and the
# company name (the first field) may hold commas, so the fields are counted from the end of each line: old symbol, new symbol, the
# date the new symbol applies from (%d-%b-%Y). To be confirmed on Beast (the old code's --probe-symbolchange step was never run).
SYMBOL_CHANGE_URL = ARCHIVE + "/content/equities/symbolchange.csv"
SYMBOL_CHANGE_NAME = "symbolchange.csv"
SYMBOL_CHANGE_FROM_END = {"old": 3, "new": 2, "date": 1}
SYMBOL_CHANGE_DATE = "%d-%b-%Y"
SYMBOL = re.compile(r"[A-Z0-9&._-]{1,20}")  # an NSE trading symbol (M&M, BAJAJ-AUTO, MCDOWELL-N); anything else is not one


def bhav_url(day: str) -> str:
    d = date.fromisoformat(day)
    fmt = FORMATS["udiff" if day >= UDIFF_FROM else "legacy"]
    return fmt["url"].format(yyyy=d.year, dd=f"{d.day:02d}", MON=MONTHS[d.month - 1], yyyymmdd=d.strftime("%Y%m%d"))


def index_url(day: str) -> str:
    return INDEX_URL.format(ddmmyyyy=date.fromisoformat(day).strftime("%d%m%Y"))


def index_file_name(day: str) -> str:
    return index_url(day).rsplit("/", 1)[1]


def parse_symbol_changes(text: bytes) -> pd.DataFrame:
    """old, new, date (ISO) for each line of NSE's symbol-change file that ends in an old symbol, a new symbol and a date
    (SYMBOL_CHANGE_FROM_END, SYMBOL_CHANGE_DATE), as the old backtest's nse_links read it: a header or other line whose date doesn't
    parse is skipped, as is a line whose symbols aren't NSE symbols or name the same symbol twice. Repeated lines are kept once.

    Raises ValueError when no line reads (an empty file too: the real one lists hundreds of renames), so a changed layout or a cut-off
    download fails instead of linking nothing."""
    width = max(SYMBOL_CHANGE_FROM_END.values())
    rows, lines = [], 0
    for line in text.decode("utf-8-sig").splitlines():
        if not line.strip():
            continue
        lines += 1
        parts = [p.strip().strip('"').strip() for p in line.rsplit(",", width)]
        if len(parts) <= width:
            continue
        n = len(parts)
        old, new, when = (parts[n - SYMBOL_CHANGE_FROM_END[k]] for k in ("old", "new", "date"))
        try:
            day = datetime.strptime(when, SYMBOL_CHANGE_DATE).date().isoformat()
        except ValueError:
            continue  # a header-like or malformed line
        if old == new or not (SYMBOL.fullmatch(old) and SYMBOL.fullmatch(new)):
            continue
        rows.append((old, new, day))
    if not rows:
        raise ValueError(f"no line of the symbol-change file ends in old symbol, new symbol, date ({SYMBOL_CHANGE_DATE}): {lines} line(s) read")
    out = pd.DataFrame(rows, columns=["old", "new", "date"], dtype=object)
    return out.drop_duplicates(ignore_index=True)


def _to_iso(dates: pd.Series, fmt: str) -> pd.Series:
    """ISO dates from text; a file that writes the year with two digits is read with %y instead of %Y."""
    try:
        return pd.to_datetime(dates, format=fmt).dt.strftime("%Y-%m-%d")
    except ValueError:
        if "%Y" not in fmt:
            raise
        return pd.to_datetime(dates, format=fmt.replace("%Y", "%y")).dt.strftime("%Y-%m-%d")


INDEX_DATE_FORMATS = ("%d-%m-%Y", "%d/%m/%Y")  # the files' own layout first; some years wrote dd/mm/yyyy
MONTH_FIRST = ("%m-%d-%Y", "%m/%d/%Y")


def _file_date(text: pd.Series, day: str) -> None:
    """Checks that an index file's date column is day (two-digit years too): most files write dd-mm-yyyy, 2014-06-09 and 2015-03-24
    wrote dd/mm/yyyy, and 2023-04-06 wrote 04-06-2023, month first. Month first is read only when the file's date read day first
    falls on a weekend (no session: so not another day's file) or isn't a date. ValueError names the dates as read day first when
    nothing gives day."""
    first = None
    for fmt in INDEX_DATE_FORMATS:
        try:
            dates = set(_to_iso(text, fmt))
        except ValueError:
            continue
        if dates == {day}:
            return
        first = first if first is not None else dates
    if first is None or all(date.fromisoformat(d).weekday() >= 5 for d in first):
        for fmt in MONTH_FIRST:
            try:
                if set(_to_iso(text, fmt)) == {day}:
                    return
            except ValueError:
                continue
    raise ValueError(f"index file for {day} holds dates {sorted(first)[:3] if first else sorted(set(text))[:3]}")


def _numbers(col: pd.Series) -> np.ndarray:
    return pd.to_numeric(col.str.replace(",", "", regex=False), errors="coerce").to_numpy(np.float64)


def _read(text: bytes) -> pd.DataFrame:
    """The file's cells as text. ValueError when a row has fewer cells than the header: the file was cut off, so more may be missing."""
    rows = csv.reader(io.StringIO(text.decode("utf-8-sig")))  # pandas fills a short row's missing cells without a word
    width = len(next(rows, []))
    if short := next((row for row in rows if row and len(row) < width), None):
        raise ValueError(f"cut short: the row {','.join(short)[:60]!r} has {len(short)} of {width} cells")
    df = pd.read_csv(io.BytesIO(text), dtype=str, keep_default_na=False, encoding="utf-8-sig")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def parse_bhav(text: bytes, day: str) -> pd.DataFrame:
    """BAR_COLS plus series and isin for the kept series of one day's bhavcopy, either format (told from the header).

    Raises ValueError naming the columns the format expects but the file lacks, or the dates when the file is for another day."""
    df = _read(text)
    fmt = FORMATS["udiff" if "TckrSymb" in df.columns else "legacy"]
    c, (date_col, date_fmt) = fmt["columns"], fmt["date"]
    want = {**{k: v for k, v in c.items() if k not in OPTIONAL}, "date": date_col}
    missing = [f"{k}={v}" for k, v in want.items() if v not in df.columns]
    if missing:
        raise ValueError(f"columns not found in the file: {', '.join(missing)} (file has {list(df.columns)[:12]})")
    series = df[c["series"]].str.strip()
    df = df.assign(**{c["symbol"]: df[c["symbol"]].str.strip()}, kept_series=series, kept_rank=series.map({s: i for i, s in enumerate(SERIES_KEEP)}))
    df = df[df["kept_rank"].notna()].sort_values("kept_rank", kind="stable")
    df = df.drop_duplicates([c["symbol"], date_col], keep="first").sort_values(c["symbol"], kind="stable")
    dates = _to_iso(df[date_col].str.strip(), date_fmt) if len(df) else pd.Series([], dtype=object)
    if len(df) and set(dates) != {day}:
        raise ValueError(f"file for {day} holds dates {sorted(set(dates))[:3]}")
    out = pd.DataFrame({"symbol": df[c["symbol"]].to_numpy(dtype=object), "date": np.full(len(df), day, dtype=object)})
    for k in PRICES:
        out[k] = _numbers(df[c[k]])
    out["open_interest"] = np.nan
    out["series"] = df["kept_series"].to_numpy(dtype=object)
    isin = df[c["isin"]].str.strip().to_numpy(dtype=object) if c["isin"] in df.columns else np.full(len(df), "", dtype=object)
    out["isin"] = np.where(isin == "", None, isin)
    return out[[*BAR_COLS, "series", "isin"]].reset_index(drop=True)


def parse_index(text: bytes, day: str) -> pd.DataFrame:
    """BAR_COLS for every index in one day's ind_close_all file; symbol is the file's index name. prev_close is close - points change,
    value the turnover in rupees; "-" cells are missing."""
    df = _read(text)
    missing = [v for k, v in INDEX_COLS.items() if k not in ("change", "volume", "turnover") and v not in df.columns]
    if missing:
        raise ValueError(f"columns not found in the index file: {', '.join(missing)} (file has {list(df.columns)[:12]})")
    if len(df):
        _file_date(df[INDEX_COLS["date"]].str.strip(), day)

    def col(key: str) -> np.ndarray:
        name = INDEX_COLS[key]
        return _numbers(df[name]) if name in df.columns else np.full(len(df), np.nan)

    close = col("close")
    return pd.DataFrame(
        {
            "symbol": df[INDEX_COLS["name"]].str.strip().to_numpy(dtype=object),
            "date": np.full(len(df), day, dtype=object),
            "open": col("open"),
            "high": col("high"),
            "low": col("low"),
            "close": close,
            "prev_close": close - col("change"),
            "volume": col("volume"),
            "value": col("turnover") * CRORE,
            "open_interest": np.full(len(df), np.nan),
        }
    )[list(BAR_COLS)]
