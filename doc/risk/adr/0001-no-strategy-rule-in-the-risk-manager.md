# 1. No strategy rule in the risk manager

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba ("No strategy rule should be in the risk manager.").

Amended (27 Dec 2026, docs audit): `app/strategy/live_rules/` and `doc/strategy/live_rules.md` were removed when the Strategy SDK
replaced the strategy layer; the strategy rules now live in each Strategy SDK strategy, and the former live_rules is the sample
`examples/momentum_rotation` ([../../strategy_sdk/examples.md](../../strategy_sdk/examples.md)).

## Context

`app/risk/` was both the live_rules strategy and the account's guard. `LiveRules.on_session` called `app.risk.run.decide`, so the
strategy was the risk manager: ATR stops, cooldown, tax deferral, risk-per-position sizing, the no-trade band, regime caps and
the DROP logic sat in one package and one config (`app/config/risk.json`) with the drawdown ladder, heat cap, name caps, cash
buffer, minimum order, liquidity and surveillance limits. Any strategy could switch a limit off (`simple` switched off the
ladder, the heat cap and the stops), and nothing checked a strategy's orders before the backtest broker or the live signal file.

## Decision

The risk manager (`risk/`) is a guard between every strategy and the orders, as NautilusTrader's RiskEngine, LEAN's risk models
and Zipline's trading controls are. It holds account limits only. Every strategy rule moves to the strategy
(`app/strategy/live_rules/`, `doc/strategy/live_rules.md`; both since removed). Every order of every strategy, live,
shadow, paper and backtest, passes through `risk.core.manager.review`, which approves, trims or refuses it and may add its own
sells. A strategy sees its room only through the read-only `View.limits()` and cannot import `risk`
(`tests/risk/test_boundary.py`).

## Consequences

- A limit can no longer be switched off by a strategy, an overlay, `--set` or an HPO try: it is an account.json key (ADR 0002).
- A strategy may size inside its limits, but the review enforces them anyway; a strategy that ignores them only gets trimmed.
- Strategies send a stop with each buy (the heat cap needs it) and stops for their holdings (the cut ranks by them).
- The old ladder's regime condition, a strategy idea, is gone from the drawdown rule (ADR 0011).
