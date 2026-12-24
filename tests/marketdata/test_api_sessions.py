"""The read API's sessions (one writer; a reader that meets a write waits, bounded, then reads the committed state). A
MarketData holds no connection between calls, so the daily writer, in another process, commits while it is open; the store's
generation, moved in the transaction of every committed write, drops the caches the write made stale."""

import pickle
import subprocess
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from marketdata.api import MarketData
from marketdata.core.models import Action
from marketdata.read import shared as shared_mod
from marketdata.read.shared import Shared
from marketdata.storage import duckdb_store
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import LAST, NEW, OLD, RENAMED, ist
from tests.marketdata.test_api import PIT, T, build, config

REPO = Path(__file__).resolve().parents[2]
BEFORE = "2026-12-11"  # the store's newest session; the writer adds LAST, the next one, and a split of S05 on it
WRITER = """
import pickle, sys
from pathlib import Path
from marketdata.storage.duckdb_store import Store
home, payload, hold = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] == "hold"
day, bars, actions = pickle.loads(payload.read_bytes())
store = Store.open(home, read_only=False, wait_seconds=1)
with store.write(day, 50) as w:
    w.upsert_bars(bars)
    w.upsert_actions(actions, day)
    print("writing", flush=True)
    if hold:
        sys.stdin.readline()
print("committed", flush=True)
"""


def writer(tmp_path: Path, home: Path, market, hold: bool = False) -> subprocess.Popen:
    """The daily writer in another process: LAST's stock bars and a 2:1 split of S05 on LAST, in one write."""
    payload = tmp_path / "payload.pkl"
    day = market.bars[market.bars.date == LAST].assign(source="nse_files")
    payload.write_bytes(pickle.dumps((LAST, day, [Action("S05", LAST, "split", 2.0, None, "nse_files")])))
    args = [sys.executable, "-c", WRITER, str(home), str(payload), "hold" if hold else "go"]
    return subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=REPO)


def test_a_writer_commits_while_a_market_data_is_open(tmp_path):
    home = tmp_path / "home"
    market = build(home, BEFORE)
    with MarketData.open(home, config()) as md:
        before = md.frame_compat("S05")
        assert md.date == BEFORE and before.Date.max() == BEFORE and md.actions(["S05"]).empty
        child = writer(tmp_path, home, market)
        out, err = child.communicate(timeout=60)
        assert child.returncode == 0, err  # never Busy: the reader holds nothing between calls
        assert out.split() == ["writing", "committed"]
        after = md.frame_compat("S05")  # the same uncut MarketData: the new day and the new split's factors, no stale cache
        assert md.date == LAST and after.Date.max() == LAST and md.actions(["S05"]).kind.tolist() == ["split"]
        np.testing.assert_allclose(after.Close.iloc[:-1], before.Close * 0.5)
        np.testing.assert_allclose(md.panel("close", ["S05"])["S05"].iloc[:-1], before.Close * 0.5)


def test_a_reader_that_meets_a_write_waits_then_reads_the_committed_state(tmp_path, monkeypatch):
    home = tmp_path / "home"
    market = build(home, BEFORE)
    md = MarketData.open(home, config())
    child = writer(tmp_path, home, market, hold=True)
    try:
        line = child.stdout.readline().strip()
        assert line == "writing", child.stderr.read() if child.poll() is not None else line  # the day written, not committed
        real, refused = duckdb.connect, []

        def connect(path, read_only=False):
            try:
                return real(path, read_only=read_only)
            except duckdb.Error as exc:
                refused.append(str(exc))
                if len(refused) == 1:  # the reader met the write: let the writer commit while it waits
                    child.stdin.write("go\n")
                    child.stdin.flush()
                raise

        monkeypatch.setattr(duckdb_store.duckdb, "connect", connect)
        got = md.bars(None, LAST, LAST)
        assert refused and any(s in refused[0].lower() for s in ("lock", "being used by another process"))  # Linux, Windows
        assert child.wait(30) == 0 and child.stdout.read().split() == ["committed"]
        assert len(got) == (market.bars.date == LAST).sum()  # the whole day, never part of it
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(10)
        md.close()


def test_reading_batches_calls_in_one_session_and_close_ends_every_read(tmp_path, monkeypatch):
    build(tmp_path, BEFORE)
    real, opened = duckdb.connect, []
    monkeypatch.setattr(duckdb_store.duckdb, "connect", lambda path, read_only=False: opened.append(read_only) or real(path, read_only=read_only))
    md = MarketData.open(tmp_path, config())
    opened.clear()
    md.bars(["S01"]), md.frame_compat("S01"), md.panel("close", ["S01"])
    assert opened == [True] * 3  # one short session a call
    Store.open(tmp_path, read_only=False, wait_seconds=0).close()  # between calls nothing is held: a writer opens
    opened.clear()
    with md.reading() as same:
        same.bars(["S01"]), same.as_of(T).frame_compat("S01"), same.panel("close", ["S01"]), same.status(ist(LAST))
        assert opened == [True]
    view = md.as_of(T)
    md.close()
    for call in (lambda: md.bars(["S01"]), lambda: view.status(ist(LAST)), lambda: view.date, lambda: md.universe("pit", PIT)):
        with pytest.raises(RuntimeError, match="closed"):
            call()


def test_views_share_one_bounded_factor_cache(tmp_path):
    build(tmp_path, BEFORE)
    md = MarketData(Shared(tmp_path, config(), None, factor_cache=8))
    days = list(pd.bdate_range("2026-08-10", "2026-09-30").strftime("%Y-%m-%d"))[:12]
    want = {d: md.as_of(d).frame_compat("S01") for d in days}  # three schedules a view (shares, splits, total): 36 asked
    info = md._shared.factors.info()
    assert info.maxsize == 8 and info.currsize == 8 and info.misses == 36
    pd.testing.assert_frame_equal(md.as_of(days[0]).frame_compat("S01"), want[days[0]])  # evicted, computed again, the same
    assert md._shared.factors.info().misses == 39
    md.close()


def test_pit_views_answer_from_one_store_wide_membership(tmp_path, monkeypatch):
    build(tmp_path, BEFORE)
    calls = []
    real = shared_mod.pit_membership
    monkeypatch.setattr(shared_mod, "pit_membership", lambda *a, **k: calls.append(1) or real(*a, **k))
    days = list(pd.date_range("2026-06-19", BEFORE, freq="W-FRI").strftime("%Y-%m-%d"))
    with MarketData.open(tmp_path, config()) as md:
        got = {d: md.as_of(d).universe("pit", PIT) for d in days}  # 26 views: more than the old per-view cache held
        whole = md.membership(PIT)
        assert len(calls) == 1
        for d in days:
            named = {b: sorted(OLD if s == NEW and d < RENAMED else s for s in members) for b, members in whole.at(d).items()}
            assert got[d] == named, d
        early = md.as_of(T).membership(PIT)
        assert early.days[-1] <= T and set(early.table.symbol) <= set(md.as_of(T).instruments().symbol) and len(calls) == 1
        md.as_of(T).membership({**PIT, "scopeTop": 5})  # a scope is ranked on the month ends up to the view's day: its own
        assert len(calls) == 2


def test_close_inside_reading_ends_the_block_cleanly(tmp_path):
    build(tmp_path, BEFORE)
    md = MarketData.open(tmp_path, config())
    with md.reading() as same:
        same.bars(["S01"])
        md.close()  # the connection goes now; leaving the block must not fail
    with pytest.raises(RuntimeError, match="closed"):
        md.bars(["S01"])
    Store.open(tmp_path, read_only=False, wait_seconds=0).close()  # nothing is left holding the file
