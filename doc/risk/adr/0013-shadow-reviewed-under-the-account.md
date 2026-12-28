# 13. The shadow portfolio is reviewed under the account

Date: 2026-12-22

## Status

Built this way (Task 9, 2026-12-22); awaiting Deba's confirmation of this reading of "shadow stays" (ADR 0003, point 6).

## Context

The shadow portfolio follows every live signal on its own simulated book, so the weekly report can show the gap between the
signals and what Deba actually did. Before the risk manager it ran under the same limits as live, because the limits were inside
the strategy. With the limits moved out (ADR 0001), a shadow that skipped the review would size uncapped and stop being a fair
picture of the signals.

## Decision

The live run reviews the shadow's orders under the same accepted account as the live portfolio, on the shadow's own facts (its
record portfolio `shadow`, its own index and drawdown cap). Paper strategies are reviewed the same way on their own portfolios.

## Consequences

- The shadow can get risk sells of its own (its drawdown differs from the live book's when Deba skips a signal).
- If Deba prefers a shadow with no limits, it is a one-place change in `app/services/run.py` and this record changes.
