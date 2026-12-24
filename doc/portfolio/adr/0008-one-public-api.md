# 8. One public API

Date: 2026-12-21

## Status

Accepted (builder's call, open to Deba's correction).

## Context

The design made `portfolio/` independent of any strategy. Callers that reach into its store or services would tie them to
its internals.

## Decision

`app/`, `backtest/` and `hpo/` use `portfolio.api`, its adapters, `portfolio.sim` and the pure core only (a conventions test
checks it). The sync's one entry point is `python -m portfolio sync`, which its own scheduled task runs (ADR 0010; the
analyst's Ledger stage that first wrapped it is gone).

## Consequences

- The store, schema and services can change without touching a caller.
- The sync takes the writer lock, so a hand run and the scheduled one never run at once.
