# Backtest engine: architecture (arc42)

This describes the backtest in `backtest/` as built on the event-driven core in `backtest/engine/`. The user guide is
[guide.md](guide.md); the decisions are in [adr/](adr/); the history of the earlier engine is [history.md](history.md).
Personal use: the backtest reads `app/config/`, the strategy in `STRATEGY_HOME` and the market data store (nothing under `app/`
is read for data), writes only `backtest/data/` (git-ignored) and `backtest/holdout.json`, never places orders and is not copied into any Docker image.

## 1. Introduction and goals

### Requirements overview

Deba uses the backtest to decide whether a strategy is worth real money. Its one output that matters is a **verdict**: after
charges and tax, does the strategy beat the Nifty 50 total-return index (TRI), taxed as a buy-and-hold, on a locked holdout
**and** in at least 60% of rolling 3-year windows? The verdict must come out of one command, fast enough to iterate on, with no
known way for the engine itself to flatter or hide a result.

The engine:

- runs any Strategy SDK strategy in `STRATEGY_HOME` (the sample: `momentum_rotation`) through the same pipeline as the daily run;
- simulates one daily bar at a time on NSE sessions, with next-open fills, Angel One charges, dividends, delisting write-offs
  and FIFO capital-gains tax;
- offers realism models (volume cap, circuit locks, size-based slippage), all off by default;
- writes a versioned JSON report and one self-contained HTML page per run;
- evaluates rolling windows and a holdout that is opened once per strategy and recorded.

### Quality goals

| Priority | Quality | What it means here |
|---|---|---|
| 1 | Correctness (no flattering) | No look-ahead in decisions or fills, survivorship handled (point-in-time universe), every data gap either stops the run or is labelled in the report. |
| 2 | Reproducibility | Same manifest, same result (determinism test); the compat profile keeps the old engine's sessions, rounding and grace. |
| 3 | Honesty of the verdict | The holdout cannot be read without being recorded; the benchmark is taxed like the strategy. |
| 4 | Speed | A full 2008 to 2026 point-in-time default run on Beast in under 15 minutes; `--compare` in parallel. |
| 5 | Changeability | A new strategy or execution model without touching the loop. |

### Stakeholders

| Who | Expects |
|---|---|
| Deba (owner, sole user) | A trustworthy verdict per strategy; runs on Beast; reads the HTML report. |
| Strategy authors | Their strategy runs here unchanged, through the Strategy SDK (`doc/strategy_sdk/`). |
| Readers of the public repo | No secrets, no data, no personal results in the repository. |

## 2. Constraints

| Constraint | Source |
|---|---|
| Python 3.12, `uv`; the backtest is its own uv project (`backtest/pyproject.toml`) that depends on the root project. | Repo |
| Dependencies: numpy, pandas, pyarrow only. No new runtime or dev dependency (the HTML is stdlib string building). | Deba's brief (12 Dec 2026) |
| `app/config/*.json` and the strategy's files are never edited by the backtest; experiments use in-memory changes (`--overlay`, `--set`, `strategy.params`, `costs`). | Repo rule |
| A strategy's decisions in a backtest are the decisions it makes live: both run `strategy_sdk.api` on the same inputs. | Strategy SDK ADR 0004 |
| Never read or commit `.env`; never place orders; never use `--force`; never push the private data branch or data archive. | Repo rule (public repo) |
| Full price history lives only on Beast, so long runs are Deba's to start. | Deba's brief (12 Dec 2026) |
| Tests are offline (network faked); `ruff check` passes. | Repo rule |
| No settlement delay, no intraday bars, no shorting, F&O or margin, no vectorised engine, no open-source engine as a dependency. | Deba's brief (12 Dec 2026) |

## 3. Context and scope

### Business context

```mermaid
flowchart LR
  deba([Deba]) -- "run, compare, open holdout" --> bt[Backtest]
  bt -- "JSON + HTML report, verdict" --> deba
  bt -- "reads" --> store[(market data store: prices, index, universe, dividends, TRI, calendar)]
  bt -- "reads" --> appcfg[(app/config/costs.json, the account file)]
  bt -- "loads" --> sdk[(STRATEGY_HOME: the strategy and its settings)]
  bt -- "reads / pins / records" --> hold[(backtest/holdout.json, committed)]
  bt -- "writes" --> btdata[(backtest/data: runs, data report, anomalies)]
```

| Neighbour | Interface |
|---|---|
| Market data module (`marketdata/`) | Prices, the `^NSEI` index, the point-in-time universe, dividends, the Nifty 50 TRI and the calendar, read through its read API in `backtest/data.py`. |
| Live stage (`app/live`, `app/shared`, `app/report`) | The fill (`app.shared.fills.fill_action`) and the evaluator's metrics. |
| Portfolio (`portfolio/`) | The cost model (`portfolio.core.charges`, rates in `app/config/costs.json`) and the simulated ledger (`portfolio/sim.py`). |
| Risk manager (`risk/`) | `risk.core` only: the account schema (`--account FILE`, `account` in the config), `manager.review` and `manager.limits` on every session, the drawdown `Stepper`; the facts come from `backtest/engine/risk_facts.py` (`doc/risk/architecture.md`). |
| Strategy SDK (`strategy_sdk/`) | `strategy_sdk.api.backtest_runner` runs a loaded strategy one session at a time; the engine's `backtest/engine/sdk_strategy.py` gives it the session's data (`PitMarket`) and its holdings. |

### Technical context

A run is a local Python process started from the repo root with `uv run --project backtest python -m backtest.run`. It reads
files, uses no network (the only subprocesses are `git rev-parse HEAD` and `git status --porcelain` for the manifest's commit) and writes the report files. `--compare`
runs its cases in a pool of min(`compute.workers` or `--workers`, number of cases) worker processes (spawned, not
forked); with one worker the cases run one after another in the run's own process.

## 4. Solution strategy

| Goal | Approach |
|---|---|
| Replay the live decisions exactly | The engine runs the strategy through `strategy_sdk.api.backtest_runner`, the same session pipeline the daily run calls through `daily_runner`; fills use the live shadow book's own `fill_action` (ADR 3). |
| No look-ahead | The strategy sees only an as-of `View` whose reads are slices cut at the session; a locked run's data is cut before the holdout start; a canary test poisons all data after a day and requires every decision up to it to stay the same. |
| Fail loudly | More than 5 (`data.BENCHMARK_MAX_GAP`) consecutive trading days without an index row that reach the run stop it; shorter gaps are carried and labelled (`BENCH_GAP`); a TRI that does not cover the run's span is refused; no stored dividends for the run's names is a report label. |
| Trust a rewrite | A compat profile keeps the old engine's sessions, rounding and grace; a golden test holds the day loop to its stored results on synthetic data (first written by the old engine, re-baselined since); a one-time parity run on Beast checked it on real data on 13 Dec 2026, after which the old engine was removed (ADR 1, ADR 7). |
| Speed | Same algorithms on numpy arrays with identical output (ADR 6); cached per-session work in the strategy and ledger; `--compare` in a process pool. |
| Overfitting | Rolling windows plus a holdout opened once per strategy and recorded (ADR 13). |

### SOLID mapping

| Principle | Where |
|---|---|
| Single responsibility | One job per module: `clock` picks sessions, `feed` serves as-of data, `broker` queues and fills orders, `execution` holds the fill models, `ledger` keeps cash and positions, `loop` wires a session, `analyzer` computes metrics, `evaluation` cuts windows and keeps the holdout, `report` formats, `run.py` decides and orchestrates. Each has one reason to change. |
| Open/closed | A new strategy is a new folder in `STRATEGY_HOME`, with no engine change; a new slippage model implements the `Slippage` protocol. The loop does not change. |
| Liskov substitution | Anything that meets the `Strategy`, `View` or `Slippage` protocol can stand in (tests use small fakes). |
| Interface segregation | The strategy sees only the `View` (as-of data, its book, cash, open orders), not the feed, broker or ledger. |
| Dependency inversion | `strategy_sdk` imports nothing from `backtest`, `risk` or `portfolio` (tests guard it); the engine's `Strategy` protocol is in `backtest/engine/strategy.py`; the loop receives the strategy, broker, ledger, feed and models as arguments (strategy injection). |

## 5. Building block view

### Level 1

```mermaid
flowchart TB
  subgraph cli["backtest/run.py (runner and CLI)"]
    plan[validate: configs, strategy, account, models, store index, lock, TRI, sessions, ready day; then pin the holdout]
    sim[simulate: build engine, run loop]
    res[build_result: tax, windows, holdout, verdict]
    cmp[compare: process pool]
  end
  subgraph engine["backtest/engine/"]
    clock --> loop
    feed --> loop
    broker --> loop
    ledger --> loop
    execution --> broker
    analyzer --> report
    evaluation
  end
  subgraph strategy["strategy_sdk/"]
    loader --- api --- core[core: blocks, checks, trail]
  end
  subgraph data["data (backtest/)"]
    btdata[data.py: the store] --- pit[pit.py PitData]
    dividends --- checks --- surv_proxy
  end
  subgraph tools["side tools (backtest/)"]
    xcheck --- diagnose --- bench
  end
  plan --> sim --> res
  sim --> engine
  sim --> adapter[engine/sdk_strategy.py]
  adapter --> api
  sim --> pit
  res --> evaluation
  res --> report
  res --> tax[tax.py]
```

### Level 2: the engine (`backtest/engine/`)

| Module | Job | Key points |
|---|---|---|
| `clock.py` | The run's sessions. | NSE calendar trading days cut to the index's span; a day with no index row is still a session, its index close the previous one carried forward (`feed.carry_bench` adds the row to the run's index, so the benchmark, the regime and the NAV rows all see it; the loop raises `BENCH_GAP:<date>`); gaps in the warm-up before the start are carried too, so a session's index view does not depend on `--start`, but they are not sessions and raise no warning; more than `data.BENCHMARK_MAX_GAP` (5) such days in a row that reach the run raise `no benchmark row for <first> to <last>: ...`, while such a gap wholly before the start is left as stored; compat returns the index's own dates and carries nothing. |
| `feed.py` | Point-in-time market data. | Built once from `PitData`; `at(asof)` gives an `AsOf` view (members, panels, index closes, the run's `PitData` as `data` for `sdk_strategy.PitMarket` to cut at the session); `open`, `bar`, `prev_close`, `adv_value` (strictly before the session), `has_row`, `last_date`, `last_close`, `bench_close`. |
| `broker.py` | The order queue and the fill at each session's open. | Order lifetime `fill.carryOverDays`; oldest submission first; a ticker and side fills at most once per session; remainders from the cap or a lock, replaced by a new order of the same ticker and side (ADR 8). |
| `execution.py` | Fill models. | `execute()` wraps `app.shared.fills.fill_action`; `SqrtSlippage`, `VolumeCap`, `CircuitLock`, `Models`; every model off is the live fill exactly. |
| `portfolio/sim.py` (`SimLedger`, outside this folder) | Cash, positions, fills, dividends, write-offs, through the portfolio core's book (`doc/portfolio/`). | Paise rounding per fill or once a session (ADR 11); positions settle at `close_session()`, buys first; `delist()` with a grace and a write-off share (ADR 15); no I/O. |
| `loop.py` | The day loop. | Wires feed, ledger and broker to a strategy; builds the strategy's `View`; returns a `Result` (NAV, fills, reasons, warnings, dividends, write-offs, restarts). |
| `analyzer.py` | Metrics. | Return and risk metrics from `app.report.evaluator.perf`, drawdown spells, TradingView-style extras, trade figures from FIFO round trips, benchmark comparison, per-year returns, stress windows. |
| `evaluation.py` | Windows, holdout, verdict. | `windows()`, `Holdout` (the holdout file), `verdict()`. |
| `report.py` | JSON and HTML. | Formats only; computes nothing new except the analyzer's metrics of the curves it is given (ADR 14). |

### Level 2: around the engine

| Part | Job |
|---|---|
| `backtest/run.py` | CLI, config loading (`backtest.json`, then `--overlay` files in order, then `--set`), the holdout lock, TRI coverage check, data cut, wiring, result building, writing, `--compare`, `--check`. |
| `backtest/config.py` | Validation per section; a run validates only what it uses; an unknown overlay key or `--set` path is refused, naming the file and the key. |
| `backtest/tax.py` | FIFO lots, tax by sale date from the dated schedule, post-tax curve, taxed buy-and-hold of the benchmark. |
| `backtest/data.py`, `pit.py` | Read the market data store (prices, index, point-in-time membership, dividends, TRI; cut before the holdout for a locked run) into `PitData`. |
| `backtest/dividends.py`, `surv_proxy.py`, `checks.py` | Dividends loader, the surveillance proxy (off by default), calendar check and anomaly scan. |
| `backtest/xcheck.py`, `diagnose.py`, `bench.py`, `workers.py` | An independent accounting check and momentum baseline, the trade-by-trade loss report (`--losses`), the offline speed benchmark, one-thread process workers. |
| `backtest/engine/strategy.py`, `sdk_strategy.py` | The engine's `Strategy` protocol (`Order`, `Decision`, `View`); `SdkStrategy`, which loads the strategy from `STRATEGY_HOME` and runs it through the Strategy SDK, and `PitMarket`, its as-of data. |

## 6. Runtime view

### One run

```mermaid
sequenceDiagram
  participant U as Deba
  participant R as run.py
  participant H as holdout.json
  participant L as loop
  participant S as strategy
  U->>R: python -m backtest.run [--overlay ...] [--open-holdout]
  R->>R: load + validate config, read index
  R->>H: peek start (no write)
  R->>R: refuse a locked end, check TRI, sessions, the strategy's first ready day
  R->>H: pin start (first time only, after every check)
  R->>R: load PitData, cut before holdout start (locked run)
  R->>L: run(feed, strategy, broker, ledger, sessions, ...)
  loop every session
    L->>L: dividends, delist, broker fills at open, close session
    L->>S: on_session(View)
    S-->>L: Decision(orders, nav_row, warnings, signal)
    L->>L: risk manager reviews new and queued orders, queue them, record NAV and warnings
  end
  L-->>R: Result
  R->>R: tax, post-tax curve, windows, holdout block, verdict
  R->>H: record opening (opened run only)
  R->>U: run_<label>_<start>_<end>_<hash>.json and .html, summary line
```

### One session, in order

1. `ledger.credit_dividends`: cash dividends of the session on the positions at the previous close.
2. `ledger.delist`: write off names whose series ended more than `ledger.delistGraceSessions` sessions ago; warn
   `DELIST_GRACE:<ticker>` for every other held name without a row on the session (grace > 0).
3. `broker.fill`: queued orders fill at the session's open through `execution.execute`; then `ledger.close_session()`.
4. Owner restart: with `drawdownRestart` on, a drawdown cap locked at 0% for `afterSessions` sessions gets the account's
   `restartFrom` set to the session (risk ADR 0011).
5. `strategy.on_session(View)`: the SDK session (schedule, universe, score, rank, exits, weights, checks); `View.limits()` is
   the risk manager's room before any order.
6. The risk manager's review (`risk.core.manager.review`) of the new orders and every order still queued (risk ADR 0012); its
   result replaces the queue and the approved new orders and risk sells go to `broker.submit` for their execution date.
7. Record the NAV row, warnings (each distinct warning counted once per session, each verdict counted per order) and the signal.

### Compare

`--compare` validates every case in the parent (the same checks as a run), pins the holdout once all have passed, runs the cases
in a spawned process pool (one native thread each, min(`compute.workers` or `--workers`, number of cases) processes; one means
one after another in the parent), and the parent writes every report and prints one table.

## 7. Deployment view

| Node | What runs there |
|---|---|
| Beast (Deba's machine with the full price history) | The market data store, full-history runs, `--compare`, and the holdout openings. |
| Any checkout of the repo | `run --check`, the offline test suite on synthetic data (`tests/backtest`), `backtest.bench`. |
| CI (`.github/workflows/ci-cd.yml`) | The app tests (`tests/app`), which guard the live code the default strategy calls. The backtest suite is run locally with its own project. |

Files: inputs from the market data store, `STRATEGY_HOME` and `app/config/` (read-only); outputs under `backtest/data/`
(git-ignored): `runs/`, `data_report.json`, `anomalies.csv`.
`backtest/holdout.json` is the one output that is committed. The committed file holds no start (`"start": null`), only the
strategies' recorded openings: each checkout pins its own start (its data end minus 730 days) on its first run that needs it.

## 8. Cross-cutting concepts

### Point-in-time data and as-of reads

Prices are the market data store's split-adjusted series, computed from its raw prices and corporate actions, so quantities are
in split-adjusted units and the report says so. A locked run's prices and dividends are adjusted as of the day before the holdout
start, so an action inside the holdout changes no in-sample number; the move to the store changed results once, on purpose
(`doc/marketdata/adr/0006-frozen-in-sample-prices.md`). The universe is the store's point-in-time membership, ranked by traded
value, dead names included. Every read a
strategy makes goes through the `View`, cut at the session; `pit.py`'s as-of view answers the same reads as the app's market module.

### Money and tax

Charges are Angel One's current rates for all years (`portfolio.core.charges`, rates in `app/config/costs.json`), labelled. Cash is rounded to paise per fill (ADR
11). Tax is FIFO by sale date from `tax.schedule`, subtracted from the curve at each financial year's last simulated day;
surcharge, loss carry-forward, 2018 grandfathering and dividend income tax are not modelled (labelled). Decisions use the pre-tax
NAV, as live. The gain is taken after STT, which the law does not allow as a cost, so the backtest's tax is slightly low; the live
estimate adds STT back.

### Labels and warnings

Every report carries labels for each modelling choice that can move a result (universe, holdout state, engine mode, rounding,
grace, write-off share, realism models, the day prices are adjusted as of, benchmark kind, tax state, surveillance, no stored
dividends) and a warnings table grouped by kind with what each kind means.

### Configuration

`backtest/config/backtest.json` is the base; overlay files deep-merge over it in order; `--set` edits the strategy's settings
(`params.<name>`) or the cost model (`costs.<path>`) in memory; `--account FILE` (or an overlay's `account`) names
the account.json every order is reviewed against. The manifest's config hash covers the merged backtest config, the strategy's
settings and cost model as used, the strategy's code fingerprint and version, what the run read of `app/config/live.json`
(`shadow.carryOverDays` and the `evaluator` block, so an edit there changes every run's hash and file name) and the account file's
SHA-256.

### Well-Architected pillars (cross-cutting)

| Pillar | How the backtest meets it |
|---|---|
| Reliability | Deterministic runs (same inputs, same result; tested); fail loudly on data gaps (more than 5 consecutive trading days without an index row that reach the run; shorter gaps are carried and labelled `BENCH_GAP`, so a finished run is not proof of a gap-free index; a TRI that does not cover the span, a start before the strategy's schedule is ready); labels for the gaps that do not stop a run; outputs are written atomically. |
| Security | No secrets: the backtest reads no `.env` and has no broker block; it never places orders; no network during a run; the HTML has no scripts and no web addresses; data and results stay in git-ignored `backtest/data/`; public-repo rules (no data archive, no private branch pushed). |
| Cost optimization | Run time is the main cost: numpy hot paths, cached per-session work, parallel compare; the charges model (Angel One, current rates) and tax are part of every result, so a strategy's own costs are never left out. |
| Operational excellence | A manifest in every report (git commit, config hash, data hash, strategy and version, engine version, Python and package versions, span, wall time); a progress line per 5% with an ETA; `--check` before a run; exit codes; offline tests; this document, the ADRs and the guide. |
| Performance efficiency | The live stop path on numpy (ADR 6), as-of slices instead of copies, a resumable regime history, a cached book frame, one-thread workers in a spawned pool for `--compare`. |

## 9. Architecture decisions

| ADR | Decision |
|---|---|
| [0001](adr/0001-rewrite-the-core.md) | Rewrite the core from scratch. |
| [0002](adr/0002-event-driven-daily-loop.md) | Event-driven daily loop on the NSE calendar. |
| [0003](adr/0003-next-open-fills.md) | Next-open fills, as TradingView's broker emulator. |
| [0004](adr/0004-strategy-protocol-in-app.md) | A strategy protocol in the app's strategy layer (superseded: the protocol is in `backtest/engine/strategy.py` and strategies are Strategy SDK folders). |
| [0005](adr/0005-injection-over-patching.md) | Inject dependencies instead of patching them. |
| [0006](adr/0006-numpy-stop-path-rebuilt-daily.md) | Numpy stop path, rebuilt every session. |
| [0007](adr/0007-realism-off-by-default-and-compat-profile.md) | Realism models off by default, and a compat profile. |
| [0008](adr/0008-volume-cap-and-remainder-replacement.md) | Volume cap with spill-over, and remainder replacement. |
| [0009](adr/0009-circuit-locks-inferred-from-prices.md) | Circuit locks inferred from prices, with a default band per bucket (`execution.circuitBandPct`, off by default). |
| [0010](adr/0010-square-root-slippage.md) | Size-based (square-root) slippage (available, off, needs k per bucket). |
| [0011](adr/0011-paise-rounding.md) | Cash rounded to paise per transaction. |
| [0012](adr/0012-point-in-time-verdict-universe.md) | The point-in-time universe is the verdict case. |
| [0013](adr/0013-rolling-windows-holdout-lock-and-verdict.md) | Rolling windows, a locked holdout and the verdict rule. |
| [0014](adr/0014-stdlib-html-report.md) | A JSON report and one self-contained HTML page, built with the standard library. |
| [0015](adr/0015-delisted-name-write-off-uses-series-end.md) | Delisted-name write-off uses the end of the whole series (known look-ahead). |

## 10. Quality requirements

### Quality scenarios

| Quality | Scenario | Measure |
|---|---|---|
| Correctness | Data after day t is multiplied by 37. | Every decision, fill and NAV row up to t is unchanged (look-ahead canary test). |
| Correctness | A held name misses one bar mid-holding. | It is held at its last close with `DELIST_GRACE`, not written off (golden test). |
| Correctness | A calendar session has no index row. | It is simulated with the previous index close and a `BENCH_GAP` warning naming the date; a gap in the warm-up is carried too, without a warning, so the index view does not depend on the start; more than 5 such days in a row that reach the run stop it with an error naming the range (clock and runner tests). |
| Correctness | A buy's slippage pushes cost over cash. | The buy shrinks to what cash covers after charges; cash never goes negative (execution test). |
| Correctness | A STOP is re-issued while the volume cap spills a sale. | Never more is sold than held; the remainder is not doubled (broker test). |
| Honesty | A run without `--open-holdout`. | Nothing on or after the holdout start is read or simulated, also through the strategy's history reads (runner test). |
| Reproducibility | Two runs with the same manifest. | Identical results (determinism test). |
| Reproducibility | The day loop on synthetic data. | NAV rows, fills and cash equal the stored results exactly (golden test, `tests/backtest/engine/golden.json`, first written by the old engine at commit 80f3d02 and re-baselined twice, each in a `moves-results:` commit: when the risk manager joined the loop, and when the Strategy SDK replaced the old strategy layer (the same trades, NAV and fills; only the SDK's warnings and the signal digests changed); `oldEngine.static` keeps the old engine's run); the parity run on Beast on 13 Dec 2026 (final NAV within 0.1%, the same trade count) passed before the old engine was deleted, as ADR 1 records. |
| Speed | A full 2008 to 2026 point-in-time default run on Beast. | Under 15 minutes. Measured on Beast on 13 Dec 2026: about 3 minutes for 2008-07-25 to 2024-12-10 (the span before Beast's own holdout start). |

### Well-Architected pillars (quality)

| Pillar | Requirement | How it is checked |
|---|---|---|
| Reliability | No silent result changer; deterministic output. | Golden, canary, determinism and runner tests; the labels and warnings on every report. |
| Security | No secret, data or personal result reaches the public repo; no order is ever placed. | Data under git-ignored `backtest/data/`; no broker code in the backtest; the report page has no scripts or addresses (report tests). |
| Cost optimization | A verdict cheap enough to iterate on. | The speed target above; `backtest.bench` before and after a speed change (its digest must not change). |
| Operational excellence | Any result can be traced to code, config and data. | The manifest in every report; `run --check`; `ruff check` and the offline suites. |
| Performance efficiency | `--compare` uses the machine. | Cases run in parallel processes, one native thread each. |

## 11. Risks and technical debt

| Risk or debt | Effect | Mitigation |
|---|---|---|
| Delisted-name write-off uses the series end (ADR 15). | A known look-ahead on names whose data stops or pauses. | Documented; the write-off share cases (0, 50, 100%) bound its effect; removing it needs its own switch. |
| Circuit locks use a band per bucket, not each name's dated band (ADR 9). | Off by default, so locked days are fillable; when on, a name whose real band differs from its bucket's is judged against the wrong band. | `execution.circuitBandPct` names the bands and the report labels them; dated per-name bands would plug into `CircuitLock`'s per-name lookup. |
| The verdict's tax is not like for like (ADR 13). | The benchmark is taxed as if sold at each window or holdout end (`buy_and_hold_after_tax`), but the strategy's post-tax curve (`tax.post_tax_curve`) is charged only the tax realised by each 31 March, so its unrealised gains and the current year's realised tax are not charged at a window end. This tilts pass/fail toward the strategy: small for short holds, larger for long ones. | Disclosed on every report (beside the windows and the holdout, and as a label) and in the guide. The proper fix: value the strategy as if liquidated at each window's start and end (tax on its open lots and on the year's realised gains), as the benchmark is. |
| No calibrated `k` for square-root slippage (ADR 10). | Size-based slippage is a modelling choice per study. | The report names `k`. |
| A gap in the stored `^NSEI` index (ADR 2). | A short gap (the real data lacks 2019-02-13 and 2019-03-29) is simulated on the previous index close, slightly blurring that day's regime and benchmark; more than 5 missing days in a row that reach the run stop a default run (one wholly before its start does not). | Each carried day is a `BENCH_GAP` warning and is listed in a label; `backtest.checks --scan` lists missing days first (`calendar.noIndexRow`); for a long gap fix the index data, start after it, or use the compat engine for that run. |
| The old ladder could get stuck in cash (not an engine fault). | After a drop of 15% or more, a small account's orders fell under the fixed ₹25,000 minimum, nothing was bought, the NAV stayed flat and the ladder never stepped back (its step up needed the NAV above its 20-day low); the run showed years of flat NAV. | Seen on Beast (calendar clock, from April 2013). The risk manager's cushion rule re-risks as the index recovers, the steps kind lost the NAV-minimum condition, and the minimum order is the lower of the rupee figure and a NAV share (risk ADRs 0008 and 0011); a cap locked at 0% still waits for the owner's restart, simulated by `drawdownRestart`. |
| Rolling windows come from one continuous run. | Windows are not independent tests. | Stated on every report; the holdout is the out-of-sample test. |
| Holdout lock depends on the committed file. | Editing or deleting `backtest/holdout.json` resets it. | The file is committed, so changes show in git history. |
| Charges at today's rates for all years; tax simplified. | Older years' costs are approximate. | Labelled on every report. |
| Prices are split-adjusted. | Quantities are in adjusted units; a circuit-lock tolerance would widen before a big split. | Labelled; locks are off by default. |
| Stocks are named by the symbol they hold now (`backtest/data.py`; kept, owner's decision). | `universe.excludePattern` is matched against today's names, so a company whose name began or stopped matching it later is judged by its name now on every date; and an NSE rename after the holdout start changes a locked run's in-sample `dataHash`. | Rare (the pattern drops rights-entitlement tickers); an HPO study begun before a rename is started again under a new name. |
| Surveillance is not modelled unless the proxy is calibrated. | Entries into flagged names are allowed. | Labelled; `backtest.surv_proxy --calibrate`. |
| A strategy's settings files share its code. | `vol_adjusted_monthly` runs the same `momentum_rotation` code as `regime_weekly`. | Each settings file has its own label (`momentum_rotation.<settings>`), the holdout key, so it has its own holdout record; a variant overlay sets its own `strategy.label`. |

## 12. Glossary

| Term | Meaning |
|---|---|
| Session | One NSE trading day the engine simulates. |
| As-of view (`View`) | What a strategy may read on a session: data cut at that session, its book, cash and open orders. |
| Bucket | LargeCap, MidCap or SmallCap: the universe's size groups, each with its own strategy settings and costs. |
| Traded value | The rupees traded in a stock on a day: that day's own close x volume, whatever came later. The strategy's `value`, the slippage's and the risk manager's average use it. Until 25 Dec 2026 a later demerger lowered it, so a backtest left out stocks the live run bought (N11); results of runs that hold or rank a demerged stock differ from older ones. |
| Point-in-time (PIT) universe | Bucket membership as it was on each rebalance date, ranked by traded value from the market data store, dead names included. |
| Today's names | The current bucket members applied to all of history (survivorship-biased). |
| Overlay | A partial `backtest.json` deep-merged over the config (`--overlay`). |
| Compat profile | `backtest/config/compat.json`: the engine set to the old engine's behaviour. |
| Remainder | The part of an order the volume cap or a circuit lock held back, carried to the next session. |
| Delisting grace | Sessions a held name may go without a row before it is written off (`ledger.delistGraceSessions`). |
| Write-off share | The share of a written-off name's last close that is lost (`ledger.writeOffShare`). |
| TRI | Total-return index: the Nifty 50 with dividends reinvested, the benchmark. |
| Taxed buy-and-hold | The benchmark bought at a window's start with the strategy's post-tax value and taxed on exit at its end. |
| Rolling window | A 3-year span of the post-tax curve, stepped 1 year. |
| Holdout | The last 730 days of data, locked until opened with `--open-holdout`; its start is pinned in `backtest/holdout.json`. |
| Verdict | Pass only if the strategy beats the taxed benchmark on the holdout and in at least `evaluation.windowPassShare` of the windows. |
| Manifest | The run's provenance block in the JSON report. |
| Flat-lock, owner restart | The drawdown cap's 0% lock stops all buying until the owner restarts it (account.json `drawdown.restartFrom`); `drawdownRestart` simulates that owner. |
