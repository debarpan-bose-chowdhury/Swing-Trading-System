"""The runner and CLI (backtest/run.py) on the synthetic app tree: the holdout lock, overlays, compare, the manifest,
the benchmark choice and the config blocks it validates. Every holdout file here is a temp path; the shipped one must not change."""

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from backtest import config
from backtest import data as bt_data
from backtest import run as runner
from backtest.engine import loop, report
from backtest.engine.holdout import Holdout
from backtest.engine.orders import Decision
from marketdata.core.models import Action
from tests.backtest.helpers import ACCOUNT_DOC, BUCKETS, World, repo_config

REPO = Path(__file__).resolve().parents[3]
SHIPPED_HOLDOUT = REPO / "backtest/holdout.json"
WEEKLY = "momentum_rotation.regime_weekly"  # backtest.json's strategy and settings: the run's label
MONTHLY = "momentum_rotation.vol_adjusted_monthly"
MONTHLY_OVERLAY = "backtest/config/vol_adjusted_monthly.json"


def plain(result: dict) -> dict:
    """The result as written (JSON types), without the wall time."""
    out = json.loads(json.dumps(result, default=str))
    out["manifest"].pop("wallSeconds")
    return out


class Runner(World):
    data_dir = "app/data"

    def setUp(self):
        shipped = SHIPPED_HOLDOUT.read_bytes()
        self.addCleanup(lambda: self.assertEqual(SHIPPED_HOLDOUT.read_bytes(), shipped, "a test wrote the real backtest/holdout.json"))
        super().setUp()  # changes into the temp working directory
        shutil.copytree(REPO / "app/config", "app/config", dirs_exist_ok=True)
        shutil.copytree(REPO / "backtest/config", "backtest/config")  # the compare overlays, at their paths from the repo root
        self.calendar([])
        self.cfg = repo_config()  # today's names: the synthetic tree has no point-in-time layer
        self.cfg["account"] = self.account_file("acct/low_minimum.json", minOrder={"newInr": 3000, "adjustInr": 1500, "newPctOfNav": 0.03,
                                                                                    "adjustPctOfNav": 0.015})
        self.cfg["evaluation"]["holdoutFile"] = "hold/holdout.json"  # relative to the temp working directory
        self.hfile = Path("hold/holdout.json").resolve()
        self.hstart = self.days[560]
        self.pin(self.hfile, self.hstart)
        loader = patch("backtest.config.load", side_effect=lambda *a, **k: copy.deepcopy(self.cfg))
        loader.start()
        self.addCleanup(loader.stop)

    @staticmethod
    def account_file(path: str, **changes) -> str:
        """An account copy at path (inside the temp working directory) with top-level keys replaced; returns the path."""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps({**copy.deepcopy(ACCOUNT_DOC), **changes}), encoding="utf-8")
        return path

    def tri(self, first: int = 0, last: int = 899) -> None:
        """The store's Nifty 50 TRI over days[first] .. days[last] (any earlier one replaced): the price index scaled (an opening
        needs one)."""
        idx = self.frames["^NSEI"]
        idx = idx[(idx.Date >= self.days[first]) & (idx.Date <= self.days[last])]
        self.market.clear("tri").write(tri=pd.DataFrame({"Date": idx.Date, "Close": idx.Close * 1.5}))

    def calendar(self, holidays: list[str]) -> None:
        """The store's trading calendar: 2021-01-01 and these days are holidays."""
        self.market.clear("calendar").write(holidays=["2021-01-01", *holidays])

    def load(self, before: str | None = None):
        """backtest.data.load_pit of the run's config on the store (every row, or cut before `before`)."""
        return bt_data.load_pit(self.market.open(), self.cfg, before)

    @staticmethod
    def pin(path: Path, start: str | None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"start": start, "strategies": {}}))

    def simulate(self, cfg=None, start=None, end=None, **kw) -> dict:
        """A run as run_one makes it: validate, pin, simulate."""
        plan = runner.validate(cfg or self.cfg, start or self.days[400], end, **kw)
        runner.pin(plan)
        return runner.simulate(plan)

    def main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runner.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def runs(self) -> list[Path]:
        return sorted(Path("backtest/data/runs").glob("*.json"))

    def poison_from(self, day: str) -> None:
        """Every stored row dated on or after `day`, prices and index, made absurd (x37 prices, volume 1, index x0.05), written to
        the store over the clean rows."""
        late_rows = []
        for t, df in self.frames.items():
            late = df.Date >= day
            self.assertTrue(late.any(), t)
            bad = df[late].copy()
            if t == "^NSEI":
                bad["Close"] *= 0.05
            else:
                bad[["Open", "High", "Low", "Close", "AdjClose"]] *= 37.0
                bad["Volume"] = 1
            late_rows.append(bad)
        self.market.write(late_rows)


class HoldoutLock(Runner):
    def test_run_without_holdout_never_reads_holdout_dates(self):
        """rows from the holdout start on are poisoned; a locked run is identical, an opened one is not."""
        opened = self.cfg | {"evaluation": {**self.cfg["evaluation"], "holdoutFile": "hold/open.json"}}
        self.pin(Path("hold/open.json"), self.hstart)
        self.tri()  # an opening needs the TRI
        clean = self.simulate()
        clean_open = self.simulate(opened, end=self.days[620], open_holdout=True)
        self.poison_from(self.hstart)
        with patch.object(runner.loop, "run", wraps=runner.loop.run) as engine:
            hit = self.simulate()
        feed = engine.call_args.args[0]  # what the engine was given holds no row on or after the holdout start
        self.assertLess(max(df.Date.iloc[-1] for df in feed.data.series.values()), self.hstart)
        self.assertLess(feed.data.index.Date.iloc[-1], self.hstart)
        hit_open = self.simulate(opened, end=self.days[620], open_holdout=True)
        self.assertEqual(clean["manifest"]["end"], self.days[559])  # the day before the holdout start
        self.assertEqual(plain(clean), plain(hit))  # nav, fills, metrics, warnings, data hash: nothing after the start was read
        self.assertGreater(len(clean["fills"]), 5)
        self.assertNotEqual(clean_open["metrics"], hit_open["metrics"])  # not vacuous: an opened run does read the poisoned rows
        self.assertEqual(clean_open["manifest"]["end"], self.days[620])

    def test_a_split_or_dividend_on_or_after_the_holdout_start_leaves_a_locked_run_unchanged(self):
        """A locked run's prices and dividends are adjusted with the actions known on the day before the holdout start: a split on it
        and a dividend after it, in every stock, change no fill, NAV, dividend credit or data hash. An opened run's prices move."""
        opened = self.cfg | {"evaluation": {**self.cfg["evaluation"], "holdoutFile": "hold/open.json"}}
        self.pin(Path("hold/open.json"), self.hstart)
        self.tri()
        stocks = [s for names in BUCKETS.values() for s in names]
        self.market.write(actions=[Action(s, self.days[450], "dividend", None, 2.0, "test") for s in stocks])  # in sample: credited
        clean = self.simulate()
        clean_open = self.simulate(opened, end=self.days[620], open_holdout=True)
        self.market.write(actions=[a for s in stocks for a in (Action(s, self.hstart, "split", 2.0, None, "test"),
                                                               Action(s, self.days[600], "dividend", None, 3.0, "test"))])
        self.assertEqual(plain(self.simulate()), plain(clean))
        self.assertGreater(len(clean["fills"]), 5)
        self.assertNotEqual(self.simulate(opened, end=self.days[620], open_holdout=True)["manifest"]["dataHash"], clean_open["manifest"]["dataHash"])

    def test_the_price_label_names_the_day_the_prices_were_adjusted_as_of(self):
        """Regression: every report said "Prices are split-adjusted as of the store's newest day", though a locked run's prices are
        adjusted as of the day before the holdout start. A locked run's label names that day; an opened run's says the newest day."""
        opened = self.cfg | {"evaluation": {**self.cfg["evaluation"], "holdoutFile": "hold/open.json"}}
        self.pin(Path("hold/open.json"), self.hstart)
        self.tri()
        day = bt_data.day_before(self.hstart)
        locked = [x for x in self.simulate()["labels"] if x.startswith("Prices are split-adjusted")]
        self.assertEqual(locked, [report.split_label(day)])
        self.assertIn(f"as of {day}, the day before the holdout start", locked[0])
        self.assertNotIn("newest day", locked[0])
        opened_labels = self.simulate(opened, end=self.days[620], open_holdout=True)["labels"]
        self.assertIn(report.SPLIT_LABEL, opened_labels)

    def test_simulate_with_preloaded_data(self):
        """Preloaded data replaces the load and goes through the same holdout cut; the caller's data is left as it was. A locked run
        takes only data loaded with its holdout start (adjusted as of the day before it): data that holds later rows is refused."""
        plan = runner.validate(self.cfg, self.days[400], None)
        clean = runner.simulate(plan)
        self.assertEqual(plain(runner.simulate(plan, data=self.load(self.hstart))), plain(clean))
        with self.assertRaisesRegex(ValueError, "load_pit"):
            runner.simulate(plan, data=self.load())
        self.poison_from(self.hstart)
        given = self.load(self.hstart)
        series, index, buckets = {t: df.copy() for t, df in given.series.items()}, given.index.copy(), copy.deepcopy(given.buckets)
        with patch.object(runner.loop, "run", wraps=runner.loop.run) as engine:
            hit = runner.simulate(plan, data=given)
        feed = engine.call_args.args[0]
        self.assertLess(max(df.Date.iloc[-1] for df in feed.data.series.values()), self.hstart)
        self.assertLess(feed.data.index.Date.iloc[-1], self.hstart)
        self.assertEqual(hit["manifest"]["end"], self.days[559])  # the day before the holdout start
        self.assertEqual(plain(hit), plain(clean))
        self.assertEqual(list(given.series), list(series))
        for t, df in series.items():
            pd.testing.assert_frame_equal(given.series[t], df)
        pd.testing.assert_frame_equal(given.index, index)
        self.assertEqual(given.buckets, buckets)
        self.assertEqual(plain(runner.simulate(plan, data=given)), plain(clean))  # a second try on the same object: nothing carried over
        mismatched = self.load(self.hstart)
        mismatched.membership = object()  # a point-in-time universe given to a static-mode config
        with self.assertRaisesRegex(ValueError, "universe.mode"):
            runner.simulate(plan, data=mismatched)

    def test_end_on_or_after_the_holdout_start_is_refused(self):
        for end in (self.hstart, self.days[600]):
            code, _, err = self.main("--start", self.days[400], "--end", end)
            self.assertEqual(code, 1)
            self.assertIn("holdout is locked", err)
            self.assertIn(self.hstart, err)
        self.assertEqual(self.runs(), [])
        code, _, _ = self.main("--start", self.days[400], "--end", self.days[559])
        self.assertEqual(code, 0)

    def test_check_does_not_write_the_holdout_file(self):
        self.hfile.unlink()
        code, out, err = self.main("--check")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.hfile.exists())
        expected, _ = Holdout(self.hfile).peek_start(self.days[-1])
        self.assertIn(f"holdout from {expected} (not pinned yet", out)
        self.pin(self.hfile, self.hstart)
        before = self.hfile.read_bytes()
        code, out, _ = self.main("--check")
        self.assertEqual((code, self.hfile.read_bytes()), (0, before))
        self.assertIn(f"holdout from {self.hstart} (pinned", out)

    def test_a_run_pins_the_holdout_start_from_the_data_end(self):
        self.hfile.unlink()
        r = self.simulate(start=self.days[230])
        start = json.loads(self.hfile.read_text())["start"]
        self.assertEqual(start, Holdout(self.hfile).peek_start("2000-01-01")[0])  # pinned: the data end no longer matters
        self.assertEqual(r["holdoutStart"], start)
        self.assertLess(r["manifest"]["end"], start)

    def test_a_second_opening_needs_a_reason_and_is_refused_before_simulating(self):
        self.tri()  # an opening needs the TRI
        h = Holdout(self.hfile)
        args = ("--start", self.days[400], "--end", self.days[580], "--open-holdout")
        real_write = runner.write

        def write(*a, **k):  # the opening is recorded before the result is written
            self.assertEqual(h.openings(WEEKLY), 1)
            return real_write(*a, **k)

        with patch.object(runner, "write", side_effect=write):
            code, out, err = self.main(*args)
        self.assertEqual(code, 0, err)
        self.assertEqual(h.openings(WEEKLY), 1)
        first = json.loads(self.runs()[0].read_text())
        self.assertTrue(first["labels"][0].startswith(f"HOLDOUT OPENED: opening 1 for strategy '{WEEKLY}'"))
        self.assertIn("HOLDOUT OPENED", out)
        self.assertEqual(set(first["holdout"]), {"start", "opening", "reason", "span", "cagr", "benchCagr", "excess"})
        self.assertNotEqual(first["verdict"]["holdout"], "not opened")
        self.assertTrue(all(w["end"] < self.hstart for w in first["windows"]))

        with patch.object(runner, "simulate", wraps=runner.simulate) as sim:
            code, _, err = self.main(*args)
        self.assertEqual(code, 1)
        self.assertIn("--reopen-holdout", err)
        sim.assert_not_called()
        self.assertEqual(h.openings(WEEKLY), 1)

        code, _, err = self.main(*args, "--reopen-holdout", "new data")
        self.assertEqual(code, 0, err)
        self.assertEqual(h.openings(WEEKLY), 2)
        self.assertEqual(json.loads(self.hfile.read_text())["strategies"][WEEKLY][1]["reason"], "new data")
        second = [json.loads(p.read_text()) for p in self.runs()][-1]
        self.assertIn("opening 2", second["labels"][0])
        self.assertIn("reason: new data", second["labels"][0])

    def test_compare_with_open_holdout_is_refused(self):
        with patch.object(runner, "simulate") as sim:
            code, _, err = self.main("--compare", "--open-holdout")
        self.assertEqual(code, 1)
        self.assertIn("--compare with --open-holdout", err)
        sim.assert_not_called()
        self.assertEqual(json.loads(self.hfile.read_text())["strategies"], {})

    def test_an_opening_without_the_tri_is_refused_before_anything_is_pinned_or_recorded(self):
        """The pass rule is "beats the Nifty 50 TRI": with no TRI imported, the one-time opening is refused rather than spent
        against the price index (a locked run still falls back to the price index)."""
        self.pin(self.hfile, None)  # not pinned yet: the refusal must not pin it
        before = self.hfile.read_bytes()
        with patch.object(runner, "simulate") as sim, patch.object(Holdout, "check_open") as check_open, \
                patch.object(Holdout, "record") as record:
            code, _, err = self.main("--start", self.days[400], "--open-holdout")
        self.assertEqual(code, 1, err)
        self.assertIn("--open-holdout needs the Nifty 50 TRI", err)
        self.assertIn("python -m marketdata import-tri FILE", err)
        for m in (sim, check_open, record):
            m.assert_not_called()
        self.assertEqual(self.hfile.read_bytes(), before)
        self.assertEqual(self.runs(), [])
        with self.assertRaisesRegex(runner.Refused, "needs the Nifty 50 TRI"):
            runner.validate(self.cfg, self.days[400], None, open_holdout=True)
        self.assertEqual(self.hfile.read_bytes(), before)


class Cli(Runner):
    def test_overlays_stack_in_order(self):
        Path("a.json").write_text(json.dumps({"ledger": {"delistGraceSessions": 3}, "strategy": {"params": {"risk_per_position": 0.011}}}))
        Path("b.json").write_text(json.dumps({"ledger": {"delistGraceSessions": 7}}))
        ab = runner.load_config(["a.json", "b.json"])
        self.assertEqual(ab["ledger"]["delistGraceSessions"], 7)
        self.assertEqual(runner.load_config(["b.json", "a.json"])["ledger"]["delistGraceSessions"], 3)
        self.assertEqual(ab["ledger"]["paise"], True)  # a deep merge: the rest of the block stays
        self.assertEqual(ab["strategy"]["params"]["risk_per_position"], 0.011)
        self.assertEqual(ab["strategy"]["settings"], "regime_weekly")
        after = runner.load_config(["a.json", "b.json"], ["params.risk_per_position=0.022"])
        self.assertEqual(after["strategy"]["params"]["risk_per_position"], 0.022)  # --set comes after the overlays
        Path("acct.json").write_text(json.dumps({"account": "x/over.json"}))
        self.assertEqual(runner.load_config(["acct.json"])["account"], "x/over.json")  # an overlay may name another account
        self.assertEqual(runner.load_config(["acct.json"], account="y/cli.json")["account"], "y/cli.json")  # --account comes last
        self.assertEqual(runner.load_config(strategy="other")["strategy"], {"name": "other", "settings": "regime_weekly", "params": {}})
        Path("old.json").write_text(json.dumps({"overrides": {"risk": {}}}))
        with self.assertRaisesRegex(ValueError, "old.json: overrides: unknown key"):  # the old strategy's overrides are gone
            runner.load_config(["old.json"])
        code, _, err = self.main("--overlay", "a.json", "--overlay", "b.json", "--start", self.days[400], "--strategy", "nope")
        self.assertEqual(code, 1)
        self.assertIn("nope", err)

    def test_an_overlay_cannot_move_the_holdout(self):
        """An overlay setting evaluation.holdoutDays (or holdoutFile) moved the holdout a run cuts at and pins; it is refused, naming
        the file and the key. An overlay that repeats backtest.json's value moves nothing and is kept."""
        Path("days.json").write_text(json.dumps({"evaluation": {"holdoutDays": 5}}))
        with self.assertRaisesRegex(ValueError, r"^days.json: evaluation.holdoutDays: an overlay can't move the holdout \(backtest.json sets 730\)$"):
            runner.load_config(["days.json"])
        code, _, err = self.main("--overlay", "days.json", "--start", self.days[400])
        self.assertEqual(code, 1)
        self.assertIn("days.json: evaluation.holdoutDays", err)
        Path("same.json").write_text(json.dumps({"evaluation": {"holdoutFile": "hold/holdout.json", "holdoutDays": 730}}))
        self.assertEqual(runner.load_config(["same.json"])["evaluation"], self.cfg["evaluation"])

    def test_compare_runs_each_overlay(self):
        Path("cases").mkdir()
        Path("cases/plain.json").write_text(json.dumps({"ledger": {"writeOffShare": 0.0}}))
        Path("cases/old_cash.json").write_text(json.dumps({"ledger": {"paise": False, "delistGraceSessions": 0}}))
        code, out, err = self.main("--compare", "cases/plain.json", "cases/old_cash.json", "--start", self.days[400], "--workers", "2")
        self.assertEqual(code, 0, err)
        written = self.runs()
        self.assertEqual(len(written), 2)
        self.assertEqual([p.stem.endswith("_plain") or p.stem.endswith("_old_cash") for p in written], [True, True])
        got = {p.stem: json.loads(p.read_text()) for p in written}
        self.assertEqual(len({r["manifest"]["configHash"] for r in got.values()}), 2)
        self.assertTrue(all(len(r["fills"]) > 5 for r in got.values()))
        self.assertEqual(sorted(Path("backtest/data/runs").glob("*.html")), [p.with_suffix(".html") for p in written])  # a page per case
        for p in written:
            self.assertIn(f"run: wrote {p.with_suffix('.html').resolve()}", out)  # load_config resolves every path
        for label in ("plain", "old_cash"):
            self.assertIn(f"\n{label}", out)
        self.assertIn("2 cases on 2 process(es)", out)
        self.assertNotIn("0 fills", out)

    def test_compare_warns_on_a_case_with_no_fills(self):
        Path("cases").mkdir()
        self.account_file("cases/idle_account.json", tradingState="halted")
        Path("cases/idle.json").write_text(json.dumps({"account": "cases/idle_account.json"}))
        code, out, err = self.main("--compare", "cases/idle.json", "--start", self.days[400], "--workers", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("WARNING: 0 fills in idle: those figures are cash", out)
        self.assertIn(f"With Rs {self.cfg['capital']['inr']:,.0f} of capital", out)  # the configured capital, not a fixed amount
        self.assertIn("guide.md section 10", out)

    def test_manifest_fields(self):
        code, out, err = self.main("--start", self.days[400], "--losses")
        self.assertEqual(code, 0, err)
        [path] = self.runs()
        r = json.loads(path.read_text())
        m = r["manifest"]
        self.assertEqual(set(m), {"gitCommit", "configHash", "dataHash", "account", "strategy", "strategyClass", "strategyVersion", "engineVersion",
                                  "python", "packages", "start", "end", "wallSeconds"})
        self.assertEqual(m["account"], {"path": self.cfg["account"], "sha256": config.load_account(self.cfg)[1]})
        self.assertEqual(set(m["packages"]), {"numpy", "pandas", "pyarrow"})
        self.assertEqual((m["strategy"], m["strategyClass"], m["strategyVersion"], m["engineVersion"]),
                         (WEEKLY, "momentum_rotation", "1.0.0", runner.ENGINE_VERSION))  # no strategy.label: NAME.SETTINGS
        self.assertTrue(path.name.startswith(f"run_{WEEKLY}_{self.days[400]}_{self.days[559]}_"))
        self.assertEqual((m["start"], m["end"]), (self.days[400], self.days[559]))
        self.assertEqual(len(m["configHash"]), 16)
        cut = runner.cut_data(self.load(), self.hstart)
        self.assertEqual(m["dataHash"], cut.data_hash())
        self.assertGreaterEqual(m["wallSeconds"], 0)
        self.assertTrue(m["gitCommit"])
        for key in ("labels", "metrics", "perYear", "stress", "windows", "verdict", "holdout", "warnings", "restarts", "dividendsInr", "delisted",
                    "config", "curves", "fills", "trades", "costs", "tax", "headline"):
            self.assertIn(key, r)
        self.assertEqual(r["schemaVersion"], 2)
        self.assertEqual(r["config"]["backtest"]["strategy"]["name"], "momentum_rotation")
        self.assertEqual(set(r["config"]), {"backtest", "strategy", "costs", "evaluator"})  # the Evaluator's settings the figures used
        self.assertEqual(r["config"]["strategy"]["params"]["schedule"], "weekly")  # every setting the run used
        self.assertEqual(len(r["curves"]["dates"]), r["window"]["sessions"])
        self.assertTrue(r["trades"])
        self.assertTrue(r["headline"].startswith("Verdict: windows: "))
        page = path.with_suffix(".html").read_text(encoding="utf-8")
        self.assertIn(f"<title>{runner.report.e(r['headline'])}</title>", page)
        self.assertIn(f'<p class="sub">{WEEKLY} (momentum_rotation, version 1.0.0) · ', page)  # the label heads the line under the verdict
        self.assertIn(f"run: wrote {path.with_suffix('.html').resolve()}", out)
        self.assertEqual(r["holdout"], "not opened")
        self.assertEqual(r["verdict"]["holdout"], "not opened")
        self.assertTrue(r["labels"][0].startswith("Holdout locked"))
        self.assertIn(f"opened 0 time(s) so far for strategy '{WEEKLY}'", r["labels"][0])
        self.assertIn(runner.TODAY_LABEL, r["labels"])
        self.assertTrue(Path(f"{path.with_suffix('')}_trades.csv").exists())
        self.assertIn("independent accounting check", out)
        self.assertIn(f"run: wrote {path.resolve()}", out)

    def test_compare_overlays_set_the_write_off_share(self):
        want = {"pit_0": ("pit", 0.0), "pit_50": ("pit", 0.5), "pit_100": ("pit", 1.0), "today": ("today", 0.0)}
        for ov in runner.DEFAULT_COMPARE:
            c = runner.load_config([ov])
            config.validate(c)
            self.assertEqual((c["universe"]["mode"], c["ledger"]["writeOffShare"]), want[Path(ov).stem], ov)

    def test_the_run_writes_off_ledger_write_off_share(self):
        self.cfg["ledger"]["writeOffShare"] = 0.5
        with patch.object(runner.loop, "run", wraps=loop.run) as run:
            r = self.simulate(end=self.days[420])
        self.assertEqual(run.call_args.kwargs["haircut"], 0.5)
        self.assertEqual(json.loads(json.dumps(r, allow_nan=False)), r)  # a real run's report is plain JSON and round-trips
        self.assertIn("write-off of a name that stopped trading 50%", " ".join(r["labels"]))
        self.cfg["ledger"]["writeOffShare"] = 1.5
        with self.assertRaisesRegex(ValueError, "writeOffShare"):
            runner.validate(self.cfg, self.days[400], None)

    def test_compare_overlays_validate(self):
        """The default comparison overlays load and validate, and a run's labels name the engine's sessions."""
        for ov in runner.DEFAULT_COMPARE:
            config.validate(config.apply_overlay(self.cfg, str(REPO / ov)))
        r = self.simulate()
        self.assertIn("NSE calendar sessions", " ".join(r["labels"]))
        self.assertNotIn("per-bucket window", " ".join(r["labels"]))


class Benchmark(Runner):
    def test_missing_tri_uses_the_price_index_with_a_label(self):
        r = self.simulate()
        self.assertEqual(r["benchmark"], "price")
        self.assertIn(runner.PRICE_BENCH_LABEL, r["labels"])
        self.assertIn(report.VERDICT_TAX_LABEL, r["labels"])  # the verdict's tax asymmetry is disclosed on every run

    def test_the_stored_tri_is_the_benchmark(self):
        self.tri()  # same shape as the price index, scaled
        one = Path("evaluator_overlay.json")
        one.write_text(json.dumps({"pass": {"windowYears": 1, "stepYears": 1, "windowPassShare": 0.6}}), encoding="utf-8")
        with patch.dict(os.environ, {"EVALUATOR_CONFIG": str(one.resolve())}):  # the Evaluator's pass rule: 1-year windows
            r = self.simulate(start=self.days[230])
        self.assertEqual(r["benchmark"], "tri")
        self.assertNotIn(runner.PRICE_BENCH_LABEL, r["labels"])
        self.assertTrue(r["windows"])  # a 1-year window fits in the in-sample span
        self.assertIsNotNone(r["metrics"]["postTax"]["vsBenchmark"]["excessCagr"])
        self.assertIn(runner.report.TRI_BENCH_LABEL, r["labels"])
        self.assertIsNotNone(r["curves"]["priceIndex"])  # the price index is the second line beside the TRI
        self.assertIsNotNone(r["verdict"]["windowShare"])


class TriCoverage(Runner):
    """A stored TRI that does not cover the run's span (beyond bt_data.BENCHMARK_MAX_GAP sessions at either end) is refused before
    the holdout is checked, opened, pinned or recorded, and before anything is simulated; --check fails on it too."""

    def refused(self, *argv: str) -> str:
        before = self.hfile.read_bytes()
        with patch.object(runner, "simulate") as sim, patch.object(Holdout, "check_open") as check_open, \
                patch.object(Holdout, "record") as record:
            code, _, err = self.main(*argv)
        self.assertEqual(code, 1, err)
        self.assertIn("does not cover the run's span", err)
        self.assertIn("python -m marketdata import-tri FILE", err)
        for m in (sim, check_open, record):
            m.assert_not_called()
        self.assertEqual(self.hfile.read_bytes(), before)
        self.assertEqual(self.runs(), [])
        return err

    def test_a_tri_ending_before_the_runs_end_is_refused_before_anything_opens(self):
        self.tri(0, 880)  # the data runs to days[899]: an opened run is 19 sessions past the TRI
        err = self.refused("--start", self.days[400], "--open-holdout")
        self.assertIn(f"19 session(s) after its last row {self.days[880]}", err)
        self.tri(0, 540)  # a locked run ends on days[559]
        self.assertIn(f"after its last row {self.days[540]}", self.refused("--start", self.days[400]))
        self.tri(0, 340)
        self.pin(self.hfile, None)  # not pinned yet (it would pin about days[380]): a refused run does not pin it either
        self.refused("--start", self.days[300])
        self.assertIsNone(json.loads(self.hfile.read_text())["start"])
        code, _, err = self.main("--check")  # shows before anyone opens the holdout
        self.assertEqual(code, 1)
        self.assertIn("does not cover the run's span", err)

    def test_a_tri_starting_after_the_runs_start_is_refused(self):
        self.tri(420, 899)
        err = self.refused("--start", self.days[400])
        self.assertIn(f"20 session(s) before its first row {self.days[420]}", err)
        self.refused("--start", self.days[400], "--open-holdout")

    def test_a_gap_inside_the_tri_longer_than_benchmark_max_gap_is_refused(self):
        """No source checks the TRI for gaps (import-tri, the update, the backfill): the run refuses more than BENCHMARK_MAX_GAP
        sessions in a row missing inside its span, and names the first such gap; a shorter gap, or one outside the span, passes."""
        n, idx = bt_data.BENCHMARK_MAX_GAP, self.frames["^NSEI"]

        def holed(*holes: range) -> None:
            missing = {self.days[i] for r in holes for i in r}
            self.market.clear("tri").write(tri=pd.DataFrame({"Date": idx.Date, "Close": idx.Close * 1.5})[~idx.Date.isin(missing)])

        holed(range(450, 451 + n), range(500, 501 + n))  # two gaps of n + 1 inside the locked run's days[400] .. days[559]
        err = self.refused("--start", self.days[400])
        self.assertIn(f"{n + 1} session(s) in a row missing from {self.days[450]} to {self.days[450 + n]}", err)
        self.assertNotIn(self.days[500], err)  # the first gap is named
        holed(range(450, 450 + n), range(300, 320))  # n inside the span; a long gap before the run's start is not its concern
        self.assertEqual(self.simulate()["benchmark"], "tri")

    def test_todays_names_without_a_market_cap_list_are_refused_before_any_case_runs(self):
        """A store filled by a backfill holds no cap list until its first update (S1-BT-094)."""
        self.market.clear("market_caps")
        cfg = runner.load_config()
        with patch.dict(cfg["universe"], {"mode": "today"}), self.assertRaisesRegex(bt_data.MissingInput, "market cap list .* marketdata update"):
            runner.validate(cfg, None, None)

    def test_a_gap_within_benchmark_max_gap_is_accepted(self):
        n = bt_data.BENCHMARK_MAX_GAP
        self.tri(400 + n, 559 - n)  # the locked run spans days[400] .. days[559]
        r = self.simulate()
        self.assertEqual(r["benchmark"], "tri")
        self.assertEqual((r["window"]["start"], r["window"]["end"]), (self.days[400], self.days[559]))
        self.tri(400 + n + 1, 899)
        with self.assertRaisesRegex(runner.Refused, f"{n + 1} session\\(s\\) before"):
            runner.validate(self.cfg, self.days[400], None)
        self.tri(0, 899)
        code, out, err = self.main("--check")
        self.assertEqual(code, 0, err)
        self.assertIn("Nifty 50 TRI covers", out)


class CircuitLocks(Runner):
    """execution.circuitBandPct (ADR 9): off by default; a per-bucket band reaches the broker as a CircuitLock, and a
    flat bar at the band then blocks the fill that the same bar gives with locks off."""

    def lock(self, ticker: str, day: str) -> None:
        """Make `ticker`'s stored bar on `day` flat (Open = High = Low = Close) 20% above the previous close: an upper circuit."""
        df = self.frames[ticker]
        [i] = df.index[df.Date == day]
        price = round(df.Close.iloc[i - 1] * 1.2, 2)
        bar = df.loc[[i]].copy()
        bar[["Open", "High", "Low", "Close", "AdjClose"]] = price
        self.market.write(bar)

    def test_a_set_band_reaches_the_broker_and_a_locked_bar_blocks_the_fill(self):
        first = next(f for f in self.simulate()["fills"] if f["side"] == "BUY")
        t, day = first["ticker"], first["trade_date"]
        self.lock(t, day)
        filled = lambda r: [f for f in r["fills"] if (f["ticker"], f["trade_date"], f["side"]) == (t, day, "BUY")]
        off = self.simulate()
        self.assertTrue(filled(off), "with locks off the flat bar still fills")
        self.assertNotIn(f"CIRCUIT_LOCK:{t}", off["warnings"]["counts"])
        self.assertIn("circuit locks off", " ".join(off["labels"]))
        bands = dict.fromkeys(config.bucket_names(self.cfg), 20)
        self.cfg["execution"]["circuitBandPct"] = bands
        with patch.object(runner, "Broker", wraps=runner.Broker) as broker:
            on = self.simulate()
        models = broker.call_args.args[1]
        self.assertEqual(models.circuit.band_pct, bands)  # the band reached the broker
        self.assertEqual(filled(on), [])  # the upper lock blocks the buy that day
        self.assertIn(f"CIRCUIT_LOCK:{t}", on["warnings"]["counts"])
        self.assertIn("circuit locks on (band", " ".join(on["labels"]))


class Dividends(Runner):
    def test_no_stored_dividends_is_labelled(self):
        """No dividends in the store for the run's names: the run says so in its labels, not silently; with one, no label."""
        self.assertIn(report.NO_DIVIDENDS_LABEL, self.simulate()["labels"])
        self.market.write(actions=[Action("L1", self.days[450], "dividend", None, 1.0, "test")])
        self.assertNotIn(report.NO_DIVIDENDS_LABEL, self.simulate()["labels"])


class StartChecks(Runner):
    def test_calendar_gaps_are_surfaced_and_bad_ranges_refused(self):
        closed = self.days[450]
        self.calendar([closed])
        r = self.simulate()
        self.assertEqual(r["warnings"]["counts"][f"INDEX_ROW_ON_CLOSED_DAY:{closed}"], 1)
        self.assertIn("INDEX_ROW_ON_CLOSED_DAY", [k["kind"] for k in r["warnings"]["kinds"]])
        self.assertTrue(any(closed in x and "not simulated" in x for x in r["labels"]))
        self.assertEqual(r["window"]["sessions"], 159)  # 160 index days, one of them closed
        with self.assertRaisesRegex(runner.Refused, f"no sessions between {self.days[500]} and {self.days[499]}"):
            self.simulate(start=self.days[500], end=self.days[499])
        with self.assertRaisesRegex(runner.Refused, "the strategy is not ready until"):  # it would only sit in cash
            self.simulate(start=self.days[100], end=self.days[150])

    def test_size_groups_that_differ_from_the_universe_are_refused(self):
        real = config.setup

        def one_group(cfg):
            return replace(real(cfg), groups=["LargeCap"])

        with patch.object(runner.config, "setup", one_group), self.assertRaisesRegex(ValueError, "differ from the universe's"):
            self.simulate(end=self.days[405])

    def test_a_strategy_without_nav_is_an_error(self):
        class NoNav:
            name, version = "no_nav", "1"

            def on_session(self, view):
                return Decision([], {"date": view.asof, "cash": view.cash}, [])

        with patch.object(runner, "build_strategy", lambda run: NoNav()), patch.object(runner, "run_start", lambda *a: a[1]):
            with self.assertRaisesRegex(ValueError, "records no NAV"):
                self.simulate(end=self.days[405])

class IndexGaps(Runner):
    """A trading day the stored index lacks (as 2019-02-13 and 2019-03-29 in the real data) is still a session: the previous index
    close is carried, a BENCH_GAP warning names the day, and more than bt_data.BENCHMARK_MAX_GAP such days in a row stop the run."""

    def drop_index(self, days: list[str]) -> None:
        self.assertEqual(self.market.drop_bars("^NSEI", days), len(days))

    def test_two_isolated_gaps_are_carried_with_bench_gap(self):
        before = self.simulate()
        gaps = [self.days[450], self.days[452]]
        self.drop_index(gaps)
        r = self.simulate()
        self.assertEqual(r["window"]["sessions"], before["window"]["sessions"])  # both days are still sessions
        self.assertEqual({k: v for k, v in r["warnings"]["counts"].items() if k.startswith("BENCH_GAP")},
                         {f"BENCH_GAP:{d}": 1 for d in gaps})
        [kind] = [k for k in r["warnings"]["kinds"] if k["kind"] == "BENCH_GAP"]
        self.assertEqual((kind["count"], kind["examples"]), (2, gaps))
        self.assertEqual(kind["meaning"], "the Nifty index has no row for this trading day; the previous close was used")
        self.assertIn(f"index gaps: the Nifty index has no row for 2 trading day(s); the previous close was used: {gaps[0]}, {gaps[1]}",
                      r["labels"])
        dates, bench = r["curves"]["dates"], r["curves"]["benchmark"]  # the price-index benchmark is the NAV rows' bench_close
        for d in gaps:
            i = dates.index(d)
            self.assertEqual(bench[i], bench[i - 1])  # the previous close, carried
            self.assertIsNotNone(r["curves"]["navPreTax"][i])
        self.assertNotIn("BENCH_GAP", before["warnings"]["counts"])

    def test_warm_up_gaps_are_carried_without_bench_gap_and_a_long_one_before_the_start_does_not_stop_the_run(self):
        """A short gap before the run's start is carried (the regime's index view does not depend on --start) but is not a session,
        so it raises no BENCH_GAP and no index-gap label; a gap longer than BENCHMARK_MAX_GAP wholly before the start is left as
        stored, and the run that starts after it finishes."""
        before = self.simulate()
        short, long = [self.days[350]], self.days[200:201 + bt_data.BENCHMARK_MAX_GAP]
        self.drop_index(short + long)
        r = self.simulate()
        self.assertEqual(r["window"]["sessions"], before["window"]["sessions"])
        self.assertFalse(any(k.startswith("BENCH_GAP") for k in r["warnings"]["counts"]))
        self.assertFalse(any(label.startswith("index gaps") for label in r["labels"]))
        with (patch.object(runner, "first_ready", lambda *a: self.days[0]),  # as if ready: the gap check, not readiness, is tested
              self.assertRaisesRegex(ValueError, f"no benchmark row for {long[0]} to {long[-1]}")):
            self.simulate(start=self.days[150])  # a start before the long gap stops on it

    def test_more_than_benchmark_max_gap_in_a_row_is_refused(self):
        n = bt_data.BENCHMARK_MAX_GAP
        gap = self.days[450:451 + n]
        self.drop_index(gap)
        with self.assertRaisesRegex(ValueError, f"no benchmark row for {gap[0]} to {gap[-1]}: {n + 1} consecutive trading days"):
            self.simulate()


class StrategyLabel(Runner):
    """strategy.label (default NAME.SETTINGS) is the holdout key, the manifest's strategy, the strategy named on the line under the
    report's verdict and part of the run file name, so momentum_rotation's settings and their variants meet their entries in the
    shipped holdout file."""

    def setUp(self):
        super().setUp()
        seeded = json.loads(SHIPPED_HOLDOUT.read_text(encoding="utf-8")) | {"start": self.hstart}
        self.hfile.write_text(json.dumps(seeded))

    def test_the_monthly_overlay_runs_under_its_label_and_cannot_reopen_without_a_reason(self):
        code, out, err = self.main("--overlay", MONTHLY_OVERLAY, "--start", self.days[400])
        self.assertEqual(code, 0, err)
        [path] = self.runs()
        self.assertTrue(path.name.startswith(f"run_{MONTHLY}_{self.days[400]}_{self.days[559]}_"))
        r = json.loads(path.read_text())
        self.assertEqual((r["manifest"]["strategy"], r["manifest"]["strategyClass"]), (MONTHLY, "momentum_rotation"))
        self.assertTrue(r["config"]["strategy"]["settingsFile"].endswith("vol_adjusted_monthly.json"))
        self.assertIn(f"opened 1 time(s) so far for strategy '{MONTHLY}'", r["labels"][0])
        self.assertIn(f'<p class="sub">{MONTHLY} (momentum_rotation, version 1.0.0) · ', path.with_suffix(".html").read_text(encoding="utf-8"))
        self.assertIn(f"run: {MONTHLY} ", out)
        self.tri()  # an opening needs the TRI
        before = self.hfile.read_bytes()
        with patch.object(runner, "simulate") as sim:
            code, _, err = self.main("--overlay", MONTHLY_OVERLAY, "--start", self.days[400], "--end", self.days[580], "--open-holdout")
        self.assertEqual(code, 1)
        self.assertIn(f"already been opened 1 time(s) for strategy '{MONTHLY}'", err)
        self.assertIn("--reopen-holdout", err)
        sim.assert_not_called()
        self.assertEqual(self.hfile.read_bytes(), before)

    def test_stacked_designs_take_the_later_label(self):
        for name in ("vol_adjusted_monthly_keep30", "vol_adjusted_monthly_no_small"):
            cfg = runner.load_config([MONTHLY_OVERLAY, f"backtest/config/{name}.json"])
            self.assertEqual((config.strategy_label(cfg), cfg["strategy"]["name"]), (f"momentum_rotation.{name}", "momentum_rotation"))
            self.assertEqual(Holdout(self.hfile).openings(config.strategy_label(cfg)), 1)
        self.assertEqual(config.strategy_label(runner.load_config()), WEEKLY)
        self.assertEqual(config.strategy_label(runner.load_config([MONTHLY_OVERLAY])), MONTHLY)
        self.assertEqual(config.strategy_label(runner.load_config(strategy="other")), "other.regime_weekly")

    def test_strategy_flag_that_changes_the_strategy_drops_the_overlays_label(self):
        """--strategy NAME that changes the strategy away from the config's strategy.name runs under NAME.SETTINGS, not an overlay's
        label (which named the strategy it was set with); the same strategy keeps the label, and an overlay naming both keeps both."""
        keep30 = "backtest/config/vol_adjusted_monthly_keep30.json"
        cfg = runner.load_config([MONTHLY_OVERLAY, keep30], strategy="other")
        self.assertEqual((config.strategy_label(cfg), cfg["strategy"]["name"]), ("other.vol_adjusted_monthly", "other"))
        self.assertNotIn("label", cfg["strategy"])
        cfg = runner.load_config([MONTHLY_OVERLAY, keep30], strategy="momentum_rotation")  # the strategy the label was set with: kept
        self.assertEqual(config.strategy_label(cfg), "momentum_rotation.vol_adjusted_monthly_keep30")
        Path("both.json").write_text(json.dumps({"strategy": {"name": "other", "label": "other_v2"}}))
        for strategy in (None, "other"):
            cfg = runner.load_config(["both.json"], strategy=strategy)
            self.assertEqual((config.strategy_label(cfg), cfg["strategy"]["name"]), ("other_v2", "other"))
        self.assertEqual(config.strategy_label(runner.load_config(["both.json"], strategy="momentum_rotation")), WEEKLY)
        cfg = runner.load_config([MONTHLY_OVERLAY], strategy="other")
        self.assertEqual(cfg["strategy"]["settings"], "vol_adjusted_monthly")  # the rest of the block stays

    def test_settings_flag_names_the_settings_file_last(self):
        """--settings NAME|FILE sets strategy.settings after the overlays, so a new strategy with no regime_weekly file can run."""
        cfg = runner.load_config([MONTHLY_OVERLAY], strategy="starter", settings="defaults")
        self.assertEqual((cfg["strategy"]["name"], cfg["strategy"]["settings"], config.strategy_label(cfg)), ("starter", "defaults", "starter.defaults"))
        self.assertEqual(runner.load_config(settings="my/file.json")["strategy"]["settings"], "my/file.json")

    def test_settings_flag_drops_an_overlays_label_for_other_settings(self):
        """A label names the design it was set with: --settings with another file runs under NAME.SETTINGS, the same file keeps it."""
        keep30 = "backtest/config/vol_adjusted_monthly_keep30.json"
        other = runner.load_config([MONTHLY_OVERLAY, keep30], settings="regime_weekly")
        self.assertEqual(config.strategy_label(other), "momentum_rotation.regime_weekly")
        same = runner.load_config([MONTHLY_OVERLAY, keep30], settings="vol_adjusted_monthly")
        self.assertEqual(config.strategy_label(same), "momentum_rotation.vol_adjusted_monthly_keep30")

    def test_label_is_validated(self):
        for bad in ("", "a/b", 3, "two words"):
            c = copy.deepcopy(self.cfg)
            c["strategy"]["label"] = bad
            with self.assertRaisesRegex(ValueError, "strategy.label"):
                config.validate(c)


class Designs(Runner):
    """The vol_adjusted_monthly overlays reach the strategy: monthly, ten names a group, no small caps, keep down to rank 30."""

    def test_the_monthly_designs_trade_monthly_and_the_no_small_caps_one_buys_no_small_cap(self):
        for overlays in ([MONTHLY_OVERLAY], [MONTHLY_OVERLAY, "backtest/config/vol_adjusted_monthly_no_small.json"]):
            cfg = runner.load_config(overlays)
            kept: list = []
            runner.simulate(runner.validate(cfg, self.days[400], None), kept)
            fills = kept[0][0].fills
            buys = fills[fills.side == "BUY"]
            self.assertGreater(len(buys), 0, overlays)
            months = {d[:7] for d in buys.trade_date}
            self.assertLessEqual(len(set(buys.trade_date)), len(months) + 1)  # one rebalance a month (plus at most a carried-over fill)
            params = config.setup(cfg).params
            self.assertEqual(params["schedule"], "monthly")
            if len(overlays) == 2:
                self.assertNotIn("SmallCap", set(buys.bucket))
                self.assertEqual(params["share_largecap"], 0.6)
        params = config.setup(runner.load_config([MONTHLY_OVERLAY, "backtest/config/vol_adjusted_monthly_keep30.json"])).params
        self.assertEqual((params["keep_rank"], params["schedule"]), (30, "monthly"))

    def test_a_cost_change_that_breaks_the_model_is_refused(self):
        """An overlay's costs are checked after the merge: a negative rate stops the run naming the key, never feeds the fills."""
        cfg = runner.load_config()
        cfg["costs"] = {"slippageBpsPerSide": {"SmallCap": -5}}
        with self.assertRaisesRegex(ValueError, r"slippageBpsPerSide.SmallCap=-5"):
            config.setup(cfg)


class Progress(unittest.TestCase):
    def test_the_cli_prints_a_line_per_five_percent_with_an_eta(self):
        show, out = runner._progress("case"), io.StringIO()
        with contextlib.redirect_stdout(out):
            for done in range(1, 201):
                show(done, 200, "2020-01-01")
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 21)  # 0% is never printed; 5%, 10% ... 100%
        self.assertTrue(lines[-1].startswith("[case] 100%") and "eta 0:00:00" in lines[-1])


class GitCommit(unittest.TestCase):
    """The manifest's gitCommit: HEAD, plus "-dirty" when git status --porcelain lists a change; failure-tolerant."""

    @staticmethod
    def git(head: str | Exception, status: str | Exception):
        def run(cmd, **_kw):
            out = head if cmd[1] == "rev-parse" else status
            if isinstance(out, Exception):
                raise out
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        return patch.object(runner.subprocess, "run", side_effect=run)

    def test_clean_dirty_and_failures(self):
        sha = "a" * 40
        cases = ((sha + "\n", "", sha),
                 (sha + "\n", " M backtest/run.py\n?? new.py\n", sha + "-dirty"),
                 (sha, subprocess.CalledProcessError(128, "git"), sha),  # status failed: the bare commit
                 (subprocess.CalledProcessError(128, "git"), "", "unknown"),
                 (FileNotFoundError("git"), "", "unknown"),
                 (subprocess.TimeoutExpired("git", 10), "", "unknown"),
                 ("", "", "unknown"))
        for head, status, want in cases:
            with self.git(head, status) as run:
                self.assertEqual(runner.git_commit(), want, (head, status))
            if want.startswith(sha):
                self.assertEqual([c.args[0][1:] for c in run.call_args_list], [["rev-parse", "HEAD"], ["status", "--porcelain"]])


class Help(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = t.name

    def test_help_exits_zero(self):
        p = subprocess.run([sys.executable, "-m", "backtest.run", "--help"], cwd=REPO, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("usage:", p.stdout)

    def run_main(self, *argv: str) -> tuple[int, str]:
        """main's exit code and stderr; a usage error exits from inside argparse (app.cli.parser), as every stage's does."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err), patch.object(runner, "run_one") as run_one, patch.object(runner, "check") as check:
            try:
                code = runner.main(list(argv))
            except SystemExit as done:
                code = done.code
        run_one.assert_not_called()
        check.assert_not_called()
        return code, err.getvalue()

    def test_a_bad_command_line_exits_1_not_2(self):
        """argparse's own exit code 2 is the documented "busy" code, so a bad command line exits 1 with the usage."""
        for argv in (["--bogus"], ["--start"], ["--workers", "x"]):
            code, err = self.run_main(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("usage:", err)

    def test_an_overlay_turns_the_auto_restart_off(self):
        with tempfile.TemporaryDirectory(dir=REPO) as tmp:  # an overlay must be inside the working directory or the repository
            Path(tmp, "o.json").write_text(json.dumps({"drawdownRestart": {"enabled": False}}))
            cfg = runner.load_config([str(Path(tmp, "o.json"))])
        self.assertIsNone(config.restart_after(cfg))


class ConfigBlocks(unittest.TestCase):
    def setUp(self):
        self.cfg = repo_config()

    def bad(self, edit, message: str, buckets=None):
        c = copy.deepcopy(self.cfg)
        edit(c)
        with self.assertRaisesRegex(ValueError, message):
            config.validate(c, buckets=buckets)

    def test_execution_units_and_sqrt_needs_k(self):
        buckets = list(BUCKETS)
        self.bad(lambda c: c["execution"].update(volumeCapPct={"LargeCap": 0}), "volumeCapPct")
        self.bad(lambda c: c["execution"].update(volumeCapPct={"LargeCap": 150}), "volumeCapPct")
        self.bad(lambda c: c["execution"].update(volumeCapPct={"Mega": 1}), "unknown", buckets)
        self.bad(lambda c: c["execution"]["slippage"].update(model="sqrt"), "sqrt needs k")
        self.bad(lambda c: c["execution"]["slippage"].update(model="sqrt", k={"LargeCap": 5}), "missing", buckets)
        self.bad(lambda c: c["execution"]["slippage"].update(model="sqrt", k={"LargeCap": 0, "MidCap": 5, "SmallCap": 5}), "slippage.k")
        self.bad(lambda c: c["execution"].update(circuitBandPct={"LargeCap": 0}), "circuitBandPct")
        self.bad(lambda c: c["execution"].update(circuitBandPct={"Mega": 20}), "unknown", buckets)
        self.bad(lambda c: c["evaluation"].update(holdoutDays=0), "evaluation")
        self.bad(lambda c: c["ledger"].update(delistGraceSessions=-1), "ledger")
        for v in (-0.01, 1.01, True, "0.5"):
            self.bad(lambda c, v=v: c["ledger"].update(writeOffShare=v), "writeOffShare")
        ok = copy.deepcopy(self.cfg)
        ok["execution"].update(volumeCapPct={"LargeCap": 1, "SmallCap": 0.5},
                               slippage={"model": "sqrt", "k": {"LargeCap": 5, "MidCap": 10, "SmallCap": 20}})
        config.validate(ok, buckets=buckets)
        risk = SimpleNamespace(groups=buckets, costs={})  # the run setup's size groups and cost model
        m = runner.execution_models(ok, risk)
        self.assertEqual(m.volume_cap.pct, {"LargeCap": 0.01, "SmallCap": 0.005})  # percent in the config, a fraction in the model
        self.assertEqual(m.slippage.k["MidCap"], 10)
        self.assertIsNone(m.circuit)
        ok["execution"]["circuitBandPct"] = {"LargeCap": 20, "SmallCap": 10}
        m = runner.execution_models(ok, risk)
        self.assertEqual(m.circuit.band_pct, {"LargeCap": 20, "SmallCap": 10})
        self.assertIsNone(m.circuit.bands("ANY"))  # no per-name band history: the bucket's default band is used
        plain_models = runner.execution_models(self.cfg, risk)
        self.assertEqual((plain_models.slippage, plain_models.volume_cap, plain_models.circuit), (None, None, None))  # defaults off

    def test_a_run_validates_only_what_it_uses(self):
        c = copy.deepcopy(self.cfg)
        c["prep"]["bigMovePct"] = 2
        config.validate(c, config.RUN_SECTIONS)
        with self.assertRaisesRegex(ValueError, "prep"):
            config.validate(c)



def test_holdout_file_outside_the_repository_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = {"evaluation": {"holdoutFile": "hold/holdout.json", "holdoutDays": 730}}
    assert runner.holdout_of(cfg).path == Path("hold/holdout.json")  # kept relative to the working directory
    for outside in ("../holdout.json", str(tmp_path.parent / "holdout.json")):
        cfg["evaluation"]["holdoutFile"] = outside
        with pytest.raises(ValueError, match="evaluation.holdoutFile: .* is outside the repository"):
            runner.holdout_of(cfg)

if __name__ == "__main__":
    unittest.main()
