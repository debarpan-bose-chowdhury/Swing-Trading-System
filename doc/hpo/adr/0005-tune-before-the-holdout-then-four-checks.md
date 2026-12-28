# 5. Tune before the holdout, then four checks

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026).

Amended (27 Dec 2026, docs audit): the start is now the latest first ready day (`backtest.run.first_ready`: the strategy's
schedule says `RunPlan.ready`) over up to 40 probes of the settings: the defaults, each tuned setting alone at each end of
its limits (every option of a choice), then all at their lows and all at their highs (`in_sample_start` in
`hpo/adapters/swing.py`). The first-known-regime rule went with `live_rules`.

## Context

The best of many tries looks better than it is. Re-tuning inside each walk-forward window is another option, but it costs
many more runs and still needs a final test. The backtest already keeps a locked holdout.

## Decision

Tune on the in-sample span only: from one start per study to the day before the holdout. The start is the latest
first-known-regime day with every look-back-type setting at its high limit, so every try covers the same days. Then judge
the best feasible try with four checks; all four must pass:

1. PBO by CSCV with 16 blocks, at most 0.2, on the daily post-tax returns of the study's feasible search tries, each try
   ranked by its Sharpe.
2. Deflated Sharpe of the best try, at least 0.95, with N the strategy's lifetime distinct tries.
3. Retention, at least 0.6: the best try's own curve cut into rolling 5-year train and 1-year test folds stepped 1 year,
   with a purge of its longest look-back; mean test CAGR over mean train CAGR. No extra runs.
4. Plateau share, at least 0.8: the best try's neighbours one grid step away in each tuned setting (within the strategy's
   limits) are run as plateau runs; the share within the goal's absolute tolerance of the best.

## Consequences

- A pass writes a candidate overlay and the holdout command; a fail names the failing checks.
- Fewer than two feasible tries gives "no setting qualified" with the reason, exit 3, and no candidate.
- Plateau runs count as lifetime tries but not against the 200-try cap.
- The checks were tested against hand-computed values and the papers (Bailey et al. 2017; Bailey and Lopez de Prado 2014).
