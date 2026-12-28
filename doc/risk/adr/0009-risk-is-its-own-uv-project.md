# 9. The risk manager is its own uv project

Date: 2026-12-22

## Status

Accepted (made during the build, Task 4, 2026-12-22, after the portfolio became standalone; open to Deba's correction).

Amended (27 Dec 2026, docs audit): `risk/adapters/strategies.py` also imports `strategy_sdk.api` and `strategy_sdk.core.errors`
(the code fingerprints and the entry load at accept; Strategy SDK ADR 0003, `tests/risk/test_boundary.py`). There is no Analyst;
the live run and the backtest import `risk`, and HPO reaches it through the backtest.

## Context

The plan first had `risk/` join the root project, because the portfolio had no environment of its own then. PR 37 then made the
portfolio standalone (portfolio ADR 0011), the layout market data (marketdata ADR 0005) and the HPO engine (hpo ADR 0007)
already follow: own `pyproject.toml` and `uv.lock`, own copies of the few helpers they use, checked by contract tests.

## Decision

- `risk/pyproject.toml` and `risk/uv.lock` make its own environment (`uv sync --frozen --project risk`), pinned to the same
  versions of duckdb, numpy, pandas, pyarrow, requests and yfinance as the root and portfolio locks (its adapters read the store
  and the record those environments write).
- `risk/` imports nothing from `app/`, `backtest/` or `hpo/`. It keeps its own copy of the exit codes, exceptions and parser
  (`risk/errors.py`), checked against `app/cli.py` by `tests/app/test_conventions.py`. It needs no file writer or lock copy: its
  only write is its SQLite file, through `sqlite3`.
- From the portfolio it imports `portfolio.api` and the core's NAV, index and view rules, and from market data `marketdata.api`,
  only in `risk/adapters/`.
- No image of its own: the live image copies `risk/` and mounts `RISK_HOME`.

## Consequences

- CI checks its lock and runs `tests/risk` in its environment (`.github/workflows/build.yml`).
- The root environment still holds it, because the live run, the Analyst, the backtest and HPO import it.
- One more `uv sync` on Beast after a pull that changes its lock.
