"""Review point 5, go-live dates (ADR 0013): the record keeps each change of the strategy that runs a portfolio's strategy part,
with the day it took effect; `status` shows the one live now. A paper portfolio keeps its own."""

import json

import pytest

from portfolio import cli
from portfolio.api import RunRecord, open_portfolio
from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from tests.portfolio.test_cli_contract import seed_record


@pytest.fixture
def cli_env(tmp_path):
    flows = tmp_path / "flows.csv"
    flows.write_text("date,type,amount_inr,note\n2026-09-01,OPENING,1000,start\n", encoding="utf-8")
    over = tmp_path / "over.json"
    over.write_text(json.dumps({"cashFlowsFile": str(flows), "seedFile": str(tmp_path / "seed.csv")}), encoding="utf-8")
    return {"PORTFOLIO_CONFIG": str(over), "PORTFOLIO_HOME": str(tmp_path / "home")}


def run(day: str) -> RunRecord:
    return RunRecord(f"live-{day}", "live", day, day, "ok", {"day": day})


def test_each_change_is_recorded_once_with_its_day(tmp_path):
    seed_record(tmp_path)
    with open_portfolio("live", tmp_path / "home", readonly=False) as p:
        assert p.live_strategy() is None
        assert p.go_live("live_rules", "1.0.3", "2026-09-21", run("2026-09-21"))
        assert not p.go_live("live_rules", "1.0.3", "2026-09-22", run("2026-09-22"))  # the same strategy: nothing new
        assert p.go_live("simple", "0.3.1", "2026-10-05", run("2026-10-05"))
        assert p.go_live("simple", "0.3.2", "2026-10-12", run("2026-10-12"))  # a new version is a change too
        assert p.live_strategy() == {"strategy": "simple", "version": "0.3.2", "since": "2026-10-12"}
        assert [h["since"] for h in p.strategy_history()] == ["2026-09-21", "2026-10-05", "2026-10-12"]
    with open_portfolio("paper-simple", tmp_path / "home", readonly=False) as paper:  # room for each paper strategy's own portfolio
        assert paper.go_live("simple", "0.3.2", "2026-10-12", run("paper-2026-10-12")) and paper.live_strategy()["strategy"] == "simple"


def test_status_shows_the_live_strategy_and_since_when(tmp_path, cli_env, capsys):
    seed_record(tmp_path)
    with open_portfolio("live", tmp_path / "home", readonly=False) as p:
        p.go_live("live_rules", None, "2026-09-21", run("2026-09-21"))
    assert cli.main(["status", "--json"], env=cli_env) == 0
    assert json.loads(capsys.readouterr().out)["liveStrategy"] == {"strategy": "live_rules", "version": None, "since": "2026-09-21"}
    assert cli.main(["status"], env=cli_env) == 0
    assert "live strategy: live_rules since 2026-09-21" in capsys.readouterr().out


def test_go_live_survives_a_snapshot_and_an_old_snapshot_has_none():
    b = fold(Book("live", 0.0, keep_log=True), [Event("live", "strategy", "2026-09-21", "GoLive", "G1", {"strategy": "simple", "version": "0.3.1"})])
    assert Book.restore(b.snapshot()).live_strategy() == ("2026-09-21", "simple", "0.3.1")
    old = b.snapshot()
    del old["strategies"]
    assert Book.restore(old).live_strategy() is None
