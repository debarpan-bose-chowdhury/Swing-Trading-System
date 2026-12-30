"""evaluator/config.json and its overlay: the shipped values (unchanged from where they lived before 28 Dec 2026), an overlay that
replaces blocks, and each kind of bad value refused by its block and key."""

import json

import pytest

from evaluator import api, config

SHIPPED = json.loads(config.PACKAGED.read_text(encoding="utf-8"))


def overlay(tmp_path, doc) -> dict:
    p = tmp_path / "evaluator.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return {"EVALUATOR_CONFIG": str(p)}


def test_the_shipped_values_are_the_ones_moved_in():
    cfg = api.settings({})
    assert cfg["evaluator"] == {"benchmark": "NIFTY 50", "riskFreeRatePct": 0.055, "tradingDaysPerYear": 252, "minObs": 60, "bearRegime": "BEAR"}
    assert [r["from"] for r in cfg["tax"]["schedule"]] == ["2007-04-01", "2008-04-01", "2018-04-01", "2024-07-23"]
    assert cfg["tax"]["schedule"][-1] == {"from": "2024-07-23", "stcgPct": 0.20, "ltcgPct": 0.125, "ltcgExemptionInr": 125000, "cessPct": 0.04}
    assert cfg["tax"]["confirmed"] is True
    assert cfg["pass"] == {"windowYears": 3, "stepYears": 1, "windowPassShare": 0.6}
    gate = api.overfitting(cfg)
    assert (gate.pbo_max, gate.dsr_min, gate.retention_min, gate.plateau_min) == (0.2, 0.95, 0.6, 0.8)


def test_an_overlay_replaces_whole_blocks(tmp_path):
    cfg = api.settings(overlay(tmp_path, {"pass": {"windowYears": 2, "stepYears": 1, "windowPassShare": 0.5}, "_comment": "mine"}))
    assert cfg["pass"]["windowYears"] == 2 and cfg["tax"] == SHIPPED["tax"]


def test_an_unknown_block_is_refused_by_its_name(tmp_path):
    with pytest.raises(ValueError, match="unknown config key 'paas'"):
        api.settings(overlay(tmp_path, {"paas": {}}))


@pytest.mark.parametrize("change, message", [
    ({"evaluator": {**SHIPPED["evaluator"], "riskFreeRatePct": 5.5}}, "annual fraction"),
    ({"evaluator": {**SHIPPED["evaluator"], "tradingDaysPerYear": 0}}, "tradingDaysPerYear"),
    ({"evaluator": {**SHIPPED["evaluator"], "benchmark": ""}}, "must be names"),
    ({"evaluator": {**SHIPPED["evaluator"], "bearRegime": " "}}, "must be names"),
    ({"evaluator": {**SHIPPED["evaluator"], "tradingDaysPerYear": 367}}, "at most 366"),
    ({"evaluator": {**SHIPPED["evaluator"], "riskFreeRatePct": float("nan")}}, "annual fraction"),
    ({"tax": {"schedule": [{**SHIPPED["tax"]["schedule"][0], "exemptionInr": float("inf")}], "confirmed": True}}, "numbers of 0 or more"),
    ({"tax": {"schedule": [{**SHIPPED["tax"]["schedule"][0], "from": "2007-W13-7"}], "confirmed": True}}, "from"),
    ({"evaluator": {**SHIPPED["evaluator"], "statsDay": "Fri"}}, "unknown key"),
    ({"evaluator": {"benchmark": "NIFTY 50"}}, "evaluator needs"),
    ({"tax": {"schedule": [], "confirmed": True}}, "tax needs"),
    ({"tax": {**SHIPPED["tax"], "confirmed": "yes"}}, "tax needs"),
    ({"tax": {**SHIPPED["tax"], "confimred": False}}, "tax: unknown key.s. confimred"),
    ([1, 2], "a JSON object expected"),
    ({"tax": {"schedule": list(reversed(SHIPPED["tax"]["schedule"])), "confirmed": True}}, "ascending"),
    ({"tax": {"schedule": [{**SHIPPED["tax"]["schedule"][0], "stcgPct": -1}], "confirmed": True}}, "numbers of 0 or more"),
    ({"tax": {"schedule": [{**SHIPPED["tax"]["schedule"][0], "stcgPct": 20}], "confirmed": True}}, "fractions below 1"),
    ({"tax": {"schedule": [{**SHIPPED["tax"]["schedule"][0], "surcharge": 0.1}], "confirmed": True}}, "nothing else"),
    ({"pass": {**SHIPPED["pass"], "windowPassShare": 0}}, "windowPassShare"),
    ({"pass": {**SHIPPED["pass"], "stepYears": 1.5}}, "whole numbers"),
    ({"overfitting": {**SHIPPED["overfitting"], "pboMax": 2}}, "from 0 to 1"),
])
def test_each_bad_value_is_named(tmp_path, change, message):
    with pytest.raises(ValueError, match=message):
        api.settings(overlay(tmp_path, change))


def test_a_key_named_twice_or_bad_json_is_refused(tmp_path):
    p = tmp_path / "e.json"
    p.write_text('{"pass": {}, "pass": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="named twice"):
        api.settings({"EVALUATOR_CONFIG": str(p)})
    for raw, said in ((b"{", "not valid JSON"), (b"[" * 100_000, "nested too deeply"), (b'{"_comment": "\x96"}', "not UTF-8 text")):
        p.write_bytes(raw)
        with pytest.raises(ValueError, match=f"e.json: .*{said}"):
            api.settings({"EVALUATOR_CONFIG": str(p)})
    p.write_bytes(b"\xef\xbb\xbf{}")  # Notepad's byte order mark
    api.settings({"EVALUATOR_CONFIG": str(p)})
