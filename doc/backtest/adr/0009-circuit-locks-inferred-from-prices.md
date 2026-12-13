# 9. Circuit locks inferred from prices

Date: 2026-12-12

## Status

Accepted; the model exists but cannot be switched on. `execution.circuitLocks: true` is refused by config validation because
no historical price-band source exists.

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

The runner never builds a `CircuitLock` today: `config.validate` refuses `circuitLocks: true` with the reason that there is no
band source (`NO_BAND_SOURCE` in `backtest/config.py`), and the report's realism label always says "circuit locks off".

## Consequences

- Results do not model locked days; a strategy that trades small, volatile names may be filled on days it could not be.
- Switching it on needs a band source: dated per-name bands, or a per-bucket default band in the config, then the runner
  wiring `CircuitLock` into `execution_models`.
- Known limit of the model when it is enabled: the tolerance uses the split-adjusted previous close, so before a large split
  the one-tick tolerance widens; a flat bar near the band could then read as a lock.
