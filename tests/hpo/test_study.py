"""The study file: defaults, the values it carries and each refusal, naming the field."""

import json

import pytest

from hpo.core.objectives import DEFAULT_CAPS, GOALS, score
from hpo.core.study import MAX_PARAMS, MAX_TRIES, SAMPLERS, StudyError, StudySpec, load_study

BASE = {"name": "live_rules_sizing_v1", "strategy": "live_rules", "params": {"sizing.minNewOrderInr": {"low": 2000, "high": 6000}}, "tries": 120}


def _write(tmp_path, data, name="study.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_constants():
    assert (MAX_PARAMS, MAX_TRIES, SAMPLERS) == (8, 200, ("tpe", "random", "grid", "cmaes"))


def test_study_defaults(tmp_path):
    spec = load_study(_write(tmp_path, BASE))
    assert isinstance(spec, StudySpec)
    assert (spec.goal, spec.sampler, spec.caps, spec.seed, spec.workers) == ("windows.medianExcess", "tpe", DEFAULT_CAPS, 0, 1)
    assert spec.overlays == ()
    assert (spec.name, spec.strategy, spec.tries) == ("live_rules_sizing_v1", "live_rules", 120)
    assert spec.params == {"sizing.minNewOrderInr": {"low": 2000, "high": 6000}}
    assert spec.engine is None  # not named: the CLI picks its default engine


def test_study_full(tmp_path):
    data = {
        **BASE,
        "overlays": ["backtest/config/compare/pit_0.json"],
        "params": {"sizing.minNewOrderInr": {"low": 2000, "high": 6000}, "selector.lookback.BULL": {}},
        "goal": "postTax.ulcerIndex",
        "caps": {"postTax.maxDrawdown": {"min": -0.35}, "postTax.cagr": {"min": 0.0, "max": 1.0}},
        "sampler": "cmaes",
        "tries": 200,
        "seed": 7,
        "workers": 8,
        "engine": "my_engine_2",
    }
    spec = load_study(str(_write(tmp_path, data)))
    assert spec.overlays == ("backtest/config/compare/pit_0.json",)
    assert spec.params == data["params"]
    assert (spec.goal, spec.sampler, spec.tries, spec.seed, spec.workers) == ("postTax.ulcerIndex", "cmaes", 200, 7, 8)
    assert spec.engine == "my_engine_2"
    assert spec.caps == DEFAULT_CAPS | data["caps"]
    with pytest.raises(AttributeError):
        spec.tries = 1


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"colour": "red"}, "colour"),
        ({"params": {f"p{i}": {} for i in range(9)}}, "params"),
        ({"params": {}}, "params"),
        ({"params": {"a": {"step": 2}}}, "params.a"),
        ({"params": {"a": 5}}, "params.a"),
        ({"tries": 201}, "tries"),
        ({"tries": 0}, "tries"),
        ({"tries": 1.5}, "tries"),
        ({"tries": True}, "tries"),
        ({"goal": "postTax.alpha"}, "goal"),
        ({"goal": "exposure.investedShare"}, "goal"),
        ({"sampler": "bayes"}, "sampler"),
        ({"caps": {"postTax.alpha": {"min": 0}}}, "caps"),
        ({"caps": {"postTax.cagr": {"floor": 0}}}, "caps.postTax.cagr"),
        ({"caps": {"postTax.cagr": {}}}, "caps.postTax.cagr"),
        ({"caps": {"postTax.cagr": {"min": "0"}}}, "caps.postTax.cagr"),
        ({"caps": {"postTax.cagr": {"min": 0.2, "max": 0.1}}}, "caps.postTax.cagr"),
        ({"workers": 0}, "workers"),
        ({"seed": -1}, "seed"),
        ({"name": "Live-Rules"}, "name"),
        ({"name": ""}, "name"),
        ({"strategy": ""}, "strategy"),
        ({"strategy": 3}, "strategy"),
        ({"overlays": "pit_0.json"}, "overlays"),
        ({"overlays": [""]}, "overlays"),
        ({"engine": "Swing"}, "engine"),
        ({"engine": ""}, "engine"),
        ({"engine": 3}, "engine"),
        ({"engine": None}, "engine"),
    ],
)
def test_study_refusals(tmp_path, change, field):
    with pytest.raises(StudyError, match=field.replace(".", r"\.")):
        load_study(_write(tmp_path, {**BASE, **change}))


@pytest.mark.parametrize("missing", ["name", "strategy", "params", "tries"])
def test_study_refuses_missing_required(tmp_path, missing):
    data = {k: v for k, v in BASE.items() if k != missing}
    with pytest.raises(StudyError, match=missing):
        load_study(_write(tmp_path, data))


def test_study_refuses_bad_json_and_non_object(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(StudyError, match="bad.json"):
        load_study(bad)
    with pytest.raises(StudyError, match="object"):
        load_study(_write(tmp_path, [1, 2]))


def test_study_caps_merge_over_the_default_caps(tmp_path):
    stuck = {"windows.medianExcess": 0.02, "exposure.investedShare": 0.5, "exposure.longestCashSessions": 300}
    plain = load_study(_write(tmp_path, BASE))
    assert score(GOALS[plain.goal], stuck, plain.caps)[1] is False
    loose = load_study(_write(tmp_path, {**BASE, "caps": {"exposure.longestCashSessions": {"max": 400}}}))
    assert loose.caps == {"exposure.investedShare": {"min": 0.2}, "exposure.longestCashSessions": {"max": 400}}
    assert score(GOALS[loose.goal], stuck, loose.caps) == (0.02, True)
    assert DEFAULT_CAPS == {"exposure.investedShare": {"min": 0.2}, "exposure.longestCashSessions": {"max": 252}}
