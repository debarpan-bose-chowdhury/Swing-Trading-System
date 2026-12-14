# 8. A tuned candidate opens the holdout under the strategy's own name

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026: "Reopen under the same name").

## Context

`backtest/holdout.json` records each opening per strategy name. `live_rules`, `simple`, `simple_keep30` and
`simple_no_small` are already recorded as opened, since their earlier runs went through 2026. A tuned setting could be
recorded under a new name, but then the history of looks at the holdout for that strategy would split.

## Decision

A passing candidate is opened under the strategy's own name. For a strategy already opened, the printed command adds
`--reopen-holdout "hpo study <name>"`, so the holdout file records another opening with the study as the reason.

## Consequences

- Every HPO and backtest report shows the opening count for the strategy.
- The printed command is
  `uv run --project backtest python -m backtest.run --overlay <study overlays> --overlay <candidate> --strategy <strategy> --open-holdout`,
  plus the reopen reason when needed.
- Opening is still Deba's step (ADR 0012).
