"""backtest.bench runs: a smoke test on a small world (the benchmark had no test, A-20)."""

import re

from app import cli
from backtest import bench
from tests.cli_run import REPO


def test_a_small_bench_runs_and_prints_its_timing_and_digest(monkeypatch, capsys):
    monkeypatch.chdir(REPO)  # the calendar path is relative to the repo root
    assert bench.main(["--tickers", "40", "--sessions", "20"]) == cli.OK
    out = capsys.readouterr().out
    assert re.search(r"^world: 40 tickers, ", out, re.M)
    assert re.search(r"^timed: 20 sessions .* ms/session; \d+ fills, final NAV [\d.]+; digest [0-9a-f]{16}$", out, re.M)
