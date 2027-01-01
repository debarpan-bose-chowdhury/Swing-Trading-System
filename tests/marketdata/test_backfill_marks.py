"""The backfill-complete mark moves down only when a run joins the span already covered, and the update's history check finds a hole
the mark claims; a backfill that ends in the past stores no today-only instrument list, and a day's rows of a symbol the store
doesn't hold are left out rather than failing the day; the backfill's per-stock actions pass asks only the span it hasn't checked."""

from unittest.mock import patch

import pandas as pd
import pytest

from marketdata.config import load_config
from marketdata.services.backfill import run_backfill
from marketdata.services.run import next_run_id
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import DIVIDEND, FIRST, INDICES, LAST, NEW, OLD, RENAMED, FakeYahoo, Market, isin, ist, seed, sources


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    return c


def setup(tmp_path, now=None, **market_kw):
    market = Market(now or ist(LAST), **market_kw)
    return Store.open(tmp_path / "home", read_only=False), market, sources(market)


def dates(store, symbol):
    b = store.bars(None, None, None)
    return sorted(b.date[b.symbol == symbol])


def test_an_earlier_span_that_doesnt_reach_the_covered_one_leaves_the_mark(tmp_path, cfg):
    cfg["historyStart"] = "2026-11-02"
    store, _, src = setup(tmp_path, stocks=12)
    assert run_backfill(cfg, "2026-12-01", None, src, store, now=ist(LAST), env={}).status == "ok"
    r = run_backfill(cfg, "2026-11-02", "2026-11-13", src, store, now=ist(LAST), env={})
    assert store.mark("backfillFrom") == "2026-12-01"  # 11-16 .. 11-30 lie between: the mark can't claim them
    assert "backfillFrom stays 2026-12-01" in r.summary
    u = run_update(cfg, ist(LAST, "23:00"), src, store, env={})
    assert (u.status, u.exit_code) == ("behind", 3) and any(b.startswith("history: backfilled from 2026-12-01") for b in u.behind)

    # ends on 11-30, the session before 12-01: it joins the covered span, so the mark moves to its start
    j = run_backfill(cfg, "2026-11-02", "2026-11-30", src, store, now=ist(LAST), env={})
    assert j.sessions[0] == "2026-11-16" and store.mark("backfillFrom") == "2026-11-02"
    assert run_update(cfg, ist(LAST, "23:30"), src, store, env={}).status == "ok"


def test_history_check_finds_a_hole_the_mark_claims(tmp_path, cfg):
    cfg["historyStart"] = FIRST
    store = Store.open(tmp_path / "home", read_only=False)
    market = Market(ist(LAST))
    hole = ["2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08", "2026-10-09"]
    market.bars = market.bars[~market.bars.date.isin(hole)].reset_index(drop=True)
    seed(store, market, LAST)  # backfillFrom = FIRST, as a run of the old rule could leave it over a hole
    src = sources(market)
    u = run_update(cfg, ist(LAST, "23:00"), src, store, env={})
    assert (u.status, u.exit_code) == ("behind", 3)
    assert any("2026-10-05 .. 2026-10-09" in b and "no stock bars" in b for b in u.behind)

    with store.hold(), store.write(None, next_run_id(store)) as w:  # a holiday the calendar lacks, logged by a day pass
        for day in hole:
            w.log_issue("day_missing", "no source gave any bar", date=day)
    assert run_update(cfg, ist(LAST, "23:30"), src, store, env={}).status == "ok"


def test_backfill_to_a_past_day_then_an_update_across_a_rename(tmp_path, cfg):
    cfg["historyStart"] = "2026-08-24"
    now = ist("2026-09-04")
    store, _, src = setup(tmp_path, now, stocks=12)  # nse_site serves today's list only, as EQUITY_L does
    b = run_backfill(cfg, "2026-08-24", "2026-08-28", src, store, now=now, env={})
    assert b.status == "ok"
    equity = store.instruments("equity")
    assert list(equity.symbol[equity["isin"] == isin(3)]) == [OLD]  # today's NEWCO not stored as of 08-28
    assert not src["nse_site"].asked("instruments")
    u = run_update(cfg, now, src, store, env={})
    assert (u.status, u.exit_code) == ("ok", 0) and u.sessions == ["2026-08-31", RENAMED, "2026-09-02", "2026-09-03", "2026-09-04"]
    links = store.links()
    assert links[["old", "new", "date"]].values.tolist() == [[OLD, NEW, RENAMED]]
    assert len(dates(store, NEW)) == 10


def _renamed_too_early(tmp_path, cfg, day):
    """A store in which the old rule stored today's list, with its rename OLD -> NEW dated day, before the sessions from 2026-08-31 on,
    and the update that follows: (store, the update's result)."""
    cfg["historyStart"] = "2026-08-24"
    now = ist("2026-09-04")
    store, market, src = setup(tmp_path, now, stocks=12)
    assert run_backfill(cfg, "2026-08-24", "2026-08-28", src, store, now=now, env={}).status == "ok"
    with store.hold(), store.write("2026-08-28", next_run_id(store)) as w:
        w.add_links(pd.DataFrame({"old": [OLD], "new": [NEW], "date": [day]}), "ISIN")
        w.upsert_instruments(market.instruments("2026-09-04"))
    u = run_update(cfg, now, src, store, env={})
    assert u.sessions[0] == "2026-08-31" and not any(f.startswith("dailyBars") for f in u.failed)
    return store, u


def test_a_rename_stored_too_early_is_taken_back_and_no_bar_is_lost(tmp_path, cfg):
    store, u = _renamed_too_early(tmp_path, cfg, "2026-08-28")  # the list of 08-31 still says OLD: NEW -> OLD, then OLD -> NEW on 09-01
    assert store.issues(kinds=["bars_refused"]).empty
    assert [d for d in dates(store, NEW) if d > "2026-08-28"] == u.sessions and not dates(store, OLD)
    assert store.links().query("old == @OLD").date.tolist() == [RENAMED]


def test_day_rows_of_a_symbol_the_store_doesnt_hold_are_left_out(tmp_path, cfg):
    store, _ = _renamed_too_early(tmp_path, cfg, "2026-08-31")  # there and back on one day: neither name is the newer
    unknown = store.issues(kinds=["bars_refused"])
    assert len(unknown) and set(unknown.symbol) <= {OLD, NEW}
    assert len(set(store.bars(None, "2026-08-31", "2026-08-31").symbol)) >= 11


def test_per_stock_actions_pass_asks_only_the_span_not_checked(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-10"), stocks=12)
    src["yahoo"] = FakeYahoo(market)
    run_backfill(cfg, "2026-12-07", None, src, store, now=ist("2026-12-10"), env={})
    assert [a[:2] for a in src["yahoo"].asked("actions")] == [("2026-12-07", "2026-12-10")]
    src["yahoo"].calls.clear()
    market.now = ist("2026-12-11")
    run_backfill(cfg, "2026-12-07", None, src, store, now=ist("2026-12-11"), env={})
    assert not src["yahoo"].asked("actions")  # the newest session moved; the span checked didn't
    run_backfill(cfg, "2026-12-01", None, src, store, now=ist("2026-12-11"), env={})
    assert [a[:2] for a in src["yahoo"].asked("actions")] == [("2026-12-01", "2026-12-06")]  # up to the day before the span checked
    assert store.mark("backfillPerStock") == "2026-12-01 2026-12-10"


def test_a_trading_stock_yahoo_gave_no_answer_for_is_asked_again(tmp_path, cfg):
    """Yahoo says "possibly delisted" for a stock that trades when it fails for a moment: once more in the run, then every backfill
    until it answers; a stock that left the market is not asked again."""
    store, market, src = setup(tmp_path, ist("2026-12-10"), stocks=12)
    src["nse_site"].actions = lambda *a: []  # the dividend is Yahoo's alone
    yahoo = src["yahoo"] = FakeYahoo(market)
    sym, ex, _ = DIVIDEND
    start = (pd.Timestamp(ex) - pd.Timedelta(days=5)).date().isoformat()

    def ask():
        run_backfill(cfg, start, None, src, store, now=ist("2026-12-10"), env={})

    def paid():
        return sum(a.kind == "dividend" for a in store.actions(None, start, "2026-12-10"))

    yahoo.silent = [{sym}, {sym}]
    ask()
    assert [len(a[2]) for a in yahoo.asked("actions")] == [12, 1] and paid() == 0
    assert store.mark("backfillPerStockMissed") == sym
    assert sym in " ".join(store.issues(kinds=["source_empty"]).detail)
    yahoo.calls.clear()
    ask()
    assert [a[2] for a in yahoo.asked("actions")] == [(sym,)] and paid() == 1 and store.mark("backfillPerStockMissed") == ""
    yahoo.calls.clear()
    ask()
    assert not yahoo.asked("actions")


def test_a_stock_that_stopped_trading_is_not_asked_again(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-10"), stocks=12)
    yahoo = src["yahoo"] = FakeYahoo(market)
    with patch("marketdata.services.backfill.alive_symbols", return_value=set()):
        yahoo.silent = [{DIVIDEND[0]}]
        run_backfill(cfg, "2026-12-07", None, src, store, now=ist("2026-12-10"), env={})
    assert len(yahoo.asked("actions")) == 1 and store.mark("backfillPerStockMissed") == ""
