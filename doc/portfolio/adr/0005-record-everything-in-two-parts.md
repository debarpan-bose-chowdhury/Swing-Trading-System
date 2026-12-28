# 5. Every holding recorded, in a strategy part and an own part

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026). Decided: Deba ("Record everything"; live runs one strategy at a time).

Amended (27 Dec 2026, docs audit): the live run, not the risk run, marks a Valued event `rebalance: true`, on a day the
strategy's own session rebalanced; each strategy's schedule decides its rebalance days (`app/services/run.py`, `app/adapters/record.py`).

## Context

Holdings outside the tracked symbols were invisible: no value, no P&L. Live trading runs one strategy at a time (the signals
and risk run apply the live rules directly; the strategy registry serves only the backtest and HPO).

## Decision

Every Angel One holding is recorded, in one of two parts: the strategy part (its cash, NAV and decisions) and Deba's own
part (valued and shown, never sold or sized by a strategy, holding no cash). Fills are routed by the strategy's open orders;
a wrong guess is fixed with a row in `moves.csv`. `ignoreSymbols` always goes to the own part.

Buys (Deba, 22 Dec 2026, from the PR 37 review): a buy is the strategy's while the stock is on its buy list, and for 1
trading day after the signal that drops it (Tuesday's signal drops it: Wednesday is the last day), up to the quantity the newest listing asks for (each signal day lists the whole buy, so a newer
listing replaces an older one); shares above that are the own part's. Holding the stock already no longer makes a buy the
strategy's.

## Consequences

- One strategy part; no cash moves between parts. A move of shares is an external flow at the day's close, so the TWR does
  not jump.
- Sales are split as buys are (QA, 23 Dec 2026), fill by fill and oldest fill first: the strategy part up to what its open
  sell orders still ask for, then the own part up to what it holds, then the rest from the strategy part, flagged
  SELL_WITHOUT_SIGNAL when no sell order names it. So the strategy's exit and a sale of Deba's own shares on the same day,
  in one fill or two, each reach their own part, and the own part is never sold for a strategy's order.
- The buy window ends only on a rebalance day: the risk run marks its Valued event `rebalance: true` on a day with weekly
  targets, so a daily valuation does not close the window early. A Valued event written before that flag existed is not a
  rebalance day, so an older intent's window runs to its expiry.
- The one more trading day is a full one: a weekday that is not a special session, so a Muhurat hour (on Diwali or a weekend)
  does not use it up.
