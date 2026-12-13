# HPO engine: design

Status: approved by Deba on 13 Dec 2026. Base branch: `claude/backtest-core-rewrite`, now `refactor-layers` (section 14). Work branch: `claude/hpo-engine`. What changed while it was
built is in section 14; the as-built description is `doc/hpo/architecture.md`.

## 1. Intent and why

Deba wants to tune a strategy's settings (hyperparameters) without being fooled by luck. Every design tried so far lost to the
Nifty after tax, and once a single good year made a losing design look profitable. An optimiser makes that danger larger:
the more settings and tries, the more likely the best result is luck. So the engine's job is two things at once: search well,
and refuse to call a result good unless it survives checks for overfitting, with the locked holdout as the last word.

Deba asked for (13 Dec, own words via the channel): analyse the available HPO engines, the repo's old HPO code and its docs;
rebuild the HPO engine from scratch as a professional, independent component that any strategy and any backtest engine can
use to tune settings within reasonable limits; follow the Well-Architected Framework (WAF) and SOLID; update the docs to a
standard; review each build step, then a final Ponytail review and a cleanup run, as in the backtest engine task.

Success: one command tunes a named strategy on the new backtest engine within hard limits, logs every try, runs the four
overfitting checks, and either produces one candidate setting with the exact command to open the holdout, or says plainly
why no setting qualified. Nothing in the HPO core knows about this repo's strategies or engine.

## 2. Decisions Deba made (as stated)

| Topic | Decision |
|---|---|
| Analysis | Open-source engines from their public code only (no REA session on Beast). |
| Search methods | Optuna, behind our own interface (one new library, in the HPO package only). |
| Search space | Each strategy declares its tunable settings and hard limits; a tuning run can only narrow them. |
| Goal | Chosen per run from a list. |
| Overfitting guard | Tune on the data before the locked holdout, then four checks must pass before the holdout may be opened. |
| Limits | Hard caps: at most 200 tries and 8 tuned settings per run; every report shows the strategy's total tries. |
| Branch | New branch from `claude/backtest-core-rewrite`; merges after it. |
| Shape | Separate top-level `hpo/` package with adapters (over "inside backtest/" and "thin Optuna script"). |
| Holdout for a tuned setting | Reopened under the strategy's own name, the study as the reason; reports show the count. |
| Strategies in the first version | `live_rules` and `simple` can be tuned (13 Dec, "Live rules and simple"). |
| Process | Design, plan, a fresh reviewer per build step, final Ponytail review, cleanup run, PR only after asking. |

Carried-over constraints: `app/config` stays as on `main`; live behaviour unchanged; never push `laptop-wip` or
`backtest-data.zip` (public repo); full history lives only on Beast, so long runs are Deba's to start; the repo's CLAUDE.md
rules hold (no `.env`, no orders, no `--force`, `ruff check`, `uv run` from the repo root, offline tests).

## 3. What exists, and what the review found

### 3.1 The repo's old HPO code (on `main`, removed on `simple-design` in a490cde)

Not an optimiser: "HPO runner not built" (the old backtest design doc, now replaced by doc/backtest/architecture.md). It was the harness an optimiser would plug into:

| Module | Job | Keep / drop |
|---|---|---|
| `params.py` + `config/params.json` | 43 tunable settings with low/high/step, written by path into the live risk/analyst configs, validated by the app's own validators; one `le` constraint; random sampling; one-step neighbours; purge from the longest look-back. | Keep the bounds (Deba set `confirmed: true`) as the `live_rules` strategy's hard limits. Drop the path-mutation from the HPO side: the strategy adapter owns it. |
| `walkforward.py` | Holdout carved first; purged rolling 5y/1y/1y folds and anchored folds; `HoldoutRead`. | Drop its holdout (the new engine's `holdout.json` is the one lock). Keep the purge idea and the rolling folds for the retention check. |
| `trials.py` | JSONL registry (trial id, config hash, params, window, metrics, seed, code sha, data hash) and per-trial returns parquet; `Session.evaluate`, `score_holdout`, `gate_report`. | Keep the registry idea; rebuild. Drop `score_holdout` (opening stays in the backtest CLI). |
| `overfit.py` | PBO by CSCV (Bailey et al. 2017), deflated Sharpe (Bailey and Lopez de Prado 2014), OOS/IS retention, neighbourhood plateau, Pareto front, gate. | Keep the four checks (rewritten and tested against known values). Drop the Pareto front (one goal per run). |
| `api.py`, `workers.py` | Public face over the old replay; one-thread workers. | Replaced by the adapter and the HPO runner. |

Weak spots: tied to the old replay and to editing live configs by path; a second holdout lock beside the engine's; the gate
re-ran every tried point one after another; the deflated Sharpe's N counted every distinct set ever logged, with no reset rule;
the neighbourhood was one grid step only. `doc/Parameter_Exposure_Spec.md` (S1) named an `HPO_TDD.md` (S2) that was never written.

### 3.2 Open-source engines (read from their published source: optuna 5.1.0, hyperopt 0.3.0, scikit-optimize 0.10.2, nevergrad 1.0.12; docs for QuantConnect)

- All share one shape: typed search-space objects, an ask/tell loop, a pluggable sampler, and a trial store that survives a
  restart (Optuna `BaseSampler`: `infer_relative_search_space`, `sample_relative`, `sample_independent`, `after_trial`; storages
  in-memory, RDB, journal file; `Study.ask/tell`). scikit-optimize and Nevergrad expose `Optimizer.ask/tell`; Hyperopt `fmin` + `Trials`.
- Optuna has the widest maintained set of samplers (TPE, CMA-ES, GP, NSGA-II/III, QMC, grid, random) and pruners; scikit-optimize
  is no longer maintained; Hyperopt is old; Ray Tune is a distributed scheduler that wraps the others (more than one laptop needs).
- Trading platforms: QuantConnect's cloud optimiser is a grid search over start/end/step with a target and constraints.
- None of them has overfitting checks (PBO, deflated Sharpe, plateau) or a holdout lock. That is the part this repo was ahead on.

## 4. Goals

1. A standalone `hpo` package whose core imports nothing from `app/` or `backtest/` (a test enforces it).
2. Strategies declare tunable settings with hard limits; a study can only narrow them, at most 8 settings, at most 200 tries.
3. One goal per run, picked by name from a registry; optional caps (for example, max drawdown no worse than -35%).
4. Search with Optuna samplers (TPE by default; random, grid, CMA-ES) behind a `Sampler` interface; seeded.
5. Every try logged, resumable after a crash or a stop, and counted towards the strategy's lifetime total.
6. The four checks run on the best try; a pass writes a candidate overlay and the exact holdout command; a fail says which check.
7. Tuning can never read the holdout: the core refuses any window that reaches it, and the engine cuts the data there too.
8. JSON + self-contained HTML report, in the style of the backtest report.
9. Docs: arc42 architecture, decision records (ADRs, Nygard format), a user guide; the same standard as the backtest docs.

## 5. Non-goals and anti-goals

Non-goals: opening the holdout from the HPO engine; changing live behaviour or `app/config`; tuning more than one goal at once
(no Pareto front); distributed runs across machines; tuning strategy code (only declared settings); early stopping of a try
part-way through a run (pruning) in v1, since a backtest has no meaningful intermediate score.

Anti-goals (a failure even if it runs): any route by which a tuning try reads holdout data; a try that isn't logged; a
setting outside the strategy's hard limits; a report that shows a best result without the number of tries behind it; a way to
reset the lifetime try count without it showing in git; an HPO core that imports the repo's engine or strategies.

## 6. Architecture

### 6.1 Packages

```
hpo/                      new uv project (hpo/pyproject.toml): optuna, numpy, pandas; tests offline
  core/                   imports only the standard library, numpy, pandas, optuna (enforced by a test)
    space.py              IntParam, FloatParam, Choice, SearchSpace, constraints, narrowing, neighbours
    study.py              StudySpec (loaded and validated from a JSON file) and the run loop
    objectives.py         goal registry: name -> metric key + direction (+ caps)
    sampler.py            Sampler protocol (ask/tell) + OptunaSampler (TPE, random, grid, CMA-ES)
    store.py              TrialStore: append-only JSONL + per-try daily returns (parquet); resume
    tries.py              lifetime try ledger per strategy (hpo/tries.json, committed)
    gate.py               PBO (CSCV), deflated Sharpe, OOS/IS retention, neighbourhood, combined gate
    ports.py              Evaluator, Tunable, HoldoutGuard protocols and the TrialResult type
    report.py             JSON + HTML report
  adapters/
    swing.py              this repo: Evaluator over the new backtest engine, Tunable over app/strategy, HoldoutGuard over
                          backtest/holdout.json
  run.py                  CLI: --check, run, resume, gate, report
  studies/                example study files (JSON)
```

Dependency direction: `adapters` depends on `core`, `app` and `backtest`; `core` depends on nothing in the repo; `app` and
`backtest` don't depend on `hpo`. Another engine plugs in by writing one adapter that implements the three ports.

### 6.2 Ports (SOLID: dependency inversion, interface segregation)

- `Evaluator.evaluate(params, start, end) -> TrialResult`: one backtest of the strategy with `params` applied, over
  [start, end]. `TrialResult`: daily post-tax returns, metrics dict (flat keys, e.g. `postTax.cagr`, `windows.medianExcess`,
  `windows.share`, `postTax.maxDrawdown`), trade count, manifest (code, config, data hashes). The core never computes returns.
- `Tunable.space(strategy) -> list[dict]`: the strategy's tunable settings and hard limits as plain data (name, kind, low,
  high, step or choices, log scale), plus constraints. The core turns them into `SearchSpace`.
- `HoldoutGuard.first_locked_day() -> date`: the day the holdout starts. The core refuses any window ending on or after it.

### 6.3 The strategy side

`app/strategy/base.py` gains a plain-data `TunableParam` (dataclass, no HPO import) and an optional `tunables()` on a strategy.
`live_rules` declares the 43 settings and bounds of the old `params.json` (Deba confirmed those bounds) with the same paths into
its risk and analyst configs, and applies a parameter set by writing those paths and running the app's own validators, so an
invalid combination is rejected before a run (as the old `Schema.apply`). A strategy with no `tunables()` can't be tuned.
As built, `apply_params` also raises `regime.minRows` to what the slowest regime window needs (`smaSlow` or `momentumDays`, plus
the unknown-regime margin, plus one), so a tuned regime window always has enough rows; the raised value is part of the try key.

### 6.3b The `simple` strategy

Today the simple design is `live_rules` plus the overlay `backtest/config/simple.json`, and the holdout already records it under the
name `simple`. To tune it under its own name and limits, `app/strategy/simple.py` adds a small `Simple` strategy (name `simple`,
version `1`) that reuses `LiveRules` for the trading and adds two things: its own `tunables()`, and a check at build time that the
config carries the simple design's fixed settings (monthly rebalance, no ATR stops, heat cap, drawdown ladder or regime caps, the
same rules in every regime). A `simple` study therefore lists `simple.json` in its overlays, and a config that isn't the simple
design is refused before any run. `simple_keep30` and `simple_no_small` stay overlays: both are points inside `simple`'s limits.
The registry gains `"simple"`; live trading still uses `live_rules`, so live behaviour is unchanged.

Proposed hard limits (each covers today's `simple`, `simple_keep30` and `simple_no_small` values). One setting can write several
config paths: `topN` writes `top_n` for every regime and bucket.

| Setting | Config path(s) | Limits | Today |
|---|---|---|---|
| `topN` | `analyst.strategies.*.*.top_n` | 5 to 20, step 1 | 10 |
| `lookback` | `analyst.strategies.*.*.lookback` | 126 to 273 days, step 21 | 231 |
| `momentumSkipDays` | `analyst.selector.momentumSkipDays` | 0 to 42, step 21 | 21 |
| `volAdjustDays` | `analyst.selector.volAdjustDays` | 63 to 252, step 21 | 126 |
| `keepRank` | `analyst.selector.keepRank` | 10 to 40, step 5; at least `topN` | 20 |
| `largeShare` | `analyst.composition.LargeCap` | 0.4 to 0.7, step 0.1 | 0.5 |
| `smallShare` | `analyst.composition.SmallCap` (0 also sets SmallCap `top_n` to 0) | 0.0 to 0.3, step 0.1 | 0.2 |
| `nameCap` | `risk.sizing.nameCapPct.*` | 0.05 to 0.20, step 0.01 | 0.10 |

MidCap's share is what's left (`1 - largeShare - smallShare`) and must be between 0.2 and 0.5, a constraint like the old `le`.
Fixed, not tunable: the monthly rebalance (weekly churn cost about 2 points a year), the momentum ranker in every regime, the
`minMomentum` floor, the sizing minimums, and stops, heat cap, ladder and regime caps staying off (tuning those turns it back into
`live_rules`).

### 6.4 A study

A study file (`hpo/studies/<name>.json`, validated; unknown keys refuse):

```json
{"name": "live_rules_sizing_v1", "strategy": "live_rules", "overlays": ["backtest/config/compare/pit_0.json"],
 "params": {"sizing.minNewOrderInr": {"low": 2000, "high": 6000}, "selector.lookback.BULL": {}},
 "goal": "windows.medianExcess", "caps": {"postTax.maxDrawdown": {"min": -0.35}},
 "sampler": "tpe", "tries": 120, "seed": 1, "workers": 8}
```

- `params`: at most 8 names; each may narrow low/high (never widen, never break the step grid); `{}` keeps the strategy's limits.
- `goal`: from the registry: `windows.medianExcess` (default when omitted), `windows.share`, `postTax.cagr`, `postTax.sharpe`,
  `postTax.sortino`, `postTax.calmar`, `postTax.maxDrawdown`, `postTax.ulcerIndex` (minimised). Each has a fixed direction.
- `caps`: a try that breaks a cap is logged as infeasible and scored worst.
- `tries`: at most 200. The span is always the in-sample span: from the engine's first known regime to the day before the holdout.

### 6.5 The run loop

1. Load and validate the study; build the space (narrowed); refuse over 8 settings or 200 tries; ask the guard for the holdout start.
2. Resume: read the store; re-tell finished tries to a fresh Optuna study (our store is the one source of truth; Optuna keeps
   nothing on disk). A try that was asked but never finished is asked again.
3. Ask a batch of `workers` settings (TPE with Optuna's constant-liar option for parallel asks); evaluate in a process pool;
   each worker builds the engine data once and reuses it; tell results; append to the store; bump the lifetime count.
4. Stop at `tries`; Ctrl-C stops cleanly after the running batch.
5. Gate the best feasible try (6.6). Write the report; on a pass also write `hpo/data/<study>/candidate.json` (a backtest
   overlay holding the chosen settings) and print the holdout command for the backtest CLI.

### 6.6 The four checks (limits as the old `backtest.json gate`: PBO <= 0.2, deflated Sharpe >= 0.95, retention >= 0.6, plateau share >= 0.8 at 20% tolerance)

- **Luck across tries (PBO, CSCV, 16 blocks):** on the matrix of every try's daily post-tax returns from this study.
- **Deflated Sharpe:** the best try's Sharpe corrected for N = the strategy's lifetime distinct tries (from `hpo/tries.json`).
- **Holds up later (OOS/IS retention):** the best try's own curve cut into rolling 5-year train / 1-year test folds with a purge
  of the longest look-back its settings can use; mean test CAGR over mean train CAGR. No extra runs.
- **Plateau:** one run per neighbour one grid step away in each tuned setting (at most 16 runs), logged and counted as tries;
  passes when at least 80% are within 20% of the best try on the goal.

All four must pass. The report shows each value, its limit, and the lifetime try count.

### 6.7 Holdout and lifetime tries

- The HPO engine never opens the holdout. A passing candidate is opened by Deba with the backtest CLI, under the strategy's own
  name (Deba's decision, 13 Dec: "Reopen under the same name"). For a strategy already opened, the printed command is
  `backtest.run --overlay <candidate> --open-holdout --reopen-holdout "hpo study <name>"`, so `holdout.json` records it as another
  opening with the study as the reason, and every HPO and backtest report shows the opening count. `live_rules`, `simple`,
  `simple_keep30` and `simple_no_small` are already recorded as opened, because their earlier runs went through 2026.
- `hpo/tries.json` (committed, like `holdout.json`): distinct settings tried per strategy, across all studies. It only grows; a
  change shows in git.

### 6.8 Report

`hpo/data/<study>/report.json` and `.html` (self-contained; inline CSS and SVG; no scripts from the internet): summary line (goal,
best value, tries this run, lifetime tries, gate verdict); best settings vs the strategy's defaults; progress of the best value
by try; a scatter of goal vs each tuned setting; the four checks; the trial table; warnings (e.g. failed tries, infeasible share).

## 7. WAF and SOLID

- Reliability: resumable store, atomic writes, a failed try is logged with its error and doesn't stop the study; deterministic
  given the seed and the try order recorded in the store.
- Security: no network during a run; no secrets; reads `app/data` only through the engine; writes only under `hpo/data/` and
  `hpo/tries.json`; nothing pushed by the engine.
- Cost: hard caps; the plateau check is bounded; workers reuse loaded data.
- Operational excellence: `--check` dry run, manifest in every report, clear exit codes (0 ok, 1 failed, 2 busy, 3 gate not met),
  offline tests in CI, the guide.
- Performance: process pool; one data load per worker; Optuna's TPE asks cost milliseconds against minutes per try.
- SOLID: one job per module; new goals, samplers and engines are added without changing the run loop (open/closed); the core
  depends on ports, not on the engine (dependency inversion); three small ports instead of one wide one (interface segregation).

## 8. Testing

Unit tests per module with a fake evaluator (fast, offline); the gate's statistics against hand-computed values; narrowing and
cap refusals; resume after a simulated crash gives the same final store; holdout refusal; an import test that `hpo/core`
imports nothing from `app` or `backtest`; one adapter test on the backtest's synthetic test world; `ruff check`.

## 9. Documentation

`doc/hpo/architecture.md` (arc42 sections 1-12, WAF in quality and cross-cutting), `doc/hpo/adr/NNNN-title.md` (one per decision
in Section 2 plus: own store as source of truth, holdout opened only by the backtest CLI, lifetime try ledger committed),
`doc/hpo/guide.md` (install, write a study, run on Beast, resume, read the report, open the holdout, add a strategy's tunables,
add an engine adapter). CLAUDE.md gains a short HPO section.

## 10. Acceptance

1. All tests pass offline; `ruff check` clean; the core import test passes.
2. A small study on the synthetic world runs end to end, resumes after a stop, and writes the report.
3. On Beast, Deba runs one real study (his to start); timing goes in the guide.
4. Final Ponytail review, then the cleanup pass; PR only after Deba says yes.

## 11. Approaches considered

1. **Separate package with adapters (picked by Deba):** standalone core, three ports, one adapter per engine.
2. Inside `backtest/`: less code, but tied to this one engine.
3. Thin Optuna script: quickest, but not standalone and hard to test.

## 12. My calls (for Deba to check)

1. The old `params.json` bounds become `live_rules`' hard limits, unchanged.
2. Default goal when a study names none: `windows.medianExcess`.
3. Our JSONL store is the source of truth; Optuna runs in memory and is re-told on resume (keeps Optuna swappable).
4. Plateau runs count as tries in the lifetime ledger but not against the 200-try search cap.
5. The retention check uses the best try's own curve (no extra runs); Deba chose "tune, then four checks" over re-tuning per window.
6. Installing Optuna (into the `hpo` project only) waits for Deba's yes.

7. **Sizing minimums' bounds.** The live `minNewOrderInr` (25,000) and `minAdjustmentInr` (10,000) sit outside the old bounds
   (2,000-10,000 and 1,000-5,000, set for the old Rs 1 lakh capital). Their upper limits widen to 30,000 and 15,000 (same steps)
   so today's live values are inside and can be the baseline; the `le` constraint stays.
8. **An overlay can't escape the limits.** A study whose overlays set a tuned setting, or leave a tunable setting at a value outside
   the strategy's hard limits, is refused at `--check`.
9. **Gate statistics.** PBO ranks tries by the Sharpe of their daily post-tax returns (the CSCV paper's standard; the goal can't be
   computed on half-samples). The deflated Sharpe is computed on the try the goal picked. The plateau test uses an absolute
   tolerance per goal, held in the goal registry (e.g. 1 percentage point for excess and CAGR goals, 0.1 for Sharpe-type goals,
   0.1 for the window share, 2 points for drawdown), because a relative tolerance means nothing near zero.
10. **What counts as a distinct try.** The hash of the strategy name plus its resolved risk, analyst and strategy settings. Universe
    and write-off overlays (pit_0/50/100, today) are run conditions, not new tries. `hpo/tries.json` starts with the designs
    already run by hand on this data: `live_rules`, `simple`, `simple_keep30`, `simple_no_small` and the seven ablation variants.
11. **Backtest branch is wrapped, not refactored.** The adapter calls `backtest.run.prepare` and `simulate`. The one change to
    `backtest/` is an optional already-loaded-data argument on `simulate` (so each worker loads the data once), made in coordination
    with the backtest work. `windows.medianExcess` is derived by the adapter from the run's window table.
12. **In-sample start.** One start per study: the latest first-known-regime day over the space's limits, so every try covers the
    same days.
13. **`simple` as its own strategy.** A small `Simple` strategy over `LiveRules` with the limits in 6.3b, rather than an overlay
    with limits kept somewhere else, so the holdout name, the lifetime tries and the limits all sit with the strategy.

## 13. Left to the builder

Module internals, exact Protocol signatures, HTML layout, the parquet layout of stored returns, test fixture sizes, step order.

## 14. Changed during the build

The code is the reference; these points replace the text above where they differ. Items 1 to 6 and 8 each have an ADR in `doc/hpo/adr/`.

1. **Overlays (call 8, ADR 0014).** An overlay may set a tuned setting: that value is the study's starting point and every try
   writes over it (`simple.json` sets every `simple` setting, so the first rule refused every `simple` study). `check_overlays`
   refuses unknown tuned settings, values outside the limits or off the grid, broken constraints, and any overlay that changes
   `evaluation.holdoutFile` or `evaluation.holdoutDays`. The guard reads the holdout from the base config only.
2. **Stuck-in-cash caps (ADR 0015).** `live_rules` can get stuck in cash after a deep drawdown (the ladder caps investment, orders
   fall below the minimum order, buys are refused, the drawdown never recovers). Every study gets default caps
   `exposure.investedShare` >= 0.2 and `exposure.longestCashSessions` <= 252 (sessions in a row with less than 5% invested), so
   such a try is infeasible; a study may name either cap to change it.
3. **Recorded conditions (ADR 0016).** The store records the in-sample span, the effective caps, the study (strategy, overlays,
   params with their narrowing, goal, sampler, seed) and a config fingerprint (backtest config with the overlays, and the overlaid
   risk and analyst configs, without paths or notes). `run`, `resume`, `gate` and `report` refuse any change, naming it. Only
   `tries` and `workers` may change; another worker count is accepted but not bit-identical. Because the holdout is unpinned
   until the first backtest run pins it (any run, not only an opening), until then the span moves as the data grows, so an old study can't be resumed or re-reported after a data update
   (its last `report.json` stays).
4. **Lifetime try key (call 10, ADR 0017).** sha256 of `{"strategy", "risk" minus paths and costs, "analyst" minus paths}` after
   `apply_params` (which may raise `regime.minRows`). Cost ablations under `analyst.costs` (`half_slippage`) count as their own
   try, the conservative side for the deflated Sharpe. Run settings outside risk and analyst (`engine`, `execution`, `fill`,
   `capital`, `strategy.singlePath`) don't change the key; a study fixes them through its overlays and the fingerprint.
5. **No `prepare` (call 11, ADR 0018).** `evaluate` doesn't call `backtest.run.prepare`, which would pin the unpinned holdout; it
   repeats prepare's checks for a locked run. Data is preloaded once per worker process (`simulate(data=...)`); returns are
   indexed by ISO session dates.
6. **Command line (ADR 0019).** Busy is reported before anything about the store is judged. Exit codes 0 ok, 1 failed, 2 busy,
   3 gate not met. Paths holding `"` or `%` are refused, since the printed commands are for `cmd`. The CLI also has
   `seed-ledger`, `--data-dir` and `--ledger`.
7. **Smaller differences.**
   - 6.6: the plateau tolerance is absolute per goal (call 9), not 20%. PBO and the deflated Sharpe's spread of Sharpes use the
     study's feasible search tries, not every try. Plateau neighbours come from the strategy's limits, not the study's box.
   - 6.3: `TunableParam` and `LinearConstraint` live in `app/strategy/tunable.py`; `base.py` documents the optional
     `tunables()`, `read_params()` and `apply_params()`.
   - 6.2: `Tunable` also has `defaults(strategy, overlays)`; `HoldoutGuard` also has `openings(strategy)`.
   - 6.1: the core also has `files.py` (atomic writes shared by the ledger and the report).
   - 6.5: the sampler is rebuilt from the store for every batch and never asks a tried point; when it has no new point the
     study ends short ("the search space ran out").
8. **Engines chosen by name (ADR 0020).** Deba asked that any strategy and any backtest engine can use the HPO engine. A study
   file may name its `engine` (default `swing`); `hpo/engines.py` maps names to adapter modules (`ENGINES`) and defines the
   `Engine` the command line uses (`build_setup`, `holdout_command`, `seeds`, `errors`). The core accepts any engine name and
   records it with the study's conditions; the command line refuses an unknown one. The swing setup and holdout command moved
   from `hpo/run.py` into `hpo/adapters/swing.py`.
9. **New base branch.** The backtest rewrite merged into `refactor-layers` (pull request 31) with later changes, and its
   branch was deleted. The HPO work was moved onto `refactor-layers`; the adapter now takes `app_configs` and `deep_merge`
   from `backtest.config`. app/config is unchanged from that base.
