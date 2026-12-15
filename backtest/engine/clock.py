"""The engine's session clock: which days a run simulates."""

from datetime import date

from backtest.engine.feed import Feed
from backtest.prep import BENCHMARK_MAX_GAP
from marketdata.core.calendar import Calendar


def sessions(cal: Calendar, feed: Feed, start: str, end: str | None, compat: bool) -> list[str]:
    """The run's sessions (ISO text, ascending) from start to end inclusive; end None means the last benchmark date.

    Default: the NSE calendar's trading days, with the range cut to the benchmark's span (calendar days before its first
    or after its last row are not sessions). A trading day inside that span with no benchmark row is still a session: its
    benchmark close is the previous available close carried forward (feed.carry_bench puts that row in the run's index, so every
    reader of the index sees it, and the loop raises a BENCH_GAP:<date> warning on it); the old engine skipped such a day
    silently. Gaps are counted as runs of consecutive trading days without a row, each counted whole over the benchmark's span:
    - a run of at most BENCHMARK_MAX_GAP days from the benchmark's first row to the range's end is carried, warm-up included,
      so a session's index view (the regime's input) is the same whatever `start` is; only its days inside the range are
      sessions, so only they raise BENCH_GAP;
    - a longer run that touches the range raises ValueError("no benchmark row for <first> to <last>: ...");
    - a longer run that ends before the range starts is left as stored (not carried, no error), so a run that starts after it
      sees the same index whatever its start; a run that starts before it stops on it.
    Runs after the range's end are not touched.
    compat=True: the benchmark's own dates within the range, as the old engine picked them; nothing is carried.
    start and end must be ISO dates (YYYY-MM-DD): they are compared as text, so anything else raises ValueError.
    """
    for d in (start, end):
        if d is not None and _iso(d) != d:
            raise ValueError(f"not an ISO date (YYYY-MM-DD): {d!r}")
    bench = feed.sessions_with_bench().tolist()
    if compat:
        return [d for d in bench if d >= start and (end is None or d <= end)]
    if not bench:
        return []
    lo = max(start, bench[0])
    hi = bench[-1] if end is None else min(end, bench[-1])
    if lo > hi:
        return []
    every = [d.isoformat() for d in cal.days(date.fromisoformat(bench[0]), date.fromisoformat(bench[-1]))]
    carry = []
    for run in _missing_runs(every, feed):
        if run[0] > hi:
            continue
        if len(run) > BENCHMARK_MAX_GAP:
            if run[-1] < lo:
                continue  # wholly before the range: left as stored, the same for every start after it
            raise ValueError(f"no benchmark row for {run[0]} to {run[-1]}: {len(run)} consecutive trading days, more than "
                             f"BENCHMARK_MAX_GAP ({BENCHMARK_MAX_GAP}); import the index for that range again")
        carry += [d for d in run if d <= hi]  # warm-up gaps too: the index view must not depend on start
    feed.carry_bench(carry)
    return [d for d in every if lo <= d <= hi]


def _iso(d: str) -> str | None:
    try:
        return date.fromisoformat(d).isoformat()
    except (TypeError, ValueError):
        return None


def _missing_runs(days: list[str], feed: Feed) -> list[list[str]]:
    """The days (ascending trading days) without a benchmark row, as runs of consecutive ones."""
    runs: list[list[str]] = []
    gap = False
    for d in days:
        if feed.bench_close(d) is None:
            if not gap:
                runs.append([])
            runs[-1].append(d)
            gap = True
        else:
            gap = False
    return runs
