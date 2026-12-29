# 15. A suspended holding fills the caps, and an ASM name is blocked at any stage

Date: 2026-12-29

## Status

Accepted (Deba, 2026-12-29).

## Context

A holding with no close today (suspended) counted in NAV, at its last close, but not in the invested or heat totals. With half the NAV
invested and a 50% invested cap a buy was refused; with one of those holdings suspended the same buy was approved and exposure
went to 55%. The drawdown and volatility caps are measured on the same total.

A stock on NSE's ASM list blocked a buy only from stage 1. The store keeps stage 0 when NSE's stage can't be read, so such a stock
could be bought, while a GSM or T2T name was blocked whatever its row said.

## Decision

- `Holding.mark` is the price NAV values a holding at: its last close, else its cost. Invested and heat use it when there is no close
  today. A holding with neither price is an adapter fault and stops the review.
- A suspended holding is still never sold by a risk sell, and a strategy's sell of it frees no room, as it can't trade.
- Every name on the ASM list blocks a buy, whatever its stage reads.

## Consequences

- When a cap tightens while a holding is suspended, the other holdings are sold to meet it. What they can't cover is warned
  `CAP_NOT_REACHED`.
- The backtest reviews with the same rules, so a run with suspended holdings can differ from one made before this date.
  The golden runs keep every trade and NAV row: in five of the six, heat rises on a session a holding has no bar, and in four of
  those one more buy is refused by `HEAT_CAP`.
