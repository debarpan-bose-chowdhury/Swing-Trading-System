"""Step 7: each portfolio's strategy memory in STRATEGY_HOME/_state (strategy_sdk.store) and the daily runner."""

import json

import pytest

from strategy_sdk import api
from strategy_sdk.core.errors import StateInvalid
from strategy_sdk.store import KEYS, STATE_DIR, Saved, StateStore


@pytest.fixture
def store(tmp_path):
    return StateStore(tmp_path)


LABEL = "rotation.weekly"


def save(store, day, before=None, after=None, stops_before=None, stops=None, strategy="rotation", portfolio="live", label=LABEL,
         version="1.0.0"):
    return store.save(portfolio, strategy, label, version, day, before or {}, after or {}, stops_before or {}, stops or {})


def load(store, day, portfolio="live", strategy="rotation", label=LABEL, version="1.0.0"):
    return store.load(portfolio, strategy, label, version, day)


def test_a_portfolio_with_no_file_starts_empty_and_says_so(store):
    assert load(store, "2026-12-23") == Saved(note="STATE_NEW")


def test_a_later_day_starts_from_the_memory_after_the_saved_day(store, tmp_path):
    path = save(store, "2026-12-22", {"n": 1}, {"n": 2}, {"TCS": 3700}, {"TCS": 3810.5, "INFY": 1500})
    assert path == tmp_path / STATE_DIR / "live.json"
    assert load(store, "2026-12-23") == Saved({"n": 2}, {"INFY": 1500.0, "TCS": 3810.5})


def test_a_rerun_of_the_saved_day_starts_from_the_memory_before_it(store):
    save(store, "2026-12-23", {"n": 1}, {"n": 2}, {"TCS": 3700}, {"TCS": 3810.5})
    assert load(store, "2026-12-23") == Saved({"n": 1}, {"TCS": 3700.0})


def test_an_earlier_day_than_the_saved_one_is_refused(store):
    save(store, "2026-12-23")
    with pytest.raises(StateInvalid, match="saved for 2026-12-23, after 2026-12-22"):
        load(store, "2026-12-22")


def test_another_strategys_or_another_entrys_memory_is_not_used(store):
    save(store, "2026-12-22", after={"n": 2}, stops={"TCS": 3810.5}, strategy="old", label="old.weekly")
    assert load(store, "2026-12-23") == Saved(note="STATE_RESET:old.weekly")
    save(store, "2026-12-22", after={"n": 2}, stops={"TCS": 3810.5}, label="rotation.monthly")  # the same strategy, other settings
    assert load(store, "2026-12-23") == Saved(note="STATE_RESET:rotation.monthly")


def test_a_new_version_carries_the_memory_and_says_so(store):
    save(store, "2026-12-22", after={"n": 2}, stops={"TCS": 3810.5}, version="1.0.0")
    assert load(store, "2026-12-23", version="1.1.0") == Saved({"n": 2}, {"TCS": 3810.5}, "STATE_CARRIED:1.0.0")


def test_each_portfolio_has_its_own_file(store):
    save(store, "2026-12-22", after={"n": 1}, portfolio="live")
    save(store, "2026-12-22", after={"n": 2}, portfolio="paper-rotation.monthly")
    assert load(store, "2026-12-23", portfolio="paper-rotation.monthly").state == {"n": 2}
    assert load(store, "2026-12-23").state == {"n": 1}


@pytest.mark.parametrize("name", ["", "../live", "a/b", ".hidden", "x" * 101, 3])
def test_a_portfolio_name_that_is_not_a_plain_file_name_is_refused(store, name):
    with pytest.raises(StateInvalid, match="portfolio name"):
        store.path(name)


@pytest.mark.parametrize("raw, message", [
    ("{not json", "cannot be read"),
    ("[" * 100_000 + "]" * 100_000, r"live\.json: cannot be read \(nested too deeply\)"),
    ("[]", "not a saved strategy memory"),
    (json.dumps({"schema": 2}), "not a saved strategy memory"),
    (json.dumps({**dict.fromkeys(KEYS), "schema": True}), "not a saved strategy memory"),
])
def test_a_file_that_is_not_a_saved_memory_is_refused(store, tmp_path, raw, message):
    (tmp_path / STATE_DIR).mkdir()
    (tmp_path / STATE_DIR / "live.json").write_text(raw, encoding="utf-8")
    with pytest.raises(StateInvalid, match=message):
        load(store, "2026-12-23")


@pytest.mark.parametrize("change, message", [
    ({"day": "23-12-2026"}, "day must be an ISO date"),
    ({"label": 3}, "label and version text"),
    ({"before": []}, "before must be an object"),
    ({"stops": {"TCS": -1}}, "stops: 'TCS' -> -1"),
    ({"stopsBefore": []}, "stopsBefore must be an object"),
    ({"portfolio": "shadow"}, "holds portfolio 'shadow', not 'live'"),
])
def test_a_saved_memory_with_a_bad_part_is_refused(store, change, message):
    path = save(store, "2026-12-22")
    doc = json.loads(path.read_text(encoding="utf-8")) | change
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(StateInvalid, match=message):
        load(store, "2026-12-23")


@pytest.mark.parametrize("kwargs, message", [
    ({"day": "today"}, "an ISO date"),
    ({"after": {"x": float("nan")}}, "not a JSON number"),
    ({"stops": {"TCS": 0}}, "price above 0"),
])
def test_save_refuses_what_it_could_not_read_back(store, tmp_path, kwargs, message):
    args = {"day": "2026-12-22", "after": {}, "stops": {}} | kwargs
    with pytest.raises(StateInvalid, match=message):
        store.save("live", "rotation", LABEL, "1.0.0", args["day"], {}, args["after"], {}, args["stops"])
    assert not list((tmp_path / STATE_DIR).glob("*")) if (tmp_path / STATE_DIR).exists() else True


def test_save_leaves_no_temporary_file_and_writes_plain_json(store, tmp_path):
    save(store, "2026-12-22", after={"since": {"TCS": "2026-12-01"}}, stops={"TCS": 3810.5})
    files = sorted(p.name for p in (tmp_path / STATE_DIR).iterdir())
    assert files == ["live.json"]
    doc = json.loads((tmp_path / STATE_DIR / "live.json").read_text(encoding="utf-8"))
    assert doc["after"] == {"since": {"TCS": "2026-12-01"}} and doc["version"] == "1.0.0" and doc["schema"] == 1


def test_daily_runner_carries_the_saved_memory_and_refuses_a_backtest(home_with_strategy):
    loaded = api.load("rotation", home_with_strategy)
    runner = api.daily_runner(loaded.strategy, "live", "live", Saved({"n": 3}))
    assert runner.mode == "live" and dict(runner.state) == {"n": 3} and runner.portfolio == "live"
    with pytest.raises(ValueError, match="backtest_runner"):
        api.daily_runner(loaded.strategy, "live", "backtest", Saved())


@pytest.fixture
def home_with_strategy(tmp_path):
    from tests.strategy_sdk.test_loader import write

    home = tmp_path / "strategies"
    home.mkdir()
    write(home, "rotation")
    return home


def test_a_second_portfolio_differing_only_in_capitals_and_a_day_that_is_none_are_refused(tmp_path):
    """Suite 4: Windows keeps one file for both names, so each overwrote the other's memory."""
    store = StateStore(tmp_path)
    save = lambda name="live", day="2026-12-28": store.save(name, "mom", "mom.weekly", "1.0.0", day, {}, {"n": 2}, {}, {})
    save()
    with pytest.raises(StateInvalid, match="differs only in capitals"):
        save("Live")
    with pytest.raises(StateInvalid, match="ISO date"):
        save(day="2026-02-30")
    with pytest.raises(StateInvalid, match="ISO date"):
        store.load("live", "mom", "mom.weekly", "1.0.0", "29-12-2026")
    assert store.load("live", "mom", "mom.weekly", "1.0.0", "2026-12-29").state == {"n": 2}
