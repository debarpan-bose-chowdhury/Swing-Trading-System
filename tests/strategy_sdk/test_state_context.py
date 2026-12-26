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

    @pytest.mark.parametrize("text, msg", [("[1]", "must be a JSON object"), ("{", "not JSON"), ("[" * 100_000 + "]" * 100_000, "nested too deeply")])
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


def test_bars_are_one_stocks_own_rows_up_to_the_day():
    import strategy_sdk.core.context as c
    fields = {f: panel() for f in c.BARS}
    fields["close"].loc[DAYS[2], "AAA"] = float("nan")
    for f in fields.values():
        f.loc[DAYS[2], "AAA"] = float("nan")
    ctx = context(day=DAYS[4], market=Market(fields))
    b = ctx.bars("AAA")
    assert list(b.columns) == list(c.BARS) and DAYS[2] not in b.index and b.index[-1] == DAYS[4]
    assert len(ctx.bars("AAA", days=2)) == 2 and ctx.bars("AAA", since=DAYS[3]).index[0] == DAYS[3]
    with pytest.raises(ValueError, match="give days or since"):
        ctx.bars("AAA", days=1, since=DAYS[0])
    with pytest.raises(ValueError, match="whole number"):
        ctx.bars("AAA", days=0)
    with pytest.raises(LookaheadRefused):
        context(day=DAYS[4], market=Market(fields, leak=True)).bars("AAA")
    del fields["volume"]
    with pytest.raises(ValueError, match="gave no volume"):
        context(day=DAYS[4], market=Market(fields)).bars("AAA")


def test_charge_asks_the_callers_estimate():
    assert context().charge("BUY", 1000) == 0.0
    ctx = context(charges=lambda side, v: v * (0.002 if side == "SELL" else 0.001))
    assert ctx.charge("SELL", 1000) == 2.0 and ctx.charge("BUY", 1000) == 1.0
    with pytest.raises(ValueError, match="BUY or SELL"):
        ctx.charge("HOLD", 1)


def test_report_keeps_plain_json_and_hands_out_copies():
    ctx = context()
    ctx.report("regime", {"active": "BULL", "weeks": [1, 2]})
    got = ctx.facts
    got["regime"]["active"] = "BEAR"
    assert ctx.facts["regime"] == {"active": "BULL", "weeks": [1, 2]}
    for bad in (float("nan"), {1, 2}, object()):
        with pytest.raises(ValueError, match="plain JSON"):
            ctx.report("x", bad)


def test_bars_of_an_unknown_stock_are_empty():
    class Empty(Market):
        def bars(self, ticker, start, end):
            return pd.DataFrame()

    assert context(market=Empty()).bars("ZZZ").empty


def test_an_unsorted_index_is_still_cut():
    class Unsorted(Market):
        def panel(self, field_name, tickers, start, end):
            return pd.DataFrame({"AAA": [1.0, 2.0]}, index=["2026-02-03", "2026-01-30"])  # out of order, the first after the day

    with pytest.raises(LookaheadRefused, match="2026-02-03"):
        context(day="2026-02-02", market=Unsorted()).prices("close")
