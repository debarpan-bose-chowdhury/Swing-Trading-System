# HPO engine: architecture (as built)

13 Dec 2026 · Status: built and merged with the backtest engine; the first real study on Beast is still to run.

This document describes the hyperparameter optimisation (HPO) engine as it is built. It follows the arc42 template
(sections 1 to 12). The decisions behind it are in `doc/hpo/adr/`. How to use it is in `doc/hpo/guide.md`. Where an
earlier design note and the code differ, this document follows the code.

Words used throughout:

- A **setting** is one number of a strategy that may be tuned, for example `topN` (how many names a bucket holds).
- A **try** is one backtest with one set of settings.
- A **study** is one tuning job: a JSON file that names the strategy, the settings to tune, the goal and how many tries.
- The **holdout** is the last two years of data, locked by `backtest/holdout.json`. Tuning never reads it.

## 1. Introduction and goals

### What it does

The engine tunes a strategy's settings on the backtest engine without being fooled by luck. One command runs a study:
it tries up to 200 sets of settings, logs every try, picks the best one and runs four checks for overfitting. If all four
pass, it writes one candidate overlay and prints the exact command that opens the holdout. If not, it says which check
failed, or why no setting qualified.

The danger it guards against: the more settings and tries, the more likely the best result is luck. Every design tried so
far lost to the Nifty after tax, and once a single good year made a losing design look profitable. So the engine searches
well and is strict about what it calls good.

### Quality goals

| Priority | Goal | What it means here |
|---|---|---|
| 1 | No look at the holdout | No try reads a day on or after the holdout start. The core refuses any window that reaches it, and the backtest engine cuts the data there too. |
| 2 | Honest results | Every try is logged and counted for life. A best result never shows without the number of tries behind it. Four checks must pass. |
| 3 | Survives a crash | A stop or a crash loses no finished try and runs none twice. `resume` carries on. |
| 4 | Independent | The core knows nothing about this repo's strategies or backtest engine. Another engine plugs in through three small interfaces, an `Engine` object and one line in `hpo/engines.py`. |
| 5 | Bounded cost | At most 8 settings and 200 tries a study. The plateau check adds at most 16 runs. |

### Stakeholders

| Who | Expects |
|---|---|
| Deba (owner, the only user) | One command per study; plain messages; a run on Beast that can be stopped and resumed; a candidate only when it is likely real. |
| Claude (builder and reviewer) | Clear module jobs, offline tests, rules that code enforces rather than habit. |

## 2. Constraints

| Constraint | Why |
|---|---|
| Python 3.12, `uv`, a separate project in `hpo/pyproject.toml` | Optuna and `cmaes` are installed into the HPO project only, so the live app never depends on them. |
| numpy 2.5.3, pandas 3.0.6, pyarrow 26.0.1 pinned in the HPO project | The same versions as the backtest lock, so the engine behaves as it does under `backtest/`. |
| `app/config/*` unchanged; live behaviour unchanged | Live trading must not move because of tuning. |
| Never read `.env`, never place orders, never push, never `--force` | Repo rules (CLAUDE.md). |
| Windows on Beast | Beast runs Windows and `cmd`. The process pool uses `spawn`; the lock uses no `fcntl`; printed commands quote for `cmd`. |
| Offline tests | Tests use fakes and the backtest's synthetic world. |
| Writes only under `hpo/data/` (git-ignored) and `hpo/tries.json` (committed) | Tuning must not touch `app/`, `backtest/` or the holdout file. |
| `hpo/core/` imports only the standard library, numpy, pandas and optuna | A test (`tests/hpo/test_boundary.py`) enforces it. |

## 3. Context and scope

The engine sits between the person running a study and the backtest engine. It reads the strategy's declared settings from
the Strategy SDK (`strategy_sdk.api.settings_space`, the strategy loaded from `STRATEGY_HOME`), runs tries through `backtest/run.py`, reads (never writes) `backtest/holdout.json`, and writes its own
files.

```mermaid
flowchart LR
    deba([Deba, on Beast or the laptop])
    hpo[HPO engine<br/>hpo/]
    bt[Backtest engine<br/>backtest/]
    app[Strategies and configs<br/>STRATEGY_HOME via strategy_sdk, app/config]
    data[(Market data<br/>store, read only)]
    holdout[(Holdout lock<br/>backtest/holdout.json)]
    ledger[(Lifetime try ledger<br/>hpo/tries.json, in git)]
    out[(Study files<br/>hpo/data/STUDY/)]

    deba -- "hpo.run --check / run / resume / gate / report" --> hpo
    hpo -- "one backtest per try" --> bt
    hpo -- "declared settings and their values" --> app
    bt -- "reads" --> data
    bt -- "uses the strategy and configs" --> app
    hpo -- "reads the start and the run label's openings count" --> holdout
    hpo -- "adds try keys" --> ledger
    hpo -- "store, report, candidate" --> out
    deba -- "runs the printed holdout command" --> bt
    bt -- "records an opening" --> holdout
```

In scope: tuning declared settings of a named strategy over the in-sample span, logging, resuming, the four checks, the
report and the candidate overlay.

Out of scope: opening the holdout (the backtest CLI does that, run by Deba); changing live configs; tuning more than one goal
at once; runs across several machines; stopping a try part way through (a backtest has no useful score until it ends);
tuning strategy code.

## 4. Solution strategy

| Problem | Approach |
|---|---|
| Search well | Optuna samplers (TPE by default; random, grid, CMA-ES) behind our own `Sampler` interface (ADR 0002). |
| Keep the core independent | Ports and adapters: the core talks to the outside only through `Evaluator`, `Tunable` and `HoldoutGuard` (ADR 0007). |
| Keep settings sane | Each strategy declares its settings and hard limits; a study can only narrow them (ADR 0003). |
| Avoid being fooled by luck | Tune before the holdout, then four checks must all pass (ADR 0005). Every try counts for life (ADR 0013). |
| Survive a crash | Our own append-only store is the one source of truth; Optuna is rebuilt from it for each batch (ADR 0011). |
| Use Beast's cores | A `spawn` process pool, one evaluator and one data load per worker (ADR 0018). |
| Never peek | The guard gives the holdout start, the core refuses windows that reach it, the evaluator never pins the holdout, and only the backtest CLI opens it (ADR 0012). |

## 5. Building block view

### Level 1: containers

```mermaid
flowchart TB
    subgraph hpo["hpo/ (its own uv project)"]
        cli["run.py<br/>command line"]
        engines["engines.py<br/>engines by name"]
        adapters["adapters/swing.py<br/>this repo's ports"]
        core["core/<br/>engine logic, no repo imports"]
        studies["studies/*.json<br/>example studies"]
    end
    strategy["strategy_sdk/<br/>settings_space, Param"]
    backtest["backtest/<br/>run.py, engine, holdout"]

    cli --> core
    cli --> engines
    engines -. loads by name .-> adapters
    adapters --> engines
    adapters --> core
    adapters --> strategy
    adapters --> backtest
    cli -. reads .-> studies
```

Dependency direction: `run.py` and `adapters` depend on `core` and `engines.py`; `run.py` reaches an adapter only through
`load_engine`, which imports the one a study names; `core` depends on nothing in the repo; `strategy_sdk/`, `app/` and `backtest/` don't
depend on `hpo`.

### Level 2: the core (`hpo/core/`)

| Module | Job |
|---|---|
| `ports.py` | The three ports (`Evaluator`, `Tunable`, `HoldoutGuard`), `EvaluatorFactory` and `TrialResult` (one try's daily returns, metrics, trade count, lifetime try key, longest look-back and manifest). |
| `space.py` | Settings (`IntParam`, `FloatParam`, `Choice`) with limits and a step grid, `LinearConstraint`, `SearchSpace` with narrowing, subsets (a constraint that reaches an untuned setting is folded onto its fixed value) and one-step neighbours. |
| `objectives.py` | The goal registry (metric, fixed direction, absolute plateau tolerance), the metrics a cap may name, the default stuck-in-cash caps, and `score`. |
| `study.py` | Loads and checks a study file; refuses unknown keys, more than 8 settings, more than 200 tries; puts the study's caps over the default caps. |
| `sampler.py` | `OptunaSampler`: asks a batch of new points on the grid that meet the constraints and were never tried; a fresh Optuna study per batch, re-told from history; falls back to untried grid points when Optuna keeps repeating. |
| `store.py` | `TrialStore`: `trials.jsonl` (one line per event), `returns/<number>.parquet`, `conditions.json`; `exclusive_lock`, a lock file holding the owner's process id, taken over when that process is gone. |
| `tries.py` | `TryLedger`: the lifetime try keys per strategy in `hpo/tries.json`; only grows; locked for every read and add. |
| `gate.py` | The four checks (PBO by CSCV, deflated Sharpe, retention, plateau share) and `Gate.judge`. |
| `runner.py` | The run loop: `run_study`, `gate_study`, the recorded conditions, the `spawn` pool and Ctrl-C handling. |
| `report.py` | The report as JSON and one self-contained HTML page. |
| `files.py` | Atomic text writes, with a retry for Windows when a reader holds the file; `loads_unique`, a JSON read that refuses a key given twice (study files and the ledger). |

### Level 2: the adapter (`hpo/adapters/swing.py`)

| Piece | Job |
|---|---|
| `SwingTunable` | A strategy's declared settings and limits (`strategy_sdk.api.settings_space`) under the study's ties, and their values with the overlays applied (`defaults`); `expand` writes a tie into each of its settings. The SDK declares no constraints between settings: a combination the strategy refuses is a failed try. |
| `SwingGuard` | The holdout start: pinned in the holdout file, else what a run would pin for the index's last date (`peek_start`, which writes nothing). The holdout file and length come from the base config only. Also the openings count of the run's label (`NAME.SETTINGS`, or an overlay's `strategy.label`), which is what the backtest records openings under. |
| `SwingEvaluator` / `SwingFactory` | Runs one try on the backtest engine with the settings written into the run's `strategy.params`; loads the point-in-time data once per worker; returns post-tax daily returns indexed by ISO session date, the metrics, and the exposure metrics. The factory pickles, for the `spawn` pool. |
| `try_key` | The lifetime try key: the run's label, every setting the try runs with, the cost model and the account file's SHA-256 (ADR 0017). |
| `config_fingerprint` | sha256 of what a study runs on: backtest.json with the overlays (without paths and notes), the strategy's resolved settings, the cost model, the strategy folder's fingerprint, the Evaluator's settings (`evaluator/config.json`) and the account file's SHA-256, plus `in_sample_inputs` (ADR 0016). |
| `in_sample_inputs` | The data hash of the point-in-time data and its membership cut before the holdout, hashes of the dividends, TRI rows and trading calendar days before it, `ENGINE_VERSION` and the strategy's `version` (labels), and `codeHash`: sha256 of the repo's Python files the adapter's imports reach (`code_files`: an `ast` walk from `hpo/adapters/swing.py`; repo-relative paths, CRLF read as LF). |
| `check_overlays`, `check_span`, `in_sample_start` | The checks before a study starts (ADR 0014) and its first day. |
| `candidate_overlay` | The best try's settings as `strategy.params` (ties written out), written as the candidate overlay. |
| `SwingEngine` (`ENGINE`) | The adapter as an engine for the command line: the study's setup, the `backtest.run` holdout command, the designs already run by hand, and the backtest's refusals (ADR 0020). |

### Level 2: engines by name (`hpo/engines.py`)

`Engine` (what the command line needs from an engine), `Setup` (a study's ports, first day, candidate overlay and config
fingerprint), `ENGINES` (name to `"module:attribute"`, today only `swing`), `load_engine` (imports one engine) and
`shell_arg` (the quoting rule for printed commands).

### Level 2: the strategy side (`strategy_sdk/`)

A strategy's `params` section declares each setting (`Param`: kind int, float, bool or choice, limits, step, options);
`strategy_sdk.api.settings_space(cls)` returns them, and building the strategy with a try's values checks them and runs the
strategy's own checks. Nothing in `strategy_sdk/` imports `hpo`. A study's lifetime tries are counted under the strategy's name;
`hpo/hand_run_designs.json` names the earlier names a strategy carries (`momentum_rotation`: `live_rules` and `simple`).

### Level 2: the command line (`hpo/run.py`)

`--check`, `run`, `resume`, `gate`, `report` and `seed-ledger`; options `--data-dir` and `--ledger` (a study counted in
any ledger but `hpo/tries.json` writes no candidate and prints no holdout command). It loads the engine the
study names (default `swing`), builds the study's setup through it, maps errors to exit codes, installs the Ctrl-C handler,
writes the candidate and the report, and prints the engine's holdout command on a pass.

## 6. Runtime view

### Run a study

1. Load and check the study file. Refuse paths holding `"` or `%`.
2. Check the overlays against the strategy's limits; build the strategy's space and narrow it to the study's box.
3. Ask the guard for the holdout start. The in-sample span runs from the study's start to the day before the holdout.
   The start is the latest first ready day (`backtest.run.first_ready`: the strategy's schedule says `RunPlan.ready`) over
   up to 40 probes: the defaults, each tuned setting alone at each end of the strategy's limits (every option of a choice),
   then all at their lows and all at their highs (the strategy's limits, not the study's narrowed box, since plateau
   neighbours may step one past the box; a combination the strategy refuses is skipped), so every try covers the same days.
4. Check that an imported TRI covers the span.
5. Take the study's lock. A second run of the same study stops here with exit 2.
6. Check the store: `run` needs an empty one, `resume`, `gate` and `report` a started one. Record the conditions on the
   first run, or refuse a store whose conditions changed.
7. Search in batches of `workers` tries:
   1. Build a fresh sampler from the finished search tries, in number order, seeded from the study's seed and the batch.
   2. Ask up to `workers` new points. Write them to the store as asked, in one append.
   3. Run them (in this process for one worker, else in the `spawn` pool).
   4. As each one finishes: if its backtest ran, add its try key to the ledger; then write its result (`ok`,
      `infeasible` or `failed`).
   5. Stop when the study has its tries, when the sampler says the space is used up, or after a Ctrl-C.
8. Gate the best feasible try: run its one-step neighbours (within the strategy's limits) that no try holds yet as
   plateau runs, then judge the four checks.
9. Still holding the study's lock: write `candidate.json` on a pass under the lifetime ledger (else remove an old one),
   then `report.json` and `report.html`. Then print the message, and on such a pass the holdout command. Exit 0, 1 or 3.

```mermaid
sequenceDiagram
    participant D as Deba
    participant C as run.py
    participant R as runner
    participant S as store
    participant P as worker pool
    participant L as ledger
    D->>C: run STUDY
    C->>R: run_study
    R->>S: lock, check store, record conditions
    loop each batch
        R->>R: fresh sampler from history, ask points
        R->>S: asked (one append)
        R->>P: evaluate points
        P-->>R: result or error, as each finishes
        R->>L: add try key
        R->>S: finished
    end
    R->>P: plateau runs
    R->>R: four checks
    R->>C: finish(Outcome), lock still held
    C->>S: candidate.json, report.json, report.html
    R-->>C: Outcome
    C-->>D: message, holdout command on a pass, exit code
```

### Resume after a stop or a crash

The store holds an `asked` line for every try started and a `finished` line for every try done. `resume` re-runs the
asked but unfinished tries with the same numbers and settings, then carries on. Each batch's sampler is built from the
store alone, so a resumed study asks what a straight run would have asked (with the same worker count). A try's key goes
into the ledger before its result is written, so a crash between the two re-runs the try and adds the same key again,
which changes nothing.

### A try that fails

When the backtest raises (the strategy refuses the combination when it is built, with the Strategy SDK's `SettingsInvalid`, or the engine refuses the run), the try is logged as
`failed` with the error text and scored worst. It is not a lifetime try. The study goes on.

### Ctrl-C

The first Ctrl-C sets a stop flag: the study stops once the running tries are recorded (exit 1, with the resume command).
Workers ignore Ctrl-C, so a running backtest finishes. A stop during the last search batch goes on to the gate, but the
gate starts no plateau run once stopped: if a neighbour of the best try still needs a run it exits 1 ("Stopped during the
plateau runs"), and resuming the study finishes the gate. Only a study with fewer than 2 qualified tries (no setting
qualified) or whose best try's neighbours have all run gets its verdict then. A second Ctrl-C stops at once: a try running
in the main process is dropped, a worker pool still lets its running tries end, and the dropped tries run again on resume.

## 7. Deployment view

| Where | What runs | Notes |
|---|---|---|
| Beast (Windows PC, many cores) | Real studies: `uv run --project hpo python -m hpo.run run STUDY` from the repo root, in `cmd`. | Holds the full market history. Long runs are Deba's to start. Typical study: 8 workers. |
| Laptop | Tests, `--check` on whatever data it holds, small studies. | Tests need no market data. |

Inside one run: the main process holds the store, the ledger and the sampler. With `workers` above 1 a `spawn` process
pool starts `min(workers, CPU count)` processes (a batch of `workers` tries then queues on fewer); each builds one `SwingEvaluator` (one data load) and caps its native threads to one. Only
the main process writes files.

Files on disk:

```
hpo/data/<study>/          git-ignored
  .lock                    the study lock (process id), while a run holds it
  trials.jsonl             one line per event (asked, finished)
  returns/<number>.parquet each finished try's daily post-tax returns
  conditions.json          what the tries were scored under
  report.json, report.html the report
  candidate.json           only while the last gate passed
hpo/tries.json             committed; lifetime try keys per strategy
hpo/tries.json.lock        while a run reads or adds keys
```

## 8. Cross-cutting concepts

### Holdout safety (WAF: security)

- The guard reads the holdout's start and length from the base `backtest.json` only. An overlay that changes
  `evaluation.holdoutFile` or `evaluation.holdoutDays` is refused (by `backtest.run.load_config`, for every backtest run). An
  overlay may set `strategy.label`: the backtest records holdout openings under the run's label, and the guard counts them under
  that same label, so the study's openings count and the printed command's `--reopen-holdout` follow it.
- The core refuses a span that reaches the holdout, and refuses a try whose returns reach it (logged as failed).
- The evaluator never calls `backtest.run.pin`, which pins an unpinned holdout. It repeats `backtest.run.validate`'s checks
  for a locked run and the engine cuts the data at the holdout start.
- The engine never opens the holdout. It prints the command, and Deba runs it.

### Security and privacy (WAF: security)

No network during a run, no secrets, no `.env`. Market data is read only through the backtest engine. Writes go only to
`hpo/data/` and `hpo/tries.json`. Nothing is pushed by the engine. Text in the HTML report is escaped, and it holds no links
or scripts.

### Persistence and atomic writes (WAF: reliability)

- `trials.jsonl` is append-only, one line per event, each append synced to disk. A torn last line from a crash is mended.
- Returns files are written to a temp name and moved into place.
- `conditions.json`, the reports, the candidate and `hpo/tries.json` are written to a temp file, synced, then moved over the
  target. On Windows the move is retried for a moment when a reader holds the file.

### Locks (WAF: reliability)

A lock is a file that holds the owner's process id from the moment it exists: the id is written to a temp file next to it, which
is then linked to the lock's name (renamed on Windows), and that fails if the lock exists. So a run killed while taking the lock
leaves at most its temp file (`.<lock>.<pid>.<thread>.tmp`, removed by the next run to take the lock), never an empty lock that
keeps later runs busy. A disk that can't hard-link (FAT, some network mounts) refuses the link with a permission error, read as
busy; the data folders are on local disks. A lock whose process is gone is taken over, under a guard file made the same way
(`<lock>.takeover`, holding the taker's process id) and only if it still holds the id judged stale, with a warning naming that
id. So is a lock whose live process started more than 2 s after the lock was last written: it can't have written it, so the id
was reused after a restart (CONVENTIONS §3). The start is Windows' creation time, which a clock step can't move; where it can't
be read (off Windows, no access) a live id stays busy. A guard whose process is gone, or was reused, is removed the same way,
with a warning. A lock or guard holding no process id is taken over once the machine has restarted since it was written; until
then it is busy. No `fcntl`, so it works on Windows. The study lock is taken once per command and fails at once (exit 2). The
ledger lock is taken for every read and add and waits up to 10 seconds.

### Recorded conditions (WAF: reliability)

The first run records the in-sample span, the caps, the study (strategy, overlays, settings with their narrowing, goal,
sampler, seed, engine), the ledger's path relative to the repo root and a fingerprint of the configs and the in-sample inputs (data
with its point-in-time membership, dividends, TRI and trading calendar before the holdout, engine and strategy versions, and the code the adapter's imports reach). `run`, `resume`, `gate` and `report` refuse a store whose
conditions changed, naming the change. Only `tries` and `workers` may change (ADR 0016).

### Determinism (WAF: reliability)

Backtests are deterministic. Each batch's sampler is seeded from the study's seed and the batch number and re-told the
store's history, so a study gives the same tries on a rerun with the same worker count. The sampler never asks a point
already tried, since a repeat would only waste a try.

### Error handling (WAF: operational excellence)

A refusal is one line on stderr and exit 1. A busy study or ledger is exit 2. A gate not met, a missing upstream input (an
engine error the engine names as one of its `gates`), or no setting qualified, is exit 3. A try's own error is logged with the try and doesn't stop the study.

### Cost control (WAF: cost optimisation)

Hard caps of 8 settings and 200 search tries. The plateau check runs at most two neighbours per tuned setting (at most 16
runs); they count as lifetime tries but not against the 200. Workers reuse their loaded data.

### Performance (WAF: performance efficiency)

A process pool over Beast's cores; one data load per worker; one native thread per worker. Optuna's asks cost
milliseconds against minutes per backtest, so a fresh sampler per batch costs nothing that matters.

### Design principles (SOLID)

One job per module. New goals, samplers and engines are added without changing the run loop (open/closed). The core
depends on ports, not on the engine (dependency inversion). Three small ports instead of one wide one (interface
segregation).

## 9. Architecture decisions

Each decision has an ADR in `doc/hpo/adr/` (Nygard format: title, status, context, decision, consequences).

| ADR | Decision |
|---|---|
| [0001](adr/0001-analyse-engines-from-public-code.md) | Analyse open-source engines from their public code only |
| [0002](adr/0002-optuna-behind-our-own-interface.md) | Optuna behind our own sampler interface |
| [0003](adr/0003-strategies-own-their-limits.md) | Strategies own their limits; a study can only narrow them |
| [0004](adr/0004-one-goal-per-study.md) | One goal per study, picked from a registry |
| [0005](adr/0005-tune-before-the-holdout-then-four-checks.md) | Tune before the holdout, then four checks |
| [0006](adr/0006-hard-caps-and-lifetime-count.md) | Hard caps of 8 settings and 200 tries; reports show lifetime tries |
| [0007](adr/0007-separate-package-with-ports-and-adapters.md) | A separate `hpo` package with ports and adapters |
| [0008](adr/0008-reopen-holdout-under-strategy-name.md) | A tuned candidate opens the holdout under the strategy's own name |
| [0009](adr/0009-live-rules-and-simple-first.md) | `live_rules` and `simple` were the first tunable strategies (superseded: every Strategy SDK strategy is tunable through its declared settings) |
| [0010](adr/0010-branch-and-build-process.md) | Branch and build process |
| [0011](adr/0011-own-store-is-the-source-of-truth.md) | Our own trial store is the source of truth |
| [0012](adr/0012-only-the-backtest-cli-opens-the-holdout.md) | Only the backtest command line opens the holdout |
| [0013](adr/0013-lifetime-try-ledger-committed.md) | The lifetime try ledger is committed to git |
| [0014](adr/0014-overlays-may-set-tuned-settings.md) | An overlay may set a tuned setting; no overlay may move the holdout |
| [0015](adr/0015-stuck-in-cash-caps.md) | Default caps make a try stuck in cash infeasible |
| [0016](adr/0016-store-records-its-conditions.md) | The store records the conditions its tries were scored under |
| [0017](adr/0017-what-counts-as-one-lifetime-try.md) | What counts as one lifetime try |
| [0018](adr/0018-evaluator-skips-prepare-and-preloads-data.md) | The evaluator skips `prepare` and loads data once per worker |
| [0019](adr/0019-busy-first-exit-codes-cmd-safe-paths.md) | Busy first, four exit codes, and paths safe for `cmd` |
| [0020](adr/0020-engines-are-chosen-by-name.md) | Engines are chosen by name |

## 10. Quality requirements

Grouped by the pillars of the Well-Architected Framework (WAF).

| Pillar | Scenario | How the build meets it | Checked by |
|---|---|---|---|
| Reliability | Ctrl-C or a crash in the middle of a batch, then `resume`. | No finished try is lost or run twice; unfinished ones re-run with the same settings; the ledger doesn't count a re-run twice. | `tests/hpo/test_runner.py` |
| Reliability | A try's backtest raises. | Logged as `failed` with the error, scored worst, not a lifetime try; the study goes on. | `tests/hpo/test_runner.py` |
| Reliability | The study file, an overlay or the data changed since the tries were scored. | Every command refuses the store, naming the change. | `tests/hpo/test_runner.py`, `tests/hpo/test_cli.py` |
| Security | Any route by which a try could read a holdout day. | Refused by the guard, the core, the evaluator and the engine's own cut; an overlay can't move the holdout. | `tests/hpo/test_swing_adapter.py`, `tests/hpo/test_runner.py` |
| Security | The HPO engine opens or pins the holdout. | It never calls `pin` or the opening code; the synthetic-world tests assert `backtest/holdout.json` is unchanged. | `tests/hpo/test_cli.py` |
| Operational excellence | Deba wants to know a study will run before a long run. | `--check` builds everything and writes nothing. | `tests/hpo/test_cli.py` |
| Operational excellence | Two runs of the same study at once. | The second exits 2 with one busy line and writes nothing; the lock has no `fcntl`. | `tests/hpo/test_store.py`, `tests/hpo/test_cli.py` |
| Operational excellence | Fewer than two feasible tries, or every try breaks a cap. | "no setting qualified" with the reason, exit 3, no `candidate.json`. | `tests/hpo/test_runner.py` |
| Cost optimisation | A study asks for more. | More than 8 settings or 200 tries is refused at load. | `tests/hpo/test_study.py` |
| Performance efficiency | Use all of Beast's cores. | `spawn` pool with picklable factories; one data load per worker. | `tests/hpo/test_runner.py` (`workers=2`) |
| Independence | The core imports the repo's engine or strategies. | A test parses every core module's imports. | `tests/hpo/test_boundary.py` |
| Statistics | The checks compute what the papers say. | Checked against hand-computed values. | `tests/hpo/test_gate.py` |

Gate limits: PBO at most 0.2 (CSCV, 16 blocks); deflated Sharpe at least 0.95 with N the strategy's lifetime tries;
retention at least 0.6 on rolling 5-year train and 1-year test folds stepped 1 year with a purge of the longest look-back;
plateau share at least 0.8. All four must pass.

## 11. Risks and technical debt

| Item | Effect | What to do |
|---|---|---|
| The first `spawn` run with several workers, and Ctrl-C with several workers on Windows, are untested until the Beast smoke test. | A Windows-only surprise could stop the first real study. | Run a small study with 2 workers on Beast first; press Ctrl-C once in it. |
| A second Ctrl-C drops the results of tries still running in the pool. | Those tries run again on resume (no loss of finished tries, only time). | Press Ctrl-C once and wait. |
| The holdout is unpinned until the first backtest run (any `backtest.run`, not only an opening) pins it, so until then its start moves as the data grows. | After a data update an old study can't be resumed or re-reported; its last `report.json` stays. | Start a new study under a new name after a data update. |
| The fingerprint's data hash names each stock by the symbol it holds now (`backtest/data.py`; kept, owner's decision). | An NSE rename after the holdout start changes the in-sample data hash, so `resume`, `gate` and `report` refuse a study begun before it. | Start a new study under a new name after a rename. |
| A crash inside a lock take-over, between creating the guard file `<lock>.takeover` and writing its process id, leaves a guard holding no id. | That lock gives exit 2 until the guard is removed or the machine restarts. | Delete the file the message names when no run is going. |
| Off Windows the lock reads no process start time (CONVENTIONS §3). | A study lock whose process id a restart gave to another running process gives exit 2. | Delete the `.lock` the message names when no run is going. |
| A guard left by a crash is cleared by reading it and then deleting it (app and hpo alike). | If two runs find the same dead guard at the same moment, both can take the lock over. It needs a crash inside a take-over, then two runs starting together. | Accepted: rare, and the next run sees one holder again. |
| PBO uses the feasible search tries only; a study with few feasible tries has a weak PBO. | PBO may fail or be noisy for small studies. | Use enough tries (the examples use 120). |
| The deflated Sharpe's N counts every distinct try for life, cost ablations included. | N only grows, so later studies face a harder bar. | Intended: counting more is the conservative side. |
| A temp parquet file from a crash is not cleaned up. | A stray file in `returns/`. | Harmless; delete it by hand if it bothers you. |

## 12. Glossary

| Term | Meaning |
|---|---|
| Adapter | Code that implements the ports for one engine; here `hpo/adapters/swing.py`. |
| Cap | A limit on a metric (for example max drawdown no worse than -35%); a try that breaks it is infeasible and scores worst. |
| Candidate | `candidate.json`: a backtest overlay holding the best try's settings, written only when the gate passes. |
| CSCV | Combinatorially symmetric cross-validation: split the days into 16 blocks, pick every half as in-sample, and see how the in-sample best does in the other half. |
| Deflated Sharpe | The probability that the best try's true Sharpe beats the best of N tries by luck alone (Bailey and Lopez de Prado 2014). |
| Fingerprint | A hash of the configs a study runs on; a change refuses resume. |
| Holdout | The locked last two years (730 calendar days) of data, recorded in `backtest/holdout.json`. |
| In-sample span | From the study's first day to the day before the holdout. |
| Infeasible | A try that finished but broke a cap or lacks the goal metric. |
| Lifetime tries | The number of distinct try keys of a strategy in `hpo/tries.json`, across all studies and the designs run by hand. |
| Overlay | A partial `backtest.json` merged over the config, for example `backtest/config/vol_adjusted_monthly.json`. |
| PBO | Probability of backtest overfitting (Bailey et al. 2017). |
| Plateau run | A run of one of the best try's neighbours, one grid step away in one setting, for the plateau check. |
| Port | One of the three interfaces the core talks through: `Evaluator`, `Tunable`, `HoldoutGuard`. |
| Retention | Mean test CAGR over mean train CAGR across rolling folds of the best try's own curve. |
| Sampler | What picks the next settings to try (TPE, random, grid, CMA-ES). |
| Store | A study's folder under `hpo/data/`: the one record of its tries. |
| TPE | Tree-structured Parzen estimator, Optuna's default sampler. |
| Try key | sha256 of a try's strategy and resolved configs; the lifetime ledger counts distinct keys. |
