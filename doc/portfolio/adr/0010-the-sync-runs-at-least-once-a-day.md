# 10. The sync schedules itself and runs at least once a day

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026: "it should be run at least once like the logic of marketdata").

Amended (27 Dec 2026, docs audit): `analyst_status.json` and the `app/analyst` package are gone; the live run's gate reads
the record's last sync (`record.sync_status`, `app/services/run.py`).

## Context

The sync ran as the analyst's Ledger stage (`python -m app.analyst.ledger`), set up by hand in Task Scheduler for Monday to
Friday 16:30 with hourly retries until 20:30. A PC that was off or asleep at those times missed the day, and the next sync
then had to estimate the day's trades from the holdings. Market data solved the same problem with a task it installs itself
(marketdata ADR 0004).

## Decision

`python -m portfolio schedule --install` installs the Windows Task Scheduler task "Portfolio Sync", laid out as market data's:
daily at 16:30 IST (`--at` moves it, up to 23:00) and every 30 minutes until 23:30, once more at 23:58 (amended 23 Dec
2026: after the MCX and NCO close, ADR 0012), at start-up and at log-on, missed starts run as soon as the PC is back,
no second instance while one runs, restart on failure, run whether or not Deba is logged on. Its action is
`.venv\Scripts\python.exe -m portfolio sync --scheduled` in the repository folder (amended by ADR 0011: the portfolio
environment's own `portfolio\.venv\Scripts\python.exe`).

`sync --scheduled`:

- before `syncAfter` (default 15:45 IST) does nothing and exits 0: the day's tradebook is not final before the close;
- exits 0 when busy (another writer holds the lock) or not ready (no market data store yet), so the next trigger retries;
- does nothing on a non-trading day or a day already synced, so the retries after a good sync cost one check each (amended
  23 Dec 2026, Deba's choice: on an NSE holiday that is a weekday it logs in and reads the tradebook, and syncs only if
  something traded, since MCX and NCO can trade that evening; a special-session day, such as Muhurat, stays partial until
  the 23:58 run, so its evening trades are read the same day; and the 23:58 run reads the tradebook even on a day already
  synced and syncs again only when a fill came in since, such as an MCX trade after 23:30);
- mails its lines to the mail block of `mailFile` (the app's digest settings) when it ran, unless the same status and lines
  went in the last mail sent (`<home>\last_mail.json`); a mail that could not be sent is tried again on the next run.

The Ledger stage is removed: one task, one entry point. Its settings in `app/config/analyst.json` went with it.

## Consequences

- A day is synced if the PC is on at any point between 16:30 and 23:58 (or at start-up or log-on in that window).
- A sync by hand before the 15:30 close is recorded as partial (amended 23 Dec 2026), so the evening's scheduled sync still
  runs and reads the rest of the day.
- A day the PC is off all evening is still estimated from the holdings the next day (the tradebook holds only the current day).
- `analyst_status.json` no longer has a ledger part; the risk run already reads the record's last good sync, not that file.
- Deba removes the old Ledger task once (`schtasks /Delete /TN "<its name>"`) and installs the new one.
