"""python -m risk: accept (diff, typed yes), status, verify, check and show-limits against a temporary RISK_HOME; exit codes per
the table (0 done, 1 failed or refused)."""

import io
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

from risk import cli
from risk.adapters.strategies import load_problems
from risk.home import current_files
from risk.store.sqlite import FILE, RiskStore
from tests.cli_run import tree
from tests.risk.homes import edit_account, make_home, make_strategies, simple_values


@pytest.fixture
def home(tmp_path):
    return make_home(tmp_path)


@pytest.fixture
def env(home, tmp_path):
    return {"RISK_HOME": str(home), "STRATEGY_HOME": str(make_strategies(tmp_path))}


def answer(monkeypatch, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def accept(env, monkeypatch, text="yes\n"):
    answer(monkeypatch, text)
    return cli.main(["accept"], env=env)


def versions(home):
    if not RiskStore.exists(home):
        return 0
    with RiskStore.open(home) as store:
        current = store.accepted()
    return 0 if current is None else current.version_no


@pytest.mark.parametrize("change, problem", [
    (lambda home, sh: (home / "values" / "simple.json").write_text(json.dumps(simple_values(999)), encoding="utf-8"),
     r"paper\[0\]: simple \(values/simple\.json \(paper\[0\]\)\): lookback_days: 999 is outside 5\.\.400"),
    (lambda home, sh: edit_account(home, paper=[{"strategy": "simple", "pin": "0.4.x", "values": "values/simple.json", "startCapitalInr": 100000}]),
     r"paper\[0\]\.pin 0\.4\.x does not match simple version 0\.3\.0"),
    (lambda home, sh: (sh / "simple" / "strategy.py").write_text("import not_a_module\n", encoding="utf-8"),
     r"paper\[0\]: simple: strategy\.py does not import \(ModuleNotFoundError"),
    (lambda home, sh: (home / "values" / "simple.json").write_text(json.dumps({"strategy": "live_rules", "params": {}}), encoding="utf-8"),
     r"paper\[0\]: .*is for 'live_rules', not simple"),
])
def test_accept_refuses_an_entry_the_daily_run_would_refuse(home, env, monkeypatch, capsys, change, problem):
    """Accept loads each entry as the daily run will, before the question: settings out of range, a pin the version does not
    match, a strategy that does not import and another strategy's values file are refused, and nothing is recorded."""
    change(home, Path(env["STRATEGY_HOME"]))
    assert accept(env, monkeypatch) == 1
    captured = capsys.readouterr()
    assert "account.json refused: the daily run would not run these entries; nothing recorded" in captured.err
    assert re.search(problem, captured.err), captured.err
    assert cli.PROMPT not in captured.out and versions(home) == 0


def test_a_strategy_sees_no_secret_and_no_home_during_accept(home, env, monkeypatch, tmp_path, capsys):
    """S1-RK-057: accept loaded the strategies in its own process, with the broker's secrets and every home in reach."""
    seen = tmp_path / "seen.txt"
    code = Path(env["STRATEGY_HOME"]) / "simple" / "strategy.py"
    code.write_text(f"import os\nprint('noise')\nopen({str(seen)!r}, 'w').write(' '.join(sorted(os.environ)))\n" + code.read_text(encoding="utf-8"),
                    encoding="utf-8")
    monkeypatch.setenv("ANGEL_API_KEY", "placeholder")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert accept(env, monkeypatch, "no\n") == 1 and cli.PROMPT in capsys.readouterr().out
    names = seen.read_text().split()
    assert "PATH" in {n.upper() for n in names} and not [n for n in names if n.startswith("ANGEL_") or n.endswith("_HOME")]


def test_a_strategy_that_ends_its_process_is_refused(home, env, monkeypatch, capsys):
    (Path(env["STRATEGY_HOME"]) / "simple" / "strategy.py").write_text("import os\nos._exit(7)\n", encoding="utf-8")
    assert accept(env, monkeypatch) == 1 and "(exit 7) without an answer" in capsys.readouterr().err and versions(home) == 0


def test_the_entry_check_in_this_process(env):
    """What the entry check's own process runs, here where coverage sees it."""
    entries = [["live", "simple", "0.4.x", "values/simple.json", simple_values(252)], ["paper[0]", "simple", "0.3.x", "v.json", simple_values(999)]]
    pin, setting = load_problems(Path(env["STRATEGY_HOME"]), entries)
    assert pin == "live.pin 0.4.x does not match simple version 0.3.0" and "999 is outside" in setting


def test_accept_notes_a_since_after_today(home, env, monkeypatch, capsys):
    edit_account(home, live={"strategy": "live_rules", "pin": "1.0.x", "values": "values/live_rules.json", "since": "2099-01-01"})
    assert accept(env, monkeypatch) == 0
    assert "note: live_rules.live_rules since 2099-01-01 is after today: the daily run stops on each day before it until then" in capsys.readouterr().out


def test_the_first_accept_shows_the_whole_file_and_records_version_1_on_yes(home, env, monkeypatch, capsys):
    assert accept(env, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "+++ account.json" in out and '+  "heatCapPct": 0.12,' in out
    assert "+++ values/simple.json" in out
    assert "Type yes to accept:" in out and "accepted version 1" in out
    assert versions(home) == 1


def test_a_change_shows_its_diff_and_no_records_nothing(home, env, monkeypatch, capsys):
    assert accept(env, monkeypatch) == 0
    edit_account(home, heatCapPct=0.10)
    capsys.readouterr()
    assert accept(env, monkeypatch, "no\n") == 1
    out, err = capsys.readouterr()
    assert '-  "heatCapPct": 0.12,' in out and '+  "heatCapPct": 0.1,' in out
    assert "--- account.json (accepted version 1)" in out and "values/simple.json" not in out  # unchanged files show no diff
    assert "nothing recorded" in err
    assert versions(home) == 1


@pytest.mark.parametrize("text", ["", "y\n", "Yes\n", "yes please\n"])
def test_only_exactly_yes_accepts(home, env, monkeypatch, capsys, text):
    assert accept(env, monkeypatch, text) == 1
    assert versions(home) == 0


def test_yes_after_a_change_records_version_2(home, env, monkeypatch, capsys):
    assert accept(env, monkeypatch) == 0
    (home / "values" / "simple.json").write_text(json.dumps(simple_values(126)), encoding="utf-8")
    assert accept(env, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "+++ values/simple.json (current)" in out and "accepted version 2" in out
    assert versions(home) == 2


def test_accepting_unchanged_files_asks_nothing(home, env, monkeypatch, capsys):
    assert accept(env, monkeypatch) == 0
    capsys.readouterr()
    assert accept(env, monkeypatch, "") == 0
    out = capsys.readouterr().out
    assert "nothing to accept" in out and "Type yes" not in out


def test_a_bad_account_is_refused_with_its_lines_and_nothing_recorded(home, env, monkeypatch, capsys):
    edit_account(home, heatCapPct=2, tradingState="paused")
    assert accept(env, monkeypatch) == 1
    err = capsys.readouterr().err
    assert "heatCapPct:" in err and "tradingState:" in err
    assert not RiskStore.exists(home)


def test_a_yes_flag_does_not_exist(env, monkeypatch, capsys):
    answer(monkeypatch, "")
    assert cli.main(["accept", "--yes"], env=env) == 1
    assert "unrecognized arguments: --yes" in capsys.readouterr().err


def test_a_refused_home_is_exit_1_naming_it(monkeypatch, capsys):
    assert cli.main(["status"], env={}) == 1
    assert "RISK_HOME is not set" in capsys.readouterr().err
    assert cli.main(["status"], env={"RISK_HOME": r"C:\Users\x\OneDrive\risk"}) == 1
    assert "outside OneDrive" in capsys.readouterr().err


def test_status_json_before_and_after_accept(home, env, monkeypatch, capsys):
    assert cli.main(["status", "--json"], env=env) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"home": str(home.resolve()), "acceptedVersion": None, "acceptedAt": None, "verified": True, "filesMatch": False,
                   "codeMatch": None, "code": None, "live": None, "paper": [], "tradingState": None}
    accept(env, monkeypatch)
    capsys.readouterr()
    assert cli.main(["status", "--json"], env=env) == 0
    out = json.loads(capsys.readouterr().out)
    assert {"live", "paper", "tradingState", "acceptedVersion"} <= set(out)
    assert out["acceptedVersion"] == 1 and out["filesMatch"] is True and out["tradingState"] == "active" and out["codeMatch"] is True
    assert out["live"] == {"label": "live_rules.live_rules", "strategy": "live_rules", "pin": "1.0.x", "values": "values/live_rules.json",
                           "since": "2026-12-22"}
    assert out["paper"] == [{"label": "simple.simple", "strategy": "simple", "pin": "0.3.x", "values": "values/simple.json",
                             "startCapitalInr": 100000.0}]
    edit_account(home, tradingState="halted")
    assert cli.main(["status", "--json"], env=env) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["filesMatch"], out["tradingState"]) == (False, "active")  # what is in force is the accepted version


def test_status_lines(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    capsys.readouterr()
    assert cli.main(["status"], env=env) == 0
    out = capsys.readouterr().out
    assert "accepted version 1" in out and "live: live_rules 1.0.x since 2026-12-22" in out \
        and "paper: simple.simple (simple 0.3.x, settings values/simple.json)" in out


def test_verify_is_0_when_the_chain_holds_and_the_files_match(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    capsys.readouterr()
    assert cli.main(["verify"], env=env) == 0
    assert "verify ok" in capsys.readouterr().out


def test_verify_is_1_with_nothing_accepted(env, capsys):
    assert cli.main(["verify"], env=env) == 1
    assert "python -m risk accept" in capsys.readouterr().err


def test_verify_reports_files_changed_since_the_accepted_version(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    edit_account(home, heatCapPct=0.10)
    capsys.readouterr()
    assert cli.main(["verify"], env=env) == 1
    assert "account.json changed since accepted version 1" in capsys.readouterr().err


def test_verify_is_1_on_a_tampered_store(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    con = sqlite3.connect(home / FILE, isolation_level=None)
    con.execute("DROP TRIGGER accepted_no_update")
    con.execute("UPDATE accepted SET accepted_at = 'x'")
    con.close()
    capsys.readouterr()
    assert cli.main(["verify"], env=env) == 1
    assert "accepted version 1" in capsys.readouterr().err


def test_check_is_0_and_says_whether_the_files_are_accepted(home, env, monkeypatch, capsys):
    assert cli.main(["check"], env=env) == 0
    assert "not accepted yet" in capsys.readouterr().out
    accept(env, monkeypatch)
    capsys.readouterr()
    assert cli.main(["--check"], env=env) == 0
    assert "check ok" in capsys.readouterr().out


def test_check_warns_on_a_do_not_trade_symbol_the_store_never_listed(home, env, monkeypatch, capsys):
    """A misspelt doNotTrade symbol blocks nothing: check names it (or says it could not look, with no store)."""
    from risk.adapters import marketdata as md_adapter

    assert cli.main(["check"], env=env) == 0
    assert "doNotTrade: empty" in capsys.readouterr().out
    edit_account(home, doNotTrade=["INFY", "RELIANSE"])
    monkeypatch.setattr(md_adapter, "unknown_symbols", lambda symbols: ["RELIANSE"])
    assert cli.main(["check"], env=env) == 0
    assert ("warning: doNotTrade names RELIANSE, which the market data store has never listed: check the spelling"
            in capsys.readouterr().out)
    monkeypatch.setattr(md_adapter, "unknown_symbols", lambda symbols: [])
    assert cli.main(["check"], env=env) == 0
    assert "doNotTrade: 2 symbols, each known to the market data store" in capsys.readouterr().out

    def no_store(symbols):
        raise cli.Refused("the market data store does not open (FileNotFoundError): the symbols were not checked")

    monkeypatch.setattr(md_adapter, "unknown_symbols", no_store)
    assert cli.main(["check"], env=env) == 0
    assert "doNotTrade: the market data store does not open (FileNotFoundError)" in capsys.readouterr().out


def test_a_multiplier_that_never_allows_full_investment_is_warned_of_and_still_accepted(home, env, monkeypatch, capsys):
    cushion = {"kind": "cushion", "maxDrawdownPct": 0.3, "multiplier": 3.33, "restartFrom": None}
    edit_account(home, drawdown=cushion)  # 0.999: rounding, no warning
    assert cli.main(["check"], env=env) == 0
    assert "never invests more" not in capsys.readouterr().out
    edit_account(home, drawdown={**cushion, "multiplier": 0.5})
    said = "warning: drawdown.multiplier 0.5 x maxDrawdownPct 0.3 never invests more than 15% of NAV, even at a new high; 3.33 or more allows 100%"
    assert cli.main(["check"], env=env) == 0
    assert said in capsys.readouterr().out
    accept(env, monkeypatch)
    assert said in capsys.readouterr().out and versions(home) == 1


def test_verify_names_a_strategy_code_change(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    (Path(env["STRATEGY_HOME"]) / "simple" / "strategy.py").write_text("# edited\n", encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["verify"], env=env) == 0
    assert "strategy code: simple: its code changed since accepted version 1" in capsys.readouterr().out


def test_check_after_accept_writes_nothing(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    before = tree(home)
    for argv in (["check"], ["status", "--json"], ["verify"], ["show-limits"]):
        assert cli.main(argv, env=env) == 0, argv
    assert tree(home) == before


def test_accept_on_a_tampered_store_is_refused_before_the_question(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    con = sqlite3.connect(home / FILE, isolation_level=None)
    con.execute("DROP TRIGGER accepted_no_update")
    con.execute("UPDATE accepted SET accepted_at = 'x'")
    con.close()
    edit_account(home, heatCapPct=0.10)
    capsys.readouterr()
    assert accept(env, monkeypatch) == 1
    out, err = capsys.readouterr()
    assert "Type yes" not in out and "python -m risk verify" in err


def test_check_is_1_on_a_bad_account(home, env, capsys):
    edit_account(home, maxInvestedPct=0)
    assert cli.main(["check"], env=env) == 1
    assert "maxInvestedPct:" in capsys.readouterr().err


def test_show_limits_prints_the_accepted_static_limits(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    capsys.readouterr()
    assert cli.main(["show-limits"], env=env) == 0
    out = capsys.readouterr().out
    for line in ("portfolio: live (live_rules 1.0.x)", "trading state: active", "drawdown: cushion, max drawdown 30%, multiplier 3.33",
                 "heat cap: 12% of NAV", "minimum new order: lower of Rs 25,000 and 3% of NAV", "name cap: LargeCap 10%, MidCap 8%, SmallCap 6%",
                 "max order: none", "NAV-based rupee figures"):
        assert line in out, line
    assert cli.main(["show-limits", "--portfolio", "simple.simple"], env=env) == 0
    out = capsys.readouterr().out
    assert "portfolio: simple.simple (paper, simple 0.3.x)" in out and "start capital: Rs 100,000" in out


def test_status_and_show_limits_print_in_windows_cp1252(home, env, monkeypatch, capsys):
    """Windows writes a pipe or a file in cp1252, which has no rupee sign: every line must encode there."""
    accept(env, monkeypatch)
    capsys.readouterr()
    for args in (["status"], ["show-limits"], ["show-limits", "--portfolio", "simple.simple"]):
        assert cli.main(args, env=env) == 0
        capsys.readouterr().out.encode("cp1252")


def test_show_limits_refuses_an_unknown_portfolio_or_nothing_accepted(home, env, monkeypatch, capsys):
    assert cli.main(["show-limits"], env=env) == 1
    assert "python -m risk accept" in capsys.readouterr().err
    accept(env, monkeypatch)
    capsys.readouterr()
    assert cli.main(["show-limits", "--portfolio", "momentum"], env=env) == 1
    err = capsys.readouterr().err
    assert "momentum" in err and "live, simple" in err
    (home / "risk.sqlite").rename(home / "gone.sqlite")  # S12-REP-078: the record lost, its backups there
    assert cli.main(["show-limits"], env=env) == 1
    err = capsys.readouterr().err
    assert "to restore the newest backup (risk_" in err and "Traceback" not in err


def test_no_command_is_a_usage_error(env, capsys):
    assert cli.main([], env=env) == 1
    assert "usage:" in capsys.readouterr().err


def test_accept_is_refused_when_another_accept_lands_while_the_owner_reads_the_diff(home, env, monkeypatch, capsys):
    """The yes was to the diff against nothing accepted; a version recorded meanwhile makes that diff stale: nothing recorded."""

    class SomeoneElseAccepts(io.StringIO):
        def readline(self, *args):
            with RiskStore.open(home, readonly=False) as store:
                store.accept(*current_files(home), datetime(2026, 12, 22, 9, 0), expected_version=None)
            return "yes\n"

    monkeypatch.setattr(sys, "stdin", SomeoneElseAccepts())
    assert cli.main(["accept"], env=env) == 1
    assert "accepted version 1 was recorded since" in capsys.readouterr().err
    assert versions(home) == 1


def test_a_store_file_sqlite_cannot_read_is_exit_1_naming_it(home, env, capsys):
    (home / FILE).write_bytes(b"not a database" * 100)
    copy = home / "backups" / "risk_2026-12-01.sqlite"
    copy.parent.mkdir()
    copy.write_bytes(b"a copy")
    assert cli.main(["status"], env=env) == 0 and "record: " in capsys.readouterr().out  # status still answers (S1-RK-083)
    assert cli.main(["status", "--json"], env=env) == 0 and json.loads(capsys.readouterr().out)["verified"] is False
    assert cli.main(["verify"], env=env) == 1 and copy.name in capsys.readouterr().err  # and verify names the copy (S1-RK-082)
    for argv in (["verify"], ["check"], ["show-limits"]):
        assert cli.main(argv, env=env) == 1, argv
        err = capsys.readouterr().err
        assert f"{home / FILE}: sqlite cannot open it (file is not a database)" in err and "Traceback" not in err, argv


def test_accept_takes_a_backup_and_a_failed_verify_names_it(home, env, monkeypatch, capsys):
    accept(env, monkeypatch)
    copies = sorted((home / "backups").glob("risk_*.sqlite"))
    assert len(copies) == 1 and "backup risk_" in capsys.readouterr().out
    con = sqlite3.connect(copies[0])
    assert con.execute("SELECT count(*) FROM accepted").fetchone()[0] == 1
    con.close()
    edit_account(home, heatCapPct=0.10)
    assert cli.main(["verify"], env=env) == 1
    err = capsys.readouterr().err
    assert f"to restore the newest backup ({copies[0].name})" in err and f"move {FILE}-journal away" in err
    (home / FILE).unlink()  # the record itself gone: the copy is named too
    assert cli.main(["verify"], env=env) == 1 and copies[0].name in capsys.readouterr().err
