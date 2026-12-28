# 7. A separate `hpo` package with ports and adapters

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026). Chosen over building it inside `backtest/` and over a thin Optuna script.

Amended (27 Dec 2026, docs audit): `app/strategy/` is gone; `hpo/adapters/swing.py` now implements the ports over
`backtest/run.py` and the Strategy SDK (`strategy_sdk.api`).

## Context

Deba asked for a professional, independent component that any strategy and any backtest engine can use. Building inside
`backtest/` would tie it to one engine; a thin script would be quick but neither independent nor easy to test.

## Decision

A top-level `hpo/` package with its own uv project. `hpo/core/` holds the engine logic and imports only the standard
library, numpy, pandas and optuna. It talks to the outside through three ports in `hpo/core/ports.py`:

- `Evaluator.evaluate(params, start, end) -> TrialResult`: one backtest with the settings applied.
- `Tunable.space(strategy)` and `Tunable.defaults(strategy, overlays)`: the strategy's settings, limits and constraints as
  plain data, and their current values.
- `HoldoutGuard.first_locked_day()` and `HoldoutGuard.openings(strategy)`: where the holdout starts, and how many times it
  was opened.

`hpo/adapters/swing.py` implements them over `backtest/run.py` and `app/strategy/`. `hpo/run.py` is the command line; it
picks the engine a study names from `hpo/engines.py` (ADR 0020).

## Consequences

- `tests/hpo/test_boundary.py` fails if a core module imports anything else.
- Another engine plugs in by writing one adapter (the three ports, an `EvaluatorFactory` that pickles, since the pool uses
  `spawn`, and an `Engine` object) and one line in `hpo/engines.py`'s `ENGINES`; a study names it with `engine` (ADR 0020).
- The core is tested fast and offline with fakes (`tests/hpo/fakes.py`).
- `app/` and `backtest/` don't depend on `hpo`. The one change to `backtest/` is an optional preloaded-data argument on
  `simulate` (ADR 0018).
