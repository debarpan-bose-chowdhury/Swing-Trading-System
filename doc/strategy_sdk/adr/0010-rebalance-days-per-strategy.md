# 10. Each strategy decides its own run and rebalance days

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: "S9 Daily Run - Run frequency will also be decided by strategy." and "Rebalance day logic should be per strategy".

## Context

The old daily run decided the rebalance day for every strategy (the week's last session) and a Friday stage wrote the targets.

## Decision

- The `schedule` section returns the day's `RunPlan`: whether the strategy runs, whether it rebalances, and the day and time its orders execute. Blocks give weekly, monthly and weekday schedules.
- The Friday stage and its targets file are gone; a strategy runs at most once a trading day; a daily run refuses orders at the close (`CLOSE_NOT_LIVE`), since it starts after the close.

## Consequences

- Strategies with different rhythms share one daily run.
