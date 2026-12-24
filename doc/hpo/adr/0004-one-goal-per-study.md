# 4. One goal per study, picked from a registry

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026).

## Context

Different questions need different goals: beating the Nifty in most windows, growth after tax, or a smoother curve.
Tuning several goals at once (a Pareto front) gives a set of answers instead of one, and makes the overfitting checks
harder to state.

## Decision

A study names one goal from a fixed registry in `hpo/core/objectives.py`. Each goal has a fixed direction and an absolute
plateau tolerance:

| Goal | Direction | Plateau tolerance |
|---|---|---|
| `windows.medianExcess` (default) | higher is better | 0.01 |
| `windows.share` | higher is better | 0.1 |
| `postTax.cagr` | higher is better | 0.01 |
| `postTax.sharpe` | higher is better | 0.1 |
| `postTax.sortino` | higher is better | 0.1 |
| `postTax.calmar` | higher is better | 0.1 |
| `postTax.maxDrawdown` | higher is better (a negative fraction) | 0.02 |
| `postTax.ulcerIndex` | lower is better | 0.02 |

A study may add caps on any goal metric or on the two exposure metrics. A try that breaks a cap, or lacks the goal
metric, is infeasible and scores worst.

## Consequences

- No Pareto front; one best try per study.
- The plateau tolerance is absolute, because a relative tolerance means nothing near zero.
- A new goal is a new registry entry; the run loop doesn't change.
