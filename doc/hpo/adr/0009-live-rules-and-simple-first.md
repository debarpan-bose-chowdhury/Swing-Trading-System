# 9. `live_rules` and `simple` are the first tunable strategies

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026: "Live rules and simple").

## Context

The simple design was `live_rules` plus the overlay `backtest/config/simple.json`, recorded in the holdout under the name
`simple`. To tune it under its own name and limits, it needs to be a strategy with its own `tunables()`.

## Decision

Tune `live_rules` (43 settings) and a new `simple` strategy (`app/strategy/simple.py`, version 1). `Simple` reuses
`LiveRules` for the trading, declares 8 settings (`topN`, `lookback`, `momentumSkipDays`, `volAdjustDays`, `keepRank`,
`largeShare`, `smallShare`, `nameCap`) and 2 constraints (`topN` at most `keepRank`; MidCap's share, what is left, between
0.2 and 0.5), and refuses at build time a config without the design's fixed settings (monthly rebalance, momentum ranker,
no ATR stops, heat cap, ladder or regime caps, and the rest of `simple.json`).

## Consequences

- A `simple` study lists `backtest/config/simple.json` in its overlays, or the build refuses.
- `simple_keep30` and `simple_no_small` stay overlays: both are points inside `simple`'s limits.
- Live trading still uses `live_rules`; nothing live builds `Simple`.
- `topN` writes every regime's and bucket's `top_n`; SmallCap's `top_n` is 0 when its share is 0.
