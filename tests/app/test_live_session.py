"""app/adapters/session.py: what the daily run takes from a strategy's process. The answers here are made up in this process; the runs with real
ones are in test_live_run (StrategyApart, and the sessions that hang or end)."""

import copy
import json
import pickle
import unittest
from types import MappingProxyType

from app.adapters import session
from app.adapters.strategy_process import plain
from marketdata.core.calendar import Calendar
from strategy_sdk import api as sdk
from strategy_sdk.core.errors import LookaheadRefused, StrategyCheckFailed
from strategy_sdk.core.types import Check, Decision, Order, RunPlan

DAY = session.Day("live", "live", "2026-09-25", Calendar({}), (), 100.0, 100.0, None, None, sdk.Saved(), ["NAV_JUMP"])
PLAN = RunPlan(True, True, "2026-09-28", reason="weekly")
DECISION = Decision(PLAN, (Order("ABC", "MidCap", "BUY", 3, "PICK", 5, 90.5), Order("DEF", "held", "SELL", 1, "STOP", 1)), {"ABC": 90.5},
                    ({"ticker": "ABC", "score": 0.1 + 0.2},), (Check("BAD_SCORE", True, "1 finite scores"),), {"total": 0.5}, ("NO_STOP: DEF",),
                    "", {"regime": {"active": "BULL"}})


def message(**changes) -> dict:
    """The done message of DECISION as it arrives, with keys of its decision replaced."""
    got = json.loads(json.dumps({"kind": "done", "decision": DECISION, "state": {"runs": 1}}, default=plain))
    got["decision"] |= changes
    return got


class TheDecision(unittest.TestCase):
    def test_a_decision_arrives_as_the_sdk_made_it(self):
        self.assertEqual(session.decision_of(message(), DAY), (DECISION, {"runs": 1}))

    def test_a_failed_check_arrives_whole(self):
        failed = {"check": "BAD_SCORE", "detail": "x", "checks": [{"code": "BAD_SCORE", "passed": False, "detail": "x"}], "trail": [],
                  "durations": {}, "warnings": ["w"], "facts": {"a": 1}}
        with self.assertRaises(StrategyCheckFailed) as e:
            session.decision_of({"kind": "done", "failed": failed}, DAY)
        self.assertEqual((e.exception.check, e.exception.warnings, e.exception.facts), ("BAD_SCORE", ("w",), {"a": 1}))

    def test_an_answer_that_is_no_decision_is_a_failed_check(self):
        order, plan = message()["decision"]["orders"][0], message()["decision"]["plan"]
        bad = {
            "side": {"orders": [order | {"side": "SHORT"}]}, "quantity": {"orders": [order | {"qty": 1.5}]}, "minus": {"orders": [order | {"qty": -1}]},
            "true": {"orders": [order | {"qty": True}]}, "ticker": {"orders": [order | {"ticker": " "}]}, "priority": {"orders": [order | {"priority": "1"}]},
            "no stop": {"orders": [order | {"stop": None}]}, "stop 0": {"orders": [order | {"stop": 0}]}, "nan": {"orders": [order | {"stop": float("nan")}]},
            "stops": {"stops": {"ABC": -1}}, "an order is text": {"orders": ["ABC"]}, "orders": {"orders": None}, "plan": {"plan": None},
            "today": {"plan": plan | {"execute_on": "2026-09-25"}}, "sunday": {"plan": plan | {"execute_on": "2026-09-27"}},
            "close": {"plan": plan | {"execute_at": "close"}}, "no day": {"plan": plan | {"execute_on": 5}},
            "does not run": {"plan": plan | {"runs": False, "rebalance": False}}, "facts": {"facts": {"x": float("inf")}}, "trail": {"trail": [{"score": 1}]},
            "warnings": {"warnings": [1]}, "durations": {"durations": {"total": "long"}},
        }
        for name, changes in bad.items():
            with self.subTest(name), self.assertRaisesRegex(StrategyCheckFailed, "SESSION_ERROR: the session's process gave no valid decision"):
                session.decision_of(message(**changes), DAY)
        for got in ({}, {"kind": "done"}, message() | {"state": [1]}, message() | {"state": {"x": float("nan")}}, {"failed": {"check": 1}}):
            with self.subTest(got), self.assertRaisesRegex(StrategyCheckFailed, "SESSION_ERROR"):
                session.decision_of(copy.deepcopy(got), DAY)


class TheReads(unittest.TestCase):
    class Market:
        def symbols(self) -> set[str]:
            return {"ABC"}

        def bars(self, *a) -> None:
            raise LookaheadRefused("a later day")

        def universe(self, *a) -> None:
            raise OSError("the store")

    def ask(self, name: object, args: object = ()) -> dict:
        return pickle.loads(session.answer(self.Market(), {"name": name, "args": list(args) if isinstance(args, tuple) else args}))

    def test_only_the_market_data_reads_are_answered(self):
        self.assertEqual(self.ask("symbols"), {"value": {"ABC"}})
        for name, args in (("__class__", ()), ("_load", ()), (None, ()), (["symbols"], ()), ("symbols", None), ("symbols", (1,))):
            with self.subTest(name=name, args=args):
                self.assertIsInstance(self.ask(name, args)["error"], ValueError | TypeError)

    def test_what_the_port_refuses_is_raised_in_the_strategy(self):
        self.assertIsInstance(self.ask("bars", ("ABC", None, "2027-01-01"))["error"], LookaheadRefused)
        error = self.ask("universe", ("x", {}, "y"))["error"]
        self.assertEqual((type(error), str(error)), (RuntimeError, "OSError: the store"))

    def test_a_read_only_mapping_reaches_the_strategy_read_only(self):
        got = pickle.loads(session.pickled({"caps": MappingProxyType({"MidCap": 0.1})}))["caps"]
        self.assertEqual((type(got), dict(got)), (MappingProxyType, {"MidCap": 0.1}))
