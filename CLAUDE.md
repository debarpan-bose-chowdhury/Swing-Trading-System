# Swing-Trading-System

Batch-job pipeline for NSE data, signals and risk checks. Python 3.12 or later, managed with `uv`. No server (except an optional
stdlib HTTPS `/health`). Market data is one DuckDB file in `MARKETDATA_HOME` (outside the repo); the Analyst's and the live
stage's output is flat files under `app/data/` (git-ignored). The portfolio record (fills, lots, cash, NAV) is one SQLite file in
`PORTFOLIO_HOME` (outside the repo). The risk manager's limits (`account.json`), the strategies' values files and its record
(`risk.sqlite`) are in `RISK_HOME` (outside the repo).
Full setup: `doc/LOCAL_SETUP.md`.

## Rules
- Run everything from the repo root (config/data paths are relative) with the venv active or via `uv run`.
- Stages are run as `python -m app.<package>.<stage>`. Use `--check` first (no network, no writes).
- Never read, print or commit `.env`. Never place orders: the broker client is read-only.
- Do not use `--force` without the user asking.
- Lint: `uv run ruff check` (config in `pyproject.toml`) must pass.
- Conventions for code, tests and docs: `doc/CONVENTIONS.md`.

## Layers (a change to the live selection stays in the first one)
- Ranking: `app/analyst/rankers.py` (one function per ranking, picked per regime by `selector.rankers` in the strategy's values file) and the strategy table there (`strategies`).
- Selection: `app/analyst/selector.py` (universe, data gate, `pick` = ranked names and reserve). Regime: `app/analyst/regime.py` (classification only).
- Calendar: `marketdata/core/calendar.py` (trading days, weekly rebalance date, monthly schedule, execution day), read through `app/shared/market.py` by the Analyst and the live stage, and by the backtest.
- Market data: only `marketdata/` fetches it; the app reads it through `app/shared/market.py`, the backtest and HPO through `backtest/data.py`.
- Settings: each in one place (`tests/test_one_place.py`). A strategy's in its values file (exactly its `STRATEGY_KEYS`; the live run and `app.analyst.signals` read the copy accepted in `RISK_HOME`, a backtest or HPO try `app/strategy/live_rules/values.json`), built into its configs by `app/strategy/configs.py`; the account's limits in `account.json`; the live stage's in `app/config/live.json`; the Analyst's own and the shared folders, lock and mail in `app/config/analyst.json`.

## Commands
- Tests: `uv run pytest tests/app` (offline; network is faked; add `-m "not slow"` for a quick loop). Every `uv run` command here is the same in cmd and bash; run it from the repo root.
- Daily order: `portfolio sync --scheduled` 16:30 (its own task; every 30 minutes until 23:30, once more at 23:58, at start-up and at log-on) -> `marketdata update` 20:30 (catch-up every 30 minutes until 23:30, at start-up and at log-on) -> `app.live.surveillance` (needs the update's lists; scheduled 20:15 with hourly retries until 22:15, so the 20:15 try waits and the 21:15 or 22:15 try reports) -> (Fridays) `app.analyst.signals` 21:30 -> `app.live.run` 21:45 (the strategy decides, the risk manager reviews, the signal file is written) -> `app.report.evaluate` 22:30 -> Deba places the orders by hand at the next open, the risk manager's `RISK_*` sells included
- Optional: probes `app.analyst.probe --check-broker`, `app.live.probe --check-nse` (diagnostic only: the lists come from the store)
- Replay: `app.analyst.signals --as-of YYYY-MM-DD` (read-only)

## Market data (sibling `marketdata/`, owns every price, action, list and calendar)
- Docs: `doc/marketdata/guide.md`, `doc/marketdata/architecture.md`, `doc/marketdata/adr/`. Install: `uv sync --project marketdata`.
- Commands: `uv run --project marketdata python -m marketdata update [--scheduled] | backfill [--from D] [--to D] | check | status [--json] | verify | import-tri FILE | schedule --install|--show|--remove | clear-refusal smartapi`. Tests: `uv run --project marketdata pytest -c marketdata/pyproject.toml tests/marketdata -q`.
- `marketdata/` imports nothing from `app/`, `backtest/` or `hpo/`; `marketdata/core/` imports only the standard library, pandas, numpy and `marketdata.core` (`tests/marketdata/test_boundary.py`). DuckDB code stays in `marketdata/storage/` (`duckdb_store.py`, `migrations.py`).
- Secrets (`ANGEL_*`, `SMTP_USER`, `SMTP_PASSWORD`) come from the environment or the git-ignored `marketdata/credentials.env`. Never read, print or commit that file; never log or store a secret.
- SmartAPI is read only: never call an order, GTT or portfolio endpoint.
- `MARKETDATA_HOME` must be outside OneDrive and outside the repo (the store refuses a home inside the repo).
- Never run `verify` or `backfill` while the scheduled update may run (20:30-23:30, and for a few minutes after start-up or log-on): both hold the writer lock.

## Portfolio (sibling `portfolio/`, the one record of fills, lots, cash, corporate actions, P&L, NAV and open orders)
- Docs: `doc/portfolio/guide.md`, `doc/portfolio/architecture.md`, `doc/portfolio/adr/`. Its own environment (`uv sync --project portfolio`, ADR 0011); the app's still imports it.
- Commands (its own environment; the root one works too, and the scheduled task runs `portfolio\.venv`'s python): `uv run --project portfolio python -m portfolio sync [--force] [--scheduled] | schedule --install|--show|--remove [--at HH:MM] | status [--json] | verify | export | check`. `sync` needs `ANGEL_*` and mails its lines to `app/config/analyst.json`'s mail block; `--scheduled` reports busy, not ready and before `syncAfter` as 0. Tests: `uv run --project portfolio pytest -c portfolio/pyproject.toml tests/portfolio`. End-to-end on Beast (real account, read-only; a test home of its own): `.venv\Scripts\python.exe -m tests.portfolio_e2e`, then `--continue` on the next trading days (guide §8).
- `portfolio/` imports nothing from `app/` and only `marketdata.api` from market data; `portfolio/core/` only the standard library (`tests/portfolio/test_boundary.py`); `app/`, `backtest/` and `hpo/` use `portfolio.api`, its adapters, `portfolio.sim` and the core only (`test_layers`); the live app meets it in `app.shared.record`.
- Every instrument is recorded (ADR 0012): delivery shares by NSE symbol (BSE fills merge), `INTRADAY:<symbol>` and `<exchange>:<tradingsymbol>` contracts in the own part only, which may go short; NSE delivery charges come from the costsFile, every other segment from `segmentCosts` (Angel One's published rates).
- Go-live dates (ADR 0013): `Portfolio.go_live(strategy, version, day, run)` records a change of the live strategy (the live run calls it from the accepted account.json); `status` shows it.
- The record is append-only: never edit `portfolio.sqlite` by hand (`verify` catches it and every write is refused until it verifies). `PORTFOLIO_HOME` must be outside OneDrive and outside the repo.
- The broker client (`portfolio/adapters/angelone.py`) is read only: never add an order, GTT or portfolio-write route.

## Risk manager (sibling `risk/`, reviews every order of every strategy against the accepted `account.json`)
- Docs: `doc/risk/guide.md`, `doc/risk/architecture.md`, `doc/risk/adr/`; the strategy's own rules: `doc/strategy/live_rules.md`. Its own environment (`uv sync --project risk`, ADR 0009); the app's still imports it.
- Commands: `uv run --project risk python -m risk accept | status [--json] | verify | check | show-limits [--portfolio NAME]`. Tests: `uv run --project risk pytest -c risk/pyproject.toml tests/risk`.
- `RISK_HOME` (no default; outside OneDrive and outside the repo) holds `account.json`, `values/<strategy>.json` and `risk.sqlite`. Never write `account.json` or a values file from code, and never accept for Deba: `accept` asks him to type yes. A changed file is used only after `accept`; until then `app.live.run` and `app.analyst.signals` stop (exit 1; the live digest says `ACCOUNT_NOT_ACCEPTED`).
- No strategy rule in `risk/` (ADR 0001); no account limit in a strategy or its values file (`tests/test_one_place.py`). `risk/core/` imports only the standard library; `risk/` imports nothing from `app/`, `backtest/` or `hpo/`, and `portfolio.api` / `marketdata.api` only in `risk/adapters/`; no strategy imports `risk` (`tests/risk/test_boundary.py`).
- The record is append-only: never edit `risk.sqlite` by hand (`verify` catches it and every write and live run is refused until it verifies).

## Backtest (sibling `backtest/`, personal use, in progress)
- Docs: `doc/backtest/guide.md` (how to run), `doc/backtest/architecture.md` (arc42), `doc/backtest/adr/`; history: `doc/backtest/history.md`. Check: `uv run --project backtest python -m backtest.run --check`. Tests: `uv run --project backtest pytest -c backtest/pyproject.toml tests/backtest`.
- Engine: `backtest/engine/` (event-driven daily loop); strategies: `app/strategy/` (protocol, registry, `live_rules` default). Config `backtest/config/backtest.json`; realism models off by default; `backtest/config/compat.json` is the old engine's behaviour.
- Run: `backtest.run [--overlay FILE ...] [--set risk.<path>=V|analyst.<path>=V ...] [--strategy NAME] [--account FILE] [--start D] [--end D] [--losses]` -> `backtest/data/runs/run_*.json` and `.html` (--overlay deep-merges a partial backtest.json, stacked in order, e.g. `backtest/config/simple.json`; --set edits one of the strategy's settings in memory, e.g. `--set risk.sizing.riskPerPositionPct=0.01`; --account reviews every order against that account.json copy, default `backtest/config/accounts/default.json`; backtest keys change only through an overlay; --losses writes the trade-by-trade loss report). `--compare [OVERLAY ...] [--workers N]`: one case per overlay in parallel processes (default `backtest/config/compare/` pit_0, pit_50, pit_100, today; e.g. `--compare backtest/config/ablate` switches one layer off at a time: a folder means its `*.json` files, sorted; a wildcard is refused, as cmd does not expand it). `--strategy NAME` that changes the class runs under the label NAME, not an overlay's `strategy.label`.
- Holdout: the last 730 days are locked; a run without `--open-holdout` ends the day before `backtest/holdout.json`'s start. `--open-holdout` is recorded in that file (commit it); a second opening for a strategy needs `--reopen-holdout "<reason>"`. Never open the holdout unless Deba asks.
- Data: prices, dividends, the point-in-time universe and the Nifty 50 TRI come from the market data store (`marketdata import-tri FILE` stores the TRI). Stages: `backtest.checks --check|--scan` (store there; calendar check and anomaly scan), `backtest.parity --check|--targets|--signals` (read-only parity with the live app's stored files), `backtest.surv_proxy --snapshot|--calibrate`, `backtest.xcheck` (independent accounting and a plain momentum baseline, stops at the holdout start), `backtest.bench` (offline speed benchmark).
- Reads `app/`, `app/data/` and the market data store only; never writes them. Not copied into any Docker image.

## HPO (sibling `hpo/`, tunes a strategy's settings on the backtest engine)
- Docs: `doc/hpo/architecture.md`, `doc/hpo/adr/`, `doc/hpo/guide.md`. Install: `uv sync --project hpo`.
- Commands: `uv run --project hpo python -m hpo.run --check STUDY | run STUDY | resume STUDY | gate STUDY | report STUDY | seed-ledger` (STUDY: a name in `hpo/studies/` or a path). Tests: `uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo`.
- `hpo/core/` imports only the standard library, numpy, pandas and optuna (`tests/hpo/test_boundary.py`); repo code goes in `hpo/adapters/`.
- A study's `engine` (default `swing`) picks its adapter from `ENGINES` in `hpo/engines.py`; a new engine is an adapter module with an `ENGINE` object and one line there (guide §14).
- Never open or pin the holdout from HPO: it only prints the `backtest.run --open-holdout` command for the user to run.
- Never edit `hpo/tries.json` by hand: it is the lifetime try ledger, it only grows, and it is committed. Writes go only to `hpo/data/` (git-ignored) and `hpo/tries.json`.

## Exit codes
Every command (the app stages and probes, risk, backtest, hpo) exits with one of these; the constants and this table's wording are in `app/cli.py` (`app.cli.TABLE`).

| Code | Meaning | Operator action |
|---|---|---|
| 0 | done, or nothing to do | none |
| 1 | failed, refused, invalid config, or a usage error | find the error (on stderr, in the stage's log or in its digest); fix what it names, then re-run by hand (a network failure may pass on a re-run) |
| 2 | busy: a live process holds the lock | another run holds the lock; the next repeat retries. If the message says to remove a file "if no run is going" (an old-format lock from before the PID-only format, or a take-over a crash cut short), delete that file once no run is going |
| 3 | gate not met: an upstream output or input is missing or not ready, or a statistical gate said no | not ready: the next repeat retries. The last scheduled attempt of signals, live.run and report.evaluate exits 1 instead, naming what was not ready; a command without a last-attempt rule keeps exiting 3: fix the named upstream step. `hpo gate`'s own verdict: final, do not re-run |

`marketdata` exits with the same codes: 2 also when the market data writer lock is held; 3 also when the store is behind (run `marketdata update` first), when the history needs a backfill, or when there is no store yet (run the backfill the message names); `marketdata update --scheduled` reports 2 and 3 as 0.

Task Scheduler can't act on a code: stages retry through their repeat triggers. Scheduled tasks call `.venv\Scripts\python.exe -m <module>`, never `uv run`, which exits 1 or 2 on its own errors. Start in: the repo folder (the configs' paths and the log folder are relative to it; Task Scheduler's default is `C:\Windows\System32`).

## Outputs
`<MARKETDATA_HOME>/marketdata.duckdb` (state: `marketdata status`), `<MARKETDATA_HOME>/logs/marketdata_update_<date>.log`,
`app/data/analyst/targets/targets_<date>.json`, `app/data/risk/signals/signals_<asOf>.json` (schema 2: the reviewed orders, verdicts, risk sells, limits and the accepted account version), `<RISK_HOME>/risk.sqlite`.

## Gotchas
- `analyst.json` holds the owner's deployment values (mail); check it before a first live run. While it has `"placeholders": true`, signals and the live run refuse to start.
- Until the store holds the day's surveillance lists, `app.live.surveillance` waits (exit 3) and buys are blocked as `NO_SURVEILLANCE_DATA`. Every ASM name sits under LT (the store keeps no ASM term).
- Until `marketdata verify` is run and an order chosen, every source list is a placeholder (`"chosen": false`); `marketdata status` says so.
- After a pull with a schema migration, run `marketdata update` once: every reader refuses the store until then.
- `cash_flows.csv` needs an `OPENING` row. Unset SMTP just skips email.
