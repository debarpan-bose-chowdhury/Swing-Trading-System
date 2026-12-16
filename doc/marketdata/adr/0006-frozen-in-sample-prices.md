# 6. In-sample prices are adjusted as of the day before the holdout

Date: 2026-12-15

## Status

Proposed (15 Dec 2026, in the build's review of the backtest move; built and in use). Not yet put to Deba.

## Context

The old backtest read Yahoo's adjusted files. A split or dividend after the holdout start rescaled the whole series, so the
prices of a locked (in-sample) run, its fills, its data hash and the HPO fingerprint could change because of an event inside
the holdout. That lets the holdout leak into tuning.

## Decision

The read API takes `adjusted_as_of=d` on `bars`, `panel`, `frame_compat` and `actions(basis="splits")`. It adjusts only with
the actions known on day `d` (ex-date and first seen on or before `d`) and changes nothing else. A locked backtest run, the HPO
evaluator and the in-sample inputs load prices and dividends adjusted as of the day before the holdout start. An opened run
and the tools adjust with every action the store knows.

## Consequences

- A split or dividend on or after the holdout start leaves in-sample prices, fills, the data hash and the HPO fingerprint
  unchanged.
- Results move on purpose: locked runs differ from the old Yahoo-based ones.
- HPO studies started before the move see their fingerprint change once, so `resume` refuses them; start a new study.
- An action the store learnt late, with its ex-date before the cut but first seen after it, is left out of the in-sample
  factors. A backfill that adds an older action changes in-sample data, as a correction.
