"""A holiday the calendar lacks (a session no source has any bar for) never stops the backfill mark: a day already logged day_missing
is not asked again, and an empty day ending a pass is day_missing when the next session's stock bars are already stored. A chunked
first fill done later chunk first leaves one link for a rename, on its own day."""

import pytest

from marketdata.config import load_config
from marketdata.services.backfill import run_backfill
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import FIRST, INDICES, LAST, NEW, OLD, RENAMED, Market, ist, sources


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    return c


def setup(tmp_path, missing=()):
    market = Market(ist(LAST), stocks=12)
    market.bars = market.bars[~market.bars.date.isin(list(missing))].reset_index(drop=True)  # no source has a bar for these
    return Store.open(tmp_path / "home", read_only=False), sources(market)


def logged(store):
    return sorted(store.issues(kinds=["day_missing"]).date)


def clear(src):
    for s in src.values():
        s.calls.clear()


def test_a_logged_missing_day_after_the_last_hole_doesnt_stop_the_mark(tmp_path, cfg):
    cfg["historyStart"] = "2026-09-01"
    store, src = setup(tmp_path, ["2026-11-10"])
    first = run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})
    assert first.status == "ok" and store.mark("backfillFrom") == "2026-11-02" and logged(store) == ["2026-11-10"]
    clear(src)
    r = run_backfill(cfg, "2026-09-01", None, src, store, now=ist(LAST), env={})  # the note's remedy: no --to
    assert (r.status, r.exit_code) == ("ok", 0) and store.mark("backfillFrom") == "2026-09-01"
    assert "2026-11-10" not in [a[0] for a in src["nse_files"].asked("bars")]  # logged day_missing: not asked again
    u = run_update(cfg, ist(LAST, "23:00"), src, store, env={})
    assert (u.status, u.exit_code) == ("ok", 0)

    clear(src)  # the complete backfill again: nothing to fetch, and ok
    again = run_backfill(cfg, "2026-09-01", None, src, store, now=ist(LAST), env={})
    assert (again.status, again.exit_code, again.sessions) == ("ok", 0, [])
    assert not any(s.asked("bars") or s.asked("history") for s in src.values() if hasattr(s, "history"))


def test_a_chunk_ending_on_a_missing_day_joins_once_the_next_session_is_stored(tmp_path, cfg):
    cfg["historyStart"] = "2026-09-01"
    store, src = setup(tmp_path, ["2026-10-30"])
    early = run_backfill(cfg, "2026-09-01", "2026-10-30", src, store, now=ist(LAST), env={})
    assert early.status == "partial" and store.mark("backfillFrom") is None  # 11-02 not stored yet: 10-30 may only be late
    assert logged(store) == []
    assert run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={}).status == "ok"
    assert store.mark("backfillFrom") == "2026-11-02"
    r = run_backfill(cfg, "2026-09-01", "2026-10-30", src, store, now=ist(LAST), env={})
    assert (r.status, r.exit_code) == ("ok", 0) and store.mark("backfillFrom") == "2026-09-01"
    assert logged(store) == ["2026-10-30"]
    assert run_update(cfg, ist(LAST, "23:00"), src, store, env={}).status == "ok"
    clear(src)
    again = run_backfill(cfg, "2026-09-01", None, src, store, now=ist(LAST), env={})
    assert (again.status, again.sessions) == ("ok", []) and not src["nse_files"].asked("bars")


def test_later_chunk_first_leaves_one_link_on_the_rename_day(tmp_path, cfg):
    cfg["historyStart"] = FIRST
    store, src = setup(tmp_path)
    assert run_backfill(cfg, RENAMED, None, src, store, now=ist(LAST), env={}).status == "ok"
    assert run_backfill(cfg, FIRST, "2026-08-31", src, store, now=ist(LAST), env={}).status == "ok"
    assert run_update(cfg, ist(LAST, "23:00"), src, store, env={}).status == "ok"
    links = store.links()
    assert links[["old", "new", "date"]].values.tolist() == [[OLD, NEW, RENAMED]]


def test_a_link_seen_across_two_sessions_replaces_a_later_inferred_one(tmp_path, cfg):
    """A pass that starts after the rename dates its link on its first day (an upper bound); the pass that later sees both sessions
    links the rename on its own day, and that link replaces the inferred one."""
    cfg["historyStart"] = FIRST
    store, src = setup(tmp_path)
    assert run_backfill(cfg, FIRST, "2026-08-28", src, store, now=ist(LAST), env={}).status == "ok"
    assert run_backfill(cfg, "2026-09-10", None, src, store, now=ist(LAST), env={}).status == "ok"
    assert store.links()[["old", "new", "date"]].values.tolist() == [[OLD, NEW, "2026-09-10"]]
    assert run_backfill(cfg, FIRST, None, src, store, now=ist(LAST), env={}).status == "ok"  # fills 08-31 .. 09-09
    assert run_update(cfg, ist(LAST, "23:00"), src, store, env={}).status == "ok"
    assert store.links()[["old", "new", "date"]].values.tolist() == [[OLD, NEW, RENAMED]]


def test_an_outage_is_never_logged_as_a_holiday(tmp_path, cfg):
    """A day every source failed on (not "not published", not empty) stays a hole: no day_missing, the pass fails, and the next
    backfill asks it again and fills it."""
    from marketdata.errors import SourceError

    cfg["historyStart"] = "2026-09-01"
    store, src = setup(tmp_path)
    assert run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={}).status == "ok"
    down = {"2026-10-14", "2026-10-30"}  # one inside the chunk, one ending it

    def outage(method, *args):
        if method == "bars" and args[0] in down:
            raise SourceError("fake", "HTTP 503")

    for s in src.values():
        s.fail = outage
    r = run_backfill(cfg, "2026-09-01", None, src, store, now=ist(LAST), env={}, sleep=lambda s: None)
    assert r.status != "ok" and logged(store) == [] and store.mark("backfillFrom") == "2026-11-02"
    assert run_update(cfg, ist(LAST, "23:00"), src, store, env={}, sleep=lambda s: None).exit_code == 3  # the holes keep it behind
    for s in src.values():
        s.fail = None
    clear(src)
    again = run_backfill(cfg, "2026-09-01", None, src, store, now=ist(LAST), env={})
    assert (again.status, store.mark("backfillFrom")) == ("ok", "2026-09-01") and logged(store) == []
    assert sorted(a[0] for a in src["nse_files"].asked("bars")) == sorted(down)  # only the holes are asked
    assert run_update(cfg, ist(LAST, "23:00"), src, store, env={}).status == "ok"


def test_a_year_no_source_lists_gets_its_holidays_from_the_day_files(tmp_path, cfg, monkeypatch):
    """The holiday master starts in 2011: before that a weekday holiday counted as a session, and the index pass logged it
    index_missing (268 on the 2007 fill). A day_missing day with no index bar either, of a year before HOLIDAY_LISTS_FROM with no
    stored calendar day, is now stored as a holiday."""
    from marketdata.services import reference

    monkeypatch.setattr(reference, "HOLIDAY_LISTS_FROM", 2027)  # the fake market's year stands for one before 2011
    cfg["historyStart"] = "2026-09-01"
    store, src = setup(tmp_path, ["2026-11-10", "2026-11-12"])
    market = src["nse_files"].market
    index = market.index
    market.index = lambda name, start, end: index(name, start, end).query("date != '2026-11-10'")  # 11-12: an index bar, so a session
    for s in src.values():
        if hasattr(s, "holidays"):
            s.holidays = lambda year: {}  # no source lists this year
    r = run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})
    cal = store.calendar()
    assert cal.get("2026-11-10") == "holiday" and "2026-11-12" not in cal  # 11-12 had index bars: a session, not a holiday
    assert any(n.strip().startswith("holidays: ") and "inferred from the day files for 2026" in n for n in r.summary.splitlines())


def test_a_special_session_is_no_list_and_each_years_holidays_are_stored_with_its_index_bars(tmp_path, cfg, monkeypatch):
    """2009 and 2010 hold a special session the backfill adds itself, so their 30 holidays were never stored (S1-BT-019); and a run
    stopped after the index bars asked them all again (R2-031)."""
    from marketdata.services import reference

    monkeypatch.setattr(reference, "HOLIDAY_LISTS_FROM", 2027)
    monkeypatch.setattr(reference, "SPECIAL_SESSIONS", ("2026-11-07",))  # a Saturday
    cfg["historyStart"] = "2026-09-01"
    store, src = setup(tmp_path, ["2026-11-10"])
    market = src["nse_files"].market
    index = market.index
    market.index = lambda name, start, end: index(name, start, end).query("date != '2026-11-10'")
    for s in src.values():
        if hasattr(s, "holidays"):
            s.holidays = lambda year: {}
    whole = reference.inferred_holidays_step
    monkeypatch.setattr(reference, "inferred_holidays_step", lambda run, through=None: whole(run, through) if through else None)
    run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})  # as if stopped before the last holiday step
    assert store.calendar().get("2026-11-07") == "special" and store.calendar().get("2026-11-10") == "holiday"


def test_a_year_with_a_stored_calendar_day_or_from_2011_gets_no_inferred_holiday(tmp_path, cfg, monkeypatch):
    from marketdata.services import reference

    cfg["historyStart"] = "2026-09-01"
    store, src = setup(tmp_path, ["2026-11-10"])
    market = src["nse_files"].market
    index = market.index
    market.index = lambda name, start, end: index(name, start, end).query("date != '2026-11-10'")
    for s in src.values():
        if hasattr(s, "holidays"):
            s.holidays = lambda year: {}
    run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})  # 2026 is after HOLIDAY_LISTS_FROM: a list that failed
    assert "2026-11-10" not in store.calendar()
    monkeypatch.setattr(reference, "HOLIDAY_LISTS_FROM", 2027)
    with store.hold(), store.write(None, 99) as w:
        w.set_calendar({"2026-01-26": "holiday"})  # the year has a list
    run_backfill(cfg, "2026-09-01", None, src, store, now=ist(LAST), env={})
    assert "2026-11-10" not in store.calendar()


def test_days_whose_bar_was_refused_are_asked_again_once_the_stock_is_let_in(tmp_path, cfg):
    """28 ETFs were refused on the 2007 fill (an ISIN change read as another security), so their bars of those days were left out
    while the days counted as stored. The next backfill asks those days again and, the stock let in, stores their bars."""
    store, src, symbol, real, refused = _refused_fill(tmp_path, cfg)
    src["nse_files"].market.instruments = real  # the fix lets it in
    clear(src)
    fixed = run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})
    assert fixed.sessions == refused
    sid = int(store.instruments("equity").query("symbol == @symbol").instrument_id.iloc[0])
    assert set(refused) <= store.bar_dates("2026-11-02", LAST, [sid])


def test_a_stock_refused_for_good_is_asked_again_once(tmp_path, cfg):
    store, src, _, _, refused = _refused_fill(tmp_path, cfg)
    clear(src)
    assert run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={}).sessions == refused  # refused again
    clear(src)
    assert run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={}).sessions == []


def _refused_fill(tmp_path, cfg):
    """A fill in which one stock, held before, is refused from 2026-11-16 on (its ISIN now an index's, as an ETF's new ISIN was read
    as another security): (store, sources, its symbol, the real instrument lists, the days refused)."""
    from marketdata.core.models import Instrument
    from marketdata.services.run import next_run_id

    cfg["historyStart"] = "2026-09-01"
    store, src = setup(tmp_path)
    market = src["nse_files"].market
    odd, real, symbol, changed = "INE777X01019", market.instruments, market.symbol(3, LAST), "2026-11-16"
    with store.hold(), store.write(None, next_run_id(store)) as w:
        w.upsert_instruments([Instrument(symbol="ODDIDX", kind="index", isin=odd)])
    market.instruments = lambda day: [
        Instrument(symbol=symbol, kind="equity", isin=odd, series="EQ") if i.symbol == symbol and day >= changed else i for i in real(day)
    ]
    run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})
    refused = sorted(set(store.issues(kinds=["bars_refused"]).query("symbol == @symbol").date))
    assert refused and refused[0] == changed and symbol in set(store.instruments("equity").symbol)
    return store, src, symbol, real, refused


def test_a_halted_session_logged_missing_is_asked_again_and_its_short_file_stored(tmp_path, cfg, monkeypatch):
    """2009-05-18: NSE halted the market minutes after it opened, so its file holds 578 stocks, under minStocksPerDay. It was refused as
    SHORT_DAY and logged day_missing; named in HALTED_SESSIONS it is asked again and stored, and no other short day is."""
    from marketdata.core import validate
    from marketdata.services import backfill

    halted, short = "2026-11-10", "2026-11-12"
    store, src = setup(tmp_path, [halted, short])
    run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})
    assert logged(store) == [halted, short]
    whole = src["nse_files"].market
    fresh = type(whole)(ist(LAST))
    for s in src.values():
        if hasattr(s, "market"):
            s.market = fresh
    full = src["nse_files"].bars
    src["nse_files"].bars = lambda day, symbols: full(day, symbols).head(6) if day in (halted, short) else full(day, symbols)
    for module in (validate, backfill):
        monkeypatch.setattr(module, "HALTED_SESSIONS", (halted,))
    cfg["sources"]["dailyBars"]["order"] = ["nse_files"]
    run_backfill(cfg, "2026-11-02", None, src, store, now=ist(LAST), env={})
    stocks = {day: [s for s in store.bars(None, day, day).symbol if not s.startswith("NIFTY")] for day in (halted, short)}  # an index keeps its row
    assert len(stocks[halted]) == 6 and not stocks[short]
