"""The backtest's facts for the risk manager (backtest/engine/risk_facts.py): built from the ledger, the feed and the session's
surveillance dict, with the same NAV row live_rules' decide records, no look-ahead, and the surveillance placeholder read as fresh
lists that flag nothing."""

import math
import unittest

import pandas as pd

from backtest import pit, surv_proxy
from backtest.engine import risk_facts
from backtest.engine.feed import Feed
from portfolio.core import charges as charge_model
from portfolio.core.valuation import nav_row
from portfolio.sim import SimLedger
from tests.backtest.helpers import COSTS, weekdays

DAYS = weekdays("2024-01-01", 30)


class Cal:
    """A calendar whose rebalance day is every Friday; every weekday trades."""

    def live_rebalance_date(self, d):
        return d if d.weekday() == 4 else None

    def sessions_between(self, after, through):
        return [d for d in weekdays(after, 40) if after < d <= through]


def series(ticker: str, closes: list[float], volume: float = 1000.0, days: list[str] = DAYS) -> pd.DataFrame:
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame({"Ticker": ticker, "Date": days[:len(closes)], "Open": c, "High": c, "Low": c, "Close": c, "AdjClose": c,
                         "Volume": volume})


def world() -> Feed:
    index = series("^NSEI", [100.0] * len(DAYS))
    a = series("AAA", [10.0 + i for i in range(len(DAYS))], volume=100.0)
    gap = series("GAP", [50.0] * len(DAYS)).drop(index=[20]).reset_index(drop=True)  # no bar on DAYS[20]
    return Feed(pit.PitData({"AAA": a, "GAP": gap, "NEW": series("NEW", [5.0] * len(DAYS))}, index,
                            {"LargeCap": ["AAA"], "SmallCap": ["GAP"], "MidCap": []}))


def buy(ledger: SimLedger, ticker: str, qty: int, price: float, day: str) -> None:
    ledger.apply({"date": day, "ticker": ticker, "bucket": "LargeCap", "side": "BUY", "qty": qty, "price": price, "charges": 0.0,
                  "cash_delta": -qty * price}, "TEST")
    ledger.close_session()


class FactsTests(unittest.TestCase):
    def setUp(self):
        self.feed, self.ledger, self.series = world(), SimLedger(10000.0, paise=False), risk_facts.Series()
        buy(self.ledger, "AAA", 10, 20.0, DAYS[0])
        buy(self.ledger, "GAP", 4, 50.0, DAYS[0])

    def session(self, day: str) -> risk_facts.Session:
        return risk_facts.session(self.feed, self.ledger, day, self.ledger.cash, self.series, Cal())

    def test_nav_holdings_closes_and_the_nav_row_live_rules_records(self):
        day = DAYS[20]  # AAA closes at 30, GAP has no bar (its last close 50)
        s = self.session(day)
        self.assertEqual(s.held, (("AAA", 10, 30.0, 30.0), ("GAP", 4, None, 50.0)))
        expected, _ = nav_row(day, 10 * 30.0 + 4 * 50.0, self.ledger.cash, 0.0, None)
        self.assertEqual(s.row, expected)  # the stale name at its last close, as decide values it
        f = risk_facts.facts(self.feed, s, self.feed.at(day).members(), risk_facts.surveillance(surv_proxy.no_surveillance(day), day, Cal()),
                             {"AAA": 27.0}, ["NEW", "AAA"], 20, risk_facts.Charges({}))
        self.assertEqual((f.asof, f.nav, f.cash, f.own), (day, s.row["nav"], self.ledger.cash, frozenset()))
        self.assertEqual([(h.ticker, h.qty, h.close, h.stop, h.mark) for h in f.holdings], [("AAA", 10, 30.0, 27.0, 30.0), ("GAP", 4, None, None, 50.0)])
        self.assertEqual(dict(f.closes), {"AAA": 30.0, "NEW": 5.0})  # no close for a name without today's bar
        self.assertEqual(dict(f.bucket), {"AAA": "LargeCap", "GAP": "SmallCap"})  # NEW is in no bucket: risk uses SmallCap's caps

    def test_twr_extends_the_run_series_and_rebalance_days_are_the_fridays_seen(self):
        rows = []
        for day in DAYS[:6]:
            s = self.session(day)
            self.series.record(s)
            rows.append(s.row)
        s = self.session(DAYS[6])
        self.assertEqual([d for d, _ in s.twr], DAYS[:7])
        self.assertEqual(s.twr[:-1], tuple((r["date"], r["twr_index"]) for r in rows))
        prev = rows[-1]
        self.assertEqual(s.twr[-1][1], nav_row(DAYS[6], 10 * 16.0 + 4 * 50.0, self.ledger.cash, 0.0, prev)[0]["twr_index"])
        self.assertEqual(s.rebalance_days, frozenset({DAYS[4]}))  # 2024-01-05, the one Friday so far

    def test_adv_is_the_median_traded_value_up_to_the_session_and_never_after(self):
        day = DAYS[25]
        self.assertEqual(risk_facts.median_value(self.feed, "AAA", day, 5), float(pd.Series([(10 + i) * 100.0 for i in range(21, 26)]).median()))
        self.assertEqual(risk_facts.median_value(self.feed, "AAA", DAYS[0], 20), 1000.0)  # one row so far
        self.assertIsNone(risk_facts.median_value(self.feed, "NOPE", day, 20))

    def test_adv_reaches_back_past_untraded_rows(self):
        """Rows without a traded Close are skipped, however many: the window reaches back until it holds n traded rows."""
        closes = [10.0 + i for i in range(len(DAYS))]
        for i in (*range(12, 24), 5, 7):
            closes[i] = math.nan if i % 2 else 0.0
        index = series("^NSEI", [100.0] * len(DAYS))
        feed = Feed(pit.PitData({"AAA": series("AAA", closes, volume=100.0)}, index, {"LargeCap": ["AAA"]}))
        for day, n in ((DAYS[25], 5), (DAYS[23], 3), (DAYS[23], 20), (DAYS[29], 7)):
            upto = [c * 100.0 for c, d in zip(closes, DAYS, strict=True) if d <= day and math.isfinite(c) and c > 0][-n:]
            self.assertEqual(risk_facts.median_value(feed, "AAA", day, n), float(pd.Series(upto).median()), (day, n))

    def test_charges_are_the_analyst_cost_model(self):
        cfg = COSTS
        charges = risk_facts.Charges(cfg)
        self.assertEqual((charges.buy(100000.0), charges.sell(100000.0)), (charge_model.buy_charges(cfg, 100000.0), charge_model.sell_charges(cfg, 100000.0)))
        self.assertGreater(charges.sell(100000.0), charges.buy(100000.0))  # the sell side adds the DP charge


class SurveillanceTests(unittest.TestCase):
    def test_the_placeholder_is_fresh_and_flags_nothing(self):
        s = risk_facts.surveillance(surv_proxy.no_surveillance(DAYS[3]), DAYS[3], Cal())
        self.assertEqual((s.asof, s.age_days, s.entry_blocked, dict(s.band_pct)), (DAYS[3], 0, frozenset(), {}))
        self.assertEqual({k: set(v) for k, v in s.exit_lists.items()}, {"ASM": set(), "GSM": set(), "T2T": set()})

    def test_the_proxy_dict_as_exit_lists_entry_blocks_and_bands(self):
        d = surv_proxy.no_surveillance(DAYS[3])
        d["data"].update(asm={"LT": {"A1": 1, "A0": 0}, "ST": {"A2": 2}}, gsm={"G": 1}, t2t=["T"], bandPct={"B": 5.0})
        s = risk_facts.surveillance(d, DAYS[3], Cal())
        self.assertEqual((s.exit_lists["GSM"], s.exit_lists["T2T"]), (frozenset({"G"}), frozenset({"T"})))
        self.assertEqual(s.entry_blocked, frozenset({"A0", "A1", "A2", "G", "T"}))  # ASM blocks entries only, at any stage
        self.assertEqual(dict(s.band_pct), {"B": 5.0})

    def test_no_lists_is_no_data_not_an_empty_list(self):
        for d in (None, {"data": None, "status": "missing", "asOf": None}):
            s = risk_facts.surveillance(d, DAYS[3], Cal())
            self.assertIsNone(s.age_days)
            self.assertIsNone(s.asof)

    def test_older_lists_get_their_age_in_trading_days(self):
        """As the live adapter counts it: the trading days after the lists' day up to the session (a weekend is no session)."""
        self.assertEqual(risk_facts.surveillance(surv_proxy.no_surveillance(DAYS[2]), DAYS[3], Cal()).age_days, 1)
        self.assertEqual(DAYS[4], "2024-01-05")  # a Friday
        self.assertEqual(risk_facts.surveillance(surv_proxy.no_surveillance(DAYS[4]), DAYS[6], Cal()).age_days, 2)


class NoLookAheadTests(unittest.TestCase):
    def test_a_later_row_changes_nothing(self):
        feed, ledger = world(), SimLedger(10000.0, paise=False)
        buy(ledger, "AAA", 10, 20.0, DAYS[0])
        day = DAYS[10]
        before = risk_facts.session(feed, ledger, day, ledger.cash, risk_facts.Series(), Cal())
        adv = risk_facts.median_value(feed, "AAA", day, 20)
        for df in feed.data.series.values():
            df.loc[df.Date > day, ["Close", "Volume"]] = math.nan
        after = risk_facts.session(Feed(feed.data), ledger, day, ledger.cash, risk_facts.Series(), Cal())
        self.assertEqual((before.row, before.held), (after.row, after.held))
        self.assertEqual(adv, risk_facts.median_value(Feed(feed.data), "AAA", day, 20))


if __name__ == "__main__":
    unittest.main()
