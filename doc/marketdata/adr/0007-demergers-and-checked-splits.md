# 7. Demergers are actions, and a price-only split is checked before it is stored

Date: 2026-12-25

## Status

Accepted (Deba, 25 Dec 2026: "a price-only split or a demerger gets confirmed by a source before it is booked"). The ratio rule was
chosen in the build and is open to Deba's correction.

## Context

The second test round of PR 39 found crashes stored as splits (D19), no demergers (D20), funds in the point-in-time universe (D21),
one event stored under two dates (D22), missing special sessions (D23) and false Yahoo splits (D28).

## Decision

- `demerger` is a fourth kind of action (schema 4). Its ratio is the last close before over the ex-date's open, or over the close when
  the fall came after the open. It scales earlier prices and leaves volume alone.
- NSE's list is read in its older wordings too ("Fv Splt Frm Rs 10 To Re 1", "Bon-1:1"). Until now 167 real splits and bonuses, SBI's and
  Asian Paints' among them, were known only from prices. Each that has a bar (137) matches the day's price.
- NSE's list is a demerger's source; the news (`news/`, news ADR 0001) is asked when a liquid stock moves over 30% and nothing explains it.
- A split only the prices show is stored as that ADR says.
- Two equal splits, or two equal dividends, within 5 days are one event. Up to 15 days, splits are when the share did not trade between
  them, and dividends when two sources gave them (Yahoo dates many of 2010 to 2015 up to 15 days off). What is stored stays.
- An ISIN starting `INF` is a fund and is not in the point-in-time universe.
- Special sessions NSE's list lacks are a list in `marketdata/core/calendar.py`, added by a backfill of their range.
- `recheck-actions` applies all this to a store filled earlier; `add-action` stores what no source gave (source `owner`, never replaced).

## Consequences

- Backtest and HPO numbers move once a store is rechecked: false splits go, demergers stop reading as losses, and funds leave the
  universe. Results from before are not comparable, and an HPO study started before refuses to resume.
- The ratio holds the day's own market move too. The company's letter gives the official split of cost, for tax.
- The special-session list is kept by hand.
- No source has the Nifty 50's bar for 8 days (17 Oct 2009, 6 Feb 2010, five of 2011, 7 Jan 2012): the total return index has them.
- Dividends in the wording of before 2010 ("Div-Rs.5.50") are still not read from NSE's list; Yahoo gives most of them.
