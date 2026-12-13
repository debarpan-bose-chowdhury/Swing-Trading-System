"""The engine's execution models and the per-order fill. Pure: no I/O. Every model defaults to off (None), and then execute is
app.risk.shadow.fill_action exactly: the open plus the bucket's fixed slippage, a sell capped at held, a buy shrunk until it and its
charges fit in cash.

- Slippage: FixedSlippage is today's per-bucket bps; SqrtSlippage adds k * sqrt(order value / ADV value) (design section 8).
- VolumeCap: a fill uses at most a bucket's share of the session's volume; the rest is returned as the remaining qty, which the
  broker carries to the next session.
- CircuitLock: a session whose bar is flat (Open = High = Low = Close) at least the band (less one 0.05 tick) away from the
  previous close is locked; a buy does not fill at an upper lock nor a sell at a lower one, and the whole order waits like a spill.
- The remaining qty is only what a lock or the cap held back; a missing open returns 0 remaining (the broker retries it).
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from app.analyst import costs
from app.risk.shadow import fill_action

TICK = 0.05  # NSE's price tick for equities, in rupees


def _num(x) -> float:
    """x as a float; None, pd.NA or anything else that is not a number is NaN (never an exception)."""
    try:
        return float(x)
    except (TypeError, ValueError):
        return math.nan


def _positive(x) -> bool:
    x = _num(x)
    return math.isfinite(x) and x > 0


class Slippage(Protocol):
    needs_adv: bool  # whether bps reads adv_value; the broker passes NaN only when this is False (a model without it gets ADV)

    def bps(self, bucket: str, order_value: float, adv_value: float) -> float:
        """The slippage fraction for one order (10 bps = 0.001), what fill_action multiplies the open by."""
        ...


class FixedSlippage:
    """Today's fixed per-bucket slippage (costs.slippageBpsPerSide), whatever the order's size."""

    needs_adv = False  # so the broker skips ADV and a compat run reads only open()

    def __init__(self, costs_cfg: dict):
        self.c = costs_cfg

    def bps(self, bucket: str, order_value: float, adv_value: float) -> float:
        return costs.slippage(self.c, bucket, 1.0)


class SqrtSlippage:
    """Fixed bps plus a square-root impact term: (fixed + k[bucket] * sqrt(order value / ADV value)) / 10000.

    k is in basis points per bucket, as slippageBpsPerSide is; a bucket without k, or no ADV (0, negative or missing), gets the fixed
    bps only. ADV is the value traded per session over liquidity.advDays, computed by the caller.
    """

    needs_adv = True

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
    is off. A session with no known volume (None, NaN or pd.NA) is treated as volume 0: nothing fills."""

    def __init__(self, pct: dict[str, float] | None):
        self.pct = pct

    def max_qty(self, bucket: str, session_volume: float) -> int | None:
        if self.pct is None or self.pct.get(bucket) is None:
            return None
        v = _num(session_volume)
        v = v if math.isfinite(v) else 0.0
        return max(0, math.floor(self.pct[bucket] * v))


class CircuitLock:
    """Locks inferred from prices, since NSE band history is not available.

    A band is in percent (20 = 20%), as the surveillance file's bandPct stores it: the name's own band from bands(ticker) when known
    (not None or NaN), else band_pct[bucket]. No band, or a band that is not positive, means no lock for that name. A session is
    locked for a BUY when the bar is flat (Open = High = Low = Close) and up by at least the band from prev_close, for a SELL when it
    is flat and down by at least the band, both within one tick (see locked).
    """

    def __init__(self, band_pct: dict[str, float], bands: Callable[[str], float | None]):
        self.band_pct, self.bands = band_pct, bands

    def locked(self, side: str, bar: Mapping, prev_close: float | None, ticker: str, bucket: str) -> bool:
        band = _num(self.bands(ticker))
        if math.isnan(band):
            band = _num(self.band_pct.get(bucket))
        o, h, low, c = (_num(bar[k]) for k in ("Open", "High", "Low", "Close"))  # None or pd.NA as NaN: never flat, never an error
        if not (_positive(band) and _positive(prev_close) and _positive(c) and _positive(o)) or not (o == h == low == c):
            return False
        move = c / prev_close - 1
        # One tick of tolerance: the limit price prev_close * (1 +/- band) is rounded to the 0.05 tick, nearest or inward, so a
        # genuine lock usually moves slightly less than the band (101.37 at 20% has its limit at 121.644, which trades at 121.60,
        # a 19.96% move). A rounded limit is at most one tick inside the exact one, so the threshold drops by TICK / prev_close.
        # 1e-9 absorbs float error. A flat bar that ends more than a tick short of the band is not a lock.
        return abs(move) >= band / 100 - TICK / prev_close - 1e-9 and (move > 0 if side == "BUY" else move < 0)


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

    The remaining qty is only what a circuit lock or the volume cap held back this session, for the broker to carry to the next
    one; it is 0 for everything else, in every mode:
    - no usable open (SHADOW_NO_OPEN:<ticker>): (None, 0, warning). Retrying a missing open is the broker's job (its carry-over
      rules, as today), so it must not also be carried here.
    - a buy that cash cannot cover shrinks with SHADOW_SHORTFALL:<ticker>; the shortfall is not a remainder.
    - a sell is first cut to what is held; the excess over held is never a remainder.

    In order: a circuit lock against the order's side fills nothing, remaining = the whole order (for a sell, min(qty, held)),
    warning CIRCUIT_LOCK:<ticker>; with no usable open, (None, 0, SHADOW_NO_OPEN:<ticker>); the volume cap cuts the qty to
    max_qty and remaining = the order's qty (for a sell, min(qty, held)) less the capped qty; then fill_action fills the capped qty.

    Size-based slippage is computed once, at the capped qty's value at the open (before any cash shrink), and the buy then shrinks
    at that price. Its bps rise with size, so shrinking only lowers the true cost: the price used is never below the shrunk order's
    own, and fill_action's shrink keeps qty * price + charges <= cash, so cash never goes negative.
    """
    t, bucket, side, requested = order["ticker"], order["bucket"], order["side"], int(order["qty"])
    wanted = max(0, min(requested, held)) if side == "SELL" else requested  # a sell never carries more than is held
    if models.circuit is not None and models.circuit.locked(side, bar, prev_close, t, bucket):
        return None, wanted, f"CIRCUIT_LOCK:{t}"
    op = bar["Open"]
    if not _positive(op):
        return None, 0, f"SHADOW_NO_OPEN:{t}"
    qty = wanted
    if models.volume_cap is not None:
        cap = models.volume_cap.max_qty(bucket, bar["Volume"])
        if cap is not None:
            qty = min(qty, cap)
    bps = models.slippage.bps(bucket, op * qty, adv_value) if models.slippage is not None else None
    fill, warning = fill_action(models.costs, order if qty == requested else {**order, "qty": qty}, op, cash, held, bps=bps)
    return fill, wanted - qty, warning
