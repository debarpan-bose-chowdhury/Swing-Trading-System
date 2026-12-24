# 6. A failed check stops that strategy's signals for the day

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: Deba chose "Stop and email".

## Context

A strategy that runs on bad data or returns a bad answer must not trade on it, but one strategy's failure must not stop the others or the risk manager's own sells.

## Decision

- Sixteen checks run around every session (`strategy_sdk.core.checks`). The first that fails raises `StrategyCheckFailed`: that strategy places no orders that day, its memory is put back, and its signal file (status check_failed) and the email name the check.
- The risk manager still reviews that portfolio and its own sells still go out; the shadow and the paper entries carry on; the run is partial.
- A day with a failed check is done once the run finishes: a rerun needs `--force`.

## Consequences

- No wrong, empty or arbitrary output reaches the orders.
- A check that fails on the data fails again until the data changes, so the email repeats until it is fixed.
