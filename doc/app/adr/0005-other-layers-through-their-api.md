# 5. Other layers through their API only; one market data contract

Date: 2026-12-28

## Status

Accepted (Deba, 2026-12-28: "One contract, two ports", "Cut all but app/report now").

## Context

The Engine imported other layers' internals (`portfolio.core`, `portfolio.adapters`, `risk.core`, `risk.errors`, `strategy_sdk.core`,
`marketdata.core`, `marketdata.errors`), and backtest and HPO imported the Engine's (`app.cli`, `app.fileio`, `app.shared`, `app.live`).
The live and the backtest market ports were kept equal by hand.

## Decision

- The Engine reaches `marketdata`, `portfolio`, `risk` and `strategy_sdk` only through their `api.py` (each now exports what the
  Engine used); `tests/app/test_boundary.py` refuses anything else, and `app/core` is standard library only.
- Backtest and HPO import nothing of the Engine but `app.report` (their own copies of the exit codes and file helpers, checked by the
  contract tests).
- The SDK owns the `MarketPort` contract (`strategy_sdk.contract.check_market_port`); the Engine's `LiveMarket` and the backtest's
  `PitMarket` each pass it in their tests.

## Consequences

A layer can change its internals without breaking the Engine; a new need of the Engine is a new name in that layer's `api.py`.
