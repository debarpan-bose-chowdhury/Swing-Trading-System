# 19. Busy first, four exit codes, and paths safe for `cmd`

Date: 13 Dec 2026

## Status

Accepted (build decision, Task 11 and its review).

## Context

Deba runs studies from `cmd` on Beast and may start a second run of a study by mistake. The first version of the command
line checked the store before taking the lock, so a second run of a busy study was told the store was already started
(exit 1) instead of busy. The printed resume and holdout commands must also paste straight into `cmd`, which expands
`%VAR%` even inside quotes and can't quote a double quote.

## Decision

- The study lock is taken before anything about the store is judged. A second run of a busy study exits 2 with one line,
  `busy: another run holds hpo/data/<study>/.lock`, and writes nothing.
- Exit codes: 0 ok; 1 failed, refused or stopped; 2 busy (the study's lock or the ledger's); 3 gate not met (also a missing
  upstream input: an engine error the engine names as one of its `gates`, such as no market data store), or no setting qualified.
- A refusal is one line on stderr, with no traceback.
- A study file, overlay, data folder or ledger path holding `"` or `%` is refused. Printed paths holding a space or a
  character special to `cmd` are quoted.

## Consequences

- The exit codes match the repo's other stages (CLAUDE.md).
- A refused or busy command never leaves a half-written store.
- Rename a file or folder with `%` or `"` in its name before using it in a study.
