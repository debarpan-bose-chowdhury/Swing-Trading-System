"""The live run under the risk manager (app.live.run, risk plan Task 9): the accepted account decides what runs (unaccepted or
changed files stop the run, a pin its strategy's version does not match too), the review's orders are the signal's actions (its
own sells with RISK_* reasons even where the strategy bought), the record gets one Intent per reviewed order and one NAV figure,
the go-live is recorded once, a halted account sells and buys nothing, and each paper strategy runs on its own record portfolio."""

import dataclasses
import json
import os
from unittest.mock import patch

import numpy as np

from app.live import run
from app.shared import record
from risk import api as risk_api
from risk.store.sqlite import RiskStore
from tests.app.risk_helpers import FRIDAY, NOW, THURSDAY, Env


class LiveEnv(Env):
    def setUp(self):
        super().setUp()
        for t in ("ABC", "DEF", "XYZ"):
            self.price(t)
        self.buckets(SmallCap=["ABC", "DEF", "XYZ"])
        self.targets({"SmallCap": ["ABC", "DEF"]})
        self.surveillance()

    def ok(self, **kw):
        report = self.run_risk(**kw)
        self.assertEqual(report.status(), "ok", report.error)
        return report

    def reviews(self) -> list[tuple[str, str, dict]]:
        with RiskStore.open(self.risk_home) as store:
            rows = store._con.execute("SELECT portfolio, asof, review_json FROM reviews ORDER BY seq").fetchall()
        return [(p, d, json.loads(j)) for p, d, j in rows]


class AccountGate(LiveEnv):
    def assert_stopped(self, report):
        self.assertEqual(report.status(), "failed")
        subject, body = report.digest(NOW)
        self.assertIn("FAILED", subject)
        self.assertIn("ACCOUNT_NOT_ACCEPTED", body)
        self.assertIn("ACCOUNT_NOT_ACCEPTED", report.error)
        self.assertFalse((self.risk / "signals").exists())
        self.assertEqual(len(self.nav_rows()), 0)

    def test_an_account_changed_since_it_was_accepted_stops_the_run_with_the_mail_line(self):
        self.account(accept=False, tradingState="sellsOnly")
        report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn("account.json changed since accepted version 1", "\n".join(report.lines))

    def test_a_values_file_changed_since_it_was_accepted_stops_the_run(self):
        (self.risk_home / "values/live_rules.json").write_text(json.dumps(self.values_of("live_rules")), encoding="utf-8")  # no indent
        report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn("values/live_rules.json changed", "\n".join(report.lines))

    def test_nothing_accepted_yet_or_no_risk_home_stops_the_run(self):
        (self.risk_home / "risk.sqlite").unlink()
        self.assert_stopped(self.run_risk())
        with patch.dict(os.environ, {"RISK_HOME": ""}):
            report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn("RISK_HOME is not set", "\n".join(report.lines))

    def test_a_pin_the_strategy_version_does_not_match_stops_the_run_naming_both(self):
        self.account(live={"strategy": "live_rules", "pin": "1.1.x", "values": "values/live_rules.json", "since": None})
        with self.assertRaisesRegex(ValueError, r"live\.pin 1\.1\.x does not match live_rules version 1\.0\.0"):
            self.run_risk()
        self.assertFalse((self.risk / "signals").exists())

    def test_a_paper_pin_that_does_not_match_stops_the_run_before_anything_is_written(self):
        self.account(paper=[{"strategy": "simple", "pin": "0.4.x", "values": "values/simple.json", "startCapitalInr": 100000}],
                     values={"values/simple.json": {"risk": {}, "analyst": {}}})
        with self.assertRaisesRegex(ValueError, r"paper\[0\]\.pin 0\.4\.x does not match simple version 0\.3\.0"):
            self.run_risk()
        self.assertFalse((self.risk / "signals").exists())

    def test_a_values_file_with_a_setting_the_strategy_does_not_own_is_refused(self):
        values = self.values_of("live_rules")
        values["risk"]["heat"] = {"capPct": 0.5}  # an account limit through the back door
        self.account(values={"values/live_rules.json": values})
        with self.assertRaisesRegex(ValueError, r"values\.risk\.heat is not a setting of live_rules"):
            self.run_risk()

    def test_a_values_file_without_a_setting_the_strategy_owns_is_refused(self):
        values = self.values_of("live_rules")
        del values["risk"]["cooldown"]
        self.account(values={"values/live_rules.json": values})
        with self.assertRaisesRegex(ValueError, r"risk\.cooldown: missing"):
            self.run_risk()

    def test_live_selection_values_that_differ_from_the_analysts_config_are_refused(self):
        values = self.values_of("live_rules")
        values["analyst"]["composition"] = {"LargeCap": 0.5, "MidCap": 0.5, "SmallCap": 0.0}
        self.account(values={"values/live_rules.json": values})
        with self.assertRaisesRegex(ValueError, r"analyst\.composition\.\w+: the Analyst builds the live targets from analyst\.json"):
            self.run_risk()

    def test_the_strategy_runs_on_the_accepted_values_not_risk_json(self):
        """A strategy setting changed in risk.json is not read: the accepted values file is the strategy's."""
        doc = json.loads((self.root / "config/risk.json").read_text(encoding="utf-8"))
        doc["sizing"]["riskPerPositionPct"] = 0.0001  # would size every buy to a share or two
        (self.root / "config/risk.json").write_text(json.dumps(doc), encoding="utf-8")
        self.ok()
        self.assertGreater(self.actions()["ABC"]["qty"], 50)


class Review(LiveEnv):
    def t2t_holding(self):
        """XYZ held (10 shares, underweight) and selected again, on the day's T2T list: the strategy tops it up, the risk manager
        sells it."""
        self.flows([("2026-01-01", "OPENING", 700000 - 2500)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        self.targets({"SmallCap": ["ABC", "XYZ"]})
        self.surveillance(t2t=["XYZ"])

    def test_a_risk_sell_replaces_the_strategys_buy_in_the_actions(self):
        self.t2t_holding()
        self.ok()
        sig = self.signals()
        xyz = [a for a in sig["actions"] if a["ticker"] == "XYZ"]
        self.assertEqual([(a["side"], a["qty"], a["reason"], a["kind"]) for a in xyz], [("SELL", 10, "RISK_SURVEILLANCE", "EXIT")])
        self.assertEqual(sig["actions"][0]["ticker"], "XYZ")  # risk sells first
        self.assertEqual(sig["riskSells"], [{"ticker": "XYZ", "qty": 10, "reason": "RISK_SURVEILLANCE"}])
        verdicts = {(v["ticker"], v["side"]): v for v in sig["verdicts"]}
        self.assertEqual((verdicts["XYZ", "BUY"]["status"], verdicts["XYZ", "BUY"]["rule"]), ("REFUSED", "RISK_OVERRIDE"))
        self.assertEqual(verdicts["XYZ", "SELL"]["status"], "RISK_SELL")

    def test_the_record_gets_one_intent_per_approved_order_and_per_risk_sell(self):
        self.t2t_holding()
        self.ok()
        sig = self.signals()
        with record.open_record() as live:
            intents = live.book().intents.values()
        kept = [v for v in sig["verdicts"] if v["status"] in ("APPROVED", "TRIMMED", "RISK_SELL")]
        self.assertEqual(sorted((e.get("ticker"), e.get("side"), e.get("qty"), e.get("reason")) for e in intents),
                         sorted((v["ticker"], v["side"], v["qtyOut"], v["reason"]) for v in kept))
        self.assertEqual(len(list(intents)), len(sig["actions"]))
        self.assertIn(("XYZ", "SELL", 10, "RISK_SURVEILLANCE"), [(e.get("ticker"), e.get("side"), e.get("qty"), e.get("reason")) for e in intents])

    def test_the_review_is_stored_in_the_risk_home(self):
        self.ok()
        (portfolio, day, stored), *_ = self.reviews()
        self.assertEqual((portfolio, day), ("live", FRIDAY))
        self.assertEqual(stored["verdicts"], self.signals()["verdicts"])
        self.assertEqual([p for p, _, _ in self.reviews()], ["live", "shadow"])  # the shadow is reviewed under the same account

    def test_a_halted_account_writes_a_signal_with_no_buys_and_no_risk_sells(self):
        self.t2t_holding()
        self.account(tradingState="halted")
        self.ok()
        sig = self.signals()
        self.assertEqual((sig["actions"], sig["riskSells"], sig["limits"]["tradingState"]), ([], [], "halted"))
        self.assertEqual({(v["status"], v["rule"]) for v in sig["verdicts"]}, {("REFUSED", "TRADING_STATE")})
        self.assertIn(("XYZ", "SELL", "RISK_SURVEILLANCE"), [(v["ticker"], v["side"], v["reason"]) for v in sig["verdicts"]])
        with record.open_record() as live:
            self.assertEqual(live.book().intents, {})
        self.assertEqual(len(self.nav_rows()), 1)  # the day is still valued

    def test_sells_only_refuses_the_buys_and_keeps_the_sells(self):
        self.t2t_holding()
        self.account(tradingState="sellsOnly")
        self.ok()
        sig = self.signals()
        self.assertEqual([(a["ticker"], a["side"]) for a in sig["actions"]], [("XYZ", "SELL")])

    def test_the_recorded_nav_is_the_reviews_nav(self):
        """One NAV figure a day: the record's Valued row is the facts' NAV the drawdown cap ran on."""
        self.flows([("2026-01-01", "OPENING", 700000), ("2026-09-20", "DEPOSIT", 12345.67)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        self.ok()
        (valued,) = self.nav_rows().itertuples()
        facts = risk_api.facts_for("live", FRIDAY, {}, account=risk_api.accepted().account, bucket_rules=run.bucket_rules(self.cfg),
                                   charges_cfg=run.charges_cfg(self.cfg), md=self.md)
        self.assertAlmostEqual(facts.nav, valued.nav, places=2)
        self.assertEqual(self.signals()["nav"]["navInr"], valued.nav)

    def test_two_nav_figures_stop_the_run(self):
        real = risk_api.facts_for

        def off(*a, **kw):
            f = real(*a, **kw)
            return dataclasses.replace(f, nav=f.nav + 1.0)

        with patch.object(run.risk_api, "facts_for", off), self.assertRaisesRegex(ValueError, "two NAV figures"):
            self.run_risk()
        self.assertEqual(len(self.nav_rows()), 0)

    def test_view_limits_are_the_review_limits_on_the_same_facts(self):
        seen = []
        real = run.decide

        def decide(ctx, *a, **kw):
            seen.append(ctx.limits())
            return real(ctx, *a, **kw)

        with patch.object(run, "decide", decide):
            self.ok()
        self.assertEqual(seen[0].base_inr, self.signals()["limits"]["baseInr"])
        self.assertEqual(seen[0].heat_room_inr, self.signals()["limits"]["heatRoomInr"])


class GoLive(LiveEnv):
    def live_strategy(self):
        with record.open_record() as live:
            return live.live_strategy(), [e for e in live.events() if e.kind == "GoLive"]

    def test_the_run_records_the_go_live_once(self):
        self.account(live={"strategy": "live_rules", "pin": "1.0.x", "values": "values/live_rules.json", "since": "2026-09-21"})
        report = self.ok()
        self.assertIn("Go-live recorded: live_rules 1.0.0 from 2026-09-21", "\n".join(report.lines))
        self.run_risk(force=True)
        now, events = self.live_strategy()
        self.assertEqual(now, {"strategy": "live_rules", "version": "1.0.0", "since": "2026-09-21"})
        self.assertEqual(len(events), 1)

    def test_an_entry_without_since_goes_live_on_the_run_day(self):
        self.ok()
        self.assertEqual(self.live_strategy()[0]["since"], FRIDAY)


class Paper(LiveEnv):
    PAPER = {"strategy": "simple", "pin": "0.3.x", "values": "values/simple.json", "startCapitalInr": 100000}

    NAMES = ("ABC", "DEF", "XYZ", "LRG", "MDC")

    def setUp(self):
        super().setUp()
        self.trend(self.days)
        self.buckets(SmallCap=["ABC", "DEF", "XYZ"], MidCap=["MDC"], LargeCap=["LRG"])  # simple selects in every bucket
        self.account(paper=[self.PAPER])

    def trend(self, days):
        """Rising, noisy closes (the simple design ranks momentum over volatility: flat prices give it nothing to rank)."""
        for i, t in enumerate(self.NAMES):  # one seed a name: a longer history keeps the earlier closes
            noise = np.random.default_rng(i).standard_normal(len(days))
            self.price(t, closes=200 * np.cumprod(1 + 0.002 + 0.01 * noise), days=days)

    def paper_signal(self, day=FRIDAY):
        return json.loads((self.risk / f"paper/simple/signals/signals_{day}.json").read_text(encoding="utf-8"))

    def test_the_paper_portfolio_is_opened_with_its_start_capital_on_the_first_run(self):
        report = self.ok()
        with record.open_record("paper-simple") as paper:
            book = paper.book()
            opens = [e for e in paper.events() if e.key == "OPEN"]
        self.assertEqual([(e.day, e.get("amount")) for e in opens], [(FRIDAY, 100000.0)])
        self.assertEqual(book.cash, 100000.0)
        sig = json.loads((self.risk / "paper/simple/signals/signals_2026-09-25.json").read_text(encoding="utf-8"))
        self.assertEqual((sig["schemaVersion"], sig["nav"]["navInr"], sig["limits"]["baseInr"]), (2, 100000.0, 100000.0))
        self.assertIn("PAPER_STARTED:100000", sig["warnings"])
        self.assertTrue(any(line.startswith("Paper simple 0.3.0: NAV Rs 100,000") for line in report.lines))
        self.assertIn("paper-simple", [p for p, _, _ in self.reviews()])
        self.ok(force=True)
        with record.open_record("paper-simple") as paper:
            self.assertEqual(len([e for e in paper.events() if e.key == "OPEN"]), 1)

    def test_paper_buys_are_its_own_targets_sized_and_reviewed_on_its_own_capital(self):
        self.ok()
        sig = self.paper_signal()
        self.assertEqual(sig["weekly"]["included"], True)  # its own monthly rebalance day: its own targets
        self.assertTrue(sig["actions"])
        caps = {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06}  # the account's name caps on Rs 1 lakh, not on the live NAV
        for a in sig["actions"]:
            self.assertLessEqual(a["notionalInr"], caps[a["bucket"]] * 100000)
        self.assertEqual(len(sig["verdicts"]), len(sig["actions"]))
        with record.open_record("paper-simple") as paper:
            intents = paper.book().intents.values()
        self.assertEqual({e.source for e in intents}, {"SIMULATED"})
        self.assertEqual(len(list(intents)), len(sig["actions"]))

    def test_the_paper_signals_fill_at_the_next_open(self):
        self.ok()
        buys = {a["ticker"]: a["qty"] for a in self.paper_signal()["actions"] if a["side"] == "BUY"}
        self.assertTrue(buys)
        monday = "2026-09-28"
        self.trend(self.days + [monday])
        self.index(days=self.days + [monday])
        now = self.set_day(monday)
        self.surveillance(day=monday)
        self.ok(now=now)
        with record.open_record("paper-simple") as paper:
            held = {t: p.qty for t, p in paper.book().positions("strategy").items()}
        self.assertEqual(held, buys)

    def test_a_failing_paper_strategy_leaves_the_live_run_done(self):
        with patch.object(run, "paper_targets", side_effect=ValueError("no index")):
            report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        self.assertTrue(self.signals())
        self.assertTrue(any("Paper simple: FAILED (no index)" in line for line in report.lines))


class NonRebalanceDay(LiveEnv):
    def test_a_thursday_run_reviews_the_exits_only(self):
        now = self.set_day(THURSDAY)
        self.surveillance(day=THURSDAY, t2t=["XYZ"])
        for t in ("ABC", "DEF", "XYZ"):
            self.price(t, days=self.days_to(THURSDAY))
        self.flows([("2026-01-01", "OPENING", 700000 - 2500)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        report = self.run_risk(now)
        self.assertEqual(report.status(), "ok", report.error)
        sig = self.signals(THURSDAY)
        self.assertEqual([(a["ticker"], a["reason"]) for a in sig["actions"]], [("XYZ", "RISK_SURVEILLANCE")])
        self.assertTrue(any(line.startswith("Risk sells: XYZ 10 RISK_SURVEILLANCE") for line in report.lines))
