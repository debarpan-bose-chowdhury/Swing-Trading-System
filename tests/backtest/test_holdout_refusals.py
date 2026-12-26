"""A refused backtest pins nothing: every refusal of backtest.run comes from validate(), before pin(), so the holdout file stays
byte-identical (D-3). Each later refusal adds its rows here: unknown keys (D-4), --compare paths (D-17), unreadable overlays (D-13),
--workers outside 1..8 (D-14). The prices come from the market data store, whose rows marketdata checks (D-9's malformed price files
were the old CSV store's); a missing store is the missing upstream input (exit 3)."""

import json
import os
from pathlib import Path

import pytest

from backtest.engine.evaluation import Holdout
from tests.backtest.engine.test_runner import Runner

UNPINNED = json.dumps({"start": None, "strategies": {}})


@pytest.fixture(scope="module")
def world():
    """The runner tests' synthetic world (today's names, no TRI), with its holdout file not pinned."""
    Runner.setUpClass()
    w = Runner()
    w.setUp()
    Path("typo.json").write_text(json.dumps({"capitl": {"inr": 5}}))
    Path("bad.json").write_text('{"risk": ')
    Path("dup").mkdir()
    Path("dup/no_stops.json").write_text(Path("backtest/config/ablate/no_stops.json").read_text())
    Path("no-store").mkdir()
    w.home = os.environ["MARKETDATA_HOME"]  # the world's store (each test's conftest fixture points the variable elsewhere)
    w.hfile.write_text(UNPINNED)
    w.hstart = Holdout(w.hfile).peek_start(w.days[-1])[0]
    yield w
    w.doCleanups()


ROWS = {  # id: (argv given the world, exit code, text in stderr)
    "D3-1 no market data store": (lambda w: without_store([]), 3, "no market data store at "),
    "D3-2 unknown strategy": (lambda w: ["--strategy", "nosuch"], 1, "nosuch: no strategy.py in "),
    "D3-3 bad setting value": (lambda w: ["--set", "params.risk_per_position=abc"], 1, "risk_per_position"),
    "D3-4 start not ISO": (lambda w: ["--start", "2022/05/01"], 1, "not an ISO date"),
    "D3-5 start in the holdout": (lambda w: ["--start", w.days[-5]], 1, "no sessions between"),
    "D3-6 start before the strategy is ready": (lambda w: ["--start", w.days[5]], 1, "the strategy is not ready until"),
    "D3-7 end before start": (lambda w: ["--start", w.days[300], "--end", w.days[250]], 1, "no sessions between"),
    "D3-8 compare duplicate names": (lambda w: ["--compare", "backtest/config/ablate/no_stops.json", "dup/no_stops.json", "--workers", "1"],
                                     1, "share a file name"),
    "D3-9 compare missing case": (lambda w: ["--compare", "backtest/config/ablate/no_stops.json", "backtest/config/ablate/nope.json",
                                             "--workers", "1"], 1, "--compare backtest/config/ablate/nope.json: no such file or folder"),
    "D3-10 locked end": (lambda w: ["--end", w.days[-1]], 1, "holdout is locked"),
    "D4-1 unknown --set setting": (lambda w: ["--set", "params.no_such_setting=3"], 1, "no_such_setting"),
    "D4-2 unknown --set cost key": (lambda w: ["--set", "costs.noSuchCost=1"], 1, "--set: costs.noSuchCost: unknown key"),
    "D4-4 --set of the old strategy's keys": (lambda w: ["--set", "risk.sizing.riskPerPositionPct=0.02"], 1,
                                              "--set expects params.<setting>=value or costs.<path>=value"),
    "D4-3 unknown overlay key": (lambda w: ["--overlay", "typo.json", "--overlay", "backtest/config/compare/today.json"], 1,
                                 "typo.json: capitl: unknown key"),
    "D17-1 compare wildcard": (lambda w: ["--compare", "backtest/config/ablate/no_st*.json", "--workers", "1"], 1, "cmd does not expand wildcards"),
    "D17-2 compare missing folder": (lambda w: ["--compare", "backtest/config/nosuchdir", "--workers", "1"], 1,
                                     "--compare backtest/config/nosuchdir: no such file or folder"),
    "D13-4 overlay missing": (lambda w: ["--overlay", "nope.json"], 1, "nope.json: no such file"),
    "D13-5 overlay not JSON": (lambda w: ["--overlay", "bad.json"], 1, "bad.json: invalid JSON: Expecting value (line 1 column 10)"),
    "D13 overlay folder": (lambda w: ["--overlay", "dup"], 1, "dup: a folder, not a file"),
    "D12-1 check without a market data store": (lambda w: without_store(["--check"]), 3, "no market data store at "),
    "PR39-D17 check with a start after the data": (lambda w: ["--check", "--start", "2099-01-01"], 1, "no sessions between 2099-01-01 and"),
    **{f"D14 --workers {n}": (lambda w, n=n: ["--compare", "backtest/config/ablate/no_stops.json", "--workers", n], 1,
                              f"argument --workers: '{n}' is not a whole number from 1 to 8") for n in ("0", "-1", "9", "99")},
}


def without_store(argv: list[str]) -> list[str]:
    """Point MARKETDATA_HOME at an empty folder (the test puts it back) and run with argv."""
    os.environ["MARKETDATA_HOME"] = str(Path("no-store").resolve())
    return argv


@pytest.mark.parametrize("row", ROWS)
def test_a_refused_run_leaves_the_holdout_file_unchanged(world, row, monkeypatch):
    argv, code, text = ROWS[row]
    world.hfile.write_text(UNPINNED)
    monkeypatch.setenv("MARKETDATA_HOME", world.home)  # without_store points it at an empty folder; monkeypatch puts it back
    got, _, err = world.main(*argv(world))
    assert (got, world.hfile.read_text()) == (code, UNPINNED), err
    assert text in err
    assert world.runs() == []


def test_a_valid_run_still_pins(world, monkeypatch):
    monkeypatch.setenv("MARKETDATA_HOME", world.home)
    world.hfile.write_text(UNPINNED)
    code, _, err = world.main("--start", world.days[250])
    assert code == 0, err
    assert json.loads(world.hfile.read_text())["start"] == world.hstart
