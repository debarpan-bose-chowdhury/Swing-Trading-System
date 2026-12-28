# 3. Next-open fills, as TradingView's broker emulator

Date: 2026-12-12

## Status

Accepted (12 Dec 2026). The TradingView behaviour cited here is from TradingView's documentation, not checked against
its trades.

Amended by risk ADRs 0005 and 0012 (22 Dec 2026): `app/risk/` was split, so the fill is now `portfolio.core.fills.fill_action` and
the shadow book `app/services/shadow.py`; and every order is reviewed by the risk manager between the decision and the fill, queued
orders again each session. The fill rule itself is unchanged.

Amended (27 Dec 2026, docs audit): `app.analyst.costs` is gone; `fill_action` prices the charges with `portfolio.core.charges` on
the rates in `app/config/costs.json`. The risk-free rate is `app/config/live.json`'s `evaluator.riskFreeRatePct`.

## Context

A daily strategy decides after the close. Filling at that same close assumes a trade at a price that was only known once the
session was over. The live Risk Manager writes its signals after the close and its shadow book (`app.risk.shadow`) fills them
at the next session's open. TradingView's strategy tester, by default, fills an order placed on a bar at the next bar's open
(from TradingView's docs, not checked against its trades).

## Decision

Orders a strategy returns on a session fill at the open of their execution date (the next session when the strategy gives no
signal date). The fill is `app.risk.fills.fill_action`, the one pure function the live shadow book also uses: the raw open
plus the bucket's fixed slippage, Angel One charges from `app.analyst.costs`, a sell cut to what is held, a buy shrunk until it
and its charges fit in cash. An order with no usable open is retried each session for `fill.carryOverDays` calendar days (null
means the live `shadow.carryOverDays`, 7), then dropped.

The analyzer also reports two TradingView-style extras next to its own figures, labelled "from TradingView docs": `sharpeTV`
and `sortinoTV` from monthly returns with a 2% annual risk-free rate, not annualised. Profit factor is gross wins / gross
losses of the closed round trips, as TradingView defines it (from TradingView's docs, not checked against its trades). The
report's main Sharpe and Sortino are daily, times the square root of 252, with the risk-free rate from the risk config
(`evaluator.riskFreeRatePct`).

## Consequences

- No look-ahead in the fill price, and overnight gaps are paid as they would be live.
- No intraday bars, limit orders or same-bar fills (non-goals).
- The engine and the live shadow book cannot drift apart on fill maths: they call the same function.
- Whether TradingView annualises its Sharpe, and its exact standard deviation, are not confirmed; the TV extras are for
  comparison only and play no part in the verdict.
