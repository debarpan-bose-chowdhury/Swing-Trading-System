"""Factor schedules: the core factors in compact form, computed from the few bars they depend on, cached in a bounded LRU."""

import numpy as np
import pytest

from marketdata.core.adjust import factors
from marketdata.core.models import Action
from marketdata.read.factors import IDENTITY, FactorCache, reduced_rows, schedule, to_days, to_iso
from tests.marketdata.test_store import weekdays


def random_case(rng, n):
    dates = weekdays("2020-01-01", n)
    closes = rng.uniform(50, 150, n).round(2)
    acts = []
    for d in rng.choice(weekdays("2019-12-20", n + 20), size=rng.integers(0, 6), replace=False):
        if rng.random() < 0.5:
            acts.append(Action("X", str(d), "dividend", None, round(float(rng.uniform(0.5, 10)), 2), "t"))
        else:
            acts.append(Action("X", str(d), str(rng.choice(["split", "bonus"])), float(rng.choice([2.0, 5.0, 0.5, 1.5])), None, "t"))
    return dates, closes, acts


@pytest.mark.parametrize("mode", ["raw", "splits", "total"])
def test_schedule_on_reduced_rows_equals_core_factors_on_the_whole_series(mode):
    rng = np.random.default_rng(7)
    for _ in range(200):
        dates, closes, acts = random_case(rng, int(rng.integers(1, 40)))
        full = factors(dates, closes, acts, mode)
        keep = reduced_rows(to_days(dates), to_days([a.ex_date for a in acts]))
        sched = schedule([dates[i] for i in keep], closes[keep], acts, mode)
        np.testing.assert_array_equal(sched.at(to_days(dates)), full)


def test_schedule_answers_days_between_and_after_rows():
    dates = ["2024-01-01", "2024-01-02", "2024-01-05", "2024-01-08"]
    s = schedule(dates, np.array([100.0, 100, 50, 50]), [Action("X", "2024-01-04", "split", 2.0, None, "t")], "splits")
    got = s.at(to_days(["2023-12-01", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2025-01-01"]))
    assert got.tolist() == [0.5, 0.5, 1.0, 1.0, 1.0, 1.0]  # a day with no row takes the basis of the next row on or after it
    assert to_iso(to_days(dates)).tolist() == dates
    assert IDENTITY.at(to_days(dates)).tolist() == [1.0] * 4


def test_cache_is_one_bounded_lru_and_loads_misses_in_one_batch():
    loads = []

    def load(iids, cut, mode):
        loads.append(list(iids))
        days, closes = ["2024-01-01", "2024-01-02"], np.array([10.0, 10.0])
        return {i: schedule(days, closes, [Action("X", "2024-01-02", "split", float(i), None, "t")], mode) for i in iids}

    cache = FactorCache(load)
    assert cache.info().maxsize == 4096
    first = cache.many([2, 4, 5], None, "splits")
    assert loads == [[2, 4, 5]] and first[4].vals.tolist() == [0.25, 1.0]
    cache.many([2, 4, 5], None, "splits")
    assert loads == [[2, 4, 5]]  # all hits
    cache.many([4, 8], None, "splits")
    assert loads == [[2, 4, 5], [8]]  # only the miss and what follows it
    cache.many([4], "2024-01-01", "splits")
    assert loads[-1] == [4]  # another cut is another key
    assert cache.info().currsize == 5
    cache.clear()
    assert cache.info().currsize == 0


def test_cache_never_grows_past_its_bound():
    cache = FactorCache(lambda iids, cut, mode: {}, maxsize=8)
    for day in range(1, 29):
        cache.many([1, 2], f"2024-02-{day:02d}", "splits")
    assert cache.info().currsize == 8
