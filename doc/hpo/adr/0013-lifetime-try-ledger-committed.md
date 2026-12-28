# 13. The lifetime try ledger is committed to git

Date: 13 Dec 2026

## Status

Accepted (in the design Deba approved on 13 Dec 2026).

Amended (27 Dec 2026, docs audit): the overlays `simple_keep30.json` and `simple_no_small.json` are now
`vol_adjusted_monthly_keep30.json` and `vol_adjusted_monthly_no_small.json` (`hpo/hand_run_designs.json`). The Strategy
SDK's `momentum_rotation` replaced `live_rules` and `simple`: `seed-ledger` copies the tries of the names it carries
(`carriedOver`) under `momentum_rotation` and seeds no designs for it. The committed ledger holds 56 keys under
`live_rules`, 18 under `simple` and 74 under `momentum_rotation` (guide section 11).

## Context

The deflated Sharpe check needs N, the number of distinct settings ever tried for a strategy. If that count lived in a
git-ignored folder, it could be reset by deleting a folder, and nobody would see it.

## Decision

`hpo/tries.json` holds every distinct try key per strategy, across all studies, and is committed like `holdout.json`. It
only grows: each add re-reads the file under its lock, refuses to go on if a key it has seen is gone ("tries ledger
shrank"), and writes the merged keys atomically. Nobody edits it by hand.

It starts with the designs already run by hand on this data (`seed-ledger`): `live_rules` with no overlay and with each of
the 8 overlays in `backtest/config/ablate/`, and `simple` alone, with `simple_keep30.json` and with `simple_no_small.json`.
`shipped.json` changes nothing, so it gives the same key as no overlay: 11 keys in all (8 for `live_rules`, 3 for `simple`).
On 14 Dec 2026 the minimum-order change (pull request 32: the minimum is the lower of the rupee amount and a share of
NAV) gave `live_rules` new keys. The ledger only grows, so both sets are kept: 16 for `live_rules`. On 21 Dec 2026 the
removal of config keys no code read (the portfolio rebuild) gave every design new keys again: 24 for `live_rules`, 6 for
`simple`. Counting the old designs again under the new keys may count a few more looks than were run, which only makes the
check stricter.

## Consequences

- A change to the count shows in git.
- N only grows, so each new study faces a slightly harder deflated Sharpe bar. That is intended.
- Two studies of one strategy can run at once; the ledger lock waits up to 10 seconds.
- `--ledger` points a study at another file (for tests and the smoke test). Such a study's tries aren't the lifetime
  count, so it never yields a candidate or a holdout command; its store records the ledger, and its report says so.
- `.gitattributes` keeps the file's line ends as LF on every PC.
