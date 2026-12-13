# 2. Event-driven daily loop on the NSE calendar

Date: 2026-12-12

## Status

Accepted (design §6).

## Context

The default strategy is the live rule set: a drawdown ladder, ATR stops rebuilt from each position's track start, a heat cap,
per-name caps and state carried from one session to the next. Every decision depends on the book and state the previous
decisions produced, so the rules cannot be evaluated column-wise over the whole history; a vectorised engine is a non-goal
(design §5). The old engine walked the index's own rows, so a missing index row silently skipped a trading day.

## Decision

`backtest/engine/loop.py` simulates one daily bar at a time. The sessions come from `backtest/engine/clock.py`: the trading
days of `app.market.tradingcal.Calendar` between the start and the end, cut to the benchmark index's span. A trading day
inside that span with no index row stops the run with `ValueError("no benchmark row for <date>")`. Each session runs, in
order: credit dividends, write off names whose series ended (after the grace), fill the queued orders at the open, close the
session, call the strategy with an as-of view, queue its orders for the execution date, record the NAV row and warnings.

The compat profile (`engine.compat: true`) uses the index's own dates instead, as the old engine did.

## Consequences

- The run time is the per-session cost times the sessions; that cost is mostly inside the live rules (ADR 6).
- A gap in the stored Nifty 50 index (`^NSEI`) stops a default run at that date instead of skipping it. `prep --scan` lists
  such days (`calendar.noIndexRow` in `backtest/data/data_report.json`) before a long run.
- An index row on a day the calendar calls closed is not simulated by default; the report lists it as a label and as the
  warning `INDEX_ROW_ON_CLOSED_DAY`.
- The same session order as the old engine, so the default strategy can be compared with it.
