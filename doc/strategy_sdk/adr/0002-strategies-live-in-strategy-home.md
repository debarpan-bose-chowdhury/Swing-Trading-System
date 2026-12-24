# 2. Strategies live in a private STRATEGY_HOME

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: Deba chose a private folder ("Only a private folder").

## Context

The repository is public. Strategies kept in it are published with it, and a strategy's edge is its code and settings.

## Decision

- Every strategy is a folder in `STRATEGY_HOME`, outside the repository and outside OneDrive (a sync client can lock or roll back a file mid-run); the SDK refuses any other home, naming why.
- The folder's name is the strategy's name; files the strategy reads (a universe list) sit in its folder, so the code lock covers them.
- `STRATEGY_HOME/_state` holds each portfolio's saved memory (ADR 0008).
- The one exception is the sample, `examples/momentum_rotation` (ADR 0005).

## Consequences

- Only the SDK and the sample are public.
- Beast needs `STRATEGY_HOME` set and the live strategy copied there before the first daily run on the SDK (examples.md).
- Tests copy the sample into a temporary home (`tests/strategy_home.py`).
