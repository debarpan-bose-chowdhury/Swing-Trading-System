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
from tests.marketdata.fakes import NETWORK, NO_TZ, UNSERVED, log_failed_download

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
    assert kwargs["start"] == "2024-01-01" and kwargs.get("end") is None  # read to today, so every later split is seen


def splits_after(close=100.0, volume=1000, splits=None, dates=None):
    """A download answer for each ticker asked: DAYS plus two later sessions, with Yahoo's split-adjusted prices and volumes."""
    dates = dates or [*DAYS, "2024-02-01", "2024-03-01"]
    return Download(lambda t, kw: grouped({x: frame(dates, close=close, volume=volume, splits=splits) for x in t}))


def test_split_after_the_range_is_undone():
    dl = splits_after(close=300.0, volume=2000, splits={"2024-02-01": 2.0})
    df = Yahoo(download=dl).history("SBIN", "2024-01-01", "2024-01-03")
    assert list(df.date) == DAYS
    assert list(df.close) == [600.0] * 3 and list(df.open) == [598.0] * 3 and list(df.high) == [604.0] * 3 and list(df.low) == [596.0] * 3
    assert list(df.volume) == [1000.0] * 3
    df = Yahoo(download=splits_after(close=300.0, volume=2000, splits={"2024-02-01": 2.0})).bars("2024-01-02", ["SBIN"])
    assert list(df.close) == [600.0] and list(df.volume) == [1000.0]


def test_split_inside_the_range_adjusts_only_rows_before_its_ex_date():
    dl = splits_after(close=[100.0, 100.0, 100.0, 100.0, 100.0], volume=3000, splits={"2024-01-02": 2.0, "2024-03-01": 1.5})
    df = Yahoo(download=dl).history("SBIN", "2024-01-01", "2024-02-01")
    assert list(df.date) == [*DAYS, "2024-02-01"]
    assert list(df.close) == [300.0, 150.0, 150.0, 150.0]  # x 2 x 1.5 before the 2nd; x 1.5 from the 2nd on (its own day not)
    assert list(df.volume) == [1000.0, 2000.0, 2000.0, 2000.0]


def test_consolidation_is_undone():
    df = Yahoo(download=splits_after(close=1000.0, volume=50, splits={"2024-02-01": 0.1})).history("SBIN", "2024-01-01", "2024-01-03")
    assert list(df.close) == [100.0] * 3 and list(df.volume) == [500.0] * 3  # 10 old shares became 1


def test_index_bars_are_not_split_adjusted():
    dl = splits_after(close=300.0, splits={"2024-02-01": 2.0})
    df = Yahoo(download=dl).index_bars("NIFTY 50", "2024-01-01", "2024-01-03")
    assert list(df.close) == [300.0] * 3  # an index has no splits; the column is ignored
    assert dl.calls[0][1]["end"] == "2024-01-04"


def test_breaker_rechecked_after_the_bucket():
    breaker = Breaker(trip_after=1)

    class Opening(Bucket):
        def take(self, cost: int = 1) -> None:
            super().take(cost)
            breaker.record(ok=False, rate_limited=True)

    dl = Download(every)
    with pytest.raises(Paused):
        Yahoo(download=dl, bucket=Opening(), breaker=breaker).history("SBIN", "2024-01-01", "2024-01-03")
    assert not dl.calls
    assert not [h for h in logging.getLogger("yfinance").handlers if type(h).__name__ == "_Listen"]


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


def test_a_split_on_a_dividends_ex_date_scales_it_and_so_do_consolidations():
    """A dividend is per share before its own ex-date's split, and Yahoo gives it per share after: BPCL 2012-07-13, 11 declared, 5.5 there."""
    dates = ["2021-06-01", "2021-09-01", "2022-01-03"]
    answer = frame(dates, dividends={"2021-06-01": 4.0, "2021-09-01": 3.0}, splits={"2021-06-01": 2.0, "2022-01-03": 0.5})
    acts = Yahoo(download=Download(lambda t, kw: grouped({"SBIN.NS": answer}))).actions("2021-01-01", "2022-12-31", ["SBIN"])
    divs = sorted((a.ex_date, a.amount) for a in acts if a.kind == "dividend")
    assert divs == [("2021-06-01", 4.0), ("2021-09-01", 1.5)]  # x 0.5 for the later 2:1 consolidation, x 2 for the same-day split
    assert sorted((a.ex_date, a.ratio) for a in acts if a.kind == "split") == [("2021-06-01", 2.0), ("2022-01-03", 0.5)]


def test_actions_name_the_stocks_that_got_no_answer():
    dl = logs_failure("INFY.NS", reason=UNSERVED, rows=lambda tickers: grouped({"SBIN.NS": frame(DAYS), "INFY.NS": frame(DAYS, close=np.nan)}))
    src = Yahoo(download=dl)
    assert src.actions("2024-01-01", "2024-01-03", ["SBIN", "INFY", "OLD"]) == [] and src.unanswered == ["INFY", "OLD"]


def test_actions_need_symbols():
    with pytest.raises(SourceError):
        Yahoo(download=Download(every)).actions("2024-01-01", "2024-01-03", None)


def test_yfinance_resolved_at_call_time(monkeypatch):
    dl = Download(every)
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=dl))
    assert not Yahoo().history("SBIN", "2024-01-01", "2024-01-03").empty
    assert dl.calls


# ---------- quiet failures (final review I-1): yfinance logs a failed download and returns an empty frame ----------------------------
def logs_failure(*failed: str, rows=None, reason=NETWORK):
    """A fake download that logs failed as yfinance does (fakes.log_failed_download) and answers rows (None: an empty frame)."""
    return logs_errors({reason: list(failed)}, rows=rows)


def logs_errors(errors: dict[str, list[str]], rows=None):
    """A fake download that logs errors (reason -> tickers) as yfinance does and answers rows (None: an empty frame)."""

    def answer(tickers, kwargs):
        log_failed_download(errors)
        return pd.DataFrame() if rows is None else rows(tickers)

    return Download(answer)


def test_a_failed_download_with_no_rows_raises_and_is_not_a_success_on_the_breaker():
    breaker = Breaker(trip_after=2)
    breaker.record(ok=False, rate_limited=True)  # one rate limit in the streak: a success would reset it
    src = Yahoo(download=logs_failure("SBIN.NS"), breaker=breaker)
    for ask in (lambda: src.history("SBIN", "2024-01-01", "2024-01-03"), lambda: src.bars("2024-01-02", ["SBIN"]),
                lambda: src.actions("2024-01-01", "2024-01-03", ["SBIN"])):  # fmt: skip
        with pytest.raises(SourceError) as err:
            ask()
        assert not isinstance(err.value, RateLimited)
        assert str(err.value).endswith("download of 1 ticker(s) failed: 1 ticker(s)")
        assert "query1" not in str(err.value) and "ConnectionError" not in str(err.value)
    breaker.record(ok=False, rate_limited=True)
    assert breaker.open  # the failures neither counted as rate limits nor reset the streak
    assert not [h for h in logging.getLogger("yfinance").handlers if type(h).__module__ == "marketdata.providers.yahoo"]


def test_a_partly_failed_download_keeps_the_rows_it_got():
    dl = logs_failure("INFY.NS", rows=lambda tickers: grouped({"SBIN.NS": frame(DAYS)}))
    breaker = Breaker(trip_after=1)
    df = Yahoo(download=dl, breaker=breaker).bars("2024-01-02", ["SBIN", "INFY"])
    assert list(df.symbol) == ["SBIN"]  # INFY is missing, so the router asks the next source for it
    assert not breaker.open


def test_a_ticker_yahoo_does_not_serve_stays_an_empty_answer():
    """Final review 2, I-A: yfinance logs its "N Failed download" head as a record of its own; it is no failed ticker."""
    breaker = Breaker(trip_after=1)
    assert Yahoo(download=logs_failure("OLD.NS", reason=UNSERVED), breaker=breaker).history("OLD", "2024-01-01", "2024-01-03").empty
    many = logs_failure("A.NS", "B.NS", reason=NO_TZ)
    assert Yahoo(download=many, breaker=breaker).bars("2024-01-02", ["A", "B"]).empty
    assert Yahoo(download=many, breaker=breaker).actions("2024-01-01", "2024-01-03", ["A", "B"]) == []
    assert not breaker.open  # an empty answer is a success


def test_a_batch_with_a_network_error_and_an_unserved_ticker_and_no_rows_raises():
    dl = logs_errors({NETWORK: ["SBIN.NS"], UNSERVED: ["OLD.NS"]})
    with pytest.raises(SourceError) as err:
        Yahoo(download=dl).bars("2024-01-02", ["SBIN", "OLD"])
    assert str(err.value).endswith("download of 2 ticker(s) failed: 1 ticker(s)")


def test_the_failed_count_counts_the_tickers_of_each_detail_line():
    """m1: one detail record lists every ticker that failed the same way."""
    with pytest.raises(SourceError) as err:
        Yahoo(download=logs_failure("A.NS", "B.NS", "C.NS")).bars("2024-01-02", ["A", "B", "C"])
    assert str(err.value).endswith("download of 3 ticker(s) failed: 3 ticker(s)")


def test_a_warning_that_is_not_a_failure_is_ignored():
    def warns(tickers, kwargs):
        logging.getLogger("yfinance").warning("some deprecation note")
        return pd.DataFrame()

    assert Yahoo(download=Download(warns)).history("SBIN", "2024-01-01", "2024-01-03").empty


def test_recorded_download_reports_each_download_with_its_outcome():
    from marketdata.providers.http import CallRecord
    from marketdata.providers.yahoo import recorded_download

    seen, t = [], [0.0]

    def clock():
        t[0] += 0.75
        return t[0]

    ok = Download(every)
    src = Yahoo(download=recorded_download(seen.append, ok, clock))
    assert len(src.history("SBIN", "2024-01-01", "2024-01-03")) == 3
    assert seen == [CallRecord("yahoo", "yfinance download 1 ticker(s) start=2024-01-01", None, 0, 0.75, "ok")]
    with pytest.raises(SourceError):
        Yahoo(download=recorded_download(seen.append, logs_failure("SBIN.NS"))).history("SBIN", "2024-01-01", "2024-01-03")
    gone = logs_failure("OLD.NS", reason=UNSERVED)
    assert Yahoo(download=recorded_download(seen.append, gone)).history("OLD", "2024-01-01", "2024-01-03").empty
    assert [r.outcome for r in seen] == ["ok", "error", "no_data"]


def test_a_zero_volume_stock_row_is_left_out_but_an_index_row_is_kept():
    """Yahoo fills a session a stock didn't trade with a zero-volume row, not always at the last close (SHERVANI 321.75 against 305.70
    on 24 Dec 2026): it is no bar, so it is left out of bars() and history(). An index's volume may be 0, so its rows stay."""
    dates = ["2024-01-01", "2024-01-02", "2024-01-03"]

    def answer(tickers, kw):
        out = {}
        for x in tickers:
            f = frame(dates, close=[100.0, 105.0, 101.0])
            f.loc[pd.Timestamp("2024-01-02"), "Volume"] = 0
            out[x] = f
        return grouped(out)

    src = Yahoo(download=Download(answer))
    assert list(src.bars("2024-01-02", ["SBIN"]).date) == []
    assert list(src.history("SBIN", "2024-01-01", "2024-01-03").date) == ["2024-01-01", "2024-01-03"]
    assert list(src.index_bars("NIFTY 50", "2024-01-01", "2024-01-03").date) == dates


def test_a_split_on_a_zero_volume_row_still_applies_to_the_rows_before_it():
    """Yahoo may record a split on a session the stock didn't trade: that row is left out, but its ratio still makes the rows
    before it raw again."""
    dates = ["2024-01-01", "2024-01-02", "2024-01-03"]

    def answer(tickers, kw):
        f = frame(dates, close=100.0, volume=2000, splits={"2024-01-02": 2.0})
        f.loc[pd.Timestamp("2024-01-02"), "Volume"] = 0
        return grouped(dict.fromkeys(tickers, f))

    df = Yahoo(download=Download(answer)).history("SBIN", "2024-01-01", "2024-01-03")
    assert list(df.date) == ["2024-01-01", "2024-01-03"]
    assert list(df.close) == [200.0, 100.0] and list(df.volume) == [1000.0, 2000.0]


def test_an_answer_without_a_volume_column_keeps_every_row():
    """With no Volume column there is nothing to judge a filler row by, so every row stays (validation then rejects the null)."""
    dates = ["2024-01-01", "2024-01-02"]
    src = Yahoo(download=Download(lambda t, kw: grouped({x: frame(dates).drop(columns="Volume") for x in t})))
    df = src.history("SBIN", "2024-01-01", "2024-01-02")
    assert list(df.date) == dates and df.volume.isna().all()
