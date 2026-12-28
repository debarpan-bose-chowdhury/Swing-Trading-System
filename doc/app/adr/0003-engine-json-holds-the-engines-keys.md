# 3. engine.json holds the Engine's keys

Date: 2026-12-28

## Status

Accepted (Deba, 2026-12-28: "Move keys, values unchanged"; the NSE probe: "Delete it"). A one-time exception to "a code PR never changes
the values in app/config".

## Context

`app/config/live.json` mixed the Engine's keys (gate, shadow, signals, lock, the folders and files it reads) with what other layers
read too (the evaluator, tax rates, mail) and the NSE probe's fetch retries.

## Decision

- `app/config/engine.json`: `gate`, `shadow`, `signals`, `lock`, `paths` (`metadataConfig`, `costs`), with the values `live.json` had.
- `app/config/live.json` keeps `placeholders`, `evaluator`, `tax`, `mail`.
- `paths.risk` and `paths.logs` are gone: `ENGINE_HOME` and `ENGINE_HOME/logs` (ADR 0002).
- `surveillance.maxRetries` and `backoffSeconds` are gone with the probe (`app/live/probe.py`, `app/shared/http.py`): the lists come
  from the market data store.
- Each file refuses an unknown key and a missing block by name, so a key left behind is never read twice.

## Consequences

The backtest reads `shadow.carryOverDays` from `engine.json` and the evaluator from `live.json` (`backtest/config.py`); a run's config
hash covers both.
