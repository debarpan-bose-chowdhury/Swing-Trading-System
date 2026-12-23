"""examples/momentum_rotation makes the same orders, quantities and stops as today's strategy (live_rules, and live_rules on the
simple design's config), session by session, in the backtest's synthetic world under the risk manager."""

import copy
import json
from pathlib import Path

from app.strategy import configs
from app.strategy.simple import Simple
from tests.backtest.helpers import Engine
from tests.examples.parity import Twin, home_with_sample, load_sample, params_from_configs

REPO = Path(__file__).resolve().parents[2]


class SameTrades(Engine):
    def twin(self, risk, analyst):
        home = home_with_sample(self.root)
        return Twin(risk, analyst, load_sample(home, params_from_configs(risk, analyst)), self.data)

    def check(self, twin, **kw):
        self.new(strategy=twin, end=None, **kw)
        report = "\n".join(f"{d.day} {d.what}: old {d.old} new {d.new}" for d in twin.diffs[:8])
        self.assertEqual(twin.diffs, [], f"{len(twin.diffs)} differences in {twin.sessions} sessions:\n{report}")
        self.assertGreater(twin.orders, 0)

    def test_regime_weekly_matches_live_rules(self):
        self.check(self.twin(copy.deepcopy(self.risk), copy.deepcopy(self.cfg)))

    def test_vol_adjusted_monthly_matches_simple(self):
        overlay = json.loads((REPO / "tests/examples/fixtures/simple_overrides.json").read_text(encoding="utf-8"))["overrides"]
        risk, analyst = configs.deep_merge(copy.deepcopy(self.risk), overlay.get("risk", {})), configs.deep_merge(copy.deepcopy(self.cfg), overlay["analyst"])
        Simple.check_fixed(risk, analyst)
        self.check(self.twin(risk, analyst))

    def test_regime_caps_tax_holds_and_the_reserve_match(self):
        risk, analyst = copy.deepcopy(self.risk), copy.deepcopy(self.cfg)
        risk["exposure"]["regimeCap"].update(BEAR=0.4, WEAK=0.6, TREND=0.8)
        risk["tax"]["deferral"].update(windowDays=300, minGainPct=0.0)
        analyst["selector"]["keepRank"] = 4
        for per_bucket in analyst["strategies"].values():
            for g in per_bucket.values():
                g["top_n"] = 2
        self.check(self.twin(risk, analyst))

    def test_tight_stops_and_cooldowns_match(self):
        risk, analyst = copy.deepcopy(self.risk), copy.deepcopy(self.cfg)
        risk["stops"].update(atrMultiplier=1.0, clampPct={b: [0.03, 0.06] for b in risk["stops"]["clampPct"]})
        risk["cooldown"]["stopTradingDays"] = 3
        self.check(self.twin(risk, analyst))

    def test_an_unknown_regime_and_a_group_without_a_share_match(self):
        risk, analyst = copy.deepcopy(self.risk), copy.deepcopy(self.cfg)
        analyst["composition"] = {"LargeCap": 0.6, "MidCap": 0.4, "SmallCap": 0.0}
        self.start = self.days[215]  # the index has its 210 closes; the regime is still Unknown for some weeks
        self.check(self.twin(risk, analyst))
