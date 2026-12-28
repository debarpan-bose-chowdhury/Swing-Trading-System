# 6. Numpy stop path, rebuilt every session

Date: 2026-12-12

## Status

Accepted (12 Dec 2026).

Amended by risk ADR 0001 (22 Dec 2026): the stop engine moved with the strategy's rules to
`app/strategy/live_rules/stops.py`, and its tests to `tests/app/strategy/test_live_rules_stops_numpy.py` and
`test_live_rules_speedups.py`. The algorithm and this decision are unchanged.

Amended (27 Dec 2026, docs audit): `app/strategy/` is gone. The ATR stop path rebuilt from the track start is now the sample
strategy's own code, `examples/momentum_rotation/stops.py` (tests under `tests/examples/`), not engine or app code.

Amended (28 Dec 2026, migration): the sample's copy is gone. It draws the stop with the Strategy SDK's
`strategy_sdk/core/signals.py` (`trailing_stop`, `atr`, `stop_width`) on adjusted prices (`book.adjusted`); the SDK's
`StopPath.on` and `first_breach` are numpy too. A randomised check of 3,000 paths and the golden runs gave identical stops.

## Context

Profiling the old engine on synthetic data found 86% of run time inside `decide()`, mostly `monitor.holdings` rebuilding each
held name's ATR stop path from its track start every day in pandas (about 12 ms per position-day, growing with holding
length). Live must rebuild the path from the track start every day, because Yahoo's adjusted history is rewritten on ex-dates;
a carried-forward stop state would drift from the adjusted prices.

## Decision

Keep the algorithm and its output, change the arithmetic: `app/risk/stops.py` computes the stop path and the last ATR on numpy
arrays, and the sizer uses the last ATR value only. The path is still rebuilt from the track start every session, live and in
the backtest. Property tests compare old and new code for exact equality (`tests/app/test_risk_stops_numpy.py`,
`tests/app/test_risk_speedups.py`).

## Consequences

- Live behaviour is unchanged and live gets the same speed-up.
- The per-session cost still grows with how long names are held; a strategy that holds for months costs more per session.
- Data with NaN cells inside a series now propagates NaN through the numpy path where the old object-dtype pandas code skipped
  it. Live is not affected (ingest quarantines rows with a NaN number); in the backtest it can only touch such names.
- A further large gain would need a carried-forward stop state, which this ADR rules out for live; it would be acceptable only
  in a backtest-only path with its own parity test.
