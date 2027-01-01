"""Backfill fills every missing session in [start, newest], not only after the newest stored one; a span no source reaches is never
reported ok; the backfill-complete mark; a stopped backfill caught up by the update; rolled-back and refused days; resuming."""

import pytest

from marketdata.config import load_config
from marketdata.core.models import Instrument
from marketdata.services.backfill import run_backfill
from marketdata.services.run import next_run_id
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import BRIEF, INDICES, LAST, NEW, OLD, RENAMED, FakeFiles, Market, isin, ist, sources


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["indices"] = list(INDICES)
    return c


def setup(tmp_path, now=None, **market_kw):
    market = Market(now or ist(LAST), **market_kw)
    return Store.open(tmp_path / "home", read_only=False), market, sources(market)


def dates(store, symbol):
    b = store.bars(None, None, None)
    return sorted(b.date[b.symbol == symbol])


def stock_days(store):
    b = store.bars(None, None, None)
    return sorted(set(b.date[~b.symbol.isin(INDICES)]))


def test_a_rename_between_a_later_fill_and_an_earlier_one_has_its_own_day(tmp_path, cfg):
    """The later span starts on the rename's day, so no pass sees both names: the link was dated the day after the early span's first."""
    store, _, src = setup(tmp_path)
    for start in (RENAMED, "2026-08-25"):
        assert run_backfill(cfg, start, "2026-09-04", src, store, now=ist(LAST), env={}).status == "ok"
    assert store.links()[["old", "new", "date"]].values.tolist() == [[OLD, NEW, RENAMED]]


def test_backfill_from_an_earlier_start_fills_the_earlier_span(tmp_path, cfg):
    store, market, src = setup(tmp_path)
    first = run_backfill(cfg, "2026-09-07", "2026-09-11", src, store, now=ist(LAST), env={})
    assert first.status == "ok"
    for s in src.values():
        s.calls.clear()
    r = run_backfill(cfg, "2026-08-27", "2026-09-11", src, store, now=ist(LAST), env={})
    span = ["2026-08-27", "2026-08-28", "2026-08-31", RENAMED, "2026-09-02", "2026-09-03", "2026-09-04"]
    assert (r.status, r.exit_code, r.sessions) == ("ok", 0, span)
    assert [a[0] for a in src["nse_files"].asked("bars")] == span  # the stored days are not asked again
    assert stock_days(store) == [d for d in market.sessions if "2026-08-27" <= d <= "2026-09-11"]
    for name in INDICES:
        assert dates(store, name)[0] == "2026-08-27" and (name, "2026-08-27", "2026-09-04") in src["nse_files"].asked("index_bars")
    assert store.tri(INDICES[0], None, None).date.min() == "2026-08-27"
    assert "Caught up dailyBars: " + ", ".join(span) in r.summary
    assert "corporateActions: 2026-08-27 .. 2026-09-06" in r.summary and "2026-08-27 .. 2026-09-11" not in r.summary  # the span not checked

    # the rename on 09-01 inside the earlier span: one instrument under its newest symbol, linked old -> new on its day
    equity = store.instruments("equity")
    assert list(equity.symbol[equity["isin"] == isin(3)]) == [NEW] and OLD not in set(equity.symbol)
    assert len(dates(store, NEW)) == len(stock_days(store))
    links = store.links()
    assert links[["old", "new", "date"]].values.tolist() == [[OLD, NEW, RENAMED]]  # the early link the 08-27 list gave is dropped


def test_span_no_source_reaches_is_not_ok(tmp_path, cfg):
    cfg["sources"]["dailyBars"]["order"] = ["nse_files"]
    store, market, src = setup(tmp_path)
    src["nse_files"] = FakeFiles(market, history_start="2026-10-01")
    r = run_backfill(cfg, "2026-09-21", "2026-10-09", src, store, now=ist(LAST), env={})
    assert r.status != "ok" and r.exit_code == 1
    assert "2026-09-21 .. 2026-09-30" in r.summary and store.mark("backfillFrom") is None
    assert stock_days(store)[0] == "2026-10-01"


def test_stopped_backfill_caught_up_by_the_update_keeps_a_stock_listed_and_delisted_in_the_gap(tmp_path, cfg):
    cfg["historyStart"] = "2026-12-01"
    store, market, src = setup(tmp_path, brief=("2026-12-09", "2026-12-10"))

    def stop(method, *args):
        if method == "bars" and args[0] == "2026-12-07":
            raise KeyboardInterrupt

    src["nse_files"].fail = stop
    with pytest.raises(KeyboardInterrupt):
        run_backfill(cfg, "2026-12-01", None, src, store, now=ist(LAST), env={})
    src["nse_files"].fail = None
    u = run_update(cfg, ist(LAST), src, store, env={})
    assert u.sessions == ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
    assert (u.status, u.exit_code) == ("behind", 3) and any("backfill" in b for b in u.behind)
    assert dates(store, BRIEF) == ["2026-12-09", "2026-12-10"]

    b = run_backfill(cfg, "2026-12-01", None, src, store, now=ist(LAST), env={})
    assert b.status == "ok" and b.sessions == [] and store.mark("backfillFrom") == "2026-12-01"
    assert run_update(cfg, ist(LAST, "23:00"), src, store, env={}).status == "ok"


def test_rolled_back_day_is_not_ok_and_the_next_backfill_asks_it_again(tmp_path, cfg):
    store, _, src = setup(tmp_path)
    src["nse_files"].bad_rows["2026-12-09"] = 12  # 30% of the day broken: more than rejectShareRollback
    r = run_backfill(cfg, "2026-12-07", "2026-12-11", src, store, now=ist(LAST), env={})
    assert r.status == "partial" and r.exit_code == 1 and "2026-12-09" not in r.sessions
    assert "raise quality.rejectShareRollback" in r.summary and "MARKETDATA_CONFIG" in r.summary  # the way out if it never passes
    assert "point MARKETDATA_CONFIG at an override file if none is set" in r.summary
    rolled = store.issues().query("kind == 'day_rolled_back'")
    assert list(rolled.date) == ["2026-12-09"] and "2026-12-09" not in stock_days(store)
    src["nse_files"].bad_rows.clear()
    src["nse_files"].calls.clear()
    again = run_backfill(cfg, "2026-12-07", "2026-12-11", src, store, now=ist(LAST), env={})
    assert again.status == "ok" and again.sessions == ["2026-12-09"] and src["nse_files"].asked("bars") == [("2026-12-09",)]


def test_refused_instrument_rows_dont_fail_the_day(tmp_path, cfg):
    store, _, src = setup(tmp_path, brief=("2026-12-08", "2026-12-10"))
    odd = "INE777X01019"
    with store.hold(), store.write(None, next_run_id(store)) as w:
        w.upsert_instruments([Instrument(symbol="ODDIDX", kind="index", isin=odd)])
    files = src["nse_files"]
    real = files.instruments
    files.instruments = lambda as_of: [i if i.symbol != BRIEF else Instrument(symbol=BRIEF, kind="equity", isin=odd) for i in real(as_of)]
    r = run_backfill(cfg, "2026-12-07", "2026-12-11", src, store, now=ist(LAST), env={})
    assert r.sessions == ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
    assert BRIEF not in set(store.instruments("equity").symbol) and not dates(store, BRIEF)
    assert len(store.issues().query("kind == 'bars_refused' and symbol == @BRIEF")) == 3


def test_args_checked_before_any_write(tmp_path, cfg):
    store, _, src = setup(tmp_path)
    with pytest.raises(ValueError, match="after"):
        run_backfill(cfg, "2026-12-16", None, src, store, now=ist(LAST), env={})
    with pytest.raises(ValueError, match="after"):
        run_backfill(cfg, "2026-12-10", "2026-12-07", src, store, now=ist(LAST), env={})
    assert store.runs().empty and store.calendar() == {} and all(not s.calls for s in src.values())


def test_stock_pass_resumes_on_a_later_day(tmp_path, cfg):
    cfg["sources"]["dailyBars"]["order"] = ["yahoo"]
    store, market, src = setup(tmp_path, ist("2026-12-10"), stocks=12)
    yahoo = src["yahoo"]
    yahoo.fail = lambda m, *a: (_ for _ in ()).throw(KeyboardInterrupt()) if m == "history" and a[0] == "S08" else None
    with pytest.raises(KeyboardInterrupt):
        run_backfill(cfg, "2026-12-07", None, src, store, now=ist("2026-12-10"), env={})
    yahoo.fail = None
    yahoo.calls.clear()
    market.now = ist("2026-12-11")
    r = run_backfill(cfg, "2026-12-07", None, src, store, now=ist("2026-12-11"), env={})
    asked = yahoo.asked("history")
    assert [a[0] for a in asked] == ["S08", "S09", "S10", "S11"]  # the stocks done before the stop are not asked again
    assert {a[1:] for a in asked} == {("2026-12-07", "2026-12-10")}  # the pass keeps its range; the update fetches later days
    assert (r.status, r.exit_code) == ("behind", 3) and "update fetches the rest" in r.summary
