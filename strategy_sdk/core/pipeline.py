"""One session of one strategy (design 6.6): the sections in order, the checks around them, and the targets turned into orders.

    schedule -> (rebalance days) universe -> score -> rank -> exits -> (rebalance days) weights -> orders

A day the schedule does not run returns the plan alone. A universe with no stock in it fails EMPTY_UNIVERSE unless the strategy
gives its reason (Universe.empty_reason): score and rank are then skipped and the exits and weights run with nothing ranked.
A day that runs but does not rebalance runs only the exits (stops and sells), so holdings are watched every day while buys wait
for the rebalance. Every section's answer is checked (checks.py) and noted in the
trail (trace.py); the seconds each step took go back with the decision. On any failure the strategy's memory (ctx.state) is put back
as it was before the session, and StrategyCheckFailed carries the checks, the trail and the warnings so far.

Targets become orders here. Shares are taken as given. A weight is a rupee target (weight x the portfolio's value) at the day's close:
the gap from the shares held after the exits is bought in whole shares rounded down, or sold in whole shares rounded down, so neither
side overshoots the target. A holding no target names is left as it is: only the exits sell. Where the exits sell a stock, the exit
wins and a target that would buy it back is dropped. The no-trade band leaves small changes to held stocks alone. Sells go before
buys; within a side, orders go by priority and then in the strategy's own order (which is how it says what to fund first).
Decision.stops holds the stop of every stock held when the session runs (the exits' stops, sells included: the risk manager reviews
today's orders against today's holdings) and each new buy's stop."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any, TypeVar

import pandas as pd

from strategy_sdk.core.checks import CODES, Checks
from strategy_sdk.core.context import SessionContext
from strategy_sdk.core.errors import LookaheadRefused, StateInvalid, StrategyCheckFailed
from strategy_sdk.core.strategy import Strategy
from strategy_sdk.core.trace import Trail
from strategy_sdk.core.types import Decision, ExitPlan, NoTradeBand, Order, Ranked, RunPlan, Target, Targets, Universe

T = TypeVar("T")
TOLERANCE = 1e-9  # weights may add up to 1 + this; a rupee gap within this of a whole share counts as that share
DEFAULT_TARGET_REASON = "TARGET"
LIST_CUT = 10  # stocks named in one failure message before "and N more"


def run_session(strategy: Strategy, ctx: SessionContext, data_status: str | None = None) -> Decision:
    """Run one session. data_status: None when the market data layer says the day is complete, else its reason (the day then
    fails DATA_NOT_READY). Returns the Decision; raises StrategyCheckFailed with the checks, trail and warnings so far."""
    checks, trail, durations = Checks(), Trail(), {}
    saved = ctx.state.snapshot()
    start = time.perf_counter()
    try:
        try:
            decision = _run(strategy, ctx, data_status, checks, trail, durations, start)
            try:
                ctx.state.check()
            except StateInvalid as e:  # changed in place, so no assignment refused it; found at the save it would cost the day's signal file
                checks.fail("SECTION_ERROR", f"memory (ctx.state): {e}")
            return decision
        except StrategyCheckFailed:
            raise
        except LookaheadRefused as e:
            checks.fail("LOOKAHEAD", f"session: {e}")
        except (Exception, SystemExit) as e:  # noqa: BLE001 - a failed day, never a crash of every strategy after this one (sys.exit too)
            checks.fail("SESSION_ERROR", f"{type(e).__name__}: {e}")
    except StrategyCheckFailed as e:
        ctx.state.clear()
        ctx.state.update(saved)
        durations["total"] = round(time.perf_counter() - start, 6)
        e.checks, e.trail, e.durations, e.warnings = tuple(checks.ran), trail.rows(), dict(durations), tuple(ctx.warnings)
        e.facts = ctx.facts
        raise
    raise AssertionError("unreachable")  # pragma: no cover - every branch above returns or raises


def _run(strategy: Strategy, ctx: SessionContext, data_status: str | None, checks: Checks, trail: Trail, durations: dict,
         began: float) -> Decision:
    start = time.perf_counter()
    checks.require(data_status is None, "DATA_NOT_READY", str(data_status), f"market data complete for {ctx.day}")
    if strategy.warmup_days:
        have = len(ctx.sessions(strategy.warmup_days))
        checks.require(have >= strategy.warmup_days, "SHORT_HISTORY", f"{have} sessions up to {ctx.day}, warm-up needs "
                       f"{strategy.warmup_days}", f"{strategy.warmup_days} sessions of warm-up")
    durations["checks"] = round(time.perf_counter() - start, 6)
    section = _Sections(strategy, ctx, checks, durations)
    plan = section("schedule", RunPlan)
    ctx._record("plan", plan)
    if plan.runs and ctx.mode != "backtest":  # the daily run starts after the close: an order at today's close cannot fill
        checks.require(plan.execute_at == "open", "CLOSE_NOT_LIVE", f"orders planned at the close of {plan.execute_on} in a "
                       f"{ctx.mode} run, which starts after the close", f"orders at the open of {plan.execute_on}")
        later = plan.execute_on > ctx.day and ctx.calendar.is_trading_day(plan.execute_on)
        checks.require(later, "EXECUTE_DAY", f"orders planned for {plan.execute_on}, which is not a trading day after the run "
                       f"day {ctx.day}", f"{plan.execute_on} is a trading day after {ctx.day}")
    if not plan.runs:
        durations["total"] = round(time.perf_counter() - began, 6)
        return Decision(plan, checks=tuple(checks.ran), durations=durations, warnings=tuple(ctx.warnings), facts=ctx.facts)
    held = {h.ticker: int(h.qty) for h in ctx.holdings}
    for t, q in held.items():
        trail.note(t, held_qty=q)

    ranked: Ranked | None = None
    if plan.rebalance:
        universe = section("universe", Universe)
        ctx._record("universe", universe)
        _note_universe(trail, universe)
        if universe.members or not universe.empty_reason:
            checks.require(bool(universe.members), "EMPTY_UNIVERSE", f"no stock eligible on {ctx.day}",
                           f"{len(universe.members)} eligible")
            scores = section("score", pd.Series, universe)
            _check_scores(checks, trail, scores, universe)
            ranked = section("rank", Ranked, scores, universe)
            _note_ranked(checks, trail, ranked, scores)
        else:
            checks.passed("EMPTY_UNIVERSE", f"none eligible, by the strategy's choice: {universe.empty_reason}")
            ranked = Ranked(())
        ctx._record("ranked", ranked)

    exits = section("exits", ExitPlan)
    ctx._record("exits", exits)
    _check_exits(checks, trail, exits, held)
    targets = section("weights", Targets, ranked, exits) if plan.rebalance else None
    if targets is not None:
        _check_targets(checks, trail, targets)

    start = time.perf_counter()
    prices = _prices(ctx, checks, trail, held, targets)
    orders = _orders(ctx, checks, trail, held, exits, targets, prices)
    after = dict(held)
    for o in orders:
        after[o.ticker] = after.get(o.ticker, 0) + (o.qty if o.side == "BUY" else -o.qty)
    after = {t: q for t, q in after.items() if q > 0}
    cash_reason = ""
    if plan.rebalance:
        cash_reason = targets.cash_reason if targets is not None and not (orders or after) else ""
        checks.require(bool(orders or after or cash_reason), "EMPTY_DECISION",
                       "no orders and nothing held after a rebalance with stocks eligible, and no reason given for holding cash",
                       f"in cash: {cash_reason}" if cash_reason else f"{len(orders)} orders, {len(after)} held after")
    stops = {t: float(s) for t, s in exits.stops.items() if t in held}
    stops.update({o.ticker: o.stop for o in orders if o.side == "BUY" and o.stop is not None and o.ticker not in stops})
    for t in sorted(set(after) - set(stops)):
        ctx.warn(f"NO_STOP: {t} is held with no stop")
    durations["orders"] = round(time.perf_counter() - start, 6)
    durations["total"] = round(time.perf_counter() - began, 6)
    return Decision(plan, tuple(orders), stops, trail.rows(), tuple(checks.ran), durations, tuple(ctx.warnings), cash_reason, ctx.facts)


class _Sections:
    """Calls a section, times it, and turns what goes wrong in it into a check: LOOKAHEAD for data past the day, SECTION_ERROR for
    anything else it raises or a result of the wrong type. A check the strategy raises itself is recorded as that check."""

    def __init__(self, strategy: Strategy, ctx: SessionContext, checks: Checks, durations: dict) -> None:
        self.strategy, self.ctx, self.checks, self.durations = strategy, ctx, checks, durations

    def __call__(self, name: str, kind: type[T], *args: Any) -> T:
        fn: Callable[..., object] = getattr(self.strategy, name)
        start = time.perf_counter()
        try:
            got = fn(self.ctx, *args)
        except StrategyCheckFailed as e:
            if e.check in CODES:
                self.checks.fail(e.check, e.detail)
            self.checks.fail("SECTION_ERROR", f"{name}: {e.check}: {e.detail}")
        except LookaheadRefused as e:
            self.checks.fail("LOOKAHEAD", f"{name}: {e}")
        except (Exception, SystemExit) as e:  # noqa: BLE001 - any failure inside a strategy's own code (sys.exit too) is its failed day
            self.checks.fail("SECTION_ERROR", f"{name}: {type(e).__name__}: {e}")
        finally:
            self.durations[name] = round(time.perf_counter() - start, 6)
        if not isinstance(got, kind):
            self.checks.fail("SECTION_ERROR", f"{name} returned {type(got).__name__}, not {kind.__name__}")
        return got


def _number(v: object) -> float | None:
    """v as a float when it is a real, finite number (numpy's too, never a bool), else None."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _whole(v: object) -> bool:
    return not isinstance(v, bool) and isinstance(v, int)


def _names(items: list[str]) -> str:
    more = f" and {len(items) - LIST_CUT} more" if len(items) > LIST_CUT else ""
    return ", ".join(items[:LIST_CUT]) + more


def _note_universe(trail: Trail, universe: Universe) -> None:
    for t, g in universe.members.items():
        trail.note(t, group=g, universe="in")
    for t, why in universe.left_out.items():
        trail.note(t, universe=why)


def _check_scores(checks: Checks, trail: Trail, scores: pd.Series, universe: Universe) -> None:
    if scores.index.has_duplicates:
        checks.fail("BAD_SCORE", "scored twice: " + _names(sorted(set(scores.index[scores.index.duplicated()].map(str)))))
    values = {str(t): _number(v) for t, v in scores.items()}
    bad = sorted(t for t, v in values.items() if v is None)
    if bad:
        checks.fail("BAD_SCORE", f"not a finite number: {_names(bad)}")
    outside = sorted(set(values) - set(universe.members))
    if outside:
        checks.fail("BAD_SCORE", f"scored stocks not in the universe: {_names(outside)}")
    checks.passed("BAD_SCORE", f"{len(values)} finite scores")
    checks.require(bool(values), "EMPTY_SCORE", f"none of {len(universe.members)} eligible stocks has a score", f"{len(values)} scored")
    for t, v in values.items():
        trail.note(t, score=v)


def _note_ranked(checks: Checks, trail: Trail, ranked: Ranked, scores: pd.Series) -> None:
    unknown = sorted({r.ticker for r in ranked.rows} - set(map(str, scores.index)))
    if unknown:
        checks.fail("SECTION_ERROR", f"rank names stocks that were not scored: {_names(unknown)}")
    for r in ranked.rows:
        trail.note(r.ticker, rank=r.rank, status=r.status, rank_reason=r.reason)


def _check_exits(checks: Checks, trail: Trail, exits: ExitPlan, held: dict[str, int]) -> None:
    for t, x in exits.sells.items():
        if t not in held:
            checks.fail("BAD_EXIT", f"{t}: an exit ({x.reason}) for a stock not held")
        if x.qty is not None and x.qty > held[t]:
            checks.fail("BAD_EXIT", f"{t}: an exit ({x.reason}) of {x.qty} shares, {held[t]} held")
        if not _whole(x.priority):
            checks.fail("SECTION_ERROR", f"exits: {t} priority {x.priority!r} is not a whole number")
        if not isinstance(x.group, str):
            checks.fail("SECTION_ERROR", f"exits: {t} group {x.group!r} is not text")
        trail.note(t, exit=x.reason, exit_qty=held[t] if x.qty is None else x.qty, exit_detail=dict(x.detail) or None)
    for t, s in exits.stops.items():
        price = _number(s)
        if price is None or price <= 0:
            checks.fail("BAD_EXIT", f"{t}: stop {s!r} is not a price above 0")
        if t in held:
            trail.note(t, stop=price)
    for t, note in exits.notes.items():
        trail.note(t, note=str(note))
    checks.passed("BAD_EXIT", f"{len(exits.sells)} exits, {len(exits.stops)} stops")


def _check_targets(checks: Checks, trail: Trail, targets: Targets) -> None:
    total = 0.0
    for tg in targets.items:
        if not isinstance(tg.group, str) or not tg.group:
            checks.fail("SECTION_ERROR", f"weights: {tg.ticker} group {tg.group!r} is not text")
        if not _whole(tg.priority):
            checks.fail("SECTION_ERROR", f"weights: {tg.ticker} priority {tg.priority!r} is not a whole number")
        if tg.weight is not None:
            w = _number(tg.weight)
            if w is None or not 0 <= w <= 1:
                checks.fail("BAD_TARGET", f"{tg.ticker}: weight {tg.weight!r} is not 0 to 1")
            total += w
    checks.require(total <= 1 + TOLERANCE, "BAD_TARGET", f"weights add up to {total:.6f}, above 1",
                   f"{len(targets.items)} targets, weights {total:.4f}")
    for t, note in targets.notes.items():
        trail.note(t, note=str(note))


def _prices(ctx: SessionContext, checks: Checks, trail: Trail, held: dict[str, int], targets: Targets | None) -> dict[str, float]:
    """The day's close for every held stock and every target. A target without one fails MISSING_PRICE; a held stock without one
    only warns (Deba, Dec 23: only when an order needs it), so a suspended holding does not stop the strategy."""
    wanted = sorted(set(held) | {t.ticker for t in (targets.items if targets else ())})
    if not wanted:
        return {}
    frame = ctx.prices("close", wanted, days=1)
    row = frame.iloc[-1] if len(frame) and _iso(frame.index[-1]) == ctx.day else pd.Series(dtype=float)
    out: dict[str, float] = {}
    for t in wanted:
        v = _number(row.get(t))
        if v is not None and v > 0:
            out[t] = v
            trail.note(t, price=v)
    needed = sorted({t.ticker for t in (targets.items if targets else ())} - set(out))
    checks.require(not needed, "MISSING_PRICE", f"no close on {ctx.day} for {_names(needed)}, which a target needs", f"{len(out)} closes")
    for t in sorted(set(held) - set(out)):
        ctx.warn(f"NO_PRICE: {t} is held with no close on {ctx.day}")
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
        if any(t.weight is not None for t in targets.items):
            checks.require(ctx.nav > 0, "NO_NAV", f"portfolio value {ctx.nav} is not above 0", f"portfolio value {ctx.nav:.2f}")
        band = targets.band or NoTradeBand()
        for tg in targets.items:
            order = _target_order(ctx, checks, trail, tg, base.get(tg.ticker, 0), prices[tg.ticker], band, exits)
            if order is not None:
                (buys if order.side == "BUY" else sells).append(order)
    checks.passed("MISSING_STOP", f"{len(buys)} buys, each with a stop")
    return sorted(sells, key=_priority) + sorted(buys, key=_priority)


def _target_order(ctx: SessionContext, checks: Checks, trail: Trail, tg: Target, now: int, p: float, band: NoTradeBand,
                  exits: ExitPlan) -> Order | None:
    """The order one target asks for, None when there is none (no change, the exit wins, or the band)."""
    if tg.shares is not None:
        want = tg.shares
        if ctx.nav > 0 and want * p > ctx.nav * (1 + TOLERANCE):
            checks.fail("BAD_TARGET", f"{tg.ticker}: {want} shares at {p:.2f} are worth more than the portfolio ({ctx.nav:.2f})")
        gap, delta = (want - now) * p, want - now
        target_weight = want * p / ctx.nav if ctx.nav > 0 else 0.0
    else:
        target_weight = float(tg.weight)
        gap = target_weight * ctx.nav - now * p
        delta = math.floor(gap / p + TOLERANCE) if gap >= 0 else -math.floor(-gap / p + TOLERANCE)
        want = now + delta
    trail.note(tg.ticker, group=tg.group, target_weight=tg.weight, target_shares=want, target_reason=tg.reason,
               target_detail=dict(tg.detail) or None)
    if tg.ticker in exits.sells:
        if delta < 0:
            checks.fail("BAD_TARGET", f"{tg.ticker}: a target of {want} shares sells more than its exit "
                        f"({exits.sells[tg.ticker].reason}), which leaves {now}")
        if delta > 0:
            trail.note(tg.ticker, skipped=f"exit {exits.sells[tg.ticker].reason} sells it today")
        return None
    if delta == 0:
        return None
    skipped = _banded(band, gap, now, want, target_weight, ctx.nav)
    if skipped:
        trail.note(tg.ticker, skipped=skipped)
        return None
    reason = tg.reason or DEFAULT_TARGET_REASON
    if delta < 0:
        trail.note(tg.ticker, order_side="SELL", order_qty=-delta, order_reason=reason)
        return Order(tg.ticker, tg.group, "SELL", -delta, reason, tg.priority)
    given = tg.stop if tg.stop is not None else exits.stops.get(tg.ticker)
    stop = _number(given)
    if stop is None or not 0 < stop < p:
        checks.fail("MISSING_STOP", f"{tg.ticker}: a buy at {p:.2f} with stop {given!r} (needs a price above 0, below the close)")
    trail.note(tg.ticker, order_side="BUY", order_qty=delta, order_reason=reason, stop=stop)
    return Order(tg.ticker, tg.group, "BUY", delta, reason, tg.priority, stop)


def _banded(band: NoTradeBand, gap: float, now: int, want: int, target_weight: float, nav: float) -> str:
    """Why the band leaves a held stock alone ('' when the change trades): the change is at most max(relative x target weight,
    absolute_pct, floor_pct) of the portfolio. New stocks and full sales are never banded."""
    if now == 0 or want == 0 or nav <= 0:
        return ""
    limit = max(band.relative * target_weight, band.absolute_pct, band.floor_pct)
    if limit and abs(gap) / nav <= limit + 1e-12:  # a change of exactly the band stays inside it
        return f"inside the no-trade band ({abs(gap) / nav:.2%} of the portfolio, band {limit:.2%})"
    return ""


def _priority(o: Order) -> int:
    return o.priority  # a stable sort keeps the strategy's own order within a priority


def _iso(v: object) -> str:
    return v if isinstance(v, str) else getattr(v, "isoformat", lambda: str(v))()[:10]
