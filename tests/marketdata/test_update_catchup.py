"""The update's catch-up through the day pass (each missed session's whole-market instrument list stored with its bars), the
backfill-complete mark, the dormant-stock rule, corporate actions (the tape window, the per-stock fallback) and the index checks."""

import math
from dataclasses import replace

import pandas as pd
import pytest

from marketdata.config import load_config
from marketdata.core.models import Action, Instrument
from marketdata.errors import NotPublished, SourceError
from marketdata.services.run import next_run_id
from marketdata.services.steps import upsert_apart
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import BRIEF, FIRST, INDICES, NEW, OLD, RENAMED, FakeYahoo, Market, isin, ist, seed, sources


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    return c


def setup(tmp_path, now, through="2026-12-07", backfilled=True, **market_kw):
    store = Store.open(tmp_path / "home", read_only=False)
    market = Market(now, **market_kw)
    seed(store, market, through, backfilled=backfilled)
    return store, market, sources(market)


def write(store, day=None):
    """A write outside a run (a test's own change to the store)."""
    return store.write(day, next_run_id(store))


def raiser(exc, method, day=None):
    def fail(m, *args):
        if m == method and (day is None or args[0] == day):
            raise exc

    return fail


def stock_dates(store, symbol):
    b = store.bars(None, None, None)
    return sorted(b.date[b.symbol == symbol])


def test_gap_caught_up_stores_a_stock_listed_and_delisted_inside_it(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"), brief=("2026-12-09", "2026-12-10"))
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.sessions) == ("ok", ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"])
    assert stock_dates(store, BRIEF) == ["2026-12-09", "2026-12-10"]
    assert BRIEF in set(store.instruments("equity").symbol)
    assert [a[0] for a in src["nse_files"].asked("instruments")] == r.sessions  # each day's own file; the newest joins it with the site's


def test_rename_inside_the_gap_linked_on_its_day(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-09-02"), through="2026-08-27")
    gap = ["2026-08-31", RENAMED, "2026-09-02"]
    src["nse_files"].fail = lambda m, *a: (_ for _ in ()).throw(NotPublished("nse_files", "gone")) if m == "bars" and a[0] in gap else None
    src["smartapi"].hide = src["yahoo"].hide = set(gap)
    first = run_update(cfg, ist("2026-09-02"), src, store, env={})
    assert first.sessions == ["2026-08-28"] and first.status == "partial"
    assert store.links().empty and store.mark("instruments") == "2026-08-27"  # today's list waits for the bars before it
    assert any("instruments" in n and "waits" in n for n in first.summary.splitlines())

    src["nse_files"].fail = None
    src["smartapi"].hide = src["yahoo"].hide = set()
    r = run_update(cfg, ist("2026-09-02", "23:00"), src, store, env={})
    assert r.status == "ok" and r.sessions == gap
    assert store.links()[["old", "new", "date"]].values.tolist() == [[OLD, NEW, RENAMED]]
    equity = store.instruments("equity")
    assert list(equity.symbol[equity["isin"] == isin(3)]) == [NEW] and len(stock_dates(store, NEW)) == len(stock_dates(store, "S00"))


def test_update_behind_until_a_backfill_covers_history_start(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"), backfilled=False)
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.exit_code) == ("behind", 3) and len(r.sessions) == 5  # still stores what it can
    assert f"no backfill has finished yet; run python -m marketdata backfill --from {FIRST}" in r.summary
    with store.hold(), write(store) as w:
        w.set_mark("backfillFrom", "2026-06-01")  # a backfill from a later start than historyStart
    r = run_update(cfg, ist("2026-12-14", "22:00"), src, store, env={})
    assert (r.status, r.exit_code) == ("behind", 3) and any("backfilled from 2026-06-01 only" in b and FIRST in b for b in r.behind)
    with store.hold(), write(store) as w:
        w.set_mark("backfillFrom", FIRST)
    assert run_update(cfg, ist("2026-12-14", "23:00"), src, store, env={}).status == "ok"


def test_missed_session_no_source_has_is_day_missing(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    src["nse_files"].fail = raiser(NotPublished("nse_files", "gone"), "bars", "2026-12-09")
    src["smartapi"].hide = src["yahoo"].hide = {"2026-12-09"}
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert "2026-12-09" not in r.sessions and r.sessions[-1] == "2026-12-14"
    missing = store.issues().query("kind == 'day_missing'")
    assert list(missing.date) == ["2026-12-09"]


def test_dormant_stock_not_asked_of_per_stock_sources_but_a_relisted_one_is(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"), halted={"S38": "2026-11-20", "S39": "2026-11-20"})
    with store.hold(), write(store, "2026-12-10") as w:
        w.upsert_instruments([Instrument(symbol="S39", kind="equity", isin=isin(39), series="EQ", listed="2026-12-10")])
    src["nse_files"].fail = raiser(SourceError("nse_files", "HTTP 500", 500), "bars")
    run_update(cfg, ist("2026-12-14"), src, store, env={}, sleep=lambda s: None)
    asked = {s for _, symbols in src["smartapi"].asked("bars") for s in symbols}
    assert "S38" not in asked and "S00" in asked
    assert {d for d, symbols in src["smartapi"].asked("bars") if "S39" in symbols} == {"2026-12-10", "2026-12-11", "2026-12-14"}
    assert not store.issues().query("kind == 'missing_all_sources' and symbol == 'S38'").shape[0]


def test_actions_window_padding_first_seen_and_mark(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    late = Action("S05", "2026-12-09", "dividend", None, 2.0, "nse_site")
    src["nse_site"].actions = lambda start, end, symbols: [late] if start <= late.ex_date <= end else []
    run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert src["nse_files"].asked("actions") == [("2026-11-17", "2026-12-14")]  # 13 sessions before 12-07, the 11-24 holiday skipped
    assert store.mark("corporateActions") == "2026-12-14"
    seen = lambda as_of: {(a.symbol, a.ex_date) for a in store.actions(None, None, None, as_of=as_of)}
    assert ("S05", "2026-12-09") in seen("2026-12-14") and ("S05", "2026-12-09") not in seen("2026-12-11")


def test_per_stock_actions_only_as_a_fallback_and_for_alive_stocks(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-11"), halted={"S39": "2026-11-20"})
    src["yahoo"] = FakeYahoo(market, batch=10)
    run_update(cfg, ist("2026-12-11"), src, store, env={})
    assert not src["yahoo"].asked("actions")  # the whole-market and site sources answered

    later = sources(Market(ist("2026-12-14"), halted={"S39": "2026-11-20"}))
    later["yahoo"] = FakeYahoo(later["nse_files"].market, batch=10)
    for name in ("nse_files", "nse_site"):
        later[name].fail = raiser(SourceError(name, "HTTP 500", 500), "actions")
    r = run_update(cfg, ist("2026-12-14"), later, store, env={}, sleep=lambda s: None)
    batches = later["yahoo"].asked("actions")
    asked = [s for *_, symbols in batches for s in symbols]
    assert len(batches) == 4 and len(asked) == 39 and "S39" not in asked  # 39 alive stocks, 10 a batch
    assert r.status == "ok" and store.mark("corporateActions") == "2026-12-14"


def test_backup_source_never_overwrites_a_stored_action(tmp_path, cfg):
    """A later source added any action whose key the store held only for start .. end and under the current symbol, so one in the
    first source's padded window, or given under an older symbol, overwrote the action the first source had stored."""
    cfg["sources"]["corporateActions"]["order"] = ["nse_files", "nse_site", "yahoo"]  # this test's order: nse_site is the backup
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    padded, renamed = ("S05", "2026-11-20", "dividend"), (NEW, "2026-12-09", "dividend")
    with store.hold(), write(store, "2026-12-07") as w:
        w.upsert_actions([Action(*padded, None, 2.0, "nse_files"), Action(*renamed, None, 1.0, "nse_files")], "2026-12-07")
    src["nse_site"].whole_market = True  # a second whole-market source: asked over the same padded window
    src["nse_site"].actions = lambda start, end, symbols: [
        Action(*padded, None, 9.0, "nse_site"),
        Action(OLD, "2026-12-09", "dividend", None, 7.0, "nse_site"),  # the renamed stock under its older symbol
    ]
    run_update(cfg, ist("2026-12-14"), src, store, env={})
    got = {(a.symbol, a.ex_date, a.kind): (a.amount, a.source) for a in store.actions(None, "2026-11-01", None)}
    assert got[padded] == (2.0, "nse_files") and got[renamed] == (1.0, "nse_files")


def share_factor(store, symbol, day):
    """The product of a stock's stored splits and bonuses on one ex-date: what the adjustment divides earlier prices by."""
    return math.prod(a.ratio for a in store.actions(None, "2026-11-01", None) if (a.symbol, a.ex_date) == (symbol, day) and a.kind != "dividend")


def test_a_same_day_split_and_bonus_are_one_event_across_sources(tmp_path, cfg):
    """store_actions keyed an action (stock, ex-date, kind), so one source's bonus and another's split for the same event were both
    stored and multiplied: the NSE site's bonus 1:1 (2) and NSE files' split 2 (from prev_close) gave 4. A day's splits and bonuses
    are now one group: the first source that gives the group (or the store) keeps it whole, and a later one adds nothing to it."""
    day = "2026-12-09"
    store, _, src = setup(tmp_path, ist("2026-12-14"))  # the packaged order: nse_site, then nse_files
    src["nse_site"].actions = lambda start, end, symbols: [
        Action("S05", day, "split", 5.0, None, "nse_site"),
        Action("S05", day, "bonus", 2.0, None, "nse_site"),
        Action("S06", day, "bonus", 2.0, None, "nse_site"),
    ]
    src["nse_files"].actions = lambda start, end, symbols: [
        Action("S05", day, "split", 10.0, None, "nse_files"),
        Action("S06", day, "split", 2.0, None, "nse_files"),
        Action("S07", day, "split", 4.0, None, "nse_files"),  # a split only the backup gives is still added
    ]
    run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (share_factor(store, "S05", day), share_factor(store, "S06", day), share_factor(store, "S07", day)) == (10.0, 2.0, 4.0)
    kinds = {(a.symbol, a.kind, a.source) for a in store.actions(None, day, day)}
    assert {("S05", "split", "nse_site"), ("S05", "bonus", "nse_site"), ("S06", "bonus", "nse_site")} <= kinds
    assert ("S06", "split", "nse_files") not in kinds


def test_a_backup_source_never_replaces_the_primarys_stored_split_and_bonus_group(tmp_path, cfg):
    """The first source to answer replaced a stored group whole, so NSE files' split 10, given while the NSE site was down, dropped the
    site's stored split 5 and bonus 2 (a backup rewrote the primary). A batch now replaces a stored group only if its source ranks at
    or above the group's source in the corporateActions order; the site's group stays, and its product is still 10, not 20."""
    day = "2026-12-09"
    store, _, src = setup(tmp_path, ist("2026-12-14"))  # the packaged order: nse_site, then nse_files
    with store.hold(), write(store, "2026-12-07") as w:
        w.upsert_actions([Action("S05", day, "split", 5.0, None, "nse_site"), Action("S05", day, "bonus", 2.0, None, "nse_site")], "2026-12-07")
    src["nse_site"].fail = raiser(SourceError("nse_site", "HTTP 500", 500), "actions")
    src["nse_files"].actions = lambda start, end, symbols: [Action("S05", day, "split", 10.0, None, "nse_files")]
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert share_factor(store, "S05", day) == 10.0
    assert {(a.kind, a.ratio, a.source) for a in store.actions(None, day, day) if a.symbol == "S05"} == {("split", 5.0, "nse_site"), ("bonus", 2.0, "nse_site")}
    assert "dropped" not in r.summary


def test_a_split_nse_files_found_ranks_as_nse_files_not_last(tmp_path, cfg):
    """NSE files stores its splits under the names of how it found them (nse_prev_close, tape), which are not in the
    corporateActions order and so ranked last: Yahoo, asked only while the whole-market and site sources were down, replaced the
    group NSE files had stored. A source's action names (NseFiles.action_sources) now rank as the source itself."""
    from marketdata.core.adjust import IMPLIED_SOURCE, TAPE_SOURCE
    from marketdata.providers.nse_files import NseFiles

    assert NseFiles.action_sources == (IMPLIED_SOURCE, TAPE_SOURCE)
    day = "2026-12-09"
    store, market, src = setup(tmp_path, ist("2026-12-14"))
    with store.hold(), write(store, "2026-12-07") as w:
        w.upsert_actions([Action("S05", day, "split", 2.0, None, TAPE_SOURCE)], "2026-12-07")
    src["nse_files"].action_sources = (IMPLIED_SOURCE, TAPE_SOURCE)
    src["yahoo"] = FakeYahoo(market, batch=50)
    src["yahoo"].actions = lambda start, end, symbols: [Action("S05", day, "bonus", 2.0, None, "yahoo")] if "S05" in symbols else []
    for name in ("nse_files", "nse_site"):
        src[name].fail = raiser(SourceError(name, "HTTP 500", 500), "actions")
    run_update(cfg, ist("2026-12-14"), src, store, env={}, sleep=lambda s: None)
    assert {(a.kind, a.ratio, a.source) for a in store.actions(None, day, day) if a.symbol == "S05"} == {("split", 2.0, TAPE_SOURCE)}


def test_a_source_ranked_at_or_above_replaces_a_stored_group_whole_and_keeps_its_first_seen(tmp_path, cfg):
    """A replacing group's new members got this run's first_seen while the member it corrected kept the stored one, so a read as of a
    day between saw half an event: S06's stored split 10 (first seen 12-08) became split 5 (12-08) and bonus 2 (12-14), and a read
    as of 12-10 adjusted by 5. The new members now take the group's earliest first_seen. A stored member the group drops is named in
    the run's notes (the drop was silent)."""
    day = "2026-12-09"
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    with store.hold(), write(store, "2026-12-08") as w:
        w.upsert_actions([Action("S05", day, "split", 2.0, None, "nse_files"), Action("S06", day, "split", 10.0, None, "nse_files")], "2026-12-08")
        w.upsert_actions([Action("S07", day, "split", 3.0, None, "old_feed")], "2026-12-08")  # a source no longer in the order
    src["nse_site"].actions = lambda start, end, symbols: [
        Action("S05", day, "bonus", 2.0, None, "nse_site"),  # NSE files told the bonus 1:1 as a split 2
        Action("S06", day, "split", 5.0, None, "nse_site"),
        Action("S06", day, "bonus", 2.0, None, "nse_site"),
    ]
    src["nse_files"].actions = lambda start, end, symbols: [Action("S07", day, "split", 4.0, None, "nse_files")]
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    kinds = lambda sym: {(a.kind, a.ratio, a.source) for a in store.actions(None, day, day) if a.symbol == sym}
    assert kinds("S05") == {("bonus", 2.0, "nse_site")}
    assert kinds("S06") == {("split", 5.0, "nse_site"), ("bonus", 2.0, "nse_site")}
    assert kinds("S07") == {("split", 4.0, "nse_files")}
    early = [a for a in store.actions(None, day, day, as_of="2026-12-10") if a.symbol in ("S05", "S06")]
    assert math.prod(a.ratio for a in early if a.symbol == "S06") == 10.0 and [a.kind for a in early if a.symbol == "S05"] == ["bonus"]
    assert f"corporateActions: dropped S05 {day} split 2 from nse_files (nse_site gave the day's splits and bonuses)" in r.summary
    assert r.summary.count("corporateActions: dropped") == 1
    assert f"corporateActions: replaced S06 {day} split 10 from nse_files with 5 from nse_site" in r.summary  # a changed ratio is named too
    assert f"corporateActions: replaced S07 {day} split 3 from old_feed with 4 from nse_files" in r.summary


def test_two_different_actions_of_one_kind_on_a_stock_day_keep_the_first_and_raise_an_issue(tmp_path, cfg):
    """The store kept a source's first split of a stock-day and verify multiplied both, so the two read the same source differently;
    and nothing said the source gave two. Both now keep the first, and the store raises an action_conflict issue."""
    day = "2026-12-09"
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    src["nse_site"].actions = lambda start, end, symbols: [
        Action("S05", day, "split", 2.0, None, "nse_site"),
        Action("S05", day, "split", 5.0, None, "nse_site"),
        Action("S06", day, "bonus", 2.0, None, "nse_site"),
        Action("S06", day, "bonus", 2.0, None, "nse_site"),  # the same row twice is no conflict
    ]
    run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert share_factor(store, "S05", day) == 2.0 and share_factor(store, "S06", day) == 2.0
    got = store.issues(kinds=["action_conflict"])
    assert got[["symbol", "date", "source"]].values.tolist() == [["S05", day, "nse_site"]]
    assert "split 2 kept, split 5 also given" in got.detail.iloc[0]


def test_bad_index_bar_rejected_and_missing_index_day_logged(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-14"))
    files = src["nse_files"]

    def index_bars(name, start, end):
        files.calls.append(("index_bars", (name, start, end)))
        df = market.index(name, start, end)
        df = df[df.date != "2026-12-09"].reset_index(drop=True)  # no source has it
        if name == INDICES[0]:
            df.loc[df.date == "2026-12-10", "high"] = 1.0  # high below low
        return df

    files.index_bars = index_bars
    run_update(cfg, ist("2026-12-14"), src, store, env={})
    issues = store.issues()
    bad = issues.query("kind == 'INDEX_BAR'")
    assert bad[["symbol", "date"]].values.tolist() == [[INDICES[0], "2026-12-10"]]
    missing = issues.query("kind == 'index_missing'")
    assert sorted(map(tuple, missing[["symbol", "date"]].values.tolist())) == [
        (INDICES[0], "2026-12-09"), (INDICES[0], "2026-12-10"), (INDICES[1], "2026-12-09")]  # fmt: skip
    nifty = store.bars(None, "2026-12-08", "2026-12-14").query("symbol == @INDICES[0]")
    assert "2026-12-10" not in set(nifty.date) and len(nifty) == 3


def test_benchmark_lag_is_behind_other_index_lag_a_note(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-14"), through="2026-12-10")
    files = src["nse_files"]

    def index_bars(name, start, end):
        files.calls.append(("index_bars", (name, start, end)))
        df = market.index(name, start, end)
        return df[df.date < "2026-12-14"].reset_index(drop=True)  # neither index's newest bar is out yet

    files.index_bars = index_bars
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.exit_code) == ("behind", 3)
    assert [b for b in r.behind if b.startswith("indexBars")] == [f"indexBars {INDICES[0]}: 2026-12-14 not out yet; the next run fetches it"]
    assert f"indexBars {INDICES[1]}: 2026-12-14 not out yet; the next run fetches it" in r.summary  # a note
    assert not store.issues().query("kind == 'index_missing'").shape[0]


def test_refused_instrument_rows_dont_fail_the_day(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-14"), brief=("2026-12-09", "2026-12-14"))
    odd = "INE777X01019"
    with store.hold(), write(store) as w:
        w.upsert_instruments([Instrument(symbol="ODDIDX", kind="index", isin=odd)])
    files = src["nse_files"]
    real = files.instruments

    def instruments(as_of):
        return [i if i.symbol != BRIEF else Instrument(symbol=BRIEF, kind="equity", isin=odd, series="EQ") for i in real(as_of)]

    files.instruments = instruments
    src["nse_site"].instruments = instruments
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert r.sessions == ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
    assert BRIEF not in set(store.instruments("equity").symbol)
    assert len(store.issues().query("kind == 'instrument_refused' and symbol == @BRIEF")) >= 1
    assert pd.Series(stock_dates(store, "S00")).iloc[-1] == "2026-12-14"


class _Refuser:
    """A writer whose upsert_instruments refuses a batch holding a bad symbol, counting the calls."""

    def __init__(self, bad):
        self.bad, self.calls = set(bad), []

    def upsert_instruments(self, batch):
        self.calls.append(len(batch))
        hit = [i.symbol for i in batch if i.symbol in self.bad]
        if hit:
            raise ValueError(f"{hit[0]}: another security of a stored issuer")
        return {i.symbol: n for n, i in enumerate(batch)}


def test_a_refused_instrument_costs_a_few_upserts_not_one_a_stock():
    """After one refusal the day pass upserted each of ~1,900 stocks alone, each rebuilding the symbol index: minutes a session. The
    refusal is now found by halving, and the next session tries it apart, after one upsert of the rest."""
    day = [Instrument(symbol=f"S{i:04d}", kind="equity") for i in range(1900)]
    w = _Refuser({"S1234"})
    stored, refused = upsert_apart(w, day, set())
    assert stored == {i.symbol for i in day} - {"S1234"}
    assert {i.symbol: r for i, r in refused.items()} == {"S1234": "S1234: another security of a stored issuer"}
    assert len(w.calls) <= 2 * 11 + 1  # halving 1,900 down to one: about log2(1,900) levels, two upserts each
    w.calls.clear()
    stored, again = upsert_apart(w, day, set(refused))
    assert w.calls == [1899, 1] and again == refused and len(stored) == 1899


def test_upsert_apart_on_the_store_leaves_out_only_the_refused_and_writes_nothing_of_them(tmp_path):
    store = Store.open(tmp_path / "home", read_only=False)
    with store.hold(), write(store) as w:
        w.upsert_instruments([Instrument("AAA", "equity", isin="INE111A01011"), Instrument("BBB", "equity", isin="INE222B01012")])
    clash = [Instrument("AAA", "equity", isin="INE111A02019"), Instrument("BBB", "equity", isin="INE222B02010")]  # same issuers, other securities
    day = [Instrument(f"S{i:03d}", "equity") for i in range(40)] + clash
    for suspects in (set(), set(clash)):  # a first session, then the next, trying yesterday's refusals apart
        with store.hold(), write(store, "2026-12-10") as w:
            stored, refused = upsert_apart(w, day, suspects)
        assert set(refused) == set(clash) and all("give it its own symbol" in r for r in refused.values())
        assert stored == {f"S{i:03d}" for i in range(40)}
    held = store.instruments("equity")
    assert len(held) == 42 and set(held[held.symbol.isin(["AAA", "BBB"])]["isin"]) == {"INE111A01011", "INE222B01012"}


def test_the_newest_session_keeps_the_stocks_its_first_list_leaves_out(tmp_path, cfg):
    """Beast, 21-24 Dec 2026: the newest session's names came from the site's listing alone (EQUITY_L.csv has no ETFs), and the day
    pass keeps only the listed names, so every ETF's bar was dropped each day while status said ok. That day's own file is joined in."""
    store, market, src = setup(tmp_path, ist("2026-12-14"))
    site = src["nse_site"].instruments
    left_out = {market.symbol(n, "2026-12-14") for n in (3, 4)}  # as an ETF is left out of EQUITY_L.csv
    src["nse_site"].instruments = lambda as_of: [i for i in site(as_of) if i.symbol not in left_out]
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert r.status == "ok" and r.sessions[-1] == "2026-12-14"
    for symbol in sorted(left_out):
        assert "2026-12-14" in stock_dates(store, symbol), symbol


def test_the_newest_sessions_joined_list_takes_a_renamed_stock_once(tmp_path, cfg):
    """The day's file may still carry a rename's old symbol while the site's list has the new one (same ISIN): the joined list keeps
    the site's record only, so the stock ends the day under its new symbol."""
    store, _, src = setup(tmp_path, ist(RENAMED), through="2026-08-31")
    files = src["nse_files"].instruments
    src["nse_files"].instruments = lambda as_of: [replace(i, symbol=OLD) if i.symbol == NEW else i for i in files(as_of)]
    r = run_update(cfg, ist(RENAMED), src, store, env={})
    assert r.status == "ok" and r.sessions == [RENAMED]
    held = store.instruments("equity")
    assert held.symbol[held["isin"] == isin(3)].tolist() == [NEW]
    assert RENAMED in stock_dates(store, NEW)


def test_without_the_newest_days_file_every_stock_with_a_bar_before_is_asked(tmp_path, cfg):
    """With the day's own file not out, a per-stock source fills the newest session: the stocks the site's list leaves out are still
    asked, because they had a bar the session before."""
    store, market, src = setup(tmp_path, ist("2026-12-08"))
    site = src["nse_site"].instruments
    left_out = market.symbol(4, "2026-12-08")
    src["nse_site"].instruments = lambda as_of: [i for i in site(as_of) if i.symbol != left_out]
    src["nse_files"].fail = raiser(NotPublished("nse_files", "not out"), "bars", "2026-12-08")
    files = src["nse_files"].instruments
    src["nse_files"].instruments = lambda as_of: [] if as_of == "2026-12-08" else files(as_of)
    r = run_update(cfg, ist("2026-12-08"), src, store, env={})
    assert r.sessions == ["2026-12-08"]
    assert "2026-12-08" in stock_dates(store, left_out)


def test_without_the_newest_days_file_a_stock_renamed_that_day_is_asked_once(tmp_path, cfg):
    """No day's file on a rename's day: the stock had its bar the session before under its old symbol, and the site lists the new
    one. It is asked under the new symbol only (both would store one instrument's day twice)."""
    store, _, src = setup(tmp_path, ist(RENAMED), through="2026-08-31")
    src["nse_files"].fail = raiser(NotPublished("nse_files", "not out"), "bars", RENAMED)
    files = src["nse_files"].instruments
    src["nse_files"].instruments = lambda as_of: [] if as_of == RENAMED else files(as_of)
    r = run_update(cfg, ist(RENAMED), src, store, env={})
    assert r.sessions == [RENAMED]
    asked = {s for name in ("smartapi", "yahoo") for args in src[name].asked("bars") if args[0] == RENAMED for s in args[1]}
    asked |= {args[0] for name in ("smartapi", "yahoo") for args in src[name].asked("history") if args[1] <= RENAMED <= args[2]}
    assert NEW in asked and OLD not in asked
    assert RENAMED in stock_dates(store, NEW)


def test_without_the_newest_days_file_a_symbol_two_instruments_share_is_asked(tmp_path, cfg):
    """Two stored instruments may share a symbol (GOLDBEES took a new ISIN at its split): the previous-session stocks are matched
    by set, so such a symbol is asked like any other."""
    store, _, src = setup(tmp_path, ist("2026-12-08"))
    with store.hold(), write(store) as w:
        w.upsert_instruments([Instrument(symbol="S05", kind="equity", isin="INF000X01019", series="EQ", listed="2026-01-01", delisted="2026-01-02")])
    src["nse_files"].fail = raiser(NotPublished("nse_files", "not out"), "bars", "2026-12-08")
    files = src["nse_files"].instruments
    src["nse_files"].instruments = lambda as_of: [] if as_of == "2026-12-08" else files(as_of)
    r = run_update(cfg, ist("2026-12-08"), src, store, env={})
    assert r.sessions == ["2026-12-08"]
    assert "2026-12-08" in stock_dates(store, "S05")
