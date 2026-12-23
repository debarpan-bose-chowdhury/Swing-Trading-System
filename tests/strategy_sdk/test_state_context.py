import math

import pandas as pd
import pytest

from strategy_sdk import LookaheadRefused, StateInvalid, StrategyState
from tests.strategy_sdk.helpers import DAYS, Holding, Market, context, panel


class TestState:
    def test_plain_json_round_trip(self):
        s = StrategyState({"cooldown": [{"ticker": "AAA", "until": "2026-02-10"}], "n": 3, "x": 1.5, "ok": True, "none": None})
        s["pair"] = ("a", "b")
        back = StrategyState.from_json(s.to_json())
        assert back.snapshot() == {"cooldown": [{"ticker": "AAA", "until": "2026-02-10"}], "n": 3, "x": 1.5, "ok": True, "none": None,
                                   "pair": ["a", "b"]}
        assert s.to_json().startswith('{"cooldown"') and len(back) == 6 and "n" in back
        del back["n"]
        assert "n" not in back and "StrategyState" in repr(back)

    @pytest.mark.parametrize("value, text", [
        (math.nan, "not a JSON number"), ({1: "a"}, "key 1 must be text"), ({"a": {2}}, "set is not plain JSON"),
        (pd.Timestamp("2026-01-01"), "Timestamp is not plain JSON"), ([math.inf], r"state.k\[0\]"),
    ])
    def test_non_json_refused(self, value, text):
        with pytest.raises(StateInvalid, match=text):
            StrategyState()["k"] = value

    def test_key_must_be_text(self):
        with pytest.raises(StateInvalid, match="state key 1"):
            StrategyState()[1] = "x"

    def test_values_copied(self):
        keep = {"a": [1]}
        s = StrategyState(keep)
        keep["a"].append(2)
        assert s["a"] == [1]

    @pytest.mark.parametrize("text, msg", [("[1]", "must be a JSON object"), ("{", "not JSON")])
    def test_bad_saved_state(self, text, msg):
        with pytest.raises(StateInvalid, match=msg):
            StrategyState.from_json(text)


class TestContext:
    def test_prices_cut_at_day(self):
        ctx = context(day="2026-02-02")
        px = ctx.prices()
        assert px.index[-1] == "2026-02-02" and list(px.columns) == ["AAA", "BBB", "CCC"]
        assert list(ctx.prices(days=3).index) == ["2026-01-29", "2026-01-30", "2026-02-02"]
        assert ctx.index("NIFTY 50", days=2).index[-1] == "2026-02-02"

    def test_lookahead_refused(self):
        leaky = Market({"close": panel()}, pd.Series([1.0] * len(DAYS), index=DAYS), leak=True)
        ctx = context(day="2026-02-02", market=leaky)
        with pytest.raises(LookaheadRefused, match="panel close: a row after 2026-02-02"):
            ctx.prices()
        with pytest.raises(LookaheadRefused, match="index NIFTY 50"):
            ctx.index("NIFTY 50")

    @pytest.mark.parametrize("days", [0, -1, 1.5, True])
    def test_days_must_be_positive_whole(self, days):
        with pytest.raises(ValueError, match="whole number of sessions"):
            context().prices(days=days)

    def test_days_beyond_history_starts_at_first(self):
        ctx = context(day="2026-01-05")
        assert ctx.prices(days=50).index[0] == "2026-01-01"

    def test_warn_once_and_held(self):
        ctx = context(holdings=(Holding("AAA", 5),))
        ctx.warn("X")
        ctx.warn("X")
        assert ctx.warnings == ["X"] and ctx.held()["AAA"].qty == 5
