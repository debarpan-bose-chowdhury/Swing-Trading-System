import pytest

from strategy_sdk import INTERFACE_VERSION, SECTIONS, Param, SettingsInvalid, Strategy, StrategyInvalid
from strategy_sdk.core.strategy import check_class, missing_sections
from tests.strategy_sdk.helpers import Minimal


def test_ten_sections():
    assert SECTIONS == ("name", "version", "params", "warmup_days", "schedule", "universe", "score", "rank", "exits", "weights")


def test_complete_strategy_builds_with_settings():
    s = Minimal({"top_n": 3})
    assert (s.p.top_n, s.p.lookback_days, missing_sections(Minimal)) == (3, 20, [])


def test_bad_settings_name_the_strategy():
    with pytest.raises(SettingsInvalid, match=r"minimal: top_n: 9 is outside 1..5"):
        Minimal({"top_n": 9})


def test_missing_sections_all_named():
    class Half(Strategy):
        name = "half"

        def schedule(self, ctx):
            return None

    assert missing_sections(Half) == ["version", "params", "warmup_days", "universe", "score", "rank", "exits", "weights"]
    with pytest.raises(StrategyInvalid) as e:
        check_class(Half)
    for s in ("version", "params", "warmup_days", "universe", "score", "rank", "exits", "weights"):
        assert f"missing section {s}" in str(e.value)
    with pytest.raises(StrategyInvalid):
        Half()


def _variant(**attrs):
    return type("Variant", (Minimal,), attrs)


@pytest.mark.parametrize("attrs, text", [
    ({"name": "Bad Name"}, "name 'Bad Name' must be lower case"),
    ({"name": 7}, "name 7 must be lower case"),
    ({"version": "1.0"}, "version '1.0' must be x.y.z"),
    ({"version": "01.0.0"}, "must be x.y.z"),
    ({"params": [("top_n", 1)]}, "params must be a mapping"),
    ({"params": {"TopN": Param.int(1, 2, default=1)}}, "setting name 'TopN'"),
    ({"params": {"top_n": 3}}, "setting 'top_n' must be a Param"),
    ({"warmup_days": 0}, "warmup_days must be a whole number"),
    ({"warmup_days": True}, "warmup_days must be a whole number"),
    ({"warmup_days": 999999}, "warmup_days must be a whole number"),
    ({"interface_version": INTERFACE_VERSION + 1}, "is not this SDK's"),
])
def test_contract_problems_named(attrs, text):
    with pytest.raises(StrategyInvalid, match=text):
        check_class(_variant(**attrs))


def test_not_a_strategy():
    with pytest.raises(StrategyInvalid, match="not a Strategy subclass"):
        check_class(dict)


def test_several_problems_reported_together():
    with pytest.raises(StrategyInvalid, match=r"version .*; warmup_days"):
        check_class(_variant(version="x", warmup_days=-1))
