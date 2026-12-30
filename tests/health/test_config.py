"""health/config.json: the shipped file reads; every bad value is refused as `<file>: <key.path>: <problem>`."""

import json

import pytest

from health import config
from health.errors import Refused

GOOD = {"layers": [{"name": "news", "module": "news", "project": "news", "timeoutSeconds": 60, "dryRunTimeoutSeconds": 600}],
        "disk": {"degradedBelowGb": 20, "failedBelowGb": 5}}


def test_the_shipped_config_names_every_layer_with_the_agreed_limits():
    cfg = config.load()
    assert [s.name for s in cfg.layers] == ["marketdata", "news", "portfolio", "risk", "strategy_sdk", "evaluator", "engine", "backtest", "hpo"]
    assert {(s.timeout_s, s.dry_run_timeout_s) for s in cfg.layers} == {(60.0, 600.0)}
    assert (cfg.disk.degraded_gb, cfg.disk.failed_gb) == (20.0, 5.0)
    assert next(s for s in cfg.layers if s.name == "engine").module == "app"


def layer(**change) -> dict:
    return {"layers": [{**GOOD["layers"][0], **change}], "disk": GOOD["disk"]}


@pytest.mark.parametrize(("doc", "message"), [
    ({**GOOD, "mail": {}}, "mail: unknown key"),
    ({"layers": GOOD["layers"]}, "missing disk"),
    ({**GOOD, "layers": []}, "layers: a non-empty list expected"),
    (layer(extra=1), "layers[0].extra: unknown key"),
    (layer(module="News"), "layers[0].module: 'News' is not a package name"),
    (layer(module="news\n"), "layers[0].module: 'news\\n' is not a package name"),
    (layer(timeoutSeconds="60"), "layers[0].timeoutSeconds: '60' is not a number"),
    (layer(timeoutSeconds=float("inf")), "layers[0].timeoutSeconds: inf is not a number"),
    (layer(timeoutSeconds=0), "layers[0]: time limits must be above 0"),
    ({**GOOD, "layers": GOOD["layers"] * 2}, "layers: name 'news' repeats"),
    ({**GOOD, "disk": {"degradedBelowGb": 5, "failedBelowGb": 20}}, "disk.failedBelowGb: 20 is above degradedBelowGb 5"),
    ({**GOOD, "disk": {"degradedBelowGb": -1, "failedBelowGb": 0}}, "disk.degradedBelowGb: -1"),
    ({**GOOD, "disk": []}, "disk: an object expected"),
])
def test_a_bad_value_is_refused_by_file_and_key(tmp_path, doc, message):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(Refused) as e:
        config.load(path)
    assert str(e.value).startswith(f"{path}: ") and message in str(e.value)


def test_a_duplicate_key_or_a_missing_file_is_refused(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"layers": [], "layers": []}', encoding="utf-8")
    with pytest.raises(Refused, match="duplicate key 'layers'"):
        config.load(path)
    path.write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(Refused, match="config.json: not valid JSON .nested too deeply"):
        config.load(path)
    path.write_bytes(b"\xef\xbb\xbf" + config.DEFAULT.read_bytes())  # Notepad's byte order mark
    assert config.load(path) == config.load(config.DEFAULT)
    with pytest.raises(Refused, match="cannot be read"):
        config.load(tmp_path / "none.json")
