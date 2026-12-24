"""The broker probe (`python -m portfolio probe`) against a fake HTTP session: field names and types listed, never values; missing
fields and failures named; missing secrets refused by name. (Moved with the probe from app/analyst, which the Strategy SDK replaced.)"""

import json

from portfolio import cli
from portfolio.adapters import angelone as broker
from portfolio.services import probe
from tests.portfolio.test_angelone import LOGIN, err, make, ok


def run_probe(script):
    b, _, _ = make([LOGIN, *script])
    b.login()
    lines = []
    return probe.probe(b, out=lines.append), "\n".join(lines)


def good():
    h = dict.fromkeys(broker.EXPECTED["holdings"], "1")
    p = dict.fromkeys(broker.EXPECTED["positions"], "1")
    t = dict.fromkeys(broker.EXPECTED["tradebook"], "1")
    return [ok([h]), ok([p]), ok([t]), ok({"net": "1.0", **dict.fromkeys(broker.EXPECTED["funds"], "1.0")})]


def test_lists_field_names_and_types_but_never_values():
    problems, text = run_probe(good())
    assert problems == 0
    assert "holdings: 1 row(s)" in text and "  t1quantity: str" in text and "  net: str" in text
    assert "1.0" not in text


def test_reports_missing_fields_failures_and_empty_endpoints():
    h = {f: "1" for f in broker.EXPECTED["holdings"] if f != "t1quantity"}
    problems, text = run_probe([ok([h]), err("AB9999"), ok([]), ok({})])
    assert problems == 2
    assert "MISSING expected fields: t1quantity" in text
    assert "positions: FAILED AB9999" in text
    assert "cannot be confirmed now" in text


def test_the_command_refuses_missing_secrets_by_name(tmp_path, capsys):
    over = tmp_path / "over.json"
    over.write_text(json.dumps({}), encoding="utf-8")
    empty = tmp_path / "none.env"
    empty.write_text("", encoding="utf-8")
    env = {"PORTFOLIO_CONFIG": str(over), "PORTFOLIO_HOME": str(tmp_path / "home"), "MARKETDATA_CREDENTIALS": str(empty)}  # never the real file
    assert cli.main(["probe"], env=env) == 1
    assert "ANGEL_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "home").exists()  # it writes nothing


class FakeBroker:
    """Stands in for AngelOne in the command: login fails or works, and logout is always called."""

    fail_login = False
    calls: list = []

    def __init__(self, cfg, secrets, log):
        FakeBroker.calls = []

    def login(self):
        FakeBroker.calls.append("login")
        if FakeBroker.fail_login:
            raise broker.LoginFailed("AG8001")

    def logout(self):
        FakeBroker.calls.append("logout")


def _env(tmp_path):
    over = tmp_path / "over.json"
    over.write_text(json.dumps({}), encoding="utf-8")
    return {"PORTFOLIO_CONFIG": str(over), "PORTFOLIO_HOME": str(tmp_path / "home")}


def test_the_command_reports_ok_or_problems_and_always_logs_out(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(broker, "AngelOne", FakeBroker)
    monkeypatch.setattr("portfolio.credentials.broker_secrets", lambda env: {})
    for found, code, text in ((0, 0, "probe: ok"), (2, 1, "probe: 2 problem(s)")):
        FakeBroker.fail_login = False
        monkeypatch.setattr(probe, "probe", lambda b, n=found: n)
        assert cli.main(["probe"], env=_env(tmp_path)) == code
        assert text in capsys.readouterr().out
        assert FakeBroker.calls == ["login", "logout"]


def test_a_failed_login_is_named_by_its_code_only(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(broker, "AngelOne", FakeBroker)
    monkeypatch.setattr("portfolio.credentials.broker_secrets", lambda env: {})
    FakeBroker.fail_login = True
    assert cli.main(["probe"], env=_env(tmp_path)) == 1
    assert "probe: login failed: AG8001" in capsys.readouterr().err
    assert FakeBroker.calls == ["login"]
