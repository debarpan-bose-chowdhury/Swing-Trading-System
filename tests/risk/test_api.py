"""The entry point: the accepted account from RISK_HOME (or a given home), and a review recorded as canonical JSON."""

import dataclasses
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from risk import api
from risk.core.manager import Review
from risk.errors import Refused
from risk.home import current_files
from risk.store.sqlite import FILE, RiskStore
from tests.risk.factory import account, buy, facts, held
from tests.risk.homes import edit_account, make_home

NOW = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)


def accept(home):
    text, values = current_files(home)
    with RiskStore.open(home, readonly=False) as store:
        last = store.accepted()
        store.accept(text, values, NOW, expected_version=last.version_no if last else None)


def a_review() -> Review:
    return api.review(account(maxOrdersPerDay=1), [buy("AAA", 100), buy("BBB", 100)], facts(holdings=[held("CCC", 10)]))


def stored(home) -> list[tuple[str, str, str, str]]:
    with sqlite3.connect(home / FILE) as con:
        return con.execute("SELECT portfolio, asof, run_id, review_json FROM reviews ORDER BY seq").fetchall()


def test_load_accepted_reads_the_given_home(tmp_path):
    home = make_home(tmp_path)
    accept(home)
    assert api.load_accepted(home) == api.accepted(home).account and api.accepted(home).version_no == 1
    assert api.load_accepted(home).live.strategy == "live_rules"


def test_load_accepted_defaults_to_risk_home(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    accept(home)
    monkeypatch.setenv("RISK_HOME", str(home))
    assert api.load_accepted().live.pin == "1.0.x"
    monkeypatch.delenv("RISK_HOME")
    with pytest.raises(Refused, match="RISK_HOME is not set"):
        api.load_accepted()


def test_a_changed_account_is_not_accepted(tmp_path):
    home = make_home(tmp_path)
    accept(home)
    edit_account(home, tradingState="halted")
    with pytest.raises(api.NotAccepted, match="account.json changed since accepted version 1"):
        api.load_accepted(home)


def test_review_json_is_canonical_and_whole():
    result = a_review()
    text = api.review_json(result)
    doc = json.loads(text)
    assert text == json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert set(doc) == {"orders", "verdicts", "limits", "warnings"}
    assert [(v["ticker"], v["status"], v["rule"], v["qtyIn"], v["qtyOut"]) for v in doc["verdicts"]] == [
        (v.ticker, v.status, v.rule, v.qty_in, v.qty_out) for v in result.verdicts]
    assert doc["limits"]["drawdown"]["reason"] == result.limits.drawdown.reason
    assert doc["limits"]["nameCapInr"] == dict(result.limits.name_cap_inr) and doc["limits"]["blocked"] == sorted(result.limits.blocked)
    assert [o["ticker"] for o in doc["orders"]] == [o.ticker for o in result.orders]


def test_review_json_refuses_nan():
    with pytest.raises(ValueError, match="Out of range float"):
        api.review_json(dataclasses.replace(a_review(), warnings=(float("nan"),)))


def test_record_review_appends_once(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    result = a_review()
    api.record_review("live", "2026-12-22", "run-1", result, home=home)
    api.record_review("live", "2026-12-22", "run-1", result, home=home)  # the same review again adds nothing
    assert stored(home) == [("live", "2026-12-22", "run-1", api.review_json(result))]
    other = api.review(account(), [], facts())
    with pytest.raises(Refused, match="already recorded with other content"):
        api.record_review("live", "2026-12-22", "run-1", other, home=home)
    monkeypatch.setenv("RISK_HOME", str(home))
    api.record_review("paper-simple", "2026-12-22", "run-1", other)  # home defaults to RISK_HOME
    assert [r[0] for r in stored(home)] == ["live", "paper-simple"]
    with RiskStore.open(home) as store:
        assert store.verify() == []
