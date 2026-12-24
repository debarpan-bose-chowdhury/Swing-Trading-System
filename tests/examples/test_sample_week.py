"""A week of the sample (examples/momentum_rotation, the repo's default account: live on regime_weekly, on paper with
vol_adjusted_monthly, and the shadow) through the real daily run (app.live.run) on the test store: the go-live day starts its
memory and only watches stops, the Friday rebalance buys with a stop on every buy, the fills come in through the record, the
Monday holds them under those stops, a crash through a stop sells the stock the next session, and the memory and the paper
entry carry on day by day. And a rebalance day whose index history is too short fails its check: no orders, the reason in the
digest, the day done."""

import os
from unittest import mock

import numpy as np

from app.shared.files import read_json_or_none
from tests.app.daily_helpers import DailyEnv
from tests.strategy_home import accept_sample, home_with_sample

NAMES = {"LargeCap": [f"L{i}" for i in range(6)], "MidCap": [f"M{i}" for i in range(4)], "SmallCap": [f"S{i}" for i in range(4)]}
LIVE, PAPER = "momentum_rotation.regime_weekly", "momentum_rotation.vol_adjusted_monthly"
THU, FRI, MON, TUE, WED = "2026-09-17", "2026-09-18", "2026-09-21", "2026-09-22", "2026-09-23"


class SampleWeek(DailyEnv):
    def setUp(self):
        super().setUp()
        self.n = len(self.days)
        self.index(closes=20000.0 * np.exp(0.0008 * np.arange(self.n)))  # a rising market: the regime buys
        self.closes = {}
        for i, t in enumerate(t for ts in NAMES.values() for t in ts):  # each stock rising at its own pace
            self.closes[t] = (100.0 + 10 * i) * np.exp((0.0005 + i / 10000) * np.arange(self.n))
            self.price(t, closes=self.closes[t], rng=2.0)
        self.buckets(day=self.days[0], **NAMES)
        for day in self.days[-30:]:
            self.surveillance(day=day)
        home = self.sample_home = home_with_sample(self.root)  # under SAMPLE_COPY_HOME when CI measures the sample's coverage
        env = mock.patch.dict(os.environ, {"STRATEGY_HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        accept_sample(self.risk_home, home)

    def memory(self, portfolio: str = "live") -> dict | None:
        return read_json_or_none(self.sample_home / "_state" / f"{portfolio}.json")

    def day(self, asof: str) -> dict:
        report = self.run_risk(self.set_day(asof))
        self.assertEqual(report.status(), "ok", report.error)
        sig = self.signals(asof)
        self.assertEqual((sig["status"], sig["strategy"]["label"]), ("ok", LIVE))
        self.assertIsNotNone(self.paper_signals(PAPER, asof), asof)
        self.assertIsNotNone(self.shadow_signals(asof), asof)
        return sig | {"digest": report.lines}

    def fill(self, sig: dict, day: str) -> list[tuple]:
        """The day's buys of sig as filled at the day's Open (the stores' bars open at the close here), in the record."""
        at = self.days.index(day)
        rows = [(day, a["ticker"], "BUY", a["qty"], round(float(self.closes[a["ticker"]][at]), 2)) for a in sig["actions"] if a["side"] == "BUY"]
        self.fills(rows)
        return rows

    def test_a_week_go_live_rebalance_hold_and_a_stop(self):
        thu = self.day(THU)
        self.assertEqual(thu["actions"], [])  # Thursday: stops and sells only, on an empty book
        self.assertIn("STATE_NEW", thu["warnings"])
        self.assertIn(f"Go-live recorded: {LIVE} 1.0.0 from {THU}", thu["digest"])
        self.assertEqual(self.memory()["label"], LIVE)

        fri = self.day(FRI)
        buys = [a for a in fri["actions"] if a["side"] == "BUY"]
        self.assertTrue(buys)
        self.assertTrue(all(a["stop"] and a["stop"] < a["refPriceInr"] for a in buys))  # every buy carries its stop under the close
        self.assertTrue(any(line.startswith(f"Strategy {LIVE} 1.0.0: rebalanced (weekly rebalance)") for line in fri["digest"]))
        self.assertNotIn("STATE_NEW", fri["warnings"])  # Thursday's memory carried on
        filled = self.fill(fri, MON)

        mon = self.day(MON)
        held = {p["ticker"]: p for p in mon["positions"]}
        self.assertEqual(set(held), {r[1] for r in filled})
        self.assertTrue(all(p["stopPrice"] for p in held.values()))  # each holding under its stop
        self.assertFalse([a for a in mon["actions"] if a["side"] == "BUY"])  # Monday: no rebalance, no buys

        victim = sorted(held)[0]
        crashed = self.closes[victim].copy()
        crashed[self.days.index(TUE):] *= 0.5  # through any stop
        self.price(victim, closes=crashed, rng=2.0)
        tue = self.day(TUE)
        sells = {a["ticker"]: a for a in tue["actions"] if a["side"] == "SELL"}
        self.assertIn(victim, sells)
        self.assertEqual(sells[victim]["qty"], held[victim]["qty"])  # the whole holding
        self.assertEqual(self.memory()["day"], TUE)

        self.day(WED)  # the stop repeats until the position is gone (no fill came in)
        self.assertIn(victim, {a["ticker"] for a in self.signals(WED)["actions"] if a["side"] == "SELL"})

    def test_a_rebalance_day_with_too_short_an_index_history_fails_its_check(self):
        self.index(closes=20000.0 * np.exp(0.0008 * np.arange(150)), days=self.days[-150:])  # under the regime's minimum
        report = self.run_risk(self.set_day(FRI))
        sig = self.signals(FRI)
        self.assertEqual(sig["status"], "check_failed")
        self.assertEqual(sig["actions"], [])
        self.assertEqual(sig["strategyCheck"]["check"], "SHORT_HISTORY")
        self.assertTrue(any("SHORT_HISTORY" in line for line in report.lines))
        again = self.run_risk(self.set_day(FRI))  # the day is done: a rerun needs --force
        self.assertTrue(again.quiet)
