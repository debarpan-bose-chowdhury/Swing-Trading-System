# 3. SQLite, outside the repository and OneDrive

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026). Decided: Deba ("SQLite").

## Context

The ledger's CSV files sat in the repository folder, which OneDrive syncs, and a crash between two file writes could leave
them disagreeing until the next rebuild. The record is small (thousands of events a year) and written once a day.

## Decision

One SQLite file, `<home>/portfolio.sqlite`, home from `PORTFOLIO_HOME`, the settings, else `C:\Portfolio`. The store refuses
a home inside the repository or a OneDrive folder. A run's events, run row and snapshot are one transaction. Excel copies are
written to `<home>/exports` after each run; a backup after each sync.

## Consequences

- All or nothing per run; no half-written state after a crash.
- SQLite is in the standard library: no new package.
- The Excel files are copies; editing them changes nothing (notes go in `inputs/notes.csv`).
