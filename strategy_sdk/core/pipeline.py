"""One session of one strategy (design 6.6): the sections in order, the checks around them, and the targets turned into orders.

    schedule -> (rebalance days) universe -> score -> rank -> exits -> (rebalance days) weights -> orders

A day the schedule does not run returns the plan alone. A day that runs but does not rebalance runs only the exits (stops and sells),
so holdings are watched every day while buys wait for the rebalance. Every section's answer is checked (checks.py) and noted in the
trail (trace.py); the seconds each step took go back with the decision. On a failed check the strategy's memory (ctx.state) is put
back as it was before the session, and StrategyCheckFailed carries the checks and the trail so far.

Targets become orders here: a weight is whole shares of the portfolio's value at the day's close (rounded down), shares are taken as
given; the change from the shares held (after the exits) is the order, unless the no-trade band drops it. A holding no target names
is left as it is: only the exits sell. An order's priority orders it within its side; sells go before buys."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any, TypeVar

import pandas as pd

from strategy_sdk.core.checks import Checks
from strategy_sdk.core.context import SessionContext
from strategy_sdk.core.errors import LookaheadRefused, StrategyCheckFailed
from strategy_sdk.core.strategy import Strategy
from strategy_sdk.core.trace import Trail
from strategy_sdk.core.types import Decision, ExitPlan, NoTradeBand, Order, Ranked, RunPlan, Targets, Universe

T = TypeVar("T")
WEIGHT_TOLERANCE = 1e-9  # weights may add up to 1 + this (binary fractions)
DEFAULT_TARGET_REASON = "TARGET"


def run_session(strategy: Strategy, ctx: SessionContext, data_status: str | None = None) -> Decision:
    """Run one session. data_status: None when the market data layer says the day is complete, else its reason (the day then
    fails DATA_NOT_READY). Returns the Decision; raises StrategyCheckFailed with the checks and trail so far."""
    checks, trail, durations = Checks(), Trail(), {}
    saved = ctx.state.snapshot()
    try:
        return _run(strategy, ctx, data_status, checks, trail, durations)
    except StrategyCheckFailed as e:
        ctx.state.clear()
        ctx.state.update(saved)
        e.checks = tuple(checks.ran)
        e.trail = trail.rows()
        e.durations = dict(durations)
        raise


def _run(strategy: Strategy, ctx: SessionContext, data_status: str | None, checks: Checks, trail: Trail, durations: dict) -> Decision:
    checks.require(data_status is None, "DATA_NOT_READY", str(data_status), f"market data complete for {ctx.day}")
    if strategy.warmup_days:
        have = len(ctx.sessions(strategy.warmup_days))
        checks.require(have >= strategy.warmup_days, "SHORT_HISTORY", f"{have} sessions up to {ctx.day}, warm-up needs "
                       f"{strategy.warmup_days}", f"{strategy.warmup_days} sessions of warm-up")
    section = _Sections(strategy, ctx, checks, durations)
    plan = section("schedule", RunPlan)
    ctx._record("plan", plan)
    if not plan.runs:
        return Decision(plan, checks=tuple(checks.ran), durations=durations, warnings=tuple(ctx.warnings))
    held = {h.ticker: int(h.qty) for h in ctx.holdings}
    for t, q in held.items():
        trail.note(t, held_qty=q)

    ranked: Ranked | None = None
    universe: Universe | None = None
    if plan.rebalance:
        universe = section("universe", Universe)
        _note_universe(trail, universe)
        checks.require(bool(universe.members), "EMPTY_UNIVERSE", f"no stock eligible on {ctx.day}", f"{len(universe.members)} eligible")
        scores = section("score", pd.Series, universe)
        _check_scores(checks, trail, scores, universe)
        ranked = section("rank", Ranked, scores, universe)
        _note_ranked(checks, trail, ranked, scores)

    exits = section("exits", ExitPlan)
    ctx._record("exits", exits)
    _check_exits(checks, trail, exits, held)
    targets = section("weights", Targets, ranked, exits) if plan.rebalance else None

    start = time.perf_counter()
    prices = _prices(ctx, checks, trail, held, targets, exits)
    orders = _orders(ctx, checks, trail, held, exits, targets, prices)
    after = dict(held)
    for o in orders:
        after[o.ticker] = after.get(o.ticker, 0) + (o.qty if o.side == "BUY" else -o.qty)
    after = {t: q for t, q in after.items() if q > 0}
    if plan.rebalance and universe and universe.members:
        checks.require(bool(orders or after), "EMPTY_DECISION", "no orders and nothing held after a rebalance with stocks eligible",
                       f"{len(orders)} orders, {len(after)} held after")
    stops = {t: s for t, s in exits.stops.items() if t in after}
    for t in sorted(set(after) - set(stops) - {o.ticker for o in orders if o.side == "BUY"}):
        ctx.warn(f"NO_STOP: {t} is held with no stop")
    durations["orders"] = round(time.perf_counter() - start, 6)
    return Decision(plan, tuple(orders), stops, trail.rows(), tuple(checks.ran), durations, tuple(ctx.warnings))


class _Sections:
    """Calls a section, times it, and turns what goes wrong in it into a check: LOOKAHEAD for data past the day, SECTION_ERROR for
    anything else it raises or a result of the wrong type."""

    def __init__(self, strategy: Strategy, ctx: SessionContext, checks: Checks, durations: dict) -> None:
        self.strategy, self.ctx, self.checks, self.durations = strategy, ctx, checks, durations

    def __call__(self, name: str, kind: type[T], *args: Any) -> T:
        fn: Callable[..., object] = getattr(self.strategy, name)
        start = time.perf_counter()
        try:
            got = fn(self.ctx, *args)
        except StrategyCheckFailed:
            raise
        except LookaheadRefused as e:
            self.checks.fail("LOOKAHEAD", f"{name}: {e}")
        except Exception as e:  # noqa: BLE001 - any failure inside a strategy's own code is that strategy's failed day
            self.checks.fail("SECTION_ERROR", f"{name}: {type(e).__name__}: {e}")
        finally:
            self.durations[name] = round(time.perf_counter() - start, 6)
        if not isinstance(got, kind):
            self.checks.fail("SECTION_ERROR", f"{name} returned {type(got).__name__}, not {kind.__name__}")
        return got


def _note_universe(trail: Trail, universe: Universe) -> None:
    for t, g in universe.members.items():
        trail.note(t, group=g, universe="in")
    for t, why in universe.left_out.items():
        trail.note(t, universe=why)


def _check_scores(checks: Checks, trail: Trail, scores: pd.Series, universe: Universe) -> None:
    if scores.index.has_duplicates:
        checks.fail("BAD_SCORE", "a ticker is scored twice: " + ", ".join(sorted(set(scores.index[scores.index.duplicated()].map(str)))[:10]))
    values = pd.to_numeric(scores, errors="coerce")
    bad = sorted(str(t) for t, v in values.items() if not (isinstance(v, (int, float)) and math.isfinite(v)))
    if bad:
        checks.fail("BAD_SCORE", f"not a finite number: {', '.join(bad[:10])}" + (f" and {len(bad) - 10} more" if len(bad) > 10 else ""))
    outside = sorted(set(map(str, scores.index)) - set(universe.members))
    if outside:
        checks.fail("BAD_SCORE", f"scored stocks not in the universe: {', '.join(outside[:10])}")
    checks.passed("BAD_SCORE", f"{len(scores)} finite scores")
    checks.require(len(scores) > 0, "EMPTY_SCORE", f"none of {len(universe.members)} eligible stocks has a score", f"{len(scores)} scored")
    for t, v in values.items():
        trail.note(str(t), score=float(v))


def _note_ranked(checks: Checks, trail: Trail, ranked: Ranked, scores: pd.Series) -> None:
    unknown = sorted({r.ticker for r in ranked.rows} - set(map(str, scores.index)))
    if unknown:
        checks.fail("SECTION_ERROR", f"rank names stocks that were not scored: {', '.join(unknown[:10])}")
    for r in ranked.rows:
        trail.note(r.ticker, rank=r.rank, status=r.status, rank_reason=r.reason)


def _check_exits(checks: Checks, trail: Trail, exits: ExitPlan, held: dict[str, int]) -> None:
    for t, x in sorted(exits.sells.items()):
        if t not in held:
            checks.fail("BAD_EXIT", f"{t}: an exit ({x.reason}) for a stock not held")
        if x.qty is not None and x.qty > held[t]:
            checks.fail("BAD_EXIT", f"{t}: an exit ({x.reason}) of {x.qty} shares, {held[t]} held")
        trail.note(t, exit=x.reason, exit_qty=held[t] if x.qty is None else x.qty)
    for t, s in sorted(exits.stops.items()):
        if not (isinstance(s, (int, float)) and math.isfinite(s) and s > 0):
            checks.fail("BAD_EXIT", f"{t}: stop {s!r} is not a price above 0")
        if t in held:
            trail.note(t, stop=s)
    checks.passed("BAD_EXIT", f"{len(exits.sells)} exits, {len(exits.stops)} stops")


def _prices(ctx: SessionContext, checks: Checks, trail: Trail, held: dict[str, int], targets: Targets | None, exits: ExitPlan) -> dict[str, float]:
    """The day's close for every held stock and every target; MISSING_PRICE for one without it."""
    wanted = sorted(set(held) | {t.ticker for t in (targets.items if targets else ())})
    if not wanted:
        return {}
    frame = ctx.prices("close", wanted, days=1)
    row = frame.iloc[-1] if len(frame) and _iso(frame.index[-1]) == ctx.day else pd.Series(dtype=float)
    out: dict[str, float] = {}
    missing = []
    for t in wanted:
        v = row.get(t, math.nan)
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = math.nan
        if math.isfinite(v) and v > 0:
            out[t] = v
            trail.note(t, price=v)
        else:
            missing.append(t)
    checks.require(not missing, "MISSING_PRICE", f"no close on {ctx.day} for {', '.join(missing[:10])}", f"{len(out)} closes")
    return out


def _orders(ctx: SessionContext, checks: Checks, trail: Trail, held: dict[str, int], exits: ExitPlan, targets: Targets | None,
            prices: dict[str, float]) -> list[Order]:
    sells: list[Order] = []
    buys: list[Order] = []
    base = dict(held)
    for t, x in exits.sells.items():
        qty = held[t] if x.qty is None else x.qty
        base[t] = held[t] - qty
        sells.append(Order(t, x.group or trail.group(t) or "held", "SELL", qty, x.reason, x.priority))
        trail.note(t, order_side="SELL", order_qty=qty, order_reason=x.reason)
    if targets:
        _check_weights(checks, targets)
        if any(t.weight is not None for t in targets.items):
            checks.require(ctx.nav > 0, "NO_NAV", f"portfolio value {ctx.nav} is not above 0", f"portfolio value {ctx.nav:.2f}")
        band = targets.band or NoTradeBand()
        for tg in targets.items:
            p = prices[tg.ticker]
            want = tg.shares if tg.shares is not None else math.floor(tg.weight * ctx.nav / p + WEIGHT_TOLERANCE)
            now = base.get(tg.ticker, 0)
            trail.note(tg.ticker, group=tg.group, target_weight=tg.weight, target_shares=want, target_reason=tg.reason)
            if tg.ticker in exits.sells and want != now:
                checks.fail("BAD_TARGET", f"{tg.ticker}: a target of {want} shares and an exit ({exits.sells[tg.ticker].reason}) leaving {now}")
            delta = want - now
            if delta == 0:
                continue
            skipped = _banded(band, abs(delta) * p, now * p, ctx.nav)
            if skipped:
                trail.note(tg.ticker, skipped=skipped)
                continue
            reason = tg.reason or DEFAULT_TARGET_REASON
            if delta > 0:
                stop = tg.stop if tg.stop is not None else exits.stops.get(tg.ticker)
                if stop is None or not (isinstance(stop, (int, float)) and math.isfinite(stop) and 0 < stop < p):
                    checks.fail("MISSING_STOP", f"{tg.ticker}: a buy at {p:.2f} with stop {stop!r} (needs a price above 0, below the close)")
                buys.append(Order(tg.ticker, tg.group, "BUY", delta, reason, tg.priority, float(stop)))
                trail.note(tg.ticker, order_side="BUY", order_qty=delta, order_reason=reason, stop=stop)
            else:
                sells.append(Order(tg.ticker, tg.group, "SELL", -delta, reason, tg.priority))
                trail.note(tg.ticker, order_side="SELL", order_qty=-delta, order_reason=reason)
    checks.passed("MISSING_STOP", f"{len(buys)} buys, each with a stop")
    key = lambda o: (o.priority, o.ticker)  # noqa: E731
    return sorted(sells, key=key) + sorted(buys, key=key)


def _check_weights(checks: Checks, targets: Targets) -> None:
    weights = [t for t in targets.items if t.weight is not None]
    for t in weights:
        if not (isinstance(t.weight, (int, float)) and math.isfinite(t.weight) and 0 <= t.weight <= 1):
            checks.fail("BAD_TARGET", f"{t.ticker}: weight {t.weight!r} is not 0 to 1")
    total = sum(t.weight for t in weights)
    checks.require(total <= 1 + WEIGHT_TOLERANCE, "BAD_TARGET", f"weights add up to {total:.6f}, above 1",
                   f"{len(targets.items)} targets, weights {total:.4f}")


def _banded(band: NoTradeBand, change: float, current: float, nav: float) -> str:
    """Why the band drops a change of `change` rupees on a holding worth `current` ('' when it trades)."""
    if band.floor_pct and change < band.floor_pct * nav:
        return f"below the floor ({change:.0f} < {band.floor_pct:.2%} of the portfolio)"
    limit = max(band.relative * current, band.absolute_pct * nav)
    if limit and change < limit:
        return f"inside the no-trade band ({change:.0f} < {limit:.0f})"
    return ""


def _iso(v: object) -> str:
    return v if isinstance(v, str) else getattr(v, "isoformat", lambda: str(v))()[:10]
