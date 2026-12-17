# 5. A standalone package that imports no app code

Date: 2026-12-14

## Status

Accepted (Deba, 14 Dec 2026). Decided: Deba ("a standalone module like `hpo/` and the backtest engine, usable anywhere market
data is needed"; on 15 Dec, during the team review, that it stays fully standalone).

## Context

The data code was spread over `app/` and `backtest/`, with the same NSE client and parsers twice. Deba wants one module that
any part of the system, or another project, can use.

## Decision

`marketdata/` is a top-level package with its own uv project (`marketdata/pyproject.toml`). It imports nothing from `app`,
`backtest` or `hpo`. Its `core/` imports only the standard library, pandas, numpy and `marketdata.core`.
`tests/marketdata/test_boundary.py` enforces both rules. Consumers depend on it, never the other way:
`app/shared/market.py` for the live stages, `backtest/data.py` for the backtest and HPO.

## Consequences

- The module has its own config, CLI, exit codes, lock and log; it does not share the app's.
- The repo's shared conventions (§7) let `marketdata/` import `app.cli` and `app.fileio`. Staying fully standalone means
  recording an exception row there and joining the file-I/O contract tests, as `hpo/core` does.
- Provider modules load only when a run builds its sources, so the read API loads no HTTP client.
