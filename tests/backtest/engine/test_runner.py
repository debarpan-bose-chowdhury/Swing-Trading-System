"""The runner and CLI (backtest/run.py) on the synthetic app tree: the holdout lock (Review Focus 4), overlays, compare, the manifest,
the benchmark choice and the config blocks it validates. Every holdout file here is a temp path; the shipped one must not change."""

import contextlib
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.strategy import registry
from app.strategy.base import Decision
from backtest import config, pit, prep
from backtest import run as runner
from backtest.dividends import Dividends
from backtest.engine import loop, report
from backtest.engine.evaluation import Holdout
from tests.backtest.helpers import BUCKETS, World, repo_config

REPO = Path(__file__).resolve().parents[3]
SHIPPED_HOLDOUT = REPO / "backtest/holdout.json"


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
        shutil.copytree(REPO / "backtest/config", "backtest/config")  # the compat and compare overlays, at their paths from the repo root
        self.calendar([])
        self.cfg = repo_config()  # today's names: the synthetic tree has no point-in-time layer
        self.cfg["overrides"]["risk"] = {"sizing": {"minNewOrderInr": 3000, "minAdjustmentInr": 1500}}
        self.cfg["tax"]["confirmed"] = True
        self.cfg["evaluation"]["holdoutFile"] = "hold/holdout.json"  # relative to the temp working directory
        self.hfile = Path("hold/holdout.json").resolve()
        self.hstart = self.days[560]
        self.pin(self.hfile, self.hstart)
        loader = patch("backtest.config.load", side_effect=lambda *a, **k: copy.deepcopy(self.cfg))
        loader.start()
        self.addCleanup(loader.stop)

    def tri(self, first: int = 0, last: int = 899) -> None:
        """An imported Nifty 50 TRI over days[first] .. days[last]: the price index scaled (an opening needs one)."""
        idx = pit.PitData.load(self.data_dir, list(BUCKETS)).index
        idx = idx[(idx.Date >= self.days[first]) & (idx.Date <= self.days[last])]
        path = Path("backtest/data/benchmark/nifty50_tri.parquet")
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"Date": idx.Date, "Close": idx.Close * 1.5}).to_parquet(path, index=False)

    def calendar(self, holidays: list[str]) -> None:
        Path("app/config/nse_calendar.json").write_text(json.dumps({"holidays": ["2021-01-01", *holidays], "specialSessions": []}))

    @staticmethod
    def pin(path: Path, start: str | None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"start": start, "strategies": {}}))

    def simulate(self, cfg=None, start=None, end=None, **kw) -> dict:
        return runner.simulate(runner.prepare(cfg or self.cfg, start or self.days[400], end, **kw))

    def main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runner.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def runs(self) -> list[Path]:
        return sorted(Path("backtest/data/runs").glob("*.json"))

    def poison_from(self, day: str) -> None:
        """Every stored row dated on or after `day`, prices and index, made absurd (x37 prices, volume 1, index x0.05)."""
        for f in Path(self.data_dir, "market").rglob("fresh/*.csv"):
            df = pd.read_csv(f, dtype={"Ticker": str, "Date": str})
            late = df.Date >= day
            self.assertTrue(late.any())
            if f.stem == pit.INDEX_KEY:
                df.loc[late, "Close"] *= 0.05
            else:
                df.loc[late, ["Open", "High", "Low", "Close", "AdjClose"]] *= 37.0
                df.loc[late, "Volume"] = 1
            df.to_csv(f, index=False)


class HoldoutLock(Runner):
    def test_run_without_holdout_never_reads_holdout_dates(self):
        """Review Focus 4: rows from the holdout start on are poisoned; a locked run is identical, an opened one is not."""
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
            self.assertEqual(h.openings("live_rules"), 1)
            return real_write(*a, **k)

        with patch.object(runner, "write", side_effect=write):
            code, out, err = self.main(*args)
        self.assertEqual(code, 0, err)
        self.assertEqual(h.openings("live_rules"), 1)
        first = json.loads(self.runs()[0].read_text())
        self.assertTrue(first["labels"][0].startswith("HOLDOUT OPENED: opening 1 for strategy 'live_rules'"))
        self.assertIn("HOLDOUT OPENED", out)
        self.assertEqual(set(first["holdout"]), {"start", "opening", "reason", "span", "cagr", "benchCagr", "excess"})
        self.assertNotEqual(first["verdict"]["holdout"], "not opened")
        self.assertTrue(all(w["end"] < self.hstart for w in first["windows"]))

        with patch.object(runner, "simulate", wraps=runner.simulate) as sim:
            code, _, err = self.main(*args)
        self.assertEqual(code, 1)
        self.assertIn("--reopen-holdout", err)
        sim.assert_not_called()
        self.assertEqual(h.openings("live_rules"), 1)

        code, _, err = self.main(*args, "--reopen-holdout", "new data")
        self.assertEqual(code, 0, err)
        self.assertEqual(h.openings("live_rules"), 2)
        self.assertEqual(json.loads(self.hfile.read_text())["strategies"]["live_rules"][1]["reason"], "new data")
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
        self.assertIn("prep --benchmark FILE", err)
        for m in (sim, check_open, record):
            m.assert_not_called()
        self.assertEqual(self.hfile.read_bytes(), before)
        self.assertEqual(self.runs(), [])
        with self.assertRaisesRegex(runner.Refused, "needs the Nifty 50 TRI"):
            runner.prepare(self.cfg, self.days[400], None, open_holdout=True)
        self.assertEqual(self.hfile.read_bytes(), before)


class Cli(Runner):
    def test_overlays_stack_in_order(self):
        Path("a.json").write_text(json.dumps({"ledger": {"delistGraceSessions": 3}, "overrides": {"risk": {"sizing": {"minNewOrderInr": 1111}}}}))
        Path("b.json").write_text(json.dumps({"ledger": {"delistGraceSessions": 7}}))
        ab = runner.load_config(["a.json", "b.json"])
        self.assertEqual(ab["ledger"]["delistGraceSessions"], 7)
        self.assertEqual(runner.load_config(["b.json", "a.json"])["ledger"]["delistGraceSessions"], 3)
        self.assertEqual(ab["ledger"]["paise"], True)  # a deep merge: the rest of the block stays
        self.assertEqual(ab["overrides"]["risk"]["sizing"]["minNewOrderInr"], 1111)
        after = runner.load_config(["a.json", "b.json"], ["risk.sizing.minNewOrderInr=2222"])
        self.assertEqual(after["overrides"]["risk"]["sizing"]["minNewOrderInr"], 2222)  # --set comes after the overlays
        self.assertEqual(runner.load_config(strategy="other")["strategy"], {"name": "other", "singlePath": True})
        code, _, err = self.main("--overlay", "a.json", "--overlay", "b.json", "--start", self.days[400], "--strategy", "nope")
        self.assertEqual(code, 1)
        self.assertIn("unknown strategy 'nope'", err)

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
            self.assertIn(f"run: wrote {p.with_suffix('.html')}", out)
        for label in ("plain", "old_cash"):
            self.assertIn(f"\n{label}", out)
        self.assertIn("2 cases on 2 process(es)", out)
        self.assertNotIn("0 fills", out)

    def test_compare_warns_on_a_case_with_no_fills(self):
        Path("cases").mkdir()
        Path("cases/idle.json").write_text(json.dumps({"overrides": {"risk": {"sizing": {"minNewOrderInr": 10**9}}}}))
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
        self.assertEqual(set(m), set(runner.MANIFEST_KEYS))
        self.assertEqual(set(runner.MANIFEST_KEYS), {"gitCommit", "configHash", "dataHash", "strategy", "strategyClass", "strategyVersion",
                                                     "engineVersion", "python", "packages", "start", "end", "wallSeconds"})
        self.assertEqual(set(m["packages"]), {"numpy", "pandas", "pyarrow"})
        self.assertEqual((m["strategy"], m["strategyClass"], m["strategyVersion"], m["engineVersion"]),
                         ("live_rules", "live_rules", "1", runner.ENGINE_VERSION))  # no strategy.label: the label is the name
        self.assertTrue(path.name.startswith(f"run_live_rules_{self.days[400]}_{self.days[559]}_"))
        self.assertEqual((m["start"], m["end"]), (self.days[400], self.days[559]))
        self.assertEqual(len(m["configHash"]), 16)
        cut = runner.cut_data(pit.PitData.load(self.data_dir, list(BUCKETS)), self.hstart)
        self.assertEqual(m["dataHash"], cut.data_hash())
        self.assertGreaterEqual(m["wallSeconds"], 0)
        self.assertTrue(m["gitCommit"])
        for key in ("labels", "metrics", "perYear", "stress", "windows", "verdict", "holdout", "warnings", "restarts", "dividendsInr", "delisted",
                    "config", "curves", "fills", "trades", "costs", "tax", "headline"):
            self.assertIn(key, r)
        self.assertEqual(r["schemaVersion"], 2)
        self.assertEqual(r["config"]["backtest"]["strategy"]["name"], "live_rules")
        self.assertEqual(len(r["curves"]["dates"]), r["window"]["sessions"])
        self.assertTrue(r["trades"])
        self.assertTrue(r["headline"].startswith("Verdict: windows: "))
        page = path.with_suffix(".html").read_text(encoding="utf-8")
        self.assertIn(f"<title>{runner.report.e(r['headline'])}</title>", page)
        self.assertIn('<p class="sub">live_rules (version 1) · ', page)  # the label heads the line under the verdict
        self.assertIn(f"run: wrote {path.with_suffix('.html')}", out)
        self.assertEqual(r["holdout"], "not opened")
        self.assertEqual(r["verdict"]["holdout"], "not opened")
        self.assertTrue(r["labels"][0].startswith("Holdout locked"))
        self.assertIn("opened 0 time(s) so far for strategy 'live_rules'", r["labels"][0])
        self.assertIn(runner.TODAY_LABEL, r["labels"])
        self.assertTrue(Path(f"{path.with_suffix('')}_trades.csv").exists())
        self.assertIn("independent accounting check", out)
        self.assertIn(f"run: wrote {path}", out)

    def test_compare_overlays_set_the_write_off_share(self):
        want = {"pit_0": ("pit", 0.0), "pit_50": ("pit", 0.5), "pit_100": ("pit", 1.0), "today": ("today", 0.0)}
        Path("old.json").write_text(json.dumps({"universe": {"vanishHaircuts": [0.5, 1.0]}}))  # an overlay written for the old key
        for ov in runner.DEFAULT_COMPARE:
            for user in ([], ["old.json"]):
                c = runner.load_config([*user, ov])
                config.validate(c)
                self.assertEqual((c["universe"]["mode"], c["ledger"]["writeOffShare"]), want[Path(ov).stem], ov)
        self.assertEqual(runner.load_config(["old.json"])["ledger"]["writeOffShare"], 0.0)  # the legacy list no longer sets the run's share

    def test_the_run_writes_off_ledger_write_off_share(self):
        self.cfg["ledger"]["writeOffShare"] = 0.5
        with patch.object(runner.loop, "run", wraps=loop.run) as run:
            r = self.simulate(end=self.days[420])
        self.assertEqual(run.call_args.kwargs["haircut"], 0.5)
        self.assertEqual(json.loads(json.dumps(r, allow_nan=False)), r)  # a real run's report is plain JSON and round-trips
        self.assertIn("write-off of a name that stopped trading 50%", " ".join(r["labels"]))
        self.cfg["ledger"]["writeOffShare"] = 1.5
        with self.assertRaisesRegex(ValueError, "writeOffShare"):
            runner.prepare(self.cfg, self.days[400], None)

    def test_compat_overlay_forces_the_per_bucket_window_only_on_todays_names(self):
        risk, analyst = config.app_configs(self.cfg)
        compat = config.apply_overlay(self.cfg, str(REPO / runner.COMPAT_OVERLAY))
        config.validate(compat)  # compat.json loads and validates as an overlay
        for ov in runner.DEFAULT_COMPARE:
            config.validate(config.apply_overlay(self.cfg, str(REPO / ov)))
        self.assertFalse(runner.build_strategy(compat, risk, analyst).single_path)  # compat on today's names
        pit_compat = config.deep_merge(compat, {"universe": {"mode": "pit"}})
        self.assertTrue(runner.build_strategy(pit_compat, risk, analyst).single_path)  # compat point-in-time keeps the config value
        self.assertTrue(runner.build_strategy(self.cfg, risk, analyst).single_path)  # not compat: the config value
        off = config.deep_merge(pit_compat, {"strategy": {"singlePath": False}})
        self.assertFalse(runner.build_strategy(off, risk, analyst).single_path)
        r = self.simulate(compat)
        self.assertIn("per-bucket window (compat)", " ".join(r["labels"]))
        self.assertIn("compat sessions", " ".join(r["labels"]))


class Benchmark(Runner):
    def test_missing_tri_uses_the_price_index_with_a_label(self):
        r = self.simulate()
        self.assertEqual(r["benchmark"], "price")
        self.assertIn(runner.PRICE_BENCH_LABEL, r["labels"])
        self.assertIn(report.VERDICT_TAX_LABEL, r["labels"])  # the verdict's tax asymmetry is disclosed on every run

    def test_the_imported_tri_is_the_benchmark(self):
        idx = pit.PitData.load(self.data_dir, list(BUCKETS)).index
        tri = pd.DataFrame({"Date": idx.Date, "Close": idx.Close * 1.5})  # same shape as the price index, scaled
        path = Path("backtest/data/benchmark/nifty50_tri.parquet")
        path.parent.mkdir(parents=True)
        tri.to_parquet(path, index=False)
        self.cfg["evaluation"].update(windowYears=1, stepYears=1)
        r = self.simulate(start=self.days[230])
        self.assertEqual(r["benchmark"], "tri")
        self.assertNotIn(runner.PRICE_BENCH_LABEL, r["labels"])
        self.assertTrue(r["windows"])  # a 1-year window fits in the in-sample span
        self.assertIsNotNone(r["metrics"]["postTax"]["vsBenchmark"]["excessCagr"])
        self.assertIn(runner.report.TRI_BENCH_LABEL, r["labels"])
        self.assertIsNotNone(r["curves"]["priceIndex"])  # the price index is the second line beside the TRI
        self.assertIsNotNone(r["verdict"]["windowShare"])


class TriCoverage(Runner):
    """An imported TRI that does not cover the run's span (beyond prep.BENCHMARK_MAX_GAP sessions at either end) is refused before
    the holdout is checked, opened, pinned or recorded, and before anything is simulated; --check fails on it too."""

    def refused(self, *argv: str) -> str:
        before = self.hfile.read_bytes()
        with patch.object(runner, "simulate") as sim, patch.object(Holdout, "check_open") as check_open, \
                patch.object(Holdout, "record") as record:
            code, _, err = self.main(*argv)
        self.assertEqual(code, 1, err)
        self.assertIn("does not cover the run's span", err)
        self.assertIn("prep --benchmark", err)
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

    def test_a_gap_within_benchmark_max_gap_is_accepted(self):
        n = prep.BENCHMARK_MAX_GAP
        self.tri(400 + n, 559 - n)  # the locked run spans days[400] .. days[559]
        r = self.simulate()
        self.assertEqual(r["benchmark"], "tri")
        self.assertEqual((r["window"]["start"], r["window"]["end"]), (self.days[400], self.days[559]))
        self.tri(400 + n + 1, 899)
        with self.assertRaisesRegex(runner.Refused, f"{n + 1} session\\(s\\) before"):
            runner.prepare(self.cfg, self.days[400], None)
        self.tri(0, 899)
        code, out, err = self.main("--check")
        self.assertEqual(code, 0, err)
        self.assertIn("Nifty 50 TRI covers", out)


class CircuitLocks(Runner):
    """execution.circuitBandPct (design section 8): off by default; a per-bucket band reaches the broker as a CircuitLock, and a
    flat bar at the band then blocks the fill that the same bar gives with locks off."""

    def lock(self, ticker: str, day: str) -> None:
        """Make `ticker`'s stored bar on `day` flat (Open = High = Low = Close) 20% above the previous close: an upper circuit."""
        [f] = [f for f in Path(self.data_dir, "market").rglob("fresh/*.csv") if f.stem == ticker]
        df = pd.read_csv(f, dtype={"Ticker": str, "Date": str})
        [i] = df.index[df.Date == day]
        price = round(df.Close.iloc[i - 1] * 1.2, 2)
        df.loc[i, "AdjClose"] *= price / df.Close.iloc[i]
        df.loc[i, ["Open", "High", "Low", "Close"]] = price
        df.to_csv(f, index=False)

    def test_a_set_band_reaches_the_broker_and_a_locked_bar_blocks_the_fill(self):
        first = next(f for f in self.simulate()["fills"] if f["side"] == "BUY")
        t, day = first["ticker"], first["trade_date"]
        self.lock(t, day)
        filled = lambda r: [f for f in r["fills"] if (f["ticker"], f["trade_date"], f["side"]) == (t, day, "BUY")]  # noqa: E731
        off = self.simulate()
        self.assertTrue(filled(off), "with locks off the flat bar still fills")
        self.assertNotIn(f"CIRCUIT_LOCK:{t}", off["warnings"]["counts"])
        self.assertIn("circuit locks off", " ".join(off["labels"]))
        bands = dict.fromkeys(BUCKETS, 20)
        self.cfg["execution"]["circuitBandPct"] = bands
        with patch.object(runner, "Broker", wraps=runner.Broker) as broker:
            on = self.simulate()
        models = broker.call_args.args[1]
        self.assertEqual(models.circuit.band_pct, bands)  # the band reached the broker
        self.assertEqual(filled(on), [])  # the upper lock blocks the buy that day
        self.assertIn(f"CIRCUIT_LOCK:{t}", on["warnings"]["counts"])
        self.assertIn("circuit locks on (band", " ".join(on["labels"]))


class DividendsFile(Runner):
    def test_missing_dividends_file_is_labelled(self):
        """No backtest/data/dividends.csv: the run says so in its labels (Dividends.load marks it), not silently; with the file, no label."""
        path = Path(self.cfg["paths"]["data"]) / "dividends.csv"
        self.assertFalse(path.exists())
        self.assertFalse(Dividends.load(path).found)
        self.assertIn(report.NO_DIVIDENDS_LABEL, self.simulate()["labels"])
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"Ticker": ["L1"], "ExDate": [self.days[450]], "Amount": [1.0]}).to_csv(path, index=False)
        self.assertTrue(Dividends.load(path).found)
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
        with self.assertRaisesRegex(runner.Refused, "regime.minRows: the index has 101 rows"):
            self.simulate(start=self.days[100], end=self.days[150])

    def test_risk_buckets_that_differ_from_the_universe_are_refused(self):
        real = config.app_configs

        def one_bucket(cfg):
            risk, analyst = real(cfg)
            return {**risk, "buckets": risk["buckets"][:1]}, analyst

        with patch.object(runner.config, "app_configs", one_bucket), self.assertRaisesRegex(ValueError, "differ from the universe buckets"):
            self.simulate(end=self.days[405])

    def test_a_strategy_without_nav_is_an_error(self):
        class NoNav:
            name, version = "no_nav", "1"

            def on_session(self, view):
                return Decision([], {"date": view.asof, "cash": view.cash}, [])

        self.cfg["strategy"]["name"] = "no_nav"
        with patch.dict(registry.STRATEGIES, {"no_nav": lambda cfg: NoNav()}):
            with self.assertRaisesRegex(ValueError, "strategy no_nav records no NAV"):
                self.simulate(end=self.days[405])


class IndexGaps(Runner):
    """A trading day the stored index lacks (as 2019-02-13 and 2019-03-29 in the real data) is still a session: the previous index
    close is carried, a BENCH_GAP warning names the day, and more than prep.BENCHMARK_MAX_GAP such days in a row stop the run."""

    def drop_index(self, days: list[str]) -> None:
        dropped = 0
        for f in Path(self.data_dir, "market").rglob("fresh/*.csv"):
            if f.stem == pit.INDEX_KEY:
                df = pd.read_csv(f, dtype={"Ticker": str, "Date": str})
                dropped += int(df.Date.isin(days).sum())
                df[~df.Date.isin(days)].to_csv(f, index=False)
        self.assertEqual(dropped, len(days))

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
        compat = config.apply_overlay(self.cfg, str(REPO / runner.COMPAT_OVERLAY))
        c = self.simulate(compat)  # compat follows the index's own dates: the two days are not sessions and nothing is carried
        self.assertEqual(c["window"]["sessions"], before["window"]["sessions"] - 2)
        self.assertFalse(any(k.startswith("BENCH_GAP") for k in c["warnings"]["counts"]))
        self.assertTrue(set(gaps).isdisjoint(c["curves"]["dates"]))

    def test_warm_up_gaps_are_carried_without_bench_gap_and_a_long_one_before_the_start_does_not_stop_the_run(self):
        """A short gap before the run's start is carried (the regime's index view does not depend on --start) but is not a session,
        so it raises no BENCH_GAP and no index-gap label; a gap longer than BENCHMARK_MAX_GAP wholly before the start is left as
        stored, and the run that starts after it finishes."""
        before = self.simulate()
        short, long = [self.days[350]], self.days[200:201 + prep.BENCHMARK_MAX_GAP]
        self.drop_index(short + long)
        r = self.simulate()
        self.assertEqual(r["window"]["sessions"], before["window"]["sessions"])
        self.assertFalse(any(k.startswith("BENCH_GAP") for k in r["warnings"]["counts"]))
        self.assertFalse(any(label.startswith("index gaps") for label in r["labels"]))
        with self.assertRaisesRegex(ValueError, f"no benchmark row for {long[0]} to {long[-1]}"):
            self.simulate(start=self.days[150])  # a start before the long gap stops on it

    def test_more_than_benchmark_max_gap_in_a_row_is_refused(self):
        n = prep.BENCHMARK_MAX_GAP
        gap = self.days[450:451 + n]
        self.drop_index(gap)
        with self.assertRaisesRegex(ValueError, f"no benchmark row for {gap[0]} to {gap[-1]}: {n + 1} consecutive trading days"):
            self.simulate()


class StrategyLabel(Runner):
    """strategy.label (default strategy.name) is the holdout key, the manifest's strategy, the strategy named on the line under the
    report's verdict and part of the run file name, so the simple designs (which run the live_rules class) meet their entries in the
    shipped holdout file."""

    def setUp(self):
        super().setUp()
        seeded = json.loads(SHIPPED_HOLDOUT.read_text(encoding="utf-8")) | {"start": self.hstart}
        self.hfile.write_text(json.dumps(seeded))

    def test_simple_overlay_runs_as_simple_and_cannot_reopen_without_a_reason(self):
        code, out, err = self.main("--overlay", "backtest/config/simple.json", "--start", self.days[400])
        self.assertEqual(code, 0, err)
        [path] = self.runs()
        self.assertTrue(path.name.startswith(f"run_simple_{self.days[400]}_{self.days[559]}_"))
        r = json.loads(path.read_text())
        self.assertEqual((r["manifest"]["strategy"], r["manifest"]["strategyClass"]), ("simple", "live_rules"))
        self.assertIn("opened 1 time(s) so far for strategy 'simple'", r["labels"][0])
        self.assertIn('<p class="sub">simple (live_rules, version 1) · ', path.with_suffix(".html").read_text(encoding="utf-8"))
        self.assertIn("run: simple ", out)
        self.tri()  # an opening needs the TRI
        before = self.hfile.read_bytes()
        with patch.object(runner, "simulate") as sim:
            code, _, err = self.main("--overlay", "backtest/config/simple.json", "--start", self.days[400], "--end", self.days[580],
                                     "--open-holdout")
        self.assertEqual(code, 1)
        self.assertIn("already been opened 1 time(s) for strategy 'simple'", err)
        self.assertIn("--reopen-holdout", err)
        sim.assert_not_called()
        self.assertEqual(self.hfile.read_bytes(), before)

    def test_stacked_designs_take_the_later_label(self):
        for name in ("simple_keep30", "simple_no_small"):
            cfg = runner.load_config(["backtest/config/simple.json", f"backtest/config/{name}.json"])
            self.assertEqual((config.strategy_label(cfg), cfg["strategy"]["name"]), (name, "live_rules"))
            self.assertEqual(Holdout(self.hfile).openings(config.strategy_label(cfg)), 1)
        self.assertEqual(config.strategy_label(runner.load_config()), "live_rules")
        self.assertEqual(config.strategy_label(runner.load_config(strategy="other")), "other")

    def test_strategy_flag_that_changes_the_class_drops_the_overlays_label(self):
        """--strategy NAME that changes the class away from the config's strategy.name runs under the label NAME, not an overlay's
        label (which named the class it was set with); the same class keeps the label, and an overlay naming both keeps both."""
        simple = "backtest/config/simple.json"
        cfg = runner.load_config([simple], strategy="other")
        self.assertEqual((config.strategy_label(cfg), cfg["strategy"]["name"]), ("other", "other"))
        self.assertNotIn("label", cfg["strategy"])
        cfg = runner.load_config([simple, "backtest/config/simple_keep30.json"], strategy="other")
        self.assertEqual(config.strategy_label(cfg), "other")
        cfg = runner.load_config([simple], strategy="live_rules")  # the class the label was set with: kept
        self.assertEqual((config.strategy_label(cfg), cfg["strategy"]["name"]), ("simple", "live_rules"))
        Path("both.json").write_text(json.dumps({"strategy": {"name": "other", "label": "other_v2"}}))
        for strategy in (None, "other"):
            cfg = runner.load_config(["both.json"], strategy=strategy)
            self.assertEqual((config.strategy_label(cfg), cfg["strategy"]["name"]), ("other_v2", "other"))
        self.assertEqual(config.strategy_label(runner.load_config(["both.json"], strategy="live_rules")), "live_rules")
        cfg = runner.load_config([simple], strategy="other")
        self.assertEqual(cfg["strategy"]["singlePath"], self.cfg["strategy"]["singlePath"])  # the rest of the block stays

    def test_label_is_validated(self):
        for bad in ("", "a/b", 3, "two words"):
            c = copy.deepcopy(self.cfg)
            c["strategy"]["label"] = bad
            with self.assertRaisesRegex(ValueError, "strategy.label"):
                config.validate(c)


class Fixes(Runner):
    """--fixes: design 16.1's table of how much each result-changing fix moves the result (Beast's first run)."""

    CASES = ["compat", "paise", "delist_grace", "single_path", "calendar_clock", "default"]
    SWITCHES = {  # engine.compat (the Calendar clock), ledger.paise, ledger.delistGraceSessions, strategy.singlePath
        "compat": (True, False, 0, True), "paise": (True, True, 0, True), "delist_grace": (True, False, 5, True),
        "single_path": (True, False, 0, True), "calendar_clock": (False, False, 0, True), "default": (False, True, 5, True)}

    @staticmethod
    def switches(cfg: dict) -> tuple:
        return cfg["engine"]["compat"], cfg["ledger"]["paise"], cfg["ledger"]["delistGraceSessions"], cfg["strategy"]["singlePath"]

    def test_fix_cases_switch_one_fix_at_a_time(self):
        cases = runner.fix_cases()
        self.assertEqual([c for c, _, _ in cases], self.CASES)
        for case, cfg, _ in cases:
            with self.subTest(case):
                config.validate(cfg)
                self.assertEqual(self.switches(cfg), self.SWITCHES[case])
                self.assertEqual((cfg["universe"]["mode"], cfg["ledger"]["writeOffShare"]), ("pit", 0.0))  # the test config is today's names
        sets = {c: s for c, _, s in cases}
        compat = {"engine.compat": True, "ledger.paise": False, "ledger.delistGraceSessions": 0, "universe.mode": "pit", "ledger.writeOffShare": 0.0}
        self.assertEqual(sets["compat"], compat)
        self.assertEqual(sets["paise"], compat | {"ledger.paise": True})
        self.assertEqual(sets["delist_grace"], compat | {"ledger.delistGraceSessions": 5})
        self.assertEqual(sets["single_path"], compat | {"strategy.singlePath": True})
        self.assertEqual(sets["calendar_clock"], compat | {"engine.compat": False})
        self.assertEqual(sets["default"], {"universe.mode": "pit", "ledger.writeOffShare": 0.0})
        self.assertTrue(runner.single_path(cases[0][1]))  # compat on the point-in-time universe already takes the single path

    def fake(self, navs: dict[str, float]):
        seen = []

        def simulate(plan, keep=None):
            seen.append(plan)
            n = navs[plan.label]
            return {"curves": {"navPreTax": [100000.0, n]}, "metrics": {"postTax": {"cagr": n / 1e6, "maxDrawdown": -0.1}},
                    "trades": [{}] * 3, "fills": [{}] * 7, "window": {"sessions": 2},
                    "manifest": {"start": plan.start, "end": plan.end, "configHash": "abcdef0123456789"}}
        return seen, simulate

    def test_fixes_runs_six_locked_cases_on_one_span_and_prints_every_row(self):
        navs = dict(zip(self.CASES, (100000.0, 100010.0, 99000.0, 100000.0, 101000.0, 102500.0), strict=True))
        seen, sim = self.fake(navs)
        written = []
        with patch.object(runner, "simulate", side_effect=sim), \
                patch.object(runner, "write", side_effect=lambda cfg, res, suffix="": written.append(suffix) or Path(f"r{suffix}.json")):
            code, out, err = self.main("--fixes", "--workers", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual([p.label for p in seen], self.CASES)
        self.assertEqual({(p.start, p.end, p.opened, p.holdout_start) for p in seen}, {(seen[0].start, self.days[559], False, self.hstart)})
        self.assertIsNotNone(seen[0].start)
        for p in seen:
            self.assertEqual(self.switches(p.cfg), self.SWITCHES[p.label])
        self.assertEqual(written, [f"_fixes_{c}" for c in self.CASES])
        rows = [line for line in out.splitlines() if line.split() and line.split()[0] in self.CASES]
        self.assertEqual([line.split()[0] for line in rows], self.CASES)
        self.assertIn("+2,500.00", rows[-1])
        self.assertIn("+2.500%", rows[-1])
        self.assertIn("-1,000.00", rows[2])
        self.assertIn("single_path: ", out)
        self.assertIn("the same config as compat", out)
        [table] = Path("backtest/data/runs").glob("fixes_*.json")
        self.assertEqual(table.name, f"fixes_{seen[0].start}_{self.days[559]}_abcdef01.json")
        got = json.loads(table.read_text())
        self.assertEqual([c["case"] for c in got["cases"]], self.CASES)
        self.assertEqual([c["changeInr"] for c in got["cases"]], [0.0, 10.0, -1000.0, 0.0, 1000.0, 2500.0])
        self.assertEqual(got["cases"][4]["sets"]["engine.compat"], False)
        self.assertEqual(got["holdoutStart"], self.hstart)
        self.assertIn(f"run: wrote {table}", out)

    def test_fixes_refuses_open_holdout(self):
        for extra in (["--open-holdout"], ["--open-holdout", "--reopen-holdout", "why"]):
            with patch.object(runner, "simulate") as sim:
                code, _, err = self.main("--fixes", *extra)
            self.assertEqual(code, 1)
            self.assertIn("--fixes with --open-holdout is refused", err)
            sim.assert_not_called()
        self.assertEqual(json.loads(self.hfile.read_text())["strategies"], {})
        code, _, err = self.main("--fixes", "--end", self.hstart)
        self.assertEqual(code, 1)
        self.assertIn("holdout is locked", err)


class Designs(Runner):
    """The simple design overlays reach the live rules: monthly, ten names a bucket, no small caps, keep down to rank 30."""

    def test_the_simple_designs_trade_monthly_and_the_no_small_caps_one_buys_no_small_cap(self):
        simple = "backtest/config/simple.json"
        for overlays in ([simple], [simple, "backtest/config/simple_no_small.json"]):
            cfg = runner.load_config(overlays)
            kept: list = []
            runner.simulate(runner.prepare(cfg, self.days[400], None), kept)
            fills = kept[0][0].fills
            buys = fills[fills.side == "BUY"]
            self.assertGreater(len(buys), 0, overlays)
            months = {d[:7] for d in buys.trade_date}
            self.assertLessEqual(len(set(buys.trade_date)), len(months) + 1)  # one rebalance a month (plus at most a carried-over fill)
            analyst = config.app_configs(cfg)[1]
            self.assertEqual(analyst["rebalance"]["schedule"], "monthly")
            if len(overlays) == 2:
                self.assertNotIn("SmallCap", set(buys.bucket))
                self.assertEqual(analyst["composition"]["LargeCap"], 0.6)
        analyst = config.app_configs(runner.load_config([simple, "backtest/config/simple_keep30.json"]))[1]
        self.assertEqual((analyst["selector"]["keepRank"], analyst["rebalance"]["schedule"]), (30, "monthly"))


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
        err = io.StringIO()
        with contextlib.redirect_stderr(err), patch.object(runner, "run_one") as run_one, patch.object(runner, "check") as check:
            code = runner.main(list(argv))
        run_one.assert_not_called()
        check.assert_not_called()
        return code, err.getvalue()

    def test_a_bad_command_line_exits_1_not_2(self):
        """argparse's own exit code 2 is the documented "busy" code, so a bad command line exits 1 with the usage."""
        for argv in (["--bogus"], ["--start"], ["--workers", "x"]):
            code, err = self.run_main(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("usage:", err)

    def test_removed_flags_say_what_replaced_them(self):
        for argv, hint in ((["--single"], "one run is the only mode now"),
                           (["--universe", "today"], "--overlay backtest/config/compare/today.json"),
                           (["--universe=today"], "--overlay backtest/config/compare/today.json"),
                           (["--no-auto-restart", "--start", "2020-01-01"], '{"ladder": {"autoRestart": {"enabled": false}}}')):
            code, err = self.run_main(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn(hint, err)
            self.assertIn("was removed", err)
        self.assertTrue(Path(REPO, "backtest/config/compare/today.json").exists())  # the path the hint names
        p = subprocess.run([sys.executable, "-m", "backtest.run", "--single"], cwd=REPO, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(p.returncode, 1, p.stderr)  # the process's exit code too, not argparse's 2
        self.assertIn("--single was removed", p.stderr)

    def test_the_no_auto_restart_overlay_in_the_hint_turns_the_restart_off(self):
        Path(self.tmp, "o.json").write_text(json.dumps({"ladder": {"autoRestart": {"enabled": False}}}))
        cfg = runner.load_config([str(Path(self.tmp, "o.json"))])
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
        self.bad(lambda c: c["execution"].update(circuitLocks=True), "replaced by execution.circuitBandPct")
        self.bad(lambda c: c["execution"].update(circuitBandPct={"LargeCap": 0}), "circuitBandPct")
        self.bad(lambda c: c["execution"].update(circuitBandPct={"Mega": 20}), "unknown", buckets)
        self.bad(lambda c: c["evaluation"].update(windowPassShare=0), "evaluation")
        self.bad(lambda c: c["ledger"].update(delistGraceSessions=-1), "ledger")
        for v in (-0.01, 1.01, True, "0.5"):
            self.bad(lambda c, v=v: c["ledger"].update(writeOffShare=v), "writeOffShare")
        self.bad(lambda c: c.update(broker={"profile": "angelone"}), "broker was removed")
        ok = copy.deepcopy(self.cfg)
        ok["execution"].update(volumeCapPct={"LargeCap": 1, "SmallCap": 0.5},
                               slippage={"model": "sqrt", "k": {"LargeCap": 5, "MidCap": 10, "SmallCap": 20}})
        config.validate(ok, buckets=buckets)
        risk = {"buckets": buckets, "costs": {}}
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
        c["bhav"]["from"] = "not a date"
        config.validate(c, config.RUN_SECTIONS)
        with self.assertRaisesRegex(ValueError, "bhav"):
            config.validate(c)


if __name__ == "__main__":
    unittest.main()
