# 12. The point-in-time universe is the verdict case

Date: 2026-12-12

## Status

Accepted (12 Dec 2026).

## Context

A backtest on today's index members only picks names that survived and grew into the index: a survivorship bias that flatters
every momentum strategy. The point-in-time universe (built from NSE bhavcopies by `backtest.bhav` and `backtest.universe`)
ranks names by traded value on each rebalance date, dead names included. Names that stop trading still leave a question: what
was a holding worth when its data stopped (delisting, merger, suspension)?

## Decision

- `universe.mode: "pit"` is the default and the case the verdict is meant for. It is refused until
  `universe.adjustValidated` is true.
- Today's names stay available as `backtest/config/compare/today.json`, labelled "today's names: biased upward".
- The share written off when a held name's series ends is `ledger.writeOffShare` (default 0.0: the exit is at the last close).
  `--compare` runs the standard set by default: `pit_0`, `pit_50`, `pit_100` (write-off 0, 0.5, 1.0) and `today`.
- "The full-history default case" means point-in-time with 0% write-off.

## Consequences

- The universe build needs NSE bhavcopy downloads on a machine that can reach NSE.
- Residual bias is labelled on every point-in-time report: holes in the top 150, no dividends on bhavcopy-derived names, and
  mergers exit at the last price.
- A 0% write-off is the optimistic end; the 50% and 100% cases show how much the verdict depends on it.

## Note (2026-12-15): the universe comes from the market data store

The point-in-time membership is now the market data store's (`backtest/data.py`), ranked from its stored prices. No build step is
needed and `universe.adjustValidated` was removed. The residual-bias label now reads "dividends only where the store has them".
