"""python -m evaluator health and check: the settings and the portfolio's lot facts (ready), the fixed sample's tax and CAGR
(works), the contract's exit codes, and a bad overlay named."""

import json

from evaluator import cli, health


def test_health_reads_the_settings_and_the_portfolio_and_works_on_the_sample(capsys):
    assert cli.main(["health", "--json", "--ci", "--dry-run"], env={}) == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["schema"], doc["layer"], doc["mode"], doc["paths"]) == ("health/1", "evaluator", "ci", [])
    assert [(c["name"], c["tier"], c["status"]) for c in doc["checks"]] == [
        ("settings", "ready", "ok"), ("portfolio lot facts", "ready", "ok"), ("sample figures", "works", "ok")]
    assert doc["checks"][2]["data"] == {"taxInr": 48685.0, "cagr": 5.437914}


def test_a_bad_overlay_fails_ready_and_names_it(tmp_path, capsys):
    bad = tmp_path / "e.json"
    bad.write_text('{"pass": {"windowYears": 0, "stepYears": 1, "windowPassShare": 0.6}}', encoding="utf-8")
    assert cli.main(["health"], env={"EVALUATOR_CONFIG": str(bad)}) == 1
    assert "evaluator health: failed ready settings:" in capsys.readouterr().out


def test_a_portfolio_that_does_not_answer_and_a_sample_that_differs_fail(monkeypatch):
    from evaluator.adapters import portfolio

    monkeypatch.setattr(portfolio, "stt_pct", lambda: (_ for _ in ()).throw(OSError("no costs file")))
    monkeypatch.setattr(health.api, "metrics", lambda *a, **k: {"cagr": 0.0})
    doc = health.report({}, False, True)
    assert [c["status"] for c in doc["checks"]] == ["ok", "failed", "failed"]
    assert "OSError: no costs file" in doc["checks"][1]["detail"] and "expected" in doc["checks"][2]["detail"]
    assert health.exit_code(doc) == 1 and doc["mode"] == "beast"


def test_a_sample_that_cannot_be_read_fails_works(monkeypatch, tmp_path):
    monkeypatch.setattr(health, "SAMPLE", tmp_path / "missing.json")
    assert health.report({}, True, True)["checks"][-1]["status"] == "failed"


def test_check_prints_the_settings_and_refuses_a_bad_one(tmp_path, capsys):
    assert cli.main(["check"], env={}) == 0
    assert json.loads(capsys.readouterr().out)["pass"]["windowPassShare"] == 0.6
    bad = tmp_path / "e.json"
    bad.write_text('{"nope": 1}', encoding="utf-8")
    assert cli.main(["check"], env={"EVALUATOR_CONFIG": str(bad)}) == 1
    assert "unknown config key 'nope'" in capsys.readouterr().err
    assert cli.main(["--help"]) == 0 and cli.main(["frobnicate"]) == 1
