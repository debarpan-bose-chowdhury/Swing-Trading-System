# 2. Event-driven daily loop on the NSE calendar

Date: 2026-12-12

## Status

Accepted (12 Dec 2026).

Amended (27 Dec 2026, docs audit): the session order has two more steps. After the session is closed the simulated owner restart
runs (a drawdown cap locked at 0% for `drawdownRestart.afterSessions` sessions is restarted), and after the strategy the risk
manager reviews its new orders and every order still queued before anything is queued (risk ADR 0012). The order is in
`backtest/engine/loop.py` and architecture section 6.

## Context

The default strategy is the live rule set: a drawdown ladder, ATR stops rebuilt from each position's track start, a heat cap,
per-name caps and state carried from one session to the next. Every decision depends on the book and state the previous
decisions produced, so the rules cannot be evaluated column-wise over the whole history; a vectorised engine is a non-goal.
The old engine walked the index's own rows, so a missing index row silently skipped a trading day.

## Decision

`backtest/engine/loop.py` simulates one daily bar at a time. The sessions come from `backtest/engine/clock.py`: the trading
days of `app.market.tradingcal.Calendar` between the start and the end, cut to the benchmark index's span. A trading day
inside that span with no index row is still a session (amended 2026-12-13, below). Each session runs, in
order: credit dividends, write off names whose series ended (after the grace), fill the queued orders at the open, close the
session, call the strategy with an as-of view, queue its orders for the execution date, record the NAV row and warnings.

The compat profile (`engine.compat: true`) uses the index's own dates instead, as the old engine did.

## Consequences

- The run time is the per-session cost times the sessions; that cost is mostly inside the live rules (ADR 6).
- A gap in the stored Nifty 50 index (`^NSEI`) no longer skips a trading day silently: the day is simulated and reported.
  `prep --scan` lists such days (`calendar.noIndexRow` in `backtest/data/data_report.json`) before a long run.
- An index row on a day the calendar calls closed is not simulated by default; the report lists it as a label and as the
  warning `INDEX_ROW_ON_CLOSED_DAY`.
- The same session order as the old engine, so the default strategy can be compared with it.

## Amendment (2026-12-13): short index gaps are carried

The first decision stopped the run on any trading day without an index row. The real data lacks 2019-02-13 and 2019-03-29 (and
may lack Muhurat sessions the calendar lists), so a full default run would always stop. Now such a day is still a session: its
index close is the previous available close carried forward (`Feed.carry_bench` adds the row to the run's index, so
`bench_close`, the strategy's index closes and regime, the NAV rows and the price-index benchmark curve all see the same value),
and the loop raises a `BENCH_GAP:<date>` warning on it; a report label lists the dates. More than `prep.BENCHMARK_MAX_GAP` (5)
missing days in a row that reach the run still stop it, with `ValueError("no benchmark row for <first> to <last>: ...")`.
Gaps in the warm-up before the run's start are carried the same way, so the regime's index view on a session does not depend on
`--start`; they are not sessions, so they raise no warning. A gap of more than 5 days wholly before the start is left as stored
and does not stop a run that starts after it. Days before the index's first row or after its last stay outside the run. Compat
mode is unchanged: it walks the index's own dates and carries nothing.

## Note (2026-12-15): names after the move to the market data module

The calendar is now the market data store's (`marketdata.core.calendar.Calendar`). `prep --scan` is `python -m backtest.checks
--scan`, and `prep.BENCHMARK_MAX_GAP` is `backtest.data.BENCHMARK_MAX_GAP`. The behaviour above is unchanged.
