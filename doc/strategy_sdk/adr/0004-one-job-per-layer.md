# 4. Every layer does its own job

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: Deba's rule ("Every layer do its job and no other layer will do the job of other layer. The other layer can request another layer for the output.") and "Strategy will not compute the NAV".

## Context

The old strategy computed NAV rows, kept its own cost model and read the risk settings, so the same figure had several makers.

## Decision

- Market data gives prices, the calendar and the store-built universes; the portfolio gives holdings, cash, NAV and the charge estimate; the risk manager gives the room before the session and reviews every order after it; the SDK runs the strategy; app/report renders, app/live sends the email; pass or fail is not the SDK's (ADR 0007).
- The SDK and every strategy reach the others only through what the caller hands in (ports and plain values); `strategy_sdk/` imports none of them.
- One cost model: `portfolio.core.charges` with its rates in `app/config/costs.json`.

## Consequences

- A figure has one maker, so the live run, the shadow and the backtest agree on it.
- The boundary tests (`tests/app/test_conventions.py`, `tests/risk/test_boundary.py`) hold the rule.
