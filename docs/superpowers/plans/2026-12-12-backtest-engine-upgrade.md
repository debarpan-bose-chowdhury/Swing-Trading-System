# Backtest Engine Upgrade Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the backtest's replay core with a new event-driven engine that runs any strategy from `app/strategy/`, adds realism models, a JSON + HTML report, rolling windows and a locked holdout, and is far faster, while the default strategy reproduces today's results.

**Architecture:** Small single-job modules under `backtest/engine/` (clock, feed, ledger, execution, broker, loop, analyzer, evaluation, report, runner) talk through `typing.Protocol`s and receive every dependency as an argument. The live rules become `app/strategy/live_rules.py`, which calls `app.risk.run.decide()` with its state and NAV history passed in, with no monkeypatching. The offline data pipeline (`bhav`, `links`, `adjust`, `pituniverse`, `universe`, `prep`, `surv_proxy`, the dividends loader) stays; the old core is deleted only after Deba's parity run on Beast.

**Tech Stack:** Python 3.12, numpy, pandas 3, pyarrow, pytest, ruff; `uv` with the root project and `backtest/pyproject.toml`. No new dependencies: the HTML report is stdlib string building with inline SVG.

**Spec:** `docs/superpowers/specs/2026-12-12-backtest-engine-upgrade-design.md`

## Global Constraints

- `app/config/*` stays byte-identical to `main`.
- Live behaviour must not change: every edit under `app/` must keep `uv run pytest tests/app` green, and the existing parity tests must pass unchanged.
- Never read, print or commit `.env`; never place orders; never use `--force`; never push `laptop-wip` or `backtest-data.zip`.
- `ruff check` passes after every task. Tests are offline (network faked).
- No new runtime or dev dependencies.
- Money: the ledger rounds cash to paise (2 decimals) per transaction; the shared fill function keeps `shadow.apply`'s rounding exactly (price to 4 decimals, cash rounded only at the end of a call).
- Realism models default to off. `backtest/config/compat.json` reproduces today's engine exactly.
- Verdict: pass = beats the Nifty 50 TRI (taxed as a buy-and-hold) after charges and tax on the locked holdout AND in at least 60% (`evaluation.windowPassShare`, default 0.6) of rolling 3-year windows stepped 1 year.
- Holdout = the last 730 calendar days of data when `backtest/holdout.json` is created; its start date is then fixed.
- Delisting grace default: 5 sessions (`ledger.delistGraceSessions`).
- Speed target: a full 2008 to 2026 point-in-time default run on Beast under 15 minutes.

## Review Focus

1. A held name with one missing bar mid-holding (stale data, not a delisting) must not be written off; it is held and valued at its last close, with a `DELIST_GRACE` warning (the ledger's in-grace warning; the data monitor still says `NO_ROW`). (Task 8 test.)
2. A session in the NSE calendar with no benchmark row must stop the run with an error naming the date, not skip it. (Task 7 test.)
3. A STOP re-issued every day while a volume cap spills the sell over several sessions must never sell more than is held and must not double the remainder. (Task 10 test.)
4. A run without `--open-holdout` must not read or simulate any date on or after the holdout start, including through the strategy's history reads. (Task 14 test.)
5. A buy whose size-based slippage pushes cost over cash must shrink to what cash covers after charges; cash never goes negative. (Task 9 test.)

---

### Task 0: Environment (needs Deba's yes before running)

- [ ] **Step 1:** `uv sync` at the repo root and `uv sync --project backtest` (installs the packages the project files list; nothing new).
- [ ] **Step 2:** Run `uv run pytest -q` and `uv run --project backtest pytest -c backtest/pyproject.toml -q`; record pass counts and wall time in `/mnt/project-files/.task-notes/.../working-notes.md` as the baseline.
- [ ] **Step 3:** Profile `tests/backtest/test_replay.py::...test_runs_are_deterministic` with `cProfile`; record ms per simulated day (baseline about 96 ms).

### Task 1: `decide()` takes its inputs

**Files:**
- Modify: `app/risk/run.py` (`decide`, its caller `run_portfolio`/the function that calls it, `untracked`)
- Test: `tests/app/risk/test_run_inputs.py`

**Interfaces:**
- Produces: `decide(ctx: Context, pf: Portfolio, st: dict, navs: pd.DataFrame, flows: pd.DataFrame | None, bench: float, regimes: tuple, now: datetime, run_id: str, untracked: list[str]) -> dict` (same return as today). The live caller does `st = load_state(pf.state)`, `navs = nav.read_nav(pf.nav_file)`, reads `untracked` from `analyst_status.json`, and passes them.

- [ ] **Step 1:** Write `test_decide_reads_nothing_from_disk`: build the smallest Context/Portfolio the existing `tests/app/risk` fixtures use, with `pf.state`, `pf.nav_file` pointing at paths that don't exist and `cfg["paths"]["analyst"]` at an empty temp dir; call `decide(...)` with in-memory `st` (empty TABLES frames, ladder None), empty NAV frame, `untracked=["X"]`; assert `out["signal"]["untracked"] == ["X"]` and no file was created under the temp dir.
- [ ] **Step 2:** Run it; expect FAIL (signature).
- [ ] **Step 3:** Change the signature and move the two reads and the `untracked` read to the caller.
- [ ] **Step 4:** `uv run pytest tests/app -q` all green; `uv run --project backtest pytest -c backtest/pyproject.toml -q` still green after updating `backtest/replay.py`'s single call site to pass `mem.load_state(None)`, `mem.read_nav(None)` and `[]` (temporary; the patching stays until Task 17).
- [ ] **Step 5:** Commit `Risk: decide() takes state, NAV history and untracked as arguments`.

### Task 2: Stop path on numpy, same numbers

**Files:**
- Modify: `app/risk/stops.py` (`adjusted`, `atr`, `stop_path`, `first_breach`), `app/risk/monitor.py` (`holdings` only where it reads the path)
- Test: `tests/app/risk/test_stops_numpy.py`

**Interfaces:**
- Produces: `stop_path(df, start, k, lo, hi, period) -> StopPath` where `StopPath` is a `NamedTuple(dates: np.ndarray[str], close: np.ndarray, hwm: np.ndarray, atr: np.ndarray, stop: np.ndarray)`; `first_breach(path: StopPath, after: str | None, asof: str) -> dict | None` unchanged in meaning; `stop_at(path, day) -> float | None` replaces `path[path.Date == day].stop` in `monitor.holdings`.

- [ ] **Step 1:** Copy today's pandas `adjusted/atr/stop_path/first_breach` into the test file as `ref_*`. Write `test_numpy_path_equals_reference` over 200 random series (seeded; lengths 1 to 400; some NaN-free gaps; start before, inside and after the first row; period 20) asserting `np.array_equal` for dates and `np.allclose(rtol=0, atol=1e-12, equal_nan=True)` for close, hwm, atr and stop, and equal `first_breach` results for `after` in (None, a middle date).
- [ ] **Step 2:** Run; FAIL (StopPath missing).
- [ ] **Step 3:** Implement on numpy arrays (rolling mean via cumulative sums with NaN before `period + 1` rows, `np.maximum.accumulate` for hwm and the ratchet). Update `monitor.holdings` to the new fields.
- [ ] **Step 4:** Test passes; `tests/app` and backtest tests green; record ms per simulated day.
- [ ] **Step 5:** Commit `Risk: stop path on numpy arrays (identical output)`.

### Task 3: One fill function shared with the shadow book

**Files:**
- Modify: `app/risk/shadow.py`
- Test: `tests/app/risk/test_fill_action.py`

**Interfaces:**
- Produces: `fill_action(c: dict, action: dict, open_price: float | None, cash: float, held: int) -> tuple[dict | None, str | None]` returning `({"qty", "price" (rounded 4), "charges", "cash_delta"}, warning)`; warning is `SHADOW_NO_OPEN:<t>` or `SHADOW_SHORTFALL:<t>` or None. Slippage via `costs.slippage(c, bucket, 1.0)` as today.

- [ ] **Step 1:** Tests: `test_buy_shrinks_to_cash_after_charges` (cash 10,000, open 999, qty 20 → qty 9 and `cash_delta + cash >= 0`, warning SHORTFALL); `test_sell_capped_at_held`; `test_no_open_returns_warning`; `test_price_rounded_to_4_cash_unrounded` (price 101.123456 → fill price 101.1235, cash_delta uses unrounded).
- [ ] **Step 2:** FAIL.
- [ ] **Step 3:** Extract the loop body of `shadow.apply` into `fill_action`; `apply` calls it.
- [ ] **Step 4:** `tests/app` green (the shadow tests prove behaviour unchanged).
- [ ] **Step 5:** Commit `Risk: shadow fill maths as one pure function`.

### Task 4: Strategy protocol and registry

**Files:**
- Create: `app/strategy/__init__.py`, `app/strategy/base.py`, `app/strategy/registry.py`
- Test: `tests/app/strategy/test_registry.py`

**Interfaces:**
- Produces (in `base.py`):
  - `@dataclass(frozen=True) class Order: ticker: str; bucket: str; side: Literal["BUY","SELL"]; qty: int; reason: str; priority: int = 9`
  - `@dataclass class Decision: orders: list[Order]; nav_row: dict; warnings: list[str]; signal: dict | None = None`
  - `class View(Protocol)`: `asof: str`, `rebalance: bool`, `store` (Store-compatible, as-of), `members() -> dict[str, set[str]]`, `panels() -> tuple[pd.DataFrame, pd.DataFrame]` (as-of slices), `bench_close() -> float`, `index_closes() -> pd.Series` (as-of), `book() -> pd.DataFrame` (BOOK_COLS), `cash: float`, `open_orders() -> list[Order]`, `cal: Calendar`, `surveillance: dict`.
  - `class Strategy(Protocol)`: `name: str`, `version: str`, `def on_session(self, view: View) -> Decision`.
- Produces (in `registry.py`): `STRATEGIES: dict[str, Callable[[dict], Strategy]]`, `strategy_for(cfg: dict) -> Strategy` (reads `cfg["strategy"]["name"]`, KeyError names the known ones).

- [ ] **Step 1:** `test_unknown_strategy_names_the_known_ones` (ValueError message lists `live_rules`); `test_registry_builds_live_rules` (after Task 5).
- [ ] **Step 2-4:** FAIL → implement → PASS.
- [ ] **Step 5:** Commit `Strategy: protocol and registry`.

### Task 5: `live_rules` strategy

**Files:**
- Create: `app/strategy/live_rules.py` (absorbs `backtest/targets.py` logic and `replay._restart_due`)
- Test: `tests/app/strategy/test_live_rules.py`

**Interfaces:**
- Consumes: `decide(...)` from Task 1; `View`, `Decision`, `Order` from Task 4.
- Produces: `class LiveRules: __init__(self, risk_cfg: dict, analyst_cfg: dict, restart_after: int | None, single_path: bool = True)`; `on_session(view) -> Decision`. Keeps its own state dict (`TABLES` frames + ladder) and NAV rows in memory. `regimes(asof) -> tuple[dict, list[str]]` and `targets(asof) -> dict | None` as today's `Targets.regimes/build`. With `single_path=True`, selection always uses `members()` (Design 16.1); `False` reproduces the static-path window (compat).
- Orders come from `signal["actions"]` (BUY and SELL, with `reason`, `priority`, `bucket`).

- [ ] **Step 1:** Port `tests/backtest/test_targets.py` expectations to `LiveRules.targets` with `single_path=False`; add `test_single_path_uses_the_same_window_in_static_and_pit_modes` (same names, both modes → identical `selected` lists).
- [ ] **Step 2-4:** FAIL → implement → PASS.
- [ ] **Step 5:** Commit `Strategy: live rules as the default strategy`.

### Task 6: Feed

**Files:**
- Create: `backtest/engine/__init__.py`, `backtest/engine/feed.py`
- Test: `tests/backtest/engine/test_feed.py`

**Interfaces:**
- Produces: `class Feed: from_pit(data: PitData) -> Feed`; `.sessions_with_bench() -> np.ndarray[str]`; `.at(asof: str) -> AsOf`; `.open(t, day) -> float | None`; `.last_date(t) -> str | None`; `.last_close(t) -> float`; `.bench_close(day) -> float | None` (dict lookup); `.data_hash() -> str`. `AsOf` implements the View's data parts and a Store with `read_fresh(key)` = rows in the 400 calendar days up to asof and `read_archive(key)` = older rows up to asof (both `iloc` slices of the stored frame, no copies).

- [ ] **Step 1:** Tests: `test_no_row_after_asof_is_visible` (poison every row after t with NaN, every read through `AsOf` up to t equal); `test_history_through_store_equals_full_history` (`app.risk.common.history(asof.store, t, since, asof)` equals today's `PitStore` result for since = asof-120d and asof-6y); `test_bench_close_is_a_dict_lookup` (correct value, None for a missing day).
- [ ] **Step 2-4:** FAIL → implement → PASS.
- [ ] **Step 5:** Commit `Engine: point-in-time feed`.

### Task 7: Clock

**Files:** Create `backtest/engine/clock.py`; Test `tests/backtest/engine/test_clock.py`

**Interfaces:** Produces `sessions(cal: Calendar, feed: Feed, start: str, end: str | None, compat: bool) -> list[str]`. Default: calendar trading days in range; raises `ValueError("no benchmark row for <date>")` when one lacks a bench row. `compat=True`: the feed's bench dates (today's behaviour).

- [ ] **Step 1:** `test_missing_bench_row_stops_the_run_naming_the_date`; `test_compat_uses_bench_dates`.
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: session clock`.

### Task 8: Ledger

**Files:** Create `backtest/engine/ledger.py`; Test `tests/backtest/engine/test_ledger.py`

**Interfaces:**
- Produces: `class Ledger: __init__(cash: float, paise: bool)`; `.book() -> pd.DataFrame` (BOOK_COLS, as `fills.Book.frame`); `.apply(fill: dict, reason: str)`; `.credit_dividends(divs, asof) -> list[dict]`; `.delist(asof, feed, grace: int, haircut: float, sessions: list[str]) -> list[dict]`; `.fills`, `.reasons`, `.last_fill`. `grace=0` reproduces today's `vanish` (compat).
- Rounding: `paise=True` rounds cash to 2 decimals after every fill; `False` keeps today's per-call rounding.

- [ ] **Step 1:** Tests: `test_one_missing_bar_is_not_a_delisting` (series with a 1-day gap mid-holding, grace 5 → no exit); `test_delisting_after_grace_at_last_close_less_haircut`; `test_grace_zero_matches_old_vanish` (same exits and cash as `fills.vanish` on the same book); `test_dividend_credit_matches_old` (port `test_replay` dividend case).
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: ledger`.

### Task 9: Execution models

**Files:** Create `backtest/engine/execution.py`; Test `tests/backtest/engine/test_execution.py`

**Interfaces:**
- Produces: `class Slippage(Protocol): def bps(self, bucket: str, order_value: float, adv_value: float) -> float`; `FixedSlippage(costs_cfg)` (today's per-bucket bps via `costs.slippage`); `SqrtSlippage(costs_cfg, k: dict[str, float])`: `fixed + k[bucket] * sqrt(order_value / adv_value)` (adv over `liquidity.advDays`, 0 adv → fixed only).
  `VolumeCap(pct: dict[str, float] | None)`: `max_qty(bucket, session_volume) -> int | None`.
  `CircuitLock(band_pct: dict[str, float], bands: Callable[[str], float | None])`: `locked(side, bar, prev_close) -> bool`: True when Open == High == Low == Close and `abs(close/prev_close - 1) >= band - 1e-9`, for BUY at an up move and SELL at a down move.
  `execute(order, bar, prev_close, adv_value, cash, held, models) -> tuple[dict | None, int, str | None]` returns (fill, remaining qty, warning); with models off it equals `shadow.fill_action`.
- [ ] **Step 1:** Tests: `test_models_off_equal_fill_action` (property over 200 random orders); `test_sqrt_slippage_values` (order = ADV → fixed + k); `test_buy_never_overdraws_with_sqrt_slippage` (Review Focus 5); `test_upper_lock_blocks_buy_allows_sell`; `test_volume_cap_returns_remainder`.
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: execution models`.

### Task 10: Broker

**Files:** Create `backtest/engine/broker.py`; Test `tests/backtest/engine/test_broker.py`

**Interfaces:**
- Produces: `class Broker: __init__(lifetime_days: int, models)`; `.submit(asof: str, execution_date: str, orders: list[Order])` (a new order for the same ticker and side replaces any pending remainder); `.fill(asof, feed, ledger) -> list[str]` (warnings; keeps today's skip rule: no second fill of a ticker+side on or after its execution date unless it is a spilled remainder); `.open_orders() -> list[Order]`.
- [ ] **Step 1:** Tests: `test_daily_stop_with_volume_cap_never_oversells` (Review Focus 3: hold 1,000, cap 300/day, STOP re-issued 5 days → total sold 1,000, never negative); `test_order_expires_after_lifetime`; `test_models_off_matches_fills_execute` (same queue → same fills, cash as `fills.execute`).
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: broker`.

### Task 11: The loop and the golden test

**Files:** Create `backtest/engine/loop.py`, `backtest/config/compat.json`; Test `tests/backtest/engine/test_golden.py`

**Interfaces:**
- Consumes: Tasks 5-10.
- Produces: `@dataclass Result: nav: pd.DataFrame; fills: pd.DataFrame; reasons: list[str]; warnings: Counter; dividends: list[dict]; delisted: list[dict]; restarts: list[str]; signals: list[dict]`; `run(feed, strategy, broker, ledger, sessions, dividends, surveillance, progress=None, keep_signals=False) -> Result`. Day order: dividends, delist, fill, strategy, submit, record.
- `compat.json` overlay: `{"engine": {"compat": true}, "ledger": {"paise": false, "delistGraceSessions": 0}, "strategy": {"singlePath": false}}`.
- [ ] **Step 1:** `test_new_engine_in_compat_equals_old_replay` on the `test_replay` synthetic world: `nav`, `fills`, `reasons`, final cash identical (`pd.testing.assert_frame_equal`, exact); port `test_runs_are_deterministic`, the look-ahead poisoning test and `test_accounting_holds_every_day` to the new loop.
- [ ] **Step 2-4:** FAIL → implement → PASS. Record ms per simulated day vs baseline.
- [ ] **Step 5:** Commit `Engine: day loop; golden test against the old engine`.

### Task 12: Tax, analyzer and benchmark

**Files:** Create `backtest/engine/analyzer.py`; Modify `backtest/tax.py` (accept the new `Result`; add `buy_and_hold_after_tax(curve, start, end, schedule) -> pd.Series`), `backtest/prep.py` (`--benchmark FILE`: import the Nifty 50 TRI CSV downloaded from niftyindices.com into `backtest/data/benchmark/nifty50_tri.parquet`; columns Date, Close; refuses gaps over 5 sessions); Test `tests/backtest/engine/test_analyzer.py`

**Interfaces:**
- Produces: `metrics(nav: pd.Series, bench: pd.Series | None, rf: float, trades: pd.DataFrame | None) -> dict` with keys `cagr, vol, sharpe, sortino, calmar, maxDrawdown, maxDrawdownDays, timeUnderWaterDays, profitFactor, winRate, avgWin, avgLoss, expectancy, exposure, turnover, chargesShare, trades, excessCagr, beta, alpha, trackingError, informationRatio, upCapture, downCapture`. Sharpe = mean(daily excess) / std(daily) x sqrt(252), ddof=1. `per_year(nav) -> dict[str, float]`; `stress(nav, windows) -> dict` (from `report.stress`). `xcheck` and the report both call `metrics`.
- [ ] **Step 1:** Tests: hand-computed values for a 6-day NAV (cagr, maxDrawdown, sharpe); `test_matches_old_report_where_both_exist` (old `report.build` vs `metrics` on the golden run: cagr, maxDrawdown, sharpe equal to 1e-12); `test_buy_and_hold_tax_takes_ltcg_once_at_exit`; `test_benchmark_import_rejects_gaps`.
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: analyzer, buy-and-hold tax, TRI import`.

### Task 13: Evaluation: windows, holdout, verdict

**Files:** Create `backtest/engine/evaluation.py`; Test `tests/backtest/engine/test_evaluation.py`

**Interfaces:**
- Produces: `windows(post_tax: pd.Series, bench_post_tax: pd.Series, years: int = 3, step: int = 1) -> pd.DataFrame` (start, end, cagr, maxDrawdown, benchCagr, excess, won); `Holdout(path: Path)`: `.start(data_end: str) -> str` (creates the file with `data_end - 730d` on first use, then fixed), `.check_open(strategy: str, reopen_reason: str | None) -> int` (raises unless first opening or a reason is given; returns the opening count), `.record(strategy, version, config_hash, result: dict)`; `verdict(windows_df, holdout_excess: float | None, share: float) -> dict` (`{"windows": "passed"|"failed", "windowShare": x, "holdout": "passed"|"failed"|"not opened", "pass": bool}`). Seed `backtest/holdout.json` with `live_rules`, `simple`, `simple_keep30`, `simple_no_small` as already opened (count 1, reason "run through 2026 before the lock").
- [ ] **Step 1:** Tests: windows on a 10-year synthetic curve (8 windows, dates exact); `test_holdout_start_is_fixed_after_creation` (call with a later data_end → same start); `test_second_opening_needs_a_reason`; `test_verdict_needs_both`.
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: rolling windows, holdout lock, verdict`.

### Task 14: Runner and CLI

**Files:** Rewrite `backtest/run.py` on the new engine (old functions kept only as `backtest/legacy_run.py` until Task 17); Modify `backtest/config.py` (`validate` per command; delete `broker`, `fill.mode`, `fill.realism`, `capital.composition`; add `strategy`, `engine`, `ledger`, `execution`, `evaluation` blocks with defaults off), `backtest/config/backtest.json`; Test `tests/backtest/engine/test_runner.py`

**Interfaces:**
- CLI: `python -m backtest.run [--check] [--overlay FILE ...] [--set KEY=V ...] [--strategy NAME] [--start D] [--end D] [--open-holdout] [--reopen-holdout REASON] [--losses] [--compare OVERLAY ...] [--workers N]`. `--overlay` repeatable and stacked in order; `--compare` runs one case per overlay (default set: `backtest/config/compare/pit_0.json`, `pit_50.json`, `pit_100.json`, `today.json`) in a process pool. Exit codes unchanged.
- Without `--open-holdout`, `end` = day before the holdout start; with it, through the data end.
- Manifest in every result: `gitCommit, configHash, dataHash, strategy, strategyVersion, engineVersion, python, packages{numpy,pandas,pyarrow}, start, end, wallSeconds`.
- [ ] **Step 1:** Tests: `test_run_without_holdout_never_reads_holdout_dates` (Review Focus 4: poison data from the holdout start; result identical to unpoisoned); `test_overlays_stack_in_order`; `test_compare_runs_each_overlay`; `test_manifest_fields`.
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: runner and CLI`.

### Task 15: Report: JSON and HTML

**Files:** Create `backtest/engine/report.py` (replaces `backtest/report.py`); Test `tests/backtest/engine/test_report.py`

**Interfaces:**
- Produces: `build(result, taxes, post_tax, bench, windows_df, verdict, manifest, labels) -> dict` (schemaVersion 2; sections: manifest, verdict, metrics.preTax/postTax, perYear, stress, windows, trades, fills, warnings, labels); `write_json(rep, path)`; `write_html(rep, path)`: one file, inline CSS and SVG (equity + benchmark, drawdown, per-year bars), trade list in `<details>`, labels and warnings, no `<script src>`, no external URLs.
- Labels include: "no dividends file", "today's names: survivorship bias", "prices split-adjusted", "rolling windows cut from one run", holdout openings count.
- [ ] **Step 1:** Tests: `test_html_is_self_contained` (no `http`, no `<script src`); `test_verdict_on_first_line_of_html`; `test_json_round_trips`.
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Engine: JSON and HTML report`.

### Task 16: Ponytail fixes in the tools

**Files:** Modify `backtest/parity.py`, `backtest/diagnose.py`, `backtest/xcheck.py`, `backtest/pituniverse.py`, `backtest/dividends.py`, `backtest/config/simple_keep30.json`, `backtest/config/simple_no_small.json`; Create `backtest/config/ablate/*.json` (one overlay per old ablate variant; values written out from today's `risk.json`, e.g. half slippage = each bucket's bps halved); Delete `backtest/ablate.py`.
- parity: catch only `app.analyst.common.Gate`; call `signals.build_targets` with the universe passed in instead of patching and scraping stdout.
- diagnose: per-lot fields from `tax.lots` (extend `lots` with price, cost per share, reason, bucket).
- xcheck: metrics from `analyzer.metrics`; keep `charges` check.
- pituniverse.attach: keep the pre-rename bhav history before the Yahoo series' first date.
- dividends: missing file → label, not silent.
- Variant overlays: only the differing keys; stacked on `simple.json`.
- [ ] **Step 1:** Tests: `test_parity_reports_a_crash_as_a_failure`; `test_diagnose_lots_equal_tax_lots`; `test_attach_keeps_pre_rename_history`; `test_missing_dividends_file_is_labelled`; `test_variant_overlay_equals_old_full_file` (stack result == old file content, deep-equal).
- [ ] **Step 2-5:** FAIL → implement → PASS → commit `Backtest tools: ponytail fixes`.

### Task 17: Retire the old core (after Deba's Beast run)

**Gate:** Deba runs on Beast `python -m backtest.run --overlay backtest/config/compat.json --end <old end>` and `python -m backtest.legacy_run --single --end <same>`; final NAV within 0.1% and equal trade count. Then a default run prints the per-fix difference table.
- Delete: `backtest/replay.py`, `backtest/fills.py`, `backtest/world.py` (move `deep_merge`, `config_hash`, `code_sha` to `backtest/engine/runner.py` in Task 14), `backtest/targets.py`, `backtest/report.py`, `backtest/legacy_run.py`, their tests; golden test now compares with a stored fixture `tests/backtest/engine/golden.json` written from the old engine before deletion.
- [ ] Commit `Backtest: remove the old replay core`.

### Task 18: Documentation

**Files:** Create `doc/backtest/architecture.md` (arc42 1-12, WAF pillars in sections 8 and 10), `doc/backtest/adr/0001-...md` to `0014-...md` (Nygard: Status, Context, Decision, Consequences), `doc/backtest/guide.md`; Move `doc/Backtest_Implementation_Plan.md` → `doc/backtest/history.md`; Delete `doc/Backtest_Engine_TDD.md`; Modify `CLAUDE.md` backtest section.
- ADRs: 0001 rewrite the core; 0002 event-driven daily loop; 0003 next-open fills (TradingView emulator); 0004 strategy protocol in app; 0005 injection over patching; 0006 numpy stop path, rebuilt daily; 0007 realism models off by default + compat profile; 0008 volume cap and remainder replacement; 0009 circuit locks inferred from prices; 0010 sqrt slippage; 0011 paise rounding; 0012 point-in-time verdict universe; 0013 rolling windows + holdout lock + verdict rule; 0014 stdlib HTML report.
- [ ] Verify every CLI flag in the guide exists (`python -m backtest.run --help` diff); commit `Docs: arc42, ADRs and guide for the backtest engine`.

### Task 19: Cleanup pass (Deba's last step)

- [ ] Review the whole branch diff for dead code, duplicates and over-complication; `ruff check`; full test suites; delete temp files; confirm `git diff main -- app/config` is empty. Commit `Cleanup`.
- [ ] Ask Deba before opening the pull request.
