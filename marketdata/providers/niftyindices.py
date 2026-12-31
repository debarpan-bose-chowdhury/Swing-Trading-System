"""niftyindices.com: the Nifty 50 total return index (TRI), from its website and from the hand-downloaded CSV.

The request (a "cinfo" string with name, startDate and endDate as dd-Mon-yyyy) follows the site's historical-data endpoint. The
answer is the rows (Date and TotalReturnsIndex), either as a plain JSON list, as the site answered on Beast on 22 Dec 2026
(labelled text/html, newest first), or wrapped as {"d": "<JSON text of the rows>"}, the older ASP.NET form. Its address moved: on
Beast (22 Dec 2026) the old Backpage.aspx address answered with a page, not JSON; maintained clients (BharatFinTrack) use Backpage
without .aspx. TRI_URLS are tried in order, and the first that answers is asked first from then on. The range is asked a year at a
time. import_tri_csv is the fallback, a port of the old prep stage's read_benchmark: the same columns, date formats, preference and
refusals, with ValueError for its BadInput.

The name asked is the index's own (e.g. NIFTY 50); the TRI_COLS frame carries it in the index column.
"""

import json
import logging
import math
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from marketdata.core.models import TRI_COLS, SourceLimits
from marketdata.errors import BodyError, Paused, RateLimited, SourceError
from marketdata.providers.http import HttpClient

log = logging.getLogger(__name__)

NAME = "niftyindices"
SITE = "https://www.niftyindices.com"
TRI_URLS = (SITE + "/Backpage/getTotalReturnIndexString", SITE + "/Backpage.aspx/getTotalReturnIndexString")  # the current address first
HEADERS = {
    "Content-Type": "application/json; charset=UTF-8",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Origin": SITE,
    "Referer": SITE + "/reports/historical-data",
    "X-Requested-With": "XMLHttpRequest",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}
CHUNK_DAYS = 365
DATE_FORMATS = ("%d %b %Y", "%d-%b-%Y", "%Y-%m-%d")  # as the old read_benchmark
CLOSE_NAMES = ("totalreturnsindex", "close")  # in order of preference: the total-return index first, when both exist


class NiftyIndices:
    """TotalReturn from niftyindices.com through an HttpClient."""

    name = NAME
    credentials: tuple[str, ...] = ()

    def __init__(self, http: HttpClient, *, limits: SourceLimits | None = None):
        self.http = http
        self.limits = limits or SourceLimits(calls_per_second=1.0)
        self.urls = list(TRI_URLS)  # the address that answered moves to the front

    def tri(self, name: str, start: str, end: str) -> pd.DataFrame:
        """TRI_COLS for name's total return index, start to end inclusive, ascending."""
        frames = []
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        while first <= last:
            stop = min(first + timedelta(days=CHUNK_DAYS - 1), last)
            frames.append(self._chunk(name, first, stop))
            first = stop + timedelta(days=1)
        rows = [f for f in frames if not f.empty]
        if not rows:
            return _frame(name, [], [])
        df = pd.concat(rows, ignore_index=True).drop_duplicates("date", keep="last").sort_values("date", ignore_index=True)
        return df[list(TRI_COLS)]

    def _chunk(self, name: str, first: date, stop: date) -> pd.DataFrame:
        info = {"name": name, "startDate": f"{first:%d-%b-%Y}", "endDate": f"{stop:%d-%b-%Y}", "indexName": name}
        answer = self._post({"cinfo": json.dumps(info).replace('"', "'")})
        try:
            rows = _rows(answer)
            dates = [_date(str(r["Date"])) for r in rows]
            values = pd.to_numeric(pd.Series([str(r["TotalReturnsIndex"]) for r in rows], dtype=object).str.replace(",", ""), errors="coerce")
        except (ValueError, KeyError, TypeError) as exc:
            raise SourceError(NAME, f"TRI answer unreadable: {type(exc).__name__}") from None
        df = _frame(name, dates, values.to_numpy(dtype=float))
        return df[(df.date >= first.isoformat()) & (df.date <= stop.isoformat()) & df.value.between(0, math.inf, inclusive="neither")]

    def _post(self, body: dict) -> dict | list:
        """The answer of the first of self.urls that answers with JSON body_error accepts (a list of objects, or a dict holding "d"); a rate limit
        or a pause is raised at once (another address won't help). Each failure is logged with the address and what the answer held;
        when none answers, one SourceError names each."""
        errors = []
        for url in list(self.urls):
            try:
                answer = self.http.post_json(url, body, HEADERS)
                error = body_error(answer)  # also checked here, in case the HttpClient was built without the hook
                if error:
                    raise BodyError(NAME, error)
            except (RateLimited, Paused):
                raise
            except BodyError as exc:  # the hook's reason is the body's, without the address; "not JSON" already names it
                http = f" (HTTP {exc.status})" if exc.status and exc.status >= 400 else ""
                errors.append(exc.reason if exc.reason.startswith("POST ") else f"POST {url}{http}: {exc.reason}")
                log.warning("TRI address failed: %s", errors[-1])
                continue
            except SourceError as exc:  # its reason names the address
                errors.append(exc.reason)
                log.warning("TRI address failed: %s", exc.reason)
                continue
            if url != self.urls[0]:
                log.info("TRI address %s answered; it is asked first from now on", url)
            self.urls.remove(url)
            self.urls.insert(0, url)
            return answer
        raise SourceError(NAME, "; ".join(errors))


def body_error(data: object) -> str | None:
    """HttpClient's body_error hook: None for an answer that carries rows (a list of objects, or a dict holding "d"), else "TRI
    answer has no rows" and what it holds (its keys and, from an ASP.NET error answer, its Message: the site's own text, on one line and cut
    short), so the call is recorded as an error."""
    if isinstance(data, list) and all(isinstance(r, dict) for r in data) or isinstance(data, dict) and "d" in data:
        return None
    if isinstance(data, list):
        return f"TRI answer has no rows (a list of {', '.join(sorted({type(r).__name__ for r in data}))})"
    if not isinstance(data, dict):
        return f"TRI answer has no rows (a {type(data).__name__})"
    keys = ", ".join(sorted(_line(k, 40) for k in data)[:8])
    message = data.get("Message")
    return f"TRI answer has no rows (keys {keys}" + (f"; Message: {_line(message, 160)})" if message else ")")


def _rows(answer: dict | list) -> list:
    """The rows of an answer body_error accepted: the list itself, or its "d" (JSON text, or the rows)."""
    if isinstance(answer, list):
        return answer
    return json.loads(answer["d"]) if isinstance(answer["d"], str) else answer["d"]


def _line(text: object, cut: int) -> str:
    """text on one line (a site's text can hold line breaks) and cut to `cut` characters."""
    return " ".join(str(text).split())[:cut]


def import_tri_csv(path: Path, name: str = "NIFTY 50") -> pd.DataFrame:
    """TRI_COLS from a niftyindices.com CSV: a Date column and a Total Returns Index or Close column (header case and spaces ignored;
    the total-return column wins when both exist). Raises ValueError as read_benchmark raises BadInput; every refusal is one line
    that starts with the file's name (FileNotFoundError for a missing file)."""
    try:
        raw = pd.read_csv(path, dtype=str, skipinitialspace=True)
    except FileNotFoundError:
        raise FileNotFoundError(f"{path}: no such file") from None
    except pd.errors.EmptyDataError:
        raise ValueError(f"{path}: empty (no header and no rows)") from None
    cols = {_key(c): c for c in raw.columns}
    close = next((cols[k] for k in CLOSE_NAMES if k in cols), None)
    if "date" not in cols or close is None:
        raise ValueError(f"{path}: needs a Date column and one of Close, Total Returns Index (found {list(raw.columns)})")
    if _key(close) == "close" and (prices := [cols[k] for k in ("open", "high", "low") if k in cols]):
        raise ValueError(f"{path}: this is the price index ({', '.join([*prices, close])}), not the total return index: download the Total "
                         "Returns Index")
    if (index := cols.get("indexname")) is not None:
        other = next((n for n in raw[index].dropna().astype(str).str.strip() if _key(n) != _key(name)), None)
        if other is not None:
            raise ValueError(f"{path}: holds the index {other}, not {name} (--name says which index to store)")
    raw = raw[[cols["date"], close]].dropna(how="all")
    try:
        dates = [_date(d) for d in raw[cols["date"]].astype(str)]
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from None
    df = pd.DataFrame({"Date": dates,
                       "Close": pd.to_numeric(raw[close].astype(str).str.replace(",", "").str.strip(), errors="coerce")})
    bad = df[~df.Close.between(0, math.inf, inclusive="neither")]
    if len(bad):
        raise ValueError(f"{path}: no usable close on {bad.Date.iloc[0]} ({len(bad)} row(s))")
    df = df.drop_duplicates().sort_values("Date", ignore_index=True)
    dup = df.Date[df.Date.duplicated()]
    if len(dup):
        raise ValueError(f"{path}: two different closes on {dup.iloc[0]}")
    if df.empty:
        raise ValueError(f"{path}: no rows")
    return _frame(name, list(df.Date), df.Close.to_numpy())


def _frame(name: str, dates: list[str], values: Iterable[float]) -> pd.DataFrame:
    return pd.DataFrame({"index": pd.Series([name] * len(dates), dtype=object), "date": pd.Series(dates, dtype=object),
                         "value": pd.Series(values, dtype=float)})


def _key(name: str) -> str:
    return "".join(str(name).split()).lower()


def _date(text: str) -> str:
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), f).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"unreadable date {text!r} (expected e.g. 01 Jan 2020, 01-Jan-2020 or 2020-01-01)")
