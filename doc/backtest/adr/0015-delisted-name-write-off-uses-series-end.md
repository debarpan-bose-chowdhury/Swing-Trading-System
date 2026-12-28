# 15. Delisted-name write-off uses the end of the whole series

Date: 2026-12-12

## Status

Accepted as a known limitation (a look-ahead inherited from the old engine).

## Context

A held name whose data stops must leave the book. The ledger (`SimLedger.delist` in `portfolio/sim.py`; `backtest/engine/ledger.py` until 21 Dec 2026) decides this
with `feed.last_date(t)`: the date of the last row of the name's whole loaded series. On a session before that date the engine
already knows whether the series will end, which is a later fact. Concretely, with a grace of N sessions:

- a name whose data stops for good is written off on the (N+1)th session after its last row (the first with grace 0), at its last close times
  (1 - `ledger.writeOffShare`), because the engine knows no row will come;
- a name whose data pauses and later resumes is never written off, however long the gap, because its last row lies in the
  future; it is held and valued at its last close.

The in-grace warning (`DELIST_GRACE:<ticker>`) does not look ahead: it is raised whenever grace > 0 and a held name has no row on
the session.

## Decision

Keep the series-end rule. It mirrors the old engine's `fills.vanish`, so the compat profile (grace 0) stays exactly equal to
the old engine, and it affects only names whose data stops or pauses while held.

## Consequences

- A long mid-holding suspension that resumes is held at its last close for the whole gap; a delisting is written off on the
  session the grace runs out. Both decisions use information a live trader would not have on that session: whether the
  series resumes later or has ended for good.
- A locked run cuts every series at the holdout start, so a held name with no bar in the last sessions before the cut has a
  series that "ends" there. Under compat (grace 0) it may be written off, while the old engine run to the same end, which sees
  the full series, keeps it. This was a known possible difference when the new engine was checked against the old one (ADR 1),
  not a failure; that run wrote nothing off.
- What would remove it: decide from data up to the session only (write off after N sessions without a row, whatever comes
  later), or use dated delisting events from NSE instead of the series end. Either breaks the compat equality, so it needs its
  own switch and a parity note.
