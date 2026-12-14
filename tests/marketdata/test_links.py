"""Symbol links: ISIN chains, combining sources with precedence and cycle removal, and resolving a chain to its newest symbol.

Ports the link cases of tests/backtest/test_universe.py; the parity cases call backtest.links on the same rows (old column names
Ticker, Date, Isin and Old, New, Date, Source, GapDays) and compare.
"""

import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from backtest import links as old_links
from marketdata.core.links import LINK_COLS, combine, isin_links, resolve

OLD_COLS = {"old": "Old", "new": "New", "date": "Date", "source": "Source", "gap_days": "GapDays"}


def weekdays(start: str, n: int) -> list[str]:
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def isin_rows() -> pd.DataFrame:
    a = [("OLD", d, "INE1") for d in weekdays("2020-01-01", 20)]
    b = [("NEW", d, "INE1") for d in weekdays("2020-02-03", 20)]
    c = [("DEAD", d, "INE2") for d in weekdays("2020-01-01", 20)]
    early = [("EARLYOLD", d, "") for d in weekdays("2008-01-01", 10)]
    return pd.DataFrame(a + b + c + early, columns=["symbol", "date", "isin"])


def table(rows, source="MANUAL") -> pd.DataFrame:
    return pd.DataFrame([(o, n, "", source, 0) for o, n in rows], columns=list(LINK_COLS))


def to_old(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.rename(columns=OLD_COLS)


def old_rows(rows: pd.DataFrame) -> pd.DataFrame:
    return rows.rename(columns={"symbol": "Ticker", "date": "Date", "isin": "Isin"})


class IsinTests(unittest.TestCase):
    def test_isin_chain_links_a_rename_and_leaves_a_death_alone(self):
        t = isin_links(isin_rows())
        self.assertEqual(list(t.columns), list(LINK_COLS))
        self.assertEqual(t[["old", "new", "source"]].values.tolist(), [["OLD", "NEW", "ISIN"]])
        self.assertEqual(t.date.iloc[0], "2020-02-03")  # the new symbol's first date
        self.assertEqual(int(t.gap_days.iloc[0]), 6)  # 2020-01-28 -> 2020-02-03

    def test_overlapping_symbols_on_one_isin_are_not_a_rename(self):
        rows = pd.DataFrame([("A", "2020-01-01", "INE9"), ("A", "2020-01-10", "INE9"), ("B", "2020-01-10", "INE9")], columns=["symbol", "date", "isin"])
        self.assertTrue(isin_links(rows).empty)  # A's last date is not before B's first

    def test_a_three_step_chain_gives_two_links_and_a_null_isin_is_skipped(self):
        rows = pd.DataFrame(
            [("A", "2020-01-01", "INE1"), ("B", "2020-02-01", "INE1"), ("C", "2020-03-01", "INE1"), ("X", "2020-04-01", None)],
            columns=["symbol", "date", "isin"],
        )
        t = isin_links(rows)
        self.assertEqual(t[["old", "new", "date"]].values.tolist(), [["A", "B", "2020-02-01"], ["B", "C", "2020-03-01"]])

    def test_no_isin_gives_an_empty_table_with_the_columns(self):
        rows = pd.DataFrame([("A", "2020-01-01", "")], columns=["symbol", "date", "isin"])
        self.assertEqual(list(isin_links(rows).columns), list(LINK_COLS))
        self.assertTrue(isin_links(rows).empty)

    def test_missing_columns_raise(self):
        with self.assertRaisesRegex(ValueError, "isin"):
            isin_links(pd.DataFrame({"symbol": ["A"], "date": ["2020-01-01"]}))


class CombineTests(unittest.TestCase):
    def test_manual_and_nse_sources_and_precedence(self):
        manual = table([("EARLYOLD", "LATER"), ("OLD", "OTHER")], "MANUAL")
        nse = pd.DataFrame([("BIRLA3M", "3MINDIA", "2004-06-15", "NSE", 0), ("ACMEOLD", "ACMENEW", "2010-02-02", "NSE", 0)], columns=list(LINK_COLS))
        t = combine(manual, nse, isin_links(isin_rows()))
        self.assertEqual(dict(zip(t.old, t.new, strict=True))["OLD"], "OTHER")  # the manual row beat the ISIN one
        self.assertEqual(set(t.source), {"MANUAL", "NSE"})  # the ISIN row for OLD lost to the manual row

    def test_chains_resolve_to_the_last_symbol_and_cycles_are_dropped(self):
        t = table([("A", "B"), ("B", "C"), ("X", "Y"), ("Y", "X")])
        c = combine(t)
        self.assertEqual(resolve(c)["A"], "C")
        self.assertEqual(sorted(c.old), ["A", "B"])  # the X <-> Y loop is dropped, never followed forever

    def test_self_links_and_empty_tables(self):
        self.assertEqual(combine(table([("A", "A"), ("B", "C")])).old.tolist(), ["B"])
        empty = combine()
        self.assertEqual(list(empty.columns), list(LINK_COLS))
        self.assertTrue(empty.empty)
        self.assertTrue(combine(table([])).empty)
        self.assertEqual(resolve(empty), {})

    def test_resolve_stops_at_a_loop_it_is_given(self):
        self.assertEqual(resolve(table([("X", "Y"), ("Y", "X")])), {"X": "Y", "Y": "X"})  # uncombined input: no endless walk

    def test_missing_columns_raise(self):
        with self.assertRaisesRegex(ValueError, "new"):
            combine(pd.DataFrame({"old": ["A"]}))
        with self.assertRaisesRegex(ValueError, "new"):
            resolve(pd.DataFrame({"old": ["A"]}))


class ParityTests(unittest.TestCase):
    """The same rows through backtest.links and marketdata.core.links give the same tables and maps."""

    def test_isin_links_matches_old(self):
        rng = np.random.default_rng(7)
        days = weekdays("2010-01-01", 400)
        rows = []
        for i in range(300):  # renames, reused ISINs, overlaps, deaths and blank ISINs
            isin = f"INE{rng.integers(0, 120):03d}" if rng.random() > 0.1 else ""
            start = int(rng.integers(0, 350))
            rows += [(f"S{i}", d, isin) for d in days[start : start + int(rng.integers(1, 60))]]
        rows = pd.DataFrame(rows, columns=["symbol", "date", "isin"])
        new, old = isin_links(rows), old_links.isin_links(old_rows(rows))
        self.assertGreater(len(old), 20)
        pd.testing.assert_frame_equal(to_old(new), old, check_dtype=False)
        pd.testing.assert_frame_equal(to_old(isin_links(isin_rows())), old_links.isin_links(old_rows(isin_rows())), check_dtype=False)

    def test_combine_and_resolve_match_old(self):
        rng = np.random.default_rng(11)
        for _ in range(200):  # random graphs: chains, forks, cycles, self-links, conflicting sources
            tables = []
            for source in ("MANUAL", "NSE", "ISIN"):
                pairs = [(f"S{rng.integers(0, 15)}", f"S{rng.integers(0, 15)}") for _ in range(int(rng.integers(0, 12)))]
                tables.append(table(pairs, source))
            new = combine(*tables)
            old = old_links.combine(*[to_old(t) for t in tables])
            if old.columns.empty:  # backtest.links lost the columns when no link was left; the port keeps them
                self.assertTrue(new.empty)
                continue
            pd.testing.assert_frame_equal(to_old(new), old, check_dtype=False)
            self.assertEqual(resolve(new), old_links.resolve(old))
        for tables in ([], [table([])], [table([("A", "A")])]):  # nothing left: the old table had no columns, the port keeps them
            self.assertTrue(old_links.combine(*[to_old(t) for t in tables]).columns.empty)
            self.assertEqual(list(combine(*tables).columns), list(LINK_COLS))

    def test_ported_cases_match_old(self):
        t = table([("A", "B"), ("B", "C"), ("X", "Y"), ("Y", "X")])
        pd.testing.assert_frame_equal(to_old(combine(t)), old_links.combine(to_old(t)), check_dtype=False)
        self.assertEqual(resolve(combine(t)), old_links.resolve(old_links.combine(to_old(t))))
