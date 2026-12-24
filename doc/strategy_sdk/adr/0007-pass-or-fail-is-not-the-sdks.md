# 7. Whether a strategy passes is not the SDK's call

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: "Weather a strategy passes or not should be decided by EVALUATOR layer"; the Evaluator is "Its own task later".

## Context

The SDK runs strategies; judging them is a different job with its own data (the holdout, rolling windows, the HPO gate).

## Decision

- The SDK never judges a strategy.
- Until the Evaluator layer is built, the pass test stays where it was: the backtest's evaluation (`backtest.engine.evaluation`) and the HPO gate (`hpo.core.gate`).

## Consequences

- The Evaluator task will move the pass test out of the backtest and HPO and read their results; the SDK does not change for it.
