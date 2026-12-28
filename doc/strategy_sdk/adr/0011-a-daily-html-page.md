# 11. The daily run writes one HTML page a day

Date: 2026-12-24

## Status

Accepted (Deba, 2026-12-24). Decided: Deba chose "Report and email" on Dec 23, and "Own renderer, rule exception" on Dec 24.

## Context

Every signal must be explained (design S12). The trail is in each signal file, which is JSON; CONVENTIONS §7 allowed only the backtest's and HPO's HTML renderers, and `app/` may not import either.

## Decision

- `app.adapters.page` renders the day's signal files (live, shadow, each paper entry) into `reports/report_<day>.html` in the risk folder: per portfolio the plan, a failed check, the facts, the orders with the risk manager's verdicts, the trail of every stock, the checks, the warnings and the step durations, under the run time.
- A page that cannot be written never stops the run. Pages are purged with the signal files.
- The exception is recorded in CONVENTIONS §16.

## Consequences

- Deba can read why each stock was bought, kept, sold or left out without opening JSON.
- A third renderer to keep; it is a plain table per portfolio with no chart.
