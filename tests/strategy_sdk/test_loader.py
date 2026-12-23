"""Step 4: STRATEGY_HOME, finding and loading strategies, settings files, fingerprints and the command line."""

import json
import textwrap
from pathlib import Path

import pytest

from strategy_sdk import SettingsInvalid, StrategyInvalid, api, cli
from strategy_sdk.core.fingerprint import files, fingerprint
from strategy_sdk.loader import HomeRefused, resolve_home

GOOD = textwrap.dedent('''
    from strategy_sdk import ExitPlan, Param, Ranked, RunPlan, Strategy, Targets, Universe
    from . import helper


    class {cls}(Strategy):
        name = "{name}"
        version = "1.2.0"
        params = {{"top_n": Param.int(1, 9, default=3)}}
        warmup_days = 1

        def schedule(self, ctx):
            return RunPlan(False, False, None)

        def universe(self, ctx):
            return Universe({{}})

        def score(self, ctx, universe):
            return helper.nothing()

        def rank(self, ctx, scores, universe):
            return Ranked(())

        def exits(self, ctx):
            return ExitPlan()

        def weights(self, ctx, ranked, exits):
            return Targets(())
''')


def write(home: Path, name: str, body: str | None = None, cls: str = "Rotation") -> Path:
    folder = home / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "strategy.py").write_text(body if body is not None else GOOD.format(cls=cls, name=name), encoding="utf-8")
    (folder / "helper.py").write_text("import pandas as pd\n\n\ndef nothing():\n    return pd.Series(dtype=float)\n", encoding="utf-8")
    return folder


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "strategies"
    h.mkdir()
    return h


# --- STRATEGY_HOME ----------------------------------------------------------------------------------------------------------


def test_home_rules(home, tmp_path):
    assert resolve_home({"STRATEGY_HOME": str(home)}) == home.resolve()
    cases = [
        ({}, "STRATEGY_HOME is not set"),
        ({"STRATEGY_HOME": "relative/path"}, "must be an absolute path"),
        ({"STRATEGY_HOME": r"C:\Users\x\OneDrive\strategies"}, "outside OneDrive"),
        ({"STRATEGY_HOME": str(home), "OneDriveConsumer": str(tmp_path)}, "outside OneDrive"),
        ({"STRATEGY_HOME": str(Path(__file__).parent)}, "outside the repository"),
        ({"STRATEGY_HOME": str(tmp_path / "missing")}, "is not a folder"),
    ]
    for env, message in cases:
        with pytest.raises(HomeRefused, match=message):
            resolve_home(env)


# --- loading ----------------------------------------------------------------------------------------------------------------


def test_load_builds_the_strategy_with_its_settings(home):
    write(home, "momentum_rotation")
    loaded = api.load("momentum_rotation", home, {"top_n": 5})
    assert (loaded.name, loaded.version, loaded.strategy.p.top_n) == ("momentum_rotation", "1.2.0", 5)
    assert loaded.fingerprint == api.fingerprint("momentum_rotation", home) and loaded.folder == home / "momentum_rotation"
    assert api.load("momentum_rotation", home).strategy.p.top_n == 3


def test_a_reload_runs_the_edited_code(home):
    write(home, "rotation")
    assert api.load("rotation", home).version == "1.2.0"
    write(home, "rotation", GOOD.format(cls="Rotation", name="rotation").replace('"1.2.0"', '"1.3.0"'))
    assert api.load("rotation", home).version == "1.3.0"


@pytest.mark.parametrize("name, body, message", [
    ("Bad-Name", None, "is not a strategy name"),
    ("missing", "", "no strategy.py"),
    ("broken", "import nowhere_to_be_found\n", "strategy.py does not import \\(ModuleNotFoundError"),
    ("empty", "x = 1\n", "exactly one Strategy subclass \\(found none\\)"),
    ("two", GOOD.format(cls="A", name="two") + GOOD.format(cls="B", name="two").split("\n\n\n", 1)[1], "found A, B"),
    ("misnamed", GOOD.format(cls="A", name="other"), "the class's name is 'other'; it must be its folder's name"),
    ("half", "from strategy_sdk import Strategy\n\n\nclass Half(Strategy):\n    name = 'half'\n", "missing section"),
])
def test_load_refusals(home, name, body, message):
    if name != "missing" and name != "Bad-Name":
        write(home, name, body)
    elif name == "missing":
        (home / name).mkdir()
    with pytest.raises(StrategyInvalid, match=message):
        api.load(name, home)


def test_discover_lists_each_strategy_or_its_problem(home):
    write(home, "alpha")
    write(home, "beta", "raise RuntimeError('typo')\n")
    (home / "_state").mkdir()
    (home / ".git").mkdir()
    found = {f.name: f for f in api.discover(home)}
    assert set(found) == {"alpha", "beta"}
    assert found["alpha"].version == "1.2.0" and set(found["alpha"].params) == {"top_n"} and found["alpha"].problem is None
    assert "RuntimeError: typo" in found["beta"].problem and len(found["beta"].fingerprint) == 64


def test_discover_shows_a_folder_whose_files_cannot_be_fingerprinted(home, tmp_path):
    folder = write(home, "linked")
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    (folder / "link.py").symlink_to(outside)
    found = api.discover(home)[0]
    assert found.problem.startswith("link.py links outside the strategy folder") and found.fingerprint == ""


# --- settings files ---------------------------------------------------------------------------------------------------------


def settings(tmp_path: Path, doc: object, raw: str | None = None) -> Path:
    p = tmp_path / "regime_weekly.json"
    p.write_text(raw if raw is not None else json.dumps(doc), encoding="utf-8-sig")
    return p


def test_settings_file(home, tmp_path):
    write(home, "rotation")
    loaded = api.load("rotation", home, settings(tmp_path, {"strategy": "rotation", "params": {"top_n": 7}}))
    assert loaded.strategy.p.top_n == 7


@pytest.mark.parametrize("doc, raw, message", [
    (None, None, "not found"),
    ({}, "{not json", "not valid JSON \\(line 1"),
    ({}, '{"strategy": "rotation", "strategy": "x", "params": {}}', "a key is given twice: strategy"),
    ([1], None, "exactly strategy and params \\(got list\\)"),
    ({"strategy": "rotation"}, None, "exactly strategy and params \\(got \\['strategy'\\]\\)"),
    ({"strategy": "other", "params": {}}, None, "is for 'other', not rotation"),
    ({"strategy": "rotation", "params": []}, None, "params must be an object"),
    ({"strategy": "rotation", "params": {"top_n": 50}}, None, "rotation \\(regime_weekly.json\\): top_n"),
    ({"strategy": "rotation", "params": {"lookback": 5}}, None, "unknown settings lookback"),
])
def test_settings_file_refusals(home, tmp_path, doc, raw, message):
    write(home, "rotation")
    path = tmp_path / "absent.json" if doc is None else settings(tmp_path, doc, raw)
    with pytest.raises(SettingsInvalid, match=message):
        api.load("rotation", home, path)


def test_unreadable_settings_file(home, tmp_path):
    write(home, "rotation")
    p = tmp_path / "bad.json"
    p.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(SettingsInvalid, match="cannot be read"):
        api.load("rotation", home, p)


def test_settings_space_is_the_declared_settings(home):
    write(home, "rotation")
    space = api.settings_space(api.load("rotation", home).cls)
    assert list(space) == ["top_n"] and (space["top_n"].low, space["top_n"].high) == (1, 9)


# --- fingerprints -----------------------------------------------------------------------------------------------------------


def test_fingerprint_covers_code_not_caches(home):
    folder = write(home, "rotation")
    first = fingerprint(folder)
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "strategy.cpython-313.pyc").write_bytes(b"cache")
    (folder / ".DS_Store").write_bytes(b"x")
    (folder / "old.pyc").write_bytes(b"x")
    assert fingerprint(folder) == first and [p.name for p in files(folder)] == ["helper.py", "strategy.py"]
    (folder / "data").mkdir()
    (folder / "data" / "universe.csv").write_text("symbol\nAAA\n", encoding="utf-8")
    assert fingerprint(folder) != first  # a file the strategy keeps in its folder is locked too
    with pytest.raises(FileNotFoundError):
        fingerprint(home / "nowhere")


def test_fingerprint_tells_a_moved_byte_from_a_renamed_file(home):
    a, b = home / "a", home / "b"
    a.mkdir()
    b.mkdir()
    (a / "x.py").write_text("12", encoding="utf-8")
    (b / "x.py1").write_text("2", encoding="utf-8")
    assert fingerprint(a) != fingerprint(b)


# --- the command line -------------------------------------------------------------------------------------------------------


def test_cli_list_check_fingerprint(home, tmp_path, capsys):
    env = {"STRATEGY_HOME": str(home)}
    assert cli.main(["list"], env=env) == 0 and "no strategies" in capsys.readouterr().out
    write(home, "rotation")
    assert cli.main(["list"], env=env) == 0 and "rotation  1.2.0" in capsys.readouterr().out
    assert cli.main(["check", "rotation"], env=env) == 0 and "top_n = 3" in capsys.readouterr().out
    path = settings(tmp_path, {"strategy": "rotation", "params": {"top_n": 4}})
    assert cli.main(["check", "rotation", "--settings", str(path)], env=env) == 0 and "top_n = 4" in capsys.readouterr().out
    assert cli.main(["fingerprint", "rotation"], env=env) == 0
    assert capsys.readouterr().out.strip() == api.fingerprint("rotation", home)
    write(home, "broken", "raise RuntimeError('x')\n")
    assert cli.main(["list"], env=env) == 1 and "broken  does not load" in capsys.readouterr().out


def test_cli_new_writes_a_strategy_that_passes_check(home, capsys):
    env = {"STRATEGY_HOME": str(home)}
    assert cli.main(["new", "my_first"], env=env) == 0
    assert "passes check" in capsys.readouterr().out
    assert api.load("my_first", home).cls.__name__ == "MyFirst"
    assert cli.main(["new", "my_first"], env=env) == 1  # never over a strategy
    assert cli.main(["new", "Bad"], env=env) == 1 and "not a strategy name" in capsys.readouterr().err


def test_cli_refusals_are_exit_1(capsys):
    assert cli.main(["list"], env={}) == 1 and "STRATEGY_HOME is not set" in capsys.readouterr().err


def test_python_dash_m_runs_the_command_line(home, monkeypatch, capsys):
    import runpy
    import sys

    monkeypatch.setenv("STRATEGY_HOME", str(home))
    monkeypatch.setattr(sys, "argv", ["strategy_sdk", "list"])
    with pytest.raises(SystemExit) as e:
        runpy.run_module("strategy_sdk", run_name="__main__")
    assert e.value.code == 0 and "no strategies" in capsys.readouterr().out
