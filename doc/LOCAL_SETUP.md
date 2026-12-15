# Running Swing-Trading-System locally (no Docker)

This system is a set of batch jobs. The market data module (`python -m marketdata <command>`) keeps every price, list and
calendar in one DuckDB file in `MARKETDATA_HOME`; the Analyst and Risk Manager stages (`python -m app.<package>.<stage>`) read
it and write flat files under `app/data/`. There is no queue. The only long-running process is an optional HTTPS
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
uv sync --python 3.12              # creates .venv from uv.lock
uv sync --project marketdata       # the market data module's own environment
uv pip install pytest pytest-cov   # test tools (not in the lock file)
source .venv/bin/activate          # or prefix every command below with `uv run`
```

## 4. Verify the install

```bash
pytest                              # offline: NSE and the broker are faked
uv run --project marketdata pytest -c marketdata/pyproject.toml tests/marketdata -q
for m in app.analyst.signals app.analyst.ledger \
         app.risk.run app.risk.surveillance app.risk.evaluate; do
  python -m $m --check || echo "FAILED: $m"
done
```

`--check` validates config and imports only: no network, no writes.

## 5. Secrets (optional)

Only needed for the Angel One ledger/probe and SmartAPI market data (`ANGEL_*`) and for digest emails (`SMTP_*`).

```bash
cp .env.example .env     # .env is git-ignored
# edit .env: NAME=value, no quotes, one per line
set -a; source .env; set +a   # the app reads os.environ only; there is no dotenv loader
```

The market data module reads the same names from the environment, or from the git-ignored `marketdata/credentials.env`
(copy `marketdata/credentials.env.example`; another path via `MARKETDATA_CREDENTIALS`). It never reads `.env`.
A value that is blank or still looks like `<set at deployment>` counts as unset. Unset SMTP means emails are skipped with a warning; runs do not fail.

Set `MARKETDATA_HOME` to a folder outside OneDrive and outside the repo (default `~/.marketdata` on Linux, `C:\MarketData` on
Windows). The store refuses a home inside the repo.

## 6. Configure (`app/config/`)

1. `analyst.json`: set `"placeholders": false` and `capital.floatingCapitalInr` (ships as 0). Signals refuses to run while placeholders is `true`.
2. `risk.json`: calibrate it (see README). Its `surveillance.sources` is no longer read: the lists come from the market data store.
3. `cash_flows.csv`: header-only; add an `OPENING` row. Header: `date,type,amount_inr,note`.
4. `seed_positions.csv`: add existing holdings if any.
5. `mail.*` in `analyst.json` and `risk.json`, and in a market data overlay file named by `MARKETDATA_CONFIG` (`doc/marketdata/guide.md` section 11): optional.

## 7. Run the pipeline

Run in this order (the original schedule is IST):

```bash
# Market data
uv run --project marketdata python -m marketdata backfill   # ONE-TIME, slow, resumable: history from 2007-09-17
uv run --project marketdata python -m marketdata update     # daily, after 20:00 IST (catches up missed days)
uv run --project marketdata python -m marketdata status     # what is stored and why it is behind

# Risk / analyst
python -m app.analyst.ledger            # optional, needs ANGEL_* (read-only broker client)
python -m app.risk.surveillance         # daily, after the update
python -m app.analyst.signals           # Fridays
python -m app.risk.run
python -m app.risk.evaluate
```

Flags: `--check` (validate only), `--force` (supersede existing output), `--as-of YYYY-MM-DD` (read-only replay for signals).
Exit codes: `0` ok, `1` failed, `2` busy (run lock or the store's writer lock held), `3` gate not met or store behind (run the
upstream stage first).

Outputs to inspect: `marketdata status`, `<MARKETDATA_HOME>/logs/marketdata.log`,
`app/data/analyst/targets/targets_<date>.json`, `app/data/risk/signals/signals_<asOf>.json`.

## 8. Optional: health endpoint

```bash
mkdir -p certs && openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -subj /CN=localhost -keyout certs/key.pem -out certs/cert.pem
TLS_CERTFILE=certs/cert.pem TLS_KEYFILE=certs/key.pem PORT=8080 python -m app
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
- "Run analyst signals with `--as-of 2026-09-25` and explain the targets."
- "Run risk surveillance and tell me why any buys are blocked."
- "Run the tests and fix any failures."

Non-interactive: `claude -p "run marketdata status and tell me why it is behind"`.
Keep secrets in `.env`; never paste them into prompts. Claude is configured not to read `.env`.

## 10. Optional: backtest

The backtest is a separate uv project (`backtest/`) that reads `app/data/` and the market data store and writes only
`backtest/data/`. It needs the store's history (`marketdata backfill`, section 7) first, and the Nifty 50 TRI for a holdout run
(`marketdata import-tri FILE`).

```
uv run --project backtest python -m backtest.run --check
uv run --project backtest python -m backtest.checks --check
uv run --project backtest python -m backtest.run
uv run --project backtest pytest -c backtest/pyproject.toml    # offline tests
```

Full guide: `doc/backtest/guide.md`.

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| `requires-python` / syntax errors | use Python 3.12: `uv sync --python 3.12` |
| File-not-found for config/data | run from the repo root |
| Exit code 3 | an upstream stage has not produced today's output, or the store is behind: run `marketdata update` |
| Exit code 2 | another run holds the lock; wait. The store's `writer.lock` in `MARKETDATA_HOME` counts as stale after 6 hours or when its process is gone |
| "no market data store at ..." | run `marketdata backfill` |
| "the store at ... is at schema ..." | a pull brought a migration: run `marketdata update` once |
| Signals refuses to start | `"placeholders": true` in `analyst.json` |
| `NO_SURVEILLANCE_DATA` | the store has no lists for the day yet: check `marketdata status`; `app.risk.probe --check-nse` shows what NSE serves |
| NSE/Yahoo errors | outbound access or rate limits; the module fails over to the next source and the next run catches up |
| Ledger/probe fail | missing `ANGEL_*` env vars |
