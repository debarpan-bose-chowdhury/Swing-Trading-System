"""The portfolio's config: packaged defaults, an overlay with unknown keys refused, and the home."""

import json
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
