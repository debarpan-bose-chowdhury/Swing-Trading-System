# 4. Every setting lives in one place

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba ("Duplicate config should be removed").

Amended (27 Dec 2026, docs audit): `STRATEGY_KEYS`, the class's `values.json`, `app.strategy.configs.check_shape`, `app/strategy/`
and `app/config/analyst.json` are gone. A strategy's settings are its declared `params`, in its settings files (the live run: the
accepted copy in `RISK_HOME/values/`; backtest and HPO: the strategy's `settings/` folder in `STRATEGY_HOME`), and a key it does not
declare is refused by the Strategy SDK (`strategy_sdk/core/params.py`). `tests/test_one_place.py` lists today's sources.

## Context

The same figures lived in several files: limits in `risk.json`, `analyst.json`'s `limits` block, backtest overlays and HPO
search spaces; strategy settings in `risk.json` and `analyst.json`; the tax rates in `risk.json` and `backtest.json`. A change in
one copy silently disagreed with another.

## Decision

- Each setting has one owner: the account's limits in `account.json`; a strategy's settings in its values file, holding exactly
  its `STRATEGY_KEYS` (live: the accepted copy in `RISK_HOME/values/`; backtest and HPO: the class's `values.json`); the live
  stage's plumbing in `app/config/live.json`; the Analyst's own settings, shared folders, lock and mail in
  `app/config/analyst.json`; the backtest's own in `backtest/config/backtest.json` (today's tax rates read from `live.json`).
- `tests/test_one_place.py` fails on a key path present in two sources, and on `app/config/risk.json` existing.
- A values file with a key its strategy does not own is refused (`app.strategy.configs.check_shape`), so a limit cannot come in
  through it.

## Consequences

- `app/config/risk.json` is gone; `analyst.json` lost `limits` and the strategy settings.
- Backtest account copies (`backtest/config/accounts/`) are run inputs, like overlays, not sources of a live setting; the test
  does not count them.
