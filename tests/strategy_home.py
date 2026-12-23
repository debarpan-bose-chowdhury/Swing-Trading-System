"""A STRATEGY_HOME for tests: strategies live outside the repository, so a test that loads one copies examples/momentum_rotation
into a temp folder and points STRATEGY_HOME at it (the suites' conftest files do this for every test)."""

import os
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "examples" / "momentum_rotation"


def home_with_sample(root: Path) -> Path:
    """A STRATEGY_HOME holding a copy of the sample: under root, or under PARITY_HOME when set (a folder that outlives the run, for
    a coverage report of the sample's copy)."""
    home = Path(os.environ.get("PARITY_HOME", root)) / "strategies"
    shutil.rmtree(home / "momentum_rotation", ignore_errors=True)
    shutil.copytree(SAMPLE, home / "momentum_rotation", ignore=shutil.ignore_patterns("__pycache__"))
    return home
