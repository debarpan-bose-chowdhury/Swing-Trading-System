"""NSE website: listings (EQUITY_L.csv), market caps (the PR zip's mcap file), holidays, surveillance lists and corporate actions.

Ported from app.metadata.data_source (EQUITY_L, the daily-reports lookup of "Bhavcopy (PR)(zip)", the mcap parser),
app.market.calendar_sync.parse_year (holiday master, CM only, a trailing * marks a special session) and app.risk.surveil (the four
lists and their columns as risk.json surveillance.sources gives them). The corporate-actions API has no code in the repo to port:
its parser follows the API's known answer and is unconfirmed until Beast (Task 20). Every request goes through the HttpClient.
"""

import io
import json
import logging
import re
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.models import CAP_COLS, SURV_COLS, Action, Instrument, SourceLimits
from marketdata.errors import SourceError
from marketdata.providers.nse_common import SERIES_KEEP, csv_rows, not_published, number, unzip

log = logging.getLogger(__name__)

SITE = "https://www.nseindia.com"
ARCHIVE = "https://nsearchives.nseindia.com"
EQUITY_L = ARCHIVE + "/content/equities/EQUITY_L.csv"
DAILY_REPORTS = SITE + "/api/daily-reports?key=CM"
HOLIDAYS = SITE + "/api/holiday-master?type=trading&year={year}"
CORPORATE_ACTIONS = SITE + "/api/corporates-corporateActions?index=equities&from_date={start}&to_date={end}"
# list -> (url, symbol column, value column, filter column, allowed values), as risk.json surveillance.sources has them
LISTS = {
    "ASM": (SITE + "/api/reportASM?csv=true", "SYMBOL", "ASM STAGE", None, ()),
    "GSM": (SITE + "/api/reportGSM?csv=true", "SYMBOL", "GSM STAGE", None, ()),
    "T2T": (ARCHIVE + "/content/equities/series_change.csv", "Symbol", "To Series", "To Series", ("BE", "BZ")),
    "BAND": (ARCHIVE + "/content/equities/sec_list.csv", "Symbol", "Band", None, ()),
}
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
_AMOUNT = re.compile(r"\b(?:rs|re|inr)\b\.?[\s\-:/]*(\d+(?:\.\d+)?)", re.I)
_FROM_TO = re.compile(r"from\s*(?:rs|re|inr)?\.?\s*(\d+(?:\.\d+)?).*?\bto\s*(?:rs|re|inr)?\.?\s*(\d+(?:\.\d+)?)", re.I)
_BONUS = re.compile(r"bonus\D*?(\d+)\s*:\s*(\d+)", re.I)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")


class NseSite:
    """The NSE website source. calendar and now() serve the market-cap NotPublished rule (the reports API names one day's file)."""

    name = "nse_site"
    credentials: tuple[str, ...] = ()

    def __init__(self, http, *, calendar: Calendar | None = None, now: Callable[[], datetime] | None = None, limits: SourceLimits | None = None):
        self.http = http
        self.calendar = calendar or Calendar({})
        self.limits = limits or SourceLimits(calls_per_second=1.0)
        self.failed: list[str] = []  # the surveillance lists the last lists() call could not get
        self._now = now

    # --- Instruments ---------------------------------------------------------------------------------------------
    def instruments(self, as_of: str) -> list[Instrument]:
        """Kept-series stocks from EQUITY_L.csv listed on or before as_of (the file lists today's securities only)."""
        out, seen = [], set()
        for row in self._csv(EQUITY_L):
            symbol, series = row.get("SYMBOL", ""), row.get("SERIES", "")
            listed = _date(row.get("DATE OF LISTING", ""), "%d-%b-%Y")
            if not symbol or series not in SERIES_KEEP or symbol in seen or (listed is not None and listed > as_of):
                continue
            seen.add(symbol)
            out.append(
                Instrument(
                    symbol=symbol,
                    kind="equity",
                    segment="CM",
                    isin=row.get("ISIN NUMBER") or None,
                    series=series,
                    name=row.get("NAME OF COMPANY") or None,
                    listed=listed,
                )
            )
        return out

    # --- MarketCaps ----------------------------------------------------------------------------------------------
    def caps(self, day: str) -> pd.DataFrame:
        """CAP_COLS from the mcap file in the "Bhavcopy (PR)(zip)" the daily-reports API names. A file for another day is NotPublished
        before 22:00 IST on a trading day, else a SourceError."""
        url = self._pr_url(self._json(DAILY_REPORTS))
        payload = self.http.get(url)
        try:
            name, text = _mcap_member(payload)
        except ValueError as e:
            raise SourceError(self.name, f"{day}: {e}") from None
        stamp = re.search(r"(\d{2})(\d{2})(\d{4})", Path(name).name)
        if stamp and (got := f"{stamp.group(3)}-{stamp.group(2)}-{stamp.group(1)}") != day:
            raise not_published(SourceError(self.name, f"the reports' mcap file is for {got}, not {day}"), day, self.calendar, self._now)
        caps: dict[str, float] = {}
        for raw in csv_rows(text):
            row = {k.lower(): v for k, v in raw.items()}
            cap_key = next((k for k in row if "market cap" in k), None)
            symbol, series = row.get("symbol", ""), row.get("series")
            if not symbol or cap_key is None or (series is not None and series not in SERIES_KEEP) or symbol in caps:
                continue
            value = number(row[cap_key])
            if value is None or value <= 0:
                log.warning("%s: bad market cap for %s: %r", self.name, symbol, row[cap_key])
                continue
            caps[symbol] = value
        if not caps:
            raise SourceError(self.name, f"{day}: mcap file has no usable symbol / market cap rows")
        return pd.DataFrame({"symbol": list(caps), "date": [day] * len(caps), "market_cap": list(caps.values())})[list(CAP_COLS)]

    def _pr_url(self, data) -> str:
        items = data if isinstance(data, list) else [i for v in data.values() if isinstance(v, list) for i in v]
        for item in items:
            if isinstance(item, dict) and "bhavcopy (pr)(zip)" in str(item.get("displayName", "")).lower():
                path, file = item.get("filePath"), item.get("fileActlName")
                if not path or not file:
                    raise SourceError(self.name, "Bhavcopy (PR)(zip) entry lacks filePath/fileActlName")
                return f"{path.rstrip('/')}/{file}"
        raise SourceError(self.name, "Bhavcopy (PR)(zip) entry not found in daily reports")

    # --- Holidays ------------------------------------------------------------------------------------------------
    def holidays(self, year: int) -> dict[str, str]:
        """ISO date -> "holiday" or "special" (a description ending in *, e.g. Muhurat), CM segment, dates in `year` only."""
        data = self._json(HOLIDAYS.format(year=year))
        out = {}
        for item in data.get("CM", []) if isinstance(data, dict) else []:
            day = _date(str(item.get("tradingDate", "")), "%d-%b-%Y")
            if day is None:
                raise SourceError(self.name, f"holiday master {year}: bad tradingDate {item.get('tradingDate')!r}")
            if int(day[:4]) == year:
                out[day] = "special" if str(item.get("description", "")).strip().endswith("*") else "holiday"
        return out

    # --- Surveillance --------------------------------------------------------------------------------------------
    def lists(self, day: str) -> pd.DataFrame:
        """SURV_COLS: ASM and GSM (stage number), T2T (the BE or BZ series moved to) and BAND (price band %), dated day.

        NSE serves today's lists only, so ask for the newest session. A list that fails is left out and named in `failed`; all four
        failing is a SourceError. A symbol listed twice keeps its highest stage."""
        rows, self.failed = {}, []
        for list_name, (url, sym_col, val_col, filter_col, allowed) in LISTS.items():
            try:
                got = self._csv(url)
            except SourceError as e:
                log.warning("%s: %s list failed: %s", self.name, list_name, e.reason)
                self.failed.append(list_name)
                continue
            for row in got:
                symbol, value = row.get(sym_col, ""), row.get(val_col, "")
                if not symbol or (filter_col and row.get(filter_col, "").upper() not in allowed):
                    continue
                stage = _stage(list_name, value)
                if stage is None:
                    continue
                key = (list_name, symbol)
                if key not in rows or (list_name in ("ASM", "GSM") and int(stage) > int(rows[key])):
                    rows[key] = stage
        if len(self.failed) == len(LISTS):
            raise SourceError(self.name, f"{day}: every surveillance list failed")
        return pd.DataFrame([(day, lst, sym, stage) for (lst, sym), stage in sorted(rows.items())], columns=list(SURV_COLS))

    # --- CorporateActions ----------------------------------------------------------------------------------------
    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        """Dividends (Rs a share; several on one ex-date add up), face-value splits and consolidations (old / new face value) and
        bonuses (a:b gives (a + b) / b) from the corporate-actions API, kept series only. Other subjects are left out."""
        url = CORPORATE_ACTIONS.format(start=_dmy(start), end=_dmy(end))
        data = self._json(url)
        items = data if isinstance(data, list) else data.get("data", []) if isinstance(data, dict) else []
        found: dict[tuple[str, str, str], float] = {}
        for item in items:
            symbol, series = str(item.get("symbol", "")).strip(), str(item.get("series", "")).strip()
            ex = _date(str(item.get("exDate", "")), "%d-%b-%Y")
            if not symbol or ex is None or not start <= ex <= end or (series and series not in SERIES_KEEP):
                continue
            if symbols is not None and symbol not in symbols:
                continue
            for kind, size in parse_subject(str(item.get("subject", "")), number(str(item.get("faceVal", "")))):
                key = (symbol, ex, kind)
                found[key] = found.get(key, 0.0) + size if kind == "dividend" else found.get(key, 1.0) * size
        return [
            Action(sym, ex, kind, None if kind == "dividend" else size, size if kind == "dividend" else None, self.name)
            for (sym, ex, kind), size in sorted(found.items())
        ]

    # --- requests ------------------------------------------------------------------------------------------------
    def _csv(self, url: str) -> list[dict[str, str]]:
        try:
            return csv_rows(self.http.get(url))
        except (ValueError, UnicodeDecodeError) as e:
            raise SourceError(self.name, f"{url}: not a readable CSV ({type(e).__name__})") from None

    def _json(self, url: str):
        payload = self.http.get(url)
        try:
            return json.loads(payload)
        except ValueError:
            raise SourceError(self.name, f"{url}: answer is not JSON") from None


def parse_subject(subject: str, face_value: float | None) -> list[tuple[str, float]]:
    """(kind, size) pairs from one corporate-action subject: ("dividend", Rs a share), ("split", old / new face value) or
    ("bonus", (a + b) / b). A subject can name several (parts split on "/"); a dividend given only in % of face value uses face_value."""
    out = []
    low = subject.lower()
    if ("split" in low or "sub-division" in low or "consolidation" in low) and (m := _FROM_TO.search(subject)):
        old, new = float(m.group(1)), float(m.group(2))
        if old > 0 and new > 0 and old != new:
            out.append(("split", old / new))
    if m := _BONUS.search(subject):
        a, b = int(m.group(1)), int(m.group(2))
        if a > 0 and b > 0:
            out.append(("bonus", (a + b) / b))
    for part in re.split(r"\s/\s|/(?=\s*[a-z])", subject, flags=re.I):
        if "dividend" not in part.lower():
            continue
        if m := _AMOUNT.search(part):
            amount = float(m.group(1))
        elif (m := _PERCENT.search(part)) and face_value:
            amount = face_value * float(m.group(1)) / 100
        else:
            continue
        if amount > 0:
            out.append(("dividend", amount))
    return out


def _mcap_member(payload: bytes) -> tuple[str, bytes]:
    """(name, bytes) of the mcap file inside the PR zip (first member whose file name starts with mcap, any case)."""
    if payload[:2] != b"PK":
        raise ValueError("the PR answer is not a zip")
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        name = next((n for n in z.namelist() if Path(n).name.lower().startswith("mcap")), None)
    if name is None:
        raise ValueError("no mcap file in the PR zip")
    return name, unzip(payload, lambda n: n == name)


def _stage(list_name: str, value: str) -> str | None:
    """The stage text stored for a list row: a stage number for ASM / GSM, the series for T2T, the band % for BAND (None: skip)."""
    if list_name in ("ASM", "GSM"):
        m = re.search(r"\d+", value)
        n = int(m.group()) if m else ROMAN.get(re.sub(r"[^IVX]", "", value.upper()), 0)
        return str(n) if n else None
    if list_name == "T2T":
        return value.upper()
    band = number(value)
    return None if band is None else f"{band:g}"


def _date(text: str, fmt: str) -> str | None:
    try:
        return datetime.strptime(text.strip(), fmt).date().isoformat()
    except ValueError:
        return None


def _dmy(day: str) -> str:
    return datetime.strptime(day, "%Y-%m-%d").strftime("%d-%m-%Y")
