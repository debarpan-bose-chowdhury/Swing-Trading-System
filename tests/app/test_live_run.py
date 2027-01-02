"""The daily run under the risk manager on the Strategy SDK (app.services.run, design 6.7): the accepted account decides what runs
(unaccepted or changed files stop the run, so do a pin its strategy's version does not match and strategy code changed since the
accept), the review's orders are the signal's actions (its own sells with RISK_* reasons even where the strategy bought), a
session whose check fails places no strategy orders while the risk sells still go out, the record gets one Intent per reviewed
order and one NAV figure, the go-live is recorded once per entry (strategy.settings and version), a halted account sells and buys
nothing, and each paper entry runs on its own record portfolio, the live strategy with other settings included."""

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from unittest.mock import patch

from app import fileio
from app.adapters import record
from app.adapters.session import StrategyProcess
from app.files import read_json_or_none
from app.services import run
from risk import api as risk_api
from risk.errors import Refused
from risk.store.sqlite import RiskStore
from tests.app.daily_helpers import TESTER, DailyEnv, settings
from tests.app.live_helpers import FRIDAY, NOW, THURSDAY

LIVE_VALUES = "values/tester_daily.json"


class Killed(BaseException):
    """The process stopped mid-run (a kill, or the machine off): nothing after it runs, not even the run's own error handling."""


class LiveEnv(DailyEnv):
    def setUp(self):
        super().setUp()
        for t in ("ABC", "DEF", "XYZ"):
            self.price(t)
        self.buckets(SmallCap=["ABC", "DEF", "XYZ"])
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

    def live_settings(self, **params) -> None:
        """The live entry's settings file holds params, accepted."""
        self.account(values={LIVE_VALUES: settings(**params)})

    def score(self, code: str, **params) -> None:
        """tester's score section starts with code (and the live settings hold params), accepted."""
        path = self.strategy_home() / "tester" / "strategy.py"
        head = "    def score(self, ctx, universe):\n"
        body = textwrap.indent(textwrap.dedent(code).strip("\n"), " " * 8)
        path.write_text(TESTER.replace(head, f"{head}{body}\n"), encoding="utf-8")
        self.live_settings(**params)

    def other_strategy(self, name: str = "other", version: str = "1.0.0") -> None:
        """A second strategy in STRATEGY_HOME: tester's code under another name (and version)."""
        folder = self.strategy_home() / name
        folder.mkdir(exist_ok=True)
        code = TESTER.replace('name = "tester"', f'name = "{name}"').replace('version = "1.0.0"', f'version = "{version}"')
        (folder / "strategy.py").write_text(code, encoding="utf-8")

    def set_tester_version(self, version: str) -> None:
        """tester's code says version (a new fingerprint: the test accepts the account again, as the owner would)."""
        path = self.strategy_home() / "tester" / "strategy.py"
        text = path.read_text(encoding="utf-8")
        start = text.index('version = "') + len('version = "')
        path.write_text(text[:start] + version + text[text.index('"', start):], encoding="utf-8")


class AccountGate(LiveEnv):
    def assert_stopped(self, report):
        self.assertEqual(report.status(), "failed")
        subject, body = report.digest(NOW)
        self.assertIn("FAILED", subject)
        self.assertIn("ACCOUNT_NOT_ACCEPTED", body)
        self.assertIn("ACCOUNT_NOT_ACCEPTED", report.error)
        self.assertFalse((self.risk / "signals").exists())
        self.assertEqual(len(self.nav_rows()), 0)
        self.assertIsNone(self.memory())

    def assert_refused(self, line: str) -> None:
        """The run stops before anything is written, with the ACCOUNT_NOT_ACCEPTED mail line naming the entry and why."""
        report = self.run_risk()
        self.assert_stopped(report)
        self.assertRegex("\n".join(report.lines), "ACCOUNT_NOT_ACCEPTED: .*" + line)

    def test_check_refuses_an_account_that_is_not_accepted_and_passes_an_accepted_one(self):
        run.check_config(self.cfg, NOW)
        self.account(accept=False, tradingState="sellsOnly")
        with self.assertRaises(Refused):
            run.check_config(self.cfg, NOW)

    def test_an_account_changed_since_it_was_accepted_stops_the_run_with_the_mail_line(self):
        self.account(accept=False, tradingState="sellsOnly")
        report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn("account.json changed since accepted version 1", "\n".join(report.lines))

    def test_a_settings_file_changed_since_it_was_accepted_stops_the_run(self):
        (self.risk_home / LIVE_VALUES).write_text(json.dumps(settings(top_n=1)), encoding="utf-8")
        report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn(f"{LIVE_VALUES} changed", "\n".join(report.lines))

    def test_strategy_code_changed_since_the_accept_stops_the_run_naming_the_strategy(self):
        """The code lock (design 6.11): the code that would run is not the code fingerprinted at accept."""
        path = self.strategy_home() / "tester" / "strategy.py"
        path.write_text(path.read_text(encoding="utf-8") + "\n# an edit after the accept\n", encoding="utf-8")
        report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn("tester: its code changed since accepted version 1", "\n".join(report.lines))
        with self.assertRaises(Refused):
            run.check_config(self.cfg, NOW)

    def test_nothing_accepted_yet_or_no_risk_home_stops_the_run(self):
        (self.risk_home / "risk.sqlite").unlink()
        self.assert_stopped(self.run_risk())
        with patch.dict(os.environ, {"RISK_HOME": ""}):
            report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn("RISK_HOME is not set", "\n".join(report.lines))

    def test_no_strategy_home_stops_the_run_with_the_mail_line(self):
        with patch.dict(os.environ, {"STRATEGY_HOME": ""}):
            report = self.run_risk()
        self.assert_stopped(report)
        self.assertIn("STRATEGY_HOME", "\n".join(report.lines))

    def test_a_pin_the_strategy_version_does_not_match_stops_the_run_naming_both(self):
        self.account(live={"strategy": "tester", "pin": "1.1.x", "values": LIVE_VALUES, "since": None})
        self.assert_refused(r"live\.pin 1\.1\.x does not match tester version 1\.0\.0")

    def test_a_paper_entry_that_does_not_load_fails_alone_and_the_live_signals_are_written(self):
        """A paper entry whose pin does not match, whose strategy does not import or whose own setup raises fails that entry only:
        the live signals (and their RISK_* sells) are written, the run is partial and names the entry; --check names it too."""
        self.other_strategy("broken")
        (self.strategy_home() / "broken" / "strategy.py").write_text(
            (self.strategy_home() / "broken" / "strategy.py").read_text(encoding="utf-8").replace(
                "from strategy_sdk import", "import not_a_module  # noqa: F401\nfrom strategy_sdk import", 1), encoding="utf-8")
        self.other_strategy("setup")
        with (self.strategy_home() / "setup" / "strategy.py").open("a", encoding="utf-8") as f:
            f.write("\n\ndef _broken(self, params=None):\n    raise KeyError('x')\n\n\nTester.__init__ = _broken\n")
        self.account(paper=[{"strategy": "tester", "pin": "0.4.x", "values": "values/tester_monthly.json", "startCapitalInr": 100000},
                            {"strategy": "broken", "pin": "1.0.x", "values": "values/broken.json", "startCapitalInr": 100000},
                            {"strategy": "setup", "pin": "1.0.x", "values": "values/setup.json", "startCapitalInr": 100000}],
                     values={"values/tester_monthly.json": settings(), "values/broken.json": {"strategy": "broken", "params": {}},
                             "values/setup.json": {"strategy": "setup", "params": {}}})
        report = self.run_risk()
        self.assertEqual((report.status(), self.signals()["status"]), ("partial", "ok"))
        text = "\n".join(report.lines)
        self.assertRegex(text, r"Paper tester\.tester_monthly: FAILED \(account\.json paper\[0\]\.pin 0\.4\.x does not match tester version 1\.0\.0")
        self.assertRegex(text, r"Paper broken\.broken: FAILED \(account\.json paper\[1\]: broken: strategy\.py does not import "
                               r"\(ModuleNotFoundError")
        self.assertRegex(text, r"Paper setup\.setup: FAILED \(account\.json paper\[2\]: setup: building it with its settings failed")
        with self.assertRaisesRegex(ValueError, r"Paper tester\.tester_monthly: FAILED"):
            run.check_config(self.cfg, NOW)

    def test_an_account_changed_after_the_days_signal_was_written_still_stops_the_run(self):
        """The account check comes before the done-day check: a rerun of a day already done sends the mail line too."""
        self.ok()
        self.account(accept=False, tradingState="sellsOnly")
        report = self.run_risk()
        self.assertEqual(report.status(), "failed")
        self.assertIn("ACCOUNT_NOT_ACCEPTED", report.digest(NOW)[1])

    def test_a_strategy_missing_from_strategy_home_is_refused_naming_the_entry(self):
        self.other_strategy()
        self.account(live={"strategy": "other", "pin": "1.0.x", "values": "values/other.json", "since": None},
                     values={"values/other.json": {"strategy": "other", "params": {}}})
        shutil.rmtree(self.strategy_home() / "other")
        self.assert_refused(r"account\.json: .*other")

    def test_settings_the_strategy_does_not_declare_are_refused_naming_the_file(self):
        self.account(values={LIVE_VALUES: {"strategy": "tester", "params": {"heat_cap": 0.5}}})  # an account limit through the back door
        self.assert_refused(r"account\.json live: tester \(values/tester_daily\.json \(live\)\): unknown settings heat_cap")

    def test_settings_for_another_strategy_are_refused(self):
        self.account(values={LIVE_VALUES: {"strategy": "momentum_rotation", "params": {}}})
        self.assert_refused(r"is for 'momentum_rotation', not tester")

    def test_the_live_settings_are_the_accepted_ones(self):
        self.live_settings(top_n=1)
        self.ok()
        self.assertEqual([a["ticker"] for a in self.signals()["actions"]], ["ABC"])


class RunTime(LiveEnv):
    """The digest says how long the run took against the 5-minute budget (design: signals within 5 minutes)."""

    def test_a_run_within_the_budget_says_so_and_keeps_its_seconds(self):
        report = self.ok()
        self.assertIn(f"Run time: {report.block['runSeconds']:.1f}s, within the 5-minute budget", report.lines)

    def test_a_carried_index_close_is_named_in_the_mail(self):
        self.assertNotIn("Index gaps", "\n".join(self.ok().lines))
        self.index(days=[d for d in self.days if d != THURSDAY])
        self.assertIn(f"Index gaps: NIFTY 50 had no close on {THURSDAY}; the previous close was used, as a backtest does", self.ok(force=True).lines)

    def test_a_run_over_the_budget_says_so_and_still_writes_its_signals(self):
        with patch.object(run, "monotonic", side_effect=[0.0, run.RUN_BUDGET_S + 12.0]):
            report = self.ok()
        self.assertEqual(report.block["runSeconds"], run.RUN_BUDGET_S + 12.0)
        self.assertIn("Run time: 312.0s, over the 5-minute budget (the signals are written)", report.lines)
        self.assertIsNotNone(self.signals())

    def test_a_run_that_writes_no_signals_reports_no_run_time(self):
        self.ok()
        report = self.run_risk()  # the day is done: nothing new
        self.assertNotIn("runSeconds", report.block)
        self.assertFalse([line for line in report.lines if line.startswith("Run time")])


class DailyReport(LiveEnv):
    """Each run writes one HTML page (app.adapters.page) from the day's signal files: the trail of every stock with the risk
    manager's verdict, the checks and the step durations (design S12; Deba, Dec 24: "Own renderer, rule exception")."""

    def test_a_run_writes_the_days_report_with_the_trail_and_verdicts(self):
        self.flows([("2026-01-01", "OPENING", 700000 - 2500)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        self.surveillance(t2t=["XYZ"])
        self.live_settings(top_n=3)
        report = self.ok()
        sig = self.signals()
        self.assertEqual(report.block["reportFile"], f"reports/report_{sig['asOf']}.html")
        page = (self.risk / report.block["reportFile"]).read_text(encoding="utf-8")
        self.assertIn(f"Report: reports/report_{sig['asOf']}.html", report.lines)
        self.assertIn("BUY REFUSED (RISK_OVERRIDE)", page)  # the risk manager's verdict beside the strategy's order
        self.assertIn("SELL RISK_SELL", page)
        for row in sig["trail"]:
            self.assertIn(f"<td>{row['ticker']}</td>", page)
        for name in sig["durations"]:
            self.assertIn(f"<td>{name}</td>", page)
        self.assertIn("within", report.lines[-2])  # the run time line, then the report line

    def test_a_report_that_cannot_be_written_never_stops_the_run(self):
        with patch.object(run.daily_report, "write", side_effect=OSError("disk full")):
            report = self.ok()
        self.assertIsNotNone(self.signals())
        self.assertNotIn("reportFile", report.block)
        self.assertIn("Report: NOT written (OSError); the signal files hold the same trail", report.lines)

    def test_an_unexpected_error_in_the_page_never_stops_the_run_either(self):
        with patch.object(run.daily_report, "write", side_effect=AttributeError("odd value")):
            report = self.ok()
        self.assertIsNotNone(self.signals())
        self.assertIn("Report: NOT written (AttributeError); the signal files hold the same trail", report.lines)


class Review(LiveEnv):
    def t2t_holding(self):
        """XYZ held (10 shares) and picked again, on the day's T2T list: the strategy tops it up, the risk manager sells it."""
        self.flows([("2026-01-01", "OPENING", 700000 - 2500)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        self.surveillance(t2t=["XYZ"])
        self.live_settings(top_n=3)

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
        intents = self.intents()
        kept = [v for v in sig["verdicts"] if v["status"] in ("APPROVED", "TRIMMED", "RISK_SELL")]
        self.assertEqual(sorted((e.get("ticker"), e.get("side"), e.get("qty"), e.get("reason")) for e in intents),
                         sorted((v["ticker"], v["side"], v["qtyOut"], v["reason"]) for v in kept))
        self.assertEqual(len(intents), len(sig["actions"]))
        self.assertIn(("XYZ", "SELL", 10, "RISK_SURVEILLANCE"), [(e.get("ticker"), e.get("side"), e.get("qty"), e.get("reason")) for e in intents])

    def test_the_review_is_stored_in_the_risk_home(self):
        self.ok()
        stored = {p: (d, r) for p, d, r in self.reviews()}
        self.assertEqual(sorted(stored), ["live", "shadow"])  # the shadow is reviewed under the same account
        self.assertEqual(stored["live"][0], FRIDAY)
        self.assertEqual(stored["live"][1]["verdicts"], self.signals()["verdicts"])

    def test_a_halted_account_writes_a_signal_with_no_buys_and_no_risk_sells(self):
        self.t2t_holding()
        self.account(tradingState="halted", values={LIVE_VALUES: settings(top_n=3)})
        self.ok()
        sig = self.signals()
        self.assertEqual((sig["actions"], sig["riskSells"], sig["limits"]["tradingState"]), ([], [], "halted"))
        self.assertEqual({(v["status"], v["rule"]) for v in sig["verdicts"]}, {("REFUSED", "TRADING_STATE")})
        self.assertEqual(self.intents(), [])
        self.assertEqual(len(self.nav_rows()), 1)  # the day is still valued

    def test_sells_only_refuses_the_buys_and_keeps_the_sells(self):
        self.t2t_holding()
        self.account(tradingState="sellsOnly", values={LIVE_VALUES: settings(top_n=3)})
        self.ok()
        self.assertEqual([(a["ticker"], a["side"]) for a in self.signals()["actions"]], [("XYZ", "SELL")])

    def test_the_recorded_nav_is_the_reviews_nav(self):
        """One NAV figure a day: the record's Valued row is the facts' NAV the drawdown cap ran on."""
        self.flows([("2026-01-01", "OPENING", 700000), ("2026-09-20", "DEPOSIT", 12345.67)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        self.ok()
        (valued,) = self.nav_rows().itertuples()
        facts = risk_api.facts_for("live", FRIDAY, {}, account=risk_api.accepted().account,
                                   md=self.md)
        self.assertAlmostEqual(facts.nav, valued.nav, places=2)
        self.assertEqual(self.signals()["nav"]["navInr"], valued.nav)
        self.assertEqual(valued.active_regime, "BULL")  # the strategy's reported regime (its facts), in the record

    def test_two_nav_figures_stop_the_run(self):
        real = risk_api.facts_for

        def off(*a, **kw):
            f = real(*a, **kw)
            return dataclasses.replace(f, nav=f.nav + 1.0)

        with patch.object(run.risk_api, "facts_for", off), self.assertRaisesRegex(ValueError, "two NAV figures"):
            self.run_risk()
        self.assertEqual(len(self.nav_rows()), 0)
        self.assertIsNone(self.memory())

    def test_a_held_name_in_debas_own_part_is_not_reviewed_sold_or_valued(self):
        """The record's own part (PR 37): shown as untracked, never reviewed or sold by the risk manager, outside the strategy NAV."""
        self.ledger_status(untracked=["XYZ"])
        self.surveillance(t2t=["XYZ"])
        self.live_settings(top_n=0)
        self.ok()
        sig = self.signals()
        self.assertNotIn("XYZ", [v["ticker"] for v in sig["verdicts"]])
        self.assertNotIn("XYZ", [a["ticker"] for a in sig["actions"]])
        self.assertEqual((sig["riskSells"], sig["untracked"]), ([], ["XYZ"]))
        self.assertNotIn("XYZ", [p["ticker"] for p in sig["positions"]])
        self.assertEqual((sig["nav"]["navInr"], self.nav_rows().nav.iloc[-1]), (700000.0, 700000.0))

    def test_a_held_name_with_no_price_on_the_run_day_is_valued_at_its_last_close_in_both_navs(self):
        """XYZ and ABC held, XYZ's last row the day before: the run and the facts both value it at its last close, so the two NAV figures
        are one (a difference would stop the run with nothing written: test_two_nav_figures_stop_the_run)."""
        self.cfg["gate"]["maxMissingShare"] = 0.5
        self.flows([("2026-01-01", "OPENING", 700000 - 5000)])
        self.book([("XYZ", 10, 250.0, "2026-06-01"), ("ABC", 10, 250.0, "2026-06-01")])
        self.price("XYZ", days=self.days_to(THURSDAY))
        self.price("ABC")
        self.ok()
        sig = self.signals()
        self.assertIn("NO_ROW:XYZ", sig["warnings"])
        (valued,) = self.nav_rows().itertuples()
        self.assertEqual((sig["nav"]["navInr"], sig["nav"]["positionsValueInr"], valued.nav), (700000.0, 5000.0, 700000.0))

    def sessions_seen(self) -> list:
        """A patch recording, per session, (portfolio, the room the strategy is given, its mode, its NAV, the strategy's process)."""
        seen = []
        real = StrategyProcess.session

        def session(process, day, *a):
            seen.append((day.portfolio, day.limits, day.mode, day.nav, process))
            return real(process, day, *a)

        return seen, patch.object(StrategyProcess, "session", session)

    def test_with_nothing_held_the_room_the_strategy_sees_is_the_reviews(self):
        """No holdings, so no stops: the room before the session and the review's are one."""
        seen, patched = self.sessions_seen()
        with patched:
            self.ok()
        live = next(s for s in seen if s[0] == "live")
        lim = self.signals()["limits"]
        self.assertEqual((live[1].base_inr, live[1].heat_room_inr), (lim["baseInr"], lim["heatRoomInr"]))
        self.assertEqual((live[2], live[3]), ("live", 700000.0))
        self.assertEqual(sorted(s[2] for s in seen), ["live", "shadow"])
        self.assertIsNot(live[4], next(s[4] for s in seen if s[0] == "shadow"))  # its own process: nothing kept passes between them

    def test_the_room_uses_yesterdays_stops_and_the_review_todays(self):
        """Thursday buys ABC and DEF with stops 10% under the close. On Friday the settings put the stops 30% under: the room the
        strategy sees before its session prices the heat on Thursday's stops (its memory), the review on Friday's."""
        now = self.set_day(THURSDAY)
        self.surveillance(day=THURSDAY)
        self.ok(now=now)
        bought = {a["ticker"]: a for a in self.signals(THURSDAY)["actions"]}
        self.fills([(FRIDAY, t, "BUY", a["qty"], 250.0) for t, a in bought.items()])
        self.live_settings(stop_pct=0.3, top_n=0)
        now = self.set_day(FRIDAY)
        self.surveillance()
        seen, patched = self.sessions_seen()
        with patched:
            self.ok(now=now)
        before = self.memory()["stopsBefore"]
        self.assertEqual(set(before), set(bought))
        room = next(s[1] for s in seen if s[0] == "live")
        heat_before = sum(bought[t]["qty"] * (250.0 - before[t]) for t in bought)  # every close is 250
        self.assertAlmostEqual(room.heat_room_inr, 0.12 * room.base_inr - heat_before, places=2)
        review = self.signals()["limits"]
        self.assertLess(review["heatRoomInr"], room.heat_room_inr)  # today's lower stops: more heat in use, less room

    def test_a_session_that_hangs_is_stopped_and_the_run_goes_on(self):
        """A live session that never returns is stopped at the limit: that day's strategy check fails (no strategy orders, the risk
        sells still go out), and the shadow and the rest of the run go on. The process it ran in, and one it started, are ended."""
        pids = self.root / "pids"
        pids.touch()
        if sys.platform == "win32":  # the strategy's process runs at the low integrity level: only a file of that level lets it write
            subprocess.run(["icacls", str(pids), "/setintegritylevel", "L"], check=True, capture_output=True)
        self.score(f"""
            if ctx.mode == "live":
                import os, subprocess, sys, time
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
                open({str(pids)!r}, "w").write(f"{{os.getpid()}} {{child.pid}}")
                time.sleep(600)
        """)
        with patch.object(run, "SESSION_LIMIT_S", 15):
            report = self.run_risk()
        sig = self.signals()
        self.assertEqual((report.status(), sig["status"], sig["strategyCheck"]["check"]), ("partial", "check_failed", "SESSION_ERROR"))
        self.assertEqual(sig["strategyCheck"]["detail"], "the session ran past its 15-second limit and was stopped")
        self.assertIn("STATE_NEW", sig["warnings"])
        self.assertEqual(self.shadow_signals()["status"], "ok")
        end = time.monotonic() + 30
        while any(fileio._running(int(p)) for p in pids.read_text().split()):
            self.assertLess(time.monotonic(), end, "a stopped strategy's process still runs")
            time.sleep(0.1)

    def test_a_strategy_that_ends_its_process_or_raises_a_keyboard_interrupt_is_its_own_failed_day(self):
        """N02: os._exit ended the whole daily run; the risk sells of the day went with it."""
        self.t2t_holding()
        for code, detail in (("__import__('os')._exit(0)", "the session ended with its process (exit code 0), most likely by the strategy's code "
                                                           "(os._exit or a crash)"),
                             ("raise KeyboardInterrupt", "KeyboardInterrupt raised by the strategy")):
            with self.subTest(code):
                self.score(f"if ctx.mode == 'live':\n    {code}", top_n=3)
                report = self.run_risk(force=True)
                self.assertEqual((report.status(), self.signals()["strategyCheck"]["detail"]), ("partial", detail))
                self.assertEqual([(a["ticker"], a["reason"]) for a in self.signals()["actions"]], [("XYZ", "RISK_SURVEILLANCE")])
                self.assertEqual(self.shadow_signals()["status"], "ok")

    def test_an_unreadable_shadow_signal_file_is_named_and_the_run_is_partial(self):
        """Thursday's shadow signal file is damaged before Friday's run: its orders would silently never fill, so the shadow fails
        naming the file, the run is partial, and the live signals are written."""
        now = self.set_day(THURSDAY)
        self.surveillance(day=THURSDAY)
        self.ok(now=now)
        damaged = self.risk / "shadow" / "signals" / f"signals_{THURSDAY}.json"
        damaged.write_text('{"asOf": "2026-09-24", "actions": [', encoding="utf-8")
        now = self.set_day(FRIDAY)
        self.surveillance()
        report = self.run_risk(now=now)
        self.assertEqual((report.status(), self.signals()["status"]), ("partial", "ok"))
        self.assertTrue(any(line.startswith(f"Shadow: FAILED (ValueError: {damaged} cannot be read, so its orders would never be filled")
                            for line in report.lines), report.lines)

    def test_the_memory_and_signal_file_come_after_the_record_so_a_failed_write_is_redone(self):
        """The record first, then the memory, then the signal file (its presence marks the day done). A failure after the record
        leaves no signal file, so the next attempt runs the day again: the record's entries are replaced, and the memory starts
        from where the day started."""
        with patch.object(run.sdk.StateStore, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.run_risk()
        self.assertIsNone(self.signals())
        self.assertEqual(len(self.intents()), 2)  # the record was written first
        with patch.object(run, "write_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.run_risk()
        self.assertIsNone(self.signals())
        self.assertEqual(self.memory()["after"], {"runs": 1})
        self.ok()
        self.assertEqual((len(self.intents()), len(self.nav_rows())), (2, 1))  # each rerun replaced the day's entries
        self.assertEqual((self.memory()["before"], self.memory()["after"]), ({}, {"runs": 1}))  # from the day's start each time

    def test_a_failing_shadow_leaves_the_live_run_done(self):
        real = run.run_day

        def day(env, plan, *a, **kw):
            if plan.portfolio == record.SHADOW:
                raise KeyError("x")
            return real(env, plan, *a, **kw)

        with patch.object(run, "run_day", day):
            report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        self.assertEqual(self.signals()["status"], "ok")
        self.assertIn("Shadow: FAILED (KeyError; see the log); the live signals are written", report.lines)
        self.assertTrue(self.run_risk().quiet)  # the live day is done

    def test_the_first_run_says_the_strategy_starts_without_memory(self):
        self.ok()
        self.assertIn("STATE_NEW", self.signals()["warnings"])
        self.run_risk(force=True)
        self.assertNotIn("STATE_NEW", self.signals()["warnings"])


class StrategyApart(LiveEnv):
    """N05: a strategy's code runs in a process of its own, so what it changes in memory reaches no review, signal file or record."""

    def test_a_strategy_finds_nothing_of_the_run_in_its_process(self):
        """Its score found the Account with gc.get_objects() and raised the caps, set its holdings to 0 and replaced functions of the
        run: each reached the verdicts, the file or the record when it ran in the run's process."""
        self.flows([("2026-01-01", "OPENING", 700000 - 2500)])
        self.book([("XYZ", 10, 250.0, "2026-06-01")])
        paper = [{"strategy": "other", "pin": "1.0.x", "values": "values/other.json", "startCapitalInr": 500000}]
        self.other_strategy()
        self.account(paper=paper)
        self.ok()
        keys = ("actions", "verdicts", "limits", "exposure", "nav", "positions", "untracked")
        want = [{k: sig[k] for k in keys} for sig in (self.signals(), self.shadow_signals(), self.paper_signals("other.other"))]
        self.assertTrue(any(v["status"] == "TRIMMED" for v in want[0]["verdicts"]))
        self.assertTrue(want[0]["positions"][0]["qty"])
        self.score("""
            import gc, os, sys, threading, time
            found = [type(o).__name__ for o in gc.get_objects() if type(o).__name__ in ("Account", "Book", "Portfolio", "LiveMarket")]
            for h in ctx.holdings:
                object.__setattr__(h, "qty", 0)
            import risk.core.manager
            risk.core.manager.review = None
            threading.Thread(target=time.sleep, args=(600,)).start()
            homes = [k for k in os.environ if k.startswith(("RISK_", "PORTFOLIO_", "MARKETDATA_", "ANGEL_", "SMTP_", "ENGINE_", "GITHUB_", "AWS_"))]
            print("a print is no message")
            ctx.warn(f"SEES:{found}{homes}{'app.services.run' in sys.modules}")
        """)
        self.account(paper=paper)
        with patch.dict(os.environ, {"SMTP_PASSWORD": "x", "ANGEL_PIN": "x", "GITHUB_TOKEN": "x", "AWS_SECRET_ACCESS_KEY": "x", "ENGINE_HOME": "x"}):
            self.ok(force=True)  # an allowlist: a secret the run never heard of is not passed on either
        self.assertIn("SEES:[][]False", self.signals()["warnings"])
        self.assertEqual([{k: sig[k] for k in keys} for sig in (self.signals(), self.shadow_signals(), self.paper_signals("other.other"))], want)

    def test_a_strategy_that_writes_its_own_answer_to_the_run_gets_only_what_the_review_allows(self):
        """The pipe is the strategy's: an answer it makes up is no decision (a failed check) or is reviewed as any other."""
        self.score("""
            if ctx.mode == "live":
                import json, time
                pipe = ctx._market._pipe
                pipe.sink.write(b"\\xff" * 64)
                pipe.sink.flush()
                time.sleep(600)
        """)
        report = self.run_risk()
        self.assertEqual((report.status(), self.signals()["status"]), ("partial", "check_failed"))
        self.assertIn("SESSION_ERROR", self.signals()["strategyCheck"]["check"])
        self.assertEqual((self.signals()["actions"], self.shadow_signals()["status"]), ([], "ok"))

    def test_an_account_accepted_again_during_the_run_stops_that_portfolio(self):
        """The review never runs under limits other than the ones the run started with."""
        self.account()
        real = StrategyProcess.session

        def accept_meanwhile(*a):
            self.account(maxInvestedPct=0.5)
            return real(*a)

        with patch.object(StrategyProcess, "session", accept_meanwhile), \
                self.assertRaisesRegex(ValueError, "live: the accepted account changed during the run"):
            self.run_risk()
        self.assertIsNone(self.signals())


class FailedChecks(Review):
    """A session whose check fails: no strategy orders, the risk sells still go out, the mail and the signal name the check."""

    def test_a_failed_section_places_no_strategy_orders_and_the_risk_sell_still_goes_out(self):
        self.t2t_holding()
        self.live_settings(top_n=3, fail=True)
        report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        sig = self.signals()
        self.assertEqual(sig["status"], "check_failed")
        self.assertTrue(self.run_risk().quiet)  # the day is done: a rerun needs --force
        self.assertEqual([(a["ticker"], a["side"], a["reason"]) for a in sig["actions"]], [("XYZ", "SELL", "RISK_SURVEILLANCE")])
        self.assertEqual(sig["strategyCheck"]["check"], "SECTION_ERROR")
        self.assertIn("tester was told to fail", sig["strategyCheck"]["detail"])
        self.assertIn("CHECK_FAILED:SECTION_ERROR", sig["warnings"])
        self.assertIsNone(sig["plan"])
        self.assertFalse(sig["checks"][-1]["passed"])
        self.assertTrue(any(line.startswith("Strategy tester.tester_daily 1.0.0: CHECK FAILED SECTION_ERROR") for line in report.lines))
        self.assertEqual(len(self.nav_rows()), 1)  # the day is valued and recorded
        self.assertEqual(self.memory()["after"], {})  # the memory is as it was before the failed session

    def test_a_memory_that_cannot_be_saved_still_sends_the_risk_sells(self):
        """D01: a numpy number put into a stored object of ctx.state in place stopped the run at the save: exit 1 and no signal file."""
        self.t2t_holding()
        self.live_settings(top_n=3, spoil=True)
        report = self.run_risk()
        sig = self.signals()
        self.assertEqual((report.status(), sig["status"]), ("partial", "check_failed"))
        self.assertEqual([(a["ticker"], a["side"], a["reason"]) for a in sig["actions"]], [("XYZ", "SELL", "RISK_SURVEILLANCE")])
        self.assertEqual(sig["strategyCheck"]["detail"], "memory (ctx.state): state.seen.n: int64 is not plain JSON (text, numbers, bools, None, "
                                                         "lists, objects)")
        self.assertEqual(self.memory()["after"], {})

    def test_orders_at_the_close_fail_the_daily_run(self):
        self.live_settings(at_close=True)
        report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        self.assertEqual(self.signals()["strategyCheck"]["check"], "CLOSE_NOT_LIVE")
        self.assertEqual(self.signals()["actions"], [])

    def test_a_day_without_a_rebalance_runs_the_exits_and_the_review_only(self):
        self.t2t_holding()
        self.live_settings(top_n=3, rebalance="never")
        report = self.ok()
        sig = self.signals()
        self.assertIs(sig["plan"]["rebalance"], False)
        self.assertEqual([(a["ticker"], a["reason"]) for a in sig["actions"]], [("XYZ", "RISK_SURVEILLANCE")])
        self.assertTrue(any(line.startswith("Risk sells: XYZ 10 RISK_SURVEILLANCE") for line in report.lines))
        with record.open_record() as live:
            self.assertIs(next(iter(live.book().valuations.values())).get("rebalance"), False)


class GoLive(LiveEnv):
    def live_strategy(self):
        with record.open_record() as live:
            return live.live_strategy(), [e for e in live.events() if e.kind == "GoLive"]

    def live(self, strategy="tester", since="2026-09-21", values=LIVE_VALUES):
        return {"strategy": strategy, "pin": "1.0.x", "values": values, "since": since}

    def test_the_run_records_the_go_live_once_by_strategy_and_settings(self):
        self.account(live=self.live())
        report = self.ok()
        self.assertIn("Go-live recorded: tester.tester_daily 1.0.0 from 2026-09-21", "\n".join(report.lines))
        self.run_risk(force=True)
        now, events = self.live_strategy()
        self.assertEqual(now, {"strategy": "tester.tester_daily", "version": "1.0.0", "since": "2026-09-21"})
        self.assertEqual(len(events), 1)

    def test_an_entry_without_since_goes_live_on_the_run_day(self):
        self.ok()
        self.assertEqual(self.live_strategy()[0]["since"], FRIDAY)

    def test_a_since_after_the_run_day_stops_the_run_before_anything_is_written(self):
        self.account(live=self.live(since="2026-09-28"))
        report = self.run_risk()
        self.assertEqual(report.status(), "failed")
        self.assertIn("live.since 2026-09-28 is after the run day 2026-09-25", "\n".join(report.lines))
        self.assertFalse((self.risk / "signals").exists())
        self.assertEqual(len(self.nav_rows()), 0)
        self.assertEqual(self.live_strategy(), (None, []))

    def test_new_settings_for_the_same_strategy_are_a_new_go_live(self):
        self.account(live=self.live())
        self.ok()
        self.account(live=self.live(values="values/tester_weekly.json", since="2026-09-24"),
                     values={"values/tester_weekly.json": settings(top_n=1)})
        report = self.ok(force=True)
        _, events = self.live_strategy()
        self.assertEqual([(e.day, e.get("strategy")) for e in events],
                         [("2026-09-21", "tester.tester_daily"), ("2026-09-24", "tester.tester_weekly")])
        self.assertIn("Go-live recorded: tester.tester_weekly 1.0.0 from 2026-09-24", report.lines)

    def test_a_strategy_switched_away_and_back_with_since_unchanged_goes_live_again_on_the_run_day(self):
        self.other_strategy()
        self.account(live=self.live())
        self.ok()
        self.account(live=self.live("other", "2026-09-24", "values/other.json"), values={"values/other.json": {"strategy": "other", "params": {}}})
        self.ok(force=True)
        self.account(live=self.live())  # back to tester, its since still 21 Sep
        report = self.ok(force=True)
        now, events = self.live_strategy()
        self.assertEqual([(e.day, e.get("strategy")) for e in events],
                         [("2026-09-21", "tester.tester_daily"), ("2026-09-24", "other.other"), (FRIDAY, "tester.tester_daily")])
        self.assertEqual(now, {"strategy": "tester.tester_daily", "version": "1.0.0", "since": FRIDAY})
        self.assertTrue(any("since 2026-09-21 is not after the recorded go-live of other.other 1.0.0 on 2026-09-24" in line
                            for line in report.lines))
        self.assertIn("STATE_RESET:other.other", self.signals()["warnings"])  # the live portfolio's memory was other's: tester starts fresh

    def test_a_version_bump_with_the_old_since_goes_live_on_the_run_day(self):
        self.account(live=self.live())
        self.ok()
        self.set_tester_version("1.0.1")
        self.account(live=self.live())
        self.ok(force=True)
        _, events = self.live_strategy()
        self.assertEqual([(e.day, e.get("version")) for e in events], [("2026-09-21", "1.0.0"), (FRIDAY, "1.0.1")])
        self.assertEqual(self.signals()["strategy"]["version"], "1.0.1")

    def test_a_later_since_for_a_new_version_is_used(self):
        self.account(live=self.live())
        self.ok()
        self.set_tester_version("1.0.1")
        self.account(live=self.live(since="2026-09-23"))
        self.ok(force=True)
        self.assertEqual(self.live_strategy()[0], {"strategy": "tester.tester_daily", "version": "1.0.1", "since": "2026-09-23"})


class Paper(LiveEnv):
    """A paper entry running the live strategy with other settings (Deba's design: regime_weekly live, vol_adjusted_monthly on paper)."""

    PAPER = {"strategy": "tester", "pin": "1.0.x", "values": "values/tester_monthly.json", "startCapitalInr": 100000}
    PORTFOLIO = "paper-tester.tester_monthly"

    def setUp(self):
        super().setUp()
        self.account(paper=[self.PAPER], values={"values/tester_monthly.json": settings(top_n=1)})

    def finished_day(self) -> tuple[dict, dict, dict, list, int]:
        """(live, shadow and paper signals, the live intents, the live NAV rows) after the run of the day finished: the page and the
        finished file are written, and the next run of the day is quiet."""
        self.assertTrue((self.risk / "reports" / f"report_{self.asof}.html").exists())
        live, shadow_sig, paper = self.signals(), self.shadow_signals(), self.paper_signals("tester.tester_monthly")
        finished = read_json_or_none(self.risk / "signals" / f"finished_{self.asof}.json")
        self.assertEqual((finished["runId"], finished["liveSha256"]), (live["runId"], run.sha256_of(self.risk / "signals" / f"signals_{self.asof}.json")))
        out = (live, shadow_sig, paper, self.intents(), len(self.nav_rows()))
        self.assertTrue(self.run_risk().quiet)
        return out

    def killed_at(self, target: str, when) -> object:  # noqa: ANN001 - a predicate on the call's arguments
        """The run stopped (as if killed) at the first call of run.<target> that when(*args) picks, and the run of the day again."""
        real = getattr(run, target)

        def stop(*a, **kw):
            if when(*a):
                raise Killed
            return real(*a, **kw)

        with patch.object(run, target, stop), self.assertRaises(Killed):
            self.run_risk()
        return self.ok()

    def test_a_run_killed_before_the_live_signal_file_is_run_again_in_full(self):
        """The record and the memory are written, the live signal file is not: the next run does the whole day once."""
        self.killed_at("write_json", lambda path, *a: path == self.risk / "signals" / f"signals_{self.asof}.json")
        live, shadow_sig, paper, intents, navs = self.finished_day()
        self.assertEqual((navs, len(intents)), (1, len([a for a in live["actions"] if a["side"] == "BUY"])))
        self.assertIsNotNone(shadow_sig)
        self.assertIsNotNone(paper)

    def test_a_run_killed_after_the_live_signal_file_keeps_it_and_does_the_rest(self):
        report = self.killed_at("run_shadow", lambda *a: True)
        self.assert_resumed(report)
        self.assertNotIn("Shadow: written by the earlier run", report.lines)

    def test_a_run_killed_after_the_shadow_keeps_both_and_does_the_paper_entry(self):
        report = self.killed_at("run_paper", lambda *a: True)
        self.assert_resumed(report)
        self.assertIn("Shadow: written by the earlier run", report.lines)

    def assert_resumed(self, report):  # noqa: ANN001 - the second run's Report
        first = self.signals()
        intents, navs = self.intents(), len(self.nav_rows())
        self.assertIn(f"Resumed: run {first['runId']} wrote the live signals and stopped before it finished; the parts it left are done now",
                      report.lines)
        live, shadow_sig, paper, intents_after, navs_after = self.finished_day()
        self.assertEqual(live, first)  # the live signal file is the earlier run's, untouched
        self.assertEqual((len(intents_after), navs_after), (len(intents), navs))
        self.assertIsNotNone(shadow_sig)
        self.assertEqual(paper["portfolio"], self.PORTFOLIO)

    def test_a_forced_rerun_killed_after_the_live_signal_file_is_finished_by_the_next_run(self):
        self.ok()
        with patch.object(run, "run_shadow", side_effect=Killed), self.assertRaises(Killed):
            self.run_risk(force=True)
        self.assert_resumed(self.ok())

    def test_force_reruns_a_finished_day_in_full(self):
        self.ok()
        first = self.signals()["generatedAt"]
        report = self.ok(force=True)
        self.assertGreaterEqual(self.signals()["generatedAt"], first)
        self.assertFalse(any(line.startswith("Resumed:") for line in report.lines))
        self.finished_day()

    def test_the_paper_portfolio_is_opened_with_its_start_capital_on_the_first_run(self):
        report = self.ok()
        with record.open_record(self.PORTFOLIO) as paper:
            book = paper.book()
            opens = [e for e in paper.events() if e.key == "OPEN"]
        self.assertEqual([(e.day, e.get("amount")) for e in opens], [(FRIDAY, 100000.0)])
        self.assertEqual(book.cash, 100000.0)
        sig = self.paper_signals("tester.tester_monthly")
        self.assertEqual((sig["schemaVersion"], sig["nav"]["navInr"], sig["limits"]["baseInr"], sig["portfolio"], sig["mode"]),
                         (3, 100000.0, 100000.0, self.PORTFOLIO, "paper"))
        self.assertEqual(sig["strategy"]["label"], "tester.tester_monthly")
        self.assertIn("PAPER_STARTED:100000", sig["warnings"])
        self.assertTrue(any(line.startswith("Paper tester.tester_monthly 1.0.0: NAV Rs 100,000") for line in report.lines))
        self.assertIn(self.PORTFOLIO, [p for p, _, _ in self.reviews()])
        self.ok(force=True)
        with record.open_record(self.PORTFOLIO) as paper:
            self.assertEqual(len([e for e in paper.events() if e.key == "OPEN"]), 1)

    def test_a_changed_start_capital_is_named_and_the_opening_amount_kept(self):
        self.ok()
        self.account(paper=[self.PAPER | {"startCapitalInr": 250000}], values={"values/tester_monthly.json": settings(top_n=1)})
        report = self.ok(force=True)
        self.assertIn("Paper tester.tester_monthly: startCapitalInr is 250,000 in account.json, but the portfolio was opened with 100,000 "
                      "and keeps it (a new start capital needs a new paper entry)", report.lines)
        self.assertIn("PAPER_START_CAPITAL_CHANGED:250000", self.paper_signals("tester.tester_monthly")["warnings"])
        with record.open_record(self.PORTFOLIO) as paper:
            self.assertEqual([e.get("amount") for e in paper.events() if e.key == "OPEN"], [100000.0])

    def test_paper_buys_follow_its_own_settings_sized_and_reviewed_on_its_own_capital(self):
        self.ok()
        sig = self.paper_signals("tester.tester_monthly")
        self.assertEqual([a["ticker"] for a in sig["actions"]], ["ABC"])  # top_n 1, where the live entry buys 2
        self.assertEqual([a["ticker"] for a in self.signals()["actions"]], ["ABC", "DEF"])
        self.assertLessEqual(sig["actions"][0]["notionalInr"], 0.06 * 100000)  # the SmallCap name cap on Rs 1 lakh, not on the live NAV
        with record.open_record(self.PORTFOLIO) as paper:
            intents = list(paper.book().intents.values())
        self.assertEqual(({e.source for e in intents}, len(intents)), ({"SIMULATED"}, 1))
        self.assertEqual(self.memory(self.PORTFOLIO)["after"], {"runs": 1})  # its own memory

    def test_the_paper_signals_fill_at_the_next_open(self):
        self.ok()
        buys = {a["ticker"]: a["qty"] for a in self.paper_signals("tester.tester_monthly")["actions"] if a["side"] == "BUY"}
        monday = "2026-09-28"
        for t in ("ABC", "DEF", "XYZ"):
            self.price(t, days=self.days + [monday])
        self.index(days=self.days + [monday])
        now = self.set_day(monday)
        self.surveillance(day=monday)
        self.ok(now=now)
        with record.open_record(self.PORTFOLIO) as paper:
            held = {t: p.qty for t, p in paper.book().positions("strategy").items()}
        self.assertEqual(held, buys)

    def test_a_paper_check_that_fails_marks_the_run_partial_and_names_the_check(self):
        self.account(paper=[self.PAPER], values={"values/tester_monthly.json": settings(fail=True)})
        report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        self.assertIsNone(self.signals()["strategyCheck"])  # the live entry ran
        self.assertEqual(self.paper_signals("tester.tester_monthly")["strategyCheck"]["check"], "SECTION_ERROR")
        self.assertTrue(any("Strategy paper tester.tester_monthly: CHECK FAILED SECTION_ERROR" in line for line in report.lines))

    def assert_paper_failure_leaves_the_live_run_done(self, error: Exception, line: str):
        """Any error of a paper entry: the live signal and record are written before it, the run is partial and names the paper
        entry and the error type, and a rerun of the day is a no-op."""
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

    def test_a_paper_entry_refused_by_the_risk_manager_leaves_the_live_run_done(self):
        self.assert_paper_failure_leaves_the_live_run_done(Refused("not allowed"), "Paper tester.tester_monthly: FAILED (Refused: not allowed)")

    def test_a_paper_entry_with_an_unexpected_error_leaves_the_live_run_done(self):
        self.assert_paper_failure_leaves_the_live_run_done(RuntimeError("secret-ish text"),
                                                           "Paper tester.tester_monthly: FAILED (RuntimeError; see the log)")

    def test_one_failing_paper_entry_does_not_stop_the_next(self):
        self.other_strategy()
        self.account(paper=[self.PAPER, {"strategy": "other", "pin": "1.0.x", "values": "values/other.json", "startCapitalInr": 200000}],
                     values={"values/tester_monthly.json": settings(top_n=1), "values/other.json": {"strategy": "other", "params": {}}})
        real = run.run_paper

        def paper(env, plan, *a, **kw):
            if plan.ref.strategy == "tester":
                raise KeyError("x")
            return real(env, plan, *a, **kw)

        with patch.object(run, "run_paper", paper):
            report = self.run_risk()
        self.assertEqual(report.status(), "partial")
        self.assertIn("Paper tester.tester_monthly: FAILED (KeyError; see the log)", "\n".join(report.lines))
        self.assertTrue(any(line.startswith("Paper other.other 1.0.0: NAV Rs 200,000") for line in report.lines))

    def test_the_paper_go_live_is_recorded_once_on_its_first_run_day(self):
        report = self.ok()
        self.assertIn("Paper tester.tester_monthly go-live recorded: tester.tester_monthly 1.0.0 from 2026-09-25", report.lines)
        self.ok(force=True)
        with record.open_record(self.PORTFOLIO) as paper:
            self.assertEqual(paper.live_strategy(), {"strategy": "tester.tester_monthly", "version": "1.0.0", "since": FRIDAY})
            self.assertEqual(len([e for e in paper.events() if e.kind == "GoLive"]), 1)

    def test_a_paper_since_after_the_run_day_stops_the_run(self):
        self.account(paper=[self.PAPER | {"since": "2026-10-01"}], values={"values/tester_monthly.json": settings(top_n=1)})
        report = self.run_risk()
        self.assertEqual(report.status(), "failed")
        self.assertIn("paper[0].since 2026-10-01 is after the run day", "\n".join(report.lines))
        self.assertFalse((self.risk / "signals").exists())


def test_the_digest_lists_a_sell_merged_into_a_risk_sell():
    sig = {"verdicts": [{"ticker": "AAA", "side": "SELL", "status": "RISK_SELL", "rule": "RISK_DRAWDOWN", "qtyIn": 1500, "qtyOut": 1500},
                        {"ticker": "AAA", "side": "SELL", "status": "MERGED", "rule": "MERGED_INTO_RISK_SELL", "qtyIn": 1000, "qtyOut": 0}],
           "limits": {"tradingState": "active", "investedCapPct": 0.5}, "account": {"version": 3}, "ladder": {"maxInvestedPct": 0.5, "flatLocked": False},
           "exposure": {"heatPct": 0.04}, "riskSells": [{"ticker": "AAA", "qty": 1500, "reason": "RISK_DRAWDOWN"}]}
    lines = run.review_lines(sig)
    assert lines[0].startswith("Risk review (account v3, active): MERGED 1, RISK_SELL 1;")
    assert lines[2] == "Refused, trimmed or merged: AAA SELL MERGED MERGED_INTO_RISK_SELL 1000->0"
    locked = sig | {"ladder": {"maxInvestedPct": 0.0, "flatLocked": True}, "limits": sig["limits"] | {"drawdown": {"lockedSince": "2026-09-25"}}}
    assert run.review_lines(locked)[1].startswith("DRAWDOWN_LOCKED since 2026-09-25: ") and not any("DRAWDOWN_LOCKED" in x for x in lines)


def test_the_strategy_lines_say_what_the_session_did():
    base = {"strategyCheck": None, "plan": {"runs": True, "rebalance": False, "ready": True, "reason": ""}, "durations": {"total": 1.25},
            "cashReason": ""}
    assert run.strategy_lines("x 1.0.0", base) == ["Strategy x 1.0.0: ran without a rebalance; session 1.2s"]
    quiet = base | {"plan": {"runs": False, "rebalance": False, "ready": False, "reason": "not its day"}, "cashReason": "regime"}
    assert run.strategy_lines("x 1.0.0", quiet) == ["Strategy x 1.0.0: did not run (its schedule) (not its day); session 1.2s",
                                                    "Strategy x 1.0.0: NOT READY (its warm-up is not over)",
                                                    "Strategy x 1.0.0: holds cash by its own choice: regime"]
