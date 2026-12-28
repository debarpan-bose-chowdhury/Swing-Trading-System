# 1. One DuckDB file holds all market data

Date: 2026-12-14

## Status

Accepted (Deba, 14 Dec 2026). Decided: Deba ("Use DuckDB").

Amended (27 Dec 2026, docs audit): `duckdb` is now also a dependency of the portfolio and risk projects, and the images
that install it are `swing-trading-market`, `swing-trading-live` and `swing-trading-portfolio` (README, CI/CD); there are no
analyst or risk images.

## Context

Market data lived in three places with three designs: CSV and Parquet files per ticker for prices, dated CSV files for
market caps and buckets, and the backtest's own bhavcopy cache and Parquet files. About 30 files read these stores by path,
so the file layout leaked into every consumer. The full history is about 2,000 stocks from 2007, several million rows,
and the backtest wants all of it in memory in under a second.

## Decision

One DuckDB database file, `<home>/marketdata.duckdb`, holds every data set: instruments, bars, actions, symbol links,
market caps, calendar, surveillance lists, TRI, and the `runs`, `calls` and `issues` logs. Only `marketdata/storage/`
knows DuckDB (`duckdb_store.py` and `migrations.py`). The home is outside the repository and outside OneDrive
(`MARKETDATA_HOME`, else config `paths.home`, else `C:\MarketData` on Windows).

## Consequences

- Consumers read through the read API, never by path. The store's layout can change without touching them.
- A day's rows land in one transaction: all or none.
- DuckDB lets one process write a file, and on Windows a writer blocks every other open. So the writer opens its connection
  only inside a write, readers open a short read-only connection per call, and both wait a bounded time for each other.
- The `duckdb` package is a dependency of the root and marketdata projects. The backtest and HPO get it through the root
  project, and the analyst, risk and market images install it.
- Schema changes are numbered migrations; a reader refuses a store behind the newest one until an update migrates it.
- The under-a-second full load holds on Linux (about 1 s with other test suites running), but not on Windows: a Windows 11
  laptop took 3.7 s, and on a later run 5.2 s, alone (QA, 23 Dec 2026). The test's limit is 1.5 s on Linux and 10 s on
  Windows, as a guard against regressions; Beast's own time is not measured yet.
