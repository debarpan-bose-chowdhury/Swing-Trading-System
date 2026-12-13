"""The engine's execution models and the per-order fill. Pure: no I/O. Every model defaults to off (None), and then execute is
app.risk.shadow.fill_action exactly: the open plus the bucket's fixed slippage, a sell capped at held, a buy shrunk until it and its
charges fit in cash.

- Slippage: FixedSlippage is today's per-bucket bps; SqrtSlippage adds k * sqrt(order value / ADV value) (design section 8).
- VolumeCap: a fill uses at most a bucket's share of the session's volume; the rest is returned as the remaining qty, which the
  broker carries to the next session.
- CircuitLock: a session whose bar is flat (Open = High = Low = Close) at least the band away from the previous close is locked;
  a buy does not fill at an upper lock nor a sell at a lower one, and the whole order waits like a spill.
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from app.analyst import costs
from app.risk.shadow import fill_action


def _positive(x: float | None) -> bool:
    return x is not None and math.isfinite(x) and x > 0


class Slippage(Protocol):
    def bps(self, bucket: str, order_value: float, adv_value: float) -> float:
        """The slippage fraction for one order (10 bps = 0.001), what fill_action multiplies the open by."""
        ...


class FixedSlippage:
    """Today's fixed per-bucket slippage (costs.slippageBpsPerSide), whatever the order's size."""

    def __init__(self, costs_cfg: dict):
        self.c = costs_cfg

    def bps(self, bucket: str, order_value: float, adv_value: float) -> float:
        return costs.slippage(self.c, bucket, 1.0)


class SqrtSlippage:
    """Fixed bps plus a square-root impact term: (fixed + k[bucket] * sqrt(order value / ADV value)) / 10000.

    k is in basis points per bucket, as slippageBpsPerSide is; a bucket without k, or no ADV (0, negative or missing), gets the fixed
    bps only. ADV is the value traded per session over liquidity.advDays, computed by the caller.
    """

    def __init__(self, costs_cfg: dict, k: dict[str, float]):
        self.c, self.k = costs_cfg, k

    def bps(self, bucket: str, order_value: float, adv_value: float) -> float:
        fixed = costs.slippage(self.c, bucket, 1.0)
        k = self.k.get(bucket, 0)
        if not k or not _positive(adv_value) or not _positive(order_value):
            return fixed
        return fixed + k / 10000 * math.sqrt(order_value / adv_value)


class VolumeCap:
    """At most pct[bucket] (a fraction, as liquidity.maxParticipationPct) of the session's volume; None, or no entry for the bucket,
    is off. A session with no known volume (NaN) is treated as volume 0: nothing fills."""

    def __init__(self, pct: dict[str, float] | None):
        self.pct = pct

    def max_qty(self, bucket: str, session_volume: float) -> int | None:
        if self.pct is None or self.pct.get(bucket) is None:
            return None
        v = session_volume if session_volume is not None and math.isfinite(session_volume) else 0.0
        return max(0, math.floor(self.pct[bucket] * v))


class CircuitLock:
    """Locks inferred from prices, since NSE band history is not available.

    A band is in percent (20 = 20%), as the surveillance file's bandPct stores it: the name's own band from bands(ticker) when known,
    else band_pct[bucket]; neither is off for that name. A session is locked for a BUY when the bar is flat and up by at least the
    band from prev_close, for a SELL when it is flat and down by at least the band.
    """

    def __init__(self, band_pct: dict[str, float], bands: Callable[[str], float | None]):
        self.band_pct, self.bands = band_pct, bands

    def locked(self, side: str, bar: Mapping, prev_close: float | None, ticker: str, bucket: str) -> bool:
        band = self.bands(ticker)
        if band is None:
            band = self.band_pct.get(bucket)
        o, c = bar["Open"], bar["Close"]
        if band is None or not _positive(prev_close) or not _positive(c) or not (o == bar["High"] == bar["Low"] == c):
            return False
        move = c / prev_close - 1
        return abs(move) >= band / 100 - 1e-9 and (move > 0 if side == "BUY" else move < 0)


@dataclass(frozen=True)
class Models:
    """The costs config (charges and fixed slippage) and the realism models; each model None is off."""

    costs: dict
    slippage: Slippage | None = None
    volume_cap: VolumeCap | None = None
    circuit: CircuitLock | None = None


def execute(order: dict, bar: Mapping, prev_close: float | None, adv_value: float, cash: float, held: int,
            models: Models) -> tuple[dict | None, int, str | None]:
    """Fill one order ({ticker, bucket, side, qty}) at this session's bar. Returns (fill_action's fill or None, remaining qty, warning).

    In order: a circuit lock against the order's side fills nothing and returns the whole qty as remaining, warning
    CIRCUIT_LOCK:<ticker>; the volume cap cuts the qty to max_qty and the rest is the remaining qty (the spill-over); then
    fill_action fills the capped qty, so a buy that cash cannot cover shrinks with a SHADOW_SHORTFALL warning, which is not
    a remainder.

    Size-based slippage is computed once, at the capped qty's value at the open (before any cash shrink), and the buy then shrinks
    at that price. Its bps rise with size, so shrinking only lowers the true cost: the price used is never below the shrunk order's
    own, and fill_action's shrink keeps qty * price + charges <= cash, so cash never goes negative.
    """
    t, bucket, side, requested = order["ticker"], order["bucket"], order["side"], int(order["qty"])
    if models.circuit is not None and models.circuit.locked(side, bar, prev_close, t, bucket):
        return None, requested, f"CIRCUIT_LOCK:{t}"
    qty = requested
    if models.volume_cap is not None:
        cap = models.volume_cap.max_qty(bucket, bar["Volume"])
        if cap is not None:
            qty = min(qty, cap)
    op = bar["Open"]
    bps = models.slippage.bps(bucket, op * qty, adv_value) if models.slippage is not None and _positive(op) else None
    fill, warning = fill_action(models.costs, order if qty == requested else {**order, "qty": qty}, op, cash, held, bps=bps)
    return fill, requested - qty, warning
