# 5. The risk manager is rebuilt from scratch; the portfolio stays

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba ("yes I ment risk manager"), answering whether "Portfolio management to be rebuilt from
scratch" meant the risk manager or the portfolio.

## Context

The portfolio module (PR 37) had just become the one record of fills, lots, cash and NAV. The request to rebuild "from scratch"
could have meant either module.

## Decision

The risk manager is new code (`risk/`), not a refactor of `app/risk/`: account schema, drawdown rule, checks, forced sells, store,
adapters, command line. `app/risk/` was split and deleted: the strategy's rules to `app/strategy/live_rules/`, the live stage to
`app/live/`, the reports to `app/report/` (maths unchanged), the NAV files to the portfolio record. The portfolio module stays as
built; the risk manager reads it through `portfolio.api` only.

## Consequences

- `doc/Risk_Manager_TDD.md` was deleted; its strategy sections became `doc/strategy/live_rules.md`, and this folder describes the
  new risk manager.
- The backtest's golden runs were re-baselined once when the review joined the loop (a `moves-results:` commit).
