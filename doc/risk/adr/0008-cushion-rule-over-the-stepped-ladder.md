# 8. The cushion rule replaces the stepped ladder

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba approved the design ("Build it this way"), asked for the ladder and its numbers to be
re-validated against standard practice, and on that review chose "Cushion rule".

Amended (27 Dec 2026, docs audit): `simple` is now `momentum_rotation` with the settings file `vol_adjusted_monthly`
(`examples/momentum_rotation/settings/`).

## Context

The drawdown ladder (10/15/20/25% drawdown to 75/50/25/0% invested, one rung back up per week in a BULL or TREND regime with
the NAV above its 20-day low, manual restart from flat) was rechecked:

- The idea of cutting exposure as the drawdown deepens comes from Grossman and Zhou (1993), whose rule is continuous: invest a
  multiple of the cushion above a floor. The four steps and their levels came from no source.
- Backtests showed it stuck: from October 2012 a flat index at about a 17% drawdown never re-risked, because the step up also
  needed the NAV above its 20-day minimum, and a flat all-cash NAV never is (the Beast run of 13 Dec 2026 sat in cash from April
  2013 on the calendar clock). `tests/risk/test_drawdown.py` keeps that case as a regression.
- A restart reset the peak, so a later fall was measured from the restart, not the old high: with the ladder and the simulated
  owner's restarts, live_rules' backtest (Dec 2026) still had a 59% maximum drawdown, twice the ladder's 25% floor.

## Decision

- Default `drawdown.kind: "cushion"`: invested cap = min(1, m × (NAV − (1 − maxDrawdownPct) × peak) ÷ NAV) on the time-weighted
  index; 100% at a new high; 0% at the floor locks the account flat until a manual `restartFrom` after the lock.
- 2 Jan 2027: a cap under four smallest orders (4 × `minOrder.newPctOfNav`) on an index that has not moved for 20 sessions locks too. The
  backtest of `regime_weekly` stopped buying in March 2018 at a 28% drawdown: the 9% cap left every order under the minimum, so the
  index, and with it the cap, never moved again, and a restart needs a lock. Under so low a cap a strategy that is in cash by its own
  choice for 20 sessions locks as well: the owner is told and decides.
- An optional volatility cap (`volatilityCap.targetPct`, off by default): target ÷ realised yearly volatility.
- The invested cap is the lowest of `maxInvestedPct`, the drawdown cap and the volatility cap.
- The numbers are Deba's, in account.json (the default copy: 30% and 3.33). The stepped ladder stays as `drawdown.kind: "steps"`
  (without the regime condition, ADR 0011) for comparison; `backtest/config/accounts/compare_drawdown/` holds none, steps, cushion,
  cushion with multiplier 5 and cushion with the volatility cap, to be run on Beast to pick the numbers (backtest guide §5.1).

## Consequences

- The cap moves daily with the index, so the account re-risks as it recovers, with no waiting rule to get stuck on (but see the decision of 2 Jan 2027).
- m × maxDrawdownPct at or below 1 cuts from the first dip; above 1 leaves room (guide §5).
- Results move: the golden runs were re-baselined, and `simple` now runs under the cap it used to switch off.
