# 15. Default caps make a try stuck in cash infeasible

Date: 13 Dec 2026

## Status

Accepted (build decision, Tasks 10 and 11).

## Context

`live_rules` can get stuck in cash after a deep drawdown. After a drop of more than 15% the ladder caps investment at 50%;
orders then split below the live minimum order; buys are refused; and the drawdown never recovers, so the cap never lifts.
Such a try has a tiny drawdown and a smooth curve, so goals like `postTax.maxDrawdown` or `postTax.ulcerIndex` would rank
it as a low-risk win, when it simply stopped trading.

(An earlier worry that the backtest engine's calendar clock was wrong was withdrawn: default-config backtest results are
fine to use. The stuck-in-cash effect is the strategy's own behaviour.)

## Decision

The adapter reports two exposure metrics for every try, from the engine's per-session NAV rows:

- `exposure.investedShare`: the mean over sessions of invested value over NAV (0 to 1).
- `exposure.longestCashSessions`: the longest run of sessions in a row with less than 5% invested.

Every study gets two default caps: `exposure.investedShare` at least 0.2, and `exposure.longestCashSessions` at most 252
(about a year). A try that breaks either is infeasible: scored worst, never the candidate, and seen as failing by the
plateau check. A study can only tighten them: its `caps` merge over the defaults bound by bound, so naming a `max` keeps
the default `min`, and a study `min` below a default `min` or a study `max` above a default `max` is refused, naming the
cap. Caps on other metrics are the study's own.

## Consequences

- A strategy that really should sit in cash for over a year can't be tuned under these caps by editing a study file;
  loosening them is a change to `DEFAULT_CAPS` in `hpo/core/objectives.py`, which shows in review.
- The caps are recorded in the store's conditions, so a store scored without them can't be resumed under them.
- `--check` prints the effective caps.
