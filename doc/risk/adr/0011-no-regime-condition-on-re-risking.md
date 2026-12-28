# 11. Re-risking no longer waits for a BULL or TREND regime

Date: 2026-12-22

## Status

Accepted (made during the build, Task 8a, 2026-12-22; open to Deba's correction). Follows from ADR 0001.

Amended (27 Dec 2026, docs audit): no settings file has `exposure.regimeCap` now; momentum_rotation's regime caps are its settings
`cap_bull`, `cap_trend`, `cap_weak`, `cap_bear` and `cap_unknown` (`examples/momentum_rotation/settings/regime_weekly.json`).

## Context

The old ladder stepped back up only when the Analyst's active regime had been BULL or TREND at the last two weekly rows and the
NAV index was above its 20-day minimum. The regime is a strategy idea, and the risk manager has no regimes (ADR 0001). The
NAV-minimum condition is what kept the account in cash from 2012 (ADR 0008). The backtest's simulated owner restart
(`ladder.autoRestart`, now `drawdownRestart`) lived inside LiveRules.

## Decision

- `drawdown.kind: "steps"` steps up `rungsPerWeek` on a weekly rebalance day once `reRiskAfterWeeks` ISO weeks have passed since
  the last rung change, with no regime and no NAV-minimum condition. The cushion has no waiting rule at all.
- The backtest's simulated owner restart moved from the strategy to the loop (`backtest/engine/loop.py`, `Guard.restart`): a cap
  locked at 0% for `drawdownRestart.afterSessions` sessions gets the account's `restartFrom` set to that session.

## Consequences

- A strategy that wants to stay out in a bear market does it with its own regime cap (`exposure.regimeCap` in its values file).
- Results moved: the golden case `ownerRestart` was rebuilt on the cushion (final NAV 712,189 to 756,050, fills 107 to 294).
