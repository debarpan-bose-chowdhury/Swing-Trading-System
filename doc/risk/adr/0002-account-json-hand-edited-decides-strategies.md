# 2. account.json is hand-edited and decides which strategies run

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba ("Account.json would contain the configuration as disccussed earlier in the chat which
will be updated by user only manually and it will decide which startegy runs etc."), with his draft of the file pasted in the
risk thread.

Amended (27 Dec 2026, docs audit): there is no Analyst stage or targets file; the live run (`app/services/run.py`) loads each entry
it names with its accepted settings through the Strategy SDK.

## Context

The limits lived in `app/config/risk.json` inside the public repository, mixed with strategy settings and plumbing, and any
code path that loaded a config could change them in memory. Which strategy traded live was a code default, not the owner's
choice, and nothing recorded which limits were in force on a day.

## Decision

- `account.json` in `RISK_HOME` (outside the repository and OneDrive) holds every account limit and names the strategies: `live`
  (strategy, version pin, values file, `since`) and `paper` (the same plus `startCapitalInr`). Schema version 1, parsed strictly
  (`risk/core/account.py`): an unknown key, a wrong type or a value out of range is refused by its path, all at once.
- Only Deba writes it, by hand. No code path writes account.json or a values file; the risk manager reads it, the live run builds
  the strategies it names, and the Analyst builds targets from the live entry's values.
- The keys are Deba's draft plus the additions of ADR 0003; the guide lists every key.

## Consequences

- One place names the live strategy; the portfolio record keeps when it changed (portfolio ADR 0013).
- A change counts only once accepted (ADR 0007).
- The backtest and HPO read an account copy (`backtest/config/accounts/default.json`, `--account FILE`, a study's `account`), so
  a try's limits are a file, part of its key, never a tunable.
