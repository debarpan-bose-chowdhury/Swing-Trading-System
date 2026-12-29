"""The one tax rule (moved from the backtest's and the Engine's tests on 28 Dec 2026): the dated schedule by sale date, the netting,
the exemption, the post-tax curve, STT added back for both, and the live estimate."""

import unittest

import pandas as pd

from evaluator import api
from evaluator.core import tax

SCHEDULE = api.settings({})["tax"]["schedule"]
JOURNAL_COLS = ["trade_id", "ticker", "qty", "entry_date", "entry_price", "exit_date", "exit_price", "pl", "pl_pct", "est_charges", "net_pl",
                "source", "term"]


def fill(date, ticker, side, qty, price, charges, entry=""):
    return {"trade_date": date, "ticker": ticker, "bucket": "LargeCap", "side": side, "qty": qty, "price": price, "charges": charges,
            "book_entry_date": entry}


def by_year(fills):
    """The backtest's tax of a fill list with no STT to add back (the tests' fills carry no charges)."""
    return api.tax_by_year(pd.DataFrame(fills) if isinstance(fills, list) else fills, stt_pct=0.0)


class BacktestTax(unittest.TestCase):
    def test_small_long_term_gain_is_inside_the_exemption(self):
        f = pd.DataFrame([fill("2024-01-02", "A", "BUY", 10, 100.0, 0.0), fill("2025-01-10", "A", "SELL", 10, 120.0, 0.0)])
        t = by_year(f)["2024-25"]
        self.assertEqual((t["netLongTermGainInr"], t["taxInr"]), (200.0, 0.0))

    def test_short_term_rate_by_sale_date_across_the_july_2024_change(self):
        f = pd.DataFrame([fill("2024-05-01", "A", "BUY", 1, 100.0, 0.0), fill("2024-06-03", "A", "SELL", 1, 1100.0, 0.0),
                          fill("2024-08-01", "B", "BUY", 1, 100.0, 0.0), fill("2024-09-02", "B", "SELL", 1, 1100.0, 0.0)])
        t = by_year(f)["2024-25"]
        self.assertAlmostEqual(t["stcgTaxInr"], 0.15 * 1000 + 0.20 * 1000)
        self.assertAlmostEqual(t["taxInr"], 350 * 1.04)

    def test_long_term_exempt_before_2018_and_taxed_after(self):
        old = pd.DataFrame([fill("2016-01-04", "A", "BUY", 1, 100.0, 0.0), fill("2017-08-01", "A", "SELL", 1, 500000.0, 0.0)])
        self.assertEqual(by_year(old)["2017-18"]["taxInr"], 0.0)
        new = pd.DataFrame([fill("2019-01-01", "A", "BUY", 1, 100.0, 0.0), fill("2020-06-01", "A", "SELL", 1, 300100.0, 0.0)])
        t = by_year(new)["2020-21"]
        self.assertAlmostEqual(t["ltcgTaxInr"], 0.10 * (300000 - 100000))

    def test_short_term_loss_offsets_long_term_gain_but_not_the_reverse(self):
        f = pd.DataFrame([fill("2024-01-02", "L", "BUY", 1, 200000.0, 0.0), fill("2025-02-03", "L", "SELL", 1, 400000.0, 0.0),
                          fill("2024-11-01", "S", "BUY", 1, 1000.0, 0.0), fill("2025-01-06", "S", "SELL", 1, 500.0, 0.0)])
        t = by_year(f)["2024-25"]
        self.assertAlmostEqual(t["netLongTermGainInr"], 199500.0)
        self.assertAlmostEqual(t["ltcgTaxInr"], 0.125 * (199500 - 125000))
        lossy = pd.DataFrame([fill("2024-01-02", "L", "BUY", 1, 200000.0, 0.0), fill("2025-02-03", "L", "SELL", 1, 100000.0, 0.0),
                              fill("2024-11-01", "S", "BUY", 1, 1000.0, 0.0), fill("2025-01-06", "S", "SELL", 1, 1500.0, 0.0)])
        self.assertAlmostEqual(by_year(lossy)["2024-25"]["stcgTaxInr"], 0.20 * 500)  # a long-term loss shelters nothing

    def test_post_tax_curve_steps_down_on_the_last_day_of_the_financial_year(self):
        days = ["2025-03-27", "2025-03-28", "2025-04-01", "2025-04-02"]
        nav = pd.DataFrame({"date": days, "nav": [100.0] * 4})
        post = tax.post_tax_curve(nav, {"2024-25": {"taxInr": 10.0}})
        self.assertEqual(list(post), [100.0, 90.0, 90.0, 90.0])
        partial = tax.post_tax_curve(nav, {"2025-26": {"taxInr": 5.0}})  # the year is still running: charged on the last simulated day
        self.assertEqual(list(partial), [100.0, 100.0, 100.0, 95.0])

    def test_stt_is_added_back_to_the_backtest_gain_too(self):
        """Before 28 Dec 2026 the backtest taxed the P&L after STT (too low); the one rule adds it back, as the live estimate did."""
        f = pd.DataFrame([fill("2024-08-01", "A", "BUY", 100, 1000.0, 100.0), fill("2024-09-02", "A", "SELL", 100, 1100.0, 110.0)])
        t = api.tax_by_year(f, stt_pct=0.001)["2024-25"]
        self.assertAlmostEqual(t["realisedNetPlInr"], 10000.0 - 210.0)
        self.assertAlmostEqual(t["netShortTermGainInr"], 10000.0 - 210.0 + 0.001 * 100 * (1000.0 + 1100.0))
        self.assertAlmostEqual(t["stcgTaxInr"], 0.20 * 10000.0, places=6)  # the STT (210) was the only charge: the gross gain is taxed

    def test_the_rows_in_force_by_date(self):
        self.assertEqual(tax.row_at(SCHEDULE, "2000-01-01")["from"], "2007-04-01")  # earlier dates: the first row
        self.assertEqual([tax.row_at(SCHEDULE, d)["stcgPct"] for d in ("2008-03-31", "2008-04-01")], [0.10, 0.15])
        self.assertEqual(tax.row_at(SCHEDULE, "2024-07-22")["stcgPct"], 0.15)
        self.assertEqual(tax.row_at(SCHEDULE, "2024-07-23")["stcgPct"], 0.20)


class JournalEnv(unittest.TestCase):
    def journal(self, rows):
        out = []
        for i, (ticker, entry, exit_, entry_price, exit_price, qty, source) in enumerate(rows):
            net = (exit_price - entry_price) * qty - 10
            out.append(
                {
                    **dict.fromkeys(JOURNAL_COLS, ""),
                    "trade_id": f"{ticker}-{exit_}-{i}",
                    "ticker": ticker,
                    "qty": qty,
                    "entry_date": entry,
                    "entry_price": entry_price,
                    "exit_date": exit_,
                    "exit_price": exit_price,
                    "net_pl": net,
                    "pl": net + 10,
                    "est_charges": 10,
                    "source": source,
                }
            )
        return pd.DataFrame(out, columns=JOURNAL_COLS).astype(str)


class LiveEstimate(JournalEnv):
    NAVS = pd.DataFrame({"date": ["2026-05-01", "2026-06-01"], "nav": [100000.0, 200000.0]})

    def est(self, rows, positions=(), asof="2026-10-02"):
        return api.tax_estimate(self.journal(rows), self.NAVS, list(positions), asof, stt_pct=0.0)

    def test_stt_is_not_deducted_from_the_taxed_gain(self):
        """D26: the estimate taxed the P&L after STT, which section 48 does not allow as a cost, so it came out too low."""
        journal = self.journal([("A", "2026-04-10", "2026-05-10", 100.0, 120.0, 5000, "FILLS")])  # gross 100,000; STT 0.1% of 1,100,000
        journal["net_pl"] = 98900.0
        r = api.tax_estimate(journal, self.NAVS, [], "2026-10-02", stt_pct=0.001)["2026-27"]
        self.assertAlmostEqual(r["netShortTermGainInr"], 100000.0)
        self.assertAlmostEqual(r["estimatedTaxInr"], 20800.0, places=2)  # 20,571.20 before
        self.assertAlmostEqual(r["postTaxPlInr"], 98900.0 - 20800.0, places=2)  # the P&L stays net of STT

    def test_financial_year_labels(self):
        self.assertEqual([tax.fy(d) for d in ("2026-03-31", "2026-04-01", "2026-12-31", "2027-03-31")], ["2025-26", "2026-27", "2026-27", "2026-27"])

    def test_short_term_gain_is_taxed_at_20_percent_plus_cess(self):
        r = self.est([("A", "2026-04-10", "2026-05-10", 100.0, 200.0, 1000, "FILLS")])["2026-27"]  # net 99,990
        self.assertAlmostEqual(r["netShortTermGainInr"], 99990.0)
        self.assertAlmostEqual(r["stcgTaxInr"], 19998.0)
        self.assertAlmostEqual(r["cessInr"], 19998.0 * 0.04, places=1)
        self.assertAlmostEqual(r["estimatedTaxInr"], 19998.0 * 1.04, places=1)
        self.assertAlmostEqual(r["postTaxPlInr"], 99990.0 - 19998.0 * 1.04, places=1)
        self.assertAlmostEqual(r["postTaxPctOfAvgNav"], r["postTaxPlInr"] / 150000.0, places=4)
        self.assertTrue(r["estimate"] and "not tax advice" in r["note"])

    def test_long_term_gain_is_taxed_only_above_the_1_25_lakh_exemption(self):
        r = self.est([("A", "2024-04-10", "2026-05-10", 100.0, 400.0, 600, "FILLS")])["2026-27"]  # net 179,990
        self.assertAlmostEqual(r["netLongTermGainInr"], 179990.0)
        self.assertAlmostEqual(r["ltcgTaxInr"], (179990 - 125000) * 0.125, places=2)
        small = self.est([("A", "2024-04-10", "2026-05-10", 100.0, 200.0, 1000, "FILLS")])["2026-27"]  # net 99,990 under the exemption
        self.assertEqual((small["ltcgTaxInr"], small["estimatedTaxInr"]), (0.0, 0.0))

    def test_short_term_loss_offsets_short_and_long_term_gains(self):
        r = self.est([("A", "2026-04-10", "2026-05-10", 100.0, 150.0, 1000, "FILLS"),   # ST +49,990
                      ("B", "2026-04-10", "2026-05-11", 100.0, 70.0, 1000, "FILLS"),    # ST -30,010
                      ("C", "2024-04-10", "2026-05-12", 100.0, 400.0, 600, "FILLS")])["2026-27"]  # LT +179,990
        self.assertAlmostEqual(r["netShortTermGainInr"], 19980.0)
        self.assertAlmostEqual(r["stcgTaxInr"], 3996.0)
        self.assertAlmostEqual(r["ltcgTaxInr"], (179990 - 125000) * 0.125, places=2)

    def test_short_term_loss_beyond_short_gains_reduces_long_term_gain(self):
        r = self.est([("B", "2026-04-10", "2026-05-11", 100.0, 20.0, 1000, "FILLS"),     # ST -80,010
                      ("C", "2024-04-10", "2026-05-12", 100.0, 400.0, 1000, "FILLS")])["2026-27"]  # LT +299,990
        self.assertAlmostEqual(r["netLongTermGainInr"], 299990 - 80010)
        self.assertEqual(r["stcgTaxInr"], 0.0)

    def test_long_term_loss_never_offsets_short_term_gain(self):
        r = self.est([("A", "2026-04-10", "2026-05-10", 100.0, 200.0, 1000, "FILLS"),    # ST +99,990
                      ("C", "2024-04-10", "2026-05-12", 400.0, 100.0, 1000, "FILLS")])["2026-27"]  # LT -300,010
        self.assertAlmostEqual(r["stcgTaxInr"], 99990 * 0.2)
        self.assertEqual(r["ltcgTaxInr"], 0.0)
        self.assertAlmostEqual(r["realisedNetPlInr"], 99990 - 300010)

    def test_unknown_entry_dates_and_unverified_rows_are_excluded_and_listed(self):
        reports = self.est([("A", "UNKNOWN", "2026-05-10", 100.0, 200.0, 1000, "FILLS"), ("B", "2026-04-10", "2026-05-10", 100.0, 200.0, 1000, "ESTIMATED"),
                            ("C", "2026-04-10", "2026-05-10", 100.0, 110.0, 100, "MANUAL_VERIFIED")])
        r = reports["2026-27"]
        self.assertEqual(r["excludedUnknownEntryDate"], ["A-2026-05-10-0"])
        self.assertAlmostEqual(r["netShortTermGainInr"], 990.0)  # only C counts

    def test_each_financial_year_has_its_own_report(self):
        reports = self.est([("A", "2025-12-10", "2026-03-10", 100.0, 150.0, 100, "FILLS"), ("B", "2026-04-10", "2026-05-10", 100.0, 150.0, 100, "FILLS")])
        self.assertEqual(sorted(reports), ["2025-26", "2026-27"])
        self.assertAlmostEqual(reports["2025-26"]["netShortTermGainInr"], 4990.0)

    def test_current_year_report_exists_without_trades_and_lists_positions_near_12_months(self):
        positions = [{"ticker": "NEAR", "entry_date": "2025-11-25", "avg": 100.0, "close": 130.0},   # 54 days to the anniversary
                     {"ticker": "EDGE", "entry_date": "2025-11-27", "avg": 100.0, "close": 90.0},   # exactly 56 days: included
                     {"ticker": "LATE", "entry_date": "2025-11-28", "avg": 100.0, "close": 130.0},  # 57 days: not yet
                     {"ticker": "PAST", "entry_date": "2025-10-01", "avg": 100.0, "close": 130.0},  # already past its anniversary
                     {"ticker": "UNK", "entry_date": "UNKNOWN", "avg": 100.0, "close": 130.0}]
        reports = api.tax_estimate(self.journal([]), self.NAVS, positions, "2026-10-02", stt_pct=0.0)
        near = reports["2026-27"]["nearTwelveMonth"]
        self.assertEqual([(n["ticker"], n["daysToTwelveMonths"]) for n in near], [("NEAR", 54), ("EDGE", 56)])
        self.assertEqual((near[0]["unrealisedGainPct"], near[1]["unrealisedGainPct"]), (0.3, -0.1))


if __name__ == "__main__":
    unittest.main()
