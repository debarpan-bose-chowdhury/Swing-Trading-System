# Swing-Trading-System

A Python 3.12+ service for the swing-trading system. The current implementation
provides an HTTPS health endpoint, the market data module (every price, corporate action, list and calendar the system uses, in
one store), the portfolio record (every holding's fills, lots, cash, P&L and NAV, synced daily with Angel One), the Stock
Analyst (weekly target list), the live stage (daily and weekly buy/sell signals) and the risk manager (every order checked
against your account's limits).

## Development

### HTTPS health service

The service listens on port `8080` by default and requires both
`TLS_CERTFILE` and `TLS_KEYFILE`. Create or provide a certificate and key, then
start the service:

```bash
export TLS_CERTFILE=certs/cert.pem
export TLS_KEYFILE=certs/key.pem
python -m app
```

On PowerShell, use `$env:TLS_CERTFILE` and `$env:TLS_KEYFILE`. On Windows CMD, use `set TLS_CERTFILE=certs\cert.pem`.
The port can be changed with `PORT`.

Check the health endpoint over HTTPS:

```bash
curl -k https://localhost:8080/health
```

The endpoint returns `{"status": "ok"}`. Unknown paths return `404`.

### Market data (`marketdata/`)

One package owns every piece of market data the system uses: stock and index prices from 2007-09-17 (every NSE stock in
series EQ, BE and BZ, plus Nifty 50, Nifty Bank and Sensex), corporate actions, the instrument list with its symbol
history, market caps, the trading calendar, NSE's surveillance lists and the Nifty 50 TRI. It keeps them in one DuckDB file
in `MARKETDATA_HOME`, a folder outside OneDrive and outside the repo (default `C:\MarketData` on Windows). Each data set has
an ordered list of sources (NSE's day files and site, Angel One SmartAPI read only, Yahoo, niftyindices.com) with failover.
The Stock Analyst, the live stage, the risk manager, the backtest and HPO read it through one read API (`marketdata.api.MarketData`, via
`app/shared/market.py` and `backtest/data.py`); none of them fetches market data itself. It imports nothing from `app/`.

Guide: `doc/marketdata/guide.md`; design: `doc/marketdata/architecture.md` and `doc/marketdata/adr/`. Run every command from
the repo root as `uv run --project marketdata python -m marketdata <command>`:

| Command | When | What it does |
|---|---|---|
| `update` | Daily 20:30 IST and every 30 minutes until 23:30, at start-up and at log-on (the scheduled task) | Brings the store up to the newest final session (final after 20:00 IST). Fills every session since the newest one stored, so a missed day is caught up by the next run. |
| `backfill [--from D] [--to D]` | Once on Beast, then when history is missing | Fills history from 2007-09-17. Reads the backtest's old bhavcopy cache first. Resumable. |
| `check`, `status [--json]` | Any time | Is the store fresh; what is stored, why it is behind, the last run, the sources. Read only. |
| `verify` | Before choosing the sources | The source test: measures each source and suggests an order (`<home>/verify/.../summary.md`); changes no config. |
| `import-tri FILE` | When the TRI fetch fails | Stores the Nifty 50 TRI from a niftyindices.com CSV. |
| `schedule --install` / `--show` / `--remove` | Once | The Windows Task Scheduler task "MarketData Update". |
| `clear-refusal smartapi` | After fixing a refused SmartAPI login | Lets the next run try SmartAPI again. |

- **Secrets.** SmartAPI's `ANGEL_*` and the mail's `SMTP_USER` / `SMTP_PASSWORD` come from the environment or from the
  git-ignored `marketdata/credentials.env` (template: `marketdata/credentials.env.example`). The module reads no `.env`. Secrets are
  never logged or stored. Without SmartAPI's values the other sources still run.
- **Source order.** Chosen from the Dec 2026 source test on Beast: prices and indices NSE files, then Yahoo, then SmartAPI;
  corporate actions the NSE site, then NSE files, then Yahoo (`"chosen": true`). The other lists are placeholders
  (`"chosen": false`) and `status` says so. The order lives in config; an overlay file named by `MARKETDATA_CONFIG` changes it.
- **Where to look.** `status`, the run log `<home>/logs/marketdata_update_<date>.log`, and the mail when it is set. The scheduled task
  reports busy and behind to Task Scheduler as 0, so its result code says little.
- **Day-only lists.** NSE serves market caps and surveillance lists for the newest session only. A day missed is logged as a
  gap, the last known list stays in use, and `status` shows it.
- **After a pull with a schema migration**, run `update` once: until then every reader refuses the store.
- Exit codes and their operator actions: CLAUDE.md, [Exit codes](CLAUDE.md#exit-codes).

### Stock Analyst (weekly targets)

Design: `doc/Stock_Analyst_TDD.md` (read its "As-built decisions" first). It reads prices, market caps and the
calendar from the market data store (through `app/shared/market.py`) and the portfolio record's strategy part, and writes `app/data/analyst/targets/targets_{rebalance_date}.json` for the
live stage. It places no orders. Stages: Signals (targets) and the broker Probe. The daily broker sync is the portfolio's own
(`python -m portfolio sync`, scheduled by `python -m portfolio schedule --install`; `doc/portfolio/guide.md` section 5).

| Stage | Command | When | What it does |
|---|---|---|---|
| Signals | `python -m app.analyst.signals` | Friday 21:30 IST, repeated hourly until Sunday 22:00 | Gate (the market data store holds the rebalance date's final session and no update is writing it, holidays stored for the year, `placeholders` false), regime from the `^NSEI` close (SMA50/SMA200/ROC63, weekly persistence, BEAR immediate), per-bucket selection (liquidity, full-window trend MA, momentum, BEAR composite ranking), delta against the portfolio record's strategy part (KEEP/ADD/DROP, omitted when the record has no good sync in the last 3 days), cost estimates, target file |
| Probe | `python -m app.analyst.probe --check-broker` | Manual, before go-live and after any Angel One change | Logs in and prints the field names and value types (never values) each read endpoint returns, and flags missing expected fields |
| Replay | `python -m app.analyst.signals --as-of 2026-09-25` | Manual | Read-only: prints the target JSON for that rebalance date and writes nothing (no log file, status, mail or lock; the log goes to stderr) |

Every stage accepts `--check` (config and imports; Signals also refuses placeholders). Exit codes and their operator actions: CLAUDE.md,
[Exit codes](CLAUDE.md#exit-codes). A gate not met sends no email until the final Sunday attempt. A target file is never edited; a rerun for the
same date is a no-op unless `--force`, which renames the old file `targets_{date}.superseded_{time}.json`.

Configuration: `app/config/analyst.json` (the Analyst's own settings, folders, costs and mail). The strategy's selection settings
(composition, regime, strategies, selector, rebalance) are the live strategy's values file accepted in `RISK_HOME`
(`doc/risk/guide.md` section 6), so Signals needs `RISK_HOME` set and the files accepted; the targets file records the accepted
account version it was built under. While `"placeholders"` is `true` Signals refuses to run. The committed file holds the
owner's values, so before the first live run confirm them against your own. Capital
is the portfolio record's NAV (its cash flows and holdings); there is no typed-in capital figure.
`app/config/seed_positions.csv` (header only) is read by the portfolio's first sync.

**Secrets** (Angel One and SMTP) are environment variables, never files in the repo, data or config folders. (The market data
module can also read the git-ignored `marketdata/credentials.env`; see `doc/marketdata/guide.md` section 4.) Copy `.env.example` to
`C:\ProgramData\ticker-pipeline\secrets\analyst.env` (outside the mounted folders), fill it in and restrict it to your Windows
user. `.env` and `*.env` are git- and docker-ignored. Task Scheduler passes the file:

```powershell
docker run --rm `
  -v C:\ProgramData\ticker-pipeline\data:/app/app/data `
  -v C:\ProgramData\ticker-pipeline\config:/app/app/config `
  -v C:\MarketData:/data/marketdata -e MARKETDATA_HOME=/data/marketdata `
  -v C:\Portfolio:/data/portfolio -e PORTFOLIO_HOME=/data/portfolio `
  --env-file C:\ProgramData\ticker-pipeline\secrets\analyst.env `
  ghcr.io/debarpan-bose-chowdhury/swing-trading-analyst:latest python -m app.analyst.signals
```

Both the analyst and live containers read the market data store, so mount it at `/data/marketdata` as above: like the market
image, both images set `MARKETDATA_HOME=/data/marketdata` (the `-e` only repeats it; a step still to try on Beast). Both also read
the portfolio record, at `PORTFOLIO_HOME=/data/portfolio`: mount the host's record folder there. Signals only needs the SMTP variables; the Probe also needs the four `ANGEL_*` ones. A value still written as
`<set at deployment>` counts as unset. Task Scheduler triggers: Signals Friday 21:30 repeated every 60 minutes for 48.5
hours; it does not start a new instance while one runs.

**Portfolio sync go-live checklist:** create a SmartAPI key, fill the env-file, run the Probe and fix `EXPECTED` in
`portfolio/adapters/angelone.py` / the readers if any field differs (and set the portfolio's `observedQtyFields` per what
`t1quantity` means), then follow `doc/portfolio/guide.md` section 4 (seed file, OPENING cash, first sync) and install its
task (`python -m portfolio schedule --install`: daily 16:30 and every 30 minutes until 23:30, at start-up and at log-on). The
tradebook only holds the current day, so a day the PC is off all evening is recovered by the holdings check as an ESTIMATED
sale you correct in `<home>\inputs\corrections.csv`.

### Live stage and risk manager (daily and weekly signals)

The live stage (`app/live/`) runs the live strategy, `live_rules` ([doc/strategy/live_rules.md](doc/strategy/live_rules.md)), once
a trading day on the portfolio record's strategy part and the Analyst's weekly targets, and writes
`app/data/risk/signals/signals_{asOf}.json`: what to buy or sell, how many shares and why. Every order goes through the risk
manager (`risk/`, its own uv project: guide `doc/risk/guide.md`, design `doc/risk/architecture.md` and `doc/risk/adr/`), which
checks it against the limits in your `account.json` and approves, trims or refuses it, and adds sells of its own (a stock on an
exit list, too much invested after a drawdown) even when the strategy wanted to buy or hold. **Signals only**: nothing places
an order, holds a broker secret or calls the broker; you place the orders by hand at the next open, the `RISK_*` sells included.

`account.json` and the strategies' values files live in `RISK_HOME`, a folder outside the repository and OneDrive (set it with
`setx RISK_HOME C:\Risk`). You edit them by hand; a change is used only after
`uv run --project risk python -m risk accept`, which shows the change and asks you to type `yes`. Until then Signals and the live run
stop (exit 1; the live run's digest says `ACCOUNT_NOT_ACCEPTED`). `python -m risk status`, `verify`, `check` and `show-limits` show what
is in force (guide section 7).

| Stage | Command | When | What it does |
|---|---|---|---|
| Surveillance | `python -m app.live.surveillance` | Mon-Fri 20:15 IST, hourly retry until 22:15 | Reports the day's ASM, GSM, trade-for-trade and price-band counts once the market data store holds the day's lists (the 20:30 market data update fetches them). A gate (exit 3) until then: the 20:15 try runs before the 20:30 update and waits, and the 21:15 or 22:15 retry reports. Lists the update stores after 22:15 are not reported that day (Run reads the lists from the store itself, but its gate does not wait for them: a Run that goes ahead before they are stored uses the newest older lists, and the risk manager blocks new buys once they are older than `surveillance.maxListAgeDays`) |
| Run | `python -m app.live.run` | Mon-Thu 21:45 IST, hourly retry until 08:00 next day; Fri 21:45 until Mon 08:00 | The accepted account first (else exit 1, `ACCOUNT_NOT_ACCEPTED`); gate (the store holds asOf's final session and no update is writing it, `^NSEI` row, the portfolio sync succeeded for asOf, at most 10% rows missing, targets on rebalance days); for the live portfolio, the shadow and each paper strategy: the strategy decides, the risk manager reviews, the signal file (schema 2) and the record's orders and NAV row; backups |
| Evaluate | `python -m app.report.evaluate` | Mon-Fri 22:30 IST, hourly retry until 08:00 | Verifies the NAV rows, appends `nav/positions_daily.csv`; on Fridays writes `reports/stats_{date}.json` and `reports/tax_{FY}.json`; digest. Never changes signals or state |
| Probe | `python -m app.live.probe --check-nse` | Manual, when the stored lists look wrong | Diagnostic only: fetches NSE's list pages and prints file locations and column names (never cookies), to show what NSE serves today |

Every stage accepts `--check` (config and imports, no network, no writes; Run also reads the portfolio's `cash_flows.csv`). Exit codes and their operator actions: CLAUDE.md,
[Exit codes](CLAUDE.md#exit-codes). A gate not met sends no email until the final attempt, which becomes a failed run "no signals for {asOf}".
A signal file is written once; a rerun for the same asOf is a no-op unless `--force`, which renames the old file
`signals_{asOf}.superseded_{time}.json`. Nothing is ever liquidated because of a technical fault.

What the rules do:

- **The strategy's rules** (its values file, `RISK_HOME\values\live_rules.json`): close-based ATR trailing stops per bucket,
  ratcheting and replayed every run, with a cooldown before re-entry; risk-based sizing (1.25% of NAV risked to the stop) inside
  the bucket budgets; resizing only outside a no-trade band; a regime cap; holding a dropped name with a gain to its 12-month mark
  for long-term tax. Details: `doc/strategy/live_rules.md`.
- **The account's limits** (`account.json`, the risk manager): a drawdown cap on the invested share (the cushion rule: 100% at a
  new high, falling as the drawdown deepens, flat and locked at your maximum drawdown until you restart it), an optional
  volatility cap, the most invested, a heat cap on open risk, per-name caps by bucket, a cash buffer, minimum and maximum orders,
  a liquidity cap, surveillance blocks and exits, a do-not-trade list and a trading state (active, sells only, halted). Details:
  `doc/risk/guide.md` section 4.
- **Shadow and paper portfolios**: the record's `shadow` portfolio follows every live signal exactly (next raw Open, the Analyst's
  slippage and charges), under the same limits, so the Friday report can show the tracking gap; each paper strategy named in
  account.json runs on its own record portfolio from its own start capital and is never traded.

Configuration: the strategy's values and the account's limits in `RISK_HOME` (above); the live stage's own settings (gate, shadow,
evaluator, signal retention, tax rates, folders) in `app/config/live.json`. Cash comes from the portfolio record, whose sync reads
`app/config/cash_flows.csv` (`date,type,amount_inr,note`; one `OPENING` row with the strategy's cash, then deposits and
withdrawals; dividends come from the market data store; you edit it, nothing writes it). `analyst.json` (cost model, mail,
read-only) and `config.json` (the cap bucket rules) are shared. Reads the market data store and `app/data/analyst/` read-only,
records its orders and NAV rows in the portfolio record and its reviews in `RISK_HOME\risk.sqlite`, and writes only
`app/data/risk/` (`signals/`, `state/`, `nav/`, `shadow/`, `paper/`, `reports/`, `backup/`, `risk_status.json`, `.lock`).
Read `risk_status.json` first if you consume the signals; a `.lock` file means a run is in progress; a file whose `executionDate` has
passed is history, not an instruction. Only the SMTP variables are needed (same env-file as the Analyst):

```powershell
docker run --rm `
  -v C:\ProgramData\ticker-pipeline\data:/app/app/data `
  -v C:\ProgramData\ticker-pipeline\config:/app/app/config `
  -v C:\MarketData:/data/marketdata -e MARKETDATA_HOME=/data/marketdata `
  -v C:\Portfolio:/data/portfolio -e PORTFOLIO_HOME=/data/portfolio `
  -v C:\Risk:/data/risk -e RISK_HOME=/data/risk `
  --env-file C:\ProgramData\ticker-pipeline\secrets\analyst.env `
  ghcr.io/debarpan-bose-chowdhury/swing-trading-live:latest python -m app.live.run
```

Task Scheduler triggers: Surveillance Mon-Fri 20:15 repeated every 60 minutes for 2 hours; Run Mon-Thu 21:45 repeated every 60
minutes for 10.25 hours and Friday 21:45 for 58.25 hours; Evaluate Mon-Fri 22:30 repeated every 60 minutes until 08:00; none starts
a new instance while one runs. Daily order: portfolio sync 16:30 (then every 30 minutes until 23:30, at start-up and at log-on), market data update 20:30 (then every 30 minutes until 23:30, at start-up
and at log-on, to catch up), Surveillance once the update has stored the day's lists (its 20:15 try waits; the 21:15 or 22:15 retry
reports), (Fridays) Analyst Signals 21:30, Run 21:45, Evaluate 22:30; you place the orders at the next open. Every gate reads the
store, so an update that runs late only delays them.

**Live go-live checklist:** fill `cash_flows.csv` with the OPENING row (and any later flows) before the first portfolio sync; set
`RISK_HOME`, write `account.json` and the values files there and run `python -m risk accept` (`doc/risk/guide.md` sections 3 to 7);
compare the drawdown rules on history before choosing their numbers (`doc/backtest/guide.md` section 5.1); set
`evaluator.riskFreeRatePct`, the tax rates (confirm with your CA) and the SMTP values; check with `python -m marketdata status`
that the store holds the calendar and the surveillance lists; finish the portfolio sync go-live checklist; back up the host folder
and `risk.sqlite` (the 30-day backups share its disk and do not include RISK_HOME). Until the store holds fresh lists every buy is
refused as `NO_SURVEILLANCE_DATA`; exits keep working.

### Backtest (personal use, sibling `backtest/`)

Replays the live strategy's own `decide()` over NSE history, every order reviewed by the risk manager against an account.json
copy (`--account FILE`), with next-open fills, dividends and a FIFO tax overlay. It reads `app/`,
`app/data/` and the market data store, and writes only `backtest/data/`
(git-ignored); it never places orders and is not copied into any image. Guide: `doc/backtest/guide.md`; design:
`doc/backtest/architecture.md` and `doc/backtest/adr/`; history of the earlier engine: `doc/backtest/history.md`.

```
uv run --project backtest python -m backtest.run --check          # config + app side, no network, no writes
uv run --project backtest python -m backtest.checks --check       # is the market data store there
uv run --project backtest python -m backtest.checks --scan        # calendar check and anomaly scan -> backtest/data/
uv run --project backtest python -m backtest.run --losses     # one run of app/config -> backtest/data/runs/run_*.json and .html (+ loss report)
uv run --project backtest python -m backtest.run --overlay backtest/config/simple.json --losses   # the simple design, app/config unchanged
uv run --project backtest python -m backtest.run --compare   # today's names vs point-in-time, 0/50/100% write-off of vanished names
uv run --project backtest python -m backtest.run --compare backtest/config/ablate   # a folder: its *.json files; switch one layer off at a time (drawdown cap, stops, BEAR cap, heat cap, ...)
uv run --project backtest pytest -c backtest/pyproject.toml tests/backtest   # offline tests
```

Prices, dividends, the point-in-time universe and the Nifty 50 TRI all come from the market data store (`universe.mode` is `pit`
by default). A locked run's in-sample prices are adjusted as of the day before the holdout, so results move once on purpose after
the move to the store, and HPO studies made before it get new fingerprints once
(`doc/marketdata/adr/0006-frozen-in-sample-prices.md`). Before relying on a result, confirm the tax table (`tax.confirmed`). Results are labelled in every report (surveillance not modelled, current-rate charges, universe bias).

### HPO (sibling `hpo/`)

Tunes a strategy's settings on the backtest engine, keeping every try in `hpo/tries.json`. Commands and rules: CLAUDE.md,
"HPO"; guide: `doc/hpo/guide.md`; design: `doc/hpo/architecture.md` and `doc/hpo/adr/`.

## Container

`Dockerfile` builds the HTTPS service image; `Dockerfile.market` builds the market data image (default command
`python -m marketdata update`, store in `MARKETDATA_HOME=/data/marketdata`, a volume at deployment); `Dockerfile.analyst` builds the Stock Analyst
image (default command `python -m app.analyst.signals`); `Dockerfile.live` builds the live image (default command
`python -m app.live.run`, no broker secrets). The service image starts the HTTPS service. Mount a directory containing `cert.pem` and
`key.pem`, and pass their paths into the container:

```bash
docker build -t swing-trading-system .
docker run --rm -p 8080:8080 \
	-e TLS_CERTFILE=/certs/cert.pem \
	-e TLS_KEYFILE=/certs/key.pem \
	-v "${PWD}/certs:/certs:ro" \
	swing-trading-system
```

For PowerShell, `${PWD}` resolves to the current directory. The repository also
includes Compose configurations that mount `./certs` and define a TLS-aware
health check:

```bash
docker compose up
```

Set `APP_PORT` to change the host port, or `IMAGE_REF_SWING_TRADING_SYSTEM` (or `IMAGE_REF`) to select a different
image. The staging configuration uses the same settings with fewer health-check
retries.

## Project layout

- `app/__main__.py`: HTTPS server and `/health` endpoint.
- `marketdata/`: market data module (its own `pyproject.toml`; `core/`, `providers/`, `storage/`, `services/`, `read/`, `api.py`, `cli.py`, `config.json`).
- `app/shared/`: code the Analyst and the live stage share (`market` reads the store, `record` reads and writes the portfolio record, `clock`, `files`, `http`, `mailer`, `runs`).
- `portfolio/`: the portfolio record (`core/` pure model, `store/`, `adapters/` for Angel One, the market data store and the cost model, `services/` sync, inputs and exports, `api.py`, `sim.py`, `cli.py`, `config.json`).
- `app/analyst/`: Stock Analyst (`probe`, `signals`, `regime`, `selector`, `costs`, `secrets`, shared `common`).
- `app/live/`: the live stage (`run`, `surveillance`, `probe`; `shadow`, `signal`, shared `common`). `app/report/`: reporting (`evaluate`, `evaluator`, `tax`).
- `risk/`: the risk manager (its own `pyproject.toml`; `core/` pure review, `store/`, `adapters/`, `api.py`, `cli.py`).
- `app/config/`: `config.json` (the cap bucket rules), `analyst.json`, `live.json`, and the portfolio's `seed_positions.csv` and `cash_flows.csv`.
- `app/data/`: Analyst and live stage output (`analyst/`, `risk/`, `logs/`); git-ignored. Market data lives in `MARKETDATA_HOME`, outside the repo.
- `app/strategy/`: the strategy protocol and registry (`live_rules`, `simple`), used by the live stage, the backtest and HPO.
- `backtest/`: backtest engine (sibling project with its own `pyproject.toml`; config in `backtest/config/`, output in `backtest/data/`, git-ignored).
- `hpo/`: hyperparameter optimisation on the backtest engine (sibling project; studies in `hpo/studies/`, the try ledger `hpo/tries.json`, output in `hpo/data/`, git-ignored).
- `doc/`: one folder per component (`doc/marketdata/`, `doc/portfolio/`, `doc/risk/`, `doc/strategy/`, `doc/backtest/`, `doc/hpo/`), the setup guide and `doc/CONVENTIONS.md`.
- `tests/app/`: unit tests for the HTTP service, `app/shared`, the Analyst, the strategies and the live stage (NSE and the broker are always faked).
- `tests/marketdata/`: offline tests for `marketdata/` (every source is faked). `tests/portfolio/`: offline tests for `portfolio/` (the broker is faked). `tests/risk/`: offline tests for `risk/`. How to run each suite: `CLAUDE.md`.
- `tests/backtest/`, `tests/hpo/`: offline tests for the sibling `backtest/` and `hpo/` packages (each run with its own project, see CLAUDE.md).

## CI/CD

`.github/workflows/ci-cd.yml` only calls the reusable workflows in
[`debarpan-bose-chowdhury/CI-CD`](https://github.com/debarpan-bose-chowdhury/CI-CD) (CI + CodeQL + SBOM, multi-image
Docker build/push to GHCR, staging deploy, smoke + OWASP ZAP DAST, production deploy). Same-repo pull requests also build,
stage and scan (without moving `:latest`); only pushes to `main` deploy to production. `build.yml` runs the tests and
the SonarQube scan. Required secrets: `REGISTRY_USERNAME`, `REGISTRY_PASSWORD`, `SONAR_TOKEN`; configure the
`staging` and `production` GitHub environments before enabling deployments. All pipeline logic is shared and lives in
CI-CD; this repo only supplies the inputs (the `images` list, compose files, HTTPS health URL, `tls-cert: true`).

The images are built in one `build-docker` job (an `images` list passed to the shared workflow):

| Image | Dockerfile | Role | Pipeline |
|---|---|---|---|
| `swing-trading-system` | `Dockerfile` | `service` | build, staging deploy, DAST, production deploy |
| `swing-trading-market` | `Dockerfile.market` | `batch` | build, smoke-run, weekly scan (never deployed; the scheduled update runs natively, not this image). Never point it at a home another machine writes, such as `C:\MarketData`: the writer lock can't see a process on another machine and would take over its lock |
| `swing-trading-analyst` | `Dockerfile.analyst` | `batch` | same as the market image (smoke-run `python -m app.analyst.signals --check`) |
| `swing-trading-live` | `Dockerfile.live` | `batch` | same as the market image (smoke-run `python -m app.live.run --check`) |

- **Smoke-run:** after the push, CI runs each batch image's smoke command: `python -m marketdata --help` for the market
  image, `--check` for the analyst and live images. Neither contacts the network or writes data, logs or lock files.
- **Compose:** the deploy exports `IMAGE_REF_SWING_TRADING_SYSTEM` (name upper-cased, `-` becomes `_`); the compose files
  read it and fall back to `IMAGE_REF`, then `:latest`.
- **Scan:** `image-scan.yml` scans the images weekly (Mondays 03:17 UTC) and on demand (`workflow_dispatch`).
- **Adding an image:** add an entry (`name`, `language`, `dockerfile`, `role`, ...) to `images` in `ci-cd.yml`; for a
  service also give it a compose service using `IMAGE_REF_<NAME>` and a `health-url`. See the CI-CD README section
  "Multi-image pipelines".
