# 7. An append-only event log, state built from it

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026). Decided: Deba ("Event log").

## Context

Tables updated in place are a little quicker per step, but a bug corrupts state and a rerun can't repair it. The old ledger
already replayed its book from `fills.csv`; NautilusTrader and Beancount build positions from events too.

## Decision

Every change is one event, appended once with a unique key and never changed; lots, cash, P&L and NAV are a fold over the
log, loaded from the newest snapshot plus the events after it. Corrections and reruns are new events (`Correct`, `Reverse`),
never edits. A hash chain over the log and a replay against every snapshot (`python -m portfolio verify`) prove the state and
the log agree; triggers refuse UPDATE and DELETE.

## Consequences

- Any day can be rebuilt and checked; a rerun adds nothing twice.
- A row edited by hand is caught, and every write is refused until the record verifies.
- Writing reads the portfolio's keys (O(events)); fine at a few thousand events a year.
