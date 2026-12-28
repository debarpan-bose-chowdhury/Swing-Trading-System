# 1. Rewrite the backtest core from scratch

Date: 2026-12-12

## Status

Accepted (Deba's choice, 12 Dec 2026). The old core was deleted after the parity run on Beast on 13 Dec 2026.

Amended (27 Dec 2026, docs audit): there is no `app/strategy/` any more; the default strategy is the Strategy SDK sample
`momentum_rotation` on its `regime_weekly` settings (`strategy` in `backtest/config/backtest.json`). The golden test now holds the
loop to its own stored runs, re-baselined twice (the risk manager, then the Strategy SDK); the old engine's run is kept only in
`golden.json`'s `oldEngine` block, which no new run reproduces (`tests/backtest/engine/test_golden.py`).

## Context

The old engine (`backtest/replay.py`, `fills.py`, `world.py`, `targets.py`, about 3.4k lines with its tools) replayed the live
rules faithfully, but a review of it (12 Dec 2026, profiled on synthetic data) found:

- the run was close to quadratic: the live stop path was rebuilt in pandas for every held name every day, and history reads
  copied the whole series;
- the live `decide()` was driven by monkeypatching its state and NAV readers process-wide;
- silent result changers: a name with one missing bar was written off at once, a missing dividends file meant no dividends,
  a missing index row skipped a day, parity turned any crash into "live refused";
- duplicated fill maths, FIFO matching and metrics, two process pools, dead config.

Three options were weighed: extend the old engine (keeps the patching), adopt an open-source core such as NautilusTrader or
zipline-reloaded (cannot replay the live rules, needs a port of rules, charges, tax and data, adds heavy dependencies), or
rewrite the core.

## Decision

Write a new event-driven core in `backtest/engine/` (clock, feed, ledger, execution, broker, loop, analyzer, evaluation,
report) with the runner in `backtest/run.py`. Each module has one job and receives its collaborators as arguments. The offline
data pipeline (`bhav`, `links`, `adjust`, `pituniverse`, `universe`, `prep`, `surv_proxy`, `dividends`) is kept, not
rewritten. Today's live rules become the default strategy (`app/strategy/live_rules.py`).

## Consequences

- This is the largest of the three options and carries the most risk of changing trusted results. That risk is controlled by
  the compat profile (ADR 7), a golden test on synthetic data (`tests/backtest/engine/test_golden.py`: the new core in compat
  equals the old `replay.simulate` exactly) and a parity run on Beast before the old core was deleted.
- No new dependencies: numpy, pandas and pyarrow only.
- The old core and its runner (`backtest/legacy_run.py`) were deleted after the parity run on Beast on 13 Dec 2026. Both
  engines ran the same config from 2008-07-25 to 2024-12-10, on today's names and on the point-in-time universe, the new one with
  `compat.json` plus `compare/today.json` or `compare/pit_0.json` (0% write-off); pass meant final NAV within 0.1% and the same
  trade count. Both pairs matched: final NAV ratio 1.0, the same fills (552 on today's names, 450 point-in-time), nothing written
  off. A full run took about 3 minutes.

## Note (2026-12-15): the data pipeline moved to the market data module

The offline data pipeline this decision kept (`bhav`, `links`, `adjust`, `pituniverse`, `universe`, `prep`) was later deleted. The
backtest now reads prices, the universe, dividends and the TRI from the market data store through `backtest/data.py`
(`doc/marketdata/`). `surv_proxy` and `dividends` remain; the `--check` and `--scan` stages are `python -m backtest.checks`.
