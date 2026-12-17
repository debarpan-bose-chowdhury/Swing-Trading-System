# 3. Integer instrument ids, with symbol history in symbol_links

Date: 2026-12-14

## Status

Accepted (14 Dec 2026, plan decision 3, listed for Deba to check).

## Context

NSE symbols change. A company is renamed, a face-value split gives the share a new ISIN, and a retired symbol is later given
to a different company. Keyed by symbol, one stock's history breaks in two, or two companies share one series. Derivatives
add another problem: a stock, an index, a future and an option can carry the same name.

## Decision

The store assigns each instrument an integer `instrument_id`, and every table is keyed by it. Symbols and ISINs live in
`instruments` (the current symbol) and `symbol_links` (old, new, date):

- a new symbol under a known ISIN is a rename, and keeps the id;
- a new ISIN of the same security after a face-value split keeps the id;
- a retired symbol given to another issuer gets a new id;
- a link judged to join two securities is kept but refused, and never used.

Writers pass frames keyed by symbol; the store maps each row to its id by date. Reads return the current symbol.

## Consequences

- A stock's history stays one series through renames.
- The read API names each instrument by the symbol it holds on the view's day; an older symbol comes back under its current
  name.
- Renames found inside a missed span are dated on their own day, because the update stores each day's instrument list with
  that day's bars.
- NSE's day files from 2007 to about 2010 carry no ISIN, so renames from those years are not linked: no source reads a
  manual table or NSE's symbol-change file yet (`core/links.py` can combine them).
