"""--compare's arguments (D-17): a folder means its *.json files, sorted; a wildcard and a missing path are refused by name.
Their refusals before any pin are rows of tests/backtest/test_holdout_refusals.py."""

import re
from pathlib import Path

import pytest

from backtest import run
from backtest.run import Refused

ABLATE = Path(__file__).resolve().parents[2] / "backtest/config/ablate"


def test_compare_args(tmp_path):
    cases = run.compare_cases([str(ABLATE)])
    assert [Path(c).stem for c in cases] == ["cash_in_bear", "half_slippage", "no_drawdown", "no_drawdown_no_stops", "no_heat_cap", "no_stops",
                                             "same_strategy_12_1", "shipped"]
    one = str(ABLATE / "no_stops.json")
    assert run.compare_cases([one, str(ABLATE)]) == [one, *cases]  # files and folders, in the order given
    (tmp_path / "notes.txt").write_text("x")
    for arg, why in ((str(ABLATE / "*.json"), "cmd does not expand wildcards; pass the folder or list the files"),
                     (str(ABLATE / "no_stop?.json"), "cmd does not expand wildcards"),
                     (str(tmp_path / "nope"), "no such file or folder"),
                     (str(tmp_path), "the folder has no .json file")):
        with pytest.raises(Refused, match=re.escape(f"--compare {arg}: {why}")):
            run.compare_cases([one, arg])
