# 2. Optuna behind our own sampler interface

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026).

## Context

The engine needs good search methods: a smart default, plus random, grid and CMA-ES for comparison. Writing them
ourselves is slow and error prone. Tying the whole engine to one library would make it hard to swap later.

## Decision

Use Optuna as the one new library, installed into the `hpo` project only, and wrap it in our own `Sampler` interface
(`ask(n)`, `tell(params, value)`) in `hpo/core/sampler.py`. The samplers are picked by name: `tpe` (the default, with
`multivariate` and Optuna's constant-liar option for parallel asks), `random`, `grid` and `cmaes` (which needs `cmaes`).

## Consequences

- Optuna runs in memory only. For each batch a fresh Optuna study is built and told the history from our store (ADR 0011).
- Our wrapper makes every asked point lie on the step grid, meet the constraints, and be new (never a tried point). Optuna
  sees a float setting with a step as the whole-number index of its grid point.
- When Optuna keeps re-finding tried points, the wrapper falls back to an untried grid point picked from the batch seed.
  When none is left, the batch comes back short and the study knows the space is used up.
- CMA-ES loses its state between batches, so from 10 finished tries on each batch warm-starts from the best tenth.
- The run loop never imports Optuna directly. A new sampler is a new entry in `SAMPLERS`.
- Installing Optuna waited for Deba's yes ("Start the build", 13 Dec 2026).
