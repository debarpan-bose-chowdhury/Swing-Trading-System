"""The engine's session clock: which days a run simulates."""

from datetime import date

from app.market.tradingcal import Calendar
from backtest.engine.feed import Feed


def sessions(cal: Calendar, feed: Feed, start: str, end: str | None, compat: bool) -> list[str]:
    """The run's sessions (ISO text, ascending) from start to end inclusive; end None means the last benchmark date.

    Default: the NSE calendar's trading days, with the range cut to the benchmark's span (calendar days before its first
    or after its last row are not sessions). A trading day inside that span with no benchmark row raises
    ValueError("no benchmark row for <date>"): the old engine skipped such a day silently.
    compat=True: the benchmark's own dates within the range, as backtest/replay.py simulate picks them.
    """
    bench = feed.sessions_with_bench().tolist()
    if compat:
        return [d for d in bench if d >= start and (end is None or d <= end)]
    if not bench:
        return []
    lo, hi = max(start, bench[0]), bench[-1] if end is None else min(end, bench[-1])
    if lo > hi:
        return []
    days = [d.isoformat() for d in cal.days(date.fromisoformat(lo), date.fromisoformat(hi))]
    for d in days:
        if feed.bench_close(d) is None:
            raise ValueError(f"no benchmark row for {d}")
    return days
