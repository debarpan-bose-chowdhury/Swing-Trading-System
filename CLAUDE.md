# Swing-Trading-System

Batch-job pipeline for NSE data, signals and risk checks. Python 3.12, managed with `uv`. No database,
no server (except an optional stdlib HTTPS `/health`). Data is flat files under `app/data/` (git-ignored).
Full setup: `doc/LOCAL_SETUP.md`.

## Rules
- Run everything from the repo root (config/data paths are relative) with the venv active or via `uv run`.
- Stages are run as `python -m app.<package>.<stage>`. Use `--check` first (no network, no writes).
- Never read, print or commit `.env`. Never place orders: the broker client is read-only.
- Do not use `--force` without the user asking.
- Lint: `ruff check` (config in `pyproject.toml`) must pass.

## Layers (a strategy change stays in the first one)
- Strategy: `app/analyst/rankers.py` (one function per ranking, picked per regime by `selector.rankers` in `analyst.json`) and the strategy table in `analyst.json`.
- Selection: `app/analyst/selector.py` (universe, data gate, `pick` = ranked names and reserve). Regime: `app/analyst/regime.py` (classification only).
- Calendar: `app/market/tradingcal.py` (trading days, weekly rebalance date, monthly schedule, execution day), shared by analyst, risk and backtest.
- Risk: `app/risk/` reads only the targets file and its own `risk.json` (its trend test for tax deferral is `tax.deferral.trendDays`).

## Commands
- Tests: `uv run pytest` (offline; network is faked)
- Daily order: `app.metadata.data_source` -> `app.metadata.filter` -> `app.metadata.notifier` -> `app.market.updator` -> `app.risk.surveillance`
- Fridays: `app.analyst.signals` -> `app.risk.run` -> `app.risk.evaluate`
- One-time: `app.market.migrator` (slow, resumable). Quarterly: `app.market.archiver`, `app.metadata.cleaner`
- Optional: `app.analyst.ledger` (needs `ANGEL_*`), probes `app.analyst.probe --check-broker`, `app.risk.probe --check-nse`
- Replay: `app.analyst.signals --as-of YYYY-MM-DD` (read-only)

## Backtest (sibling `backtest/`, personal use, in progress)
- Design: `doc/Backtest_Engine_TDD.md`; history: `doc/Backtest_Implementation_Plan.md`. Check: `uv run --project backtest python -m backtest.run --check`. Tests: `uv run --project backtest pytest -c backtest/pyproject.toml`.
- Stages: `backtest.prep --check|--dividends|--scan`, `backtest.run --single|--compare [--overlay FILE] [--set risk.<path>=V|analyst.<path>=V] [--losses]` (--overlay deep-merges a partial backtest.json, e.g. `backtest/config/simple.json`, the simple design; --set edits one live key in memory, e.g. `--set risk.sizing.minNewOrderInr=3000`; --losses writes the trade-by-trade loss report) (`--no-auto-restart` keeps the live ladder: a flat-lock is never restarted; by default `ladder.autoRestart` in backtest.json simulates the owner's manual restart) (--compare [--workers N]: runs its 4 cases in parallel processes with a progress line per 5% and an ETA; today's names vs point-in-time, with 0/50/100% write-off of names that stop trading), `backtest.parity --check|--targets|--signals` (read-only parity of the backtest with the live app on your data: targets vs `app.analyst.signals --as-of` and stored live files; stored live signals vs the backtest's regime/rebalance rule/caps), `backtest.surv_proxy --snapshot|--calibrate`, `backtest.bhav --check|--probe|--download|--build|--crosscheck|--summary|--universe-stats` (NSE bhavcopy; needs a passed `--probe` on a machine that can reach NSE). `backtest.universe --links|--probe-symbolchange|--validate-adjust|--tune-adjust|--build-pit` (point-in-time universe groundwork). `backtest.run --compare backtest/config/ablate/*.json` (switch one layer off at a time), `backtest.xcheck` (independent accounting and a plain momentum baseline).
- Reads `app/` and `app/data/` only; never writes them. Not copied into any Docker image.

## Exit codes
0 ok, 1 failed, 2 busy (run lock), 3 gate not met (run the upstream stage first).

## Outputs
`app/data/health.json`, `app/data/market/status.json`, `app/data/analyst/targets/targets_<date>.json`,
`app/data/risk/signals/signals_<asOf>.json`.

## Gotchas
- `analyst.json` ships with `"placeholders": true`; signals refuses to run until set false and capital is set.
- `risk.json` surveillance sources are placeholders until filled via `app.risk.probe --check-nse`; buys are blocked as `NO_SURVEILLANCE_DATA`.
- `cash_flows.csv` needs an `OPENING` row. Unset SMTP just skips email.
