"""Routing and failover: sources asked in configured order, each for what is still missing, with fake in-memory sources."""

import numpy as np
import pandas as pd
import pytest

from marketdata.core.models import BAR_COLS, Action, SourceLimits
from marketdata.errors import NoData, NotPublished, Paused, RateLimited, SourceError
from marketdata.services.ratelimit import Breaker
from marketdata.services.routing import Router

QUALITY = {"minStocksPerDay": 3, "maxJumpWithoutAction": 0.35, "rejectShareRollback": 0.20}
DAY = "2024-01-02"


def bar(symbol, day=DAY, close=100.0, **over):
    row = {
        "symbol": symbol,
        "date": day,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "prev_close": np.nan,
        "volume": 1000,
        "value": close * 1000,
        "open_interest": np.nan,
    }
    row.update(over)
    return row


def frame(rows):
    return pd.DataFrame(rows, columns=list(BAR_COLS))


class FakeBars:
    """A DailyBars source over an in-memory market. fail: an exception raised on every call, or on the first fail_times calls. Like the
    HTTP client, it raises Paused without calling once its breaker is open. file_day: the date its rows carry (default the day asked);
    dup: symbols served twice; extra: symbols served though not asked for."""

    def __init__(
        self,
        name,
        symbols=(),
        whole_market=False,
        history_start="2007-09-17",
        fail=None,
        breaker=None,
        bad=(),
        fail_times=None,
        symbols_per_call=1,
        file_day=None,
        dup=(),
        extra=(),
    ):
        self.name = name
        self.limits = SourceLimits(calls_per_second=1.0, history_start=history_start, symbols_per_call=symbols_per_call)
        self.credentials = ()
        self.whole_market = whole_market
        self.symbols = list(symbols)
        self.bad = set(bad)  # symbols served with high below low
        self.fail = fail
        self.fail_times = fail_times
        self.breaker = breaker
        self.file_day = file_day
        self.dup = set(dup)
        self.extra = list(extra)
        self.calls: list[list[str] | None] = []

    def bars(self, day, symbols):
        if self.breaker is not None and self.breaker.open:
            raise Paused(self.name, "paused")
        self.calls.append(None if symbols is None else list(symbols))
        if self.fail is not None and (self.fail_times is None or len(self.calls) <= self.fail_times):
            if self.breaker is not None:  # as the HTTP client does
                self.breaker.record(ok=False, rate_limited=isinstance(self.fail, RateLimited))
            raise self.fail
        d = self.file_day or day
        wanted = self.symbols if symbols is None else [s for s in symbols if s in self.symbols]
        rows = [bar(s, d, high=1.0) if s in self.bad else bar(s, d) for s in wanted]
        rows += [bar(s, d) for s in wanted if s in self.dup] + [bar(s, d) for s in self.extra]
        return frame(rows)

    def history(self, symbol, start, end):
        self.calls.append([symbol])
        if self.fail is not None:
            raise self.fail
        return frame([bar(symbol, d) for d in ("2024-01-02", "2024-01-03") if start <= d <= end and symbol in self.symbols])


class FakeActions:
    """A CorporateActions source only (no DailyBars)."""

    def __init__(self, name, actions=(), fail=None):
        self.name = name
        self.limits = SourceLimits(calls_per_second=1.0)
        self.credentials = ()
        self.found = list(actions)
        self.fail = fail
        self.calls = 0

    def actions(self, start, end, symbols):
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return [a for a in self.found if start <= a.ex_date <= end]


def no_sleep(seconds):
    pass


def router(*sources, order=None, breakers=None, quality=QUALITY, sleep=no_sleep, dataset="dailyBars"):
    registry = {s.name: s for s in sources}
    return Router(registry, {dataset: order or list(registry)}, quality=quality, breakers=breakers, sleep=sleep)


def test_main_fails_backup_fills():
    main = FakeBars("main", ["AAA", "BBB", "CCC"], whole_market=True, fail=SourceError("main", "HTTP 500", 500))
    backup = FakeBars("backup", ["AAA", "BBB", "CCC"])
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA", "BBB", "CCC"])
    assert sorted(rows.symbol) == ["AAA", "BBB", "CCC"]
    assert set(rows.source) == {"backup"}
    assert used == {"AAA": "backup", "BBB": "backup", "CCC": "backup"}
    assert [(r.rule, r.severity) for r in rejections] == [("source_failed", "warn")]
    assert rejections[0].detail.startswith("main: ")


def test_missing_symbols_asked_of_next():
    universe = [f"S{i:04d}" for i in range(2000)]
    main = FakeBars("main", universe[:1995], whole_market=True)
    backup = FakeBars("backup", universe)
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, universe)
    assert main.calls == [None]  # a whole-market source is asked once for the day
    assert sorted(s for call in backup.calls for s in call) == universe[1995:]
    assert len(rows) == 2000 and rows.symbol.is_unique
    assert sum(source == "backup" for source in used.values()) == 5
    assert set(rows[rows.symbol.isin(universe[1995:])].source) == {"backup"}
    assert rejections == []


def test_missing_everywhere_is_issue_not_price():
    main = FakeBars("main", ["AAA", "BBB", "CCC"], whole_market=True)
    backup = FakeBars("backup", ["AAA"])
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA", "BBB", "CCC", "GONE"])
    assert "GONE" not in set(rows.symbol) and "GONE" not in used
    assert [(r.symbol, r.date, r.rule, r.severity) for r in rejections] == [("GONE", DAY, "missing_all_sources", "reject")]


def test_open_breaker_skipped():
    breaker = Breaker(trip_after=5)
    symbols = [f"S{i}" for i in range(10)]
    main = FakeBars("main", symbols, fail=RateLimited("main", "rate limited", 429), breaker=breaker)
    backup = FakeBars("backup", symbols)
    rows, rejections, used = router(main, backup, breakers={"main": breaker}).fetch_day_bars(DAY, symbols)
    assert len(main.calls) == 5  # S0 three tries, S1 two: the breaker opened on the fifth, the main is not called again in the run
    assert set(used.values()) == {"backup"} and len(rows) == 10
    rows2, _, _ = router(main, backup, breakers={"main": breaker}).fetch_day_bars("2024-01-03", symbols)
    assert len(main.calls) == 5 and len(rows2) == 10


def test_paused_source_not_asked_again_in_the_run():
    symbols = ["AAA", "BBB", "CCC"]
    main = FakeBars("main", symbols, fail=Paused("main", "paused"))
    backup = FakeBars("backup", symbols)
    rows, _, _ = router(main, backup).fetch_day_bars(DAY, symbols)
    assert len(main.calls) == 1 and len(rows) == 3


def test_main_off_in_config():
    main = FakeBars("main", ["AAA", "BBB", "CCC"], whole_market=True)
    backup = FakeBars("backup", ["AAA", "BBB", "CCC"])
    rows, rejections, used = router(main, backup, order=["backup"]).fetch_day_bars(DAY, ["AAA", "BBB", "CCC"])
    assert main.calls == []
    assert set(used.values()) == {"backup"} and len(rows) == 3 and rejections == []


def test_history_start_respected():
    young = FakeBars("young", ["AAA"], whole_market=True, history_start="2010-01-01")
    old = FakeBars("old", ["AAA"])
    rows, _, used = router(young, old).fetch_day_bars("2008-01-02", ["AAA"])
    assert young.calls == [] and used == {"AAA": "old"}


def test_rejected_rows_asked_of_next():
    main = FakeBars("main", ["AAA", "BBB", "CCC", "DDD"], whole_market=True, bad={"BBB"})  # DDD is in the file but not asked for
    backup = FakeBars("backup", ["AAA", "BBB", "CCC"])
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA", "BBB", "CCC"])
    assert used == {"AAA": "main", "BBB": "backup", "CCC": "main"}
    assert [(r.symbol, r.rule) for r in rejections] == [("BBB", "OHLC")]
    assert rejections[0].detail.startswith("main: ")


def test_short_whole_market_file_rejected_as_a_whole():
    main = FakeBars("main", ["AAA", "BBB"], whole_market=True)  # 2 stocks, fewer than minStocksPerDay 3
    backup = FakeBars("backup", ["AAA", "BBB", "CCC"])
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA", "BBB", "CCC"])
    assert set(used.values()) == {"backup"}
    assert [(r.symbol, r.rule) for r in rejections] == [("*", "SHORT_DAY")]


def test_all_not_published_raises():
    main = FakeBars("main", ["AAA"], whole_market=True, fail=NotPublished("main", "not out yet"))
    backup = FakeBars("backup", ["AAA"], fail=NotPublished("backup", "not out yet"))
    with pytest.raises(NotPublished):
        router(main, backup).fetch_day_bars(DAY, ["AAA"])


def test_main_not_published_backup_fills():
    main = FakeBars("main", ["AAA"], whole_market=True, fail=NotPublished("main", "not out yet"))
    backup = FakeBars("backup", ["AAA"])
    _, _, used = router(main, backup).fetch_day_bars(DAY, ["AAA"])
    assert used == {"AAA": "backup"}


def test_source_without_the_port_skipped():
    actions_only = FakeActions("site")
    backup = FakeBars("backup", ["AAA"])
    _, _, used = router(actions_only, backup).fetch_day_bars(DAY, ["AAA"])
    assert used == {"AAA": "backup"} and actions_only.calls == 0


def test_unknown_source_in_order_refused():
    with pytest.raises(ValueError, match="nope"):
        Router({}, {"dailyBars": ["nope"]}, quality=QUALITY)


def test_fetch_fails_over_for_another_dataset():
    split = Action("AAA", "2024-01-03", "split", 5.0, None, "site")
    main = FakeActions("main", fail=SourceError("main", "HTTP 503", 503))
    backup = FakeActions("backup", [split])
    r = router(main, backup, dataset="corporateActions")
    got = r.fetch("corporateActions", "2024-01-01", "2024-01-31", None)
    assert got.data == [split] and got.source == "backup"
    assert [(f.rule, f.detail.split(":")[0]) for f in got.rejections] == [("source_failed", "main")]


def test_fetch_history_validated_and_sourced():
    main = FakeBars("main", ["AAA"])
    r = router(main)
    got = r.fetch("dailyBars", "AAA", "2024-01-01", "2024-01-31")
    assert list(got.data.date) == ["2024-01-02", "2024-01-03"] and set(got.data.source) == {"main"}


def test_fetch_nothing_answers():
    main = FakeActions("main", fail=SourceError("main", "down"))
    r = router(main, dataset="corporateActions")
    got = r.fetch("corporateActions", "2024-01-01", "2024-01-31", None)
    assert got.data is None and got.source is None and len(got.rejections) == 1
    with pytest.raises(ValueError, match="unknown dataset"):
        r.fetch("nope")


class FakeSeries:
    """An IndexBars, TotalReturn, MarketCaps and CorporateActions source answering from fixed data (empty when none)."""

    def __init__(self, name, index=None, tri=None, caps=None, actions=()):
        self.name = name
        self.limits = SourceLimits(calls_per_second=1.0)
        self.credentials = ()
        self._index, self._tri, self._caps, self._actions = index, tri, caps, list(actions)
        self.calls = 0

    def index_bars(self, name, start, end):
        self.calls += 1
        return self._index if self._index is not None else frame([])

    def tri(self, name, start, end):
        self.calls += 1
        return self._tri if self._tri is not None else pd.DataFrame(columns=["index", "date", "value"])

    def caps(self, day):
        self.calls += 1
        return self._caps if self._caps is not None else pd.DataFrame(columns=["symbol", "date", "market_cap"])

    def actions(self, start, end, symbols):
        self.calls += 1
        return list(self._actions)


# I-1: retries in the router


def test_failure_retried_then_used_without_failover():
    sleeps = []
    main = FakeBars("main", ["AAA"], fail=SourceError("main", "HTTP 502", 502), fail_times=1)
    backup = FakeBars("backup", ["AAA"])
    rows, rejections, used = router(main, backup, sleep=sleeps.append).fetch_day_bars(DAY, ["AAA"])
    assert used == {"AAA": "main"} and list(rows.source) == ["main"]
    assert rejections == [] and backup.calls == []
    assert main.calls == [["AAA"], ["AAA"]] and len(sleeps) == 1


def test_not_published_not_retried():
    main = FakeBars("main", ["AAA"], whole_market=True, fail=NotPublished("main", "not out yet"))
    backup = FakeBars("backup", ["AAA"])
    router(main, backup).fetch_day_bars(DAY, ["AAA"])
    assert main.calls == [None]


def test_no_data_is_its_own_rule_not_retried_and_not_a_failure():
    """A source with no data for the day (NSE's past-day 404) is a source_no_data warning, never source_failed, asked once."""
    main = FakeBars("main", ["AAA"], whole_market=True, fail=NoData("main", "2024-01-02: no file", 404))
    backup = FakeBars("backup", [])
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA"])
    assert rows.empty and used == {} and main.calls == [None]
    assert [(r.rule, r.severity) for r in rejections] == [("source_no_data", "warn"), ("missing_all_sources", "reject")]
    assert rejections[0].detail == "main: 2024-01-02: no file"
    got = router(FakeBars("main", ["AAA"], fail=NoData("main", "no file", 404)), dataset="dailyBars").fetch("dailyBars", "AAA", DAY, DAY)
    assert got.data is None and [r.rule for r in got.rejections] == ["source_no_data"]


def test_per_stock_source_stopped_after_failures_in_a_row():
    symbols = [f"S{i}" for i in range(8)]
    main = FakeBars("main", symbols, fail=SourceError("main", "HTTP 500", 500))
    backup = FakeBars("backup", symbols)
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, symbols)  # QUALITY has no maxFailuresInRow: 5
    assert [call[0] for call in main.calls[::3]] == symbols[:5] and len(main.calls) == 15  # three tries for each of five symbols
    assert set(used.values()) == {"backup"} and len(rows) == 8
    failed = [r for r in rejections if r.rule == "source_failed"]
    assert [r.symbol for r in failed] == [*symbols[:5], "*"]
    assert "stopped after 5 failures in a row" in failed[-1].detail and failed[-1].severity == "warn"


def test_failures_in_row_read_from_quality():
    symbols = [f"S{i}" for i in range(4)]
    main = FakeBars("main", symbols, fail=SourceError("main", "HTTP 500", 500))
    router(main, FakeBars("backup", symbols), quality=QUALITY | {"maxFailuresInRow": 2}).fetch_day_bars(DAY, symbols)
    assert {call[0] for call in main.calls} == {"S0", "S1"}


# I-2: chunks for per-stock sources


def test_per_stock_source_asked_in_chunks():
    symbols = [f"S{i:03d}" for i in range(120)]
    yahoo = FakeBars("yahoo", symbols[:-2], symbols_per_call=50)
    backup = FakeBars("backup", symbols)
    rows, _, used = router(yahoo, backup).fetch_day_bars(DAY, symbols)
    assert [len(call) for call in yahoo.calls] == [50, 50, 20]
    assert backup.calls == [[symbols[-2]], [symbols[-1]]]  # what the chunk didn't return goes to the next source
    assert len(rows) == 120 and sum(s == "yahoo" for s in used.values()) == 118


def test_failed_chunk_counts_once_toward_failures_in_row():
    symbols = [f"S{i:03d}" for i in range(30)]
    yahoo = FakeBars("yahoo", symbols, symbols_per_call=10, fail=SourceError("yahoo", "HTTP 500", 500))
    rows, rejections, _ = router(yahoo, FakeBars("backup", symbols), quality=QUALITY | {"maxFailuresInRow": 2}).fetch_day_bars(DAY, symbols)
    assert [call[0] for call in yahoo.calls[::3]] == ["S000", "S010"] and len(rows) == 30
    assert [r.symbol for r in rejections] == ["*", "*", "*"]  # a chunk's failure names no one stock
    assert "stopped after 2 failures in a row" in rejections[-1].detail


# I-3: empty answers fail over in fetch


def test_fetch_empty_answer_fails_over():
    main = FakeBars("main", [])
    backup = FakeBars("backup", ["AAA"])
    got = router(main, backup).fetch("dailyBars", "AAA", "2024-01-01", "2024-01-31")
    assert got.source == "backup" and set(got.data.source) == {"backup"} and len(got.data) == 2
    assert [(r.rule, r.severity, r.detail.split(":")[0]) for r in got.rejections] == [("source_empty", "warn", "main")]


def test_fetch_all_empty_returns_last_empty():
    caps = router(FakeSeries("main"), FakeSeries("backup"), dataset="marketCaps")
    got = caps.fetch("marketCaps", DAY)
    assert got.source == "backup" and got.data.empty and [r.rule for r in got.rejections] == ["source_empty", "source_empty"]


def test_fetch_empty_actions_is_an_answer():
    main, backup = FakeSeries("main"), FakeSeries("backup", actions=[Action("AAA", "2024-01-03", "split", 5.0, None, "site")])
    got = router(main, backup, dataset="corporateActions").fetch("corporateActions", "2024-01-01", "2024-01-31", None)
    assert got.data == [] and got.source == "main" and backup.calls == 0 and got.rejections == []


# M-1, M-2: the whole-market file


def test_stale_whole_market_file_is_short_day():
    main = FakeBars("main", ["AAA", "BBB", "CCC"], whole_market=True, file_day="2024-01-01")
    backup = FakeBars("backup", ["AAA", "BBB", "CCC"])
    rows, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA", "BBB", "CCC"])
    assert set(used.values()) == {"backup"} and len(rows) == 3
    assert [(r.symbol, r.date, r.rule) for r in rejections] == [("*", DAY, "SHORT_DAY")]


def test_short_day_reports_only_short_day():
    main = FakeBars("main", ["AAA", "BBB", "CCC"], whole_market=True, bad={"CCC"})  # two good rows, fewer than 3
    backup = FakeBars("backup", ["AAA", "BBB", "CCC"])
    _, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA", "BBB", "CCC"])
    assert set(used.values()) == {"backup"}
    assert [(r.symbol, r.rule) for r in rejections] == [("*", "SHORT_DAY")]


# M-4: the sample check


def test_sample_asks_the_next_source_skipping_paused():
    breaker = Breaker(trip_after=1)
    breaker.record(ok=False, rate_limited=True)
    main = FakeBars("main", ["AAA", "BBB"])
    paused = FakeBars("paused", ["AAA", "BBB"], breaker=breaker)
    third = FakeBars("third", ["AAA", "BBB", "CCC"], symbols_per_call=50)
    r = router(main, paused, third, breakers={"paused": breaker})
    got = r.sample(DAY, ["AAA", "BBB"], {"AAA": "main", "BBB": "third"})
    assert main.calls == [] and paused.calls == [] and third.calls == [["AAA"]]
    assert list(got.symbol) == ["AAA"] and list(got.source) == ["third"] and list(got.date) == [DAY]


def test_sample_drops_bad_rows():
    main = FakeBars("main", ["AAA"])
    backup = FakeBars("backup", ["AAA"], bad={"AAA"})
    assert router(main, backup).sample(DAY, ["AAA"], {"AAA": "main"}).empty


# M-6: source tagged on index bars and TRI


def test_fetch_tags_source_on_index_and_tri():
    index = frame([bar("NIFTY 50", DAY, volume=np.nan)])
    tri = pd.DataFrame({"index": ["NIFTY 50 TRI"], "date": [DAY], "value": [30000.0]})
    site = FakeSeries("site", index=index, tri=tri)
    r = Router({"site": site}, {"indexBars": ["site"], "totalReturn": ["site"]}, quality=QUALITY, sleep=no_sleep)
    assert list(r.fetch("indexBars", "NIFTY 50", DAY, DAY).data.source) == ["site"]
    assert list(r.fetch("totalReturn", "NIFTY 50 TRI", DAY, DAY).data.source) == ["site"]


# M-7: more edges


def test_duplicate_rows_from_per_stock_source_go_to_next():
    main = FakeBars("main", ["AAA", "BBB"], dup={"AAA"})
    backup = FakeBars("backup", ["AAA", "BBB"])
    _, rejections, used = router(main, backup).fetch_day_bars(DAY, ["AAA", "BBB"])
    assert used == {"AAA": "backup", "BBB": "main"}
    assert {(r.symbol, r.rule) for r in rejections} == {("AAA", "DUP_IN_BATCH")}


def test_unasked_symbol_ignored():
    main = FakeBars("main", ["AAA"], extra=["ZZZ"])
    rows, rejections, used = router(main).fetch_day_bars(DAY, ["AAA"])
    assert used == {"AAA": "main"} and list(rows.symbol) == ["AAA"] and rejections == []


def test_non_source_error_propagates():
    main = FakeBars("main", ["AAA"], fail=KeyError("close"))
    with pytest.raises(KeyError):
        router(main, FakeBars("backup", ["AAA"])).fetch_day_bars(DAY, ["AAA"])


def test_not_published_then_empty_answer_raises_not_published():
    main = FakeBars("main", ["AAA"], whole_market=True, fail=NotPublished("main", "not out yet"))
    backup = FakeBars("backup", [])  # an empty answer is a missing symbol, not a failure
    with pytest.raises(NotPublished):
        router(main, backup).fetch_day_bars(DAY, ["AAA"])


def test_a_quietly_failed_yahoo_download_fails_over():
    """Final review I-1: yfinance logs a network failure and answers an empty frame; the router must ask the next source."""
    import logging

    from marketdata.providers.yahoo import Yahoo

    def offline(tickers, **kw):
        logging.getLogger("yfinance").error("\n1 Failed download:\n['%s']: ConnectionError('reset')", tickers[0])
        return pd.DataFrame()

    yahoo = Yahoo(download=offline, limits=SourceLimits(calls_per_second=1.0, symbols_per_call=50))
    backup = FakeBars("backup", ["AAA"])
    rows, rejections, used = router(yahoo, backup).fetch_day_bars(DAY, ["AAA"])
    assert list(rows.symbol) == ["AAA"] and used == {"AAA": "backup"}
    assert [r.rule for r in rejections] == ["source_failed"] and rejections[0].detail.startswith("yahoo: ")
