# 6. Start fresh

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026). Decided: Deba ("No, start fresh").

## Context

The old ledger never ran on Beast, so there is no live history worth carrying, and an import tool would be code kept for one
use.

## Decision

No import. The first sync starts from the seed file and Angel One's holdings; a holding the seed file leaves out comes in as
UNSEEDED in the own part. The risk run's own history starts again with the record: it refuses to continue an old
`nav_actual.csv` or `nav_shadow.csv`, or risk state naming a shadow start the record lacks, and names the files to move.

## Consequences

- A stale ladder peak can never meet a TWR index that restarts at 1.0.
- The old `app/data/analyst/ledger` files are no longer read or written.
