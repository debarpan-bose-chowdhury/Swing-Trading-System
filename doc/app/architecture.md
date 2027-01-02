# The Engine: architecture (arc42)

How the Engine (`app/`) is built, for whoever changes it. How to run it is in [guide.md](guide.md); each decision's reasons are in
the [decision records](adr/). It was rebuilt as a standalone layer on Dec 28, 2026 (ADRs 0001 to 0005), from the design Deba agreed
question by question.

## 1. Introduction and goals

### What it does

The Engine runs the trading day and nothing else. Once a weekday evening it reads the accepted account (risk manager), checks the day
is ready (market data store, portfolio sync), and for the live strategy, its shadow and each paper strategy: runs the strategy's session
through the Strategy SDK in a walled process of its own, has the risk manager review the orders, writes the signal file and the record's
orders and NAV row, and the day's HTML page. It also reports the day's surveillance lists and evaluates the
record: its evaluate stage hands the record to the Evaluator (`evaluator.api`) and writes what it answers.

It decides nothing a layer below it owns: a strategy decides whether it trades today and what (its own schedule, Deba's rule: "the
frequency of run of a strategy is decided by the strategy itself"); the risk manager approves, trims or refuses; the portfolio record
simulates the shadow and paper fills (`portfolio.services.simulate`, asked through `portfolio.api`); market data owns every price and list. Deba's architecture rule:
"Every layer do its job and no other layer will do the job of other layer. The other layer can request another layer for the output."

### Quality goals

| Priority | Goal | How |
|---|---|---|
| 1 | Security: a strategy's code cannot reach money, secrets or records | Its own process; an allowlisted environment; on Windows the low integrity level (read, no write); a memory cap; a capped pipe; JSON back, never pickle (ADR 0004) |
| 2 | Reliability: never a silent pass | Gates exit 3 and retry; the last try of the window fails loudly; a crash mails what was written; `finished_<asOf>.json` marks a complete day |
| 3 | One job per layer | Other layers through their `api.py` only (`tests/app/test_boundary.py`); no strategy, risk, fill or price rule in the Engine |
| 4 | Operability | One command line (`python -m app`), its own tasks (`schedule --install`), its own home and environment |

## 2. Constraints

- `app/core/` imports only the standard library; `app/adapters/` never imports `app/services/`; every other layer only through its
  `api.py` (`marketdata.api`, `portfolio.api`, `risk.api`, `strategy_sdk.api`, `evaluator.api`); nothing from `backtest`, `hpo` or
  `news`; no third-party package but pandas and numpy (`tests/app/test_boundary.py`). Backtest and HPO import nothing of the Engine
  (`tests/app/test_conventions.py`).
- `ENGINE_HOME` outside the repository (public) and outside OneDrive, no default (ADR 0002).
- Its own environment, `app/.venv` (`uv sync --project app`), with the same pinned versions as the portfolio and risk environments.
- Exit codes are the repository's (`app/cli.py`: 0 done, 1 failed, 2 busy, 3 gate not met).
- Values in `app/config/*` are the owner's: code never writes them.

## 3. Context

```
   Task Scheduler ──> python -m app surveillance | run | evaluate        (app/adapters/schedule.py installs them)
                         │
     ┌───────────────────┼──────────────────────────┬───────────────────────────┐
     v                   v                          v                           v
 marketdata.api     portfolio.api              risk.api                   strategy_sdk.api
 (prices, lists,    (the record: book, NAV,    (accepted account,         (load, fingerprint, session
  calendar)          simulate shadow/paper)     review, risk figures)      in the walled process)
                         │
                         v
   ENGINE_HOME: signals/, shadow/, paper/, reports/, backup/, logs/, risk_status.json, .lock     -> Deba places the orders by hand
```

## 4. Solution strategy

- **The day is a pipeline with recorded state, not a loop.** Each stage is idempotent for its `asOf` (a signal file is written once;
  `--force` supersedes), retried by the scheduler's hourly repeats until the window's end (`app/core/window.py`). Crash-only: a run
  that dies leaves what it wrote and the next try does the rest (`finished_<asOf>.json` says the day is whole). A finished day
  is run again when the portfolio record lacks its NAV row (the record was put back from an earlier backup).
- **Ports and adapters.** `core/` is pure; `services/` is the day; `adapters/` is the way out to each layer's API, the strategy's
  process, the page, the mail and the scheduler (as NautilusTrader's kernel and LEAN's handlers separate the engine from its data,
  brokerage and results; Freqtrade's worker loop is the opposite we avoid: one process that holds everything).
- **One market data contract, two ports.** The SDK owns the `MarketPort` contract (`strategy_sdk.contract.check_market_port`); the
  Engine's `LiveMarket` and the backtest's `PitMarket` each pass the same check (ADR 0005).

## 5. Building blocks

| Module | Job |
|---|---|
| `__main__.py` | The command line: `run`, `surveillance`, `evaluate`, `check`, `status`, `schedule`, `health`; each imports only what it runs |
| `api.py` | What another layer may ask: `home()`, `status()` (read-only) |
| `cli.py`, `fileio.py`, `files.py` | Exit codes and exceptions; the atomic writer, `read_json`, the run lock; safe paths (the working directory or `ENGINE_HOME`) |
| `core/clock.py`, `core/home.py`, `core/window.py` | IST and ISO dates; `ENGINE_HOME` checked; the retry window and its last try |
| `services/stage.py`, `services/common.py` | The stage runner (parse, `--check`, log, lock, run, status, digest); the config (`engine.json`, `ENGINE_HOME`) loaded and checked |
| `services/evaluate.py` | The evaluate stage: NAV rows checked, position rows written, and on the week's last session the Evaluator's stats and tax estimate written |
| `services/run.py`, `services/guard.py` | The day: gate, plans, sessions, review, signal files, record, page, backups; the run in a second process so a strategy that ends a process cannot end the run silently |
| `services/shadow.py`, `services/signal.py`, `services/surveillance.py` | The shadow and paper portfolios' due orders (filled by `portfolio.services.simulate` through `portfolio.api`); the schema-3 signal; the surveillance gate |
| `adapters/market.py`, `adapters/market_port.py` | The store through `marketdata.api`; `LiveMarket`, the strategies' `MarketPort` |
| `adapters/record.py` | The portfolio record through `portfolio.api` |
| `adapters/session.py`, `adapters/strategy_process.py`, `adapters/processes.py` | The run's side and the strategy's side of a session; the job object, memory cap and integrity level |
| `adapters/page.py`, `adapters/mailer.py`, `adapters/schedule.py` | The day's HTML page; the digest mail; the three Windows tasks |
| `health.py` | Its own health in the health contract (`python -m app health`; the health layer asks it) |
| `report/` | The evaluation (`evaluate`, `evaluator`, `tax`) until the Evaluator layer |

## 6. Runtime: one day

1. 20:15 `surveillance`: a gate until the store holds the day's lists, then the counts.
2. 21:45 `run`: the accepted account (else exit 1, `ACCOUNT_NOT_ACCEPTED`); the gate (store final for `asOf`, no update writing,
   the benchmark row, the portfolio sync, missing rows); for live, shadow and each paper entry: holdings valued at the day's close
   (`VALUED_AT_COST` or `STALE_CLOSE` warnings when not), the risk manager's room, the session in the strategy's process, the review
   under the account read afresh, the signal file, the record; the shadow and paper portfolios' fills through `portfolio.api` (`portfolio.services.simulate`);
   the page; backups; `finished_<asOf>.json`.
3. 22:30 `evaluate`: the NAV rows checked; on Fridays the statistics and the tax estimate.
4. Each stage retries hourly until 08:00 the next morning (Monday after a Friday); the try in the window's last hour turns a gate not met
   into a failed run, mailed.

## 7. Deployment

Beast (Windows, cmd): `app\.venv\Scripts\python.exe -m app <stage>` from the repository folder, started by the three tasks
`schedule --install` makes (S4U, IgnoreNew, StartWhenAvailable, WakeToRun). The container image `Dockerfile.live` runs `python -m app run`
with `ENGINE_HOME=/data/engine`; `Dockerfile` runs the health layer's `python -m health serve`.

## 8. Cross-cutting concepts

- **Config.** `app/config/engine.json` holds the Engine's keys (placeholders, gate, shadow, signals, lock, mail; live.json folded in
  on 28 Dec 2026). It refuses an unknown key and a missing block by name (CONVENTIONS 5).
- **Paths.** Every write goes through `app.files.safe_path`: inside the working directory or `ENGINE_HOME`.
- **The strategy's walls** (ADR 0004). Environment: only what Python and the system need (`session.ALLOWED`). Memory: the job's
  `MEMORY_LIMIT` (Windows). Pipe: a message over `MAX_MESSAGE` is never read. Files: on Windows the process lowers itself to the low
  integrity level before the strategy's code is loaded (`processes.no_writes`), so it can read but not write any of the user's files;
  if it cannot, it ends and that portfolio has a failed day.

## 9. Decisions

[0001](adr/0001-the-engine-runs-the-day-only.md) the Engine runs the day only · [0002](adr/0002-own-home-environment-and-tasks.md)
its own home, environment and tasks · [0003](adr/0003-engine-json-holds-the-engines-keys.md) `engine.json` · [0004](adr/0004-the-strategys-process-is-walled.md)
the strategy's process is walled · [0005](adr/0005-other-layers-through-their-api.md) other layers through their API only.

## 10. Quality scenarios

| Scenario | Expected |
|---|---|
| `ENGINE_HOME` unset, relative, in OneDrive or in the repository | Every stage refuses to start naming the variable (exit 1) |
| An `evaluator` or `tax` block left in `engine.json` | Refused by name: they are the Evaluator's |
| A strategy reads `os.environ` | Sees no secret and no `*_HOME` (allowlist) |
| A strategy writes to `RISK_HOME` or a signal file (Windows) | Access denied: the low integrity level |
| A strategy allocates without bound (Windows) | The job refuses past `MEMORY_LIMIT`; that portfolio's failed check |
| A strategy writes a huge length on its pipe | Never read; that portfolio's failed check |
| A held stock without today's close | Valued at its last close or cost, and the signal says so |

## 11. Risks and technical debt

- The low integrity level and the memory cap are Windows only and were tested on Beast, not in CI (Linux). On Linux the
  container's own memory limit applies.
- A strategy can still read the user's files (the store, the record) and open the network. The accepted code fingerprint stays the
  guard (risk ADR 0014): read a strategy's code before accepting it.
- The evaluate stage (`app/services/evaluate.py`) still imports the run's `DONE` and `final_attempt`.
- `gate.index` names the price index the gate needs while the strategies' market port names the index it serves (L7 of the review).
