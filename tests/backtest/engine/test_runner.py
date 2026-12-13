"""The runner and CLI (backtest/run.py) on the synthetic app tree: the holdout lock (Review Focus 4), overlays, compare, the manifest,
the benchmark choice and the config blocks it validates. Every holdout file here is a temp path; the shipped one must not change."""

import contextlib
import copy
import io
import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.strategy import registry
from app.strategy.base import Decision
from backtest import config, pit, prep, world
from backtest import run as runner
from backtest.dividends import Dividends
from backtest.engine import loop, report
from backtest.engine.evaluation import Holdout
from tests.backtest.helpers import repo_config
from tests.backtest.test_targets import BUCKETS, World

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

    def test_manifest_fields(self):
        code, out, err = self.main("--start", self.days[400], "--losses")
        self.assertEqual(code, 0, err)
        [path] = self.runs()
        r = json.loads(path.read_text())
        m = r["manifest"]
        self.assertEqual(set(m), set(runner.MANIFEST_KEYS))
        self.assertEqual(set(runner.MANIFEST_KEYS), {"gitCommit", "configHash", "dataHash", "strategy", "strategyVersion", "engineVersion", "python",
                                                     "packages", "start", "end", "wallSeconds"})
        self.assertEqual(set(m["packages"]), {"numpy", "pandas", "pyarrow"})
        self.assertEqual((m["strategy"], m["strategyVersion"], m["engineVersion"]), ("live_rules", "1", runner.ENGINE_VERSION))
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
        risk, analyst = world.app_configs(self.cfg)
        compat = world.apply_overlay(self.cfg, str(REPO / runner.COMPAT_OVERLAY))
        config.validate(compat)  # compat.json loads and validates as an overlay
        for ov in runner.DEFAULT_COMPARE:
            config.validate(world.apply_overlay(self.cfg, str(REPO / ov)))
        self.assertFalse(runner.build_strategy(compat, risk, analyst).single_path)  # compat on today's names
        pit_compat = world.deep_merge(compat, {"universe": {"mode": "pit"}})
        self.assertTrue(runner.build_strategy(pit_compat, risk, analyst).single_path)  # compat point-in-time keeps the config value
        self.assertTrue(runner.build_strategy(self.cfg, risk, analyst).single_path)  # not compat: the config value
        off = world.deep_merge(pit_compat, {"strategy": {"singlePath": False}})
        self.assertFalse(runner.build_strategy(off, risk, analyst).single_path)
        r = self.simulate(compat)
        self.assertIn("per-bucket window (compat)", " ".join(r["labels"]))
        self.assertIn("compat sessions", " ".join(r["labels"]))


class Benchmark(Runner):
    def test_missing_tri_uses_the_price_index_with_a_label(self):
        r = self.simulate()
        self.assertEqual(r["benchmark"], "price")
        self.assertIn(runner.PRICE_BENCH_LABEL, r["labels"])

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

    def tri(self, first: int, last: int) -> None:
        idx = pit.PitData.load(self.data_dir, list(BUCKETS)).index
        idx = idx[(idx.Date >= self.days[first]) & (idx.Date <= self.days[last])]
        path = Path("backtest/data/benchmark/nifty50_tri.parquet")
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"Date": idx.Date, "Close": idx.Close * 1.5}).to_parquet(path, index=False)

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

    def test_a_strategy_without_nav_is_an_error(self):
        class NoNav:
            name, version = "no_nav", "1"

            def on_session(self, view):
                return Decision([], {"date": view.asof, "cash": view.cash}, [])

        self.cfg["strategy"]["name"] = "no_nav"
        with patch.dict(registry.STRATEGIES, {"no_nav": lambda cfg: NoNav()}):
            with self.assertRaisesRegex(ValueError, "strategy no_nav records no NAV"):
                self.simulate(end=self.days[405])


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
        self.bad(lambda c: c["execution"].update(circuitLocks=True), "no price-band history")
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
