"""The study file: defaults, the values it carries and each refusal, naming the field."""

import json

import pytest

from hpo.core.objectives import DEFAULT_CAPS, GOALS, score
from hpo.core.study import MAX_PARAMS, MAX_TRIES, MAX_WORKERS, SAMPLERS, StudyError, StudySpec, load_study

BASE = {"name": "live_rules_core_v1", "strategy": "live_rules", "params": {"selector.minAdvCr": {"low": 5, "high": 15}}, "tries": 120}


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # study files must sit inside the working directory


def test_study_outside_the_working_directory_is_refused(tmp_path, monkeypatch):
    outside = _write(tmp_path, BASE)
    (tmp_path / "inner").mkdir()
    monkeypatch.chdir(tmp_path / "inner")
    with pytest.raises(StudyError, match="inside the working directory"):
        load_study(outside)
    with pytest.raises(StudyError, match="inside the working directory"):
        load_study("../study.json")


def _write(tmp_path, data, name="study.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_constants():
    assert (MAX_PARAMS, MAX_TRIES, MAX_WORKERS, SAMPLERS) == (8, 200, 32, ("tpe", "random", "grid", "cmaes"))


def test_study_defaults(tmp_path):
    spec = load_study(_write(tmp_path, BASE))
    assert isinstance(spec, StudySpec)
    assert (spec.goal, spec.sampler, spec.caps, spec.seed, spec.workers) == ("windows.medianExcess", "tpe", DEFAULT_CAPS, 0, 1)
    assert spec.overlays == ()
    assert (spec.name, spec.strategy, spec.tries) == ("live_rules_core_v1", "live_rules", 120)
    assert spec.params == {"selector.minAdvCr": {"low": 5, "high": 15}}
    assert spec.engine is None  # not named: the CLI picks its default engine


def test_study_full(tmp_path):
    data = {
        **BASE,
        "overlays": ["backtest/config/compare/pit_0.json"],
        "params": {"selector.minAdvCr": {"low": 5, "high": 15}, "selector.lookback.BULL": {}},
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
        ({"workers": 33}, "workers"),
        ({"seed": -1}, "seed"),
        ({"name": "Live-Rules"}, "name"),
        ({"name": ""}, "name"),
        ({"strategy": ""}, "strategy"),
        ({"strategy": 3}, "strategy"),
        ({"strategy": "  "}, "strategy"),
        ({"seed": 2**32}, "seed"),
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


def test_a_byte_order_mark_is_read_and_deep_nesting_is_refused(tmp_path):
    (tmp_path / "bom.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(BASE).encode())  # as Notepad saves it
    assert load_study("bom.json").name == BASE["name"]
    (tmp_path / "deep.json").write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(StudyError, match="deep.json: can't read the study file .nested too deeply"):
        load_study("deep.json")


@pytest.mark.parametrize("missing", ["name", "strategy", "params", "tries"])
def test_study_refuses_missing_required(tmp_path, missing):
    data = {k: v for k, v in BASE.items() if k != missing}
    with pytest.raises(StudyError, match=missing):
        load_study(_write(tmp_path, data))


def test_study_refuses_bad_json_and_non_object(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(StudyError, match=r"bad\.json: can't read the study file \(Expecting property name"):
        load_study(bad)
    with pytest.raises(StudyError, match=r"must hold a JSON object \(got list\)$"):
        load_study(_write(tmp_path, [1, 2]))


def test_study_caps_merge_bound_by_bound_over_the_default_caps(tmp_path):
    stuck = {"windows.medianExcess": 0.02, "exposure.investedShare": 0.5, "exposure.longestCashSessions": 300}
    plain = load_study(_write(tmp_path, BASE))
    assert score(GOALS[plain.goal], stuck, plain.caps)[1] is False
    tight = load_study(_write(tmp_path, {**BASE, "caps": {"exposure.investedShare": {"min": 0.3, "max": 0.9},
                                                          "exposure.longestCashSessions": {"max": 126, "min": 0}}}))
    assert tight.caps == {"exposure.investedShare": {"min": 0.3, "max": 0.9}, "exposure.longestCashSessions": {"min": 0, "max": 126}}
    kept = load_study(_write(tmp_path, {**BASE, "caps": {"exposure.investedShare": {"max": 0.95}}}))
    assert kept.caps["exposure.investedShare"] == {"min": 0.2, "max": 0.95}  # naming max keeps the default min
    same = load_study(_write(tmp_path, {**BASE, "caps": {"exposure.longestCashSessions": {"max": 252}}}))
    assert same.caps == DEFAULT_CAPS
    assert DEFAULT_CAPS == {"exposure.investedShare": {"min": 0.2}, "exposure.longestCashSessions": {"max": 252}}


@pytest.mark.parametrize(("cap", "named"), [
    ({"exposure.longestCashSessions": {"max": 400}}, "caps.exposure.longestCashSessions: max 400 loosens the default max 252"),
    ({"exposure.investedShare": {"min": 0.1}}, "caps.exposure.investedShare: min 0.1 loosens the default min 0.2"),
    ({"exposure.investedShare": {"min": 0.0, "max": 0.9}}, "caps.exposure.investedShare: min 0.0 loosens the default min 0.2"),
    ({"exposure.longestCashSessions": {"min": 300}}, "caps.exposure.longestCashSessions: min 300 is above max 252"),
])
def test_a_study_cap_cannot_loosen_a_default(tmp_path, cap, named):
    with pytest.raises(StudyError) as raised:
        load_study(_write(tmp_path, {**BASE, "caps": cap}))
    assert named in str(raised.value)


def test_other_metrics_caps_are_free(tmp_path):
    spec = load_study(_write(tmp_path, {**BASE, "caps": {"postTax.maxDrawdown": {"min": -0.9}}}))
    assert spec.caps == DEFAULT_CAPS | {"postTax.maxDrawdown": {"min": -0.9}}


@pytest.mark.parametrize("text", [
    '{"name": "a", "strategy": "live_rules", "params": {"x": {}}, "tries": 3, "tries": 200}',
    '{"name": "a", "strategy": "live_rules", "params": {"x": {"low": 1, "low": 2}}, "tries": 3}',
])
def test_study_refuses_a_name_given_twice(tmp_path, text):
    path = tmp_path / "twice.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(StudyError, match="twice.json: the name '(tries|low)' appears twice in one object"):
        load_study(path)
