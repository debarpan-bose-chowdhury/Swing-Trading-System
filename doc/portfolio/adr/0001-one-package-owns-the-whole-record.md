# 1. One package owns the whole record

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026). Decided: Deba ("Whole record").

Amended (27 Dec 2026, docs audit): the drawdown ladder is now the risk manager's (`risk/core/drawdown.py`), not the
strategy's. A strategy no longer gets a `PortfolioView`: the Strategy SDK hands it a session context with the strategy part's
holdings, cash and NAV (`strategy_sdk/core/context.py`), built from the book by the daily run and the backtest.

## Context

The account's record was kept three times with the same rules written three ways: the analyst's ledger (`fills.csv`,
`book.csv`, the trading journal), the risk run's cash and the shadow's own files, and the backtest's in-memory ledger plus a
separate FIFO matcher for tax. Strategies saw a bare table, untracked holdings had no value or P&L, and a top-up took the
first buy's date, so the 12-month tax test could be wrong.

## Decision

`portfolio/` books every fill, lot, cash movement, corporate action, P&L, NAV row and open order, for the live account, the
shadow and the backtest. Strategy rules (stops, cooldown, ladder, deferrals) stay with the strategy. The old copies are
deleted; a conventions test refuses code outside `portfolio/` that names their files.

## Consequences

- One set of rules: a fix lands once, and the backtest's golden numbers prove the live rules are the backtest's.
- Strategies get a read-only `PortfolioView` with holdings, lots, cash, NAV and open orders.
- The live app reaches the record through `portfolio.api` and the one module `app.adapters.record`.
