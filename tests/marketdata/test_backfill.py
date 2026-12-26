"""Backfill on the fake market: by day from whole-market files, by stock from per-stock sources split at their history start,
resumable after a stop, renames linked by ISIN, actions dated as of their ex-date, and a hand-over to the daily update."""

import pytest

from marketdata.config import load_config
from marketdata.core.models import Action
from marketdata.services.backfill import chunks, run_backfill
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import DIVIDEND, FIRST, INDICES, LAST, NEW, OLD, SPLIT, FakeFiles, FakeStock, Market, isin, ist, sources


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    return c


def setup(tmp_path, now=None, **market_kw):
    market = Market(now or ist(LAST), **market_kw)
    return Store.open(tmp_path / "home", read_only=False), market, sources(market)


def stocks(store, start, end):
    b = store.bars(None, start, end)
    return b[~b.symbol.isin(INDICES)]


def test_backfill_resumes(tmp_path, cfg):
    store, market, src = setup(tmp_path)
    start = "2026-08-24"  # 15 sessions to 09-11, across the rename on 09-01
    days = [d for d in market.sessions if start <= d <= "2026-09-11"]
    files = src["nse_files"]

    def stop(method, *args):
        if method == "bars" and args[0] == days[10]:
            raise KeyboardInterrupt

    files.fail = stop
    with pytest.raises(KeyboardInterrupt):
        run_backfill(cfg, start, days[-1], src, store, now=ist(LAST), env={})
    assert store.last_session("bars") == days[9]
    files.fail = None
    files.calls.clear()
    r = run_backfill(cfg, start, days[-1], src, store, now=ist(LAST), env={})
    assert (r.status, r.exit_code) == ("ok", 0)
    assert files.asked("bars")[0] == (days[10],) and r.sessions == days[10:]
    assert len(stocks(store, start, LAST)) == len(days) * 40 and store.mark("backfillFrom") == start

    # the rename: one instrument under its newest symbol, its whole history on it, and the link old -> new
    equity = store.instruments("equity")
    renamed = equity[equity["isin"] == isin(3)]
    assert list(renamed.symbol) == [NEW] and OLD not in set(equity.symbol)
    assert len(store.bars([int(renamed.instrument_id.iloc[0])], None, None)) == len(days)


def test_a_backfill_that_fills_holes_leaves_a_rename_on_its_day(tmp_path, cfg):
    """N10: a second backfill asked only for the special sessions the calendar had lacked, and each was compared with the one before it in
    the pass, years earlier. TATAGLOBAL's rename of 2020 went to 2024-01-20, so a replay of 2021 named the stock TATAGLOBAL."""
    store, _, src = setup(tmp_path)
    run_backfill(cfg, "2026-08-24", "2026-09-11", src, store, now=ist(LAST), env={})

    def links() -> list[tuple]:
        t = store.links()
        return list(t[t.old == OLD][["new", "date", "source", "inferred"]].itertuples(index=False, name=None))

    assert links() == [(NEW, "2026-09-01", "ISIN", False)]
    holes = ["2026-08-26", "2026-09-08"]
    with store.write(None, 99) as w:
        w._con.execute("DELETE FROM bars WHERE CAST(date AS VARCHAR) IN (?, ?)", holes)
    src["nse_files"].calls.clear()
    r = run_backfill(cfg, "2026-08-24", "2026-09-11", src, store, now=ist(LAST), env={})
    assert r.sessions == holes and links() == [(NEW, "2026-09-01", "ISIN", False)]


def test_backfill_by_stock_split_at_history_start(tmp_path, cfg):
    cfg["sources"]["dailyBars"]["order"] = ["nse_files", "smartapi", "yahoo"]  # this test's order, not the packaged one
    store, market, src = setup(tmp_path, stocks=12)  # one write a stock: a short market keeps the test short
    src["nse_files"] = FakeFiles(market, history_start="2026-08-10")
    src["smartapi"] = FakeStock(market, "smartapi", history_start="2026-08-03")
    src["smartapi"].bad = {"S07"}  # all its rows rejected: rolled back to the next source
    r = run_backfill(cfg, "2026-07-27", "2026-08-14", src, store, now=ist(LAST), env={})
    assert r.status == "ok" and r.sessions[0] == "2026-08-10"
    assert ("S00", "2026-07-27", "2026-08-02") in src["yahoo"].asked("history")
    assert ("S00", "2026-08-03", "2026-08-09") in src["smartapi"].asked("history")
    assert not [a for a in src["smartapi"].asked("history") if a[1] < "2026-08-03"]
    b = stocks(store, None, None)
    s00 = b[b.symbol == "S00"].set_index("date").source
    assert set(s00[:"2026-08-02"]) == {"yahoo"} and set(s00["2026-08-03":"2026-08-09"]) == {"smartapi"}
    assert set(s00["2026-08-10":]) == {"nse_files"} and s00.index[0] == "2026-07-27"
    s07 = b[b.symbol == "S07"].set_index("date").source
    assert set(s07["2026-08-03":"2026-08-09"]) == {"yahoo"}  # smartapi's broken history was not stored
    rejected = store.issues().query("symbol == 'S07' and kind == 'OHLC'")
    assert set(rejected.source) == {"smartapi"} and len(rejected) == len(s07["2026-08-03":"2026-08-09"])

    src["yahoo"].calls.clear()  # resumable: done stocks are not asked again
    run_backfill(cfg, "2026-07-27", "2026-08-14", src, store, now=ist(LAST), env={})
    assert not src["yahoo"].asked("history")


def test_backfill_actions_seen_from_their_ex_date(tmp_path, cfg):
    store, _, src = setup(tmp_path)
    r = run_backfill(cfg, "2026-06-29", "2026-08-04", src, store, now=ist(LAST), env={})
    assert r.status == "ok"
    split, dividend = ("S01", SPLIT[1], "split"), ("S02", DIVIDEND[1], "dividend")
    stored = {(a.symbol, a.ex_date, a.kind) for a in store.actions(None, None, None)}
    assert stored == {split, dividend}
    assert dividend not in {(a.symbol, a.ex_date, a.kind) for a in store.actions(None, None, None, as_of="2026-06-30")}
    assert dividend in {(a.symbol, a.ex_date, a.kind) for a in store.actions(None, None, None, as_of=DIVIDEND[1])}
    assert store.mark("corporateActions") == "2026-08-04"


def test_backfill_keeps_an_action_given_under_an_older_symbol(tmp_path, cfg):
    """store_actions kept only actions of current symbols, so an action a source gave under a renamed stock's older symbol (a split
    before the rename) was dropped as unknown_symbol, though the writer maps the older symbol to the stock."""
    store, _, src = setup(tmp_path)
    old = Action(OLD, "2026-08-26", "split", 2.0, None, "nse_site")
    src["nse_site"].actions = lambda start, end, symbols: [old] if start <= old.ex_date <= end else []
    r = run_backfill(cfg, "2026-08-24", "2026-09-11", src, store, now=ist(LAST), env={})
    assert r.status == "ok"
    assert (NEW, old.ex_date, "split") in {(a.symbol, a.ex_date, a.kind) for a in store.actions(None, None, None)}
    assert store.issues().query("kind == 'unknown_symbol'").empty


def test_backfill_then_update_goes_on(tmp_path, cfg):
    cfg["historyStart"] = "2026-11-23"  # the backfill below covers history from its start
    store, market, src = setup(tmp_path, ist("2026-12-10"))
    r = run_backfill(cfg, "2026-11-23", None, src, store, now=ist("2026-12-10"), env={})
    assert r.status == "ok" and r.sessions[-1] == "2026-12-10" and "2026-11-24" not in r.sessions
    assert store.last_session("tri") == "2026-12-10" and len(store.bars(None, "2026-11-23", "2026-11-23")) == 42
    later = sources(Market(ist("2026-12-11")))
    u = run_update(cfg, ist("2026-12-11"), later, store, env={})
    assert u.sessions == ["2026-12-11"] and u.status == "ok"
    assert [a[:2] for a in later["nse_files"].asked("index_bars")] == [(n, "2026-12-11") for n in INDICES]


def test_backfill_without_whole_market_source(tmp_path, cfg):
    cfg["sources"]["dailyBars"]["order"] = ["yahoo"]
    store, _, src = setup(tmp_path, stocks=12)
    r = run_backfill(cfg, "2026-12-07", None, src, store, now=ist(LAST), env={})
    assert r.status == "ok" and not src["nse_files"].asked("bars")
    assert len(stocks(store, "2026-12-07", LAST)) == 6 * 12 and set(stocks(store, None, None).source) == {"yahoo"}


def test_backfill_busy(tmp_path, cfg):
    store, _, src = setup(tmp_path)
    other = Store.open(store.home, read_only=False)
    with other.hold():
        r = run_backfill(cfg, "2026-12-01", None, src, store, now=ist(LAST), env={})
    assert (r.status, r.exit_code) == ("busy", 2) and all(not s.calls for s in src.values())


def test_chunks_cut_at_new_year():
    assert chunks("2025-11-03", "2027-02-01") == [("2025-11-03", "2025-12-31"), ("2026-01-01", "2026-12-31"), ("2027-01-01", "2027-02-01")]
    assert chunks("2026-03-01", "2026-03-01") == [("2026-03-01", "2026-03-01")]


def test_a_backfill_that_raises_outside_a_step_ends_its_running_mark(tmp_path, cfg, monkeypatch):
    """An error outside a step (here storing the login refusals in finish) ends the backfill failed and clears its mark, so readers
    don't wait staleAfterHours on a run that is over."""
    store, market, src = setup(tmp_path)

    def broken(self):
        raise OSError("disk full")

    monkeypatch.setattr("marketdata.services.run.Run.remember_refusals", broken)
    with pytest.raises(OSError, match="disk full"):
        run_backfill(cfg, "2026-09-07", "2026-09-11", src, store, now=ist(LAST), env={})
    assert store.running() == {}
    assert store.runs(1).iloc[0].status == "failed" and "OSError: disk full" in store.runs(1).iloc[0].error


def test_a_long_backfill_logs_each_step_and_where_its_passes_are(tmp_path, cfg, monkeypatch, caplog):
    """A fill of hours logged nothing between its start and its summary; it now logs each step's start and end, and each pass's
    count at most every PROGRESS_SECONDS and on its last item."""
    monkeypatch.setattr("marketdata.services.run.PROGRESS_SECONDS", 0.0)
    store, market, src = setup(tmp_path)
    days = [d for d in market.sessions if "2026-08-24" <= d <= "2026-09-11"]
    with caplog.at_level("INFO", logger="marketdata.run"):
        r = run_backfill(cfg, days[0], days[-1], src, store, now=ist(LAST), env={})
    assert r.status == "ok"
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "marketdata.run"]
    for step in ("calendar", "dailyBars", "stockBars", "indexBars", "corporateActions"):
        assert f"step {step}: started" in lines and any(m.startswith(f"step {step}: done in ") for m in lines), step
    assert f"dailyBars: {len(days)} of {len(days)} ({days[-1]})" in lines
    assert any(m.startswith("dailyBars: 1 of ") for m in lines)


def test_progress_logs_at_most_every_interval_and_on_the_last_item(caplog):
    from marketdata.services.run import Progress

    clock = iter([0.0, 10.0, 70.0, 80.0, 90.0]).__next__
    with caplog.at_level("INFO", logger="marketdata.run"):
        p = Progress("pass", 4, clock=clock)
        for item in "abcd":
            p.tick(item)
    assert [rec.getMessage() for rec in caplog.records] == ["pass: 2 of 4 (b)", "pass: 4 of 4 (d)"]


def test_a_failed_step_logs_how_long_it_ran_and_no_done_line(tmp_path, cfg, monkeypatch, caplog):
    from marketdata.services import backfill
    from marketdata.services.run import StepFailed

    def fail(run, start):
        raise StepFailed("no source reaches it")

    monkeypatch.setattr(backfill, "reach_check", fail)
    store, market, src = setup(tmp_path)
    days = [d for d in market.sessions if "2026-09-07" <= d <= "2026-09-11"]
    with caplog.at_level("INFO", logger="marketdata.run"):
        r = run_backfill(cfg, days[0], days[-1], src, store, now=ist(LAST), env={})
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "marketdata.run"]
    assert r.status != "ok"
    assert "step dailyBarsReach: started" in lines
    assert any(m.startswith("step dailyBarsReach failed after ") and m.endswith(" s: StepFailed: no source reaches it") for m in lines)
    assert not any(m.startswith("step dailyBarsReach: done") for m in lines)
