# 1. Rewrite the backtest core from scratch

Date: 2026-12-12

## Status

Accepted (Deba's choice, design §2 and §14). The old core stays on the branch until the one-time parity run on Beast, then it
is deleted.

## Context

The old engine (`backtest/replay.py`, `fills.py`, `world.py`, `targets.py`, about 3.4k lines with its tools) replayed the live
rules faithfully, but the review in design §3 found:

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
  equals the old `replay.simulate` exactly) and the one-time Beast parity run (guide, section 11 "Parity check and the per-fix
  table").
- No new dependencies: numpy, pandas and pyarrow only.
- The old core and its runner (`backtest/legacy_run.py`) were deleted after the parity run on Beast (13 Dec 2026) matched.
