"""A refused backtest pins nothing: every refusal of backtest.run comes from validate(), before pin(), so the holdout file stays
byte-identical (D-3). Each later refusal adds its rows here: unknown keys (D-4), --compare paths (D-17), malformed price files (D-9),
unreadable overlays (D-13), --workers outside 1..8 (D-14)."""

import json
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
    Path("pit.json").write_text(json.dumps({"universe": {"mode": "pit", "adjustValidated": True}}))  # no PIT universe is built
    Path("typo.json").write_text(json.dumps({"capitl": {"inr": 5}}))
    Path("bad.json").write_text('{"risk": ')
    Path("dup").mkdir()
    Path("dup/no_stops.json").write_text(Path("backtest/config/ablate/no_stops.json").read_text())
    w.l1 = Path("app/data/market/fresh/L1.csv")
    w.l1_good = w.l1.read_text()
    w.hfile.write_text(UNPINNED)
    w.hstart = Holdout(w.hfile).peek_start(w.days[-1])[0]
    yield w
    w.doCleanups()


ROWS = {  # id: (argv given the world, exit code, text in stderr)
    "D3-1 no PIT universe": (lambda w: ["--overlay", "pit.json"], 3, "no point-in-time universe"),
    "D3-2 unknown strategy": (lambda w: ["--strategy", "nosuch"], 1, "unknown strategy 'nosuch'"),
    "D3-3 bad live value": (lambda w: ["--set", "risk.sizing.minNewOrderInr=abc"], 1, "minNewOrderInr"),
    "D3-4 start not ISO": (lambda w: ["--start", "2022/05/01"], 1, "not an ISO date"),
    "D3-5 start in the holdout": (lambda w: ["--start", w.days[-5]], 1, "no sessions between"),
    "D3-6 too few index rows": (lambda w: ["--start", w.days[5]], 1, "regime.minRows"),
    "D3-7 end before start": (lambda w: ["--start", w.days[300], "--end", w.days[250]], 1, "no sessions between"),
    "D3-8 compare duplicate names": (lambda w: ["--compare", "backtest/config/ablate/no_stops.json", "dup/no_stops.json", "--workers", "1"],
                                     1, "share a file name"),
    "D3-9 compare missing case": (lambda w: ["--compare", "backtest/config/ablate/no_stops.json", "backtest/config/ablate/nope.json",
                                             "--workers", "1"], 1, "--compare backtest/config/ablate/nope.json: no such file or folder"),
    "D3-10 locked end": (lambda w: ["--end", w.days[-1]], 1, "holdout is locked"),
    "D4-1 unknown --set risk key": (lambda w: ["--set", "risk.sizing.noSuchKey=3"], 1, "--set: risk.sizing.noSuchKey: unknown key"),
    "D4-2 unknown --set analyst key": (lambda w: ["--set", "analyst.selector.nosuch=1"], 1, "--set: analyst.selector.nosuch: unknown key"),
    "D4-3 unknown overlay key": (lambda w: ["--overlay", "typo.json", "--overlay", "backtest/config/compare/today.json"], 1,
                                 "typo.json: capitl: unknown key"),
    "D17-1 compare wildcard": (lambda w: ["--compare", "backtest/config/ablate/no_st*.json", "--workers", "1"], 1, "cmd does not expand wildcards"),
    "D17-2 compare missing folder": (lambda w: ["--compare", "backtest/config/nosuchdir", "--workers", "1"], 1,
                                     "--compare backtest/config/nosuchdir: no such file or folder"),
    "D9-1 price file without the columns": (lambda w: broken(w, "Ticker,Date,Open\nL1,notadate,abc\n"), 1,
                                            "L1.csv: not a price file: no High, Low, Close, AdjClose, Volume column"),
    "D9-2 price file with a bad date": (lambda w: broken(w, w.l1_good.replace("L1,2021-05-21,", "L1,2021/05/21,")), 1,
                                        "L1.csv: the date '2021/05/21' is not YYYY-MM-DD"),
    "D13-4 overlay missing": (lambda w: ["--overlay", "nope.json"], 1, "nope.json: no such file"),
    "D13-5 overlay not JSON": (lambda w: ["--overlay", "bad.json"], 1, "bad.json: invalid JSON: Expecting value (line 1 column 10)"),
    "D13 overlay folder": (lambda w: ["--overlay", "dup"], 1, "dup: a folder, not a file"),
    "D12-1 check without a PIT universe": (lambda w: ["--check", "--overlay", "pit.json"], 3, "no point-in-time universe"),
    **{f"D14 --workers {n}": (lambda w, n=n: ["--compare", "backtest/config/ablate/no_stops.json", "--workers", n], 1,
                              f"argument --workers: '{n}' is not a whole number from 1 to 8") for n in ("0", "-1", "9", "99")},
}


def broken(w, text: str) -> list[str]:
    """Replace L1's stored prices with text (the test puts them back) and run with no other argument."""
    w.l1.write_text(text)
    return []


@pytest.mark.parametrize("row", ROWS)
def test_a_refused_run_leaves_the_holdout_file_unchanged(world, row):
    argv, code, text = ROWS[row]
    world.hfile.write_text(UNPINNED)
    try:
        got, _, err = world.main(*argv(world))
    finally:
        world.l1.write_text(world.l1_good)
    assert (got, world.hfile.read_text()) == (code, UNPINNED), err
    assert text in err
    assert world.runs() == []


def test_a_valid_run_still_pins(world):
    world.hfile.write_text(UNPINNED)
    code, _, err = world.main("--start", world.days[250])
    assert code == 0, err
    assert json.loads(world.hfile.read_text())["start"] == world.hstart
