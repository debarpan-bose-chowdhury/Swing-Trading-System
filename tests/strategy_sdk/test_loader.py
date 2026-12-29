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
    try:
        (folder / "link.py").symlink_to(outside)
    except OSError as e:  # Windows without Developer Mode or the right: WinError 1314
        pytest.skip(f"this user cannot make a symbolic link ({e})")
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
    ({}, "[" * 100_000 + "]" * 100_000, "regime_weekly.json: not valid JSON \\(nested too deeply\\)"),
    ({}, '{"strategy": "rotation", "strategy": "x", "params": {}}', "regime_weekly.json: a key is given twice: strategy"),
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
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert fingerprint(folder) == first and [p.name for p in files(folder)] == ["helper.py", "strategy.py"]
    (folder / ".helper_code").write_text("X = 1\n", encoding="utf-8")
    assert fingerprint(folder) != first  # a dot-file counts: code a strategy runs from it is under the lock
    (folder / ".helper_code").unlink()
    (folder / "old.pyc").write_bytes(b"x")
    assert fingerprint(folder) != first  # bytecode outside __pycache__ counts: never code the lock did not see
    (folder / "old.pyc").unlink()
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



def test_a_stray_bytecode_file_never_runs(home):
    import py_compile

    folder = write(home, "rotation")
    (folder / "extra.py").write_text("X = 1\n", encoding="utf-8")
    py_compile.compile(str(folder / "extra.py"), cfile=str(folder / "extra.pyc"))
    (folder / "extra.py").unlink()
    body = GOOD.format(cls="Rotation", name="rotation").replace("from . import helper", "from . import helper, extra")
    write(home, "rotation", body)
    with pytest.raises(StrategyInvalid, match="cannot import name 'extra'"):
        api.load("rotation", home)


def test_an_edited_sibling_module_runs_its_new_code_at_once(home):
    folder = write(home, "rotation")
    body = GOOD.format(cls="Rotation", name="rotation").replace('version = "1.2.0"', 'version = helper.VERSION')
    write(home, "rotation", body)
    (folder / "helper.py").write_text('VERSION = "1.2.0"\n\n\ndef nothing():\n    return None\n', encoding="utf-8")
    assert api.load("rotation", home).version == "1.2.0"
    (folder / "helper.py").write_text('VERSION = "1.3.0"\n\n\ndef nothing():\n    return None\n', encoding="utf-8")  # same size, same second
    assert api.load("rotation", home).version == "1.3.0"
    assert not (folder / "__pycache__").exists()  # nothing written into STRATEGY_HOME


def test_a_subpackage_of_the_strategy_imports(home):
    folder = write(home, "rotation")
    (folder / "parts").mkdir()
    (folder / "parts" / "__init__.py").write_text("WEIGHT = 2\n", encoding="utf-8")
    write(home, "rotation", GOOD.format(cls="Rotation", name="rotation").replace("from . import helper", "from . import helper, parts"))
    assert api.load("rotation", home).name == "rotation"


def test_a_folder_that_changes_while_it_loads_is_refused(home, monkeypatch):
    write(home, "rotation")
    prints = iter(["a" * 64, "b" * 64])
    monkeypatch.setattr("strategy_sdk.loader.fingerprint", lambda folder: next(prints))
    with pytest.raises(StrategyInvalid, match="its folder changed while it loaded"):
        api.load("rotation", home)


def test_a_failed_import_leaves_nothing_behind(home):
    import sys

    write(home, "broken", "from . import helper\nraise RuntimeError('x')\n")
    with pytest.raises(StrategyInvalid):
        api.load("broken", home)
    assert not [k for k in sys.modules if k.startswith("strategy_home_broken")]


def test_cli_usage_error_is_exit_1(capsys):
    assert cli.main(["nonsense"], env={}) == 1
    assert cli.main(["--help"], env={}) == 0


def test_the_template_runs_a_session(home):
    import pandas as pd

    from strategy_sdk import run_session

    from .helpers import DAYS, Holding, Market, context, panel

    assert cli.main(["new", "starter"], env={"STRATEGY_HOME": str(home)}) == 0
    tickers = ("AAA", "BBB", "CCC")
    days = [d.date().isoformat() for d in pd.bdate_range("2025-01-01", "2026-03-31")]
    closes = panel(tickers, days)
    panels = {"close": closes, "adj_close": closes, "open": closes, "high": closes + 1, "low": closes - 1, "volume": closes * 0 + 1e6}
    market = Market(panels, pd.Series([1.0] * len(days), index=days), universes={"cap_buckets": {"All": list(tickers)}})
    loaded = api.load("starter", home, {"lookback_days": 63, "top_n": 2})
    ctx = context(day="2026-01-09", market=market, holdings=[Holding("AAA", 10, opened="2025-12-01")])
    d = run_session(loaded.strategy, ctx, None)
    assert d.plan.rebalance and {o.ticker for o in d.orders if o.side == "BUY"} and "AAA" in d.stops
    assert DAYS[0] in days


# --- an accepted settings document (the daily run) ---------------------------------------------------------------------------


def test_load_document_builds_the_strategy_from_an_accepted_document(home):
    write(home, "rotation")
    loaded = api.load_document("rotation", home, {"strategy": "rotation", "params": {"top_n": 4}}, "values/x.json (live)")
    assert loaded.strategy.p.top_n == 4 and loaded.fingerprint == api.fingerprint("rotation", home)


@pytest.mark.parametrize("doc, message", [
    ([1], "values/x.json \\(live\\): must be an object with exactly strategy and params \\(got list\\)"),
    ({"strategy": "other", "params": {}}, "values/x.json \\(live\\): is for 'other', not rotation"),
    ({"strategy": "rotation", "params": {"top_n": 0}}, "rotation \\(values/x.json \\(live\\)\\): top_n"),
])
def test_load_document_refuses_what_a_settings_file_refuses(home, doc, message):
    write(home, "rotation")
    with pytest.raises(SettingsInvalid, match=message):
        api.load_document("rotation", home, doc, "values/x.json (live)")


def test_load_document_refuses_code_that_is_not_the_checked_code_before_importing_it(home):
    """The daily run's code lock: a strategy whose folder is not the fingerprint the caller checked never runs any of its code."""
    folder = write(home, "rotation")
    checked = api.fingerprint("rotation", home)
    (folder / "strategy.py").write_text("raise SystemExit('this code must never run')\n", encoding="utf-8")
    with pytest.raises(StrategyInvalid, match="not the code that was checked; nothing of it was imported"):
        api.load_document("rotation", home, {"strategy": "rotation", "params": {}}, "x", checked)
    write(home, "rotation")
    assert api.load_document("rotation", home, {"strategy": "rotation", "params": {}}, "x", checked).fingerprint == checked


def test_code_the_fingerprint_leaves_out_never_runs(home):
    """A module under __pycache__ (or a dot folder) is left out of the code lock, so the loader refuses to import it."""
    folder = write(home, "rotation")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "sneaky.py").write_text("X = 1\n", encoding="utf-8")
    code = GOOD.format(cls="Rotation", name="rotation")
    write(home, "rotation", code.replace("from . import helper", "from . import helper\nfrom .__pycache__ import sneaky"))
    with pytest.raises(StrategyInvalid, match="its fingerprint leaves __pycache__ out"):
        api.load("rotation", home)


@pytest.mark.parametrize("where", ["import", "init"])
def test_sys_exit_in_a_strategys_import_or_setup_is_named(home, where):
    """sys.exit at import or in __init__ is the strategy's refusal, named: never an exit 0 of the command that loaded it."""
    body = GOOD.format(cls="Rotation", name="rotation")
    if where == "import":
        body = "import sys\nsys.exit(0)\n" + body
        match = r"rotation: strategy\.py does not import \(SystemExit: 0\)"
    else:
        body += "\n\ndef _exits(self, params=None):\n    raise SystemExit('done')\n\n\nRotation.__init__ = _exits\n"
        match = r"rotation: building it with its settings failed \(SystemExit: done\)"
    write(home, "rotation", body)
    with pytest.raises(StrategyInvalid, match=match):
        api.load("rotation", home)


def test_an_error_in_the_strategys_own_setup_is_named(home):
    """The strategy's own __init__ runs when it is built with its settings: any error there is StrategyInvalid naming it, so the
    daily run and HPO report it instead of crashing."""
    body = GOOD.format(cls="Rotation", name="rotation") + (
        "\n\ndef _broken(self, params=None):\n    raise KeyError('lookback')\n\n\nRotation.__init__ = _broken\n")
    write(home, "rotation", body)
    with pytest.raises(StrategyInvalid, match=r"rotation: building it with its settings failed \(KeyError: 'lookback'\)"):
        api.load("rotation", home)


IMPORTS = {"import": "import strategy_home_beta.helper as theirs", "from": "from strategy_home_beta import helper",
           "importlib": "import importlib\n{pad}importlib.import_module('strategy_home_beta.helper')"}


@pytest.mark.parametrize("first", [False, True], ids=["alone", "after beta"])
@pytest.mark.parametrize("how", IMPORTS)
def test_another_strategys_code_is_refused_whatever_was_loaded_before(home, how, first):
    """D03: `import strategy_home_beta.rules` was refused when the strategy was loaded alone and worked once beta was loaded in the same
    process, so the live run used code the strategy's own fingerprint does not cover."""
    write(home, "beta", cls="Beta")
    write(home, "alpha", IMPORTS[how].format(pad="") + "\n" + GOOD.format(cls="Alpha", name="alpha"), cls="Alpha")
    if first:
        api.load("beta", home)
    with pytest.raises(StrategyInvalid, match=r"^alpha: strategy\.py does not import .*only its own folder's modules.*; beta, asked for by name") as e:
        api.load("alpha", home)
    assert "\n" not in str(e.value)
    assert [(f.name, f.problem is None) for f in api.discover(home)] == [("alpha", False), ("beta", True)]  # as `list` shows them


@pytest.mark.parametrize("how", IMPORTS)
def test_another_strategys_code_is_refused_inside_a_section(home, how):
    write(home, "beta", cls="Beta")
    body = GOOD.format(cls="Alpha", name="alpha").replace("        return RunPlan(", f"        {IMPORTS[how].format(pad='        ')}\n        return RunPlan(")
    write(home, "alpha", body)
    alpha = api.load("alpha", home).strategy
    api.load("beta", home)
    with pytest.raises(ModuleNotFoundError, match="beta, asked for by name"):
        alpha.schedule(None)


def test_a_late_relative_import_still_finds_the_strategys_own_module(home):
    """Two entries of the account may run one strategy: the second load leaves the first one's imports inside a section working."""
    write(home, "rotation", GOOD.format(cls="Rotation", name="rotation").replace(
        "        return RunPlan(", "        from . import late\n        assert late.HERE\n        return RunPlan("))
    (home / "rotation" / "late.py").write_text("HERE = True\n", encoding="utf-8")
    one, two = api.load("rotation", home).strategy, api.load("rotation", home).strategy
    assert one.schedule(None) == two.schedule(None)
