# Swing-Trading-System

Batch-job pipeline for NSE data, signals and risk checks. Python 3.12 or later, managed with `uv`. No database,
no server (except an optional stdlib HTTPS `/health`). Data is flat files under `app/data/` (git-ignored).
Full setup: `doc/LOCAL_SETUP.md`.

## Rules
- Run everything from the repo root (config/data paths are relative) with the venv active or via `uv run`.
- Stages are run as `python -m app.<package>.<stage>`. Use `--check` first (no network, no writes).
- Never read, print or commit `.env`. Never place orders: the broker client is read-only.
- Do not use `--force` without the user asking.
- Lint: `uv run ruff check` (config in `pyproject.toml`) must pass.
- Conventions for code, tests and docs: `doc/CONVENTIONS.md`.

## Layers (a change to the live selection stays in the first one)
- Ranking: `app/analyst/rankers.py` (one function per ranking, picked per regime by `selector.rankers` in `analyst.json`) and the strategy table in `analyst.json`.
- Selection: `app/analyst/selector.py` (universe, data gate, `pick` = ranked names and reserve). Regime: `app/analyst/regime.py` (classification only).
- Calendar: `app/market/tradingcal.py` (trading days, weekly rebalance date, monthly schedule, execution day), shared by analyst, risk and backtest.
- Risk: `app/risk/` reads only the targets file and its own `risk.json` (its trend test for tax deferral is `tax.deferral.trendDays`).

## Commands
- Tests: `uv run pytest tests/app` (offline; network is faked; add `-m "not slow"` for a quick loop). Every `uv run` command here is the same in cmd and bash; run it from the repo root.
- Daily order: `app.metadata.data_source` -> `app.metadata.filter` -> `app.metadata.notifier` -> `app.market.updator` -> `app.risk.surveillance`
- Fridays: `app.analyst.signals` -> `app.risk.run` -> `app.risk.evaluate`
- One-time: `app.market.migrator` (slow, resumable). Quarterly: `app.market.archiver`, `app.metadata.cleaner`
- Optional: `app.analyst.ledger` (needs `ANGEL_*`), probes `app.analyst.probe --check-broker`, `app.risk.probe --check-nse`
- Replay: `app.analyst.signals --as-of YYYY-MM-DD` (read-only)

## Backtest (sibling `backtest/`, personal use, in progress)
- Docs: `doc/backtest/guide.md` (how to run), `doc/backtest/architecture.md` (arc42), `doc/backtest/adr/`; history: `doc/backtest/history.md`. Check: `uv run --project backtest python -m backtest.run --check`. Tests: `uv run --project backtest pytest -c backtest/pyproject.toml tests/backtest`.
- Engine: `backtest/engine/` (event-driven daily loop); strategies: `app/strategy/` (protocol, registry, `live_rules` default). Config `backtest/config/backtest.json`; realism models off by default; `backtest/config/compat.json` is the old engine's behaviour.
- Run: `backtest.run [--overlay FILE ...] [--set risk.<path>=V|analyst.<path>=V ...] [--strategy NAME] [--start D] [--end D] [--losses]` -> `backtest/data/runs/run_*.json` and `.html` (--overlay deep-merges a partial backtest.json, stacked in order, e.g. `backtest/config/simple.json`; --set edits one live key in memory, e.g. `--set risk.sizing.minNewOrderInr=3000`; backtest keys change only through an overlay; --losses writes the trade-by-trade loss report). `--compare [OVERLAY ...] [--workers N]`: one case per overlay in parallel processes (default `backtest/config/compare/` pit_0, pit_50, pit_100, today; e.g. `--compare backtest/config/ablate` switches one layer off at a time: a folder means its `*.json` files, sorted; a wildcard is refused, as cmd does not expand it). `--strategy NAME` that changes the class runs under the label NAME, not an overlay's `strategy.label`.
- Holdout: the last 730 days are locked; a run without `--open-holdout` ends the day before `backtest/holdout.json`'s start. `--open-holdout` is recorded in that file (commit it); a second opening for a strategy needs `--reopen-holdout "<reason>"`. Never open the holdout unless Deba asks.
- Data stages: `backtest.prep --check|--dividends|--scan|--benchmark FILE` (Nifty 50 TRI CSV), `backtest.parity --check|--targets|--signals` (read-only parity with the live app's stored files), `backtest.surv_proxy --snapshot|--calibrate`, `backtest.bhav --check|--probe|--download|--build|--crosscheck|--summary|--universe-stats` (NSE bhavcopy; needs a passed `--probe` on a machine that can reach NSE), `backtest.universe --links|--probe-symbolchange|--validate-adjust|--tune-adjust|--build-pit` (point-in-time universe), `backtest.xcheck` (independent accounting and a plain momentum baseline, stops at the holdout start), `backtest.bench` (offline speed benchmark).
- Reads `app/` and `app/data/` only; never writes them. Not copied into any Docker image.

## HPO (sibling `hpo/`, tunes a strategy's settings on the backtest engine)
- Docs: `doc/hpo/architecture.md`, `doc/hpo/adr/`, `doc/hpo/guide.md`. Install: `uv sync --project hpo`.
- Commands: `uv run --project hpo python -m hpo.run --check STUDY | run STUDY | resume STUDY | gate STUDY | report STUDY | seed-ledger` (STUDY: a name in `hpo/studies/` or a path). Tests: `uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo`.
- `hpo/core/` imports only the standard library, numpy, pandas and optuna (`tests/hpo/test_boundary.py`); repo code goes in `hpo/adapters/`.
- A study's `engine` (default `swing`) picks its adapter from `ENGINES` in `hpo/engines.py`; a new engine is an adapter module with an `ENGINE` object and one line there (guide §14).
- Never open or pin the holdout from HPO: it only prints the `backtest.run --open-holdout` command for the user to run.
- Never edit `hpo/tries.json` by hand: it is the lifetime try ledger, it only grows, and it is committed. Writes go only to `hpo/data/` (git-ignored) and `hpo/tries.json`.

## Exit codes
Every command (the app stages and probes, backtest, hpo) exits with one of these; the constants and this table's wording are in `app/cli.py` (`app.cli.TABLE`).

| Code | Meaning | Operator action |
|---|---|---|
| 0 | done, or nothing to do | none |
| 1 | failed, refused, invalid config, or a usage error | find the error (on stderr, in the stage's log or in its digest); fix what it names, then re-run by hand (a network failure may pass on a re-run) |
| 2 | busy: a live process holds the lock | another run holds the lock; the next repeat retries. If the message says to remove a file "if no run is going" (an old-format lock from before the PID-only format, or a take-over a crash cut short), delete that file once no run is going |
| 3 | gate not met: an upstream output or input is missing or not ready, or a statistical gate said no | not ready: the next repeat retries. The last scheduled attempt of signals, risk.run and risk.evaluate exits 1 instead, naming what was not ready; a command without a last-attempt rule keeps exiting 3: fix the named upstream step. `hpo gate`'s own verdict: final, do not re-run |

Task Scheduler can't act on a code: stages retry through their repeat triggers. Scheduled tasks call `.venv\Scripts\python.exe -m <module>`, never `uv run`, which exits 1 or 2 on its own errors. Start in: the repo folder (the configs' paths and the log folder are relative to it; Task Scheduler's default is `C:\Windows\System32`).

## Outputs
`app/data/health.json`, `app/data/market/status.json`, `app/data/analyst/targets/targets_<date>.json`,
`app/data/risk/signals/signals_<asOf>.json`.

## Gotchas
- `analyst.json` and `risk.json` hold the owner's live values (capital, limits, surveillance sources); check them before a first live run. While either file has `"placeholders": true`, signals (and risk run) refuse to start.
- A surveillance list that cannot be fetched (sources in `risk.json`, checked with `app.risk.probe --check-nse`) blocks new buys as `NO_SURVEILLANCE_DATA`; exits still work.
- `cash_flows.csv` needs an `OPENING` row. Unset SMTP just skips email.
