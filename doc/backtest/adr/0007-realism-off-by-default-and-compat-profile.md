# 7. Realism models off by default, and a compat profile

Date: 2026-12-12

## Status

Accepted (design §8 and §16.1).

## Context

The rewrite must not change a trusted result without an explained reason (design §5). Two kinds of change are in play:

- new realism models (volume cap, circuit locks, size-based slippage), which change results by design;
- fixes to the old engine that move numbers: cash rounded to paise per fill, a delisting grace, one selection path for both
  universe modes, and sessions from the NSE calendar instead of the index's rows.

## Decision

- Every realism model is off in `backtest/config/backtest.json` (`execution.slippage.model: "fixed"`, `execution.volumeCapPct:
  null`, `execution.circuitBandPct: null`). Each is switched on by config and named in the report's "Realism" label.
- Every fix is on by default and has a switch: `engine.compat` (calendar sessions vs the index's dates), `ledger.paise`,
  `ledger.delistGraceSessions` (default 5), `strategy.singlePath`.
- `backtest/config/compat.json` sets `engine.compat: true`, `ledger.paise: false` and `ledger.delistGraceSessions: 0`. On
  today's names (`universe.mode: "today"`) the runner also forces the per-bucket selection window (`singlePath` false), the
  old engine's path there; on the point-in-time universe the old engine already used the single path.
- `compat.json` does not change the universe. The old engine's default was today's names, so reproducing it needs
  `--overlay backtest/config/compat.json --overlay backtest/config/compare/today.json`.

## Consequences

- A default run differs from the old engine by the fixes; each difference has a named switch, and a run that differs from
  another by one switch shows that fix's effect. `python -m backtest.run --fixes` (amended 2026-12-13) runs that table on
  the point-in-time universe with 0% write-off before the holdout: compat, compat with each fix on alone (`ledger.paise`,
  `ledger.delistGraceSessions`, `strategy.singlePath`, `engine.compat` false for the Calendar clock) and the default, and
  prints each case's final NAV, post-tax CAGR and drawdown, round trips, fills and change in final NAV against compat. On that
  universe the single-path case equals compat, since the old engine already took the single path there.
- The golden test holds the new core in compat equal to the old `replay.simulate` on synthetic data, on both universes, with
  dividends, a vanished name and the owner's restart.
- The report labels state the engine mode, the rounding, the grace, the write-off share, the selection path and each realism
  model, so two reports can be told apart.
