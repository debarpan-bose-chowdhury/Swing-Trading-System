# 12. Only the backtest command line opens the holdout

Date: 13 Dec 2026

## Status

Accepted (in the design Deba approved on 13 Dec 2026).

## Context

The old HPO code had its own holdout lock beside the engine's and a `score_holdout` function. Two locks can disagree, and
an optimiser that can open the holdout can be tempted to open it often.

## Decision

The HPO engine never opens or pins the holdout. `backtest/holdout.json` is the one lock. The guard only reads it
(`peek_start`, `openings`). On a pass the engine prints the backtest command that opens the holdout, and Deba runs it.

## Consequences

- The evaluator doesn't call `backtest.run.prepare`, because prepare pins an unpinned holdout (ADR 0018). `prepare` is now
  `validate` (no writes) plus `pin`; the evaluator never calls `pin`.
- The holdout's start comes from the base config only; an overlay can't move it (ADR 0014).
- The first backtest run (any `backtest.run` that isn't refused, not only an opening) pins the holdout start. Until then
  its start moves as the data grows, so a study's span can move after a data update (ADR 0016).
- The synthetic-world tests check that the real `backtest/holdout.json` is unchanged after every test.
