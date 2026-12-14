"""Yahoo through yfinance: raw closes, batches of 50 through the bucket, index codes, actions on the share basis of their ex-date."""

import logging
import sys
import types

import numpy as np
import pandas as pd
import pytest

from marketdata.core.models import Action
from marketdata.errors import Paused, RateLimited, SourceError
from marketdata.providers.yahoo import Yahoo
from marketdata.services.ratelimit import Breaker
from tests.marketdata import contract

FIELDS = ["Open", "High", "Low", "Close", "Adj Close", "Volume", "Dividends", "Stock Splits"]


def frame(dates, close=100.0, adj=90.0, volume=1000, dividends=None, splits=None) -> pd.DataFrame:
    """One ticker's yfinance columns over dates."""
    n = len(dates)
    c = np.full(n, close, float) if np.isscalar(close) else np.asarray(close, float)
    return pd.DataFrame(
        {
            "Open": c - 1, "High": c + 2, "Low": c - 2, "Close": c,
            "Adj Close": np.full(n, adj, float) if np.isscalar(adj) else np.asarray(adj, float),
            "Volume": np.full(n, volume, np.int64),
            "Dividends": [float((dividends or {}).get(d, 0.0)) for d in dates],
            "Stock Splits": [float((splits or {}).get(d, 0.0)) for d in dates],
        },
        index=pd.DatetimeIndex(pd.to_datetime(dates), name="Date"),
    )


def grouped(per_ticker: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """yfinance's group_by="ticker" shape: (Ticker, Price) columns, NaN where a ticker has no row."""
    return pd.concat(per_ticker, axis=1, names=["Ticker", "Price"]) if per_ticker else pd.DataFrame()


class Download:
    """A fake yfinance.download: answers from `answer(tickers, kwargs)` and keeps every call."""

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, tickers, **kwargs):
        tickers = list(tickers) if isinstance(tickers, list | tuple) else [tickers]
        self.calls.append((tickers, kwargs))
        return self.answer(tickers, kwargs)


class Bucket:
    def __init__(self):
        self.events: list = []

    def take(self, cost: int = 1) -> None:
        self.events.append(("take", cost))

    def done(self) -> None:
        self.events.append("done")


DAYS = ["2024-01-01", "2024-01-02", "2024-01-03"]


def every(tickers, kwargs):
    return grouped({t: frame(DAYS) for t in tickers})


def test_contract_for_every_port():
    def answer(tickers, kwargs):
        return grouped({t: frame(DAYS, dividends={"2024-01-02": 1.5}, splits={"2024-01-03": 2.0}) for t in tickers})

    src = Yahoo(download=Download(answer))
    contract.check_daily_bars(src, "2024-01-02", ["SBIN", "INFY"])
    contract.check_history(src, "SBIN", "2024-01-01", "2024-01-03")
    contract.check_index_bars(src, "NIFTY 50", "2024-01-01", "2024-01-03")
    contract.check_actions(src, "2024-01-01", "2024-01-03", ["SBIN", "INFY"])
    assert src.whole_market is False and src.credentials == ()
    assert src.limits.symbols_per_call == 50 and src.limits.min_gap_seconds == 15 and src.limits.hourly_budget == 2000


def test_yahoo_raw_close_used():
    dl = Download(lambda t, kw: grouped({"SBIN.NS": frame(DAYS, close=[600.0, 610.0, 620.0], adj=[580.0, 590.0, 600.0])}))
    df = Yahoo(download=dl).history("SBIN", "2024-01-01", "2024-01-03")
    assert list(df.close) == [600.0, 610.0, 620.0]
    assert list(df.date) == DAYS and set(df.symbol) == {"SBIN"}
    tickers, kwargs = dl.calls[0]
    assert tickers == ["SBIN.NS"]
    assert kwargs["auto_adjust"] is False and kwargs["actions"] is True and kwargs["interval"] == "1d"
    assert kwargs["start"] == "2024-01-01" and kwargs["end"] == "2024-01-04"  # yfinance's end is exclusive


def test_batches_of_50_take_cost_and_done():
    bucket, dl = Bucket(), Download(every)
    symbols = [f"S{i:03d}" for i in range(120)]
    df = Yahoo(download=dl, bucket=bucket).bars("2024-01-02", symbols)
    assert [len(t) for t, _ in dl.calls] == [50, 50, 20]
    assert bucket.events == [("take", 50), "done", ("take", 50), "done", ("take", 20), "done"]
    assert sorted(df.symbol) == sorted(symbols) and set(df.date) == {"2024-01-02"}


def test_done_runs_after_a_failed_batch_and_errors_hide_the_message():
    def boom(tickers, kwargs):
        raise ValueError("https://query2.finance.yahoo.com/v8/finance/chart/SBIN.NS?crumb=abc failed")

    bucket = Bucket()
    with pytest.raises(SourceError) as err:
        Yahoo(download=Download(boom), bucket=bucket).history("SBIN", "2024-01-01", "2024-01-03")
    assert bucket.events == [("take", 1), "done"]
    assert "ValueError" in str(err.value) and "crumb" not in str(err.value) and "http" not in str(err.value)
    assert err.value.__cause__ is None and err.value.__context__ is None  # raised outside the except: the message is not chained


def test_rate_limits_in_yfinance_log_or_error_are_rate_limited():
    def logged(tickers, kwargs):
        logging.getLogger("yfinance").error("%s: YFRateLimitError('Too Many Requests. Rate limited. Try after a while.')", tickers[0])
        return pd.DataFrame()

    def raised(tickers, kwargs):
        raise RuntimeError("429 Client Error: Too Many Requests")

    for answer in (logged, raised):
        breaker = Breaker(trip_after=2)
        src = Yahoo(download=Download(answer), breaker=breaker)
        with pytest.raises(RateLimited):
            src.history("SBIN", "2024-01-01", "2024-01-03")
        with pytest.raises(RateLimited):
            src.history("SBIN", "2024-01-01", "2024-01-03")
        assert breaker.open
        with pytest.raises(Paused):
            src.history("SBIN", "2024-01-01", "2024-01-03")
        assert len(src._download.calls) == 2


def test_empty_answer_means_missing():
    src = Yahoo(download=Download(lambda t, kw: grouped({"SBIN.NS": frame(DAYS)})))
    df = src.bars("2024-01-02", ["SBIN", "GONE"])
    assert list(df.symbol) == ["SBIN"]
    assert Yahoo(download=Download(lambda t, kw: pd.DataFrame())).history("GONE", "2024-01-01", "2024-01-03").empty


def test_rows_without_prices_are_dropped():
    short = frame(DAYS[:2])
    df = Yahoo(download=Download(lambda t, kw: grouped({"A.NS": frame(DAYS), "B.NS": short}))).bars("2024-01-03", ["A", "B"])
    assert list(df.symbol) == ["A"]  # B's NaN row on the 3rd (another ticker's date) is not a bar


def test_single_level_columns():
    df = Yahoo(download=Download(lambda t, kw: frame(DAYS, close=5.0))).history("SBIN", "2024-01-01", "2024-01-03")
    assert list(df.close) == [5.0, 5.0, 5.0]


def test_index_codes():
    dl = Download(every)
    src = Yahoo(download=dl)
    for name in ("NIFTY 50", "nifty  bank", "SENSEX"):
        df = src.index_bars(name, "2024-01-01", "2024-01-03")
        assert set(df.symbol) == {name}
    assert [t for t, _ in dl.calls] == [["^NSEI"], ["^NSEBANK"], ["^BSESN"]]
    assert src.index_bars("NIFTY IT", "2024-01-01", "2024-01-03").empty
    assert len(dl.calls) == 3


def test_dividends_on_the_share_basis_of_their_ex_date():
    dates = ["2020-01-10", "2021-06-01", "2021-07-01", "2022-01-03"]
    answer = frame(dates, dividends={"2020-01-10": 2.0, "2021-07-01": 1.0}, splits={"2021-06-01": 2.0, "2022-01-03": 5.0})
    dl = Download(lambda t, kw: grouped({"SBIN.NS": answer}))
    acts = Yahoo(download=dl).actions("2020-01-01", "2021-12-31", ["SBIN"])
    assert sorted(acts, key=lambda a: (a.ex_date, a.kind)) == [
        Action("SBIN", "2020-01-10", "dividend", None, 20.0, "yahoo"),  # before both splits: x 2 x 5
        Action("SBIN", "2021-06-01", "split", 2.0, None, "yahoo"),
        Action("SBIN", "2021-07-01", "dividend", None, 5.0, "yahoo"),  # after the 1:2, before the 1:5: x 5
    ]  # the 2022 split is outside the range asked, yet it scales the dividends before it
    _, kwargs = dl.calls[0]
    assert kwargs["start"] == "2020-01-01" and kwargs.get("end") is None  # read to today, for every later split


def test_actions_need_symbols():
    with pytest.raises(SourceError):
        Yahoo(download=Download(every)).actions("2024-01-01", "2024-01-03", None)


def test_yfinance_resolved_at_call_time(monkeypatch):
    dl = Download(every)
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=dl))
    assert not Yahoo().history("SBIN", "2024-01-01", "2024-01-03").empty
    assert dl.calls
