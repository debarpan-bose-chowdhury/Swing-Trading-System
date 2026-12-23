# 12. Queued backtest orders are reviewed again each session

Date: 2026-12-22

## Status

Accepted (made during the build, Task 8a review fix, 2026-12-22; open to Deba's correction).

## Context

In a backtest an order can wait in the broker's queue for several sessions: no open price, not enough cash, a volume-cap or
circuit-lock remainder, or an execution date not reached yet. Reviewing only the day's new orders would let a queued order fill
after the account had changed: after a halt, after a forced sale of the same stock, or past a cap that tightened.

## Decision

Each session the proposal is the strategy's new orders, then every order still queued that no new order of the same ticker and
side replaces, in queue order (a queued buy carries the day's stop for its ticker, else its own). The review's result replaces the
queue: an approved or trimmed queued order stays at the reviewed quantity with its own submit date, execution date and remainder
flag; a refused one is dropped; the approved new orders and the risk manager's sells go in. Nothing unreviewed is ever filled.

## Consequences

- The backtest matches live, where Deba places each day's orders from that day's reviewed signal file only.
- `tests/backtest/engine/test_risk_in_loop.py` covers a halt after queueing (no fill), a force-sold stock's queued top-up
  (`RISK_OVERRIDE`), a remainder expiring with its parent and a new buy replacing a queued one.
- The golden runs did not move (no case had a queued order the review would change).
