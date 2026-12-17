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
