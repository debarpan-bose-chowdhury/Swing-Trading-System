"""The update's stock bars step and the daily sample check.

Sessions are fetched oldest first, one write a session (all of a day's rows or none), so the newest stored session is always the
store's own word on how far the run got, after a crash too. A session no source has any bar for, followed by one that has, is an issue
(day_missing: a holiday the calendar lacks, most likely) and the run goes on; empty sessions at the end fail the step and are asked
again next run. A session not published yet ends the step: it is fetched by the next run.

Per-stock sources are asked only for the stocks that are alive: a bar stored in the last quality.dormantAfterSessions stored sessions
(today's dead-ticker rule), or listed since. A whole-market file still offers every listed stock, so a stock that trades again is
picked up from it.
"""

import random

import pandas as pd

from marketdata.core.models import BAR_COLS
from marketdata.core.ports import DailyBars
from marketdata.errors import NotPublished
from marketdata.services.agreement import compare
from marketdata.services.routing import DayBars, Router
from marketdata.services.run import Run, StepFailed
from marketdata.services.steps import BACKFILL_HINT, shift

DORMANT_AFTER = 5  # sessions; config quality.dormantAfterSessions overrides


class Alive:
    """A per-stock DailyBars source asked only for the symbols in `alive` (a set the step updates each session); the others get an
    empty answer without a call. Same name, limits and credentials as the source, so its breaker and order apply."""

    whole_market = False

    def __init__(self, source):
        self.source = source
        self.name, self.limits, self.credentials = source.name, source.limits, source.credentials
        self.alive: set[str] = set()

    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        asked = [s for s in symbols or [] if s in self.alive]
        if not asked:
            return pd.DataFrame(columns=list(BAR_COLS))
        return self.source.bars(day, asked)

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        return self.source.history(symbol, start, end)


def bars_router(run: Run) -> tuple[Router, list[Alive]]:
    """A Router for dailyBars over the run's sources, each per-stock one wrapped in Alive."""
    registry, wrapped = dict(run.sources.registry), []
    for name in run.order.get("dailyBars", []):
        source = registry[name]
        if isinstance(source, DailyBars) and not source.whole_market:
            registry[name] = Alive(source)
            wrapped.append(registry[name])
    return run.router_for({"dailyBars": run.order.get("dailyBars", [])}, registry), wrapped


def bars_step(run: Run, prev: str | None) -> tuple[Router, str, DayBars] | None:
    """Every session after prev (the newest stored before the run) through the newest final session. Returns (router, day, the
    day's answer) for the newest session stored, for the sample check."""
    if prev is None:
        run.behind.append(f"dailyBars: {BACKFILL_HINT} first")
        return None
    days = run.calendar.sessions_between(prev, run.newest)
    if not days or not run.order.get("dailyBars"):
        return None
    router, wrapped = bars_router(run)
    equity = run.store.instruments("equity")
    ids = equity.instrument_id.tolist()
    starts = equity.listed.astype(object).where(equity.listed.notna(), "").astype(str)  # unknown listing: listed all along
    ends = equity.delisted.astype(object).where(equity.delisted.notna(), "9999-12-31").astype(str)
    dormant = int(run.cfg["quality"].get("dormantAfterSessions", DORMANT_AFTER))
    before, newest, empty = prev, None, []
    for day in days:
        listed = equity[(starts <= day) & (ends > day)]
        since = shift(run.calendar, before, max(dormant - 1, 0))
        recent = run.store.bars(ids, since, before)
        alive = set(recent.symbol) | set(listed.symbol[starts[listed.index] > since])
        for source in wrapped:
            source.alive = alive
        try:
            got = router.fetch_day_bars(day, sorted(listed.symbol), recent[recent.date == before][list(BAR_COLS)], run.store.actions(None, day, day))
        except NotPublished:
            run.behind.append(f"dailyBars: {day} not published yet; the next run fetches it")
            break
        if got.rows.empty:
            empty.append((day, got))
            continue
        with run.write(day) as w:
            for missing_day, answer in empty:
                run.issue(w, "day_missing", f"no source gave any bar for {missing_day} though {day} has bars: a holiday the calendar lacks?", day=missing_day)
                run.log_rejections(w, answer.rejections, skip=lambda r: r.rule == "missing_all_sources")
            w.upsert_bars(got.rows)
            run.log_rejections(w, got.rejections, skip=lambda r, a=alive: r.rule == "missing_all_sources" and r.symbol not in a)
        empty = []
        run.caught.setdefault("dailyBars", []).append(day)
        before, newest = day, (router, day, got)
    if empty:
        with run.write(None, data=False) as w:
            for _, answer in empty:
                run.log_rejections(w, answer.rejections, skip=lambda r: r.rule == "missing_all_sources")
        raise StepFailed(f"no source gave any bar for {empty[0][0]} .. {empty[-1][0]}")
    if before < run.newest and not any(b.startswith("dailyBars") for b in run.behind):
        run.behind.append(f"dailyBars: stored through {before}, the newest final session is {run.newest}")
    return newest


def sample_step(run: Run, router: Router, day: str, got: DayBars) -> None:
    """sampleCheck.stocks stocks of day (picked at random, seeded by the day), fetched again from the next source in the dailyBars
    order and compared (agreement.compare). A stock that disagrees is a drift issue; the main source's rows stay as stored and the
    backup's are never stored. None coming back at all is its own issue (sample_unmatched), not drift."""
    check = run.cfg["sampleCheck"]
    order = run.order.get("dailyBars", [])
    later = [s for s, used in got.used.items() if used in order and order.index(used) < len(order) - 1]
    if not later or int(check["stocks"]) <= 0:
        return
    picked = sorted(random.Random(day).sample(sorted(later), min(int(check["stocks"]), len(later))))
    other = router.sample(day, picked, got.used)
    report = compare(got.rows[got.rows.symbol.isin(picked)], other, float(check["priceTol"]), float(check["volumeTol"]))
    with run.write(day, data=False) as w:
        if report.matched == 0:
            run.issue(w, "sample_unmatched", f"none of the {len(picked)} sampled stocks came back from the next source", day=day)
            return
        backup = dict(zip(other.symbol, other.source, strict=True))
        for (symbol, when), rows in report.mismatches.groupby(["symbol", "date"], sort=True):
            text = "; ".join(f"{r.column} {r.a:g} vs {r.b:g} ({r.rel_diff:.1%})" for r in rows.itertuples(index=False))
            detail = f"{got.used[symbol]} vs {backup[symbol]}: {text}"
            run.issue(w, "drift", detail, symbol=symbol, day=when, source=backup[symbol])
            run.drift.append(f"{symbol} {when}: {detail}")
    run.caught.setdefault("sampleCheck", []).append(f"{day}: {report.matched} compared, {report.matched - report.agreeing} disagree")
