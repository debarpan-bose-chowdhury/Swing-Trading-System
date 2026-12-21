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
    assert cfg["observedQtyFields"] == ["quantity"] and cfg["broker"]["name"] == "AngelOne"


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
