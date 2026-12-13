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
- Docs: `doc/backtest/guide.md` (how to run), `doc/backtest/architecture.md` (arc42), `doc/backtest/adr/`; history: `doc/backtest/history.md`. Check: `uv run --project backtest python -m backtest.run --check`. Tests: `uv run --project backtest pytest -c backtest/pyproject.toml`.
- Engine: `backtest/engine/` (event-driven daily loop); strategies: `app/strategy/` (protocol, registry, `live_rules` default). Config `backtest/config/backtest.json`; realism models off by default; `backtest/config/compat.json` is the old engine's behaviour.
- Run: `backtest.run [--overlay FILE ...] [--set risk.<path>=V|analyst.<path>=V ...] [--strategy NAME] [--start D] [--end D] [--losses]` -> `backtest/data/runs/run_*.json` and `.html` (--overlay deep-merges a partial backtest.json, stacked in order, e.g. `backtest/config/simple.json`; --set edits one live key in memory, e.g. `--set risk.sizing.minNewOrderInr=3000`; backtest keys change only through an overlay; --losses writes the trade-by-trade loss report). `--compare [OVERLAY ...] [--workers N]`: one case per overlay in parallel processes (default `backtest/config/compare/` pit_0, pit_50, pit_100, today; e.g. `--compare backtest/config/ablate/*.json` switches one layer off at a time). `--fixes [--end D] [--workers N]`: the per-fix table (compat, then each result-changing fix switched on alone, then the default; point-in-time, 0% write-off, one span, never opens the holdout) -> `backtest/data/runs/fixes_*.json`. `--strategy NAME` that changes the class runs under the label NAME, not an overlay's `strategy.label`.
- Holdout: the last 730 days are locked; a run without `--open-holdout` ends the day before `backtest/holdout.json`'s start. `--open-holdout` is recorded in that file (commit it); a second opening for a strategy needs `--reopen-holdout "<reason>"`. Never open the holdout unless Deba asks.
- Data stages: `backtest.prep --check|--dividends|--scan|--benchmark FILE` (Nifty 50 TRI CSV), `backtest.parity --check|--targets|--signals` (read-only parity with the live app's stored files), `backtest.surv_proxy --snapshot|--calibrate`, `backtest.bhav --check|--probe|--download|--build|--crosscheck|--summary|--universe-stats` (NSE bhavcopy; needs a passed `--probe` on a machine that can reach NSE), `backtest.universe --links|--probe-symbolchange|--validate-adjust|--tune-adjust|--build-pit` (point-in-time universe), `backtest.xcheck` (independent accounting and a plain momentum baseline, stops at the holdout start), `backtest.bench` (offline speed benchmark).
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
