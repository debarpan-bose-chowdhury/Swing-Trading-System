# 14. A demerger moves cost and value out of a holding

Date: 2026-12-25

## Status

Accepted (Deba asked for the fix of D20, 25 Dec 2026). How it is booked was chosen in the build and is open to Deba's correction.

## Context

On an ex-demerger date a share falls by the value of the business that left. The record knew no such event, so the holding kept its
whole cost, the return index fell, and the risk manager's drawdown cap read a loss nobody made.

## Decision

- A `Demerger` event lowers the cost of every lot bought before the ex-date by the store's price ratio. The share count stays.
- In the strategy part, the value that left is an external flow, so the return index does not fall.
- The new company's shares are booked when Angel One credits them, as any holding the record has not seen: in the own part.
- A day already synced is synced again when the store gains a split, bonus or demerger of a held share. The sync runs before the evening
  update, and the live run after it would otherwise value the holding at its new price and old cost.

## Consequences

- NAV falls by the value that left, as it is no longer the strategy's; the index and the drawdown do not.
- The cost that moved out is named in the sync's line. For tax, use the split in the company's letter: the record's is from prices.
- The new shares' cost and first date come from Angel One, not from the parent's lots. Correct them by hand if you need them for tax.
