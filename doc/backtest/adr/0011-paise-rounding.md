# 11. Cash rounded to paise per transaction

Date: 2026-12-12

## Status

Accepted (12 Dec 2026).

Amended by risk ADR 0005 (22 Dec 2026): `app/risk/` was split; the shared fill function is now `portfolio.core.fills.fill_action`
and the shadow book `app/services/shadow.py`. The rounding is unchanged.

## Context

A contract note settles every trade in rupees and paise. The old engine copied `app.risk.shadow.apply`, which rounds a fill's
price to 4 decimals and rounds cash once at the end of a call, so a session's fills accumulated unrounded cash.

## Decision

- The shared fill function `app.risk.fills.fill_action` keeps `shadow.apply`'s rounding exactly (price to 4 decimals, cash
  delta from the unrounded price).
- The engine's ledger (`portfolio/sim.py`, over the portfolio core; `backtest/engine/ledger.py` until 21 Dec 2026) rounds cash to 2 decimals after every fill when `ledger.paise` is true
  (the default). With `ledger.paise: false` (the compat profile) it rounds once per session, as the old engine did.
- Dividend credits and write-offs round cash after each credit in both modes.

## Consequences

- Default results can differ from the old engine by paise per fill; the compat profile reproduces the old figures exactly.
- The live shadow book is unchanged.
