"""A session a source has no data for (NSE's past-day 404, or a `<day>.missing` marker: NoData) is a holiday the calendar lacks, never
an outage: it becomes day_missing in the backfill and the update alike. A day a source keeps failing on (an outage) is never
day_missing: the failure names the ways out, the update stops there and asks it again next run."""

import pytest

from marketdata.config import load_config
from marketdata.errors import NoData, SourceError
from marketdata.services.backfill import run_backfill
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import INDICES, LAST, Market, ist, sources


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = "2026-09-01"
    return c


def no_sleep(seconds):
    pass


def setup(tmp_path, missing=()):
    market = Market(ist(LAST), stocks=12)
    market.bars = market.bars[~market.bars.date.isin(list(missing))].reset_index(drop=True)  # FakeFiles answers NoData for these
    return Store.open(tmp_path / "home", read_only=False), sources(market)


def logged(store, kind="day_missing"):
    return sorted(store.issues(kinds=[kind]).date)


def backfill(cfg, src, store, start, end=None):
    return run_backfill(cfg, start, end, src, store, now=ist(LAST), env={}, sleep=no_sleep)


def update(cfg, src, store):
    return run_update(cfg, ist(LAST, "23:00"), src, store, env={}, sleep=no_sleep)


def failing(days, error=None):
    """A fail hook: bars of these days raise error (default an HTTP 503, an outage)."""

    def fail(method, *args):
        if method == "bars" and args[0] in days:
            raise error or SourceError("fake", "HTTP 503", 503)

    return fail


def test_a_no_data_day_in_the_backfill_is_day_missing_and_the_mark_moves(tmp_path, cfg):
    store, src = setup(tmp_path, ["2026-11-10"])
    first = backfill(cfg, src, store, "2026-11-02")
    assert (first.status, store.mark("backfillFrom"), logged(store)) == ("ok", "2026-11-02", ["2026-11-10"])
    assert logged(store, "source_no_data") == ["2026-11-10"] and logged(store, "source_failed") == []
    assert [a[0] for a in src["nse_files"].asked("bars")].count("2026-11-10") == 1  # no data is not retried
    assert (backfill(cfg, src, store, "2026-09-01").status, store.mark("backfillFrom")) == ("ok", "2026-09-01")
    u = update(cfg, src, store)
    assert (u.status, u.exit_code) == ("ok", 0)


def test_a_no_data_day_in_the_update_is_day_missing_and_the_update_goes_on(tmp_path, cfg):
    store, src = setup(tmp_path, ["2026-12-08"])
    assert backfill(cfg, src, store, "2026-09-01", "2026-12-04").status == "ok" and store.mark("backfillFrom") == "2026-09-01"
    u = update(cfg, src, store)
    assert (u.status, u.exit_code) == ("ok", 0) and logged(store) == ["2026-12-08"]
    assert store.last_session("bars") == LAST
    again = update(cfg, src, store)
    assert (again.status, again.exit_code) == ("ok", 0)


def test_a_day_every_source_keeps_failing_names_its_ways_out_and_a_marker_ends_it(tmp_path, cfg):
    down = "2026-10-14"
    store, src = setup(tmp_path)
    for s in src.values():
        s.fail = failing({down})
    r = backfill(cfg, src, store, "2026-09-01")
    assert r.status == "partial" and store.mark("backfillFrom") is None and logged(store) == []
    text = " ".join(r.failed)
    assert f"a source failed on {down} and none had it" in text and "the next backfill asks it again" in text
    assert "nseFiles.localDirs" in text and f"{down}.csv" in text and f"{down}.missing" in text
    u = update(cfg, src, store)
    assert u.exit_code == 3 and any(down in b and "no stock bars" in b for b in u.behind)  # the hole is named

    for s in src.values():  # a `<day>.missing` marker in localDirs: NseFiles answers NoData for the day (test_nse_files_edges)
        s.fail = None
    src["nse_files"].fail = failing({down}, NoData("nse_files", f"{down}: no file (marked missing)", 404))
    again = backfill(cfg, src, store, "2026-09-01")
    assert (again.status, store.mark("backfillFrom"), logged(store)) == ("ok", "2026-09-01", [down])
    assert (update(cfg, src, store).status, update(cfg, src, store).exit_code) == ("ok", 0)


def test_the_update_stops_at_an_outage_day_and_the_next_update_asks_it_again(tmp_path, cfg):
    down = "2026-12-08"
    store, src = setup(tmp_path)
    assert backfill(cfg, src, store, "2026-09-01", "2026-12-04").status == "ok"
    for s in src.values():
        s.fail = failing({down})
    u = update(cfg, src, store)
    assert u.status == "partial" and logged(store) == [] and store.last_session("bars") == "2026-12-07"  # nothing stored past the hole
    text = " ".join(u.failed)
    assert f"a source failed on {down} and none had it" in text and "the next update asks it again" in text
    for s in src.values():
        s.fail = None
    clear = update(cfg, src, store)
    assert (clear.status, clear.exit_code, store.last_session("bars"), logged(store)) == ("ok", 0, LAST, [])
