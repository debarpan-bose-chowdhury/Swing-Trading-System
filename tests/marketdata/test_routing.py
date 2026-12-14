"""Routing and failover: sources asked in configured order, each for what is still missing, with fake in-memory sources."""

import numpy as np
import pandas as pd
import pytest

from marketdata.core.models import BAR_COLS, Action, SourceLimits
from marketdata.errors import NotPublished, Paused, RateLimited, SourceError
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
    """A DailyBars source over an in-memory market. fail: an exception raised on every call (an instance or a callable)."""

    def __init__(self, name, symbols=(), whole_market=False, history_start="2007-09-17", fail=None, breaker=None, bad=()):
        self.name = name
        self.limits = SourceLimits(calls_per_second=1.0, history_start=history_start)
        self.credentials = ()
        self.whole_market = whole_market
        self.symbols = list(symbols)
        self.bad = set(bad)  # symbols served with high below low
        self.fail = fail
        self.breaker = breaker
        self.calls: list[list[str] | None] = []

    def bars(self, day, symbols):
        self.calls.append(None if symbols is None else list(symbols))
        if self.fail is not None:
            if self.breaker is not None:  # as the HTTP client does
                self.breaker.record(ok=False, rate_limited=isinstance(self.fail, RateLimited))
            raise self.fail
        wanted = self.symbols if symbols is None else [s for s in symbols if s in self.symbols]
        return frame([bar(s, day, high=1.0) if s in self.bad else bar(s, day) for s in wanted])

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


def router(*sources, order=None, breakers=None):
    registry = {s.name: s for s in sources}
    return Router(registry, {"dailyBars": order or list(registry)}, quality=QUALITY, breakers=breakers)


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
    assert len(main.calls) == 5  # the breaker opened on the fifth: the main is not called again in the run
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
    r = Router({"main": main, "backup": backup}, {"corporateActions": ["main", "backup"]}, quality=QUALITY)
    got = r.fetch("corporateActions", "2024-01-01", "2024-01-31", None)
    assert got.data == [split] and got.source == "backup"
    assert [(f.rule, f.detail.split(":")[0]) for f in got.rejections] == [("source_failed", "main")]


def test_fetch_history_validated_and_sourced():
    main = FakeBars("main", ["AAA"])
    r = Router({"main": main}, {"dailyBars": ["main"]}, quality=QUALITY)
    got = r.fetch("dailyBars", "AAA", "2024-01-01", "2024-01-31")
    assert list(got.data.date) == ["2024-01-02", "2024-01-03"] and set(got.data.source) == {"main"}


def test_fetch_nothing_answers():
    main = FakeActions("main", fail=SourceError("main", "down"))
    r = Router({"main": main}, {"corporateActions": ["main"]}, quality=QUALITY)
    got = r.fetch("corporateActions", "2024-01-01", "2024-01-31", None)
    assert got.data is None and got.source is None and len(got.rejections) == 1
    with pytest.raises(ValueError, match="unknown dataset"):
        r.fetch("nope")
