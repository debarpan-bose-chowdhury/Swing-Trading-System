"""The code lock (Strategy SDK design S11): risk accept records each account.json strategy's fingerprint from the SDK; the files
check still compares account.json and the values files only; code_check refuses a strategy whose code changed since accept."""

import io
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from risk import api, cli
from risk.adapters.strategies import fingerprints
from risk.errors import Refused
from risk.home import NotAccepted, require_accepted
from risk.store.sqlite import RiskStore
from strategy_sdk import api as sdk
from tests.risk.homes import make_home, make_strategies

NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))


@pytest.fixture
def homes(tmp_path):
    return make_home(tmp_path), make_strategies(tmp_path)


def accept(risk_home, strategy_home, monkeypatch, text="yes\n"):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    return cli.main(["accept"], env={"RISK_HOME": str(risk_home), "STRATEGY_HOME": str(strategy_home)}, now=NOW)


def test_accept_records_every_named_strategys_fingerprint(homes, monkeypatch, capsys):
    risk_home, strategy_home = homes
    assert accept(risk_home, strategy_home, monkeypatch) == 0
    accepted = require_accepted(risk_home)
    assert dict(accepted.fingerprints) == {n: sdk.fingerprint(n, strategy_home) for n in ("live_rules", "simple")}
    assert set(accepted.values) == {"values/live_rules.json", "values/simple.json"}  # fingerprints are not values files
    assert "code:live_rules" in capsys.readouterr().out  # the owner sees what is recorded


def test_code_check_passes_until_the_code_changes(homes, monkeypatch, capsys):
    risk_home, strategy_home = homes
    accept(risk_home, strategy_home, monkeypatch)
    accepted = api.accepted(risk_home)
    current = {n: sdk.fingerprint(n, strategy_home) for n in ("live_rules", "simple")}
    api.code_check(accepted, current)
    (strategy_home / "simple" / "strategy.py").write_text("# simple, edited\n", encoding="utf-8")
    edited = {n: sdk.fingerprint(n, strategy_home) for n in ("live_rules", "simple")}
    with pytest.raises(NotAccepted, match="simple: its code changed since accepted version 1: review the strategy, then run python -m risk accept"):
        api.code_check(accepted, edited)
    assert api.accepted(risk_home).version_no == 1  # the files check does not look at code (a backtest runs any code)


def test_accepting_the_edited_code_shows_it_and_records_version_2(homes, monkeypatch, capsys):
    risk_home, strategy_home = homes
    accept(risk_home, strategy_home, monkeypatch)
    capsys.readouterr()
    (strategy_home / "live_rules" / "helper.py").write_text("X = 1\n", encoding="utf-8")
    assert accept(risk_home, strategy_home, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "code:live_rules" in out and "accepted version 2" in out
    assert require_accepted(risk_home).fingerprints["live_rules"] == sdk.fingerprint("live_rules", strategy_home)


def test_a_version_without_fingerprints_is_refused_by_the_code_check(homes):
    risk_home, _ = homes
    from risk.home import current_files

    text, values = current_files(risk_home)
    with RiskStore.open(risk_home, readonly=False) as store:
        store.accept(text, values, NOW, expected_version=None)  # as accepted before the lock
    with pytest.raises(NotAccepted, match="live_rules: no code fingerprint recorded at accepted version 1; simple: no code"):
        api.code_check(api.accepted(risk_home), {"live_rules": "0" * 64, "simple": "0" * 64})


def test_accept_needs_the_strategy_home(homes, monkeypatch, capsys):
    risk_home, strategy_home = homes
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    assert cli.main(["accept"], env={"RISK_HOME": str(risk_home)}, now=NOW) == 1
    assert "STRATEGY_HOME is not set" in capsys.readouterr().err


def test_accept_refuses_a_named_strategy_without_a_folder(tmp_path, monkeypatch, capsys):
    risk_home, strategy_home = make_home(tmp_path), make_strategies(tmp_path, ("live_rules",))
    assert accept(risk_home, strategy_home, monkeypatch) == 1
    assert "simple: no fingerprint" in capsys.readouterr().err
    if RiskStore.exists(risk_home):
        with RiskStore.open(risk_home) as store:
            assert store.accepted() is None


def test_fingerprints_adapter_names_each_strategy_once(homes):
    _, strategy_home = homes
    got = fingerprints(["simple", "live_rules", "simple"], {"STRATEGY_HOME": str(strategy_home)})
    assert list(got) == ["simple", "live_rules"]
    with pytest.raises(Refused, match="STRATEGY_HOME is not set"):
        fingerprints(["simple"], {})


@pytest.mark.parametrize("entries, message", [
    ({"code:other": "0" * 64}, "for strategies account.json does not name: code:other"),
    ({"code:simple": "not-a-hash"}, "not a sha256: code:simple"),
])
def test_the_store_refuses_odd_fingerprints(homes, entries, message):
    risk_home, _ = homes
    from risk.home import current_files

    text, values = current_files(risk_home)
    with RiskStore.open(risk_home, readonly=False) as store, pytest.raises(Refused, match=message):
        store.accept(text, {**values, **entries}, NOW, expected_version=None)


def test_status_and_verify_still_match_after_a_code_only_accept(homes, monkeypatch, capsys):
    risk_home, strategy_home = homes
    env = {"RISK_HOME": str(risk_home), "STRATEGY_HOME": str(strategy_home)}
    accept(risk_home, strategy_home, monkeypatch)
    capsys.readouterr()
    assert cli.main(["status", "--json"], env=env) == 0
    assert json.loads(capsys.readouterr().out)["filesMatch"] is True
    assert cli.main(["verify"], env=env) == 0
    assert cli.main(["check"], env=env) == 0
    assert "accepted version 1: a run uses it" in capsys.readouterr().out


def test_status_and_check_report_code_drift(homes, monkeypatch, capsys):
    risk_home, strategy_home = homes
    env = {"RISK_HOME": str(risk_home), "STRATEGY_HOME": str(strategy_home)}
    accept(risk_home, strategy_home, monkeypatch)
    (strategy_home / "simple" / "strategy.py").write_text("# edited\n", encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["status", "--json"], env=env) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["filesMatch"] is True and out["codeMatch"] is False and "simple: its code changed" in out["code"]
    assert cli.main(["check"], env=env) == 0
    assert "strategy code: simple: its code changed since accepted version 1" in capsys.readouterr().out
    assert cli.main(["status"], env={"RISK_HOME": str(risk_home)}) == 0
    assert "strategy code: not checked (STRATEGY_HOME is not set" in capsys.readouterr().out
    assert cli.main(["status", "--json"], env={"RISK_HOME": str(risk_home)}) == 0
    assert json.loads(capsys.readouterr().out)["codeMatch"] is None


def test_the_accept_diff_labels_fingerprints(homes, monkeypatch, capsys):
    risk_home, strategy_home = homes
    accept(risk_home, strategy_home, monkeypatch)
    assert "code:simple (strategy code fingerprint)" in capsys.readouterr().out
