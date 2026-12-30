"""The portfolio's config: packaged defaults, an overlay with unknown keys refused, and the home."""

import json
import os
from pathlib import Path

import pytest

from portfolio import config


def overlay(tmp_path: Path, body: dict) -> Path:
    path = tmp_path / "over.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_packaged_config_loads_with_absolute_files():
    cfg = config.load_config(env={})
    assert all(Path(cfg[k]).is_absolute() for k in config.FILES)
    assert cfg["observedQtyFields"] == ["quantity"] and cfg["broker"]["timeoutSeconds"] == 15


def test_unknown_config_key_refused(tmp_path):
    path = overlay(tmp_path, {"broker": {"timeoutSecond": 5}})
    with pytest.raises(ValueError, match=r"over.json: unknown config key 'broker.timeoutSecond'"):
        config.load_config(path, env={})


def test_bad_values_refused(tmp_path):
    with pytest.raises(ValueError, match="snapshotRetentionDays"):
        config.load_config(overlay(tmp_path, {"snapshotRetentionDays": 0}), env={})
    with pytest.raises(ValueError, match="observedQtyFields"):
        config.load_config(overlay(tmp_path, {"observedQtyFields": []}), env={})


def test_overlay_from_the_environment_and_home(tmp_path):
    path = overlay(tmp_path, {"ignoreSymbols": ["LIQUIDBEES"], "home": str(tmp_path / "cfg-home")})
    cfg = config.load_config(env={"PORTFOLIO_CONFIG": str(path)})
    assert (cfg["ignoreSymbols"], cfg["home"]) == (["LIQUIDBEES"], str(tmp_path / "cfg-home"))
    assert config.load_config(env={"PORTFOLIO_CONFIG": str(path), "PORTFOLIO_HOME": str(tmp_path / "env-home")})["home"] == str(tmp_path / "env-home")


def test_broker_values_keep_their_type(tmp_path):
    with pytest.raises(ValueError, match=r"broker.timeoutSeconds must be like 15"):
        config.load_config(overlay(tmp_path, {"broker": {"timeoutSeconds": "15"}}), env={})
    with pytest.raises(ValueError, match=r"broker.backoffSeconds"):
        config.load_config(overlay(tmp_path, {"broker": {"backoffSeconds": 2}}), env={})
    with pytest.raises(ValueError, match="broker must be a dict"):
        config.load_config(overlay(tmp_path, {"broker": "AngelOne"}), env={})
    with pytest.raises(ValueError, match="ignoreSymbols must list symbols"):
        config.load_config(overlay(tmp_path, {"ignoreSymbols": [1]}), env={})


def test_a_relative_home_resolves_against_the_repository():
    assert config.home({"home": "data/pf"}, env={}) == config.REPO / "data" / "pf"


def test_a_named_file_outside_the_repo_the_home_and_the_overlay_folder_is_refused(tmp_path):
    over = tmp_path / "conf" / "over.json"
    over.parent.mkdir()
    over.write_text(json.dumps({"seedFile": str(tmp_path / "elsewhere" / "seed.csv")}), encoding="utf-8")
    with pytest.raises(ValueError, match="seedFile .* must be inside the repository, the record's home or the overlay file's folder"):
        config.load_config(over, env={"PORTFOLIO_HOME": str(tmp_path / "home")})
    over.write_text(json.dumps({"seedFile": str(over.parent / "seed.csv")}), encoding="utf-8")
    assert config.load_config(over, env={"PORTFOLIO_HOME": str(tmp_path / "home")})["seedFile"].endswith("seed.csv")


def test_the_seed_and_cash_flow_files_are_in_the_home_by_default(tmp_path):
    """Your money data stays out of the repository: the packaged config leaves both files null, which means the home's."""
    home = tmp_path / "home"
    cfg = config.load_config(env={"PORTFOLIO_HOME": str(home)})
    assert (cfg["seedFile"], cfg["cashFlowsFile"]) == (os.path.realpath(home / "seed_positions.csv"), os.path.realpath(home / "cash_flows.csv"))
    assert cfg["costsFile"] == os.path.realpath(config.REPO / "portfolio/config/costs.json")
    assert cfg["mail"]["recipients"] == []



@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"costsFile": ""}, "config costsFile must be a file path"),
        ({"costsFile": None}, "config costsFile must be a file path"),
        ({"seedFile": ""}, r"config seedFile must be a file path or null \(its file in the home\)"),
        ({"mail": {"smtpPort": 0}}, "config mail must hold smtpHost, smtpPort, sender, recipients"),
        ({"mail": {"recipients": "me@example.com"}}, "config mail must hold"),
        ({"mailFile": "app/config/live.json"}, "unknown config key 'mailFile'"),
        ({"syncAfter": "25:00"}, "config syncAfter must be HH:MM IST, got '25:00'"),
        ({"home": 7}, "config home must be null or a folder, got 7"),
        ({"broker": {"minCallGapSeconds": True}}, r"broker.minCallGapSeconds must be like 1.0"),
        ({"segmentCosts": {"FUT": {"txnPct": {"NFO": 1.5}}}}, r"segmentCosts.FUT.txnPct must give each exchange a fraction"),
        ({"segmentCosts": {"FUT": {"sttSellPct": 0.05}}}, r"segmentCosts.FUT.sttSellPct must be a fraction from 0 to 0.01"),
        ({"segmentCosts": {"asOf": "22-12-2026"}}, "segmentCosts.asOf must be a date"),
        ({"syncAfter": "00:00"}, "syncAfter must not be before the market's close, 15:30"),
        ({"ignoreSymbols": ["goldbees"]}, "ignoreSymbols must list symbols in capitals"),
        ({"observedQtyFields": ["quantity", "quantity"]}, "observedQtyFields must name .* each once"),
        ({"observedQtyFields": [""]}, "observedQtyFields must name"),
        ({"mail": {"recipients": [5]}}, "mail.recipients must be a list of addresses"),
        ({"broker": {"timeoutSeconds": float("inf")}}, "broker.timeoutSeconds must be like 15"),
        ({"broker": {"minCallGapSeconds": float("nan")}}, "broker.minCallGapSeconds must be like 1.0"),
        ({"broker": {"backoffSeconds": []}}, "broker.backoffSeconds must be like"),
        ({"broker": {"maxRetries": 2.5}}, "broker.maxRetries must be a whole number from 1 to 10"),
        ({"broker": {"loginAttempts": 100}}, "broker.loginAttempts must be a whole number from 1 to 5"),
        ([], "over.json: must hold an object of settings, got a list"),
    ],
)
def test_each_config_rule_names_the_key_it_refuses(tmp_path, body, message):
    with pytest.raises(ValueError, match=message):
        config.load_config(overlay(tmp_path, body), env={})


def test_notes_in_an_overlay_are_kept_out_of_the_check(tmp_path):
    cfg = config.load_config(overlay(tmp_path, {"_comment": "mine", "broker": {"_comment": "also mine"}}), env={})
    assert cfg["broker"]["timeoutSeconds"] == 15


def test_segment_costs_are_checked_whole():
    for segments, message in (([], "segmentCosts must be a mapping of segments"),
                              ({"FUT": {"txnPct": {"NFO": 0.001}, "brokerage": "flat", "extra": 1}}, r"segmentCosts.FUT: unknown key\(s\) extra"),
                              ({"FUT": {"txnPct": {}, "brokerage": "flat"}}, "segmentCosts.FUT needs txnPct"),
                              ({"FUT": {"txnPct": {"NFO": 0.001}, "brokerage": "per-lot"}}, "segmentCosts.FUT.brokerage must be equity or flat"),
                              ({"FUT": {"txnPct": {"NFO": 0.001}, "brokerage": "flat", "sttSellPct": 2}}, r"segmentCosts.FUT.sttSellPct must be a fraction")):
        with pytest.raises(ValueError, match=message):
            config._check_segments(segments)
    config._check_segments({"_comment": "a note", "asOf": "2026-12-22", "DELIVERY": {"txnPct": {"BSE": 0.0}}})
