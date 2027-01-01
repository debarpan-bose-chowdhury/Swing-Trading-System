"""Symbol links: combining sources with precedence and cycle removal, and resolving a chain to its newest symbol.

Ports the link cases of tests/backtest/test_universe.py; the parity cases compare with backtest.links on the same rows (old column
names Old, New, Date, Source, GapDays): the old code (deleted at cleanup) was run once on them and its output frozen in
fixtures/frozen/old_links.json. The old tables carried GapDays through from their input (0 in every frozen row); the port has no such
column, so the comparison leaves it out.
"""

import json
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from marketdata.core.links import LINK_COLS, combine, resolve, taken_back

FROZEN = Path(__file__).parent / "fixtures" / "frozen"
OLD_COLS = {"old": "Old", "new": "New", "date": "Date", "source": "Source"}


def table(rows, source="MANUAL") -> pd.DataFrame:
    return pd.DataFrame([(o, n, "", source) for o, n in rows], columns=list(LINK_COLS))


def to_old(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.rename(columns=OLD_COLS)


def frozen() -> dict:
    return json.loads((FROZEN / "old_links.json").read_text(encoding="utf-8"))


def old_frame(f: dict) -> pd.DataFrame:
    """A frozen old links table ({columns, rows}) without its GapDays (0 in every frozen row); no columns when the old code left none."""
    if not f["columns"]:
        return pd.DataFrame()
    frame = pd.DataFrame([tuple(r) for r in f["rows"]], columns=f["columns"])
    assert (frame.GapDays == 0).all()
    return frame.drop(columns="GapDays")


class CombineTests(unittest.TestCase):
    def test_manual_and_nse_sources_and_precedence(self):
        manual = table([("EARLYOLD", "LATER"), ("OLD", "OTHER")], "MANUAL")
        nse = pd.DataFrame([("BIRLA3M", "3MINDIA", "2004-06-15", "NSE"), ("ACMEOLD", "ACMENEW", "2010-02-02", "NSE")], columns=list(LINK_COLS))
        t = combine(manual, nse, table([("OLD", "NEW")], "ISIN"))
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


class TakenBackTests(unittest.TestCase):
    def newest(self, *rows):
        return resolve(combine(taken_back(pd.DataFrame(rows, columns=["old", "new", "date"]))))

    def test_a_company_that_takes_its_old_name_back_ends_at_it(self):
        self.assertEqual(self.newest(("A", "B", "2026-06-01"), ("B", "A", "2026-12-30")), {"B": "A"})
        three = (("A", "B", "2026-01-05"), ("B", "C", "2026-02-02"), ("C", "A", "2026-03-02"), ("Z", "B", "2025-01-01"))
        self.assertEqual(self.newest(*three), {"B": "A", "C": "A", "Z": "A"})

    def test_a_loop_of_one_day_is_still_dropped(self):
        self.assertEqual(self.newest(("X", "Y", "2026-01-05"), ("Y", "X", "2026-01-05"), ("P", "Q", "2026-01-05")), {"P": "Q"})


class ParityTests(unittest.TestCase):
    """The same rows through backtest.links (frozen) and marketdata.core.links give the same tables and maps."""

    def test_combine_and_resolve_match_old(self):
        rng = np.random.default_rng(11)
        graphs = frozen()["random graphs"]
        self.assertEqual(len(graphs), 200)
        for old in graphs:  # random graphs: chains, forks, cycles, self-links, conflicting sources
            tables = []
            for source in ("MANUAL", "NSE", "ISIN"):
                pairs = [(f"S{rng.integers(0, 15)}", f"S{rng.integers(0, 15)}") for _ in range(int(rng.integers(0, 12)))]
                tables.append(table(pairs, source))
            new = combine(*tables)
            if not old["combined"]["columns"]:  # backtest.links lost the columns when no link was left; the port keeps them
                self.assertTrue(new.empty)
                continue
            pd.testing.assert_frame_equal(to_old(new), old_frame(old["combined"]), check_dtype=False)
            self.assertEqual(resolve(new), old["resolved"])
        for tables in ([], [table([])], [table([("A", "A")])]):  # nothing left: the old table had no columns, the port keeps them
            self.assertEqual(list(combine(*tables).columns), list(LINK_COLS))

    def test_ported_cases_match_old(self):
        t = table([("A", "B"), ("B", "C"), ("X", "Y"), ("Y", "X")])
        old = frozen()["ported case"]
        pd.testing.assert_frame_equal(to_old(combine(t)), old_frame(old["combined"]), check_dtype=False)
        self.assertEqual(resolve(combine(t)), old["resolved"])
