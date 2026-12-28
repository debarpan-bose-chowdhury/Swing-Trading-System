# 7. A change is used only after `python -m risk accept`

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba chose the accept command for account.json changes: an unaccepted change stops the run
and mails him.

Amended (27 Dec 2026, docs audit): there is no Analyst, Signals stage, targets file or `TARGETS_FROM_OLDER_ACCOUNT`. The signal
file carries the accepted version and its sha256, and the live run checks after each session that the accepted version is still
the one it started with (`accepted_again` in `app/services/run.py`). Accept also records each named strategy's code fingerprint and
loads each entry before the question (Strategy SDK ADR 0003; architecture §6).

## Context

account.json is a plain file on Beast. A half-saved edit, a typo, or a change made by something other than Deba would otherwise
be read by the next scheduled run without anyone looking at it, and nothing would show which limits were in force on a day.

## Decision

- `python -m risk accept` reads account.json and every values file it names, refuses anything that does not parse, prints a
  unified diff of each changed file against the last accepted version, and asks `Type yes to accept:` at the console. Only an
  exact `yes` records the files, as the next numbered version with the sha256 of their texts, in `RISK_HOME/risk.sqlite`
  (append-only, hash chain). No flag skips the question.
- Every run passes `require_accepted`: the files must hash to the last accepted version and the record must verify; the run then
  uses the accepted texts from the record, never the files again. Otherwise it stops before writing anything: the live run exits 1
  and its digest mail carries `ACCOUNT_NOT_ACCEPTED`; the Analyst's Signals stage refuses too.
- The signal file and the targets file carry the accepted version and its sha256. A change accepted between the Analyst's run
  and the live run warns `TARGETS_FROM_OLDER_ACCOUNT` and goes on (the risk sells must still go out).

## Consequences

- An edit is harmless until accepted, and every accepted version is kept with its text and time.
- `status`, `verify`, `check` and `show-limits` show what is in force and whether the files still match.
- Hand-editing `risk.sqlite` is caught by `verify`; rewriting it whole is caught only against the signal files' anchor
  (architecture §11).
