# HPO engine: user guide

13 Dec 2026 · For Deba. How to tune a strategy's settings with the HPO engine, read the result, and open the holdout
when a setting passes. The design is in `doc/hpo/architecture.md`; the reasons are in `doc/hpo/adr/`.

Every command runs from the repo root (the folder with `CLAUDE.md`). The commands are the same in `cmd` on Beast and in a
terminal on the laptop.

## 1. What it does, in one paragraph

You write a small study file: which strategy, which settings to tune (at most 8), what to aim for, and how many tries (at
most 200). The engine runs that many backtests on the data before the holdout, each with different settings, and logs
every one. Then it takes the best and runs four checks for luck. If all four pass, it writes `candidate.json` and prints
the command that opens the holdout. If not, it tells you which check failed. It never opens the holdout itself.

## 2. Install

Once on each PC, and again after a pull that changes `hpo/pyproject.toml` or `hpo/uv.lock`:

```
uv sync --project hpo
```

This puts Optuna, `cmaes` and the backtest engine into the HPO project only. The live app doesn't get them.

Check it works:

```
uv run --project hpo python -m hpo.run --help
```

## 3. Write a study

A study is a JSON file in `hpo/studies/`. For example, [vol_adjusted_monthly_core_v1.json](../../hpo/studies/vol_adjusted_monthly_core_v1.json)
tunes four settings of the sample strategy on its `vol_adjusted_monthly` settings file:

```json
{
  "name": "vol_adjusted_monthly_core_v1",
  "strategy": "momentum_rotation",
  "overlays": ["backtest/config/vol_adjusted_monthly.json"],
  "params": {
    "top_n": {"settings": ["bull_largecap_top_n", "bull_midcap_top_n", "...", "bear_smallcap_top_n"]},
    "lookback": {"settings": ["bull_largecap_lookback", "...", "bear_smallcap_lookback"]},
    "keep_rank": {},
    "vol_adjust_days": {}
  },
  "goal": "windows.medianExcess",
  "caps": {},
  "sampler": "tpe",
  "tries": 120,
  "seed": 1,
  "workers": 8
}
```

(The file lists all twelve regime and size-group settings in each tie; `...` stands for them here.) No study tunes the
account's limits (minimum orders, name caps, heat cap, cash buffer, drawdown cap): they are `account.json`'s, set by Deba, not
a strategy's settings.

### The fields

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | Lower case letters, digits and `_` only. The study's folder is `hpo/data/<name>/`. |
| `strategy` | yes | A strategy's name (a folder in `STRATEGY_HOME`, e.g. `momentum_rotation`); the overlays must run it. Its lifetime tries are counted under this name, whichever settings file the overlays choose. |
| `params` | yes | 1 to 8 settings. `{}` keeps the strategy's limits; `{"low": 2.5, "high": 3.5}` narrows them; `{"settings": [...]}` makes a tie (below). |
| `tries` | yes | 1 to 200 search tries. |
| `overlays` | no | Backtest overlays applied in order; they choose the strategy's settings file (for example `backtest/config/vol_adjusted_monthly.json`) and may add others such as `backtest/config/compare/pit_0.json`. |
| `goal` | no | What to aim for (table below). Default `windows.medianExcess`. |
| `caps` | no | Limits on metrics, for example `{"postTax.maxDrawdown": {"min": -0.35}}`. A try that breaks a cap scores worst. |
| `sampler` | no | How the next settings are picked: `tpe` (default; learns from earlier tries which areas score well), `random`, `grid` (tries every grid point once, in an order shuffled by the seed; refused when a float setting has no step or the grid has more than 100,000 points) or `cmaes` (a search that shifts and reshapes around the best tries; it samples from the first batch, and from 10 finished tries on each batch starts from the best tenth of them). |
| `seed` | no | A whole number up to 4294967295, default 0. The same seed gives the same tries. |
| `workers` | no | How many backtests run at once, default 1, at most 32. Use 8 on Beast. On a PC with fewer CPUs a batch still holds `workers` tries (so the tries don't depend on the PC), but they run on one process per CPU. |
| `engine` | no | The backtest engine that runs the study, default `swing` (this repo's `backtest/run.py`). Section 14 adds one. |

Any other key is refused.

### Which settings exist

A study can tune any setting the strategy declares in its `params` section (Strategy SDK guide, section 4): each has its kind,
limits and step there, and the SDK checks every try's values against them. To list a strategy's settings:

```
uv run --project strategy_sdk python -m strategy_sdk check NAME
```

The sample strategy declares, among others, per regime (`bull`, `trend`, `weak`, `bear`) and size group (`largecap`,
`midcap`, `smallcap`): `<regime>_<group>_top_n` (0 to 30, step 1), `<regime>_<group>_lookback` (21 to 273, step 21) and
`<regime>_<group>_trend_ma` (0 to 250, step 25); and once: `keep_rank` (0 to 60), `vol_adjust_days` (0 to 252, step 21),
`momentum_skip_days` (0 to 63, step 21), `risk_per_position`, `atr_multiplier` (0.5 to 10, step 0.25), the size groups'
shares and the regime caps. Each declaration's `doc` text in `examples/momentum_rotation/strategy.py` says what it does.

**Ties.** A study setting with `"settings": [...]` is a name of the study's own that sets two or more declared settings to one
value (in the example, `top_n` sets all twelve `*_top_n` settings). The tied settings must share their kind and step;
the tie's limits are what they all allow. A setting can be in one tie only, and not tuned on its own as well.

### Rules for narrowing

- You can narrow a setting's limits, never widen them.
- A narrowed low or high must be on the setting's step grid (for `lookback`, 126, 147, 168 and so on).
- An untuned setting stays at its value with the overlays applied.

### Overlays

An overlay may set a tuned setting. That value is just the starting point (the "Default" column in the report); every
try writes its own value over it. `--check` refuses an overlay that leaves a setting outside its limits or off its grid,
gives settings the strategy refuses (its own checks), runs another strategy than the study's, sets a tie's settings to
different values (the starting point would be ambiguous), changes where the holdout is (`evaluation.holdoutFile` or
`evaluation.holdoutDays`), or sets `window.start` or `window.end`: a study's tries always run from the strategy's first ready day
to the day before the holdout start. A combination of settings the strategy refuses when it is built counts as a failed try.

### Goals

| Goal | Better is | Plateau tolerance |
|---|---|---|
| `windows.medianExcess` (default) | higher: the median excess return over the Nifty across the rolling windows | 0.01 |
| `windows.share` | higher: the share of windows that beat the Nifty | 0.1 |
| `postTax.cagr` | higher | 0.01 |
| `postTax.sharpe` | higher | 0.1 |
| `postTax.sortino` | higher | 0.1 |
| `postTax.calmar` | higher | 0.1 |
| `postTax.maxDrawdown` | higher (closer to 0; it is a negative fraction) | 0.02 |
| `postTax.ulcerIndex` | lower | 0.02 |

The plateau tolerance is how far from the best a neighbouring setting may score and still count as "about as good".

### Caps

A cap names a goal metric or one of the two exposure metrics, with `min`, `max` or both. Every study also gets two
caps that stop a try that got stuck in cash from passing as a low-risk win:

- `exposure.investedShare` at least 0.2: on average at least a fifth of the money is invested.
- `exposure.longestCashSessions` at most 252: never about a year or more in a row with less than 5% invested.

A study can only tighten these two: name one in `caps` to raise the `investedShare` minimum, lower the
`longestCashSessions` maximum, or add the other bound. A bound you don't name keeps its default, and a study that loosens
one (for example `"exposure.longestCashSessions": {"max": 400}`) is refused. `--check` prints the caps in force.

## 4. Check before you run

```
uv run --project hpo python -m hpo.run --check vol_adjusted_monthly_core_v1
```

You can give the study's name (a file in `hpo/studies/`) or its path. `--check` loads everything a run needs and writes
nothing. On the synthetic test world it prints:

```
study tiny: engine swing, strategy momentum_rotation, 1 settings (atr_multiplier), goal postTax.cagr, sampler grid, seed 1, 1 workers
overlays: none
caps: {"exposure.investedShare": {"min": 0.2}, "exposure.longestCashSessions": {"max": 252}}
in-sample: 2021-11-12 to 2023-02-23 (holdout starts 2023-02-24; opened 0 times for momentum_rotation)
lifetime tries for momentum_rotation: 0
tries: 3 (0 finished in hpo/data/tiny)
check ok: nothing written
```

The openings count is the run label's (`NAME.SETTINGS`, or an overlay's `strategy.label`), though the line names the study's
strategy.

On a PC with no market data it stops with `gate not met: no market data store at ...: run python -m marketdata backfill first`
(exit 3, as for any missing upstream input).

## 5. Run a study on Beast

```
uv run --project hpo python -m hpo.run run vol_adjusted_monthly_core_v1
```

It searches, then gates the best try, then writes the report. At the end it prints a few lines: the result, the report's
path, and on a pass the candidate's path and the holdout command.

Exit codes and their operator actions: CLAUDE.md, [Exit codes](../../CLAUDE.md#exit-codes). For `run`, 0 means the best try passed all four
checks, 1 that it was refused, failed or stopped, 2 that another run holds this study (or the tries ledger), and 3 that no setting qualified, the
gate said no or an upstream input is missing.

`run` refuses a study that already has tries; use `resume` for that.

Timing on Beast (20 Dec 2026, the old `simple_core_v1` study with 2 workers): 9.5 to 22 minutes a try. A run prints nothing until it
ends; to see how far it got, count the finished tries in `hpo/data/<study>/trials.jsonl`.

Before the first long run, do a small smoke test on Beast. Copy a study, then open the copy and change its `"name"` to
`smoke`, `"tries"` to 4 and `"workers"` to 2 (the folder the results go to comes from `"name"`, not from the file name):

```
copy hpo\studies\vol_adjusted_monthly_core_v1.json hpo\studies\smoke.json
uv run --project hpo python -m hpo.run run smoke --data-dir hpo/data/smoke --ledger hpo/data/smoke/tries.json
```

Press Ctrl-C once while it runs, then resume it with the same two options (section 7). The two options keep the smoke
test's tries out of the real lifetime ledger, so they don't count against the real studies. Because of that, a smoke study
never yields a candidate: with any ledger other than `hpo/tries.json` the study writes no `candidate.json`, prints no
holdout command, and its report and output warn that its tries aren't in the lifetime ledger. This is the first real test
of several worker processes on Windows. Its files land in `hpo\data\smoke\smoke`, because the study's name is added
to `--data-dir`. Delete `hpo\studies\smoke.json` afterwards.

## 6. Stop a study

- Press Ctrl-C once: the study stops after the running tries finish and are saved. It prints the resume command and
  exits 1. A stop during the last search batch goes on to the gate, but the gate starts no plateau run once stopped: when
  a neighbour of the best try still needs one, it prints "Stopped during the plateau runs ..." and exits 1, and `resume`
  finishes the gate.
- Press Ctrl-C twice: with one worker it stops at once. With several workers it waits for the backtests already running
  to end, then drops their results; on Beast that can take a few minutes, so wait. Those tries run again on resume, with
  the same settings. Finished tries are never lost. Don't press a third time.
- Ctrl-C before the search starts, or during `report`, stops at once: one line with the resume command, exit 1. During
  `run`, `resume` and `gate` the candidate and the report are written inside the stop handling, so a first Ctrl-C there only
  sets the stop flag and the command ends with its result's exit code.

## 7. Resume a study

```
uv run --project hpo python -m hpo.run resume vol_adjusted_monthly_core_v1
```

`resume` carries on a stopped or crashed study: it re-runs the unfinished tries, then continues to `tries`, then gates.
To run more tries, raise `tries` in the study file (at most 200) and `resume`. You may also change `workers`; the study
is accepted, but it won't give exactly the same tries as a straight run: each batch asks for `workers` new settings from
the tries finished before it, so another worker count moves the batch boundaries and the sampler sees another history.

Nothing else may change. If you edit the strategy, overlays, settings, narrowing, goal, sampler, seed or caps, or an
overlay or app config file, or if new data moved the holdout start, or you give another `--ledger`, or the in-sample
inputs changed (a stored price, index, membership, dividend or TRI row, or a holiday or special session, dated before the
holdout start, the backtest's
`ENGINE_VERSION`, the strategy class's `version`, or any code a try runs: the code hash), `run`, `resume`, `gate` and `report` refuse the study
and name the change (`--check` doesn't test this), for example:

```
error: hpo/data/tiny: the conditions changed since its tries were scored (the study's goal changed from postTax.cagr to postTax.sharpe); start a new study under another name to tune on the new conditions
```

Start a new study under a new name instead (for example `vol_adjusted_monthly_core_v2`).

## 8. Gate again, or rebuild the report

```
uv run --project hpo python -m hpo.run gate vol_adjusted_monthly_core_v1
uv run --project hpo python -m hpo.run report vol_adjusted_monthly_core_v1
```

`gate` judges the study again without searching. It runs only the plateau runs the study doesn't hold yet. It warns when
some tries were started but never finished, and points to `resume`.

`report` rebuilds `report.json` and `report.html` from the store and runs nothing. It judges the gate again on what the
store holds, so `candidate.json` stays only while that gate passes: if the strategy's lifetime count has grown since
(other studies ran), the deflated Sharpe check can now fail and the candidate is removed. It exits 0 once the report is
written.

`run`, `resume`, `gate` and `report` write `report.json`, `report.html` and `candidate.json` (or remove it) while they still
hold the study's lock, so another run of the study never sees a report and a candidate that disagree.

## 9. Read the report

Open `hpo/data/<study>/report.html` in a browser. It is one page with no links or scripts. From the top:

1. **Summary line**, for example "postTax.cagr: best 0.1541 after 3 tries in this study, 10 lifetime tries for momentum_rotation,
   holdout opened 0 times · gate not met: PBO and retention failed". Green on a pass; red when the gate is not met or no
   setting qualified.
2. **The message** the command printed.
3. **Open the holdout** (only on a pass): the command to run.
4. **Best settings against the defaults**: each tuned setting's best value, its value with the overlays applied, and
   whether it moved.
5. **Progress**: the best goal value so far, by try.
6. **Goal against each setting**: one scatter per tuned setting.
7. **Overfitting checks**: each check's value, limit, pass or fail, and why.
8. **Warnings**: failed tries, the share that broke a cap, plateau runs, unfinished tries.
9. **Tries**: every try with its batch, kind (search or plateau), status, goal value, settings and error.
10. **Study and manifest**: the study as run, and the best try's manifest (code, config and data hashes).

`report.json` holds the same, for scripts.

### The four checks

| Check | Passes when | Plain meaning |
|---|---|---|
| PBO | at most 0.2 | Split the days into 16 blocks; across every way of picking half as "past", how often is the past's best try in the bottom half of the "future"? Lower is better. |
| Deflated Sharpe | at least 0.95 | The chance the best try's Sharpe is real, after allowing for every distinct setting ever tried for this strategy (the lifetime count). |
| Retention | at least 0.6 | On the best try's own curve, rolling 5 years "train" then 1 year "test": the test years' growth over the train years' growth. |
| Plateau share | at least 0.8 | The best try's neighbours one step away in each setting: the share that score within the goal's tolerance of the best. A lone spike fails. |

### What a try's status means

| Status | Meaning |
|---|---|
| ok | Ran and stayed within the caps. |
| infeasible | Ran but broke a cap (or lacked the goal metric). Scored worst. Counts as a lifetime try. |
| failed | The backtest raised, for example the strategy refused the combination when it was built (`SettingsInvalid`). The error is in the table. Not a lifetime try. |
| unfinished | Started but not finished (a stop or a crash). `resume` runs it. |

### The verdict

| Verdict | Meaning |
|---|---|
| all four checks passed | `candidate.json` is written and the holdout command is printed. |
| gate not met | The best try failed at least one check; the report names which. |
| no setting qualified | Fewer than two tries finished within the caps; the message gives the counts. |
| stopped | The study stopped before the gate finished; resume it. |

"(the search space ran out first)" means the sampler had no new settings left before `tries` was reached, which happens
with small spaces.

## 10. Open the holdout with the printed command

Only on a pass, and only you run this. The engine prints it, for example:

```
uv run --project backtest python -m backtest.run --overlay backtest/config/vol_adjusted_monthly.json --overlay hpo/data/vol_adjusted_monthly_core_v1/candidate.json --open-holdout --reopen-holdout "hpo study vol_adjusted_monthly_core_v1"
```

The command stacks the study's overlays, then the candidate (the tried settings as `strategy.params`). The holdout counts
openings per label (`momentum_rotation.vol_adjusted_monthly` here); because that label is already recorded as opened, it adds `--reopen-holdout` with the study as the reason, so `backtest/holdout.json` records this opening. Every
report shows how many times the holdout has been opened for that label; the line names the study's strategy ("opened N
times for momentum_rotation"), but the count is the run label's.

Think before you run it: each opening is one more look at the last two years, and it shows in every report from then on.

## 11. The lifetime tries ledger

`hpo/tries.json` (committed) holds every distinct setting ever tried per strategy, across all studies. The deflated
Sharpe check uses its count. It only grows.

- Never edit `hpo/tries.json` by hand. Commit it after a study, like `backtest/holdout.json`.
- It was started with the designs already run by hand: the old live strategy with no overlay and with each overlay in
  `backtest/config/ablate/` (8 distinct; `shipped.json` is the same as no overlay), and the old simple design and its two
  variants (3). Their keys changed with the minimum-order change of 14 Dec 2026, the removal of unread config keys on 21 Dec
  2026 and the risk manager on 22 Dec 2026, and the committed ledger keeps every set (56 under `live_rules`, 18 under `simple`).
  The Strategy SDK's `momentum_rotation` replaced both, and counts all their tries as its own (Deba, 23 Dec 2026: "One count for
  the strategy"): `hpo/hand_run_designs.json` lists the names it carries (`carriedOver`), and `seed-ledger` copies their tries
  under `momentum_rotation` (74). The deflated Sharpe check therefore counts each design more than once, which only makes it
  stricter. A strategy that carries no earlier names gets the hand-run designs of the file instead. It is safe to repeat and
  adds nothing already there:

  ```
  uv run --project hpo python -m hpo.run seed-ledger
  ```

The four strategies of the January 2027 search (`dual_horizon_momentum`, `residual_momentum`, `trend_breakout`,
`lowvol_momentum`) each carry `momentum_rotation`'s tries and one another's (Deba, 2 Jan 2027: "Count all tries"), so each new
design faces a stricter deflated Sharpe check. A copy holds only the tries made by then: run `seed-ledger` again before each
of their studies.

What counts as a distinct try: the run's label, the strategy's settings after the try's values are applied, the cost model
and the account file's SHA-256. A universe or write-off overlay (`backtest/config/compare/*`) doesn't make a new try. A cost
change under `costs` (like `half_slippage.json`) does: it is another look at the strategy, and counting more only makes the
check stricter. A failed try doesn't count; an infeasible one does; plateau runs do.

## 12. Files a study writes

```
hpo/data/<study>/          not in git
  trials.jsonl             every try, as it was started and finished
  returns/<n>.parquet      each finished try's daily post-tax returns
  conditions.json          what the tries were scored under
  report.json, report.html the report
  candidate.json           only while the last gate passed
  .lock                    while a run holds the study
hpo/tries.json             in git: the lifetime ledger
```

`--data-dir FOLDER` and `--ledger FILE` move these, for tests. The study's own folder is then `FOLDER/<study>`. A study
counted in any ledger other than `hpo/tries.json` never yields a candidate, and the store records which ledger it used, so
it can't be resumed, gated or reported under another one. Paths with `"` or `%` in them are refused, because the printed commands couldn't be pasted into `cmd`.

## 13. Tune a new strategy

Every strategy written on the Strategy SDK can be tuned as it is: its `params` section declares each setting's kind, limits and
step, and that is the space a study searches (`strategy_sdk.api.settings_space`). There is nothing to register. Put the strategy
in `STRATEGY_HOME`, write an overlay that runs it (`{"strategy": {"name": "NAME", "settings": "SETTINGS"}}`) and name both in the
study. The study's first day is the latest first ready day over the tuned settings at the ends of their limits (the strategy's
schedule says when it is ready), so every try starts on the same day. Nothing in `strategy_sdk/` may import `hpo`.

## 14. Add an engine adapter

The core (`hpo/core/`) knows nothing about this repo's backtest, and the command line picks the engine a study names. To
let a study run on another backtest engine:

1. Write an adapter module outside `hpo/core/`, for example `hpo/adapters/other.py`, that implements the three ports in
   `hpo/core/ports.py`:

   | Port | Methods | Must |
   |---|---|---|
   | `Evaluator` | `evaluate(params, start, end) -> TrialResult` | Run one backtest with the settings over the ISO dates `start` to `end`. Return daily post-tax returns indexed by ISO session date (one row per session), flat metrics with every goal key (None when it can't be computed), the trade count, the lifetime try key, the longest look-back in sessions, and a manifest. Never read a day on or after the holdout. Raise on a bad combination; the runner logs it as a failed try. |
   | `Tunable` | `space(strategy)`, `defaults(strategy, overlays)` | Give the settings, limits and constraints as plain data (`{"name", "kind", "low", "high", "step"}`, with `"log"` for a float and `{"name", "kind": "choice", "choices"}` for a choice; and `{"terms", "low", "high"}`), and each setting's current value. |
   | `HoldoutGuard` | `first_locked_day()`, `openings(strategy)` | Give the holdout's first day as an ISO date and the count of openings. Read only. |

   Also give an `EvaluatorFactory`: a callable with no arguments that builds the evaluator inside a worker. It must pickle,
   because the pool uses `spawn`, so make it a module-level class. Load the engine's data in the factory's call, not per try.
2. In the same module, write an `Engine` object (the protocol is in `hpo/engines.py`) and name it `ENGINE`:

   | Member | Gives |
   |---|---|
   | `build_setup(spec)` | A `Setup`: the three ports, the factory, the study's first day, a function from a try's settings to the candidate overlay's overrides, and a fingerprint of the configs the study runs on (so an edited config file stops a resume). Refuse a study the engine can't run with `ValueError`. |
   | `holdout_command(spec, candidate, openings)` | The command you run to open the holdout with the candidate overlay, quoting paths with `shell_arg`; or None when the engine has no holdout, and then nothing is printed. |
   | `seeds()` | The designs already run by hand, as `(strategy, label, try key)`, for `seed-ledger`; `[]` when there are none. |
   | `carried_over()` (optional) | `{strategy: [the names it replaced]}`: `seed-ledger` copies those names' tries under the strategy first. Not part of the `Engine` protocol; an engine without it carries nothing. |
   | `errors` | The engine's own exceptions that mean "refused" (missing data, a config it won't run). They print as one line with exit 1. An upstream input not there yet goes in `gates` instead. |
   | `gates` | The engine's exceptions that mean "not ready yet" (an upstream input missing, such as `backtest.data.MissingInput`). They print as `gate not met: …` with exit 3, retried by the next attempt. |

   `SwingEngine` at the end of `hpo/adapters/swing.py` is the full example; `FakeEngine` in `tests/hpo/fakes.py` is the
   smallest one.
3. Add one line to `ENGINES` in `hpo/engines.py`: `"other": "hpo.adapters.other:ENGINE"`. Engine names are lower case
   letters, digits and `_`. The command line imports an engine only when a study names it.
4. Set `"engine": "other"` in the study file. A study that names no engine runs on `swing`; an unknown name is refused,
   listing the known ones.

The store records the engine with the study, so a study started on one engine can't be resumed on another. The lifetime
ledger counts tries per strategy name, so a strategy of the same name on two engines shares one count.

Keep the adapter outside `hpo/core/`: `tests/hpo/test_boundary.py` fails if a core module imports anything but the
standard library, numpy, pandas and optuna. Test it the way `tests/hpo/test_cli.py` tests the fake engine: register it
with `monkeypatch.setitem(engines.ENGINES, ...)` and run a small study through `hpo.run.main`.

## 15. Run the tests

```
uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo
uv run ruff check hpo tests/hpo
```

Tests are offline and need no market data. The first is the HPO suite (the same command in cmd); the second is the linter.

## 16. Known limits

- Several workers (each a separate Python process started fresh, which Windows requires), Ctrl-C with several workers,
  resume and the study lock were tested on Beast on 14 and 20 Dec 2026 (section 5). Each worker used 0.9 to 1.25 GB there,
  so on a 16 GB laptop keep `workers` to what free memory allows rather than one per CPU.
- A second Ctrl-C drops the results of tries still running in the worker pool. They run again on resume.
- With `"workers": 1` the backtests run in the command's own process, and that process caps pyarrow at one thread as
  every worker does (`init_worker` in `backtest/workers.py`), so a try runs as it would in a worker.
- The holdout start is pinned by the first backtest run (any `backtest.run` that isn't refused, not only an opening); the
  HPO engine never pins it. Until it is pinned its start moves as new data arrives, and after a data update that moves it
  an old study can't be resumed, gated or re-reported. Its last `report.json` and `report.html` stay as they were.
- A lock left by a crash is taken over under a guard file (`<lock>.takeover`), and only if it is unchanged, so two runs
  started together after a crash can't both hold it: one exits 2. The take-over prints a warning naming the old process id.
  The guard holds its run's process id, and a guard left by a run that has ended is removed the same way, with a warning.
  On Windows a lock or guard whose process id now belongs to a process that started after it was written (a power cut, then
  a restart) is taken over the same way, with a warning saying the id was reused; elsewhere such a lock gives exit 2 naming
  that process: delete the lock when no run is going.
  Only a guard holding no process id (a crash in the instant between creating it and writing the id) gives exit 2 with a
  message naming that file, until the machine restarts: delete it when no run is going.

## 17. When something goes wrong

| Message | What to do |
|---|---|
| `busy: another run holds hpo/data/<study>/.lock` | Another run of this study is going. Wait for it, or stop it. If none is running, the next run takes the old lock over by itself; if it still says busy (the process id in the lock now belongs to another program), delete the `.lock` file. |
| `busy: the tries ledger ... could not be locked` | Another study is writing the ledger. Try again. |
| `already holds N tries; resume with: ...` | Use `resume`, not `run`. |
| `holds no tries; start it with: ...` | Use `run` first. |
| `the conditions changed since its tries were scored (...)` | Something in the study, its configs, its in-sample data, the code a try runs ("fingerprint X to Y" covers configs, data and code) or the engine or strategy version changed, the holdout moved, or another `--ledger` was given. Start a new study under a new name. A study made before the move to the market data store hits this once: its in-sample data changed on purpose (`doc/marketdata/adr/0006-frozen-in-sample-prices.md`). |
| `the name '...' appears twice in one object` | The study file gives one key twice; JSON would keep only the last. Remove one. |
| `caps.<metric>: ... loosens the default ...` | A study can only tighten the two stuck-in-cash caps. Remove the cap or tighten it. |
| `no market data store at ...` or `no NIFTY 50 index in the market data store` | This PC has no market data. Run `python -m marketdata backfill`, or use Beast. |
| `... TRI ...` | The stored total return index doesn't cover the in-sample span. Import a newer one with `python -m marketdata import-tri FILE`. |
| `...: with the overlays [...] the settings are invalid: X: ... is outside LOW..HIGH` | An overlay sets a tunable setting to a value the strategy doesn't allow (or one its own checks refuse). Fix the overlay or use another. |
| `...: window.start ...: a study can't use a window` | An overlay (or `backtest.json`) sets the first or last day. Take it out; the study picks its own days. |
| `...: the overlays run the strategy '...'` | The study's `strategy` and the strategy its overlays run differ. Fix one of them. |
| `...: the tie ...'s settings differ in the study's settings` | The overlays set a tie's settings to different values. Make them equal, or tune them separately. |
| `...: ties settings the strategy doesn't declare` or `differ in kind, step or options` | Fix the tie's `settings` list. |
| `tries ledger shrank` | Someone removed keys from `hpo/tries.json`. Restore it from git. |
