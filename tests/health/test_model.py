"""The health contract: a valid report reads back as sent; each rule it can break is refused by name."""

import json

import pytest

from health.core.model import Check, LayerReport, Malformed, Status, parse, worst
from tests.health.fakes import check, report


def read(doc: object, layer: str = "marketdata", mode: str = "beast", dry_run: bool = False) -> LayerReport:
    return parse(json.dumps(doc), layer, mode, dry_run)


def test_a_valid_report_reads_back_as_sent():
    doc = report(checks=[check("store", "ready", "ok", "fine", {"days": 3, "ratio": 0.5, "note": "x", "on": True, "none": None}),
                         check("last update", "fresh", "degraded", "one day late")], paths=["/data/md"])
    got = read(doc)
    assert got.layer == "marketdata" and got.paths == ("/data/md",) and got.status is Status.DEGRADED
    assert got.to_dict() == doc


def test_worst_orders_failed_above_unknown_above_degraded_above_ok():
    assert worst([Status.OK, Status.DEGRADED]) is Status.DEGRADED
    assert worst([Status.DEGRADED, Status.UNKNOWN]) is Status.UNKNOWN
    assert worst([Status.UNKNOWN, Status.FAILED, Status.OK]) is Status.FAILED
    assert worst([]) is Status.OK


@pytest.mark.parametrize(("doc", "rule"), [
    ("[]", "not a JSON object"),
    ("{", "not JSON"),
    ({**report(), "extra": 1}, "unknown key extra"),
    ({k: v for k, v in report().items() if k != "paths"}, "missing paths"),
    (report(schema="health/2"), "schema"),
    (report(layer="risk"), "layer: 'risk', expected 'marketdata'"),
    (report(mode="ci"), "mode: 'ci', expected 'beast'"),
    (report(checks=[]), "non-empty list"),
    (report(checks=[check(), check()]), "name repeats ('store')"),
    (report(checks=[{**check(), "why": 1}]), "checks[0]: unknown key why"),
    (report(checks=[check(name=" ")]), "checks[0].name"),
    (report(checks=[check(tier="machine")]), "checks[0].tier"),
    (report(checks=[check(status="warn")]), "checks[0].status"),
    (report(checks=[check(detail="two\nlines")]), "checks[0].detail"),
    (report(checks=[check(detail="x" * 301)]), "checks[0].detail"),
    (report(checks=[check(data={"a": [1]})]), "checks[0].data"),
    (report(checks=[check(tier="works")]), "works check 'store' without a dry run"),
    (report(checks=[check(name=f"c{i}") for i in range(101)]), "at most 100"),
    (report(paths=[""]), "paths"),
    (report(paths="C:/x"), "paths"),
    (report(checks=["x"]), "checks[0]: not a JSON object"),
    (report(checks=[check(detail="x" * 300)]) | {"pad": "y" * 1_000_000}, "over 1,000,000 characters"),
])
def test_a_broken_rule_is_named(doc, rule):
    with pytest.raises(Malformed, match=None) as e:
        parse(doc if isinstance(doc, str) else json.dumps(doc), "marketdata", "beast", False)
    assert rule in str(e.value)


def test_ci_mode_has_no_paths_and_no_fresh_or_intact_checks():
    with pytest.raises(Malformed, match="none in ci mode"):
        read(report(mode="ci", paths=["/x"]), mode="ci")
    for tier in ("fresh", "intact"):
        with pytest.raises(Malformed, match="need the real machine"):
            read(report(mode="ci", checks=[check(tier=tier)]), mode="ci")
    assert read(report(mode="ci"), mode="ci").mode == "ci"


def test_a_dry_run_needs_a_works_check():
    with pytest.raises(Malformed, match="no works check came back"):
        read(report(), dry_run=True)
    got = read(report(checks=[check(), check("sample run", "works")]), dry_run=True)
    assert [c.tier for c in got.checks] == ["ready", "works"]


def test_check_and_report_write_the_contract():
    c = Check("store", "ready", Status.FAILED, "missing", {"n": 1})
    assert c.to_dict() == check("store", "ready", "failed", "missing", {"n": 1})
    assert LayerReport("news", "ci", (c,)).to_dict()["schema"] == "health/1"


@pytest.mark.parametrize(("text", "why"), [
    ('{"a": 1, "a": 2}', "a: given twice"), ('{"a": NaN}', "NaN is no number"), ("[" * 200_000, "nested too deeply"),
])
def test_json_that_is_not_plain_is_malformed(text, why):
    with pytest.raises(Malformed, match=why):
        parse(text, "risk", "ci", False)


def test_a_status_that_is_a_list_is_malformed():
    check = {"name": "x", "tier": "ready", "status": ["ok"], "detail": "", "data": {}}
    doc = {"schema": "health/1", "layer": "risk", "mode": "ci", "checks": [check], "paths": []}
    with pytest.raises(Malformed, match="status"):
        parse(json.dumps(doc), "risk", "ci", False)
