# Swing-Trading-System

Batch-job pipeline for NSE data, signals and risk checks. Python 3.12 or later, managed with `uv`. No server (except an optional
stdlib HTTPS `/health`, `python -m health serve`). Market data is one DuckDB file in `MARKETDATA_HOME` (outside the repo); the Engine's output (signals, the
strategies' memory, reports, logs) is flat files in `ENGINE_HOME` (outside the repo). The portfolio record (fills, lots, cash, NAV) is one SQLite file in `PORTFOLIO_HOME`
(outside the repo). The risk manager's limits (`account.json`), the strategies' settings files and its record (`risk.sqlite`) are
in `RISK_HOME` (outside the repo). Strategies are written on the Strategy SDK and live in `STRATEGY_HOME` (outside the repo).
Full setup: `doc/LOCAL_SETUP.md`.

## Rules
- Run everything from the repo root (config/data paths are relative) with the venv active or via `uv run`.
- The Engine's stages run as `python -m app run|surveillance|evaluate`. Use `--check` first (no network, no writes).
- Never read, print or commit `.env`. Never place orders: the broker client is read-only.
- Do not use `--force` without the user asking.
- Lint: `uv run ruff check` (config in `pyproject.toml`) must pass.
- Conventions for code, tests and docs: `doc/CONVENTIONS.md`.

## Layers (a change to a strategy stays in its folder in STRATEGY_HOME)
- Strategy: a Strategy SDK class (`strategy_sdk/`) with ten required sections; ranking, timing and exits are the strategy's own. The sample, `examples/momentum_rotation` (settings `regime_weekly` and `vol_adjusted_monthly`), is the worked example, not part of the SDK.
- Calendar: `marketdata/core/calendar.py` (trading days, `add_sessions`, `sessions_between`, weekly rebalance date, monthly schedule, execution day), read through `app/adapters/market.py` by the live stage, and by the backtest.
- Cap buckets: Large, Mid and Small cap rules in `marketdata/config.json` `liveBuckets`; the Engine, the risk manager and the backtest ask `marketdata.api` for them (`live_bucket_rules`, `universe("live")`).
- Market data: only `marketdata/` fetches it; the app reads it through `app/adapters/market.py`, the backtest and HPO through `backtest/data.py`; a strategy only through its context (`app/adapters/market_port.py`, `backtest/engine/sdk_strategy.py`).
- Costs: one cost model, `portfolio/core/charges.py`, with its rates in `portfolio/config/costs.json`; the Engine and the backtest ask `portfolio.api.cost_model`.
- Settings: each in one place (`tests/test_one_place.py`). A strategy's in its settings file (`{"strategy": NAME, "params": {...}}`, checked against its declared `params`; the live run reads the copy accepted in `RISK_HOME`, a backtest or HPO try the file in the strategy's `settings/` folder); the account's limits in `account.json`; the Engine's (placeholders, gate, shadow, signals, lock, mail) in `app/config/engine.json`; the figures' conventions, the dated tax schedule, the pass rule and the overfitting limits in `evaluator/config.json` (the Evaluator's).

## Commands
- Tests: `uv run pytest tests/app` (offline; network is faked; add `-m "not slow"` for a quick loop). Every `uv run` command here is the same in cmd and bash; run it from the repo root.
- Whole-system regression (every suite CI runs, one coverage figure per package, each held to 95%; run before a PR): `uv run --frozen --no-sync python -m tests.regression [--out FOLDER]`. Exit 1 names a failed suite or a package below the floor; the missing lines are listed in the file it prints.
- Daily order: `portfolio sync --scheduled` 16:30 (its own task; every 30 minutes until 23:30, once more at 23:58, at start-up and at log-on) -> `marketdata update` 20:30 (catch-up every 30 minutes until 23:30, at start-up and at log-on) -> `python -m app surveillance` (needs the update's lists; scheduled 20:15 with hourly retries until 22:15, so the 20:15 try waits and the 21:15 or 22:15 try reports) -> `python -m app run` 21:45 (each strategy the account names decides on its own schedule, the risk manager reviews, the signal files and the day's HTML page are written) -> `python -m app evaluate` 22:30 (the three are the Engine's own tasks: `python -m app schedule --install`) -> Deba places the orders by hand at the next open, the risk manager's `RISK_*` sells included
- Optional: `portfolio probe` (the broker's field names, never values)

## Engine (`app/`, runs the day for the account's live and paper strategies under the risk manager)
- Docs: `doc/app/guide.md`, `doc/app/architecture.md`, `doc/app/adr/`. Its own environment (`uv sync --project app`); its three scheduled tasks run `app\.venv`'s python.
- Commands: `python -m app run [--check] [--force] | surveillance | evaluate | check | status [--json] | schedule --install|--show|--remove | health [--json] [--ci] [--dry-run]` (`health`: its own health in the health contract). Tests: `uv run pytest tests/app`, or `uv run --project app pytest -c app/pyproject.toml tests/app`.
- `ENGINE_HOME` (no default; outside OneDrive and outside the repo) holds `signals/`, the shadow's and paper portfolios' folders, `reports/`, `backup/`, `risk_status.json`, the run lock and `logs/`.
- The Engine runs the day only: each strategy decides on its own schedule (the SDK), the risk manager reviews, the portfolio record simulates the shadow and paper fills. `app/core/` imports only the standard library; the Engine asks the other layers only through their `api.py` (`tests/app/test_boundary.py`).
- A strategy's code runs only in its own process: an allowlisted environment (no secret, no `*_HOME`), a memory cap, a capped pipe and, on Windows, the low integrity level (it can read but not write the user's files).

## Market data (sibling `marketdata/`, owns every price, action, list and calendar)
- Docs: `doc/marketdata/guide.md`, `doc/marketdata/architecture.md`, `doc/marketdata/adr/`. Install: `uv sync --project marketdata`.
- Commands: `uv run --project marketdata python -m marketdata update [--scheduled] | backfill [--from D] [--to D] | check | status [--json] | verify | import-tri FILE | recheck-actions [--apply] | add-action SYMBOL DAY KIND [SIZE] [--confirm] | schedule --install|--show|--remove | clear-refusal smartapi | health [--json] [--ci] [--dry-run]`. Tests: `uv run --project marketdata pytest -c marketdata/pyproject.toml tests/marketdata -q`.
- A split only the prices show, and a large move of a liquid stock, are checked with `news/` before anything is stored (marketdata ADR 0007).
- `marketdata/` imports nothing from `app/`, `backtest/` or `hpo/`; `marketdata/core/` imports only the standard library, pandas, numpy and `marketdata.core` (`tests/marketdata/test_boundary.py`). DuckDB code stays in `marketdata/storage/` (`duckdb_store.py`, `migrations.py`).
- Secrets (`ANGEL_*`, `SMTP_USER`, `SMTP_PASSWORD`) come from the environment or the git-ignored `marketdata/credentials.env`. Never read, print or commit that file; never log or store a secret.
- SmartAPI is read only: never call an order, GTT or portfolio endpoint.
- `MARKETDATA_HOME` must be outside OneDrive and outside the repo (the store refuses a home inside the repo).
- Never run `verify` or `backfill` while the scheduled update may run (20:30-23:30, and for a few minutes after start-up or log-on): both hold the writer lock.

## News (sibling `news/`, says whether a price move was a split, bonus, demerger, crash or rally)
- Docs: `doc/news/guide.md`, `doc/news/architecture.md`, `doc/news/adr/`. Its own environment (`uv sync --project news`, ADR 0002); market data's imports it.
- Commands: `uv run --project news python -m news verify SYMBOL DAY K [--name NAME] | check` (K: close before / price on the day; exit 0 confirmed, 3 not). Tests: `uv run --project news pytest -c news/pyproject.toml tests/news`.
- `news/` imports only the standard library and `requests`, `news/core/` only the standard library (`tests/news/test_boundary.py`); it stores nothing and never gives a ratio. Only `marketdata/services/` calls it, through `news.api`.

## Portfolio (sibling `portfolio/`, the one record of fills, lots, cash, corporate actions, P&L, NAV and open orders)
- Docs: `doc/portfolio/guide.md`, `doc/portfolio/architecture.md`, `doc/portfolio/adr/`. Its own environment (`uv sync --project portfolio`, ADR 0011); the app's still imports it.
- Commands (its own environment; the root one works too, and the scheduled task runs `portfolio\.venv`'s python): `uv run --project portfolio python -m portfolio sync [--force] [--scheduled] | schedule --install|--show|--remove [--at HH:MM] | status [--json] | verify | export | check | probe`. `sync` needs `ANGEL_*` and mails its lines to its config's `mail` block; the seed and cash-flow files are in `PORTFOLIO_HOME` (your money data stays out of the repository); `--scheduled` reports busy, not ready and before `syncAfter` as 0. Tests: `uv run --project portfolio pytest -c portfolio/pyproject.toml tests/portfolio`. End-to-end on Beast (real account, read-only; a test home of its own): `.venv\Scripts\python.exe -m tests.portfolio_e2e`, then `--continue` on the next trading days (guide §8).
- `portfolio/` imports nothing from `app/` and only `marketdata.api` from market data; `portfolio/core/` only the standard library (`tests/portfolio/test_boundary.py`); `app/`, `backtest/` and `hpo/` use `portfolio.api`, its adapters, `portfolio.sim` and the core only (`test_layers`); the Engine uses `portfolio.api` only (`tests/app/test_boundary.py`) and meets it in `app.adapters.record`.
- Every instrument is recorded (ADR 0012): delivery shares by NSE symbol (BSE fills merge), `INTRADAY:<symbol>` and `<exchange>:<tradingsymbol>` contracts in the own part only, which may go short; NSE delivery charges come from the costsFile, every other segment from `segmentCosts` (Angel One's published rates).
- Go-live dates (ADR 0013): `Portfolio.go_live(strategy, version, day, run)` records a change of the live strategy (the live run calls it from the accepted account.json); `status` shows it.
- The record is append-only: never edit `portfolio.sqlite` by hand (`verify` catches it and every write is refused until it verifies). `PORTFOLIO_HOME` must be outside OneDrive and outside the repo.
- The broker client (`portfolio/adapters/angelone.py`) is read only: never add an order, GTT or portfolio-write route.

## Risk manager (sibling `risk/`, reviews every order of every strategy against the accepted `account.json`)
- Docs: `doc/risk/guide.md`, `doc/risk/architecture.md`, `doc/risk/adr/`. Its own environment (`uv sync --project risk`, ADR 0009); the app's still imports it.
- Commands: `uv run --project risk python -m risk accept | status [--json] | verify | check | show-limits [--portfolio NAME] | health [--json] [--ci] [--dry-run]`. Tests: `uv run --project risk pytest -c risk/pyproject.toml tests/risk`.
- `RISK_HOME` (no default; outside OneDrive and outside the repo) holds `account.json`, `values/<settings>.json` and `risk.sqlite`. Never write `account.json` or a values file from code, and never accept for Deba: `accept` asks him to type yes. `accept` also records the code fingerprint of every strategy the account names. A changed file or strategy folder is used only after `accept`; until then `python -m app run` stops (exit 1; the live digest says `ACCOUNT_NOT_ACCEPTED`).
- No strategy rule in `risk/` (ADR 0001); no account limit in a strategy or its values file (`tests/test_one_place.py`). `risk/core/` imports only the standard library; `risk/` imports nothing from `app/`, `backtest/` or `hpo/`, and `portfolio.api` / `marketdata.api` only in `risk/adapters/`; no strategy imports `risk` (`tests/risk/test_boundary.py`).
- The record is append-only: never edit `risk.sqlite` by hand (`verify` catches it and every write and live run is refused until it verifies).

## Strategy SDK (sibling `strategy_sdk/`, runs any strategy for the daily run, backtests and HPO)
- Docs: `doc/strategy_sdk/guide.md`, `doc/strategy_sdk/architecture.md`, `doc/strategy_sdk/tutorial.md`, `doc/strategy_sdk/examples.md`, `doc/strategy_sdk/adr/`. Its own environment (`uv sync --project strategy_sdk`).
- Commands: `uv run --project strategy_sdk python -m strategy_sdk list | check NAME [--settings FILE] | fingerprint NAME | new NAME`. Tests: `uv run --project strategy_sdk pytest -c strategy_sdk/pyproject.toml tests/strategy_sdk`; the sample's: `uv run --project backtest pytest -c backtest/pyproject.toml tests/examples`.
- `STRATEGY_HOME` (no default; outside OneDrive and outside the repo) holds one folder per strategy and `_state/` (each portfolio's strategy memory, written by the daily run). Never put a strategy into the repo; never edit `_state/` by hand.
- `strategy_sdk/` imports nothing from `app/`, `backtest/`, `hpo/`, `risk/`, the portfolio or market data; `strategy_sdk/core/` only the standard library, numpy and pandas; callers use `strategy_sdk.api`; no strategy imports `risk` (`tests/app/test_conventions.py`, `tests/risk/test_boundary.py`).
- A strategy never computes NAV or holds an account limit: the portfolio and the risk manager own them. Pass or fail is the backtest's evaluation and the HPO gate, never the SDK's.

## Backtest (sibling `backtest/`, personal use, in progress)
- Docs: `doc/backtest/guide.md` (how to run), `doc/backtest/architecture.md` (arc42), `doc/backtest/adr/`; history: `doc/backtest/history.md`. Check: `uv run --project backtest python -m backtest.run --check`. Tests: `uv run --project backtest pytest -c backtest/pyproject.toml tests/backtest`.
- Engine: `backtest/engine/` (event-driven daily loop; it runs Strategy SDK strategies only, through `backtest/engine/sdk_strategy.py`; its order types in `backtest/engine/orders.py`); the strategy and its settings file: `strategy` in `backtest/config/backtest.json` (default `momentum_rotation` on `regime_weekly`). Config `backtest/config/backtest.json`; realism models off by default.
- Run: `backtest.run [--overlay FILE ...] [--set params.<name>=V|costs.<path>=V ...] [--strategy NAME] [--settings NAME|FILE] [--account FILE] [--start D] [--end D] [--losses]` -> `backtest/data/runs/run_*.json` and `.html` (--overlay deep-merges a partial backtest.json, stacked in order, e.g. `backtest/config/vol_adjusted_monthly.json`; --set edits one of the strategy's settings in memory, e.g. `--set params.risk_per_position=0.01`; --settings picks the strategy's settings file; --account reviews every order against that account.json copy, default `backtest/config/accounts/default.json`; backtest keys change only through an overlay; --losses writes the trade-by-trade loss report). `--compare [OVERLAY ...] [--workers N]`: one case per overlay in parallel processes (default `backtest/config/compare/` pit_0, pit_50, pit_100, today; e.g. `--compare backtest/config/ablate` switches one layer off at a time: a folder means its `*.json` files, sorted; a wildcard is refused, as cmd does not expand it). `--strategy NAME` that changes the class runs under the label NAME, not an overlay's `strategy.label`.
- Holdout: the last 730 days are locked; a run without `--open-holdout` ends the day before `backtest/holdout.json`'s start. `--open-holdout` is recorded in that file (commit it); a second opening for a strategy needs `--reopen-holdout "<reason>"`. Never open the holdout unless Deba asks.
- Data: prices, dividends, the point-in-time universe and the Nifty 50 TRI come from the market data store (`marketdata import-tri FILE` stores the TRI). Stages: `backtest.checks --check|--scan` (store there; calendar check and anomaly scan), `backtest.surv_proxy --snapshot|--calibrate`, `backtest.xcheck` (independent accounting and a plain momentum baseline, stops at the holdout start), `backtest.bench` (offline speed benchmark).
- Reads `STRATEGY_HOME` and the market data store only, and asks the Evaluator (`evaluator.api`) for every figure, the tax and the verdict; imports nothing of `app/`. Not copied into any Docker image.

## Evaluator (sibling `evaluator/`, every figure, the tax estimate and the verdict of a strategy's results)
- Docs: `doc/evaluator/guide.md`, `doc/evaluator/architecture.md`, `doc/evaluator/adr/`. Its own environment (`uv sync --project evaluator`).
- Commands: `uv run --project evaluator python -m evaluator check | health [--json] [--ci] [--dry-run]`. Tests: `uv run --project evaluator pytest -c evaluator/pyproject.toml tests/evaluator`.
- Owns the statistics, the rolling windows and pass rule, the one tax rule (STT added back) and post-tax curve, and HPO's four overfitting checks; settings in `evaluator/config.json` (overlay `EVALUATOR_CONFIG`). The Engine's evaluate stage, the backtest and HPO ask `evaluator.api`; the holdout's lock stays the backtest's.
- `evaluator/core/` imports only the standard library, numpy and pandas; only `evaluator/adapters/portfolio.py` asks another layer (`portfolio.api`, for the FIFO lots, the holding rule and the STT rate); it writes no file (`tests/evaluator/test_boundary.py`).

## HPO (sibling `hpo/`, tunes a strategy's settings on the backtest engine)
- Docs: `doc/hpo/architecture.md`, `doc/hpo/adr/`, `doc/hpo/guide.md`. Install: `uv sync --project hpo`.
- Commands: `uv run --project hpo python -m hpo.run --check STUDY | run STUDY | resume STUDY | gate STUDY | report STUDY | seed-ledger` (STUDY: a name in `hpo/studies/` or a path). Tests: `uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo`.
- `hpo/core/` imports only the standard library, numpy, pandas and optuna (`tests/hpo/test_boundary.py`); repo code goes in `hpo/adapters/`. The four overfitting checks and their limits are the Evaluator's (`hpo/adapters/evaluator.py` asks `evaluator.api.overfitting`).
- A study's `engine` (default `swing`) picks its adapter from `ENGINES` in `hpo/engines.py`; a new engine is an adapter module with an `ENGINE` object and one line there (guide §14).
- Never open or pin the holdout from HPO: it only prints the `backtest.run --open-holdout` command for the user to run.
- Never edit `hpo/tries.json` by hand: it is the lifetime try ledger, it only grows, and it is committed. Writes go only to `hpo/data/` (git-ignored) and `hpo/tries.json`.

## Health (sibling `health/`, one verdict on every layer's health)
- Docs: `doc/health/guide.md`, `doc/health/architecture.md`, `doc/health/adr/`. Its own environment (`uv sync --project health`; standard library only).
- Commands: `uv run --project health python -m health [--dry-run] [--ci] [--json] [--only LAYER] | check | serve`. It runs each layer's own `python -m <layer> health --json` (`app` for the Engine) in that layer's own environment (`<layer>\.venv`, made with `uv sync --project <layer>`), with a time limit, and adds the machine's disk. By hand only on Beast; CI's `health` job runs `--ci --dry-run` and its verdict passes or fails the pipeline. `serve` is the HTTPS `/health` (`TLS_CERTFILE`, `TLS_KEYFILE`, `PORT`).
- Levels: ok, degraded (exit 0, named), failed (exit 1), unknown, could not tell (exit 3); the worst wins. Each layer's own command decides its checks; the health layer imports no layer and no layer imports it (`tests/health/test_boundary.py`, `test_layers`).
- A dry run writes only to a temporary folder, on a fixed sample in the repository; never the store, a record or a home. Tests: `uv run --project health pytest -c health/pyproject.toml tests/health`.

## Exit codes
Every command (the Engine's, the probes, risk, backtest, hpo, health) exits with one of these; the constants and this table's wording are in `app/cli.py` (`app.cli.TABLE`).

| Code | Meaning | Operator action |
|---|---|---|
| 0 | done, or nothing to do | none |
| 1 | failed, refused, invalid config, or a usage error | find the error (on stderr, in the stage's log or in its digest); fix what it names, then re-run by hand (a network failure may pass on a re-run) |
| 2 | busy: a live process holds the lock | another run holds the lock; the next repeat retries. If the message says to remove a file "if no run is going" (an old-format lock from before the PID-only format, or a take-over a crash cut short), delete that file once no run is going |
| 3 | gate not met: an upstream output or input is missing or not ready, or a statistical gate said no | not ready: the next repeat retries. The last scheduled attempt of live.run and report.evaluate exits 1 instead, naming what was not ready; a command without a last-attempt rule keeps exiting 3: fix the named upstream step. `hpo gate`'s own verdict: final, do not re-run |

`marketdata` exits with the same codes: 2 also when the market data writer lock is held; 3 also when the store is behind (run `marketdata update` first), when the history needs a backfill, or when there is no store yet (run the backfill the message names); `marketdata update --scheduled` reports 2 and 3 as 0.

Task Scheduler can't act on a code: stages retry through their repeat triggers. Scheduled tasks call `.venv\Scripts\python.exe -m <module>`, never `uv run`, which exits 1 or 2 on its own errors. Start in: the repo folder (the configs' paths are relative to it; Task Scheduler's default is `C:\Windows\System32`). The Engine's, the portfolio's and market data's tasks are installed by their own `schedule --install`.

## Outputs
`<MARKETDATA_HOME>/marketdata.duckdb` (state: `marketdata status`), `<MARKETDATA_HOME>/logs/marketdata_update_<date>.log`,
`<ENGINE_HOME>/signals/signals_<asOf>.json` (schema 3: the reviewed orders, verdicts, risk sells, limits, the accepted account version, and the session's plan, checks, per-stock trail, facts and step durations; the shadow's and each paper entry's in their own folders), `<ENGINE_HOME>/reports/report_<asOf>.html` (the day's page), `<RISK_HOME>/risk.sqlite`, `<STRATEGY_HOME>/_state/<portfolio>.json`.

## Gotchas
- The committed `engine.json` has `"placeholders": false` and example mail values (`"<set at deployment>"`), so the live run starts and the mail is skipped until the owner sets them; check it before a first live run. Only while it has `"placeholders": true` does the live run refuse to start.
- Until the store holds the day's surveillance lists, `python -m app surveillance` waits (exit 3) and buys are blocked as `NO_SURVEILLANCE_DATA`. Every ASM name sits under LT (the store keeps no ASM term).
- A source list whose order has not been chosen from `marketdata verify` is a placeholder (`"chosen": false`); `marketdata status` says so. Prices, indices and corporate actions are chosen (`"chosen": true`); the other lists are still placeholders.
- After a pull with a schema migration, run `marketdata update` once: every reader refuses the store until then.
- `cash_flows.csv` (in `PORTFOLIO_HOME`) needs an `OPENING` row. Unset SMTP just skips email.
