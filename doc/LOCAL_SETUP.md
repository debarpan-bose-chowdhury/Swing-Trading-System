# Running Swing-Trading-System locally (no Docker)

This system is a set of batch jobs. The market data module (`python -m marketdata <command>`) keeps every price, list and
calendar in one DuckDB file in `MARKETDATA_HOME`; the Engine's stages (`python -m app run|surveillance|evaluate`) read it, run the
strategies in `STRATEGY_HOME` (written on the Strategy SDK) and write flat files in `ENGINE_HOME`, every order reviewed by the risk
manager (`python -m risk`) against your `account.json` in `RISK_HOME`. There is no queue. The only long-running process is an optional HTTPS
health endpoint used by CI. Everything below runs from the **repository root**, because config and data
paths are relative.

## 1. Prerequisites

| Tool | Why | Check |
|---|---|---|
| Python 3.12 | `requires-python >= 3.12` (the system `python3` may be older) | `python3.12 --version` |
| [uv](https://docs.astral.sh/uv/) | installs from `uv.lock` | `uv --version` |
| git | clone | `git --version` |
| openssl | only for the optional health service | `openssl version` |
| Node 18+ and Claude Code | to drive the system from the CLI | `claude --version` |

Install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh`
Install Claude Code: `npm install -g @anthropic-ai/claude-code`, then run `claude` once and log in.

You also need outbound internet access (NSE, Yahoo Finance, niftyindices.com). No Anthropic key is needed. Angel One SmartAPI
keys are optional: without them the market data module uses its other sources.

## 2. Get the code

```bash
git clone https://github.com/debarpan-bose-chowdhury/Swing-Trading-System.git
cd Swing-Trading-System
```

## 3. Install dependencies

```bash
uv sync --python 3.12              # creates .venv from uv.lock, test tools included (3.12 or later)
uv sync --project marketdata       # the market data module's own environment
uv sync --project portfolio        # the portfolio's own environment (its scheduled task runs this one's python)
uv sync --project app              # the Engine's own environment (its scheduled tasks run this one's python)
source .venv/bin/activate          # cmd: .venv\Scripts\activate.bat; or prefix every command below with `uv run`
```

## 4. Verify the install

```bash
uv run pytest tests/app             # offline: NSE and the broker are faked (the same in cmd)
uv run --project portfolio pytest -c portfolio/pyproject.toml tests/portfolio -q   # offline: the broker is faked
uv run --project marketdata pytest -c marketdata/pyproject.toml tests/marketdata -q
uv run --project risk pytest -c risk/pyproject.toml tests/risk -q   # offline
uv run --project news pytest -c news/pyproject.toml tests/news -q   # offline
uv run --project strategy_sdk pytest -c strategy_sdk/pyproject.toml tests/strategy_sdk -q   # offline
uv run --project strategy_sdk python -m strategy_sdk list || echo "FAILED: strategies"   # needs STRATEGY_HOME (section 5)
uv run --project portfolio python -m portfolio check || echo "FAILED: portfolio"
uv run --project risk python -m risk check || echo "FAILED: risk"   # needs RISK_HOME (section 5)
python -m app check || echo "FAILED: engine"   # needs ENGINE_HOME, RISK_HOME and STRATEGY_HOME (section 5)
```

The same checks in cmd:

```bat
python -m portfolio check || echo FAILED: portfolio
python -m risk check || echo FAILED: risk
python -m strategy_sdk list || echo FAILED: strategies
python -m app check || echo FAILED: engine
```

`--check` validates config and imports, and the stage's own inputs where it has them (`portfolio check`: the portfolio's settings, home, `seed_positions.csv`, `cash_flows.csv` and cost model, naming any `ANGEL_*` secret still unset; `python -m app run --check`: `cash_flows.csv` and engine.json's placeholders; `python -m app check` runs the three stages' checks) and that the market data config loads: no network, no writes. Each stage should exit 0; one that does not names what to fix (exit codes: CLAUDE.md). The backtest tests are in section 10; the HPO tests in CLAUDE.md, "HPO".

## 5. Secrets (optional)

Only needed for the portfolio sync, the broker probe and SmartAPI market data (`ANGEL_*`) and for digest emails (`SMTP_*`).

```bash
cp .env.example .env     # .env is git-ignored
# edit .env: NAME=value, no quotes, one per line
set -a; source .env; set +a   # the app reads os.environ only; there is no dotenv loader
```

The market data module reads the same names from the environment, or from the git-ignored `marketdata/credentials.env`
(copy `marketdata/credentials.env.example`; another path via `MARKETDATA_CREDENTIALS`). It never reads `.env`. The portfolio sync
and its probe fill any `ANGEL_*` left unset in the environment from that same file, so the broker secrets live in one place.
A value that is blank or still looks like `<set at deployment>` counts as unset. Unset SMTP means emails are skipped with a warning; runs do not fail.

Set `MARKETDATA_HOME` to a folder outside OneDrive and outside the repo (default `~/.marketdata` on Linux, `C:\MarketData` on
Windows). The store refuses a home inside the repo.

Set `PORTFOLIO_HOME` the same way for the portfolio record (default `~/.portfolio` on Linux, `C:\Portfolio` on Windows); it too
must be outside OneDrive and outside the repo (`doc/portfolio/guide.md` section 2).

Set `RISK_HOME` for the risk manager (no default: `setx RISK_HOME C:\Risk` in cmd, then a new window). It holds `account.json`,
the accepted account versions and `risk.sqlite`, and must be outside OneDrive and outside the repo (`doc/risk/guide.md` section 3).
The live run refuses to start without it.

Set `ENGINE_HOME` for the Engine (no default: `setx ENGINE_HOME C:\Engine`), outside OneDrive and outside the repo. It holds the
signal files, the shadow's and paper portfolios' folders, the day's pages, backups, `risk_status.json`, the run lock and `logs\`.
The Engine's stages refuse to start without it.

Set `STRATEGY_HOME` for the strategies the same way (no default: `setx STRATEGY_HOME C:\Strategies`), outside OneDrive and
outside the repo: one folder per strategy (its code and the `settings\` files backtests and HPO read; the daily run reads the
settings files account.json names in `RISK_HOME\values\`), and `_state\` (each portfolio's strategy memory, written by the
daily run). To start with the sample, copy `examples\momentum_rotation` into it (`doc/strategy_sdk/examples.md`).

## 6. Configure (`app/config/`)

1. `engine.json`: the Engine's own settings (gate, shadow, signal retention, the run lock, the mail). The figures' conventions, the tax schedule and the pass rule are the Evaluator's, in `evaluator/config.json` (`doc/evaluator/guide.md`). The committed `engine.json` has `"placeholders": false` and example mail values (`"<set at deployment>"`): the live run starts and the mail is skipped until you set them. The live run refuses to run only while `"placeholders"` is `true`. The cost model is the portfolio's, `portfolio/config/costs.json`.
2. In `RISK_HOME`: write `account.json` (the live strategy and its settings file, the paper strategies, your limits: minimum order, name caps, heat cap, drawdown rule), then `uv run --project risk python -m risk accept` (`doc/risk/guide.md` sections 4 to 7).
3. `cash_flows.csv`: header-only; add an `OPENING` row before the first portfolio sync. Header: `date,type,amount_inr,note`.
4. `seed_positions.csv`: add existing holdings if any, with `part` `own` on the ones that are not the strategy's (`doc/portfolio/guide.md` section 4).
5. `mail.*` in `engine.json`, in the portfolio overlay file named by `PORTFOLIO_CONFIG` (its own `mail` block), and in a market data overlay file named by `MARKETDATA_CONFIG` (`doc/marketdata/guide.md` section 11): optional.

**Upgrading a deployed config folder** (one made before the Strategy SDK, such as `C:\ProgramData\ticker-pipeline\config`, which the
live container mounts over `app/config`): `analyst.json` is gone. Copy the new `costs.json` in (its rates are the ones
`analyst.json`'s `costs` block held); in `live.json` add `placeholders`, `lock`, the `mail` block (move your real values from
`analyst.json`'s `mail`) and the paths `logs`, `metadataConfig` and `costs`, drop `gate.targetsWaitUntil` and `paths.analystConfig`;
in the portfolio config, `costsFile` is `portfolio/config/costs.json`, the seed and cash-flow files are in `PORTFOLIO_HOME` and the mail is its own `mail` block (since 28 Dec 2026). Until then the live run
refuses to start, naming the missing key or file, and the portfolio sync stops at the missing cost file.

**Upgrading to the standalone Engine:** copy `app/config/engine.json` into the config folder; in `live.json` keep only
`placeholders`, `evaluator`, `tax` and `mail` (the values of `gate`, `shadow`, `signals` and `lock` are in `engine.json` unchanged,
`surveillance` went with the NSE probe, `paths.risk` and `paths.logs` are now `ENGINE_HOME`); set `ENGINE_HOME` and move the old
`app/data/risk` folder's contents into it and `app/data/logs` into `ENGINE_HOME\logs` (`doc/app/guide.md` section 2). Until then
the Engine refuses to start, naming the key left behind or the unset `ENGINE_HOME`.

**Upgrading past 28 Dec 2026 (live.json folded into engine.json, the Evaluator layer):** `live.json` is gone. Copy the new
`app/config/engine.json` into the config folder and put your real `mail` values in its `mail` block (and `placeholders` as you had
it); the `evaluator` block and the tax rates are now the Evaluator's, in `evaluator/config.json` (values unchanged; override them
for your machine with an `EVALUATOR_CONFIG` file, `doc/evaluator/guide.md` section 3), and the index the gate needs is
`gate.index`. Delete the old `live.json`: the Engine reads only `engine.json` and refuses an unknown key in it. Run
`uv sync --frozen --project evaluator` for the Evaluator's own tests and health command.

## 7. Run the pipeline

Run in this order (the original schedule is IST):

```bash
# Market data
uv run --project marketdata python -m marketdata backfill   # ONE-TIME, slow, resumable: history from 2007-09-17
uv run --project marketdata python -m marketdata update     # daily, after 20:00 IST (catches up missed days)
uv run --project marketdata python -m marketdata status     # what is stored and why it is behind

# Portfolio, live stage and risk manager
python -m portfolio sync               # the daily broker sync; needs ANGEL_* (read-only broker client); scheduled by: python -m portfolio schedule --install
python -m portfolio status              # the record: last sync, both parts, cash, whether it verifies
python -m app surveillance                  # daily, after the update
python -m app run                           # daily: each strategy decides on its own schedule, the risk manager reviews
python -m app evaluate
python -m app status                        # how the last runs ended
python -m app schedule --install            # once: the Engine's three Task Scheduler tasks (Windows)
uv run --project risk python -m risk status   # the accepted account version in force
```

You place the orders by hand at the next open from the signal file, the risk manager's `RISK_*` sells included.

A day of `python -m app run` is done once it writes `signals/finished_<day>.json` in `ENGINE_HOME`, after the live, shadow and paper
signal files and the HTML page. If the run stops before that (killed, or the machine off), the next run of the day keeps the signal
files already written and does the rest; `--force` reruns the whole day.

The run works in a second Python process that the first waits for (`app/services/guard.py`), so Task Manager shows both, plus
one for each portfolio's strategy until its session is over (`app/adapters/session.py`, [risk ADR 0014](risk/adr/0014-each-strategy-session-in-its-own-process.md)).
A strategy that crashes, hangs or ends its process is that strategy's failed check (`SESSION_ERROR`). When the run's own process dies, the
command exits 1 and mails a FAILED digest naming the signal files written before it ended. Ending the first process ends the others.

Flags: `--check` (validate only), `--force` (supersede existing output); `--help` lists each stage's flags.
Exit codes, and what to do for each: CLAUDE.md, [Exit codes](../CLAUDE.md#exit-codes).

Outputs to inspect: `marketdata status`, `<MARKETDATA_HOME>/logs/marketdata_update_<date>.log`,
`<ENGINE_HOME>/signals/signals_<asOf>.json`, `<ENGINE_HOME>/reports/report_<asOf>.html` (the day's page: each stock's trail),
`<ENGINE_HOME>/logs/`.

## 8. Optional: health endpoint

```bash
mkdir -p certs && openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -subj /CN=localhost -keyout certs/key.pem -out certs/cert.pem
TLS_CERTFILE=certs/cert.pem TLS_KEYFILE=certs/key.pem PORT=8080 python -m health serve
curl -k https://localhost:8080/health      # {"status":"ok"}
```

## 9. Operate it with the Claude Code CLI

```bash
cd Swing-Trading-System
source .venv/bin/activate
set -a; source .env; set +a      # only if you use Angel One / SMTP
claude
```

Claude reads `CLAUDE.md` (commands, order, gotchas) and `.claude/settings.json` (pre-approved commands) from the repo. Example prompts:

- "Run the market data update and summarise `marketdata status`."
- "Check my strategy with `python -m strategy_sdk check NAME` and explain what fails."
- "Run the live surveillance stage and tell me why any buys are blocked."
- "Run the tests and fix any failures."

Non-interactive: `claude -p "run marketdata status and tell me why it is behind"`.
Keep secrets in `.env`; never paste them into prompts. Claude is configured not to read `.env`.

## 10. Optional: backtest

The backtest is a separate uv project (`backtest/`) that reads `app/`, `STRATEGY_HOME` and the market data store and writes only
`backtest/data/`. It needs the store's history (`marketdata backfill`, section 7) first, and the Nifty 50 TRI for a holdout run
(`marketdata import-tri FILE`).

```
uv run --project backtest python -m backtest.run --check
uv run --project backtest python -m backtest.checks --check
uv run --project backtest python -m backtest.run
uv run --project backtest pytest -c backtest/pyproject.toml tests/backtest    # offline tests
```

Full guide: `doc/backtest/guide.md`.

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| `requires-python` / syntax errors | use Python 3.12: `uv sync --python 3.12` |
| File-not-found for config/data | run from the repo root |
| Exit code 3 | an upstream stage has not produced today's output, or the store is behind: run `marketdata update` |
| Exit code 2 | a running process holds the lock (the message names its process id, and its age past `staleAfterHours`); wait, or stop that process if it is stuck. The store's `writer.lock` in `MARKETDATA_HOME` follows the same rules |
| "no market data store at ..." | run `marketdata backfill` |
| "the store at ... is at schema ..." | a pull brought a migration: run `marketdata update` once |
| The live run refuses to start: placeholders | `"placeholders"` was set to `true` in `engine.json` (the committed file has `false`): replace the example mail values, then set it to `false` |
| `NO_SURVEILLANCE_DATA` | the store has no lists for the day yet: check `marketdata status` |
| `ACCOUNT_NOT_ACCEPTED` (live run) | `account.json`, a settings file or a strategy's code changed since it was accepted: `uv run --project risk python -m risk accept` (`doc/risk/guide.md` section 8) |
| NSE/Yahoo errors | outbound access or rate limits; the module fails over to the next source and the next run catches up |
| Ledger/probe fail | missing `ANGEL_*` env vars |
