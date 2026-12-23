# 6. The risk manager writes forced sells; Deba places the orders

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba ("The user will sell but the signal should come from risk manager even if the strategy
wants to buy or hold it.").

## Context

Under the old design the strategy itself sold for the ladder and for surveillance, so a strategy that left those rules out
(or a bug in one) left the account unprotected. The owner places every order by hand from the signal file; nothing places
orders automatically.

## Decision

- Before any strategy order the review makes its own sells (`risk/core/forced.py`): held strategy stocks on an `exitOn` list,
  whole (`RISK_SURVEILLANCE`); then, while invested after the strategy's approved sells is above the invested cap × NAV, the
  riskiest holdings (no stop first, then rupees at risk to the stop; ties smaller bucket, then ticker), whole names then one trim
  of at least the top-up minimum (`RISK_DRAWDOWN`, `RISK_VOLATILITY` or `RISK_INVESTED_CAP`).
- A risk sell replaces any strategy buy on its ticker (`RISK_OVERRIDE`); a strategy sell at least as large is made instead, and a
  smaller one is merged into the risk sell (status `MERGED`, rule `MERGED_INTO_RISK_SELL`).
- The live signal file lists them as actions like any other (`detail.riskManager: true`) and again in `riskSells`; Deba places
  them by hand with the rest. In a backtest the engine fills them at the next open.
- Never sold by a risk sell: the own part (warned `OWN_PART_FLAGGED`), and a holding with no close today (warned `NO_ROW`). Halted
  refuses them too, but their verdicts show what would have been sold.

## Consequences

- Surveillance exits and the drawdown cut hold for every strategy, whatever its rules.
- A forced sell is one line among the day's orders: if Deba does not place it, the next run asks again (the holding is still
  there).
- The strategy's own exits (stops, regime cap, DROPs) stay the strategy's.
