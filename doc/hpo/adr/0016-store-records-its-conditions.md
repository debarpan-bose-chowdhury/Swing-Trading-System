# 16. The store records the conditions its tries were scored under

Date: 13 Dec 2026

## Status

Accepted (build decision, Task 11 and its review).

Amended (27 Dec 2026, docs audit): the app's risk and analyst configs are no longer part of the fingerprint. It now hashes
`backtest.json` with the overlays (without paths and notes), the strategy's resolved Strategy SDK settings, the cost model,
the strategy folder's fingerprint, what a run reads of `live.json` and the account file's SHA-256, plus the in-sample
inputs, which now include `codeHash` (`config_fingerprint` and `in_sample_inputs` in `hpo/adapters/swing.py`). The study
recorded also holds its `engine` (ADR 0020).

## Context

A resumed study must score its new tries the same way as its old ones, or the best try and the checks mix two
experiments. Several things can change between runs: the study file can be edited, an overlay or an app config can be
edited, and, because `backtest/holdout.json` stays unpinned until the first backtest run pins it (any `backtest.run`, not
only an opening), until then the holdout start moves as the data grows, which moves the in-sample span.

## Decision

On its first run a store records in `conditions.json`:

- the in-sample start and end;
- the effective caps (the default caps included);
- the study: strategy, overlays, params as written (with their narrowing), goal, sampler and seed;
- a config fingerprint: sha256 of `backtest.json` with the overlays' contents and of the app's risk and analyst configs
  with the overlays applied, without paths and without notes, and of the in-sample inputs: the point-in-time data's
  data cut before the holdout start, its point-in-time membership table cut there too (the same hash as a locked run's manifest `dataHash`), the
  dividends, the imported TRI's rows and the trading calendar's holidays and special sessions before the holdout start, the backtest's `ENGINE_VERSION` and the strategy class's `version` (not the git commit, which
  any commit changes). The swing adapter loads the data once per command for this (about 0.16 s on the test world; more
  on the full data);
- the path of the tries ledger the study counts in, relative to the folder the command runs from (the repo root), or
  absolute on another drive; moving the whole repo folder keeps a study resumable (another `--ledger` is another
  experiment, ADR 0013).

`run`, `resume`, `gate` and `report` refuse a store whose conditions differ, naming what changed. Only `tries` and
`workers` may change. A resume with another worker count is accepted, but it is not bit-identical to a straight run: each
batch asks for `workers` points, so other workers move the batch boundaries and the sampler sees another history.

## Consequences

- More tries extend a study: raise `tries` and run `resume`.
- After a data update that moves the holdout start, an old study can't be resumed or re-reported. Its last `report.json`
  and `report.html` stay. Start a new study under a new name.
- Editing a note in an overlay changes nothing; editing a value does.
- A store from before conditions were recorded is refused.
