"""The newest session keeps the stocks NSE's listing file (EQUITY_L) leaves out, its ETFs: every session from 21 to 24 Dec 2026 was
stored without its 360 or so funds, the run ending ok. And an index day the first source lacks is asked of the next one."""

from dataclasses import replace

import pytest

from marketdata.config import load_config
from marketdata.errors import SourceError
from marketdata.services.backfill import run_backfill
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import INDICES, LAST, Market, ist, seed, sources

FUND, FUND_ISIN = "S20", "INF020X01019"  # one of the fake market's stocks, made a fund
DAYS = ["2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["indices"] = list(INDICES)
    return c


def setup(tmp_path, seeded=None):
    """A store and sources whose day files list FUND under a fund's ISIN and whose site list lacks it, as EQUITY_L does."""
    market = Market(ist(LAST))
    real = market.instruments
    market.instruments = lambda day: [replace(i, isin=FUND_ISIN) if i.symbol == FUND else i for i in real(day)]
    src = sources(market)
    listed = src["nse_site"].instruments
    src["nse_site"].instruments = lambda as_of: [i for i in listed(as_of) if i.symbol != FUND]
    store = Store.open(tmp_path / "home", read_only=False)
    if seeded:
        seed(store, market, seeded)
    return store, market, src


def dates(store, symbol, start="2026-12-09"):
    b = store.bars(None, start, None)
    return sorted(b.date[b.symbol == symbol])


def test_update_stores_a_fund_the_site_list_lacks_on_the_newest_session(tmp_path, cfg):
    cfg["historyStart"] = "2026-05-04"
    store, _, src = setup(tmp_path, seeded="2026-12-10")
    r = run_update(cfg, ist(LAST), src, store, env={})
    assert r.status == "ok" and dates(store, FUND) == DAYS
    assert len(dates(store, "S10")) == len(DAYS)


def test_backfill_stores_a_fund_the_site_list_lacks_on_the_newest_session(tmp_path, cfg):
    store, _, src = setup(tmp_path)
    r = run_backfill(cfg, DAYS[0], None, src, store, now=ist(LAST), env={})
    assert r.status == "ok" and dates(store, FUND) == DAYS
    equity = store.instruments("equity")
    assert list(equity["isin"][equity.symbol == FUND]) == [FUND_ISIN]


def test_the_site_list_wins_over_the_day_file_for_a_stock_both_name(tmp_path, cfg):
    store, _, src = setup(tmp_path)
    listed = src["nse_site"].instruments
    src["nse_site"].instruments = lambda as_of: [replace(i, name=f"{i.symbol} Ltd") for i in listed(as_of)]
    run_backfill(cfg, LAST, None, src, store, now=ist(LAST), env={})
    equity = store.instruments("equity").set_index("symbol")
    assert equity.name["S10"] == "S10 Ltd" and dates(store, FUND) == [LAST]


def test_a_failed_day_file_asks_the_next_source_for_the_stored_funds_too(tmp_path, cfg):
    cfg["historyStart"] = "2026-05-04"
    store, _, src = setup(tmp_path, seeded="2026-12-11")

    def down(method, *args):
        if method in ("bars", "instruments"):
            raise SourceError("nse_files", "down")

    src["nse_files"].fail = down
    run_update(cfg, ist(LAST), src, store, env={})
    assert dates(store, FUND) == DAYS and (LAST, (FUND,)) in src["yahoo"].asked("bars")


def test_backfill_asks_again_a_session_stored_without_its_funds(tmp_path, cfg):
    store, _, src = setup(tmp_path)
    run_backfill(cfg, DAYS[0], None, src, store, now=ist(LAST), env={})
    before = store.bars(None, None, None)
    fund = int(store.instruments("equity").set_index("symbol").instrument_id[FUND])
    with store.hold(), store.write(None, 90) as w:  # as the faulty runs left the store
        w._con.execute("DELETE FROM bars WHERE instrument_id = ? AND date >= ?", [fund, DAYS[2]])
    store.finish_run(90, "ok")
    assert dates(store, FUND) == DAYS[:2]
    src["nse_files"].calls.clear()
    r = run_backfill(cfg, DAYS[0], None, src, store, now=ist(LAST), env={})
    assert r.status == "ok" and [a[0] for a in src["nse_files"].asked("bars")] == DAYS[2:]
    after = store.bars(None, None, None)
    key = ["symbol", "date"]
    assert after.sort_values(key).reset_index(drop=True).equals(before.sort_values(key).reset_index(drop=True))
    src["nse_files"].calls.clear()
    run_backfill(cfg, DAYS[0], None, src, store, now=ist(LAST), env={})
    assert src["nse_files"].asked("bars") == []  # repaired: not asked again


def partial_index(src, market, lacks):
    """nse_files gives index bars but for the days in lacks; yahoo gives them all and logs its calls."""

    def files(name, start, end):
        df = market.index(name, start, end)
        return df[~df.date.isin(lacks)].reset_index(drop=True)

    asked = []

    def yahoo(name, start, end):
        asked.append((name, start, end))
        return market.index(name, start, end)

    src["nse_files"].index_bars, src["yahoo"].index_bars = files, yahoo
    return asked


def test_an_index_day_the_first_source_lacks_is_asked_of_the_next(tmp_path, cfg):
    store, market, src = setup(tmp_path)
    asked = partial_index(src, market, DAYS[:2])
    run_backfill(cfg, DAYS[0], None, src, store, now=ist(LAST), env={})
    b = store.bars(None, None, None).query("symbol == @INDICES[0]").sort_values("date")
    assert list(b.date) == DAYS and list(b.source) == ["yahoo", "yahoo", "nse_files", "nse_files"]
    assert (INDICES[0], DAYS[0], DAYS[1]) in asked  # only the span missing
    assert store.issues().query("kind == 'index_missing'").empty


def test_an_index_day_no_source_has_is_still_an_issue(tmp_path, cfg):
    store, market, src = setup(tmp_path)
    partial_index(src, market, DAYS[:2])
    full = src["yahoo"].index_bars
    src["yahoo"].index_bars = lambda *a: full(*a).query("date != @DAYS[0]").reset_index(drop=True)
    run_backfill(cfg, DAYS[0], None, src, store, now=ist(LAST), env={})
    missing = store.issues().query("kind == 'index_missing'")
    assert sorted(zip(missing.symbol, missing.date, strict=True)) == [(n, DAYS[0]) for n in sorted(INDICES)]
