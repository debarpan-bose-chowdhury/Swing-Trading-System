"""The run report (backtest/engine/report.py): the JSON (schemaVersion 2, every section a run report holds, JSON-safe) and the one-file HTML
(self-contained, escaped, the verdict first). Built from a synthetic loop.Result; offline, no simulation."""

import json
import math
import os
import re
import sys
import tempfile
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from app.adapters.record import NAV_COLS
from backtest.engine import loop, report
from evaluator import api as evaluator
from evaluator.core import verdict as evaluation
from portfolio.api import holding_is_long
from portfolio.sim import FILL_COLS
from tests.backtest.helpers import repo_config, weekdays

EVIL = "<script>alert(1)</script>"
SECTIONS = {"schemaVersion", "headline", "manifest", "config", "verdict", "holdoutStart", "holdout", "labels", "window", "benchmark",
            "benchmarkName", "metrics", "perYear", "stress", "windows", "curves", "fills", "trades", "costs", "tax", "warnings", "restarts",
            "dividendsInr", "delisted"}


def synthetic(n: int = 800) -> tuple[loop.Result, pd.Series]:
    """A run of n weekdays from 2020: a wavy rising NAV, an index, round trips in two names (one with a hostile name), warnings."""
    days = weekdays("2020-01-01", n)
    t = np.arange(n)
    nav_v = 1_000_000 * (1 + 0.0004 * t + 0.03 * np.sin(t / 40))
    idx_v = 10_000 * (1 + 0.0003 * t + 0.02 * np.sin(t / 55))
    nav = pd.DataFrame({"date": days, "positions_value": nav_v * 0.8, "cash": nav_v * 0.2, "nav": nav_v, "flow": 0.0, "twr_index": nav_v / nav_v[0],
                        "bench_close": idx_v, "active_regime": "BULL", "rung": 0}, columns=NAV_COLS)
    rows, reasons = [], []
    for k, i in enumerate(range(10, n - 40, 60)):
        name = EVIL if k % 2 else "ABC"
        rows.append([days[i], name, "LargeCap", "BUY", 10, 100.0 + k, 2.5, days[i]])
        rows.append([days[i + 30], name, "LargeCap", "SELL", 10, 104.0 + k * (1 if k % 3 else -1), 2.5, days[i]])
        reasons += ["ENTRY", "STOP" if k % 3 == 0 else "REBALANCE"]
    fills = pd.DataFrame(rows, columns=FILL_COLS)
    r = loop.Result(nav, fills, reasons, Counter({"DELIST_GRACE:ABC": 3, "DELIST_GRACE:XYZ": 1, "VOLUME_CAP:ABC": 2, "NEW_KIND:Q": 1}),
                    [{"amountInr": 12.5}], [], ["2021-03-05"])
    return r, pd.Series(idx_v * 1.3, index=days)


def build(n: int = 800, kind: str = "tri", holdout="not opened", excess=None, bench_gap: bool = False, **over) -> dict:
    r, bench = synthetic(n)
    if bench_gap:
        bench = bench.drop(bench.index[5])
    cfg, ecfg = repo_config(), evaluator.settings({})
    taxes = evaluator.tax_by_year(r.fills, cfg=ecfg)
    post = evaluator.post_tax_curve(r.nav, taxes)
    if kind == "price":
        bench = pd.Series(r.nav.bench_close.to_numpy(float), index=list(r.nav.date))
    win = evaluation.windows(post, bench, ecfg["tax"]["schedule"], 1, 1, days=252, is_long=holding_is_long)
    kw = dict(config={"backtest": cfg, "evaluator": ecfg, "risk": {"surveillance": {"url": "https://example.invalid/list.csv"}}, "analyst": {}},
              manifest={"strategy": "live_rules", "strategyVersion": "1", "engineVersion": "1", "start": r.nav.date.iloc[0],
                        "end": r.nav.date.iloc[-1], "wallSeconds": float("nan"), "probe": float("inf")},
              labels=["Holdout locked", report.TODAY_LABEL, report.SPLIT_LABEL, report.WINDOWS_LABEL, report.NO_DIVIDENDS_LABEL],
              taxes=taxes, post_tax=post, bench=bench, bench_kind=kind, windows_df=win,
              verdict=evaluator.verdict(win, excess, ecfg), holdout=holdout, holdout_start="2023-01-02", capital=1_000_000.0)
    return report.build(r, **(kw | over))


class Text(HTMLParser):
    """The page's text pieces in order, outside <style>."""

    def __init__(self):
        super().__init__()
        self.pieces, self.skip = [], False

    def handle_starttag(self, tag, attrs):
        self.skip = tag == "style"

    def handle_endtag(self, tag):
        self.skip = False

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.pieces.append(data.strip())


def text_of(page: str) -> list[str]:
    p = Text()
    p.feed(page)
    return p.pieces


class Report(unittest.TestCase):
    def setUp(self):
        old = os.getcwd()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.chdir(tmp.name)  # the tests write relative paths (runs/x.json); keep them in a temporary folder
        self.addCleanup(os.chdir, old)

    def test_html_is_self_contained(self):
        page = report.html_page(build())
        self.assertNotIn("http", page.lower())  # no web address anywhere (the risk config's address is left out of the page)
        self.assertNotIn("<script", page.lower())
        for ref in ("src=", "href=", "<link", "@import", "url("):
            self.assertNotIn(ref, page)
        self.assertIn("<svg", page)
        self.assertIn("<style>", page)
        self.assertIn("prefers-color-scheme: dark", page)

    def test_verdict_on_first_line_of_html(self):
        rep = build()
        pieces = text_of(report.html_page(rep))
        self.assertTrue(rep["headline"].startswith("Verdict: windows: "))
        self.assertIn("holdout: not opened", rep["headline"])
        self.assertEqual(pieces[:2], [rep["headline"], rep["headline"]])  # the <title>, then the first text of the page
        won = sum(w["won"] for w in rep["windows"])
        self.assertIn(f"({won} of {len(rep['windows'])} beat the taxed Nifty 50 TRI; need 60%)", rep["headline"])

    def test_json_round_trips(self):
        rep = build(bench_gap=True)
        self.assertEqual(json.loads(json.dumps(rep)), rep)
        path = report.write_json(rep, Path("runs/x.json"))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), rep)
        html_path = report.write_html(rep, Path("runs/x.html"))
        self.assertEqual(html_path.read_text(encoding="utf-8"), report.html_page(rep))

    def test_every_spec_section_is_present(self):
        rep = build()
        self.assertEqual(set(rep), SECTIONS)
        self.assertEqual(rep["schemaVersion"], 2)
        m = rep["metrics"]
        for side in ("preTax", "postTax"):
            for k in ("cagr", "vol", "sharpe", "sortino", "calmar", "maxDrawdown", "maxDrawdownDays", "timeUnderWaterDays", "profitFactor",
                      "winRate", "avgWin", "avgLoss", "expectancy", "exposure", "turnover", "chargesShare", "trades", "sharpeTV", "sortinoTV"):
                self.assertIn(k, m[side])
            self.assertEqual(set(m[side]["vsBenchmark"]), set(report.VS_BENCH))
        self.assertIsNotNone(m["postTax"]["vsBenchmark"]["excessCagr"])
        self.assertEqual(set(rep["perYear"]), {"preTax", "postTax", "benchmark"})
        c = rep["curves"]
        self.assertEqual(len(c["dates"]), 800)
        for k in ("navPreTax", "navPostTax", "benchmark", "priceIndex"):
            self.assertEqual(len(c[k]), 800, k)
        self.assertLess(c["navPostTax"][-1], c["navPreTax"][-1])  # tax came off the post-tax curve
        self.assertEqual(set(rep["fills"][0]), set(FILL_COLS) | {"reason"})
        t = rep["trades"][0]
        self.assertEqual(set(t), {"ticker", "bucket", "entryDate", "exitDate", "qty", "entryPrice", "exitPrice", "pnlInr", "return",
                                  "holdingDays", "longTerm", "entryReason", "exitReason"})
        self.assertEqual((t["ticker"], t["entryReason"], t["exitReason"], t["qty"]), ("ABC", "ENTRY", "STOP", 10))
        self.assertAlmostEqual(t["pnlInr"], (104.0 - 100.0) * 10 - 5.0)  # after the buy and sell charges
        self.assertEqual(len(rep["trades"]), len(rep["fills"]) // 2)
        self.assertEqual(rep["costs"]["chargesInr"], round(2.5 * len(rep["fills"]), 2))
        self.assertEqual(rep["costs"]["chargesShare"], round(2.5 * len(rep["fills"]) / 1_000_000, 6))
        self.assertEqual(rep["costs"]["taxInr"], round(sum(x["taxInr"] for x in rep["tax"].values()), 2))
        self.assertEqual((rep["dividendsInr"], rep["restarts"], rep["delisted"]), (12.5, ["2021-03-05"], []))
        self.assertTrue(rep["windows"])
        self.assertEqual(set(rep["stress"]), set(rep["config"]["backtest"]["stress"]))
        self.assertEqual(rep["config"]["evaluator"]["pass"]["windowPassShare"], 0.6)
        page = report.html_page(rep)
        for heading in ("Summary against the Nifty 50 TRI", "Equity and drawdown", "Returns per calendar year", "Rolling windows", "Holdout",
                        "Trades", "Charges and tax", "Warnings and labels", "Manifest and config"):
            self.assertIn(f"<h2>{heading}</h2>", page)
        self.assertIn("<details><summary>2020:", page)  # trades grouped by exit year
        # the verdict's tax asymmetry is disclosed beside the windows (and the holdout section) on every page
        windows = page[page.index("<h2>Rolling windows</h2>"):page.index("<h2>Holdout</h2>")]
        self.assertIn("taxed as if sold at each window or holdout end", windows)
        self.assertIn("tilts pass/fail toward the strategy", windows)

    def test_nan_becomes_null(self):
        rep = build(bench_gap=True)
        self.assertIsNone(rep["manifest"]["wallSeconds"])
        self.assertIsNone(rep["manifest"]["probe"])
        self.assertIsNone(rep["curves"]["benchmark"][5])  # the benchmark has no row that day
        text = json.dumps(rep)
        for bad in ("NaN", "Infinity"):
            self.assertNotIn(bad, text)
        report.write_json(rep, Path("x.json"))  # allow_nan=False: would raise on a NaN left behind
        self.assertEqual(report.clean({"a": (np.float64("nan"), np.int64(3), np.bool_(True), pd.Timestamp("2024-01-05"), pd.NaT)}),
                         {"a": [None, 3, True, "2024-01-05", None]})

    def test_reasons_out_of_step_with_the_fills_are_refused(self):
        r, bench = synthetic()
        r.reasons.pop()
        with self.assertRaisesRegex(ValueError, "row-aligned"):
            report.round_trips(r.fills, r.reasons)
        with patch.object(sys.modules[__name__], "synthetic", lambda n: (r, bench)), self.assertRaisesRegex(ValueError, "row-aligned"):
            build()

    def test_delist_grace_warning_in_both_outputs(self):
        rep = build()
        kinds = {k["kind"]: k for k in rep["warnings"]["kinds"]}
        self.assertEqual(set(kinds), {"DELIST_GRACE", "VOLUME_CAP", "NEW_KIND"})
        g = kinds["DELIST_GRACE"]
        self.assertEqual((g["count"], g["names"], g["examples"]), (4, 2, ["ABC", "XYZ"]))
        self.assertIn("no price row on a session", g["meaning"])
        self.assertIn("grace period", g["meaning"])
        self.assertEqual(kinds["NEW_KIND"]["meaning"], report.OTHER_WARNING)
        self.assertEqual(rep["warnings"]["counts"]["DELIST_GRACE:ABC"], 3)
        page = report.html_page(rep)
        self.assertIn("<td class=\"t\">DELIST_GRACE</td>", page)
        self.assertIn(report.e(g["meaning"]), page)
        self.assertIn("VOLUME_CAP", page)

    def test_holdout_opening_and_reason_on_the_first_line(self):
        opened = {"start": "2022-01-03", "opening": 2, "reason": "new data <b>", "span": ["2022-01-03", "2023-01-27"], "cagr": 0.1,
                  "benchCagr": 0.05, "excess": 0.05}
        rep = build(holdout=opened, excess=0.05)
        self.assertTrue(rep["headline"].endswith(" · holdout opening 2, reason: new data <b>"))
        self.assertEqual(rep["verdict"]["windows"], "passed")  # the synthetic run wins every window
        self.assertTrue(rep["headline"].startswith("Verdict: PASS — beat the Nifty 50 TRI on the holdout and in 3 of 3 windows (need 60%)"))
        page = report.html_page(rep)
        self.assertEqual(text_of(page)[1], rep["headline"])
        self.assertIn("reason: new data &lt;b&gt;", page)
        self.assertNotIn("new data <b>", page)
        failed = build(holdout=opened | {"excess": -0.01}, excess=-0.01)
        self.assertTrue(failed["headline"].startswith("Verdict: FAIL — holdout: failed, windows: "))

    def test_an_address_in_the_reason_leaves_the_rest_of_the_first_line(self):
        opened = {"start": "2022-01-03", "opening": 3, "reason": "retry after https://example.org/x fixed the feed", "span": None,
                  "cagr": 0.1, "benchCagr": 0.05, "excess": 0.05}
        rep = build(holdout=opened, excess=0.05, verdict={"windows": "passed", "windowShare": 0.7, "holdout": "passed", "pass": True})
        self.assertIn("https://example.org/x", rep["headline"])  # the JSON keeps the address
        page = report.html_page(rep)
        title, h1 = text_of(page)[:2]
        self.assertEqual(title, h1)
        self.assertTrue(h1.startswith("Verdict: PASS — beat the Nifty 50 TRI on the holdout and in "))
        self.assertTrue(h1.endswith(" · holdout opening 3, reason: retry after (address left out) fixed the feed"))
        self.assertNotIn("http", page.lower())
        self.assertNotIn("example.org", page)
        self.assertNotIn("://", page)

    def test_a_plain_https_word_does_not_blank_the_line(self):
        opened = {"start": "2022-01-03", "opening": 2, "reason": "retry after the https fetch fix", "span": None, "cagr": 0.1,
                  "benchCagr": 0.05, "excess": 0.05}
        rep = build(holdout=opened, excess=0.05, verdict={"windows": "passed", "windowShare": 0.7, "holdout": "passed", "pass": True})
        page = report.html_page(rep)
        title, h1 = text_of(page)[:2]
        self.assertEqual(title, h1)
        self.assertTrue(h1.startswith("Verdict: PASS — "))
        self.assertTrue(h1.endswith(" · holdout opening 2, reason: retry after the (address left out) fetch fix"))
        self.assertNotIn("http", page.lower())

    def test_only_the_address_is_scrubbed(self):
        self.assertEqual(report._no_urls({"a": ["see www.example.org/a and ftp://x.y/z, then HTTP://Q.r", 3], "b": "plain"}),
                         {"a": ["see (address left out) and (address left out) then (address left out)", 3], "b": "plain"})

    def test_a_pass_reads_pass(self):
        rep = build(holdout={"start": "2022-01-03", "opening": 1, "reason": None, "span": None, "cagr": None, "benchCagr": None, "excess": 0.02},
                    excess=0.02, verdict={"windows": "passed", "windowShare": 0.7, "holdout": "passed", "pass": True})
        self.assertTrue(rep["headline"].startswith("Verdict: PASS — beat the Nifty 50 TRI on the holdout and in "))
        self.assertTrue(rep["headline"].endswith("(need 60%) · holdout opening 1"))
        self.assertIn('<h1 class="pass">', report.html_page(rep))

    def test_a_hostile_ticker_is_escaped(self):
        rep = build()
        self.assertIn(EVIL, [t["ticker"] for t in rep["trades"]])  # the JSON keeps the name as it is
        page = report.html_page(rep)
        self.assertNotIn(EVIL, page)
        self.assertIn(report.e(EVIL), page)

    def test_turnover_and_charges_share_are_labelled(self):
        rep = build()
        d = rep["metrics"]["definitions"]
        self.assertIn("two-sided", d["turnover"])
        self.assertIn("per year", d["turnover"])
        self.assertEqual(d["chargesShare"], "total charges / starting capital")
        self.assertIn("from TradingView docs: monthly returns, 2% annual risk-free", d["sharpeTV"])
        self.assertIn("from TradingView docs: monthly returns, 2% annual risk-free", d["sortinoTV"])
        self.assertIn("sqrt(252), risk-free 5.50%", d["sharpe"])
        page = report.html_page(rep)
        for text in ("Turnover (two-sided, per year)", "Charges / starting capital", report.e(d["turnover"]), report.e(d["chargesShare"])):
            self.assertIn(text, page)

    def test_price_index_is_a_second_line_only_beside_the_tri(self):
        tri = build(kind="tri")
        self.assertEqual(len(tri["curves"]["priceIndex"]), 800)
        page = report.html_page(tri)
        self.assertIn('<li><span class="key k4"></span>Nifty 50 price index, scaled to the starting NAV</li>', page)
        self.assertIn('<path class="ln s4 dash"', page)
        price = build(kind="price")
        self.assertIsNone(price["curves"]["priceIndex"])
        self.assertEqual(price["benchmarkName"], "Nifty 50 price index")
        page = report.html_page(price)
        self.assertNotIn('class="key k4"', page)  # the benchmark is the price index itself: one line, no second
        self.assertNotIn('class="ln s4', page)
        self.assertIn("Summary against the Nifty 50 price index", page)

    def test_charts_draw_at_most_max_points(self):
        rep = build(n=2600)
        page = report.html_page(rep)
        paths = re.findall(r'<path class="ln[^"]*" d="([^"]+)"', page)
        self.assertGreaterEqual(len(paths), 5)  # equity: post, benchmark, pre, price index; drawdown: two
        for d in paths:
            self.assertLessEqual(len(re.findall(r"[ML]", d)), report.MAX_POINTS)
        self.assertEqual(len(rep["curves"]["dates"]), 2600)  # the JSON keeps every day
        dd = report._drawdown(rep["curves"]["navPostTax"])
        worst = min(v for v in dd if v is not None)
        self.assertTrue(math.isfinite(worst) and worst < 0)


if __name__ == "__main__":
    unittest.main()
