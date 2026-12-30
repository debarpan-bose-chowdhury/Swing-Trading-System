# The Engine: guide

How to set up and run the Engine (`app/`), the layer that runs the trading day for the account's live and paper strategies under the
risk manager. Its design is in [architecture.md](architecture.md).

## 1. What it does

Every weekday evening it runs each strategy that `account.json` names on the day's market data (each strategy decides on its own
schedule whether it trades), has the risk manager review the orders, and writes the signal files you place orders from by hand at the
next open. It also keeps the shadow portfolio (the live signals, filled exactly) and each paper portfolio in the portfolio record.

## 2. Install and ENGINE_HOME

```bat
uv sync --project app
setx ENGINE_HOME C:\Engine
```

Open a new cmd window after `setx`. `ENGINE_HOME` must be outside the repository and outside OneDrive; there is no default. It holds:
`signals\` (one file per day, schema 3, and `finished_<day>.json`), `shadow\`, `paper\`, `state\`, `nav\`, `reports\` (the day's HTML
page, the Friday statistics and tax estimate), `backup\`, `logs\`, `risk_status.json` and `.lock` while a stage runs.

Upgrading from the Engine before Dec 28, 2026: move the contents of `app\data\risk` into `ENGINE_HOME` and `app\data\logs` into
`ENGINE_HOME\logs`, once, with no stage running:

```bat
robocopy app\data\risk %ENGINE_HOME% /E /MOVE
robocopy app\data\logs %ENGINE_HOME%\logs /E /MOVE
```

## 3. Settings

- `app/config/engine.json`: `placeholders`, `gate` (`index`, the index whose row the gate needs and the NAV row records;
  `maxMissingShare` (0 to below 1), `maxLedgerLagTradingDays`, `retryUntil`), `shadow` (`enabled`, `carryOverDays`), `signals.retentionWeeks`,
  `lock.staleAfterHours`, `mail`. The cap buckets are market data's (`marketdata/config.json` `liveBuckets`), the cost model the
  portfolio's (`portfolio/config/costs.json`).
- The weekly statistics and the tax estimate are the Evaluator's (`evaluator/config.json`, `doc/evaluator/guide.md`): the evaluate
  stage runs them on the week's last trading session and compares against the Nifty 50 total return index the store holds.
- The strategies in `STRATEGY_HOME`, the account in `RISK_HOME` (`doc/risk/guide.md`).

## 4. Commands

| Command | What it does |
|---|---|
| `python -m app run [--check] [--force]` | The day: gate, every strategy's session, the review, the signal files, the record, the page |
| `python -m app surveillance [--check] [--force]` | The day's surveillance counts once the store holds the lists (exit 3 until then) |
| `python -m app evaluate [--check] [--force]` | The NAV rows checked; Fridays the statistics and the tax estimate |
| `python -m app check` | All three `--check`s: config and imports, no network, lock, log or write |
| `python -m app status [--json]` | How each stage's last run ended (`risk_status.json`) |
| `python -m app schedule --install \| --show \| --remove` | The three Task Scheduler tasks (Windows) |
| `python -m app health` | The Engine's own health in the health contract (`--json`, `--ci`, `--dry-run`); `python -m health` asks it |

On Beast the tasks run `app\.venv\Scripts\python.exe -m app <stage>` in the repository folder; by hand, `uv run --project app python
-m app <command>` works the same.

## 5. The scheduled tasks

`python -m app schedule --install` (once, from the repository folder; it may ask for an administrator prompt) makes:

| Task | Starts | Repeats hourly until |
|---|---|---|
| Engine Surveillance | Mon-Fri 20:15 | 22:15 |
| Engine Run | Mon-Thu 21:45; Fri 21:45 | 08:00 the next day; Monday 08:00 |
| Engine Evaluate | Mon-Thu 22:30; Fri 22:30 | 08:00 the next day; Monday 08:00 |

They replace the hand-made tasks: delete those (in Task Scheduler, the three that ran the old `app/live` run and surveillance
modules and the report's evaluate module) once the new ones show in `python -m app schedule --show`.

## 6. A strategy's process

Each strategy runs in a process of its own. It sees only the environment Python needs (no secret, no `*_HOME`), may commit at most 4 GB
with what it starts, and on Windows runs at the low integrity level: it can read your files but not write any of them. A strategy that
needs to write a file cannot; its memory between days is what its session returns, which the Engine saves for it.

## 7. Exit codes

0 done or nothing to do, 1 failed (read the message, the log in `ENGINE_HOME\logs` or the digest), 2 busy (another stage holds the
lock), 3 not ready yet (the next repeat retries; the last try of the window exits 1). The table with each action is in `CLAUDE.md`.
