# 9. Circuit locks inferred from prices

Date: 2026-12-12

## Status

Accepted. Off by default; switched on by `execution.circuitBandPct`, a default band per bucket (updated 13 Dec 2026: the model
was first built but refused by validation for lack of a band source).

## Context

NSE stocks trade inside daily price bands (2%, 5%, 10% or 20%). On a locked day a name trades at the band limit all day: a
buyer at an upper lock or a seller at a lower lock cannot get filled. NSE's band history is not available, and the stored data
carries no band per name per date.

## Decision

`backtest/engine/execution.py` has `CircuitLock`: a session is locked when its bar is flat (Open = High = Low = Close) and the
move from the previous close is at least the name's band, less one 0.05 tick (the limit price is rounded to the tick, so a real
lock usually moves slightly less than the band). A buy does not fill at an upper lock, a sell does not fill at a lower lock; the
whole order waits like a volume-cap remainder (`CIRCUIT_LOCK:<ticker>`). The band is the name's own when known, else the
bucket's default.

The band source is the config: `execution.circuitBandPct` is `null` (off, the default) or `{bucket: band in percent}`. When it
is set, the runner's `execution_models` builds `CircuitLock(circuitBandPct, a per-name lookup that answers None)`, so every name
uses its bucket's default band (no dated per-name bands are stored); a bucket left out has no locks. The report's realism
label names the bands. The first switch, `execution.circuitLocks`, is gone: `true` is refused with a hint to the new key,
`false` is ignored.

## Consequences

- By default results do not model locked days; a strategy that trades small, volatile names may be filled on days it could
  not be. Setting `circuitBandPct` models them.
- A bucket band is an approximation: a name whose real band differs from its bucket's (NSE moves names between 2%, 5%, 10% and
  20% bands) is judged against the wrong band. Dated per-name bands would remove that, through the lookup `CircuitLock` already
  takes.
- Known limit of the model when it is enabled: the tolerance uses the split-adjusted previous close, so before a large split
  the one-tick tolerance widens; a flat bar near the band could then read as a lock.
