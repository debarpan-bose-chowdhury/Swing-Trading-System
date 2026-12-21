# 8. One public API; the Ledger stage runs the sync

Date: 2026-12-21

## Status

Accepted (builder's call, open to Deba's correction).

## Context

The design made `portfolio/` independent of any strategy. Callers that reach into its store or services would tie them to
its internals, and the 16:30 Ledger task with its digest email was already set up on Beast.

## Decision

`app/`, `backtest/` and `hpo/` use `portfolio.api`, its adapters, `portfolio.sim` and the pure core only (a conventions test
checks it). `python -m app.analyst.ledger` stays as a thin analyst stage that calls `portfolio.api.run_sync`, so the scheduled
task, its retries, `analyst_status.json` and the digest email stay as they were; `python -m portfolio sync` does the same
from cmd.

## Consequences

- The store, schema and services can change without touching a caller.
- One sync, two ways to start it; both take the writer lock, so they never run at once.
