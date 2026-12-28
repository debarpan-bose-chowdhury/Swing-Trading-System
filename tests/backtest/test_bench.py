"""backtest.bench: a smoke test on a small world (the benchmark had no test, A-20) and its synthetic calendar."""

import re

import pytest

from backtest import bench
from backtest import errors as cli
from tests.cli_run import REPO


def test_a_small_bench_runs_and_prints_its_timing_and_digest(monkeypatch, capsys):
    monkeypatch.chdir(REPO)  # run where the documented command runs
    assert bench.main(["--tickers", "40", "--sessions", "20"]) == cli.OK
    out = capsys.readouterr().out
    assert re.search(r"^world: 40 tickers, ", out, re.M)
    assert re.search(r"^timed: 20 sessions .* ms/session; \d+ fills, final NAV [\d.]+; digest [0-9a-f]{16}$", out, re.M)


@pytest.mark.parametrize("home, argv, said", [
    ("", ("--tickers", "40", "--sessions", "20"), "HomeRefused("),
    (None, ("--tickers", "0"), "--tickers and --sessions must be at least 1"),
    (None, ("--tickers", "40", "--sessions", "-5"), "--tickers and --sessions must be at least 1"),
])
def test_a_bench_that_cannot_run_says_so_in_one_line(monkeypatch, capsys, home, argv, said):
    """N13: without STRATEGY_HOME it was a HomeRefused traceback."""
    monkeypatch.chdir(REPO)
    if home is not None:
        monkeypatch.setenv("STRATEGY_HOME", home)
    assert bench.main(list(argv)) == cli.FAILED
    err = capsys.readouterr().err
    assert err.startswith("bench: FAILED: ") and said in err and err.count("\n") == 1


def test_the_synthetic_calendar_closes_weekends_and_the_fixed_national_holidays():
    cal = bench.calendar()
    assert cal.is_trading_day("2024-01-25")
    assert not cal.is_trading_day("2024-01-26")  # Republic Day, a Friday
    assert not cal.is_trading_day("2024-01-27")  # a Saturday
    assert not cal.is_trading_day("2025-08-15") and not cal.is_trading_day("2025-10-02") and not cal.is_trading_day("2025-12-25")
    assert cal.is_trading_day("2007-09-17") and cal.is_trading_day("2026-12-11")  # the world's first and last days trade
