# 9. Splits and bonus issues settle in four states

Date: 2026-12-21

## Status

Accepted (Deba asked on 21 Dec 2026 for a design in place of holding the gap back; the states are the builder's call, open to
Deba's correction).

## Context

ADR 0004 books splits and bonus issues from the market data store and held a gap between the book and Angel One back as
ACTION_GAP. The two sides meet such an action at different times:

- The depository credits the new shares a few days after the ex-date (SEBI's rules: within days of the record date), so on
  and after the ex-date Angel One can still show the old quantity while the record already shows the new one.
- The store learns of an action from its sources (NSE files, SmartAPI, Yahoo), and a source can be a day or more late, or
  miss it, so Angel One can show the new quantity while the store has nothing.
- An action the store learns late has an ex-date before the last sync, so a sync that asked only for actions after its last
  sync would never book it.

Holding the gap back forever leaves the book wrong for every reader: the risk run, the shadow and the NAV.

## Decision

Reconcile names four states for a gap that a split or bonus explains (its quantity times the ratio, either way round), with a
grace of `actionGraceDays` (default 10 calendar days):

| State | When | What the sync does |
|---|---|---|
| `AWAITING_CREDIT` | the record holds the store's newest split or bonus for the ticker, Angel One shows the quantity before it or is short by exactly the new shares (1 Jan 2027: shares traded since the ex-date no longer hide the wait), ex-date within the grace | nothing: the record is right and the broker is late |
| `CREDIT_OVERDUE` | the same, past the grace (never inferred: a recorded action explains the gap) | nothing booked (the shares are owed, not sold); the ticker is held back and the sync is partial, for Deba to ask Angel One. Only while no sync has seen the shares credited (the last sync waited for them, or none has run since the ex-date); after one has, the gap is a trade (29 Dec 2026: a sale missed years after a bonus was held back as a credit). When Angel One's average price shows the credit (nearer the record's average than the one before the action, guessed shares left out), the new shares are there and trades nobody saw hide them: a missed buy since the ex-date is taken back and what is left booked again, a buy or a sale (`COUNTED_TWICE`), and without one the gap is a `MISSED_SELL`; an action the store brings only after its grace settles this way at once (2 Jan 2027) |
| `AWAITING_STORE` | Angel One shows a new quantity at the same holding value (within 1%) and the store has no action | nothing, for the grace counted from the first sync that saw it |
| `INFERRED_SPLIT` | the store still has nothing after the grace | a `Split` sourced `BROKER_AVG`, dated the day the gap was first seen, at the ratio the broker's quantity gives the shares held before that day; when no ratio fits (the shares bought since leave none), the gap is a trade (MISSED_BUY or MISSED_SELL) |

Every sync asks the store for the held tickers' actions over a window that starts the grace before today (or before an
inferred split, or at the last sync, or at the newest session the store had at the last sync (`storedThrough` in the run's row),
whichever is earliest), never before the day before the first reconciled day, so an
action the store learns late is still booked, once, by its key. The first sync books the seeded tickers' actions whose ex-date
is that day itself: the seed is what was held before that day, and the depository credits a split or bonus days after its
ex-date, so the seed cannot already show it. A split or bonus is skipped when no lot of the ticker was bought before its
ex-date (a holding the seed left out is booked on the go-live day itself): it would scale nothing, and reconcile must not
wait for a credit it cannot explain; such a gap goes the AWAITING_STORE way.

The store's own day counts because the first sync after an absence can run before the market data has caught up: the next sync would
otherwise look back only the grace, lose an older dividend without a word and book an older bonus as a guessed split (2 Jan 2027).

Two edges are left to `INFERRED_SPLIT`: a split or bonus with an ex-date a day or two before go-live that the depository
credits after it (the seed shows the old count, the window never reaches the ex-date, so the store's own action never
replaces the inferred one), and a go-live-day action the store learns only after a later first sync (when the go-live day's
holdings fetch failed). Both end with Angel One's quantity; only the lot's cost and date split differ. When the store's own split or bonus arrives for a ticker with an inferred split
dated on or after the store's ex-date, the sync reverses the inferred one (a `Reverse` event, ADR 0007) and books the store's,
so the lots end as if the store had known in time. The same is done when shares were sold on or after the ex-date and Angel One
credited the new ones before the store knew: the value no longer matched, so they were booked as a missed buy. If some of those have
been sold since, the missed buy stays, and the count is settled by an estimated sale.

After a sale since the inferred split (1 Jan 2027: the sync failed every day, as the sale was left without shares): a bonus is booked
before the inferred split is reversed, so the sale has its shares and the bonus lot its zero cost; the store's split is not booked at
all, as the inferred one already gives the same shares and cost.

A split, bonus or dividend applies only to the lots bought before its ex-date: shares bought on or after the ex-date already
trade at the new price.

The shadow asks the store over the same window, so a late action reaches it too.

## Consequences

- No gap stays unexplained: each one is waiting (with a date), overdue (named for Deba, the sync partial) or settled.
- A late dividend, bonus or demerger counts the shares of the evening before its ex-date, sold or moved to the other part since or
  not, and the trades after it are told again on top (`Book._late`); a dividend already booked is paid again on the shares an
  earlier split or bonus makes them. A split learnt late still leaves a sale made between its ex-date and the sync in the old
  shares' units. The store's lag is usually a day, so this is rare; a correction fixes it.
- An inferred split carries the broker's ratio and source `BROKER_AVG`, so `verify` and the journal show where it came from;
  its fraction-of-a-share cash is not known (Angel One pays it into the bank) and is not booked.
- A bonus the store never learns of is booked as a split of the same ratio: the lots' dates and total cost are the same, only
  the event's name differs.
- The window costs one store query a sync over at most a few weeks of actions for the held tickers.
