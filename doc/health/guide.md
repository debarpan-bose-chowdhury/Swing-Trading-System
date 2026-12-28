# Health layer: user guide

How to see whether every layer works, and what its answer means. How it is built is in [architecture.md](architecture.md).

## 1. What it does

`health/` asks each layer whether it is healthy and gives one verdict. Each layer knows its own health and answers for itself
(`python -m <layer> health`); the health layer only asks, puts the answers together and adds the machine's disk. It runs on Beast by
hand, and in CI, where its verdict passes or fails the pipeline. It also serves the HTTPS `/health` the service image answers.

It checks five kinds of thing:

| Kind | Asks | Example |
|---|---|---|
| ready | can the layer run at all: its config, its home folder, its scheduled task | `RISK_HOME is not set` |
| fresh | did its last scheduled run happen when its own schedule says it should have | the portfolio's last sync is a day behind |
| intact | does its record still verify | the risk record's hash chain, the live signal file the run wrote |
| works | does one small job on a fixed sample give the known answer (only with `--dry-run`) | the backtest's day loop buys the two fastest risers |
| machine | is there disk space left on the drives the layers write to | under 20 GB free |

## 2. Install

On Beast, in cmd, in the repository folder, make the health layer's environment and every layer's (each runs in its own):

```
uv sync --frozen --project health
uv sync --frozen --project marketdata
uv sync --frozen --project news
uv sync --frozen --project portfolio
uv sync --frozen --project risk
uv sync --frozen --project strategy_sdk
uv sync --frozen --project evaluator
uv sync --frozen --project app
uv sync --frozen --project backtest
uv sync --frozen --project hpo
```

The health layer needs nothing but the standard library. A layer whose environment is missing reads as could-not-tell, naming the
`uv sync` to run.

## 3. Commands

```
uv run --project health python -m health
uv run --project health python -m health --dry-run
uv run --project health python -m health --only risk
uv run --project health python -m health check
```

- No flag: every layer's ready, fresh and intact checks, and the machine's disk. Each layer's command has 60 seconds.
- `--dry-run`: also each layer's works check, one small job on a fixed sample that writes only to a temporary folder (600 seconds a
  layer). It reads no real store, record or home and never opens the backtest's holdout.
- `--only LAYER`: one layer (`marketdata`, `news`, `portfolio`, `risk`, `strategy_sdk`, `evaluator`, `engine`, `backtest`, `hpo`).
- `--json`: the whole report as JSON. `--ci`: what CI runs, with no homes and no disk check.
- `check`: the health layer's own config (`health/config.json`) reads; nothing is asked.
- `serve`: the HTTPS `/health` (`TLS_CERTFILE`, `TLS_KEYFILE`, `PORT`), which answers `{"status": "ok"}` when the service is up; it
  does not run the checks.

Each layer's own command can be run on its own, in that layer's environment, with the same flags (`--json`, `--ci`, `--dry-run`):

```
uv run --project risk python -m risk health
uv run --project app python -m app health --dry-run
```

## 4. Read the answer

The summary shows one line per layer, then the checks that are not ok under it. The worst check decides a layer, and the worst layer
decides the whole:

| Level | Means | Exit |
|---|---|---|
| ok | the check passed | 0 |
| degraded | it works, with something to look at (named on its line), like credentials not set or a task not installed | 0 |
| failed | it does not work: fix what the line names | 1 |
| unknown | could not tell: the layer's command timed out, its environment is missing, or what it needs (the store) was busy | 3 |

A layer that gives no answer in the contract's shape, or exits with a code that does not match its own checks, is failed.

## 5. In CI

The `health` job in `.github/workflows/build.yml` makes every layer's environment and runs
`uv run --frozen --no-sync --project health python -m health --ci --dry-run`. A failed or could-not-tell layer fails the pipeline. Each
batch image's smoke-run in `.github/workflows/ci-cd.yml` is its layer's own `health --ci`; the service image runs
`python -m health serve`, whose URL staging and the scan call.
