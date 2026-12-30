"""tests.campaign's runner: what it refuses, hides and stops for (review findings R2-025 to R2-030). No case of a suite runs here."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from tests.campaign import __main__ as campaign
from tests.campaign import bench


@pytest.fixture
def ctx(tmp_path: Path) -> bench.Context:
    real = {v: str(tmp_path / "real" / v) for v in bench.HOMES}
    case = bench.Case("S9-PF-001", "portfolio", "data", "t", "e", lambda c: None)
    return bench.Context(case, tmp_path / "home", tmp_path / "sandbox", real)


@pytest.mark.parametrize("args,env", [
    (("portfolio", "sync"), {"MARKETDATA_HOME": "elsewhere"}),
    (("marketdata", "update"), {"PORTFOLIO_HOME": "elsewhere"}),
    (("marketdata", "update"), {"MARKETDATA_HOME": None}),  # the default folder is the real store
    (("app", "run"), {"ENGINE_HOME": "elsewhere"}),  # it writes the portfolio record too
])
def test_a_read_case_never_writes_a_real_home_by_moving_another(ctx, args, env):
    with pytest.raises(bench.CaseBug):
        ctx.run(*args, env=ctx.env(**env))


def test_amounts_and_quantities_are_hidden_and_dates_and_codes_are_not():
    scrub = bench.Scrubber({})
    for text in ("bought 1200 RELIANCE", "cash 9500.25", "cash 1,00,000", '"qty": 120', "120 shares of TCS", "nav=98.5", "value -4,500"):
        assert "<hidden>" in scrub(text) and not any(ch.isdigit() for ch in scrub(text)), scrub(text)
    for text in ("exit 1 on 2026-12-28", "71 of 747 cases", "price 2026-12-28", "row 2: NOSUCHSHARE1"):
        assert scrub(text) == text


def test_a_write_ahead_log_with_something_in_it_is_a_change(tmp_path):
    env = {"PORTFOLIO_HOME": str(tmp_path)}
    (tmp_path / "portfolio.sqlite").write_text("x")
    before = bench.fingerprint_homes(env)
    (tmp_path / "portfolio.sqlite-wal").write_text("")
    assert bench.fingerprint_homes(env) == before  # a reader leaves an empty one
    (tmp_path / "portfolio.sqlite-wal").write_text("page")
    assert bench.fingerprint_homes(env) != before


def test_the_tables_count_case_errors():
    row = {"id": "S9-PF-001", "area": "portfolio", "angle": "data", "title": "t", "expected": "e", "severity": "low", "status": "case-error", "seen": "s"}
    assert "| data | 1 | 0 | 0 | 0 | 1 |" in bench.summary(9, [row], "a", "b", 1)


@pytest.fixture
def suite(tmp_path, monkeypatch):
    """Two passing cases as suite 9, at noon; returns (run, clock)."""
    ran: list[str] = []
    cases = {i: bench.Case(i, "portfolio", "data", "t", "e", lambda c: ran.append(c.case.id)) for i in ("S9-PF-001", "S9-PF-002")}
    clock = [12, 12, 12, 12, 12, 12]
    monkeypatch.setattr(campaign, "CASES", cases)
    monkeypatch.setattr(campaign.importlib, "import_module", lambda name: None)
    monkeypatch.setattr(campaign, "_secrets_env", dict)
    monkeypatch.setattr(campaign, "now_ist", lambda: datetime(2026, 12, 29, clock.pop(0) if len(clock) > 1 else clock[0], tzinfo=bench.IST))
    return lambda *a: campaign.main(["--suite", "9", "--home", str(tmp_path / "camp"), *a]), clock, ran, tmp_path / "camp" / "suite_009"


def test_an_unknown_word_after_only_is_refused(suite, capsys):
    run, _, ran, _ = suite
    assert run("--only", "portfolio", "portfollio") == 2 and ran == [] and "portfollio" in capsys.readouterr().err


def test_a_run_stops_at_eight_and_continue_runs_the_rest(suite):
    run, clock, ran, folder = suite
    clock[:] = [19, 19, 19, 20]  # started, the first case, then the window opens
    assert run() == 2 and len(ran) < 2 and (folder / "summary.md").exists()
    clock[:] = [1]
    assert run("--continue") == 0 and sorted(ran) == ["S9-PF-001", "S9-PF-002"]


def test_fresh_refuses_when_the_old_results_can_not_be_deleted(suite, monkeypatch, capsys):
    run, _, ran, folder = suite
    assert run() == 0
    monkeypatch.setattr(campaign.shutil, "rmtree", lambda path: (_ for _ in ()).throw(PermissionError(13, "in use", str(path))))
    assert run("--fresh") == 2 and len(ran) == 2 and "in use" in capsys.readouterr().err
    assert json.loads((folder / "state.json").read_text(encoding="utf-8"))["finished"]
