# 1. The news confirms what prices only suggest

Date: 2026-12-25

## Status

Accepted (Deba, 25 Dec 2026: a standalone news layer that verifies market actions). The thresholds were chosen in the build and are
open to Deba's correction.

## Context

A 33% crash and a 3-for-2 split look alike in prices. The store booked ZEEL's crash of 23 Jan 2024 as a split of 1.5, which hid the
loss; and it held no demerger at all, so VEDL's (773.6 to 289.5 on 30 Apr 2026) read as a 63% loss. NSE's list names demergers but
gives no ratio, and lists nothing for a crash.

## Decision

- `news/` is a package of its own that judges one move at a time from NSE's announcements and Google News.
- Two separate publishers confirm; one does not.
- Market data stores a price-only split only when a source lists it, the news confirms it, or the move is 2.5 times or more with
  nobody calling it a crash (a rally, for a consolidation): one paper is enough. Of the store's guesses from 2007 to 2026, those of that size that NSE's list does not name are nearly all
  unit splits of funds (GOLDBEES 1:100), which that list never carries.
- The news decides what a move was, never its size: a demerger's ratio is the last close over the ex-date's open.

## Consequences

- A real split under 2.5 that no source lists and no two papers mention is left out and named in the run's notes; `marketdata add-action`
  stores it.
- When both sources are down, the update leaves a new price-only split under 2.5 out, not guessed; `marketdata recheck-actions`
  keeps a stored one and lists it as unchecked.
- An evening update asks the news only on a day with such a move, a few seconds a stock.
