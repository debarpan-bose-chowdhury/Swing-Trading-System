# 18. The evaluator skips `prepare` and loads data once per worker

Date: 13 Dec 2026

## Status

Accepted (build decision, Tasks 9 and 10). Refines spec call 11.

Note (D-3, Dec 2026): `prepare` is now split into `backtest.run.validate`, which writes nothing, and `pin`. The evaluator
still builds its own plan and never calls `pin`; calling `validate` instead is planned work (PR-H).

## Context

The spec planned to call `backtest.run.prepare` and `simulate` for each try. But `prepare` pins the holdout's start the
first time it runs, and `backtest/holdout.json` is still unpinned; a tuning run must never pin or open it (ADR 0012).
Loading the point-in-time data for every try would also waste minutes per try.

## Decision

`SwingEvaluator` builds the run's plan itself. It repeats `prepare`'s checks for a locked run (the run sections are valid;
an imported TRI covers the span) without pinning, and calls `simulate` with data it loaded once, when the evaluator was
built. `simulate` gained an optional `data` argument for this, which cuts the data at the holdout like loaded data and
refuses data whose universe mode differs from the config. With several workers each `spawn` worker builds its own
evaluator, so each loads the data once. The returns come back indexed by ISO session dates.

## Consequences

- The TRI check also runs once before a study starts (`check_span`), so a short TRI is refused before any try.
- Preloading saves file reads, not the per-try panel rebuild inside `simulate`.
- The `SwingFactory` must pickle, since the pool uses `spawn` on every platform (Beast runs Windows).
- A try whose returns' index isn't ISO dates, or reaches the holdout, is logged as failed rather than stopping the study.
