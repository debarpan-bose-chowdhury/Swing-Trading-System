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
from app.strategy import registry
from app.strategy.live_rules import LiveRules
from risk import api as risk_api
from risk.errors import Refused
from risk.store.sqlite import RiskStore
from tests.app.live_helpers import FRIDAY, LOG, NOW, THURSDAY, Env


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

    def intents(self, name="live") -> list:
        with record.open_record(name) as r:
            return list(r.book().intents.values())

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

    def test_check_refuses_an_account_that_is_not_accepted(self):
        self.account(accept=False, tradingState="sellsOnly")
        with self.assertRaises(Refused):
            run.check_config({}, NOW)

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

    def test_an_account_changed_after_the_days_signal_was_written_still_stops_the_run(self):
        """The account check comes before the done-day check: a rerun of a day already done sends the mail line too."""
        self.ok()
        self.account(accept=False, tradingState="sellsOnly")
        report = self.run_risk()
        self.assertEqual(report.status(), "failed")
        self.assertIn("ACCOUNT_NOT_ACCEPTED", report.digest(NOW)[1])

    def test_a_strategy_that_is_not_a_live_rules_strategy_is_refused(self):
        class Other:
            name, version, STRATEGY_KEYS = "other", "1.0.0", LiveRules.STRATEGY_KEYS

            def __init__(self, *a):
                pass

        self.account(live={"strategy": "other", "pin": "1.0.x", "values": "values/other.json", "since": None},
                     values={"values/other.json": self.values_of("live_rules")})
        with patch.dict(registry.CLASSES, {"other": Other}), self.assertRaisesRegex(ValueError, r"live\.strategy: other is not a live_rules strategy"):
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

    def test_live_selection_values_are_the_accepted_ones(self):
        """The live selection settings are the accepted values file's alone (analyst.json holds none), so values that differ from
        the default ones run: no second copy to agree with."""
        self.analyst_values["composition"] = {"LargeCap": 0.5, "MidCap": 0.5, "SmallCap": 0.0}
        self.ok()
        accepted = json.loads((self.risk_home / "values/live_rules.json").read_text(encoding="utf-8"))
        self.assertEqual(accepted["analyst"]["composition"]["SmallCap"], 0.0)

    def test_a_selection_setting_in_analyst_json_is_refused(self):
        """A setting lives in one place: a strategy setting put back into analyst.json stops the run before anything is written."""
        doc = json.loads((self.root / "config/analyst.json").read_text(encoding="utf-8"))
        doc["composition"] = {"LargeCap": 1.0}
        (self.root / "config/analyst.json").write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"analyst\.composition\.LargeCap: set in both"):
            self.run_risk()
        self.assertFalse((self.risk / "signals").exists())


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

    def test_targets_from_the_accepted_account_version_are_not_warned(self):
        self.ok()
        self.assertEqual(json.loads((self.analyst / "targets" / f"targets_{FRIDAY}.json").read_text())["account"], self.accepted_account())
        self.assertNotIn(run.OLDER_TARGETS, self.signals()["warnings"])

    def test_targets_from_an_older_account_version_are_warned_and_the_risk_sells_still_go_out(self):
        """An accept between the Analyst's run and the live run: the targets record version 1, the run is under version 2. The
        run does not stop (its risk sells must go out): the signal warns and the mail names both versions and the commands."""
        self.t2t_holding()
        built = self.accepted_account()
        self.targets({"SmallCap": ["ABC", "XYZ"]}, account=built)  # the Analyst's file, built under version 1
        self.account(nameCapPct={"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.05})  # the owner accepts version 2 after it
        now = self.accepted_account()
        self.assertEqual((built["version"], now["version"]), (1, 2))
        report = self.ok()
        sig = self.signals()
        self.assertIn(run.OLDER_TARGETS, sig["warnings"])
        self.assertEqual(sig["account"], now)  # the review is the accepted version's
        self.assertEqual(sig["riskSells"], [{"ticker": "XYZ", "qty": 10, "reason": "RISK_SURVEILLANCE"}])
        _, body = report.digest(NOW)
        line = next(x for x in body.splitlines() if x.startswith(f"{run.OLDER_TARGETS}:"))
        self.assertIn(f"account version 1 ({built['sha256'][:12]})", line)
        self.assertIn(f"version 2 ({now['sha256'][:12]}) is accepted now", line)
        self.assertIn("python -m app.analyst.signals --force", line)
        self.assertIn("python -m app.live.run --force", line)

    def test_targets_that_record_no_account_version_are_warned(self):
        """A targets file from before the version was recorded (or written outside the signals stage) counts as another version."""
        self.targets({"SmallCap": ["ABC", "DEF"]}, account=None)
        report = self.ok()
        self.assertIn(run.OLDER_TARGETS, self.signals()["warnings"])
        self.assertIn("an account version it does not record", report.digest(NOW)[1])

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

    def test_a_repeated_order_keeps_the_first_actions_fields_as_the_review_keeps_the_first_order(self):
        real = run.decide

        def decide(*a, **kw):
            out = real(*a, **kw)
            first = next(x for x in out["signal"]["actions"] if x["side"] == "BUY")
            out["signal"]["actions"].append(dict(first, qty=first["qty"] + 5, detail=dict(first["detail"], repeat=True)))
            return out

        with patch.object(run, "decide", decide):
            self.ok()
        sig = self.signals()
        self.assertFalse([a for a in sig["actions"] if a["detail"].get("repeat")])
        self.assertEqual(len([a for a in sig["actions"] if a["ticker"] == "ABC"]), 1)
        self.assertIn("REFUSED", [v["status"] for v in sig["verdicts"] if v["ticker"] == "ABC"])

    def test_stops_decide_reports_that_differ_from_the_facts_stops_are_warned(self):
        real = run.decide

        def decide(*a, **kw):
            out = real(*a, **kw)
            out["stops"] = {**out["stops"], "XYZ": out["stops"].get("XYZ", 100.0) + 1.0}
            return out

        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        with patch.object(run, "decide", decide), self.assertLogs(LOG, "WARNING") as logs:
            self.ok()
        self.assertIn("STOPS_DIFFER:XYZ", self.signals()["warnings"])
        self.assertTrue(any("stops differ" in line for line in logs.output))

    def test_the_stops_are_not_warned_when_decide_used_the_facts_stops(self):
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        self.ok()
        self.assertFalse([w for w in self.signals()["warnings"] if w.startswith("STOPS_DIFFER")])

    def test_a_held_name_in_debas_own_part_is_not_reviewed_sold_or_valued(self):
        """The record's own part (PR 37): shown as untracked, never reviewed or sold by the risk manager, outside the strategy NAV."""
        self.ledger_status(untracked=["XYZ"])
        self.surveillance(t2t=["XYZ"])
        self.ok()
        sig = self.signals()
        self.assertNotIn("XYZ", [v["ticker"] for v in sig["verdicts"]])
        self.assertNotIn("XYZ", [a["ticker"] for a in sig["actions"]])
        self.assertEqual(sig["riskSells"], [])
        self.assertNotIn("XYZ", [p["ticker"] for p in sig["positions"]])
        self.assertEqual(sig["nav"]["navInr"], 700000.0)  # the opening cash; the own share is not in it
        self.assertEqual(self.nav_rows().nav.iloc[-1], 700000.0)

    def test_a_held_name_with_no_price_on_the_run_day_is_valued_at_its_last_close_in_both_navs(self):
        """XYZ held, its last row the day before (past the gate's missing share): the strategy and the facts both value it at its
        last close, so the two NAV figures are one (a difference would stop the run with nothing written: test_two_nav_figures_stop_the_run)."""
        self.cfg["gate"]["maxMissingShare"] = 1.0
        self.flows([("2026-01-01", "OPENING", 700000 - 2500)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        self.price("XYZ", days=self.days_to(THURSDAY))
        self.ok()
        sig = self.signals()
        self.assertIn("NO_ROW:XYZ", sig["warnings"])
        (valued,) = self.nav_rows().itertuples()
        self.assertEqual((sig["nav"]["navInr"], sig["nav"]["positionsValueInr"], valued.nav), (700000.0, 2500.0, 700000.0))
        facts = risk_api.facts_for("live", FRIDAY, {}, account=risk_api.accepted().account, bucket_rules=run.bucket_rules(self.cfg),
                                   charges_cfg=run.charges_cfg(self.cfg), md=self.md)
        self.assertAlmostEqual(facts.nav, valued.nav, places=2)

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

    def live(self, strategy="live_rules", since="2026-09-21", values="values/live_rules.json"):
        return {"strategy": strategy, "pin": "1.0.x", "values": values, "since": since}

    def test_a_since_after_the_run_day_stops_the_run_before_anything_is_written(self):
        self.account(live=self.live(since="2026-09-28"))
        with self.assertRaisesRegex(ValueError, r"live\.since 2026-09-28 is after the run day 2026-09-25"):
            self.run_risk()
        self.assertFalse((self.risk / "signals").exists())
        self.assertEqual(len(self.nav_rows()), 0)
        self.assertEqual(self.live_strategy(), (None, []))

    def test_a_strategy_switched_away_and_back_with_since_unchanged_goes_live_again_on_the_run_day(self):
        class Other(LiveRules):
            name, version = "other", "1.0.0"

        self.account(live=self.live())
        self.ok()
        with patch.dict(registry.CLASSES, {"other": Other}):
            self.account(live=self.live("other", "2026-09-24", "values/other.json"),
                         values={"values/other.json": self.values_of("live_rules")})
            self.ok(force=True)
        self.account(live=self.live())  # back to live_rules, its since still 21 Sep
        report = self.ok(force=True)
        now, events = self.live_strategy()
        self.assertEqual([(e.day, e.get("strategy")) for e in events],
                         [("2026-09-21", "live_rules"), ("2026-09-24", "other"), (FRIDAY, "live_rules")])
        self.assertEqual(now, {"strategy": "live_rules", "version": "1.0.0", "since": FRIDAY})
        self.assertIn("Go-live recorded: live_rules 1.0.0 from 2026-09-25", report.lines)
        self.assertTrue(any("since 2026-09-21 is not after the recorded go-live of other 1.0.0 on 2026-09-24" in line for line in report.lines))

    def test_a_version_bump_with_the_old_since_goes_live_on_the_run_day(self):
        self.account(live=self.live())
        self.ok()
        with patch.object(LiveRules, "version", "1.0.1"):
            self.ok(force=True)
        now, events = self.live_strategy()
        self.assertEqual([(e.day, e.get("version")) for e in events], [("2026-09-21", "1.0.0"), (FRIDAY, "1.0.1")])
        self.ok(force=True)  # back to 1.0.0: since 21 Sep is older than 1.0.1's 25 Sep, so the run day again
        self.assertEqual(self.live_strategy()[0], {"strategy": "live_rules", "version": "1.0.0", "since": FRIDAY})

    def test_a_switch_back_on_the_day_the_strategy_first_went_live_is_reported_not_recorded(self):
        """A on the run day, B, then A again the same day: the record holds A's entry for that day already (Portfolio.go_live keys
        a go-live by day, strategy and version), so the run says so and the next run day records it."""
        self.ok()
        with patch.object(LiveRules, "version", "1.0.1"):
            self.ok(force=True)
        report = self.ok(force=True)
        self.assertEqual(self.live_strategy()[0]["version"], "1.0.1")
        self.assertTrue(any(line.startswith("Go-live NOT recorded: live_rules 1.0.0 from 2026-09-25") for line in report.lines))

    def test_a_later_since_for_a_new_strategy_is_used(self):
        self.account(live=self.live())
        self.ok()
        with patch.object(LiveRules, "version", "1.0.1"):
            self.account(live=self.live(since="2026-09-23"))
            self.ok(force=True)
        self.assertEqual(self.live_strategy()[0], {"strategy": "live_rules", "version": "1.0.1", "since": "2026-09-23"})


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
        self.assertTrue(any("Paper simple: FAILED (ValueError: no index)" in line for line in report.lines))

    def assert_paper_failure_leaves_the_live_run_done(self, error: Exception, line: str):
        """Any error of a paper strategy: the live signal and record are written before it, the run is partial and names the
        paper strategy and the error type, and a rerun of the day is a no-op."""
        with patch.object(run, "run_paper", side_effect=error):
            report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        self.assertEqual(self.signals()["status"], "ok")
        self.assertIn(line, "\n".join(report.lines))
        intents, navs = self.intents(), len(self.nav_rows())
        self.assertEqual(navs, 1)
        again = self.run_risk()
        self.assertEqual((again.status(), again.quiet), ("ok", True))
        self.assertEqual((len(self.intents()), len(self.nav_rows())), (len(intents), navs))

    def test_a_paper_strategy_refused_by_the_risk_manager_leaves_the_live_run_done(self):
        self.assert_paper_failure_leaves_the_live_run_done(Refused("not allowed"), "Paper simple: FAILED (Refused: not allowed)")

    def test_a_paper_strategy_with_an_unexpected_error_leaves_the_live_run_done(self):
        self.assert_paper_failure_leaves_the_live_run_done(RuntimeError("secret-ish text"), "Paper simple: FAILED (RuntimeError; see the log)")

    def test_one_failing_paper_strategy_does_not_stop_the_next(self):
        class Other(LiveRules):
            name, version = "other", "1.0.0"

        self.enterContext(patch.dict(registry.CLASSES, {"other": Other}))
        self.account(paper=[self.PAPER, {"strategy": "other", "pin": "1.0.x", "values": "values/other.json", "startCapitalInr": 200000}],
                     values={"values/other.json": self.values_of("live_rules")})
        real = run.run_paper

        def paper(cfg, plan, *a, **kw):
            if plan.ref.strategy == "simple":
                raise KeyError("x")
            return real(cfg, plan, *a, **kw)

        with patch.object(run, "run_paper", paper):
            report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        self.assertIn("Paper simple: FAILED (KeyError; see the log)", "\n".join(report.lines))
        self.assertTrue(any(line.startswith("Paper other 1.0.0: NAV Rs 200,000") for line in report.lines))

    def test_the_paper_go_live_is_recorded_once_on_its_first_run_day(self):
        report = self.ok()
        self.assertIn("Paper simple go-live recorded: simple 0.3.0 from 2026-09-25", report.lines)
        self.ok(force=True)
        with record.open_record("paper-simple") as paper:
            self.assertEqual(paper.live_strategy(), {"strategy": "simple", "version": "0.3.0", "since": FRIDAY})
            self.assertEqual(len([e for e in paper.events() if e.kind == "GoLive"]), 1)

    def test_a_paper_since_after_the_run_day_stops_the_run(self):
        self.account(paper=[self.PAPER | {"since": "2026-10-01"}])
        with self.assertRaisesRegex(ValueError, r"paper\[0\]\.since 2026-10-01 is after the run day"):
            self.run_risk()
        self.assertFalse((self.risk / "signals").exists())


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


def test_the_digest_lists_a_sell_merged_into_a_risk_sell():
    sig = {"verdicts": [{"ticker": "AAA", "side": "SELL", "status": "RISK_SELL", "rule": "RISK_DRAWDOWN", "qtyIn": 1500, "qtyOut": 1500},
                        {"ticker": "AAA", "side": "SELL", "status": "MERGED", "rule": "MERGED_INTO_RISK_SELL", "qtyIn": 1000, "qtyOut": 0}],
           "limits": {"tradingState": "active", "investedCapPct": 0.5}, "account": {"version": 3}, "ladder": {"maxInvestedPct": 0.5},
           "exposure": {"heatPct": 0.04}, "riskSells": [{"ticker": "AAA", "qty": 1500, "reason": "RISK_DRAWDOWN"}]}
    lines = run.review_lines(sig)
    assert lines[0].startswith("Risk review (account v3, active): MERGED 1, RISK_SELL 1;")
    assert lines[2] == "Refused, trimmed or merged: AAA SELL MERGED MERGED_INTO_RISK_SELL 1000->0"
