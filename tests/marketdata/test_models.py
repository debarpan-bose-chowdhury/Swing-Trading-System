import unittest

import pandas as pd

from marketdata import errors
from marketdata.core import models, ports
from marketdata.core.models import Action, Instrument, SourceLimits


class Actions(unittest.TestCase):
    def test_action_ratio_must_be_positive(self):
        for kind in ("split", "bonus"):
            for ratio in (0, -2.0, None):
                with self.assertRaises(ValueError):
                    Action("INFY", "2024-06-03", kind=kind, ratio=ratio, amount=None, source="nse_files")
        a = Action("INFY", "2024-06-03", kind="split", ratio=5.0, amount=None, source="nse_files")
        self.assertEqual(a.ratio, 5.0)

    def test_dividend_needs_amount_and_no_ratio(self):
        Action("INFY", "2024-06-03", kind="dividend", ratio=None, amount=12.5, source="yahoo")
        for ratio, amount in ((None, 0), (None, None), (None, -1.0), (2.0, 12.5)):
            with self.assertRaises(ValueError):
                Action("INFY", "2024-06-03", kind="dividend", ratio=ratio, amount=amount, source="yahoo")

    def test_a_size_that_is_no_number_is_refused_for_every_kind(self):
        """N01: NaN passed the `<= 0` test, so `add-action RELIANCE 2020-06-15 split nan` was stored."""
        for size in (float("nan"), float("inf"), float("-inf")):
            for kind in ("split", "bonus", "demerger", "dividend"):
                with self.subTest(kind=kind, size=size), self.assertRaisesRegex(ValueError, f"a {kind}'s size must be a finite number.*INFY 2024-06-03"):
                    Action("INFY", "2024-06-03", kind, *((None, size) if kind == "dividend" else (size, None)), "owner")

    def test_split_takes_no_amount(self):
        with self.assertRaises(ValueError):
            Action("INFY", "2024-06-03", kind="bonus", ratio=2.0, amount=1.0, source="nse_site")

    def test_action_kind_and_date(self):
        with self.assertRaises(ValueError):
            Action("INFY", "2024-06-03", kind="merger", ratio=1.0, amount=None, source="x")
        with self.assertRaises(ValueError):
            Action("INFY", "03-06-2024", kind="split", ratio=2.0, amount=None, source="x")

    def test_frozen(self):
        a = Action("INFY", "2024-06-03", kind="split", ratio=5.0, amount=None, source="nse_files")
        with self.assertRaises(AttributeError):
            a.ratio = 2.0


class Instruments(unittest.TestCase):
    def test_option_needs_contract_terms(self):
        with self.assertRaises(ValueError):
            Instrument("NIFTY25DEC24000CE", kind="option")
        terms = dict(underlying="NIFTY", expiry="2025-12-30", strike=24000.0, option_type="CE")
        for missing in terms:
            with self.assertRaises(ValueError):
                Instrument("NIFTY25DEC24000CE", kind="option", segment="FO", **{k: v for k, v in terms.items() if k != missing})
        with self.assertRaises(ValueError):
            Instrument("NIFTY25DEC24000CE", kind="option", segment="FO", **{**terms, "option_type": "XX"})
        opt = Instrument("NIFTY25DEC24000CE", kind="option", segment="FO", lot_size=75, **terms)
        self.assertEqual(opt.strike, 24000.0)

    def test_future_needs_underlying_and_expiry(self):
        with self.assertRaises(ValueError):
            Instrument("NIFTY25DECFUT", kind="future", segment="FO", underlying="NIFTY")
        Instrument("NIFTY25DECFUT", kind="future", segment="FO", underlying="NIFTY", expiry="2025-12-30")

    def test_equity_defaults(self):
        eq = Instrument("INFY", kind="equity", isin="INE009A01021", series="EQ", listed="1995-02-08")
        self.assertEqual(eq.segment, "CM")
        self.assertIsNone(eq.delisted)
        with self.assertRaises(ValueError):
            Instrument("INFY", kind="stock")
        with self.assertRaises(ValueError):
            Instrument("INFY", kind="equity", listed="8 Feb 1995")


class Limits(unittest.TestCase):
    def test_source_limits(self):
        lim = SourceLimits(3, min_gap_seconds=0.4)
        self.assertEqual(lim.history_start, "2007-09-17")
        self.assertIsNone(lim.hourly_budget)
        for bad in (dict(calls_per_second=0), dict(calls_per_second=1, min_gap_seconds=-1), dict(calls_per_second=1, history_start="2007/09/17")):
            with self.assertRaises(ValueError):
                SourceLimits(**bad)


class Schemas(unittest.TestCase):
    def test_columns(self):
        self.assertEqual(models.BAR_COLS, ("symbol", "date", "open", "high", "low", "close", "prev_close", "volume", "value", "open_interest"))
        self.assertEqual(models.CAP_COLS, ("symbol", "date", "market_cap"))
        self.assertEqual(models.SURV_COLS, ("date", "list", "symbol", "stage"))
        self.assertEqual(models.TRI_COLS, ("index", "date", "value"))


class FakeBars:
    name = "fake"
    limits = SourceLimits(2)
    credentials = ()
    whole_market = True

    def bars(self, day, symbols):
        return pd.DataFrame(columns=list(models.BAR_COLS))

    def history(self, symbol, start, end):
        return pd.DataFrame(columns=list(models.BAR_COLS))


class Ports(unittest.TestCase):
    def test_ports_are_runtime_checkable(self):
        src = FakeBars()
        self.assertIsInstance(src, ports.DailyBars)
        self.assertNotIsInstance(src, ports.Holidays)
        self.assertNotIsInstance(object(), ports.DailyBars)
        for port in ("DailyBars", "IndexBars", "CorporateActions", "Instruments", "MarketCaps", "Holidays", "Surveillance", "TotalReturn"):
            self.assertFalse(isinstance(object(), getattr(ports, port)), port)  # a plain Protocol would raise TypeError here


class Errors(unittest.TestCase):
    def test_a_long_outage_is_named_by_count_first_and_last_session(self):
        """Final review M-1: after weeks offline the digest line listed every missing session."""
        days = [f"2026-11-{d:02d}" for d in range(2, 31)]
        self.assertEqual(errors.session_span(days), "2026-11-02 .. 2026-11-30")
        self.assertEqual(errors.session_span(["2026-12-11"]), "2026-12-11")
        self.assertEqual(errors.session_span(["2026-12-12", "2026-12-11"]), "2026-12-11 .. 2026-12-12")

    def test_hierarchy(self):
        e = errors.RateLimited("smartapi", "access rate")
        self.assertIsInstance(e, errors.SourceError)
        self.assertIsInstance(e, errors.MarketDataError)
        self.assertEqual((e.source, e.reason), ("smartapi", "access rate"))
        self.assertIn("smartapi", str(e))
        self.assertIsInstance(errors.NotPublished("nse_files", "no file yet"), errors.SourceError)
        self.assertIsInstance(errors.Busy(), errors.MarketDataError)
