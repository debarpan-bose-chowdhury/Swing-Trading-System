# 2. Raw prices stored, adjustments computed on read

Date: 2026-12-14

## Status

Accepted (Deba, 14 Dec 2026). Decided: Deba ("Compute them in the module").

## Context

The old price store held Yahoo's split-adjusted close as `Close` and Yahoo's dividend-adjusted close as `AdjClose`. The
traded price was lost, so the history could not be reused as raw data, and every Yahoo restatement rewrote it. NSE's day
files, SmartAPI and Yahoo's raw close all give traded prices; only some sources give actions.

## Decision

The `bars` table keeps raw prices only. Splits, bonuses and dividends live in the `actions` table with their ex-date and the
day the store first saw them. The read API computes adjusted prices on read, the same way for every source:

- a split or bonus scales earlier prices by its ratio;
- a dividend scales earlier prices by `1 - dividend / previous close`;
- `adjust` is `"raw"`, `"splits"` (the default) or `"total"`; traded value always stays raw.

`frame_compat` gives the old columns (`Close` split-adjusted, `AdjClose` adjusted for splits and dividends), so the app and
the backtest keep their shape.

## Consequences

- Money amounts (order sizes, the minimum order) can use raw prices.
- A late action changes the adjusted history without a rewrite. With `first_seen`, a point-in-time read does not see it
  before the store learnt it.
- Fills on real data differ a little from the old Yahoo files, because the adjustment now comes from NSE's prices and the
  module's own actions.
- Factor schedules are cached per instrument, factor day and mode, and the cache is dropped after any committed write.
