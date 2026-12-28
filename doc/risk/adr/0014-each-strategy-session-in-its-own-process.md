# 14. Each strategy session runs in a process of its own

Date: 2026-12-25

## Status

Accepted (Deba, 2026-12-25: a separate process per strategy session).

## Context

A strategy's code ran inside the daily run. It could find the accepted account, the book or the holdings in memory and change them,
replace functions of the review, leave a thread running, or end the run with `os._exit` (N02, N05). Each fix closed one way in:
objects copied before the session, the account read again after it.

## Decision

The daily run (`app/adapters/session.py`) starts one process for each portfolio's strategy: live, shadow and each paper entry. That process
(`app/adapters/strategy_process.py`) loads the accepted code, runs the one session and gives its decision back; the run's own process
never imports a strategy.

- The run sends plain values and the calendar. The strategy's reads of prices are answered from the run's one `LiveMarket`, so there is
  still one data load and one snapshot of the store for every portfolio.
- What comes back is JSON, never Python objects, and is checked field by field before the review. An answer that is no decision, a
  session past its limit and a process that ends are a failed check (`SESSION_ERROR`) of that strategy: the risk manager's sells still
  go out and the other portfolios run.
- The process, and every process it started, is ended after its session, and with the run.
- The secrets and the homes of the record, the risk manager and market data are left out of its environment.

Backtests and HPO keep running a strategy in their own process: they place no orders, and a process per try would slow them down.

## Consequences

- Each process loads Python and pandas: about 2 seconds, side by side. On a throttled machine it was 20 seconds.
- A strategy's `print` goes to the run's stderr, not its stdout.
- **Not closed: files.** The process runs as the same Windows user, so code that looks for `RISK_HOME`, the portfolio record or a signal
  file on disk can still write there. Changes to the two records show in `verify`. Closing it needs another Windows user or a sandbox. So the
  code fingerprint accepted by Deba stays the guard: read a strategy's code before accepting it.

## Amended 2026-12-28

The Engine's ADR 0004 closed most of "Not closed: files": the environment is an allowlist, the job caps memory, the pipe is capped and,
on Windows, the process runs at the low integrity level, so it can read the records and signal files but not write them. Reads and
the network stay open, so the accepted fingerprint is still the guard.
