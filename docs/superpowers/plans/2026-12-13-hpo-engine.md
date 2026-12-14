# HPO Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A standalone `hpo` package that tunes a strategy's declared settings on the new backtest engine within hard limits, logs every try, runs four overfitting checks and either writes one candidate overlay with the exact holdout command or says which check failed.

**Architecture:** `hpo/core/` (space, objectives, study spec, sampler, store, ledger, gate, runner, report) imports only the standard library, numpy, pandas and optuna, and talks to the outside through three ports (`Evaluator`, `Tunable`, `HoldoutGuard`). `hpo/adapters/swing.py` implements the ports over `backtest/run.py` and `app/strategy/`. Strategies own their limits: `app/strategy/` gains `TunableParam`, `LinearConstraint` and `tunables()`/`apply_params()` on `LiveRules` and a new `Simple`.

**Tech Stack:** Python 3.12, numpy, pandas 3, pyarrow, optuna 5.x (+ `cmaes` for the CMA-ES sampler), pytest, ruff, `uv` with a new `hpo/pyproject.toml`.

**Spec:** `docs/superpowers/specs/2026-12-13-hpo-engine-design.md` (approved 13 Dec 2026).

## Global Constraints

- `app/config/*` stays byte-identical to `main`; live behaviour unchanged: `uv run pytest tests/app` green after every task that touches `app/`.
- Never read, print or commit `.env`; never place orders; never use `--force`; never push `laptop-wip` or `backtest-data.zip`; commit by path only.
- `ruff check` passes after every task (line length 160, py312). Tests are offline.
- New dependencies only in `hpo/pyproject.toml`: `optuna`, `cmaes`, plus `numpy`, `pandas>=3.0`, `pyarrow>=20` and a path dependency on `../backtest`. Installing them waits for Deba's yes (Task 0).
- `hpo/core/` imports nothing from `app`, `backtest`, `hpo.adapters` or `hpo.run` (enforced by a test).
- Hard caps: at most 8 tuned settings and 200 search tries per study; a study can only narrow a strategy's limits (never widen, never leave the step grid).
- Goals (direction fixed): `windows.medianExcess` (default, max), `windows.share` (max), `postTax.cagr` (max), `postTax.sharpe` (max), `postTax.sortino` (max), `postTax.calmar` (max), `postTax.maxDrawdown` (max, a negative fraction), `postTax.ulcerIndex` (min).
- Plateau tolerance is absolute per goal: 0.01 for `windows.medianExcess` and `postTax.cagr`; 0.1 for `postTax.sharpe`, `postTax.sortino`, `postTax.calmar` and `windows.share`; 0.02 for `postTax.maxDrawdown`; 0.02 for `postTax.ulcerIndex`.
- Gate limits: PBO <= 0.2 (CSCV, 16 blocks); deflated Sharpe >= 0.95 with N = the strategy's lifetime distinct tries; OOS/IS retention >= 0.6 on rolling 5-year train / 1-year test folds stepped 1 year with a purge of the longest look-back; plateau share >= 0.8. All four must pass.
- The HPO engine never opens or pins the holdout and never reads a day on or after its start. Plateau runs count in the lifetime ledger, not against the 200-try cap.
- Exit codes: 0 ok, 1 failed, 2 busy, 3 gate not met.
- Writes only under `hpo/data/` (git-ignored) and `hpo/tries.json` (committed, only grows).
- Lifetime try identity: sha256 of canonical JSON of `{"strategy": name, "risk": risk minus paths and costs, "analyst": analyst minus paths}` after params are applied; universe and write-off overlays don't change it.

## Review Focus

1. Ctrl-C (or a crash) in the middle of a batch, then `resume`: no finished try is lost or run twice, the unfinished ones are re-run with the same settings, and the lifetime ledger doesn't count a re-run twice. (Task 6 test.)
2. A try whose backtest raises (an app validator rejects the combination, the engine refuses): logged as `failed` with the error text, scored worst, not counted as a lifetime try, and the study goes on. (Task 6 test.)
3. Fewer than two feasible finished tries, or every try breaking a cap: the gate says "no setting qualified" with the reason, exit 3, and no `candidate.json`. (Task 6 test.)
4. Two runs of the same study at once: the second exits 2 with a "busy" message and writes nothing; the lock works on Windows too (no `fcntl`). (Task 3 and Task 11 tests.)
5. The process pool uses the `spawn` start method on every platform (Beast runs Windows), so the evaluator factory and everything it carries must pickle. (Task 6 test with `workers=2`.)

---

### Task 0: Environment (needs Deba's yes before running)

- [ ] **Step 1:** Create `hpo/pyproject.toml` (project `swing-trading-hpo`, `requires-python >=3.12`, dependencies `swing-trading-backtest` (path `../backtest`, editable), `numpy`, `pandas>=3.0`, `pyarrow>=20`, `optuna>=5,<6`, `cmaes>=0.12`; dev group `pytest`; pytest `testpaths = ["../tests/hpo"]`, `pythonpath = [".."]`; `packages = []`) and `tests/hpo/__init__.py`. Add `hpo/data/` to `.gitignore`.
- [ ] **Step 2 (after Deba's yes):** `uv sync --project hpo`. Record the resolved optuna and cmaes versions in the working notes.
- [ ] **Step 3:** Baseline: `uv run pytest -q`, `uv run --project backtest pytest -c backtest/pyproject.toml -q`; record pass counts.
- [ ] **Step 4:** Commit `hpo/pyproject.toml`, `hpo/uv.lock`, `tests/hpo/__init__.py`, `.gitignore`.

### Task 1: Search space and the core import boundary

**Files:** Create `hpo/__init__.py`, `hpo/core/__init__.py`, `hpo/core/space.py`. Test `tests/hpo/test_space.py`, `tests/hpo/test_boundary.py`.

**Interfaces:**
- Produces: frozen dataclasses `IntParam(name, low, high, step=1)`, `FloatParam(name, low, high, step: float | None = None, log=False)`, `Choice(name, choices: tuple)`; `LinearConstraint(terms: dict[str, float], low: float | None, high: float | None)`; `SearchSpace(params: tuple, constraints: tuple)` with `names() -> list[str]`, `contains(values: dict) -> bool` (on the grid, inside limits, constraints hold), `narrow(overrides: dict[str, dict]) -> SearchSpace`, `subset(names: list[str]) -> SearchSpace`, `neighbours(values: dict) -> list[dict]`; `SpaceError(ValueError)`; `space_from_plain(items: list[dict], constraints: list[dict]) -> SearchSpace` (plain-data form the `Tunable` port returns: `{"name","kind":"int"|"float"|"choice","low","high","step","choices","log"}` and `{"terms","low","high"}`).

- [ ] **Step 1: Write the failing tests**
  - `test_narrow_inside_limits`: `IntParam("a", 63, 189, 21)` narrowed with `{"low": 84, "high": 147}` gives low 84, high 147, step 21.
  - `test_narrow_refuses_widen_and_off_grid`: `{"high": 210}` and `{"low": 70}` raise `SpaceError` naming `a`.
  - `test_float_grid_tolerance`: `FloatParam("w", 0.2, 0.6, 0.1)` contains 0.30000000000000004 and not 0.35.
  - `test_constraint`: terms `{"a": 1, "b": -1}`, high 0: `{"a": 2, "b": 3}` contained, `{"a": 4, "b": 3}` not.
  - `test_neighbours`: for `IntParam a 1..4` and `IntParam b 10..40 step 5` at `{"a": 1, "b": 40}`: exactly `[{"a": 2, "b": 40}, {"a": 1, "b": 35}]`; neighbours breaking a constraint are dropped; at most 2 per setting.
  - `test_subset_unknown_name`: `subset(["zz"])` raises `SpaceError`.
  - `test_core_imports_nothing_from_repo` (boundary): walk `hpo/core/*.py` with `ast`; every imported top-level module is in `sys.stdlib_module_names` or `{"numpy", "pandas", "optuna", "hpo"}`, and no `hpo.*` import is outside `hpo.core`.
- [ ] **Step 2:** `uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo -q` fails (module missing).
- [ ] **Step 3:** Implement `hpo/core/space.py`. Grid membership for floats: `abs((v - low) / step - round((v - low) / step)) < 1e-9`; store narrowed floats rounded to 12 decimals.
- [ ] **Step 4:** Tests pass; `ruff check hpo tests/hpo`.
- [ ] **Step 5:** Commit.

### Task 2: Ports, goals and the study file

**Files:** Create `hpo/core/ports.py`, `hpo/core/objectives.py`, `hpo/core/study.py`. Test `tests/hpo/test_objectives.py`, `tests/hpo/test_study.py`.

**Interfaces:**
- Produces in `ports.py`: `TrialResult` (frozen dataclass: `returns: pd.Series` daily post-tax returns indexed by ISO date, `metrics: dict[str, float | None]` flat keys, `trades: int`, `try_key: str`, `lookback_sessions: int`, `manifest: dict`); Protocols `Evaluator.evaluate(params: dict, start: str, end: str) -> TrialResult`, `Tunable.space(strategy: str) -> tuple[list[dict], list[dict]]` and `Tunable.defaults(strategy: str, overlays: list[str]) -> dict`, `HoldoutGuard.first_locked_day() -> str`; `EvaluatorFactory = Callable[[], Evaluator]` (must pickle).
- Produces in `objectives.py`: `Goal(name, key, maximise: bool, tolerance: float)`, `GOALS: dict[str, Goal]` with the values in Global Constraints, `DEFAULT_GOAL = "windows.medianExcess"`, `score(goal, metrics, caps) -> tuple[float, bool]` (value to maximise, feasible; a missing metric or broken cap gives `(-inf, False)`; minimised goals are negated).
- Produces in `study.py`: `StudySpec` (frozen: `name, strategy, overlays: tuple[str, ...], params: dict[str, dict], goal: str, caps: dict[str, dict], sampler: str, tries: int, seed: int, workers: int`), `load_study(path) -> StudySpec`, `StudyError(ValueError)`, `MAX_PARAMS = 8`, `MAX_TRIES = 200`, `SAMPLERS = ("tpe", "random", "grid", "cmaes")`.

- [ ] **Step 1: Write the failing tests**
  - `test_goal_registry`: `GOALS` holds exactly the eight names; `postTax.ulcerIndex` has `maximise=False`; `score(GOALS["postTax.ulcerIndex"], {"postTax.ulcerIndex": 0.1}, {}) == (-0.1, True)`.
  - `test_caps`: caps `{"postTax.maxDrawdown": {"min": -0.35}}` and metrics with `-0.4` give feasible False.
  - `test_study_defaults`: a file without `goal`, `sampler`, `caps`, `seed`, `workers` loads with `windows.medianExcess`, `tpe`, `{}`, `0`, `1`.
  - `test_study_refusals`: unknown top-level key, 9 params, `tries: 201`, `tries: 0`, unknown goal, unknown sampler, a cap on an unknown key, `workers: 0`, and a name that isn't `[a-z0-9_]+` each raise `StudyError` with the field named.
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement the three modules. `load_study` checks shape only; narrowing against the strategy's limits happens in the runner (Task 6).
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit.

### Task 3: Trial store and run lock

**Files:** Create `hpo/core/store.py`. Test `tests/hpo/test_store.py`.

**Interfaces:**
- Produces: `TrialStore(folder: Path)` with `lock() -> contextlib.AbstractContextManager` (raises `Busy` when held), `asked(number: int, batch: int, params: dict) -> None`, `finished(number, status: "ok"|"failed"|"infeasible", value: float, result: TrialResult | None, error: str | None) -> None`, `records() -> list[dict]` (one per number, latest status; `status: "asked"` when never finished), `returns(number) -> pd.Series`, `returns_matrix(numbers) -> pd.DataFrame` (dates x tries, inner-joined on dates); `Busy(RuntimeError)`.
- Layout: `<folder>/trials.jsonl` (one JSON line per event: `{"event","number","batch","params","status","value","metrics","trades","tryKey","lookbackSessions","manifest","error","at"}`), `<folder>/returns/<number>.parquet`, `<folder>/.lock`.

- [ ] **Step 1: Write the failing tests**
  - `test_round_trip`: two asked, one finished ok: `records()` gives statuses `["ok", "asked"]` and the metrics back exactly.
  - `test_torn_last_line_ignored`: a half-written last line in `trials.jsonl` is skipped with no error; earlier lines load.
  - `test_lock_busy`: holding `lock()` and entering it again from a second `TrialStore` on the same folder raises `Busy`; after exit it can be taken again. The lock is a file created with `os.open(..., O_CREAT | O_EXCL)` holding the PID; a lock whose PID no longer runs is taken over (test with a PID that doesn't exist).
  - `test_returns_parquet`: returns written for a finished try read back equal (`pd.testing.assert_series_equal`).
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement. Appends open in `"a"` mode, write one line, `flush` and `os.fsync`. Parquet written to a temp name then `os.replace`.
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit.

### Task 4: Lifetime try ledger

**Files:** Create `hpo/core/tries.py`. Test `tests/hpo/test_tries.py`.

**Interfaces:**
- Produces: `TryLedger(path: Path)` with `count(strategy) -> int`, `add(strategy, keys: Iterable[str]) -> int` (returns the new count; idempotent per key), `keys(strategy) -> set[str]`. File: `{"strategies": {name: [sorted keys]}}`, indent 2, sorted names, trailing newline, written atomically; guarded by a lock file `<path>.lock` taken the same way as Task 3 (reuse `store.py`'s lock helper).

- [ ] **Step 1: Write the failing tests:** `test_add_is_idempotent` (adding the same key twice counts once); `test_only_grows` (a file whose list lost keys compared with the last read by this object raises `RuntimeError("tries ledger shrank")` on the next add); `test_format` (bytes match the expected indent-2 text with a trailing newline); `test_missing_file_counts_zero`.
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit.

### Task 5: Sampler

**Files:** Create `hpo/core/sampler.py`. Test `tests/hpo/test_sampler.py`.

**Interfaces:**
- Produces: Protocol `Sampler.ask(n: int) -> list[dict]`, `Sampler.tell(params: dict, value: float | None) -> None` (`None` = failed); `OptunaSampler(space: SearchSpace, kind: str, seed: int)` implementing it; `make_sampler(space, kind, seed, history: list[tuple[dict, float | None]], batch: int) -> Sampler`.
- `make_sampler` builds a fresh in-memory `optuna.create_study(direction="maximize")` each batch, re-tells `history` in order with `study.add_trial(optuna.trial.create_trial(...))` (failed as `TrialState.FAIL`), and seeds the sampler with `seed * 1_000_003 + batch`. TPE uses `constant_liar=True` and `multivariate=True`; grid uses every grid point of the space; CMA-ES uses `CmaEsSampler(seed=..., warn_independent_sampling=False)`. Optuna logging set to WARNING.
- Constraints: an asked point that breaks a constraint is told as failed and replaced, up to 50 re-asks per slot, then `SpaceError("could not find a point that meets the constraints")`.

- [ ] **Step 1: Write the failing tests:** `test_points_on_grid` (100 TPE asks on a 3-setting space are all `space.contains`); `test_deterministic` (same seed, history and batch give the same asks); `test_resume_equals_straight` (four batches of 3 with a fake objective, versus two batches, a fresh `make_sampler` from the history, then two more: identical asked points); `test_grid_covers_all` (a 2x3 grid space asked 6 gives all 6 points); `test_constraint_respected` (`a - b <= 0` never broken in 50 asks); `test_cmaes_runs` (asks 4 points on a 2-float space).
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit.

### Task 6: The four checks and the runner

**Files:** Create `hpo/core/gate.py`, `hpo/core/runner.py`. Test `tests/hpo/test_gate.py`, `tests/hpo/test_runner.py`, `tests/hpo/fakes.py`.

**Interfaces:**
- Produces in `gate.py`: `pbo(matrix: pd.DataFrame, blocks=16) -> float`; `deflated_sharpe(best: pd.Series, sharpes: list[float], n: int) -> float`; `retention(returns: pd.Series, purge_sessions: int, train_years=5, test_years=1, step_years=1, days=252) -> float | None`; `plateau(best_value: float, neighbour_values: list[float], tolerance: float) -> float`; `Gate(pbo_max=0.2, dsr_min=0.95, retention_min=0.6, plateau_min=0.8)`; `Gate.judge(...) -> GateResult` (dataclass `checks: dict[name, {"value","limit","passed","reason"}]`, `passed: bool`).
  - PBO (Bailey et al. 2017): split the T x N matrix into 16 equal row blocks (drop the remainder rows at the start), take every combination of 8 blocks as in-sample (12,870), pick the in-sample best column by per-period Sharpe, find its relative rank w = rank/(N+1) out of sample, logit = ln(w/(1-w)); PBO = share of logits <= 0. Needs N >= 2 and T >= 32.
  - Deflated Sharpe (Bailey and Lopez de Prado 2014): per-period Sharpe SR of `best`; SR0 = sqrt(var(sharpes)) * ((1 - γ) Φ⁻¹(1 - 1/n) + γ Φ⁻¹(1 - 1/(n e))), γ = 0.5772156649; DSR = Φ((SR - SR0) sqrt(T - 1) / sqrt(1 - skew·SR + (kurt - 1)/4 · SR²)) with non-excess kurtosis. Φ from `statistics.NormalDist`. n = 1 gives SR0 = 0.
  - Retention: folds from the first date: train [a, a+5y), purge `purge_sessions` rows, test the next 1 year; step 1 year; mean test CAGR / mean train CAGR; None (fail, reason "train CAGR not positive") when mean train CAGR <= 0 or no fold fits.
  - Plateau: share of neighbour values >= best_value - tolerance (values are already "higher is better"); no neighbours fails with reason.
- Produces in `runner.py`: `run_study(spec: StudySpec, *, tunable: Tunable, guard: HoldoutGuard, make_evaluator: EvaluatorFactory, start: str, folder: Path, ledger: TryLedger, stop: threading.Event | None = None) -> Outcome` and `gate_study(...) -> Outcome`; `Outcome` (dataclass: `best: dict | None`, `gate: GateResult | None`, `tries_this_run: int`, `lifetime: int`, `exit_code: int`, `message: str`).
  - Build the space: `space_from_plain(*tunable.space(spec.strategy))`, `subset(list(spec.params))`, `narrow(spec.params)`; refuse (`StudyError`) a `start` or the in-sample end on or after `guard.first_locked_day()`; the end is the day before it.
  - Loop: under `store.lock()`; re-run `asked` records first (same params); then batches of `spec.workers` asks until `spec.tries` numbers exist; evaluate with `concurrent.futures.ProcessPoolExecutor(mp_context=multiprocessing.get_context("spawn"), initializer=...)` building one evaluator per worker from `make_evaluator`; `workers == 1` evaluates in-process. Record each result as it finishes; add its `try_key` to the ledger only for status `ok` or `infeasible`. `stop` set (Ctrl-C) ends after the running batch.
  - Gate: best = highest value among feasible `ok` tries; fewer than 2 gives exit 3, "no setting qualified: <reason>". Neighbours of the best are evaluated as plateau runs (stored with `"plateau": true`, ledger-counted, not counted against `tries`); PBO on the matrix of all feasible tries; DSR with `ledger.count(strategy)`; retention on the best try with `lookback_sessions`. Exit 0 on a pass, 3 otherwise.
- `tests/hpo/fakes.py`: `FakeEvaluator` (deterministic returns from a seed derived from the params; metrics computed from them; raises `ValueError("rejected")` when a param `"boom"` is 1) and `fake_factory()`; `FakeTunable`, `FakeGuard` (locked from `"2026-01-01"`).

- [ ] **Step 1: Write the failing tests**
  - Gate: `test_pbo_noise_near_half` (64 columns of seeded iid noise, 2048 rows: 0.3 <= PBO <= 0.7); `test_pbo_skill_low` (one column with drift 0.002/day, the rest noise: PBO <= 0.05); `test_dsr_known_value` (hand-computed case recorded in the test from the formula above: SR 0.1, T 1000, skew 0, kurt 3, n 1 → DSR = Φ(0.1·sqrt(999)/sqrt(1 + 0.5·0.01)) to 1e-9); `test_dsr_falls_with_n`; `test_retention_known` (a series with 10%/yr in train and 5%/yr in test folds → about 0.5); `test_retention_negative_train` returns None; `test_plateau_share`.
  - Runner: `test_end_to_end_fake` (12 tries, workers 1: store has 12 ok records, ledger counts the distinct keys, exit code 0 or 3 with every check present); `test_review_focus_1_resume` (stop after batch 2 with the `stop` event and with a simulated crash after `asked` lines; resume gives the same final `records()` params and values as an uninterrupted run, and the ledger count equals the number of distinct keys); `test_review_focus_2_failed_try` (a `boom=1` try is `failed` with error "rejected", not in the ledger, and the study finishes); `test_review_focus_3_no_qualifier` (caps nobody meets → exit 3, message starts "no setting qualified", no candidate); `test_review_focus_5_spawn_pool` (workers 2 with `fake_factory` gives the same values as workers 1); `test_refuses_holdout` (start after the guard's day raises `StudyError`); `test_narrow_refused` (a study widening a limit raises `StudyError`).
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement `gate.py` then `runner.py`.
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit.

### Task 7: Report

**Files:** Create `hpo/core/report.py`. Test `tests/hpo/test_report.py`.

**Interfaces:**
- Consumes: `StudySpec`, `TrialStore.records()`, `Outcome`, the strategy defaults dict.
- Produces: `build(spec, records, outcome, defaults: dict, lifetime: int, holdout_command: str | None) -> dict` with keys `schemaVersion` (1), `summary` (goal, best value, tries this run, lifetime tries, verdict), `best` (setting, best value, default), `progress` (try number, best so far), `scatter` (per setting: list of [value, goal value]), `gate`, `trials`, `warnings` (failed count, infeasible share, plateau count); `write_json(rep, path)`; `write_html(rep, path)` (self-contained: inline CSS and inline SVG; no `<script>` and no web addresses).
- [ ] **Step 1: Write the failing tests:** `test_summary_shows_lifetime` (the summary line contains the lifetime count, so no best result appears without it); `test_html_self_contained` (no `<script`, no `http://`, no `https://`, contains `<svg`); `test_escape` (a study name and a failed try's error with `<b>` are HTML-escaped); `test_json_round_trip`.
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement in the backtest report's style (same colours and table classes; copy no code from `backtest/`).
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit.

### Task 8: Strategy-side tunables (`live_rules` and `simple`)

**Files:** Modify `app/strategy/base.py`, `app/strategy/live_rules.py`, `app/strategy/registry.py`. Create `app/strategy/tunable.py`, `app/strategy/live_rules_tunables.py`, `app/strategy/simple.py`. Test `tests/app/test_strategy_tunables.py`, extend `tests/app/test_strategy_registry.py`.

**Interfaces:**
- Produces in `tunable.py`: frozen dataclasses `TunableParam(key, target: "risk"|"analyst", paths: tuple[str, ...], kind: "int"|"float", low, high, step)` and `LinearConstraint(terms: dict[str, float], low: float | None, high: float | None)`; `write_paths(cfg: dict, paths, value) -> None` (`*` matches every key at that level; a path that matches nothing raises `KeyError`); `read_value(cfg, paths) -> float` (all matches must agree, else `ValueError`); `as_plain(params, constraints) -> tuple[list[dict], list[dict]]` (the `space_from_plain` shape of Task 1).
- `base.py`: the `Strategy` protocol is unchanged; add the optional classmethods documented there: `tunables() -> tuple[tuple[TunableParam, ...], tuple[LinearConstraint, ...]]` and `apply_params(values: dict, risk: dict, analyst: dict) -> tuple[dict, dict]` (deep copies; runs `analyst_common.validate` and `risk_common.validate(risk, "run")`; raises `ValueError` on an invalid result).
- `live_rules_tunables.py`: `PARAMS` and `CONSTRAINTS` generated from `git show origin/main:backtest/config/params.json` (43 entries, same keys, targets, paths, bounds and steps; one constraint `sizing.minAdjustmentInr - sizing.minNewOrderInr <= 0`), except `sizing.minNewOrderInr` high 30000 and `sizing.minAdjustmentInr` high 15000 (spec call 7).
- `simple.py`: `class Simple(LiveRules)`, `name = "simple"`, `version = "1"`; `tunables()` per spec 6.3b (`topN`, `lookback`, `momentumSkipDays`, `volAdjustDays`, `keepRank`, `largeShare`, `smallShare`, `nameCap`, limits and steps exactly as the spec table; constraints `topN - keepRank <= 0` and `0.5 <= largeShare + smallShare <= 0.8`); `apply_params` writes the paths, sets `composition.MidCap = round(1 - largeShare - smallShare, 6)`, sets SmallCap `top_n` to 0 in every regime when `smallShare == 0` (and to `topN` otherwise); `check_fixed(risk, analyst) -> None` raises `ValueError` naming the first setting that differs from the simple design's fixed values (monthly rebalance; `stock_trend_ma` 0 everywhere; BEAR ranker `momentum`; `minMomentum` -1.0; heat `capPct` 1.0; every `regimeCap` 1.0; the ladder levels of `simple.json`; stops `clampPct` [0.9, 0.95] per bucket; `tax.deferral.requireAboveTrend` false); the constructor calls it.
- `registry.py`: `STRATEGIES` gains `"simple"`; add `CLASSES: dict[str, type] = {"live_rules": LiveRules, "simple": Simple}` and `strategy_class(name) -> type` (unknown name: the same `ValueError` text as `strategy_for`).

- [ ] **Step 1: Write the failing tests**
  - `test_live_rules_43_params`: 43 keys; every key, path and bound equals `origin/main`'s `params.json` (copied into the test as a literal for the two widened ones' old values only) except the two widened highs.
  - `test_live_defaults_inside`: `read_value` of every live_rules param on today's `app/config` lies inside its limits and on its grid.
  - `test_apply_validates`: live_rules `apply_params({"sizing.minAdjustmentInr": 15000, "sizing.minNewOrderInr": 2000}, ...)` raises `ValueError` (the constraint, via the app's validator or the constraint check).
  - `test_simple_overlays_inside`: the resolved values of `simple.json`, `simple.json + simple_keep30.json` and `simple.json + simple_no_small.json` (built by applying the overlays' `overrides` with a local deep merge on `app/config`) are inside `Simple`'s limits and meet its constraints.
  - `test_simple_check_fixed`: `simple.json`'s configs pass `check_fixed`; today's live configs fail with a message naming `rebalance`.
  - `test_simple_small_share_zero`: `smallShare 0` sets SmallCap `top_n` 0 in all four regimes and MidCap share `1 - largeShare`.
  - `test_registry_simple`: `strategy_class("simple") is Simple`; `strategy_for` with `name "simple"` and the simple configs builds a `Simple`.
  - `test_app_config_untouched`: `git diff --quiet origin/main -- app/config` (subprocess) succeeds.
- [ ] **Step 2:** Run `uv run pytest tests/app -q`, see failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `uv run pytest tests/app -q` all green (existing tests unchanged); ruff.
- [ ] **Step 5:** Commit.

### Task 9: Preloaded data for `simulate`

**Files:** Modify `backtest/run.py`. Test extend `tests/backtest/engine/test_runner.py`.

**Interfaces:**
- Produces: `simulate(plan: Plan, keep: list | None = None, data: pit.PitData | None = None) -> dict`. When `data` is given it replaces `prep.load_pit(cfg)`; the holdout cut still applies to it. Nothing else in `backtest/` changes (spec call 11).

- [ ] **Step 1: Write the failing test** `test_simulate_with_preloaded_data`: on the `Runner` world, `simulate(plan, data=prep.load_pit(cfg))` equals `simulate(plan)` (`plain(...)`), and with a preloaded frame that includes days after the holdout start the result still ends the day before it.
- [ ] **Step 2:** Run, see failure.
- [ ] **Step 3:** Implement (one line plus the docstring).
- [ ] **Step 4:** `uv run --project backtest pytest -c backtest/pyproject.toml -q` green; ruff.
- [ ] **Step 5:** Commit.

### Task 10: The swing adapter

**Files:** Create `hpo/adapters/__init__.py`, `hpo/adapters/swing.py`. Test `tests/hpo/test_swing_adapter.py` (uses `tests.backtest.engine.test_runner.Runner`'s synthetic world).

**Interfaces:**
- Consumes: Task 8's `strategy_class`, `apply_params`, `tunables`, `as_plain`, `read_value`; Task 9's `simulate(..., data=)`; `backtest.run.load_config`, `prepare`, `holdout_of`, `index_frame`, `first_known_regime`; `backtest.world.app_configs`, `deep_merge` (now backtest.config).
- Produces: `SwingTunable()` (`space(strategy)` via `as_plain`; `defaults(strategy, overlays)` via `read_value` on the overlaid configs); `SwingGuard(overlays)` (`first_locked_day()` = `holdout_of(cfg).peek_start(last index date)[0]`; never pins); `SwingEvaluator(strategy, overlays)` and the picklable `SwingFactory(strategy, overlays)` (`__call__` returns an evaluator that loads the point-in-time data once); `try_key(strategy, risk, analyst) -> str` (Global Constraints); `changed_overrides(base_risk, base_analyst, risk, analyst) -> dict` (only the leaves that differ, as `{"risk": {...}, "analyst": {...}}`); `in_sample_start(strategy, overlays, space) -> str` (spec call 12: the latest `first_known_regime` over the space's longest look-backs); `check_overlays(strategy, overlays, tuned: list[str]) -> None` (spec call 8: refuses an overlay that sets a tuned setting's path or leaves any tunable setting outside its limits).
- `evaluate`: build `cfg = load_config(overlays, strategy=strategy)`; base `(risk, analyst) = app_configs(cfg)`; `apply_params`; put `changed_overrides` into `cfg["overrides"]` (deep merge); `prepare(cfg, start, end)` (never `open_holdout`); `simulate(plan, data=self.data)`; returns from `result["curves"]["navPostTax"]` `pct_change`; metrics flattened from `result["metrics"]["postTax"]` (`postTax.<key>`), `windows.share` = won / count from `result["windows"]`, `windows.medianExcess` = median of the windows' `excess` (None values dropped); `lookback_sessions` = the largest look-back in the applied analyst config plus `momentumSkipDays` when set.
- [ ] **Step 1: Write the failing tests**
  - `test_space_live_rules`: 43 plain items; `test_space_simple`: 8 items and 2 constraints.
  - `test_evaluate_synthetic`: one live_rules evaluation on the synthetic world with one changed sizing setting returns a `TrialResult` whose metrics include all eight goal keys and whose returns end before the holdout start.
  - `test_try_key_ignores_universe`: the same params under the `pit_0` and `pit_100` compare overlays give the same `try_key`; a changed param gives a different one.
  - `test_guard_does_not_pin`: with an unpinned holdout file, `first_locked_day()` leaves the file byte-identical.
  - `test_overlay_escape_refused`: an overlay setting `analyst.selector.keepRank` to 50 for `simple` raises `ValueError` naming `keepRank`.
  - `test_factory_pickles`: `pickle.dumps(SwingFactory("live_rules", []))` works.
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit.

### Task 11: CLI, example studies and the seeded ledger

**Files:** Create `hpo/run.py`, `hpo/studies/live_rules_sizing_v1.json`, `hpo/studies/simple_core_v1.json`, `hpo/tries.json`. Test `tests/hpo/test_cli.py`.

**Interfaces:**
- Produces: `python -m hpo.run --check STUDY`, `run STUDY`, `resume STUDY`, `gate STUDY`, `report STUDY`, `seed-ledger` (all from the repo root via `uv run --project hpo`); `main(argv) -> int`.
  - `--check`: loads the study, builds and narrows the space, `check_overlays`, prints the in-sample span, the holdout start, the lifetime count and the number of tries; writes nothing.
  - `run`/`resume`: `run_study` with `SwingTunable`, `SwingGuard`, `SwingFactory`, folder `hpo/data/<study>/`, ledger `hpo/tries.json`; SIGINT sets the stop event; then the gate, the report, and on a pass `hpo/data/<study>/candidate.json` (`{"_note": ..., "overrides": changed_overrides(...)}`) and the printed holdout command: `uv run --project backtest python -m backtest.run <--overlay for each study overlay> --overlay hpo/data/<study>/candidate.json --strategy <strategy> --open-holdout` plus `--reopen-holdout "hpo study <name>"` when `holdout.json` already has an opening for the strategy.
  - Exit codes per Global Constraints; `Busy` → 2 with "busy: another run holds hpo/data/<study>/.lock".
  - `seed-ledger`: adds the `try_key` of `live_rules` (no overlay), each of the 8 `backtest/config/ablate/*.json` overlays under `live_rules`, and `simple.json`, `simple.json + simple_keep30.json`, `simple.json + simple_no_small.json` under `simple`. Idempotent.
  - Study files: `live_rules_sizing_v1` (overlays `["backtest/config/compare/pit_0.json"]`, params `sizing.minNewOrderInr` and `sizing.minAdjustmentInr` at full limits, goal default, caps `{"postTax.maxDrawdown": {"min": -0.35}}`, `tpe`, 120 tries, seed 1, 8 workers); `simple_core_v1` (overlays `["backtest/config/simple.json"]`, params `topN`, `lookback`, `keepRank`, `volAdjustDays`, goal default, no caps, `tpe`, 120 tries, seed 1, 8 workers).
- [ ] **Step 1: Write the failing tests:** `test_check_writes_nothing` (on the synthetic world; no file under `hpo/data` afterwards, exit 0); `test_review_focus_4_busy` (a held lock → `run` exits 2 and writes nothing); `test_holdout_command` (with an existing opening the printed command contains `--reopen-holdout "hpo study <name>"`; without, it doesn't); `test_examples_valid` (both shipped study files pass `load_study`); `test_seed_ledger_idempotent` (running it twice on a temp ledger gives the same bytes).
- [ ] **Step 2:** Run, see failures.
- [ ] **Step 3:** Implement; then run `uv run --project hpo python -m hpo.run seed-ledger` once on the repo's real configs to write `hpo/tries.json` (this reads `app/config` and `backtest/config` only, not market data).
- [ ] **Step 4:** Tests pass; ruff.
- [ ] **Step 5:** Commit (including `hpo/tries.json`).

### Task 12: Documentation

**Files:** Create `doc/hpo/architecture.md`, `doc/hpo/adr/0001-*.md` .. `doc/hpo/adr/0013-*.md`, `doc/hpo/guide.md`. Modify `CLAUDE.md`, `doc/Parameter_Exposure_Spec.md` (replace the `HPO_TDD.md` reference with `doc/hpo/architecture.md`).

- [ ] **Step 1:** `architecture.md` in arc42 sections 1-12 (WAF pillars in section 10 quality and section 8 cross-cutting), with a C4-style context and container sketch in text or mermaid.
- [ ] **Step 2:** ADRs in Nygard format (Title, Status, Context, Decision, Consequences), one each for the ten rows of spec section 2 plus: own store as source of truth; holdout opened only by the backtest CLI; lifetime try ledger committed.
- [ ] **Step 3:** `guide.md`: install (`uv sync --project hpo`); write a study; `--check`; run on Beast; resume; read the report; open the holdout with the printed command; add a strategy's tunables; add an engine adapter (the three ports).
- [ ] **Step 4:** CLAUDE.md: a short HPO section (commands, the core boundary rule, never open the holdout from HPO, never edit `hpo/tries.json` by hand).
- [ ] **Step 5:** Check every command in the guide runs as written on the synthetic world or prints its help; ruff; commit.

### Task 13: Acceptance on the synthetic world

- [ ] **Step 1:** Full suites: `uv run pytest -q`, `uv run --project backtest pytest -c backtest/pyproject.toml -q`, `uv run --project hpo pytest -c hpo/pyproject.toml -q`; `uv run ruff check .`; `git diff --quiet origin/main -- app/config`.
- [ ] **Step 2:** End to end on the synthetic world (a test, `test_acceptance_e2e` in `tests/hpo/test_cli.py`): a 12-try live_rules study with 2 workers runs, is stopped after one batch, resumes, finishes, gates and writes `report.json` and `report.html`.
- [ ] **Step 3:** Record pass counts and timings in the working notes; commit.

After Task 13: the final review with the Ponytail skill over the whole branch, a cleanup run on its findings, then ask Deba before opening the PR. The first real study on Beast is Deba's to start; its timing goes into `doc/hpo/guide.md` afterwards.
