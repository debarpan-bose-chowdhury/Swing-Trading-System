"""NSE website: listings (EQUITY_L.csv), market caps (the PR zip's mcap file), holidays, surveillance lists and corporate actions.

A port of the old metadata pipeline's data_source (EQUITY_L, the daily-reports lookup of "Bhavcopy (PR)(zip)", the mcap parser),
the old ticker pipeline's calendar_sync.parse_year (holiday master, CM only, a trailing * marks a special session) and the old live
surveillance stage (the four lists and their columns as its config's surveillance.sources gave them). The corporate-actions API has no code in the repo to port:
its parser follows the API's known answer and is unconfirmed until the first live run on Beast. Every request goes through the HttpClient.

Ask actions() for a year at a time at most: the API answers a date range in one call. The surveillance lists are today's only, so
lists() answers for the newest final session alone, and only when all four lists read (the old risk loader's all-sources-ok gate).
"""

import bisect
import io
import json
import logging
import math
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.models import CAP_COLS, SURV_COLS, Action, Instrument, SourceLimits
from marketdata.errors import NotPublished, SourceError
from marketdata.providers.http import HttpClient
from marketdata.providers.nse_common import SERIES_KEEP, UNREADABLE, csv_rows, csv_table, not_published, number, unzip, utc_now

log = logging.getLogger(__name__)

SITE = "https://www.nseindia.com"
ARCHIVE = "https://nsearchives.nseindia.com"
EQUITY_L = ARCHIVE + "/content/equities/EQUITY_L.csv"
DAILY_REPORTS = SITE + "/api/daily-reports?key=CM"
HOLIDAYS = SITE + "/api/holiday-master?type=trading&year={year}"
CORPORATE_ACTIONS = SITE + "/api/corporates-corporateActions?index=equities&from_date={start}&to_date={end}"
# list -> (url, symbol column, value column, filter column, allowed values), as the old live config's surveillance.sources had them
LISTS = {
    "ASM": (SITE + "/api/reportASM?csv=true", "SYMBOL", "ASM STAGE", None, ()),
    "GSM": (SITE + "/api/reportGSM?csv=true", "SYMBOL", "GSM STAGE", None, ()),
    "T2T": (ARCHIVE + "/content/equities/series_change.csv", "Symbol", "To Series", "To Series", ("BE", "BZ")),
    "BAND": (ARCHIVE + "/content/equities/sec_list.csv", "Symbol", "Band", None, ()),
}
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
_AMOUNT = re.compile(r"\b(?:rs|re|inr)(?![a-z])\.?[\s\-:/]*((?:\d{1,3}(?:,\d{2,3})*,\d{3}|\d+)(?:\.\d+)?)", re.I)  # "Rs 1,100", "Rs25" too
_DIV = re.compile(r"dividend|(?:\b|(?<=final))div(?!is|es)[a-z]*", re.I)  # "Agm/Div-Rs.4.50 Per Sh" until 2012, and misprints ("Divided"); no division
# "Div-Fin Rs.7+Spl Rs.5" names it once
_DIVIDENDS = re.compile(r"dividend|(?:\b|(?<=final))div(?!is|es)[a-z]*|(?:\band|[+&])\s*(?:spe?c?i?a?l|int(?:erim)?|fin(?:al)?)\b", re.I)
# "Interim Dividend 3 Per Share", "Div-1.50": no Rs
_BARE = re.compile(r"[\s\-:]*(?:(?:fin|int|spl)[a-z]*\s*)?(\d+(?:\.\d+)?)\s*(?:/-\s*)?(?:p[er]r? sh|\+|$)", re.I)
# "Rs 15 (Interim Dividend Rs 5 And Special Dividend Rs 10)": the 15 again
_BRACKETS = re.compile(r"\([^()]*\)")
_BONUS = re.compile(r"(?:bonus|\bbon\b)\D{0,80}?(\d+)\s*:\s*(\d+)", re.I)  # bounded: a real subject is short; "Bon-1:1" until 2010
# A split told without "from", as most were until 2018: "Fv Split Rs.10/- To Re.1/-", "Fv Splt Frm Rs 10 To Rs 2", "Fv Spl-Rs10tors2/Bon-1:1",
# "Agm/Div-Rs.2/Fv Rs10tors5". The two face values must follow the word within its clause: "Spl" alone is mostly a special dividend.
_FACE_VALUES = re.compile(
    r"\b(?:fv|face value|spl(?:i?t)?|consolidation)\b[^\d/]{0,20}?\br[se]\.? ?(\d+(?:\.\d+)?) ?(?:/-)? ?to ?(?:r[se]\.?)? ?(\d+(?:\.\d+)?)", re.I
)
# A bonus of preference shares, debentures or other non-equity instruments ("Scheme Of Arrangement - Bonus Ncrps 4:1": non-convertible
# redeemable preference shares) adds no ordinary shares, so it moves no price: the bhavcopy showed no jump on such real ex-dates
# (TVSMOTOR 25-Aug-2025, TVSHLTD 08-Sep-2026, SIYSIL 21-Aug-2026), where reading it as an equity bonus would have cut earlier prices
# by 5, 47 and 20. Such words in a bonus's clause make it no bonus: the clause starts after the previous separator (_SEP) or the
# previous bonus, whichever is later, and runs past its ratio to the next _BONUS_END.
_NON_EQUITY = re.compile(r"\b(?:n?c?rps|ocrps|ccps|preference|pref|redeemable|debentures?|deb\d*|ncds?)\b", re.I)
_SEP = re.compile(r"[/&,]|\band\b", re.I)
_BONUS_END = re.compile(r"[/&,]|\band\b|bonus|\bbon\b", re.I)  # where a bonus's clause ends: the next separator or bonus
_PARTS = re.compile(r"\s/\s|/(?=\s*[a-z])", re.I)
_CURRENCY = ("rs", "re", "inr")


class NseSite:
    """The NSE website source. calendar and now() serve the market-cap NotPublished rule (the reports API names one day's file) and
    the newest-session rule of lists()."""

    name = "nse_site"
    credentials: tuple[str, ...] = ()

    def __init__(self, http: HttpClient, *, calendar: Calendar, now: Callable[[], datetime] | None = None, limits: SourceLimits | None = None):
        self.http = http
        self.calendar = calendar
        self.limits = limits or SourceLimits(calls_per_second=1.0)
        self._now = now
        self._faces: dict[str, list[tuple[str, float]]] | None = None  # _face_at's: symbol -> (ex-date, old face value) of each split
        self._faces_from = ""

    # --- Instruments ---------------------------------------------------------------------------------------------
    def instruments(self, as_of: str) -> list[Instrument]:
        """Kept-series stocks from EQUITY_L.csv listed on or before as_of (the file lists today's securities only). An answer without the
        symbol or series column, or without a row, is a SourceError: never "no stocks"."""
        out, seen = [], set()
        rows = self._table(EQUITY_L, ("SYMBOL", "SERIES"))
        if not rows:
            raise SourceError(self.name, f"{EQUITY_L}: no stock in the list")
        for row in rows:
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
        """CAP_COLS from the mcap file in the "Bhavcopy (PR)(zip)" the daily-reports API lists for `day` (its tradingDate), fetched
        from the archive host every other NSE file comes from. A zip whose PRddmmyy name is for another day (not downloaded), an
        mcap file for another day, or a 404 for the zip, is NotPublished before 22:00 IST on a trading day, else a SourceError. An mcap
        file name without a date, or a zip that can't be read, is a SourceError.

        On Beast (22 Dec 2026) the answer listed PreviousDay (21 Dec) before CurrentDay (22 Dec), and its filePath named the
        nsearchives.nseindia.in host, where both days' zips timed out."""
        url = self._pr_url(self._json(DAILY_REPORTS), day)
        named = re.search(r"PR(\d{2})(\d{2})(\d{2})\.zip$", url, re.IGNORECASE)
        if named and (got := f"20{named.group(3)}-{named.group(2)}-{named.group(1)}") != day:
            raise not_published(SourceError(self.name, f"the reports' PR zip is for {got}, not {day}"), day, self.calendar, self._now)
        try:
            payload = self.http.get(url)
        except SourceError as e:
            if e.status != 404 or isinstance(e, NotPublished):
                raise
            raise not_published(e, day, self.calendar, self._now) from None
        try:
            name, text = _mcap_member(payload)
            rows = csv_rows(text)
        except UNREADABLE as e:
            raise SourceError(self.name, f"{day}: unreadable PR zip ({type(e).__name__}: {e})") from None
        stamp = re.search(r"(\d{2})(\d{2})(\d{4})", Path(name).name)
        if not stamp:
            raise SourceError(self.name, f"{day}: the mcap file name {Path(name).name!r} has no date")
        if (got := f"{stamp.group(3)}-{stamp.group(2)}-{stamp.group(1)}") != day:
            raise not_published(SourceError(self.name, f"the reports' mcap file is for {got}, not {day}"), day, self.calendar, self._now)
        caps: dict[str, float] = {}
        for raw in rows:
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

    def _pr_url(self, data: list | dict, day: str) -> str:
        """The archive address of the "Bhavcopy (PR)(zip)" entry whose tradingDate is `day`; without one, CurrentDay's (else the first
        listed), whose name caps() then checks. The listed host is replaced by ARCHIVE when it is another of NSE's archive hosts or is
        named without encryption; an address that is not NSE's own, over https, is a SourceError."""
        if isinstance(data, list):
            lists = [data]
        elif isinstance(data, dict):  # CurrentDay first: the answer can list PreviousDay ahead of it
            lists = [data[k] for k in sorted(data, key=lambda k: k != "CurrentDay") if isinstance(data[k], list)]
        else:
            raise SourceError(self.name, f"daily reports: no list in the answer (a {type(data).__name__})")
        entries = [i for v in lists for i in v if isinstance(i, dict) and "bhavcopy (pr)(zip)" in str(i.get("displayName", "")).lower()]
        if not entries:
            raise SourceError(self.name, "Bhavcopy (PR)(zip) entry not found in daily reports")
        item = next((i for i in entries if _trading_date(i.get("tradingDate")) == day), entries[0])
        path, file = item.get("filePath"), item.get("fileActlName")
        if not (path and file and isinstance(path, str) and isinstance(file, str)):
            raise SourceError(self.name, "Bhavcopy (PR)(zip) entry lacks filePath/fileActlName")
        url = f"{path.rstrip('/')}/{file}"
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host.startswith("nsearchives.nseindia."):
            return ARCHIVE + parts.path
        if parts.scheme != "https" or not host.endswith(".nseindia.com"):
            raise SourceError(self.name, f"the reports' PR zip is not on NSE's site over https: {parts.scheme}://{host}")
        return url

    # --- Holidays ------------------------------------------------------------------------------------------------
    def holidays(self, year: int) -> dict[str, str]:
        """ISO date -> "holiday" or "special" (a description ending in *, e.g. Muhurat), CM segment, dates in `year` only."""
        data = self._json(HOLIDAYS.format(year=year))
        if not isinstance(data, dict) or not isinstance(data.get("CM"), list):
            raise SourceError(self.name, f"holiday master {year}: no CM list in the answer")
        out = {}
        for item in data["CM"]:
            if not isinstance(item, dict):
                raise SourceError(self.name, f"holiday master {year}: a {type(item).__name__} in place of a holiday")
            day = _date(str(item.get("tradingDate", "")), "%d-%b-%Y")
            if day is None:
                raise SourceError(self.name, f"holiday master {year}: bad tradingDate {item.get('tradingDate')!r}")
            if int(day[:4]) == year:
                out[day] = "special" if str(item.get("description", "")).strip().endswith("*") else "holiday"
        return out

    # --- Surveillance --------------------------------------------------------------------------------------------
    def lists(self, day: str) -> pd.DataFrame:
        """SURV_COLS: ASM and GSM (stage number), T2T (the BE or BZ series moved to) and BAND (price band %), dated day.

        NSE serves today's lists only, so day must be the newest final session as of now (calendar.last_final_session), else a
        SourceError. Any list that fails (an HTTP error, or an answer without its symbol, value or filter column, such as a block page
        served as 200) fails the call, naming the failed lists: the old loader used the lists only when all four were ok. An ASM or
        GSM row with no readable stage is kept with stage "0" (any GSM row is membership); a symbol listed twice keeps its highest stage."""
        newest = self.calendar.last_final_session((self._now or utc_now)()).isoformat()
        if day != newest:
            raise SourceError(self.name, f"surveillance lists are today's only: asked for {day}, the newest session is {newest}")
        rows, failed, tables = {}, [], {}
        for list_name, (url, sym_col, val_col, filter_col, _allowed) in LISTS.items():
            try:
                tables[list_name] = self._table(url, dict.fromkeys(c for c in (sym_col, val_col, filter_col) if c))
            except SourceError as e:
                log.warning("%s: %s list failed: %s", self.name, list_name, e.reason)
                failed.append(list_name)
        if failed:
            raise SourceError(self.name, f"{day}: surveillance lists failed: {', '.join(failed)}")
        for list_name, (_url, sym_col, val_col, filter_col, allowed) in LISTS.items():
            for row in tables[list_name]:
                symbol, value = row.get(sym_col, ""), row.get(val_col, "")
                if not symbol or (filter_col and row.get(filter_col, "").upper() not in allowed):
                    continue
                stage = _stage(list_name, value)
                if stage is None:
                    continue
                key = (list_name, symbol)
                if key not in rows or (list_name in ("ASM", "GSM") and int(stage) > int(rows[key])):
                    rows[key] = stage
        return pd.DataFrame([(day, lst, sym, stage) for (lst, sym), stage in sorted(rows.items())], columns=list(SURV_COLS))

    # --- CorporateActions ----------------------------------------------------------------------------------------
    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        """Dividends (Rs a share; several on one ex-date add up), face-value splits and consolidations (old / new face value) and
        bonuses (a:b gives (a + b) / b) from the corporate-actions API, kept series only. Other subjects are left out. A row the API
        lists twice (same symbol, ex-date and subject, ignoring case and spacing) counts once. An answer without a list of actions, or
        with actions of which none has an ex-date that reads, is a SourceError: never "no actions". A dividend told in % is of the
        face value on its day (_face_at)."""
        items = self._actions(start, end)
        found: dict[tuple[str, str, str], float | None] = {}
        seen: set[tuple[str, str, str]] = set()
        for item in items:
            symbol, series = str(item.get("symbol") or "").strip(), str(item.get("series", "")).strip()
            ex = _date(str(item.get("exDate", "")), "%d-%b-%Y")
            if not symbol or ex is None or not start <= ex <= end or (series and series not in SERIES_KEEP):
                continue
            subject = str(item.get("subject", ""))
            row = (symbol, ex, " ".join(subject.split()).lower())
            if (symbols is not None and symbol not in symbols) or row in seen:
                continue
            seen.add(row)
            face = number(str(item.get("faceVal", "")))
            if face and parse_subject(subject, face) != parse_subject(subject, None):  # a % dividend
                face = self._face_at(symbol, ex, face)
            for kind, size in parse_subject(subject, face):
                key = (symbol, ex, kind)
                if kind == "demerger":
                    found[key] = None  # NSE names it, never its size: the store measures it from the bars
                    continue
                found[key] = found.get(key, 0.0) + size if kind == "dividend" else found.get(key, 1.0) * size
        return [
            Action(sym, ex, kind, None if kind == "dividend" else size, size if kind == "dividend" else None, self.name)
            for (sym, ex, kind), size in sorted(found.items())
        ]

    def _face_at(self, symbol: str, day: str, today: float) -> float:
        """The face value of symbol on day: NSE lists today's with every row, so it is the old one of the first split from day on, else
        today's. The splits since day are asked once, a year at a time (% dividends ended in 2009, so an update never asks)."""
        if self._faces is None or day < self._faces_from:
            faces: dict[str, list[tuple[str, float]]] = {}
            last = (self._now or utc_now)().date().isoformat()
            for year in range(int(day[:4]), int(last[:4]) + 1):
                for item in self._actions(max(day, f"{year}-01-01"), min(last, f"{year}-12-31")):
                    ex, change = _date(str(item.get("exDate", "")), "%d-%b-%Y"), _face_change(str(item.get("subject", "")))
                    if ex and change and "reduction" not in str(item.get("subject", "")).lower():  # "Reduction Rs 10 To 3.30 / Consolidation Rs 3.30 To 10"
                        faces.setdefault(str(item.get("symbol") or "").strip(), []).append((ex, change[0]))
            self._faces, self._faces_from = faces, day
        return min((f for f in self._faces.get(symbol, []) if f[0] >= day), default=(day, today))[1]

    def _actions(self, start: str, end: str) -> list[dict]:
        """The rows the corporate-actions API gives for start to end; a SourceError for an answer that holds no list of them."""
        url = CORPORATE_ACTIONS.format(start=_dmy(start), end=_dmy(end))
        data = self._json(url)
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise SourceError(self.name, f"{url}: no list of actions in the answer")
        if items and not any(_date(str(i.get("exDate", "")), "%d-%b-%Y") for i in items):
            raise SourceError(self.name, f"{url}: no ex-date reads (the first is {items[0].get('exDate')!r})")
        return items

    # --- requests ------------------------------------------------------------------------------------------------
    def _table(self, url: str, need: Iterable[str]) -> list[dict[str, str]]:
        """The rows of a CSV; a SourceError when it lacks a column of need (a page served in its place, a renamed column)."""
        payload = self.http.get(url)
        try:
            header, rows = csv_table(payload)
        except UNREADABLE as e:
            raise SourceError(self.name, f"{url}: not a readable CSV ({type(e).__name__})") from None
        if lacking := [c for c in need if c not in header]:
            raise SourceError(self.name, f"{url}: no {', '.join(lacking)} column (header {header[:5]})")
        return rows

    def _json(self, url: str):
        payload = self.http.get(url)
        try:
            return json.loads(payload)
        except ValueError:
            raise SourceError(self.name, f"{url}: answer is not JSON") from None


_DEMERGER = re.compile(r"\bde-?merge|\bspin[\s-]?off|\bsc?h\w* of arr|\bamalgamation and arrangement", re.I)


def parse_subject(subject: str, face_value: float | None) -> list[tuple[str, float | None]]:
    """(kind, size) pairs from one corporate-action subject: ("dividend", Rs a share), ("split", old / new face value) or
    ("bonus", (a + b) / b, the first equity bonus). A subject can name several (parts split on "/", and each "dividend" of
    a part has its own amount); a dividend given only in % of face value uses face_value. A bonus whose
    own words name preference shares, debentures or the like (_equity_bonus) is no equity bonus and gives nothing. A demerger, a
    spin-off or a scheme of arrangement (none that hands out preference shares or debentures) gives
    ("demerger", None): its size is not in the subject, and one that moved no price is dropped when the store measures it."""
    out: list[tuple[str, float | None]] = []
    if _DEMERGER.search(subject) and not _NON_EQUITY.search(subject):
        out.append(("demerger", None))
    parts = _PARTS.split(subject)
    if change := _face_change(subject):
        out.append(("split", change[0] / change[1]))
    for part in parts:
        if bonus := _equity_bonus(part):
            out.append(("bonus", bonus))
            break
    for part in parts:
        if not _DIV.search(part):
            continue
        told = _BRACKETS.sub(lambda m: " " if _DIV.search(m[0]) else m[0], part)
        amounts = [a for clause in _DIVIDENDS.split(told)[1:] if (a := _dividend(clause, face_value)) is not None]
        for amount in amounts or [_dividend(part, face_value)]:  # else the part's first amount, wherever it stands
            if amount is not None and 0 < amount < math.inf:
                out.append(("dividend", amount))
    return out


def _face_change(subject: str) -> tuple[float, float] | None:
    """(old, new) face value of the split or consolidation a subject names, or None."""
    low = subject.lower()
    face = _from_to(subject) if "split" in low or "sub-division" in low or "consolidation" in low else None
    if face is None and (m := _FACE_VALUES.search(subject)):
        face = float(m.group(1)), float(m.group(2))
    return face if face and face[0] > 0 and face[1] > 0 and face[0] != face[1] else None


def _dividend(text: str, face_value: float | None) -> float | None:
    """The first rupee amount in text, else its first percentage of face_value, else the bare number it starts with (a share's, or the
    end of the text), else None."""
    if m := _AMOUNT.search(text):
        return float(m.group(1).replace(",", ""))
    if (percent := _percent(text)) is not None:
        return face_value * percent / 100 if face_value else None
    return float(m.group(1)) if (m := _BARE.match(text)) else None


def _equity_bonus(part: str) -> float | None:
    """(a + b) / b of the first bonus a:b in part whose clause names no non-equity instrument (_NON_EQUITY), or None. A bonus's
    clause starts after the previous "/", "&", "and" or "," or the previous bonus, whichever is later, and runs past its ratio to the
    next of those or the next bonus. So "Bonus 1:1 & Bonus Ncrps 4:1" and "Bonus 1:1 And Redemption Of Preference Shares" keep the
    equity bonus 1:1, and "Scheme Of Arrangement - Ncrps Bonus 4:1" gives none."""
    previous = 0
    for m in _BONUS.finditer(part):
        start = max([previous, *(s.end() for s in _SEP.finditer(part, 0, m.start()))])
        end = e.start() if (e := _BONUS_END.search(part, m.end())) else len(part)
        previous = m.end()
        if _NON_EQUITY.search(part, start, end):
            continue
        a, b = int(m.group(1)), int(m.group(2))
        return (a + b) / b if a > 0 and b > 0 else None
    return None


# The two scans below replace regexes that backtracked super-linearly on long input; each reads the text once (plus a binary
# search per "from"), and finds what the regexes found: the first "from" amount followed, on its line, by a word "to" amount, and
# the first number followed by % (spaces allowed before the %).
def _from_to(subject: str) -> tuple[float, float] | None:
    """(old, new) from "... from Rs 10 ... to Rs 2 ...", any case, or None: the first "from" followed by an amount, with the first word
    "to" after it on the same line that is followed by an amount."""
    low = subject.lower()
    tos, to_values = [], []
    for p in _find_all(low, "to"):
        if (p == 0 or not _word_char(low[p - 1])) and (got := _amount_at(low, p + 2)):
            tos.append(p)
            to_values.append(got[0])
    newlines = list(_find_all(low, "\n"))
    for f in _find_all(low, "from"):
        if not (got := _amount_at(low, f + 4)):
            continue
        old, end = got
        k = bisect.bisect_left(tos, end)
        if k < len(tos) and ((n := bisect.bisect_left(newlines, end)) == len(newlines) or newlines[n] >= tos[k]):
            return old, to_values[k]
    return None


def _percent(text: str) -> float | None:
    """The first number (digits, optionally a dot and digits) followed by %, spaces allowed before the %, or None."""
    i = 0
    while i < len(text):
        if (got := _number_at(text, i)) is None:
            i += 1
            continue
        if text.startswith("%", _skip_space(text, got[1])):
            return got[0]
        i = _digits_end(text, i)  # on to the next run of digits (a fraction's digits are one)
    return None


def _amount_at(low: str, i: int) -> tuple[float, int] | None:
    """The amount written at low[i:] after "from" or "to", and where it ends: spaces, an optional "face value", an optional
    rs / re / inr, an optional dot, spaces, then the number."""
    i = _skip_space(low, i)
    if low.startswith("face value", i):
        i = _skip_space(low, i + len("face value"))
    for currency in _CURRENCY:
        if low.startswith(currency, i):
            i += len(currency)
            break
    if low.startswith(".", i):
        i += 1
    return _number_at(low, _skip_space(low, i))


def _number_at(text: str, i: int) -> tuple[float, int] | None:
    """The number starting at text[i] (digits, then a dot and digits if a digit follows the dot) and where it ends, or None."""
    end = _digits_end(text, i)
    if end == i:
        return None
    if end + 1 < len(text) and text[end] == "." and text[end + 1].isdecimal():
        end = _digits_end(text, end + 1)
    return float(text[i:end]), end


def _digits_end(text: str, i: int) -> int:
    while i < len(text) and text[i].isdecimal():
        i += 1
    return i


def _skip_space(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _word_char(c: str) -> bool:
    return c.isalnum() or c == "_"


def _find_all(text: str, word: str) -> Iterator[int]:
    i = text.find(word)
    while i >= 0:
        yield i
        i = text.find(word, i + len(word))


def _trading_date(text: object) -> str | None:
    """ISO date of a daily-reports tradingDate such as "22-Dec-2026", else None."""
    try:
        return datetime.strptime(str(text), "%d-%b-%Y").date().isoformat()
    except ValueError:
        return None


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
    """The stage text stored for a list row: a stage number for ASM / GSM ("0" when unreadable), the series for T2T, the band % for
    BAND (None: skip)."""
    if list_name in ("ASM", "GSM"):
        m = re.search(r"\d+", value)
        return str(int(m.group()) if m else ROMAN.get(re.sub(r"[^IVX]", "", value.upper()), 0))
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
