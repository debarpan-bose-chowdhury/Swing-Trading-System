# 1. Analyse open-source engines from their public code only

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026).

## Context

Before building, the available HPO engines had to be compared: what shape they share, which are maintained, and whether
any already guards against overfitting. The comparison could read their published source, or run a research session on
Beast that installs and tries each one.

## Decision

Analyse the engines from their published source and docs only: optuna 5.1.0, hyperopt 0.3.0, scikit-optimize 0.10.2,
nevergrad 1.0.12, and the QuantConnect docs. No install or research session on Beast for this.

## Consequences

- The comparison found one common shape: typed search-space objects, an ask and tell loop, a pluggable sampler, and a
  trial store that survives a restart. The core's `Sampler` interface follows that shape.
- Optuna has the widest maintained set of samplers; scikit-optimize is no longer maintained; Hyperopt is old; Ray Tune is
  a scheduler for many machines, more than one PC needs.
- None of them has overfitting checks (PBO, deflated Sharpe, plateau) or a holdout lock. That part is ours to build.
- Runtime behaviour on Beast was not measured during the analysis; the first real study on Beast gives the timing.
