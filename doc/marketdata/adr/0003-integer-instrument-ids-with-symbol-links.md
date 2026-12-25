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
  that day's bars. A pass that fills holes takes a rename as seen only between two sessions in a row. Until 25 Dec 2026 it compared each
  day with the last one of the pass: a backfill of the special sessions dated 87 renames of 2020 to 2024 on 2024-01-20 (N10).
- **Renames before ISINs are linked from NSE's symbol-change file and a manual map (21 Dec 2026, final review I-3).** NSE's
  day files from 2007 to about 2010 carry no ISIN, so the ISIN chain can't see a rename there, and the stock's history restarted
  at it (its momentum lookback with it). The old backtest linked those renames from NSE's `symbolchange.csv` and a manual table;
  the store now does the same. The `symbolChanges` step (backfill every run, update once a week, before the stock bars) stores
  the file's rows (`nse_files`, read from the end of each line as the old backtest did) and the rows of config `symbolMap`
  (`old,new,date`, for renames the file lacks; its rows win for the same old symbol) as exact links, sources `nse_symbolchange`
  and `manual`, dated from `historyStart` to the newest session. They are judged like any non-ISIN link: two instruments whose
  ISINs are both known and name different securities are never merged (the link is kept, refused). A pair already held exact or
  refused is not added again, and a rename the ISIN chain sees across two sessions replaces the file's link of the pair. With
  no ISIN to tell a reused symbol from an older one, an instrument listed, else first written, on or after the day a link moved
  its symbol away is another company and gets a new id. The other way round (final review 2, I-B), a link whose new symbol
  another company held before the rename is refused (issue `link_conflict`): a day file before the link's date that carries
  both symbols, not both with an ISIN, refuses it in that day's write, and a link whose two instruments both have bars on one
  day before its date is refused instead of merged. The renamed company then keeps its old symbol's rows on their own id and
  its rows under the new symbol join the earlier holder's instrument, as before the link existed. The old manual table (`backtest/config/symbol_map.csv`) has no date
  column, so it is not read: a map needs the day the new symbol applies from.
