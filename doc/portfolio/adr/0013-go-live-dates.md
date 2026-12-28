# 13. The record keeps the date each strategy went live

Date: 2026-12-22

## Status

Accepted (Deba, 22 Dec 2026, from the PR 37 review: "Implement 1 to 5", point 5, and "Build it this way"; the step below that
differs from the first wording he confirmed as "Live run records it").

Amended (27 Dec 2026, docs audit): a paper portfolio is named `paper-<label>`, the label being `<strategy>.<settings file>`
(such as `paper-momentum_rotation.vol_adjusted_monthly`, `app/services/run.py`). The live run now calls `go_live` for the live
portfolio and for each paper portfolio, so a go-live is recorded.

## Context

One strategy runs the live portfolio at a time, and Deba changes it by hand. Without a record of when each strategy started,
the NAV history, the journal and the weekly statistics mix the results of different strategies with nothing to tell them
apart. Deba said in the risk manager thread that account.json, which he edits by hand, decides which strategy runs; the risk
manager rebuild (its own branch) reads account.json and uses a change only after `python -m risk accept`.

## Decision

- A `GoLive` event (`strategy`, `version`) in a portfolio's log records the strategy that runs its strategy part from that
  day on. `Portfolio.go_live(strategy, version, day, run)` appends one only when the strategy or its version differs from the
  one recorded; `live_strategy()` reads the current one (the book's `strategies` holds them all); `python -m portfolio status` shows the live strategy and
  since when.
- Each paper strategy's portfolio (`paper-<strategy>`) keeps its own go-live dates the same way.
- **The step that differs:** the approved wording was that the sync reads the live strategy from account.json. The risk
  manager's accept rule means a change counts only once accepted, and that is known only to the risk manager's store. If the
  portfolio sync read account.json itself, an edit not yet accepted would be recorded as a go-live. So the live run, which
  reads the accepted account.json through `risk.api`, calls `go_live` with the day it runs on, and the portfolio never reads
  account.json. The portfolio cannot import the risk manager either way (the risk manager imports `portfolio.api`).

## Consequences

- There is still one place that names the live strategy (account.json), and one record of when it changed (the portfolio log).
- Until the risk manager's live run is merged and calls `go_live`, nothing records a go-live; `status` says none recorded yet.
- Results before the first `GoLive` event belong to no named strategy.
