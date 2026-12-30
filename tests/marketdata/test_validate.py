"""Validation: row rules that drop bad bars, the jump rule that only warns, the whole-day row count, and the rollback share."""

import json
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

import numpy as np
import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.models import BAR_COLS, Action
from marketdata.core.validate import Rejection, check_bars, check_day, too_many_rejects

FROZEN = Path(__file__).parent / "fixtures" / "frozen"
RULES = {"minStocksPerDay": 1000, "maxJumpWithoutAction": 0.35, "rejectShareRollback": 0.20}
NO_PREVIOUS = pd.DataFrame(columns=list(BAR_COLS))
HOLIDAY = "2024-01-26"  # a Friday, Republic Day
CAL = Calendar({HOLIDAY: "holiday"})


def bar(symbol="AAA", date="2024-01-02", close=100.0, **over):
    row = {
        "symbol": symbol,
        "date": date,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "prev_close": np.nan,
        "volume": 1000,
        "value": close * 1000,
        "open_interest": np.nan,
    }
    row.update(over)
    return row


def bars(*rows) -> pd.DataFrame:
    return pd.DataFrame(list(rows), columns=list(BAR_COLS))


def rules_of(rejections, severity="reject"):
    return [(r.symbol, r.date, r.rule) for r in rejections if r.severity == severity]


def split(symbol, ex_date, ratio=2.0, kind="split"):
    return Action(symbol, ex_date, kind, ratio, None, "nse")


class RowRuleTests(unittest.TestCase):
    def check(self, *rows, previous=NO_PREVIOUS, actions=(), calendar=None):
        return check_bars(bars(*rows), previous, list(actions), RULES, calendar)

    def test_good_rows_kept_in_bar_order_and_dtypes(self):
        rows = bars(bar(), bar("BBB", volume=np.int64(5)))
        rows["volume"] = rows.volume.astype(object)  # a provider may hand back object columns
        kept, rej = check_bars(rows, NO_PREVIOUS, [], RULES)
        self.assertEqual(rej, [])
        self.assertEqual(list(kept.columns), list(BAR_COLS))
        self.assertEqual(list(kept.symbol), ["AAA", "BBB"])
        for col in ("open", "high", "low", "close", "prev_close", "value", "open_interest"):
            self.assertEqual(kept[col].dtype, np.float64, col)
        self.assertEqual(kept.volume.dtype, np.int64)
        self.assertEqual(list(kept.index), [0, 1])

    def test_schema(self):
        cases = {
            "bad date": bar(date="2024-13-01"),
            "non-numeric": bar(open="abc"),
            "non-numeric optional": bar(value="abc"),
            "non-integer volume": bar(volume=10.5),
            "empty symbol": bar(symbol="  "),
            "null symbol": bar(symbol=None),
        }
        for name, row in cases.items():
            with self.subTest(name):
                kept, rej = self.check(bar("GOOD"), row)
                self.assertEqual(list(kept.symbol), ["GOOD"])
                self.assertEqual([r.rule for r in rej], ["SCHEMA"])

    def test_schema_missing_column_rejects_every_row(self):
        rows = bars(bar(), bar("BBB")).drop(columns=["volume"])
        kept, rej = check_bars(rows, NO_PREVIOUS, [], RULES)
        self.assertTrue(kept.empty)
        self.assertEqual(list(kept.columns), list(BAR_COLS))
        self.assertEqual(rules_of(rej), [("AAA", "2024-01-02", "SCHEMA"), ("BBB", "2024-01-02", "SCHEMA")])
        self.assertIn("volume", rej[0].detail)

    def test_null_value(self):
        kept, rej = self.check(bar(), bar("BBB", close=np.nan), bar("CCC", volume=None))
        self.assertEqual(list(kept.symbol), ["AAA"])
        self.assertEqual(rules_of(rej), [("BBB", "2024-01-02", "NULL_VALUE"), ("CCC", "2024-01-02", "NULL_VALUE")])

    def test_optional_columns_may_be_null(self):
        kept, rej = self.check(bar(prev_close=np.nan, value=np.nan, open_interest=np.nan))
        self.assertEqual((len(kept), rej), (1, []))

    def test_ohlc(self):
        cases = {
            "high below close": bar(high=99.0),
            "high below open": bar(open=102.0, high=101.0),
            "low above open": bar(open=98.0, low=99.0),
            "low above close": bar(close=98.5, low=99.0, open=100.0),
            "negative volume": bar(volume=-1),
        }
        for name, row in cases.items():
            with self.subTest(name):
                kept, rej = self.check(row)
                self.assertTrue(kept.empty)
                self.assertEqual([r.rule for r in rej], ["OHLC"])
        kept, rej = self.check(bar(open=100.0, high=100.0, low=100.0, close=100.0, volume=0))  # a flat zero-volume bar is valid
        self.assertEqual((len(kept), rej), (1, []))

    def test_non_positive(self):
        for name, row in {
            "zero prices": bar(open=0.0, high=0.0, low=0.0, close=0.0),
            "negative low": bar(low=-1.0),
        }.items():
            with self.subTest(name):
                kept, rej = self.check(row)
                self.assertTrue(kept.empty)
                self.assertEqual([r.rule for r in rej], ["NON_POSITIVE"])

    def test_non_positive_or_null_prev_close_is_nulled_not_rejected(self):
        rows = bars(bar(prev_close=0.0), bar("BBB", prev_close=-3.0), bar("CCC", prev_close=np.nan), bar("DDD", prev_close=99.0))
        before = rows.copy()
        kept, rej = check_bars(rows, NO_PREVIOUS, [], RULES)
        self.assertEqual((list(kept.symbol), rej), (["AAA", "BBB", "CCC", "DDD"], []))
        self.assertEqual(kept.prev_close.isna().tolist(), [True, True, True, False])
        self.assertEqual((kept.prev_close.dtype, kept.prev_close.iloc[3]), (np.float64, 99.0))
        pd.testing.assert_frame_equal(rows, before)  # input not mutated

    def test_dup_in_batch_rejects_every_copy(self):
        kept, rej = self.check(bar(), bar(close=101.0), bar("BBB"), bar(date="2024-01-03"))
        self.assertEqual(list(zip(kept.symbol, kept.date, strict=True)), [("BBB", "2024-01-02"), ("AAA", "2024-01-03")])
        self.assertEqual(rules_of(rej), [("AAA", "2024-01-02", "DUP_IN_BATCH")] * 2)

    def test_non_trading_day(self):
        rows = (bar(date=HOLIDAY, volume=0), bar("BBB", date=HOLIDAY, volume=500), bar("CCC", volume=0))
        kept, rej = self.check(*rows, calendar=CAL)
        self.assertEqual(list(kept.symbol), ["BBB", "CCC"])  # volume on a holiday proves a session; a zero-volume trading day stands
        self.assertEqual(rules_of(rej), [("AAA", HOLIDAY, "NON_TRADING_DAY")])
        kept, rej = self.check(*rows)  # no calendar: skipped
        self.assertEqual((len(kept), rej), (3, []))
        kept, rej = self.check(bar(date="2024-01-06", volume=0), calendar=CAL)  # a Saturday
        self.assertEqual([r.rule for r in rej], ["NON_TRADING_DAY"])

    def test_first_failing_rule_wins(self):
        rows = (bar(close=np.nan, high=50.0), bar(close=np.nan, high=50.0), bar("BBB", high=50.0, open=0.0), bar("CCC", date="bad", volume=-1))
        kept, rej = self.check(*rows)
        self.assertTrue(kept.empty)
        self.assertEqual([r.rule for r in rej], ["NULL_VALUE", "NULL_VALUE", "OHLC", "SCHEMA"])
        self.assertEqual(rej[3].date, "bad")

    def test_bad_rows_rejected_good_rows_kept(self):
        kept, rej = self.check(bar("AAA"), bar("BBB", high=10.0), bar("CCC"))
        self.assertEqual(list(kept.symbol), ["AAA", "CCC"])
        self.assertEqual(rules_of(rej), [("BBB", "2024-01-02", "OHLC")])
        self.assertTrue(all(isinstance(r, Rejection) and r.detail for r in rej))

    def test_empty_rows(self):
        kept, rej = check_bars(bars(), NO_PREVIOUS, [], RULES)
        self.assertEqual((list(kept.columns), len(kept), rej), (list(BAR_COLS), 0, []))

    def test_dates_come_back_iso(self):
        rows = bars(bar())
        rows["date"] = pd.to_datetime(rows.date)
        kept, _ = check_bars(rows, NO_PREVIOUS, [], RULES)
        self.assertEqual(list(kept.date), ["2024-01-02"])


class JumpTests(unittest.TestCase):
    PREV = bars(bar(date="2024-01-01", close=100.0), bar("BBB", date="2024-01-01", close=100.0))

    def test_jump_without_action_is_a_warning_and_kept(self):
        kept, rej = check_bars(bars(bar(close=50.0), bar("BBB", close=130.0)), self.PREV, [], RULES)
        self.assertEqual(list(kept.symbol), ["AAA", "BBB"])  # a 30% move is fine, a 50% one warns but stays
        self.assertEqual(rules_of(rej), [])
        self.assertEqual(rules_of(rej, "warn"), [("AAA", "2024-01-02", "JUMP")])
        self.assertIn("-50", rej[0].detail)

    def test_jump_up_warns(self):
        _, rej = check_bars(bars(bar(close=136.0)), self.PREV, [], RULES)
        self.assertEqual(rules_of(rej, "warn"), [("AAA", "2024-01-02", "JUMP")])

    def test_jump_with_split_passes(self):
        for action in (split("AAA", "2024-01-02"), split("AAA", "2024-01-02", kind="bonus"), Action("AAA", "2024-01-02", "dividend", None, 55.0, "nse")):
            with self.subTest(action.kind):
                kept, rej = check_bars(bars(bar(close=45.0)), self.PREV, [action], RULES)
                self.assertEqual((len(kept), rej), (1, []))

    def test_a_dividend_excuses_only_the_fall_it_explains(self):
        for amount, close, warned in ((1.0, 50.0, True), (30.0, 50.0, False), (100.0, 50.0, True), (30.0, 140.0, True)):
            with self.subTest(amount=amount, close=close):
                paid = [Action("AAA", "2024-01-02", "dividend", None, amount, "nse")]
                _, rej = check_bars(bars(bar(close=close)), self.PREV, paid, RULES)
                self.assertEqual(rules_of(rej, "warn"), [("AAA", "2024-01-02", "JUMP")] if warned else [])
        same = [Action("AAA", "2024-01-02", "dividend", None, 20.0, s) for s in ("nse", "yahoo")]  # one dividend from two sources counts once
        self.assertEqual(rules_of(check_bars(bars(bar(close=50.0)), self.PREV, same, RULES)[1], "warn"), [("AAA", "2024-01-02", "JUMP")])

    def test_action_for_another_symbol_or_day_does_not_excuse_a_jump(self):
        acts = [split("BBB", "2024-01-02"), split("AAA", "2024-01-03")]
        _, rej = check_bars(bars(bar(close=50.0)), self.PREV, acts, RULES)
        self.assertEqual(rules_of(rej, "warn"), [("AAA", "2024-01-02", "JUMP")])

    def test_new_listing_jump_passes(self):
        """A symbol's first row with nothing stored is not checked; its later rows in the batch chain from it."""
        rows = bars(bar("NEW", date="2024-01-02", close=100.0), bar("NEW", date="2024-01-03", close=300.0))
        for name, prev in {"not in previous": self.PREV, "previous None": None, "previous empty": NO_PREVIOUS}.items():
            with self.subTest(name):
                kept, rej = check_bars(rows, prev, [], RULES)
                self.assertEqual(list(kept.date), ["2024-01-02", "2024-01-03"])  # the warned row is kept
                self.assertEqual(rules_of(rej), [])
                self.assertEqual(rules_of(rej, "warn"), [("NEW", "2024-01-03", "JUMP")])
                self.assertIn("+200", rej[0].detail)

    def test_new_listing_jump_excused_by_a_split_on_the_second_row(self):
        rows = bars(bar("NEW", date="2024-01-02", close=100.0), bar("NEW", date="2024-01-03", close=30.0))
        for prev in (None, self.PREV):
            kept, rej = check_bars(rows, prev, [split("NEW", "2024-01-03", 3.0)], RULES)
            self.assertEqual((len(kept), rej), (2, []))

    def test_zero_or_null_stored_close_is_no_previous(self):
        for close in (0.0, -5.0, np.nan):
            with self.subTest(close=close):
                prev = bars(bar(date="2024-01-01", close=100.0)).assign(close=close)
                kept, rej = check_bars(bars(bar(close=100.0), bar(date="2024-01-03", close=101.0)), prev, [], RULES)
                self.assertEqual((len(kept), rej), (2, []))
                _, rej = check_bars(bars(bar(close=100.0), bar(date="2024-01-03", close=200.0)), prev, [], RULES)
                self.assertEqual(rules_of(rej, "warn"), [("AAA", "2024-01-03", "JUMP")])  # the batch still chains

    def test_history_rows_chain_from_the_stored_close(self):
        rows = bars(bar(date="2024-01-02", close=110.0), bar(date="2024-01-03", close=200.0), bar(date="2024-01-04", close=210.0))
        _, rej = check_bars(rows, self.PREV, [], RULES)
        self.assertEqual(rules_of(rej, "warn"), [("AAA", "2024-01-03", "JUMP")])

    def test_previous_takes_the_last_stored_row_per_symbol(self):
        prev = bars(bar(date="2024-01-01", close=100.0), bar(date="2023-12-29", close=50.0))
        _, rej = check_bars(bars(bar(close=70.0)), prev, [], RULES)
        self.assertEqual(rules_of(rej, "warn"), [])  # against 100, not 50: a 30% move

    def test_rejected_rows_are_not_jump_checked(self):
        _, rej = check_bars(bars(bar(close=10.0, high=5.0)), self.PREV, [], RULES)
        self.assertEqual([(r.rule, r.severity) for r in rej], [("OHLC", "reject")])


class DayTests(unittest.TestCase):
    def test_short_day_rejected_whole(self):
        rows = bars(*[bar(f"S{i}") for i in range(999)], bar("S0"))  # 1,000 rows but 999 stocks
        self.assertEqual(rules_of(check_day(rows, RULES)), [("*", "2024-01-02", "SHORT_DAY")])
        self.assertEqual(check_day(bars(*[bar(f"S{i}") for i in range(1000)]), RULES), [])
        self.assertEqual([r.rule for r in check_day(bars(), RULES)], ["SHORT_DAY"])

    def test_short_day_counts_the_kept_rows(self):
        """check_day takes check_bars' kept rows: a file with 1,000 stocks of which some fail the row rules falls short."""
        rows = bars(*[bar(f"S{i}") for i in range(998)], bar("BAD1", high=1.0), bar("BAD2", close=np.nan))
        self.assertEqual(check_day(rows, RULES), [])
        kept, _ = check_bars(rows, NO_PREVIOUS, [], RULES)
        self.assertEqual([(r.rule, r.detail) for r in check_day(kept, RULES)], [("SHORT_DAY", "998 stocks, fewer than 1000")])


class RollbackTests(unittest.TestCase):
    def test_too_many_rejects(self):
        self.assertFalse(too_many_rejects(1, 5, RULES))  # 20% is the limit, not over it
        self.assertTrue(too_many_rejects(2, 5, RULES))
        self.assertFalse(too_many_rejects(0, 0, RULES))

    def test_too_many_rejects_ignores_warnings(self):
        prev = bars(*[bar(f"S{i}", date="2024-01-01") for i in range(4)])
        rows = bars(*[bar(f"S{i}", close=10.0) for i in range(4)], bar("S9", high=1.0))  # 4 jumps warn, 1 rejects
        _, rej = check_bars(rows, prev, [], RULES)
        rejected = sum(r.severity == "reject" for r in rej)
        self.assertEqual((rejected, len(rej)), (1, 5))
        self.assertFalse(too_many_rejects(rejected, len(rows), RULES))


class ArgumentTests(unittest.TestCase):
    def test_missing_rule_keys_raise(self):
        with self.assertRaises(ValueError):
            check_bars(bars(bar()), NO_PREVIOUS, [], {"minStocksPerDay": 1000})
        with self.assertRaises(ValueError):
            check_day(bars(bar()), {"maxJumpWithoutAction": 0.35})
        with self.assertRaises(ValueError):
            too_many_rejects(1, 2, {})

    def test_bad_previous_raises(self):
        for rows in (bars(bar()), bars()):
            with self.assertRaises(ValueError):
                check_bars(rows, pd.DataFrame({"symbol": ["AAA"]}), [], RULES)
        self.assertEqual(check_bars(bars(bar()), pd.DataFrame(), [], RULES)[1], [])  # nothing stored

    def test_rejection_is_frozen_and_checks_severity(self):
        r = Rejection("AAA", "2024-01-02", "OHLC", "x", "reject")
        with self.assertRaises(FrozenInstanceError):
            r.rule = "SCHEMA"
        with self.assertRaises(ValueError):
            Rejection("AAA", "2024-01-02", "OHLC", "x", "fatal")


class OldValidatorParity(unittest.TestCase):
    def test_matches_old_validator(self):
        """On rows the old app validator saw (Ticker..Volume, AdjClose = Close), the same rows are rejected with the same codes. The
        old side (the old ticker pipeline's validator, deleted at cleanup) was run once on these rows; fixtures/frozen/old_validator.json holds
        what it kept and rejected.

        Known, deliberate differences, kept out of these rows: a null Volume is SCHEMA there and NULL_VALUE here; AdjClose has no
        counterpart here; prices <= 0 pass there and are NON_POSITIVE here; a non-finite value (inf) is SCHEMA here, while the old
        code let it fall through its checks."""
        rows = [
            ("AAA", "2024-01-02", 100, 101, 99, 100, 1000),
            ("BBB", "2024-01-02", 100, 99, 98, 100, 1000),  # OHLC: high below open
            ("CCC", "2024-01-02", 100, 101, 100.5, 100, 1000),  # OHLC: low above close
            ("DDD", "2024-01-02", 100, 101, 99, 100, -5),  # OHLC: negative volume
            ("EEE", "2024-01-02", None, 101, 99, 100, 1000),  # NULL_VALUE
            ("FFF", "2024-01-02", "x", 101, 99, 100, 1000),  # SCHEMA: non-numeric
            ("GGG", "2024-02-30", 100, 101, 99, 100, 1000),  # SCHEMA: bad date
            ("", "2024-01-02", 100, 101, 99, 100, 1000),  # SCHEMA: empty symbol
            ("HHH", "2024-01-02", 100, 101, 99, 100, 10.5),  # SCHEMA: non-integer volume
            ("III", "2024-01-02", 100, 101, 99, 100, 1000),  # DUP_IN_BATCH, both copies
            ("III", "2024-01-02", 100, 102, 99, 100, 1000),
            ("JJJ", HOLIDAY, 100, 100, 100, 100, 0),  # NON_TRADING_DAY
            ("KKK", HOLIDAY, 100, 101, 99, 100, 700),  # traded on a holiday: kept
            ("LLL", "2024-01-06", 100, 100, 100, 100, 0),  # NON_TRADING_DAY: Saturday
            ("MMM", "2024-01-03", None, 50, 99, 100, 1000),  # NULL_VALUE wins over OHLC
            ("NNN", "2024-01-03", 100, 101, 99, 100, 0),  # zero volume on a trading day: kept
        ]
        frozen = json.loads((FROZEN / "old_validator.json").read_text(encoding="utf-8"))
        self.assertEqual(frozen["rows"], [list(r) for r in rows])  # the frozen output is of exactly these rows
        given = pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume"], dtype=object)
        new = given.assign(prev_close=np.nan, value=np.nan, open_interest=np.nan)[list(BAR_COLS)]
        kept, rej = check_bars(new, NO_PREVIOUS, [], RULES, CAL)
        self.assertEqual(list(kept.symbol), frozen["kept"])
        self.assertEqual([[r.symbol, r.rule] for r in rej], frozen["rejected"])
        self.assertEqual(len(frozen["rejected"]), 13)


if __name__ == "__main__":
    unittest.main()
