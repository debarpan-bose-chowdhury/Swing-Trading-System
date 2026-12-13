# Backtest engine upgrade: design

Status: approved and implemented (13 Dec 2026). Base branch: `refactor-layers`. Work branch: `claude/backtest-core-rewrite`.

## 1. Intent and why

Deba uses the backtest to decide whether a strategy is worth real money. Every design tried so far (the live rules, the
simple design and its two variants) lost to the Nifty over 2008 to 2026, and the next candidates need an engine whose
verdict can be trusted without re-checking it by hand. Deba asked for:

- a professional engine, measured against the open-source engines (LEAN, NautilusTrader, zipline-reloaded, backtrader,
  vectorbt, backtesting.py) and TradingView's strategy tester;
- a core rewritten from scratch (Deba's pick over extending the current engine or moving to an open-source core);
- the current design analysed, unnecessary and over-complicated code removed (the "ponytail" review), faster runs,
  lower risk of wrong results, and the Well-Architected (WAF) pillars and SOLID principles followed;
- documentation to a standard: arc42 architecture description, architecture decision records (ADRs) and a user guide;
- a cleanup pass at the end.

Success: a strategy's verdict (beats or loses to the Nifty 50 TRI after charges and tax, on rolling windows and on a
locked holdout) comes out of one command, fast enough to iterate, and with no known way for the engine itself to flatter
or hide a result.

## 2. Decisions Deba made (as stated)

| Topic | Decision |
|---|---|
| Base | Build on `refactor-layers` now; don't wait for PR 30. |
| Strategies | The engine runs any strategy added in the strategy code. Each strategy owns its ranking, exits, sizing, drawdown ladder, risk cap and surveillance blocks; there are no shared guards. |
| Realism | Model a volume cap, circuit locks and size-based slippage. No settlement delay. |
| Report | HTML report plus JSON. |
| Overfitting | Rolling-window evaluation plus the last two years locked, opened once per strategy. |
| Verdict | Pass = beats the Nifty after charges and tax on the locked holdout and in at least 60% of rolling 3-year windows. |
| Docs | arc42, decision records and a guide. |
| Core | Rewrite the core from scratch. |
| Review | Analyse the current design; ponytail review; fix designs, speed, risk; WAF and SOLID. |
| Finish | A cleanup pass after everything else. |

Constraints that carry over from earlier work: `app/config` stays as on `main`; never push `laptop-wip` or
`backtest-data.zip` (the repo is public); full price history lives only on Deba's laptop (Beast), so long runs are Deba's
to start; the repo's CLAUDE.md rules hold (no `.env`, no orders, no `--force`, `ruff check` passes, run from the repo
root via `uv run`, tests offline).

## 3. What the current engine is, and what the review found

Architecture today (`backtest/`, about 3.4k lines): `world.World.build` loads config, the in-memory price data
(`PitData`), the point-in-time universe and `Targets`; `replay.simulate` walks the index's dates and, per day, credits
dividends, closes ended names, fills queued signals at the Open (`fills.execute`, a copy of `app.risk.shadow.apply`),
then calls the live `app.risk.run.decide()` with its state and NAV readers monkeypatched to memory, and queues the
actions. `tax` and `report` run afterwards; `diagnose`, `xcheck`, `ablate` and `parity` are side tools.

What the engine does well and the rewrite keeps: it replays the live rules exactly, with next-open fills, Angel One
charges, dividends, FIFO capital-gains tax, a point-in-time universe from NSE bhavcopies, and a look-ahead canary.

Review findings that shape this design (profiled on the synthetic test data: about 96 ms per simulated day):

1. **Speed is lost in the live risk code, not in `backtest/`.** `decide()` takes 86% of run time; inside it
   `monitor.holdings` rebuilds each held name's stop path from its track start every day in pandas (`stops.stop_path`,
   about 12 ms per position-day, growing with holding length). History slicing returns the whole series up to the day
   and copies it (`pit.PitStore.read_fresh`), so the run is close to quadratic. The engine's own code is under 3%.
2. **Monkeypatching instead of injection.** `decide()` reads state and NAV from disk; the engine swaps
   `load_state`/`read_nav` process-wide with `unittest.mock.patch` and passes fake paths. `decide()` also reads the live
   `analyst_status.json` every simulated day.
3. **Silent result changers.** A name whose newest bar is merely missing is written off at its last close with no grace
   period; `parity.py` turns any crash into "live refused" so parity can pass while broken; a missing `dividends.csv`
   silently means no dividends; simulated days come from the index's rows, so a missing index row skips a day; the
   point-in-time and static selection paths build different lookback windows for the same names.
4. **Duplication.** Fill maths copied from `shadow.apply`; FIFO lot matching re-implemented in `diagnose`; metrics
   re-implemented in `xcheck`; `ablate` and `run --compare` each have a process pool and a results table; the two variant
   overlays are 150-line copies of `simple.json` that differ by 1 to 5 keys.
5. **Dead code and config.** The `broker` block, `fill.mode`, `fill.realism`, `--single`, `Result.targets`,
   `capital.composition` (only checked for equality with the analyst's), and fallbacks for keys that are never produced.

## 4. Goals

1. A new simulation core in `backtest/engine/`, written from scratch, with one job per component and every outside
   dependency passed in (Section 6).
2. A strategy interface in the app's strategy layer; today's live rules become the default strategy and produce the same
   results as the current engine (Section 7).
3. Realism models: volume cap with spill-over, circuit locks, size-based slippage; all off by default so the default run
   reproduces today's numbers (Section 8).
4. A results package: versioned JSON plus one self-contained HTML file, benchmarked against the Nifty 50 TRI
   (Section 9).
5. Rolling-window evaluation and a two-year holdout that a strategy can open once (Section 10).
6. Speed: a full 2008 to 2026 point-in-time run of the default strategy on Beast in **under 15 minutes** (the variant runs
   took about 1.5 hours each), and `--compare` runs in parallel.
7. Every finding in Section 3 fixed or deleted.
8. Documentation in arc42, ADRs and a guide (Section 12), and the old design doc retired.

## 5. Non-goals and anti-goals

Non-goals: changing live trading behaviour; placing orders; intraday bars; shorting, F&O or margin; settlement delay
(Deba said no); a vectorised engine; new data sources (the NSE MCP idea waits until a strategy is profitable); tuning or
picking strategies; editing `app/config`; adopting an open-source engine as a dependency.

Anti-goals (a failure even if it runs): an engine that makes results look better than reality (look-ahead, optimistic
fills, survivorship); any data gap that changes a result without an error or a report label; a way to look at the
holdout without it being recorded; a default run whose numbers differ from today's engine without an explained reason;
a slower run than today.

## 6. The new core

Event-driven, one daily bar at a time, on NSE sessions from `app.market.tradingcal.Calendar` (not the index's rows; a
session with no index row fails the run with a clear error).

Components (each a small module with one job; collaborators are `typing.Protocol`s so a model can be swapped without
touching the loop; SOLID's single-responsibility, open/closed and dependency-inversion points):

| Component | Job | Notes |
|---|---|---|
| `clock` | Yields sessions start..end from the Calendar. | Fails on a session with no benchmark row. |
| `feed` | Point-in-time market data: per-ticker numpy arrays (date, OHLCV, adj close), an as-of cursor, membership per day. | Built once from today's `prep`/`pituniverse` outputs; O(1) as-of lookups; history views are slices, not copies. Exposes the two-tier `read_fresh`/`read_archive` the live `Store` expects, so the live code reads it unchanged. |
| `broker` | Holds pending orders and fills them at the next session's Open through the execution models. | Order lifetime: the live `carryOverDays`. |
| `execution` | `FillModel` (next open), `VolumeCap`, `CircuitLock`, `Slippage`, `Costs`. | Costs reuse `app.analyst.costs`; fill maths is one pure function shared with `app.risk.shadow`. |
| `ledger` | Cash, positions, fills, corporate actions (dividends, split-adjusted quantities, delisting). | Money rounded to paise per transaction, as a contract note does. Delisting only after the name has had no rows for N sessions (default 5, as `pituniverse.usable`). |
| `strategy` | Calls the strategy's `on_session`, collects orders. | See Section 7. |
| `tax` | FIFO lots, STCG/LTCG by date, post-tax curve. | Current `tax.py` logic kept, rewritten to the new ledger; `diagnose` reads its lots. |
| `analyzer` | Metrics, benchmark comparison, stress windows, per-year table. | One metrics module; `xcheck` and the report both use it. |
| `report` | JSON and HTML writer. | Section 9. |
| `evaluation` | Rolling windows and holdout lock. | Section 10. |
| `runner` | `run` (one config), `compare` (N overlays in parallel processes), run manifest. | Replaces `run.py` modes and `ablate.py`. |

The day loop, in order: credit dividends; close delisted names; fill pending orders at the Open; advance the feed's
cursor to the session; call the strategy; queue its orders; record the NAV row. Same order as today, so the default
strategy's results match.

Run manifest (in every JSON result): git commit, config hash, data hash, strategy name and version, engine version,
Python and package versions, start/end, wall time. Two runs with the same manifest must give identical results
(determinism test).

Data layer unchanged in role: `bhav`, `links`, `adjust`, `pituniverse`, `universe`, `prep`, `surv_proxy` and the
dividends loader stay as the offline pipeline that builds the feed's inputs. The ponytail fixes in Section 11 apply to
them, but they are not rewritten.

## 7. Strategy interface

New package `app/strategy/` (the app's strategy layer, next to `app/analyst/rankers.py`):

- `base.py`: a `Strategy` protocol: `name`, `version`, `warmup_sessions`, `on_session(view) -> Decision`, where `view` is
  a read-only as-of market view plus the strategy's own book and state, and `Decision` holds orders (ticker, side,
  quantity, reason) and the strategy's new state. The strategy owns its ranking, exits, sizing, ladder, risk cap and
  surveillance blocks; the engine owns none of them.
- `live_rules.py`: the default strategy. It builds targets on rebalance days (today's `Targets` logic, single selection
  path) and calls the live `app.risk.run.decide()` with its state and NAV history passed in.
- `registry.py`: `STRATEGIES = {"live_rules": ..., "simple": ...}`, picked by `strategy.name` in the backtest config,
  the same registry pattern as `RANKERS`.
- `simple.py`: today's `simple.json` overlay as a real strategy if the overlay can't express it; otherwise the overlay
  stays and `simple` is `live_rules` with that overlay.

Live app changes, behaviour unchanged, each guarded by the existing parity tests:

- `decide()` takes its state and NAV history as arguments; the live `run()` loads them from disk and passes them in.
  The `untracked` list is read by `run()`, not `decide()`. This deletes the monkeypatching.
- `stops.stop_path` and `monitor.holdings` compute on numpy arrays. The stop is still rebuilt from the track start every
  day (see 16.6); same algorithm, same numbers, far less work per call.
- `shadow.apply`'s per-action fill maths moves into one pure function that the engine's broker also calls.

The live pipeline does not run `app/strategy/` yet; switching the live run to the strategy registry is out of scope.

## 8. Realism models

All default to off, so a default run matches today's engine; each switches on by config and is named in the report.

- **Volume cap.** A fill uses at most `participationPct` (per bucket) of the session's volume; the rest spills to the
  next session's Open until the order's lifetime ends. Matches zipline's `VolumeShareSlippage` cap and the live
  `liquidity.maxParticipationPct` value.
- **Circuit locks.** Inferred from prices, since NSE band history isn't available: a session where Open = High = Low =
  Close and the move from the previous close is at least the name's band (from the surveillance band data when present,
  else the bucket's default band) is locked; buys don't fill at an upper lock, sells don't fill at a lower lock; the
  order waits like a spill.
- **Size-based slippage.** Default stays today's fixed bps per bucket (10/25/50). The new option adds a square-root
  impact term: `bps = fixed + k * sqrt(order value / ADV value)`, `k` per bucket in config.

## 9. Results: JSON and HTML

- JSON (`backtest/data/runs/<run-id>.json`, schema versioned): manifest, config, daily NAV pre and post tax, benchmark
  curve, fills with reasons, trades (round trips), metrics, per-year table, stress windows, rolling-window table,
  holdout result if opened, warnings and data labels (e.g. "no dividends file").
- HTML (same name, `.html`): one self-contained file (inline CSS and SVG, no scripts from the internet, no new
  dependency), sections: summary verdict vs the benchmark; equity and drawdown curves; per-year returns; rolling-window
  table; trade list with filters done in plain HTML (details/summary); charges and tax; warnings and labels.
- Metrics, after charges, pre and post tax: CAGR, annual volatility, Sharpe (daily returns, x sqrt(252), risk-free from
  config), Sortino, Calmar, max drawdown and its length, time under water, profit factor, win rate, average win and loss,
  expectancy, exposure, turnover, charges as a share of capital, trade count; vs benchmark: excess CAGR, beta, alpha,
  tracking error, information ratio, up/down capture. These cover TradingView's strategy-tester list and pyfolio's
  tearsheet.
- Benchmark: Nifty 50 TRI from NSE's index site, downloaded on Beast by a new `prep --benchmark` step; the price index
  stays as a second line.

## 10. Rolling windows and the locked holdout

- Rolling windows: 3-year windows, stepped 1 year, over the in-sample span; the report shows each window's CAGR,
  drawdown and excess over the benchmark, and the share of windows the strategy beat the benchmark.
- Verdict (Deba's choice): a strategy **passes** only if, after charges and tax, it beats the benchmark on the locked
  holdout **and** in at least 60% of the rolling 3-year windows. The benchmark is the Nifty 50 TRI taxed as a buy-and-hold
  (long-term gains tax on exit at each window's end), so both sides pay tax. Until the holdout is opened the verdict reads
  "windows: passed/failed, holdout: not opened". The rule and the 60% threshold live in the backtest config.
- Holdout: the last two years of available data. A run that includes them needs `--open-holdout`. The first such run
  for a strategy records (strategy name, version, config hash, date, result) in `backtest/holdout.json`, committed to the
  repo. Any later holdout run for the same strategy name is refused unless `--reopen-holdout "<reason>"`, and the reason
  and the count of openings are printed on the report's first line. A changed config or version is a new strategy only
  if its name changes; renaming is visible in the file.

## 11. Ponytail fixes outside the core

- Delete: the `broker` config block, `fill.mode`, `fill.realism`, `--single`, `Result.targets`, `capital.composition`,
  dead fallbacks in `diagnose`, the `reference_dir` test seam, global caches `_BUILT`/`_W`.
- Merge: `ablate.py` into `runner compare`; its variants become small overlay files; `simple_keep30.json` and
  `simple_no_small.json` shrink to the keys that differ (overlays stack).
- Fix: `parity.py` catches only the app's `Gate`; it calls `signals.build_targets` directly instead of scraping stdout.
  `diagnose` uses `tax.lots`. `xcheck` keeps its independent charges check and uses the analyzer for metrics.
  `pituniverse.attach` keeps the pre-rename history of a renamed name. A missing dividends file is a report label.
- `config.validate` checks only what the command uses.

## 12. Documentation

- `doc/backtest/architecture.md`: arc42 sections 1 to 12 (goals, constraints, context, solution strategy, building
  blocks, runtime, deployment, cross-cutting concepts, decisions index, quality, risks, glossary). WAF pillars appear in
  quality and cross-cutting concepts: reliability (determinism, fail loudly on data gaps, resumable data steps),
  security (no secrets, read-only broker, no network during a run, public-repo rules), cost (run time, charges model),
  operational excellence (manifest, logs, CI tests, guide), performance (numpy hot paths, parallel compare).
- `doc/backtest/adr/NNNN-title.md`, Nygard format: one per decision in Section 2 plus the engine choices (event-driven
  daily core, next-open fills as TradingView's emulator, strategy protocol in the app, injection instead of patching,
  realism off by default, paise rounding, holdout lock, stdlib HTML).
- `doc/backtest/guide.md`: install, prepare data on Beast, run, compare, open the holdout, read the report, add a
  strategy, troubleshooting.
- `doc/Backtest_Engine_TDD.md` is replaced by the above and deleted; `doc/Backtest_Implementation_Plan.md` moves to
  `doc/backtest/history.md` unchanged. CLAUDE.md's backtest section is rewritten to the new commands.

## 13. Acceptance and migration

1. Unit tests per component; the look-ahead canary and determinism tests carried over; parity tests kept.
2. Golden test: on the synthetic test data, the new core with `live_rules` and realism off matches the old engine's NAV
   rows, fills and cash exactly (the old engine stays on the branch until this passes).
3. On Beast, Deba runs the full-history default case on both engines; final NAV within 0.1% and the same trade count,
   with any difference explained. Then the old core (`replay.py`, `fills.py`, `world.py`, `targets.py`, `run.py`,
   `ablate.py`) is deleted on the branch.
4. Timing on Beast recorded in the guide.
5. Cleanup pass (Deba's last step): `/simplify`-style review of the whole diff, `ruff check`, tests, dead files.
6. Pull request only after Deba says yes.

## 14. Approaches considered

1. Extend the current engine: keeps the replay and adds features around it. Least work, but keeps the patching design.
2. Adopt an open-source core (NautilusTrader or zipline-reloaded): maintained realism models, but can't replay the live
   rules, needs a port of rules, charges, tax and data, and adds heavy dependencies.
3. **Rewrite the core from scratch (picked by Deba):** a clean event-driven core with injected models, the strategy
   interface and the live rules as the default strategy. Largest job and the most risk of changing trusted results; the
   golden and Beast parity checks in Section 13 are how that risk is controlled.

## 15. Open points

- REA findings on TradingView's engine (from the session on Beast) are pending. If they show a fill or metric rule that
  differs from the documented broker emulator, the matching ADR and model are updated; the core design doesn't change.

## 16. Calls settled after the builder check (my calls, for Deba to check)

1. **Result-changing fixes and the parity checks.** Each fix that changes numbers (paise rounding, the delisting grace,
   the single selection path, the Calendar clock) has a switch. A `compat` profile (`backtest/config/compat.json`) turns
   them all to today's behaviour; the golden test and the Beast parity run use it. The default config turns every fix on,
   and the first Beast run prints a table of how much each fix moved the result. The shared fill function keeps
   `shadow.apply`'s rounding exactly; the engine's paise rounding sits in the ledger, outside it.
2. **Universe.** Point-in-time is the default and the verdict case. Today's-names mode stays as an overlay, labelled as
   biased upward. The write-off share of names that stop trading is a ledger setting; `compare` ships the standard set
   0%, 50% and 100% as overlays. "The full-history default case" in 13.3 means point-in-time with 0% write-off.
3. **Holdout dates.** The holdout start is pinned in `holdout.json` when the file is created and doesn't move as data
   grows. Runs without `--open-holdout` end the day before it. Parity runs pass an explicit end date. `live_rules`,
   `simple`, `simple_keep30` and `simple_no_small` are recorded as already opened, because their earlier runs went
   through 2026.
4. **Rolling windows** are cut from one continuous run (the standard walk-forward view of one equity curve); each window
   starts with whatever the strategy held. The report says so.
5. **Prices stay split-adjusted.** Raw prices aren't stored for the Yahoo names, so the ledger keeps trading in
   split-adjusted units, as today, and the report labels it. Circuit locks are detected from ratios, which adjustment
   doesn't change.
6. **Live stop calculation.** Live keeps rebuilding the stop path from the track start every day (it must, because
   adjusted history is rewritten on ex-dates). The speed-up is the same algorithm on numpy arrays, with identical output,
   plus the feed's slice-not-copy history. No carry-forward in live.
7. **Volume-cap remainders.** An unfilled remainder waits until the order's lifetime ends. A new order for the same
   ticker and side replaces it (the latest intent wins), so a repeated STOP or a top-up doesn't double up. The strategy
   view exposes open orders read-only; `live_rules` doesn't need them.

## 17. Left to the builder

Package and module names inside `backtest/engine/`; the exact `Protocol` signatures; HTML layout and styling; whether
`simple` needs its own strategy module; test fixture sizes; the order of implementation steps; the numpy layout of the
feed.
