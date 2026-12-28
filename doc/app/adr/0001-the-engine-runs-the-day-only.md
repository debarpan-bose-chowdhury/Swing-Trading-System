# 1. The Engine runs the day only

Date: 2026-12-28

## Status

Accepted (Deba, 2026-12-28: "I prefer the first option but remember the frequency of run of a strategy is decided by the strategy
itself"; daily wake).

## Context

`app/` did the day's run and, with it, jobs of other layers: the shadow and paper fills (the portfolio's), the signal file's risk
figures (the risk manager's), a second copy of the market data contract. Deba's rule: "Every layer do its job and no other layer will
do the job of other layer. The other layer can request another layer for the output."

## Decision

The Engine wakes every weekday evening and runs the day: gate, each strategy's session, the risk manager's review, the signal files, the
record's rows, the page. It decides nothing else.

- Whether a strategy trades today is the strategy's own schedule (the SDK); the Engine never skips a strategy by date.
- The shadow and paper fills are `portfolio.api.simulate` (moved from `app/live/shadow.py` and `app/shared/fills.py`).
- The signal file's risk figures are `risk.api.risk_figures` (moved from `app/live/signal.py`).
- The market data contract is the SDK's (`strategy_sdk.contract`, ADR 0005).
- An intraday wake is not built; the day's pipeline is the seam for it.

## Consequences

- The backtest uses the same fill rule (`portfolio.core.fills`) and risk figures as the live day.
- `app/report` (evaluation, tax) stays in `app/` until the Evaluator layer.
