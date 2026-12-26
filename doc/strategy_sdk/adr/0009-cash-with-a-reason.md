# 9. A day of only cash needs a reason

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: Deba chose "Allow cash with a reason".

## Context

A rebalance day that ends with no orders and nothing held can be a bug (an empty answer) or the strategy's choice (a bear market with no allowance).

## Decision

- Such a day fails `EMPTY_DECISION` unless `Targets.cash_reason` says why cash is the choice; the reason goes into the decision, the signal file and the daily page.
- An empty universe likewise needs `Universe.empty_reason`.

## Consequences

- An empty decision is never silent: either it fails or it says why.
