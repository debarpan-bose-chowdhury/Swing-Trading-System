"""Universe: live market-cap buckets (port of the old metadata pipeline's filter) and the point-in-time liquidity membership (port of
the old point-in-time universe builder's ranking). Parity cases compare with the old functions' output on the same data, built inside each test: the
old code (deleted at cleanup) was run once on it and its output frozen under fixtures/frozen/."""

import json
import tracemalloc
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from marketdata.config import load_config
from marketdata.core.calendar import rebalance_dates
from marketdata.core.universe import (
    USABLE_GAP_DAYS,
    Membership,
    _recent_rows,
    check_live_rules,
    live_buckets,
    pit_membership,
    scope_symbols,
    trailing_median,
    value_panel,
)
from marketdata.read.checks import pit_rules

FROZEN = Path(__file__).parent / "fixtures" / "frozen"
AS_OF = "2026-09-28"
RULES = {
    "minInceptionDays": 365,
    "capBuckets": [
        {"name": "LargeCap", "minMarketCap": 1000, "topN": 2},
        {"name": "MidCap", "minMarketCap": 100, "topN": 2},
        {"name": "SmallCap", "minMarketCap": 10, "topN": 2},
    ],
}
SIZES = {"LargeCap": 2, "MidCap": 2, "SmallCap": 2}
OLD_MEMBER_COLS = {"date": "Date", "bucket": "Bucket", "symbol": "Symbol", "rank": "Rank"}


def frozen(name: str) -> dict:
    return json.loads((FROZEN / name).read_text(encoding="utf-8"))


def frozen_frame(f: dict) -> pd.DataFrame:
    """A frame frozen as {columns, rows}, built as the old code built it (a frame of Python rows)."""
    return pd.DataFrame([tuple(r) for r in f["rows"]], columns=f["columns"])


def weekdays(start: str, n: int) -> list[str]:
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def market(rows, day=AS_OF) -> tuple[pd.DataFrame, pd.DataFrame]:
    """rows: (symbol, market cap, listed ISO date or None) -> (caps, instruments) frames."""
    caps = pd.DataFrame([(s, day, c) for s, c, _ in rows], columns=["symbol", "date", "market_cap"])
    inst = pd.DataFrame([(s, listed) for s, _, listed in rows], columns=["symbol", "listed"])
    return caps, inst


def stock(symbol, cap, listed="2000-01-01"):
    return (symbol, cap, listed)


def panel(days, values: dict) -> pd.DataFrame:
    return pd.DataFrame({k: pd.Series(v, index=days, dtype="float32") for k, v in values.items()}).sort_index()


def long(days, values: dict) -> pd.DataFrame:
    """symbol -> daily values (NaN = no row) as a long values frame symbol, date, value."""
    rows = [(s, d, float(x)) for s, v in values.items() for d, x in zip(days, v, strict=True) if np.isfinite(x)]
    return pd.DataFrame(rows, columns=["symbol", "date", "value"])


class LiveBucketTests(unittest.TestCase):
    def buckets(self, rows, rules=RULES, as_of=AS_OF):
        return live_buckets(*market(rows), as_of, rules)

    def test_buckets_ranges_sorting_and_topn(self):
        got = self.buckets([stock("L1", 5000), stock("L2", 3000), stock("L3", 2000), stock("M1", 500), stock("S1", 50), stock("TINY", 5)])
        self.assertEqual(got, {"LargeCap": ["L1", "L2"], "MidCap": ["M1"], "SmallCap": ["S1"]})  # L3 dropped, not demoted; TINY below all

    def test_threshold_boundaries_inclusive_lower_exclusive_upper(self):
        got = self.buckets([stock("A", 1000), stock("B", 999), stock("C", 100), stock("D", 10), stock("E", 9)])
        self.assertEqual(got, {"LargeCap": ["A"], "MidCap": ["B", "C"], "SmallCap": ["D"]})

    def test_ties_broken_by_symbol_ascending(self):
        self.assertEqual(self.buckets([stock("Z", 500), stock("A", 500), stock("M", 500)])["MidCap"], ["A", "M"])

    def test_recent_listings_excluded_exactly_at_min_days(self):
        got = self.buckets([stock("OLD", 500, "2025-09-28"), stock("NEW", 500, "2025-09-29"), stock("ISO", 400, "2020-01-01")])
        self.assertEqual(got["MidCap"], ["OLD", "ISO"])

    def test_rows_without_a_listing_date_or_a_cap_are_skipped(self):
        caps, inst = market([stock("NODATE", 500, None), stock("BADDATE", 500, "01-JAN-2000"), stock("NOCAP", np.nan), stock("OK", 500)])
        caps = pd.concat([caps, pd.DataFrame([("NOINST", AS_OF, 500.0)], columns=list(caps.columns))], ignore_index=True)
        inst = pd.concat([inst, pd.DataFrame([("NOCAPROW", "2000-01-01")], columns=list(inst.columns))], ignore_index=True)
        self.assertEqual(live_buckets(caps, inst, AS_OF, RULES)["MidCap"], ["OK"])  # in only one frame: dropped, as the old join did

    def test_empty_bucket_is_an_empty_list(self):
        self.assertEqual(self.buckets([stock("M", 500)]), {"LargeCap": [], "MidCap": ["M"], "SmallCap": []})

    def test_empty_frames_give_empty_buckets(self):
        caps, inst = market([stock("A", 500)])
        empty = {"LargeCap": [], "MidCap": [], "SmallCap": []}
        self.assertEqual(live_buckets(caps, inst.iloc[:0], AS_OF, RULES), empty)
        self.assertEqual(live_buckets(caps.iloc[:0], inst, AS_OF, RULES), empty)

    def test_unsorted_rules_are_evaluated_highest_threshold_first(self):
        rules = {**RULES, "capBuckets": list(reversed(RULES["capBuckets"]))}
        got = self.buckets([stock("L", 5000), stock("M", 500)], rules)
        self.assertEqual(list(got), ["LargeCap", "MidCap", "SmallCap"])
        self.assertEqual((got["LargeCap"], got["MidCap"]), (["L"], ["M"]))

    def test_arbitrary_bucket_count(self):
        rules = {"minInceptionDays": 365, "capBuckets": [{"name": "Only", "minMarketCap": 100, "topN": 1}]}
        self.assertEqual(self.buckets([stock("A", 500), stock("B", 400)], rules), {"Only": ["A"]})

    def test_caps_are_the_newest_snapshot_on_or_before_as_of(self):
        caps = pd.DataFrame(
            [("A", "2026-09-24", 5000.0), ("B", "2026-09-24", 500.0), ("B", "2026-09-25", 2000.0), ("C", "2026-09-29", 9000.0)],
            columns=["symbol", "date", "market_cap"],
        )
        inst = pd.DataFrame({"symbol": ["A", "B", "C"], "listed": "2000-01-01"})
        got = live_buckets(caps, inst, AS_OF, RULES)  # the 25th is the snapshot: A has no cap that day, C's is after as_of
        self.assertEqual(got, {"LargeCap": ["B"], "MidCap": [], "SmallCap": []})
        self.assertEqual(live_buckets(caps, inst, "2026-09-01", RULES), {"LargeCap": [], "MidCap": [], "SmallCap": []})

    def test_bad_input_raises(self):
        caps, inst = market([stock("A", 500)])
        for bad, pattern in [
            ({"capBuckets": RULES["capBuckets"]}, "minInceptionDays"),
            ({**RULES, "capBuckets": [{"name": "X", "minMarketCap": 1}]}, "topN"),
            ({**RULES, "capBuckets": []}, "capBuckets"),
            ({**RULES, "capBuckets": [{"name": "X", "minMarketCap": "1", "topN": 1}]}, "minMarketCap"),
            ({**RULES, "capBuckets": [RULES["capBuckets"][0], RULES["capBuckets"][0]]}, "repeat"),
        ]:
            with self.subTest(pattern), self.assertRaisesRegex(ValueError, pattern):
                live_buckets(caps, inst, AS_OF, bad)
        with self.assertRaisesRegex(ValueError, "as_of"):
            live_buckets(caps, inst, "28-09-2026", RULES)
        with self.assertRaisesRegex(ValueError, "market_cap"):
            live_buckets(caps.drop(columns="market_cap"), inst, AS_OF, RULES)
        with self.assertRaisesRegex(ValueError, "listed"):
            live_buckets(caps, inst.drop(columns="listed"), AS_OF, RULES)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            live_buckets(caps, pd.concat([inst, inst]), AS_OF, RULES)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            live_buckets(pd.concat([caps, caps]), inst, AS_OF, RULES)


class LiveBucketParityTests(unittest.TestCase):
    """test_live_buckets_matches_filter: the old filter tests' fixtures (tests/app/test_metadata.py) through the old filter (raw CSV in,
    bucket CSVs out; run once, frozen in fixtures/frozen/old_live_buckets.json) and through live_buckets give the same symbols in the
    same order."""

    @staticmethod
    def iso(text: str) -> str | None:
        """The old filter's date reading (its common.parse_date): DD-MON-YYYY or ISO, else unreadable."""
        for fmt in ("%d-%b-%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text.strip(), fmt).date().isoformat()
            except ValueError:
                continue
        return None

    def new(self, rows, rules) -> dict[str, list[str]]:
        caps = pd.DataFrame([(s, AS_OF, pd.to_numeric(c, errors="coerce")) for s, c, _ in rows], columns=["symbol", "date", "market_cap"])
        inst = pd.DataFrame([(s, self.iso(d)) for s, _, d in rows], columns=["symbol", "listed"])
        return live_buckets(caps, inst, AS_OF, rules)

    def test_live_buckets_matches_filter(self):
        j = "01-JAN-2000"
        cases = {
            "ranges": [("L1", 5000, j), ("L2", 3000, j), ("L3", 2000, j), ("M1", 500, j), ("S1", 50, j), ("TINY", 5, j)],
            "boundaries": [("A", 1000, j), ("B", 999, j), ("C", 100, j), ("D", 10, j), ("E", 9, j)],
            "ties": [("Z", 500, j), ("A", 500, j), ("M", 500, j)],
            "listing age": [("OLD", 500, "28-SEP-2025"), ("NEW", 500, "29-SEP-2025"), ("ISO", 400, "2020-01-01")],
            "bad rows": [("NODATE", 500, "garbage"), ("NOCAP", "abc", j), ("OK", 500, j)],
            "empty bucket": [("M", 500, j)],
        }
        rng = np.random.default_rng(5)  # a realistic day: 2,500 symbols, caps over five decades, a spread of listing dates
        listed = pd.Timestamp("2026-09-28") - pd.to_timedelta(rng.integers(0, 9000, 2500), unit="D")
        caps = np.round(10 ** rng.uniform(0, 5, 2500), 2)
        caps[::50] = 1000.0  # exact boundary hits and ties
        cases["realistic"] = [(f"S{i:04d}", float(c), d.strftime("%d-%b-%Y").upper()) for i, (c, d) in enumerate(zip(caps, listed, strict=True))]
        big = {
            "minInceptionDays": 365,
            "capBuckets": [
                {"name": "LargeCap", "minMarketCap": 20000, "topN": 50},
                {"name": "MidCap", "minMarketCap": 5000, "topN": 50},
                {"name": "SmallCap", "minMarketCap": 500, "topN": 50},
            ],
        }
        rule_list = [
            RULES,
            {**RULES, "capBuckets": list(reversed(RULES["capBuckets"]))},
            big,
            {"minInceptionDays": 365, "capBuckets": [{"name": "Only", "minMarketCap": 100, "topN": 1}]},
        ]
        old = frozen("old_live_buckets.json")
        self.assertEqual((old["asOf"], old["rules"]), (AS_OF, rule_list))
        self.assertEqual(len(old["results"]), len(cases) * len(rule_list))
        for r in old["results"]:
            rules = rule_list[r["rules"]]
            with self.subTest(r["case"], rules=[b["name"] for b in rules["capBuckets"]]):
                self.assertEqual(self.new(cases[r["case"]], rules), r["buckets"])
        self.assertEqual([len(v) for v in self.new(cases["realistic"], big).values()], [50, 50, 50])


class RankingTests(unittest.TestCase):
    """Ported from the old universe builder's RankingTests (tests/backtest, deleted at cleanup)."""

    def setUp(self):
        self.days = weekdays("2020-01-01", 300)

    def test_trailing_median_needs_enough_observations_and_uses_only_the_past(self):
        v = np.arange(300, dtype=float)
        v[200:] = 1e9  # a later spike must not leak into an earlier date
        p = panel(self.days, {"A": v, "B": np.where(np.arange(300) < 150, np.nan, 5.0)})
        got = trailing_median(p, [self.days[99], self.days[199], self.days[160]], window=50, min_obs=30)
        self.assertAlmostEqual(float(got.A.iloc[0]), float(np.median(np.arange(50, 100))))
        self.assertAlmostEqual(float(got.A.iloc[1]), float(np.median(np.arange(150, 200))))  # the spike after day 199 is not seen
        self.assertTrue(np.isnan(got.B.iloc[0]))  # B has no data yet
        self.assertTrue(np.isnan(got.B.iloc[2]))  # 10 observations < 30

    def test_scope_is_everyone_who_was_ever_near_the_top_dead_names_included_and_rights_excluded(self):
        p = panel(
            self.days,
            {
                "OLDBIG": np.r_[np.full(120, 900.0), np.full(180, np.nan)],
                "NEWBIG": np.r_[np.full(120, 100.0), np.full(180, 800.0)],
                "MID": np.full(300, 300.0),
                "TINY": np.full(300, 1.0),
                "IBUL-RE": np.full(300, 5000.0),
            },
        )
        self.assertEqual(scope_symbols(p, top=2, window=40, min_obs=20, exclude=r"-RE\d*$"), ["MID", "NEWBIG", "OLDBIG"])

    def test_bands_are_filled_in_rank_order_and_unusable_names_are_skipped_and_counted(self):
        values = long(self.days, {f"S{i}": np.full(300, 1000.0 - 10 * i) for i in range(8)})
        m = pit_membership(values, SIZES, 40, 20, None, dates=[self.days[250]], usable=lambda s, d: s != "S1")  # S1 has no usable series
        got = {b: list(g.sort_values("rank").symbol) for b, g in m.table.groupby("bucket")}
        self.assertEqual(got, {"LargeCap": ["S0", "S2"], "MidCap": ["S3", "S4"], "SmallCap": ["S5", "S6"]})
        self.assertEqual(m.table["rank"].tolist(), [1, 2, 3, 4, 5, 6])
        self.assertEqual(m.holes[self.days[250]], 1)  # S1 would have been in the top 6

    def test_membership_on_a_day_does_not_depend_on_later_values(self):
        base = {f"S{i}": np.full(300, 1000.0 - 10 * i) for i in range(6)}
        later = {k: v.copy() for k, v in base.items()}
        later["S5"][260:] = 1e9
        a = pit_membership(long(self.days, base), SIZES, 40, 20, None, dates=[self.days[250]])
        b = pit_membership(long(self.days, later), SIZES, 40, 20, None, dates=[self.days[250]])
        pd.testing.assert_frame_equal(a.table, b.table)
        self.assertEqual(a.hash_bytes(), b.hash_bytes())

    def test_renamed_symbols_are_one_name_in_the_value_panel(self):
        rows = pd.DataFrame(
            [("OLD", d, 10.0) for d in self.days[:50]] + [("NEW", d, 20.0) for d in self.days[50:100]] + [("NEW", self.days[10], 99.0)],
            columns=["symbol", "date", "value"],
        )
        p = value_panel(rows, {"OLD": "NEW"})
        self.assertEqual(list(p.columns), ["NEW"])
        self.assertEqual((float(p.NEW.iloc[0]), float(p.NEW.iloc[60])), (10.0, 20.0))
        self.assertEqual(float(p.NEW.loc[self.days[10]]), 99.0)  # the larger value wins an overlap day

    def test_membership_lookup_uses_the_newest_date_on_or_before(self):
        tbl = pd.DataFrame([("2020-01-10", "LargeCap", "A", 1), ("2020-01-17", "LargeCap", "B", 1)], columns=["date", "bucket", "symbol", "rank"])
        m = Membership(tbl, ["LargeCap", "MidCap"])
        self.assertEqual((m.at("2020-01-09")["LargeCap"], m.at("2020-01-12")["LargeCap"], m.at("2020-02-01")["LargeCap"]), (set(), {"A"}, {"B"}))
        self.assertEqual(m.at("2020-01-12")["MidCap"], set())

    def test_default_usable_means_a_recent_row(self):
        """Without a usable callback a name is rankable on a date when it has a row on it or within the 5 calendar days before (a
        halted day is not a dead name): the old builder's usable() on the name's own rows."""
        vals = {f"S{i}": np.full(300, 1000.0 - 10 * i) for i in range(8)}
        vals["S0"][101:] = np.nan  # last row on day 100
        values = long(self.days, vals)
        on = {d: pit_membership(values, SIZES, 40, 20, None, dates=[d]).at(d)["LargeCap"] for d in (self.days[101], self.days[102], self.days[110])}
        self.assertIn("S0", on[self.days[101]])  # a day later: still usable
        self.assertIn("S0", on[self.days[102]])  # two sessions (and a weekend at most) later
        self.assertNotIn("S0", on[self.days[110]])  # more than 5 calendar days: skipped, though its median is still there

    def test_recent_rows_before_a_first_row_is_not_usable(self):
        """A name with no row yet on a date is not usable then (an int64 sentinel once overflowed into "usable")."""
        values = long(self.days, {"A": np.full(300, 5.0), "LATE": np.r_[np.full(200, np.nan), np.full(100, 5.0)]})
        usable = _recent_rows(values, None, [self.days[10], self.days[199], self.days[200], self.days[250]], USABLE_GAP_DAYS)
        self.assertEqual([usable("LATE", d) for d in (self.days[10], self.days[199], self.days[200], self.days[250])], [False, False, True, True])
        self.assertTrue(usable("A", self.days[10]))
        self.assertFalse(usable("NOPE", self.days[10]))

    def test_recent_rows_never_builds_a_dense_int64_grid(self):
        """Memory stays near one byte a (day, symbol) cell: at full NSE size (4,700 days x 4,000 names) a dense int64 grid was ~0.6 GB."""
        days, n = weekdays("2008-01-01", 1500), 1000
        rng = np.random.default_rng(1)
        sym = rng.integers(0, n, 60000)
        values = pd.DataFrame({"symbol": [f"S{i}" for i in sym], "date": np.array(days)[rng.integers(0, len(days), 60000)], "value": 1.0})
        dates = days[::5]
        tracemalloc.start()
        usable = _recent_rows(values, None, dates, USABLE_GAP_DAYS)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertLess(peak, len(days) * n * 4)  # a dense int64 days x symbols grid alone is 8 bytes a cell
        expect = values.groupby("symbol").date.apply(set)
        for d in dates[::20]:
            lo = (date.fromisoformat(d) - timedelta(days=USABLE_GAP_DAYS)).isoformat()
            for s in ("S0", "S1", "S999"):
                self.assertEqual(usable(s, d), any(lo <= x <= d for x in expect.get(s, set())), (s, d))

    def test_dead_names_are_ranked_while_alive_and_rights_are_excluded(self):
        """Ported from BuildTests: values priced from the bhavcopy rank dead names by liquidity while they trade."""
        days = weekdays("2020-01-01", 260)
        names = {"BIG": 900.0, "DEAD": 800.0, "MID": 500.0, "REN": 400.0, "SMALL": 300.0, "TINY": 1.0, "IBUL-RE": 5000.0}
        vals = {t: np.array([v * 1e6 * (1 + (i % 3) * 0.01) if not (t == "DEAD" and i >= 150) else np.nan for i in range(260)]) for t, v in names.items()}
        m = pit_membership(long(days, vals), SIZES, 120, 60, r"-RE\d*$")
        weekly = [str(d.date()) for d in rebalance_dates(pd.DatetimeIndex(days))]
        self.assertEqual(m.days, weekly[weekly.index(m.days[0]) :])  # every week once 60 observations exist
        self.assertEqual(m.at(days[-1])["LargeCap"], {"BIG", "MID"})  # DEAD has stopped by the end
        self.assertEqual(m.at(days[100])["LargeCap"], {"BIG", "DEAD"})  # alive and second-biggest then
        self.assertNotIn("IBUL-RE", set(m.table.symbol))
        self.assertEqual(m.at("2019-01-01"), {"LargeCap": set(), "MidCap": set(), "SmallCap": set()})

    def test_default_dates_are_the_weekly_rebalance_dates_of_the_values(self):
        values = long(self.days, {"A": np.full(300, 5.0)})
        m = pit_membership(values, {"LargeCap": 1}, 10, 5, None)
        weekly = [str(d.date()) for d in rebalance_dates(pd.DatetimeIndex(self.days))]
        self.assertEqual(sorted(m.holes), weekly)  # every rebalance date is ranked, even one with too few observations
        self.assertEqual(m.days, weekly[1:])  # the first week has 3 rows < min_obs 5: no membership row that day

    def test_no_values_gives_an_empty_membership(self):
        values = pd.DataFrame({"symbol": pd.Series([], dtype=str), "date": pd.Series([], dtype=str), "value": pd.Series([], dtype=float)})
        m = pit_membership(values, SIZES, 10, 5, None, dates=["2020-01-03"])
        self.assertTrue(m.table.empty)
        self.assertEqual((m.holes, m.at("2020-01-03")), ({"2020-01-03": 0}, {"LargeCap": set(), "MidCap": set(), "SmallCap": set()}))

    def test_bad_input_raises(self):
        values = long(self.days[:5], {"A": np.full(5, 5.0)})
        for kwargs, pattern in [
            ({"values": values.drop(columns="value")}, "value"),
            ({"values": values.assign(date="01-01-2020")}, "ISO"),
            ({"sizes": {}}, "sizes"),
            ({"sizes": {"LargeCap": -1}}, "sizes"),
            ({"window": 0}, "window"),
            ({"min_obs": 0}, "min_obs"),
            ({"dates": ["2020-1-3"]}, "ISO"),
        ]:
            args = {"values": values, "sizes": SIZES, "window": 3, "min_obs": 1, "exclude": None} | kwargs
            with self.subTest(pattern), self.assertRaisesRegex(ValueError, pattern):
                pit_membership(**args)


def synthetic_market(n_symbols: int, n_days: int, seed: int):
    """A values frame with births, deaths, gaps, renames (old -> new on one day), a rights entitlement and exact ties.
    Returns (values with lower-case columns, final map, days)."""
    rng = np.random.default_rng(seed)
    days = weekdays("2015-01-01", n_days)
    base = 10 ** rng.uniform(5, 9, n_symbols)
    v = base * rng.lognormal(0.0, 0.6, (n_days, n_symbols))
    born, died = rng.integers(0, n_days // 2, n_symbols), rng.integers(n_days // 2, n_days * 2, n_symbols)
    t = np.arange(n_days)[:, None]
    v[(t < born) | (t >= died)] = np.nan
    v[rng.random((n_days, n_symbols)) < 0.03] = np.nan  # halted days
    v[:, 1] = v[:, 2]  # exact ties
    syms = [f"S{i:04d}" for i in range(n_symbols)]
    syms[7] = "IBUL-RE"
    values = pd.DataFrame({"symbol": np.repeat(syms, n_days), "date": np.tile(days, n_symbols), "value": v.T.ravel()})
    values = values[values.value.notna()]
    cut = days[n_days // 2]  # S0010 renamed S0011 halfway; S0012 -> S0013 overlap one day (the larger value wins)
    values = values[~((values.symbol == "S0011") & (values.date < cut)) & ~((values.symbol == "S0010") & (values.date >= cut))]
    final = {"S0010": "S0011", "S0012": "S0013"}
    return values.reset_index(drop=True), final, days


class PitParityTests(unittest.TestCase):
    """pit_membership against the old universe builder's value_panel, scope_symbols, trailing_median, memberships and Membership on the
    same rows (old columns Ticker, Date, Value): the same membership table, ranks, ties, holes, lookups and hash_bytes. The old side
    was run once on these rows and frozen in fixtures/frozen/old_pit_membership.json (its rebalance dates were
    the old app.analyst.regime.rebalance_dates, the same as marketdata's)."""

    def check(self, new: Membership, old: dict, probe: list[str]):
        table = frozen_frame(old["table"])
        self.assertGreater(len(table), 0)
        pd.testing.assert_frame_equal(new.table.rename(columns=OLD_MEMBER_COLS), table)
        self.assertEqual(new.holes, old["holes"])
        self.assertEqual(new.hash_bytes().hex(), old["hash"])
        self.assertEqual(sorted(old["at"]), sorted(probe))
        for d in probe:
            self.assertEqual(new.at(d), {b: set(s) for b, s in old["at"][d].items()}, d)

    def test_pit_membership_matches_old_with_the_callers_usable_and_scope(self):
        values, final, days = synthetic_market(60, 400, seed=1)
        dates = [str(d.date()) for d in rebalance_dates(pd.DatetimeIndex(days))]
        sizes = {"LargeCap": 5, "MidCap": 5, "SmallCap": 5}
        dead = {"S0003", "S0020"}

        def has(s, d):
            return s not in dead or d < days[150]

        frozen_pit = frozen("old_pit_membership.json")
        for scope_top in (None, 25):
            with self.subTest(scope_top=scope_top):
                old = frozen_pit[f"callers usable, scopeTop {scope_top}"]
                self.assertEqual(dates, old["dates"])
                new = pit_membership(values, sizes, 60, 30, r"-RE\d*$", dates=dates, final=final, usable=has, scope_top=scope_top)
                self.check(new, old, [days[0], days[100], days[250], days[-1], "2099-01-01"])
                self.assertGreater(sum(old["holes"].values()), 0)

    def test_pit_membership_matches_old_with_the_default_usable_and_dates(self):
        """Defaults: weekly rebalance dates of the values (the old builder's rebalance_dates of the trading days) and the old usable()
        on each final name's own rows (a row on the day or within 5 calendar days before it)."""
        values, final, days = synthetic_market(60, 400, seed=2)
        dates = [str(d.date()) for d in rebalance_dates(pd.DatetimeIndex(sorted(set(values.date))))]  # the values' trading days
        self.assertNotEqual(dates[0], str(rebalance_dates(pd.DatetimeIndex(days))[0].date()))  # no row in the first weeks
        old = frozen("old_pit_membership.json")["default usable and dates"]
        self.assertEqual(dates, old["dates"])
        new = pit_membership(values, {"LargeCap": 4, "MidCap": 6, "SmallCap": 8}, 40, 20, None, final=final)
        self.check(new, old, days[::17])
        self.assertLessEqual({"S0001", "S0002"}, set(new.table.symbol))  # the exact tie is ranked in the same order
        self.assertGreater(sum(old["holes"].values()), 0)

    def test_ported_ranking_cases_match_old(self):
        days = weekdays("2020-01-01", 300)
        vals = {f"S{i}": np.full(300, 1000.0 - 10 * i) for i in range(8)}
        old = frozen("old_pit_membership.json")
        new = pit_membership(long(days, vals), SIZES, 40, 20, None, dates=[days[250]], usable=lambda s, d: s != "S1")
        self.check(new, old["ported ranking case"], [days[250]])
        p = panel(days, {"A": np.r_[np.arange(200.0), np.full(100, np.nan)], "B": np.where(np.arange(300) < 150, np.nan, 5.0)})
        med = old["ported trailing median"]
        want = pd.DataFrame(np.array([[np.nan if v is None else v for v in r] for r in med["rows"]], dtype="float32"), index=med["index"],
                            columns=med["columns"])
        pd.testing.assert_frame_equal(trailing_median(p, days[::13], 50, 30), want)
        self.assertEqual(scope_symbols(p, 1, 40, 20, None), old["ported scope"])


class LiveRulesConfigTests(unittest.TestCase):
    """The live cap buckets' rules are market data's (config liveBuckets, moved from app/config/config.json's filter block): checked
    strictly when the config loads, so a bad bucket is refused before any run reads the universe (N06)."""

    def test_the_packaged_rules_are_the_three_buckets_highest_first(self):
        from marketdata.api import live_bucket_names, live_bucket_rules

        cfg = load_config(env={})
        self.assertEqual(live_bucket_names(cfg), ["LargeCap", "MidCap", "SmallCap"])
        rules = live_bucket_rules(cfg)
        rules["capBuckets"][0]["topN"] = 1  # a copy: the config is left as it was
        self.assertEqual(live_bucket_rules(cfg)["capBuckets"][0]["topN"], 50)

    def test_a_bad_bucket_is_refused_naming_the_file_and_key(self):
        rules = load_config(env={})["liveBuckets"]
        first, *rest = rules["capBuckets"]
        for change, message in (({"capBuckets": [{**first, "topN": 0}, *rest]}, r"liveBuckets.capBuckets\[0\].topN=0"),
                                ({"capBuckets": [{**first, "topN": -5}, *rest]}, r"capBuckets\[0\].topN=-5"),
                                ({"capBuckets": [first, {**rest[0], "minMarketCap": "5e11"}, rest[1]]}, r"capBuckets\[1\].minMarketCap='5e11'"),
                                ({"capBuckets": [first, first, *rest]}, r"capBuckets\[1\].name='LargeCap'"),
                                ({"capBuckets": []}, "capBuckets must be a list with at least one bucket"),
                                ({"minInceptionDays": -1}, "liveBuckets.minInceptionDays=-1")):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                check_live_rules(rules | change, "config.json: liveBuckets")
        with self.assertRaisesRegex(ValueError, "liveBuckets: missing"):
            check_live_rules(None, "config.json: liveBuckets")

    def test_an_overlay_with_a_bad_bucket_is_refused_naming_its_file(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "mine.json"
            overlay.write_text(json.dumps({"liveBuckets": {"capBuckets": [{"name": "LargeCap", "minMarketCap": 1, "topN": 0}]}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"mine.json: liveBuckets.capBuckets\[0\].topN=0"):
                load_config(overlay, env={})


def test_pit_rules_refuse_a_window_that_needs_more_days_than_it_holds():
    rules = {"sizes": {}, "rankWindow": 20, "rankMinObs": 20}
    assert pit_rules(rules) == rules
    for days in (0, 21):
        with pytest.raises(ValueError, match="rankMinObs must be from 1 to rankWindow"):
            pit_rules({**rules, "rankMinObs": days})
    with pytest.raises(ValueError, match="rankWindow must be a window of 1 session or more, got 0"):
        pit_rules({**rules, "rankWindow": 0})
