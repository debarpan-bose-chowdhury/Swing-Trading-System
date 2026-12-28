# 10. Size-based (square-root) slippage

Date: 2026-12-12

## Status

Accepted; available and off by default. It needs a `k` per bucket, which is not shipped.

Amended (27 Dec 2026, docs audit): the ADV window is the run's account.json `liquidity.advDays`, and the traded value is
`PitData.traded_value` (`backtest/engine/feed.py`): the store's raw close x raw volume, which for a stock with a demerger differs
from the series' Close x Volume (`backtest/data.py`).

## Context

Today's slippage is a fixed number of basis points per bucket and side (`costs.slippageBpsPerSide`: LargeCap 10, MidCap 25,
SmallCap 50), whatever the order's size. Market impact grows with the order's share of the traded value; the square-root law is
the usual first model.

## Decision

`execution.slippage.model` is `"fixed"` (default) or `"sqrt"`. With `"sqrt"` the slippage of an order is
`fixed bps + k[bucket] * sqrt(order value / ADV value)`, with `k` in basis points per bucket in `execution.slippage.k`. ADV is
the mean traded value (raw Close x Volume) over the risk config's `liquidity.advDays` sessions strictly before the fill session,
so the fill does not read its own bar. The bps are computed once, at the order's value after the volume cap and before any
cash shrink.

## Consequences

- Validation refuses `"sqrt"` unless `k` names every bucket (each greater than 0).
- No calibrated `k` exists; choosing it is a modelling decision for each strategy study, and the report names the `k` used.
- Computing the bps before the cash shrink is slightly conservative: a buy that shrinks pays the bps of the larger order. The
  shrink still keeps price x quantity + charges within cash, so cash never goes negative.
- A name with no ADV (no earlier rows) gets the fixed bps only.
