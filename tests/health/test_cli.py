"""python -m health end to end with fake layers and a fake disk: the summary or JSON it prints and its exit code."""

import json

from health import cli, config
from tests.health.fakes import Disk, Probe, answer, check, report


def everyone(mode: str = "beast", status: str = "ok", dry_run: bool = False) -> Probe:
    names = ["marketdata", "news", "portfolio", "risk", "strategy_sdk", "evaluator", "engine", "backtest", "hpo"]
    extra = [check("sample run", "works")] if dry_run else []
    return Probe({n: answer(report(n, mode, [check(status=status), *extra])) for n in names})


def test_all_ok_on_beast_exits_0_with_a_summary(tmp_path, capsys):
    probe = everyone()
    assert cli.main([], probe=probe, disk=Disk({str(tmp_path): ("C:", 100)}), repo=tmp_path) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "health (beast): ok, exit 0: 9 layers (9 ok)" and out[-1].split() == ["machine", "ok"]
    assert {a[1:] for a in probe.asked} == {("beast", False)}


def test_ci_dry_run_json(tmp_path, capsys):
    probe = everyone("ci", dry_run=True)
    assert cli.main(["--ci", "--dry-run", "--json"], probe=probe, disk=Disk({}), repo=tmp_path) == 0
    doc = json.loads(capsys.readouterr().out)
    assert (doc["mode"], doc["status"], doc["exitCode"], doc["machine"]) == ("ci", "ok", 0, [])
    assert {a[1:] for a in probe.asked} == {("ci", True)}


def test_a_failed_layer_exits_1_and_could_not_tell_exits_3(tmp_path):
    assert cli.main([], probe=everyone(status="failed"), disk=Disk({}), repo=tmp_path) == 1
    assert cli.main([], probe=everyone(status="unknown"), disk=Disk({}), repo=tmp_path) == 3
    assert cli.main([], probe=everyone(status="degraded"), disk=Disk({}), repo=tmp_path) == 0


def test_only_asks_the_named_layers(tmp_path, capsys):
    probe = everyone()
    assert cli.main(["--only", "risk", "--only", "news"], probe=probe, disk=Disk({}), repo=tmp_path) == 0
    assert [a[0] for a in probe.asked] == ["news", "risk"]
    assert cli.main(["--only", "nope"], probe=probe, disk=Disk({}), repo=tmp_path) == 1
    assert "--only: unknown layer 'nope'" in capsys.readouterr().err


def test_a_bad_config_exits_1(tmp_path, capsys, monkeypatch):
    bad = tmp_path / "c.json"
    bad.write_text("{}")
    real = config.load
    monkeypatch.setattr(config, "load", lambda: real(bad))
    assert cli.main([], probe=everyone(), disk=Disk({}), repo=tmp_path) == 1
    assert capsys.readouterr().err.startswith(f"health: {bad}: missing disk, layers")


def test_serve_starts_the_https_server(monkeypatch):
    started = []
    monkeypatch.setattr("health.serve.serve", lambda: started.append(True))
    assert cli.main(["serve"]) == 0 and started == [True]
