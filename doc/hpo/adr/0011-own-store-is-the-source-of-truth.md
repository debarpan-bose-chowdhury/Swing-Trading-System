# 11. Our own trial store is the source of truth

Date: 13 Dec 2026

## Status

Accepted (in the design Deba approved on 13 Dec 2026; spec call 3).

## Context

Optuna has its own storages (in memory, a database, a journal file). Using one would tie resume, the report and the
lifetime count to Optuna's format and make it hard to swap the sampler. A study must survive a crash or Ctrl-C with no
finished try lost and none run twice.

## Decision

Each study keeps its own store in `hpo/data/<study>/`: `trials.jsonl` with one line per event (a try asked, a try
finished), each append synced; `returns/<number>.parquet` with each finished try's daily post-tax returns; and
`conditions.json` (ADR 0016). Optuna runs in memory only and is rebuilt from the store for every batch.

## Consequences

- A batch's asked tries are written in one append, with how many points the batch wanted, so a batch the sampler ended
  short (the space is used up) can be told from one a crash cut off.
- `resume` re-runs asked but unfinished tries with the same numbers and settings, and builds each batch's sampler from the
  store alone, so it asks what a straight run would have asked.
- Only the main process writes the store; workers return results.
- The report, the gate and the plateau runs all read the same store.
