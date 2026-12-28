# 14. An overlay may set a tuned setting; no overlay may move the holdout

Date: 13 Dec 2026

## Status

Accepted (build decision, Task 10). Replaces the first rule of spec call 8, which refused any overlay that set a tuned
setting.

Amended (27 Dec 2026, docs audit): `check_overlays` (`hpo/adapters/swing.py`) now refuses overlays that give settings the
Strategy SDK or the strategy's own checks refuse (a value outside its limits or off its grid included), that run another
strategy than the study's, that set a tie's settings to different values, or that set `window.start` or `window.end`;
`backtest.run.load_config` refuses one that moves the holdout. The SDK declares no constraints and there is no
`check_fixed`. An overlay may set `strategy.label`: openings and try keys are keyed by the run's label. The `simple`
strategy and `simple.json` are gone; the example study's first overlay is `backtest/config/vol_adjusted_monthly.json`.

## Context

Spec call 8 said a study whose overlays set a tuned setting is refused. But `backtest/config/simple.json` sets every one of
`simple`'s tunable settings, so that rule refused every `simple` study. A review of the adapter also found that an
overlay could change `evaluation.holdoutFile` or `evaluation.holdoutDays`, so a study could have been tuned on holdout days.

## Decision

An overlay may set a tuned setting. That value is the study's starting point (the strategy's default as the report shows
it), and every try writes its own value over it. Before a study starts, `check_overlays` refuses:

- a tunable setting that can't be read with the overlays applied;
- a tunable setting the overlays leave outside its limits or off its step grid;
- a constraint the overlays break;
- an overlay that undoes one of the strategy's fixed settings (its class's `check_fixed`, added in the final review);
- an overlay that changes `evaluation.holdoutFile` or `evaluation.holdoutDays`;
- an overlay that sets `strategy.label` (added when the backtest started keying holdout openings by the label, so the
  study's count of openings and its printed holdout command stay right).

The guard reads the holdout file and length from the base `backtest.json` only, so no overlay can move the holdout. A tuned
setting the strategy doesn't have is refused by the study's space (`study_spaces`), right after these checks.

## Consequences

- `simple` studies work with `simple.json` as their first overlay.
- An overlay can't push the base point outside the strategy's limits, so the report's "defaults" column is always a
  legal point.
- The candidate overlay is stacked after the study's overlays and holds every tuned setting of the best try as
  `strategy.params`, ties written out, whether or not it differs from the default.
