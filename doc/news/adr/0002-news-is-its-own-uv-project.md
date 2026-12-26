# 2. The news layer is its own uv project

Date: 2026-12-25

## Status

Accepted (Deba, 25 Dec 2026: "It should be of similar structure and Standards as that of hpo, backtest and other newly built layer").

## Context

The first version was four files that ran in market data's environment, with the rules, the network and the command side by side.
Market data (marketdata ADR 0005), the portfolio (portfolio ADR 0011), the risk manager (risk ADR 0009) and the HPO engine (hpo ADR
0007) share another layout: a pure core, adapters behind a port, one API module, a command, and an environment of their own.

## Decision

- `news/` has that layout: `core/`, `adapters/`, `api.py`, `cli.py`, `errors.py`, and `pyproject.toml` with `uv.lock`, whose one
  dependency is `requests`, at the root lock's version.
- It keeps its own copy of the exit codes and the parser, checked against `app/cli.py` by `tests/app/test_conventions.py`.
- No home folder, config file, store or writer: it keeps nothing.

## Consequences

- CI checks its lock and runs `tests/news` in its environment.
- Market data imports it into its own environment, whose `requests` is the same version.
