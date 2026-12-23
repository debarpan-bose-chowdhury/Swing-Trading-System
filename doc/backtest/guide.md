# Backtest engine: user guide

How to prepare data, run a strategy, compare cases, open the holdout and read the report. The design is in
[architecture.md](architecture.md) and the decisions in [adr/](adr/).

Every command runs from the repo root with the backtest's own uv project, and is the same in `cmd` and in bash:

```
uv run --project backtest python -m backtest.<module> <flags>
```

Exit codes (the table is in CLAUDE.md): 0 ok, 1 failed or refused (the message says why; a bad command line too), 3 an input
is missing (run the upstream stage it names).

## 1. Install

```
uv sync
uv sync --project backtest
uv run --project backtest python -m backtest.run --check
```

`backtest/pyproject.toml` depends on the root project (editable; it brings duckdb for the market data store) plus numpy, pandas and pyarrow. `run --check` validates
`backtest/config/backtest.json`, the compat and compare overlays and everything a run checks before it starts (the app configs,
the strategy, the market data store and its index, and the sessions), says where the holdout starts and whether a Nifty 50 TRI
is stored. It needs no network and writes nothing; like a run, it exits 3 when the market data store or its index is missing.

Tests (offline, synthetic data):

```
uv run --project backtest pytest -c backtest/pyproject.toml tests/backtest
```

## 2. Prepare data on Beast

The backtest reads everything from the market data store (`marketdata/`, see `doc/marketdata/guide.md`): prices, the `^NSEI`
index, the point-in-time universe, dividends, the trading calendar and the Nifty 50 TRI. It writes everything it derives to
`backtest/data/` (git-ignored). Fill the store once, then the daily update keeps it current:

```
uv run --project marketdata python -m marketdata backfill     # once: history from 2007-09-17, slow, resumable
uv run --project marketdata python -m marketdata update       # daily (the scheduled task runs it)
uv run --project backtest python -m backtest.checks --check   # is the store there
```

A locked run (one that ends before the holdout) reads prices and dividends adjusted as of the day before the holdout start, so a
split or dividend inside the holdout changes nothing in the in-sample run. Runs made before the move to the store used
other adjustments, so their results move once on purpose; HPO studies made before the move get new data fingerprints once, and
resuming them is refused (`doc/marketdata/adr/0006-frozen-in-sample-prices.md`).

### 2.1 The point-in-time universe

`universe.mode` is `"pit"` by default: the store ranks each date's names by liquidity with the band sizes of
`app/config/config.json`'s filter block and `universe.rankWindow`, `rankMinObs`, `scopeTop` and `excludePattern` in
`backtest.json`. No build step is needed. With `scopeTop` the scope is chosen from every month end the store holds, later ones
included: a look-ahead kept from the old builder for parity, and an open question for Deba. `"today"` uses today's live
buckets for the whole history.

### 2.2 Dividends

Cash dividends come from the store's corporate actions. Without any for the run's names a run credits no dividends and its
report carries the label "No dividends in the market data store for these names: no dividends credited".

### 2.3 Scan the data before a long run

```
uv run --project backtest python -m backtest.checks --scan
```

Offline. Writes `backtest/data/data_report.json` and `backtest/data/anomalies.csv`. Read `calendar.noIndexRow` in the JSON:
these are NSE trading days with no `^NSEI` row (the real data lacks 2019-02-13 and 2019-03-29, and may lack Muhurat sessions). A
default run still simulates such a day, using the previous index close, and lists it as a `BENCH_GAP` warning (section 7);
a gap before the run's start (in the warm-up) is carried too, without a warning. More than 5 such days in a row that reach the
run stop it ("no benchmark row for <first> to <last>", see Troubleshooting); such a gap wholly before `--start` does not.
`calendar.notTrading` lists index rows on days the calendar calls closed; a run skips them and lists them on the report.

### 2.4 The benchmark: Nifty 50 TRI

The daily market data update fetches the Nifty 50 total-return index from niftyindices.com. When that fetch fails, download the
history as CSV from niftyindices.com by hand and import it:

```
uv run --project marketdata python -m marketdata import-tri <path to the CSV>
```

The CSV needs a `Date` column and a `Total Returns Index` or `Close` column (header case and spaces are ignored; when both
exist the total-return column is used). The import refuses (nothing stored) a file with an unreadable date, a missing or
non-positive close, two different closes on one date (an exact repeated row is dropped), or no rows.

A run refuses a TRI that is too short, stale or has a hole: the TRI must cover the run's first and last session, at most 5
sessions short at either end, with no more than 5 sessions in a row missing inside it; otherwise the run stops before anything
is opened or recorded. Import a newer CSV when you add data. With no TRI stored, runs compare with the Nifty 50 price index and
say so ("this understates the benchmark"), and `--open-holdout` is refused: the pass rule is "beats the Nifty 50 TRI", so the
one-time opening is never spent against the price index. Import the TRI first.

### 2.5 Optional: the surveillance proxy

Off by default (`surv.proxy: false`; reports say "Surveillance NOT modelled"). `backtest.surv_proxy --snapshot` writes each day's
surveillance lists the market data store holds to `backtest/data/surveillance/`, `--calibrate` scores thresholds against them; fill
`surv.circuit` and `surv.thin` from its output and set `surv.proxy: true`. Reports then say "PROVISIONAL". NSE serves today's lists
only, so the store holds them from the day its daily update began keeping them, and each snapshot names a stock as it was that day.

## 3. Run

```
uv run --project backtest python -m backtest.run
```

This runs the strategy named by `strategy.name` (default `live_rules`) on the point-in-time universe from the first day the
regime is known (or `window.start`) to the day before the holdout start. A progress line is printed per 5% with the simulated
date, elapsed time and an ETA. At the end it prints a summary line and the two files it wrote:

```
backtest/data/runs/run_<label>_<start>_<end>_<config hash>.json
backtest/data/runs/run_<label>_<start>_<end>_<config hash>.html
```

`<label>` is `strategy.label`, else `strategy.name` (section 9).

| Flag | What it does |
|---|---|
| `--check` | Validate everything a run and a compare would use, the data a run needs included; say where the holdout starts. No network, no writes. |
| `--overlay FILE` | Deep-merge a partial `backtest.json` over the config; repeatable, merged in order (a later file wins). |
| `--set KEY=VALUE` | Edit one key of the live risk or analyst config in memory, after the overlays; repeatable. |
| `--strategy NAME` | The strategy to run (default `strategy.name`). When it changes the class away from the config's `strategy.name`, the run's label is NAME, not an overlay's `strategy.label`. |
| `--account FILE` | Review every order against this account.json instead of `backtest.json`'s `account` (`backtest/config/accounts/default.json`); its SHA-256 is in the run's manifest and config hash. |
| `--start D`, `--end D` | First and last simulated day (ISO dates). Default start: `window.start`, else the first known regime. Default end: the day before the holdout start. |
| `--open-holdout` | Run through the end of the data and score the holdout (recorded, see section 6). |
| `--reopen-holdout REASON` | With `--open-holdout`: open it again for a strategy already opened, with a reason. |
| `--losses` | Also write `<run>_trades.csv` (every lot with its reasons and costs) and `<run>_losses.txt` (summary tables and an independent accounting check). Single runs only. |
| `--compare [OVERLAY ...]` | One case per overlay file, in parallel processes; a folder means its `*.json` files, sorted (section 5). |
| `--workers N` | `--compare`: parallel processes (1 to 8; default `compute.workers`; 1 = one after another). |

A bad command line exits 1 with the usage (not argparse's usual 2, which here means busy).

## 4. Overlays and --set

An overlay is a JSON file with only the keys you change. Overlays stack:

```
uv run --project backtest python -m backtest.run --overlay backtest/config/simple.json
uv run --project backtest python -m backtest.run --overlay backtest/config/simple.json --overlay backtest/config/simple_keep30.json
```

Shipped overlays:

| File | What it changes |
|---|---|
| `backtest/config/compat.json` | The old engine's behaviour: `engine.compat: true`, `ledger.paise: false`, `ledger.delistGraceSessions: 0`. |
| `backtest/config/compare/pit_0.json`, `pit_50.json`, `pit_100.json` | Point-in-time universe with a write-off share of 0, 0.5 and 1.0. |
| `backtest/config/compare/today.json` | Today's names (biased upward), write-off 0. |
| `backtest/config/simple.json` | The simple design (monthly 12-1 momentum over volatility, 10 names a bucket, no ATR stops or BEAR cap; the account's limits, heat and drawdown caps included, still apply). |
| `backtest/config/simple_keep30.json`, `simple_no_small.json` | Stacked on `simple.json`: hold while in the top 30; no small caps. |
| `backtest/config/ablate/` | One layer of the default strategy switched off each (`shipped`, `no_drawdown`, `no_stops`, `no_drawdown_no_stops`, `no_heat_cap`, `cash_in_bear`, `half_slippage`, `same_strategy_12_1`; `no_drawdown` and `no_heat_cap` name an account copy in `backtest/config/accounts/`). |

The simple design and its variants are settings of the `live_rules` strategy, but each sets its own `strategy.label`
(`simple`, `simple_keep30`, `simple_no_small`; a stacked file's label wins), so their runs, files and holdout entries carry that
label, not `live_rules` (section 6).

`--set` edits the strategy's settings only (its values file's `risk.<path>=value` or `analyst.<path>=value`); an account limit
(minimum order, name caps, heat cap, drawdown) is changed with an account copy and `--account FILE`. The value is read as JSON (numbers,
`true`/`false`, `null`, lists, objects), otherwise as text. Examples:

```
--set risk.sizing.riskPerPositionPct=0.01
--set analyst.selector.momentumSkipDays=21
```

A backtest key (for example `ledger.delistGraceSessions`) is changed with an overlay file, not `--set`. Costs (charges and
slippage) are the analyst's cost model: change them with `overrides.analyst.costs` in an overlay (see
`backtest/config/ablate/half_slippage.json`).

## 5. Compare

```
uv run --project backtest python -m backtest.run --compare
```

With no overlay names, `--compare` runs the standard set: `pit_0`, `pit_50`, `pit_100` and `today`. Each case is
`backtest.json` + any `--overlay` files + the case + any `--set`. Cases run in parallel processes; the parent writes one report
per case (`run_..._<case>.json` and `.html`) and prints a table: post-tax CAGR, max drawdown, Sharpe, excess over the
benchmark, windows won, write-off exits, rupees written off, owner restarts, fills.

Pass your own cases as overlay files or folders; a folder means its `*.json` files, sorted. For example the ablations:

```
uv run --project backtest python -m backtest.run --compare backtest/config/ablate
uv run --project backtest python -m backtest.run --overlay backtest/config/simple.json --compare backtest/config/ablate
```

An argument with a wildcard (`*` or `?`) is refused (cmd passes it on unexpanded): give the folder or list the files. A path that
does not exist is refused by name. `--overlay` takes files only. Two cases may not share a file name. `--compare` never opens the holdout and does not take `--losses`. If a case makes no
fills, the table says so: the account's minimum orders may stop every order at the backtest's capital; re-run with an account
copy whose `minOrder` is lower (`--account FILE`).


### 5.1 Drawdown rule comparison

`--compare` runs overlays under one account, so the drawdown rules are compared with one run per account file. The five files in
`backtest/config/accounts/compare_drawdown/` are `default.json` with only `drawdown` (and, in `cushion_vol20`, `volatilityCap`) changed; a test keeps them so:

| File | Drawdown rule |
|---|---|
| `none.json` | a cushion that never binds (99% / 100, as `no_drawdown.json`) |
| `steps.json` | steps: 10/15/20/25% drawdown -> 75/50/25/0% invested, a rung back up per week after 2 weeks |
| `cushion.json` | the default cushion: max drawdown 30%, multiplier 3.33 |
| `cushion_m5.json` | the cushion with multiplier 5 |
| `cushion_vol20.json` | the cushion plus the volatility cap: 20% a year over 60 days |

The multiplier sets where the cushion starts to sell: cap = m × (30% − drawdown) ÷ (1 − drawdown), so with 3.33 (3.33 × 30% just
under 1) any dip below a new high cuts the cap under 100% and makes small sells often, while with 5 the cap stays at 100% until
about a 12.5% drawdown.

On Beast, from the repo folder (cmd), one after the other or in five windows:

```
uv run --project backtest python -m backtest.run --account backtest/config/accounts/compare_drawdown/none.json
uv run --project backtest python -m backtest.run --account backtest/config/accounts/compare_drawdown/steps.json
uv run --project backtest python -m backtest.run --account backtest/config/accounts/compare_drawdown/cushion.json
uv run --project backtest python -m backtest.run --account backtest/config/accounts/compare_drawdown/cushion_m5.json
uv run --project backtest python -m backtest.run --account backtest/config/accounts/compare_drawdown/cushion_vol20.json
```

Each prints its summary line (post-tax CAGR, max drawdown, excess over the benchmark, windows won) and writes its own
`run_*.json` and `.html` (the account's SHA-256 is in the config hash, so the five never share a name). The table of the five
newest runs, each named by its account file:

```
uv run --project backtest python -c "import json,glob,os; [print(r['manifest']['account']['path'], r['metrics']['postTax']['cagr'], r['metrics']['postTax']['maxDrawdown'], r['metrics']['postTax']['sharpe'], len(r['restarts']), len(r['fills'])) for r in (json.load(open(f, encoding='utf-8')) for f in sorted(glob.glob('backtest/data/runs/run_*.json'), key=os.path.getmtime)[-5:])]"
```

Columns: account, post-tax CAGR, max drawdown, Sharpe, owner restarts, fills. Each report's HTML says how often the simulated owner
restarted a 0% lock. That restart is `backtest.json`'s `drawdownRestart` (on, after 126 sessions), not a live rule: live, only
your own `restartFrom` lifts a lock. `none` never locks, so it is not affected; `steps` locks at 25% and the cushion at 30%, and
each restart takes the peak afresh, so a later fall is measured from the new peak. With the restart off (an overlay with
`{"drawdownRestart": {"enabled": false}}`) a locked run stays in cash to the end, which shows the cost of never restarting
but makes the locking rules look worse than an owner who acts would be. Compare the five with the same setting, and check the
restart count before reading the CAGR. Pick the numbers on the runs to the holdout start; never open the holdout for this.

## 6. The holdout

The holdout is the last `evaluation.holdoutDays` (730) calendar days of data. Its start is pinned in `backtest/holdout.json`
the first time a run needs it, once every check of the run (for `--compare`, of every case) has passed, and does not move as
data grows. A refused run pins nothing. `run --check` shows the start without pinning it. Only `backtest.json` sets where the
holdout is: an `--overlay` that changes `evaluation.holdoutFile` or `evaluation.holdoutDays` is refused, naming the file and the key.

- **Locked by default.** A run without `--open-holdout` ends the day before the start, and the data, dividends and TRI it gets
  are cut there: nothing on or after the start can be read. An `--end` on or after the start is refused.
- **Open once per strategy.** `--open-holdout` runs through the end of the data, scores the holdout against the taxed Nifty 50
  TRI and records the opening (date, strategy version, config hash, result) under the strategy's label (`strategy.label`,
  else `strategy.name`). It needs the stored TRI (section 2.4): without it the opening is refused before anything is pinned
  or recorded.
- **Reopen with a reason.** A second opening for the same label is refused unless you give
  `--reopen-holdout "<reason>"`. The opening number and the reason appear on the report's first line.
- **Recorded in the repo.** `backtest/holdout.json` is committed: commit it after every opening. `live_rules`, `simple`,
  `simple_keep30` and `simple_no_small` are recorded as already opened (their earlier runs went through 2026), so their next
  opening needs a reason.

```
uv run --project backtest python -m backtest.run --open-holdout
uv run --project backtest python -m backtest.run --open-holdout --reopen-holdout "new strategy version 2 after review"
```

A changed config or strategy version counts as the same strategy unless its label changes. `--strategy NAME` that runs another
class than the config's `strategy.name` runs under the label NAME, not an overlay's label. The simple designs are opened
under `simple`, `simple_keep30` and `simple_no_small`; the ablations and any overlay without a label run under `live_rules`.
An opened run's files end in `_holdout`.

## 7. Reading the report

### The verdict line

The report's first line (the HTML title and heading, and `headline` in the JSON):

- holdout locked: `Verdict: windows: passed (<won> of <n> beat the taxed Nifty 50 TRI; need 60%), holdout: not opened`
- passed: `Verdict: PASS — beat the Nifty 50 TRI on the holdout and in <won> of <n> windows (need 60%)`
- failed: `Verdict: FAIL — holdout: failed, windows: passed (<won> of <n> beat the taxed Nifty 50 TRI; need 60%)`

An opened run adds `· holdout opening <n>, reason: <reason>`. A strategy passes only if, after charges and tax, it beats the
taxed benchmark on the holdout and in at least `evaluation.windowPassShare` of the rolling windows. Each window's benchmark is a
buy-and-hold of the TRI, bought with the strategy's post-tax value at the window's start and taxed when sold at its end.

The two sides are not taxed alike. The benchmark is taxed as if sold at each window or holdout end, but the strategy's post-tax
curve is charged only the tax it has realised by each 31 March: at a window end its unrealised gains carry no tax, and neither
does tax on sales made since the last 31 March. This tilts pass/fail toward the strategy: a little for a strategy that holds for
weeks and sells often, more for one that holds positions for years. Every report says so beside the windows and the holdout,
and as a label. A close pass deserves a second look (architecture section 11).

### The sections

| Section | What it shows |
|---|---|
| Summary against the benchmark | Pre-tax, post-tax and benchmark metrics side by side: CAGR, volatility, Sharpe, Sortino, Calmar, max drawdown and its length, time under water, the TradingView-style extras, trade figures, and the comparison with the benchmark (excess CAGR, beta, alpha, tracking error, information ratio, up and down capture). |
| Equity and drawdown | Pre-tax and post-tax NAV against the benchmark (and the price index when the TRI is the benchmark), and the drawdown. |
| Returns per calendar year | Pre-tax, post-tax and benchmark. |
| Rolling windows | Each 3-year window's CAGR, drawdown, the taxed benchmark's CAGR, the excess and whether it was won. |
| Holdout | "Not opened" with its start, or the holdout's CAGR, benchmark CAGR and excess. |
| Stress windows (pre-tax) | The `stress` spans from the config, compared with the Nifty 50 price index. |
| Trades | Closed round trips (FIFO pieces) with entry and exit reasons, one collapsible block per year. |
| Charges and tax | Charges (buy, sell, share of starting capital), tax, dividends. |
| Warnings and labels | Every warning kind with its count, distinct items and meaning, and every label. |
| Manifest and config | Git commit (ending in `-dirty` when the work tree had uncommitted changes), config and data hashes, strategy and version, engine version, Python and package versions, span, wall time; the full config the run used. |

Metric definitions travel with the numbers (`metrics.definitions` in the JSON). The main Sharpe and Sortino are daily returns
times the square root of 252, with the risk-free rate from the risk config (`evaluator.riskFreeRatePct`). `sharpeTV` and
`sortinoTV` are TradingView-style extras: monthly returns, a 2% annual risk-free rate, not annualised (from TradingView's docs,
not checked against its trades). Profit factor is gross wins / gross losses of the closed round trips (TradingView's
definition, from its docs, not checked against its trades). Turnover is two-sided per year; `chargesShare` is charges over the
starting capital.

### Labels

Labels say which modelling choices produced the numbers, so two reports can be compared: the holdout state, the universe
(point-in-time with its residual bias, or today's names "biased upward"), charges at current Angel One rates, tax simplifications
and whether the tax table is confirmed, the owner's drawdown restart, surveillance, the engine mode (calendar or compat sessions,
paise rounding, delisting grace, write-off share, selection path), the realism models, split-adjusted prices, that windows are
cut from one run, the benchmark (TRI or price index), that the verdict's tax is not like for like (the verdict line above),
"No dividends file" when it applies, index rows on days the calendar calls closed, and trading days the index has no row for
("index gaps").

### Warnings in plain words

| Warning | Meaning |
|---|---|
| `DELIST_GRACE:<name>` | A held name had no price row on a session. The engine keeps holding it, valued at its last close, for up to `ledger.delistGraceSessions` sessions (default 5). If its data comes back it simply carries on; if its data has stopped for good, it is sold at its last close minus the write-off share once the grace runs out. |
| `NO_ROW:<name>` | The strategy's own data check saw the same missing row (`DELIST_GRACE` says what the engine did). |
| `VOLUME_CAP:<name>` | An order was bigger than the volume cap allowed that session; the rest waits for the next session's open. |
| `CIRCUIT_LOCK:<name>` | The session looked locked at a price band, so the order waited. |
| `SHADOW_NO_OPEN:<name>` | No usable open on the fill session; the order is retried until it expires. |
| `SHADOW_SHORTFALL:<name>` | A buy cost more than the cash after charges and was cut to what cash covered. |
| `INDEX_ROW_ON_CLOSED_DAY:<date>` | The index has a row on a day the NSE calendar calls closed (not simulated). |
| `BENCH_GAP:<date>` | The Nifty index has no row for this trading day; the previous close was used (for the price-index benchmark, the regime and the NAV row; a stored TRI keeps its own dates). The day is still simulated. A label lists the dates. Gaps before the run's start are carried too but are not sessions, so they raise no warning. More than 5 in a row that reach the run stop it. |
| `ATR_UNAVAILABLE`, `CAP_NOT_REACHED` | Raised by the live rules or the risk manager: no ATR stop that session; a cap needed a trim below the minimum order size. |
| `REFUSED:<rule>`, `TRIMMED:<rule>`, `RISK_SELL:<reason>` | The risk manager's verdicts, counted per order: an order refused or cut by that check, or one of its own sells (`doc/risk/guide.md` section 10). |

## 8. Adding a strategy

A strategy implements the protocol in `app/strategy/base.py`: a `name`, a `version` and `on_session(view) -> Decision`. The
`view` is read-only and as of the session: `asof`, `rebalance` (the live weekly rebalance day), `store` (the price history,
`read_fresh(key)` and `read_archive(key)`), `cash`, `cal`, `surveillance`, `members()`, `panels()`, `bench_close()`,
`index_closes()`, `book()` (the open positions) and `open_orders()`. The `Decision` holds the orders, the NAV row, warnings and
an optional signal (whose `executionDate` sets when the orders fill; without one they fill at the next session's open).

The strategy owns its own rules: ranking, exits, sizing. The account's limits (drawdown cap, heat, name caps, cash buffer,
minimum orders, liquidity, surveillance) are the risk manager's: every order it sends is reviewed against the run's account file
(`doc/risk/`), and `view.limits()` shows the room left. The engine adds nothing else. The NAV
row must carry `nav` (the run stops otherwise); `positions_value` feeds the exposure figure and `bench_close` the price-index
line.

An illustration (not shipped): buy one name with nearly all cash and hold it.

```python
# app/strategy/hold_one.py
from app.strategy.base import Decision, Order, View


class HoldOne:
    name = "hold_one"
    version = "1"

    def __init__(self, ticker: str, bucket: str):
        self.ticker, self.bucket = ticker, bucket

    def on_session(self, view: View) -> Decision:
        book = view.book()
        held = int(book.loc[book.ticker == self.ticker, "qty"].sum())
        rows = view.store.read_fresh(self.ticker)
        close = float(rows.Close.iloc[-1]) if len(rows) else 0.0
        orders = []
        if not held and not view.open_orders() and close > 0:
            qty = int(view.cash * 0.98 // close)  # room for charges and the gap to the next open
            if qty > 0:
                orders.append(Order(self.ticker, self.bucket, "BUY", qty, "ENTRY"))
        value = held * close
        nav_row = {"date": view.asof, "positions_value": value, "cash": view.cash, "nav": view.cash + value,
                   "bench_close": view.bench_close()}
        return Decision(orders, nav_row, [])
```

Register it in `app/strategy/registry.py`. The factory gets `{"strategy": <the strategy block>, "risk": ..., "analyst": ...}`,
so the strategy's own settings can live in its block:

```python
from app.strategy.hold_one import HoldOne

STRATEGIES = {"live_rules": _live_rules,
              "hold_one": lambda cfg: HoldOne(cfg["strategy"]["ticker"], cfg["strategy"]["bucket"])}
```

and run it with an overlay such as `{"strategy": {"name": "hold_one", "ticker": "<ticker>", "bucket": "LargeCap"}}`.
`app/strategy` must not import anything from `backtest`. Add tests under `tests/app` (they guard the app) or
`tests/backtest/engine` (when they need the engine). Bump `version` when the rules change; the holdout lock counts per label
(`strategy.label`, else `strategy.name`), so a version bump does not reopen it (section 6).

## 9. Config reference

`backtest/config/backtest.json`. A run validates the sections it uses; `run --check` validates all of them. An overlay key that
`backtest.json` does not have, at any depth, is refused as `<file>: <key>: unknown key`; so is an `overrides` key (or a `--set`
path) that the strategy's configs (its default values file with `analyst.json`) do not have, apart from the selector keys with a default (`volAdjustDays`,
`keepRank`, `rankers`). An overlay may add `strategy.label`, new `stress` periods and a `_note` at any depth.

| Block | Key | Default | Meaning |
|---|---|---|---|
| `window` | `start`, `end` | `null` | First and last day; `null`: the first known regime, and the day before the holdout start. |
| `capital` | `inr` | `300000` | Starting cash. |
| `fill` | `carryOverDays` | `null` | Calendar days an unfilled order is retried; `null` uses the live `shadow.carryOverDays` (7). |
| `strategy` | `name` | `"live_rules"` | A name in `app.strategy.registry`. |
| | `label` | `name` | The strategy's label: the holdout key, the manifest's `strategy` (the manifest's `strategyClass` keeps `name`), the strategy named on the report's second line and part of the run file name. Letters, digits, `.`, `_` and `-`. The simple designs set `simple`, `simple_keep30`, `simple_no_small`. `--strategy NAME` that changes the class drops it (the label becomes NAME); to run a class under its own label, set both `name` and `label` in an overlay. |
| | `singlePath` | `true` | `live_rules`: one selection window for both universe modes; compat on today's names forces `false`. |
| `engine` | `compat` | `false` | `true`: simulate the index's own dates (the old engine); `false`: NSE calendar sessions, a day without an index row uses the previous close (`BENCH_GAP`; warm-up gaps are carried too), more than 5 in a row that reach the run stop it. |
| `ledger` | `paise` | `true` | Round cash to paise after every fill; `false`: once a session (compat). |
| | `delistGraceSessions` | `5` | Sessions a held name may go without a row before it is written off; 0 writes off on the first session after the last row (compat). |
| | `writeOffShare` | `0.0` | Share of the last close lost when a held name's series ends (0 to 1). |
| `execution` | `slippage.model` | `"fixed"` | `"fixed"`: the per-bucket bps of the analyst's costs; `"sqrt"`: plus `k * sqrt(order value / ADV value)`. |
| | `slippage.k` | `null` | `{bucket: bps}`, required for every bucket with `"sqrt"`. |
| | `volumeCapPct` | `null` | `null` (off) or `{bucket: percent of the session's volume}`, e.g. `{"SmallCap": 1}`. |
| | `circuitBandPct` | `null` | Circuit locks: `null` (off) or `{bucket: price band in percent}`, e.g. `{"LargeCap": 20, "MidCap": 20, "SmallCap": 10}` (each in (0, 100]). A session whose bar is flat (Open = High = Low = Close) and moved at least the band (less one 0.05 tick) from the previous close is locked: a buy does not fill at an upper lock nor a sell at a lower one, and the order waits like a volume-cap spill (`CIRCUIT_LOCK`). No per-name band history is stored, so every name uses its bucket's band; a bucket left out has no locks. The report's realism label names the bands. |
| `evaluation` | `windowPassShare` | `0.6` | Share of rolling windows the strategy must win. |
| | `windowYears`, `stepYears` | `3`, `1` | Rolling window length and step. |
| | `holdoutDays` | `730` | Holdout length in calendar days when its start is first pinned. |
| | `holdoutFile` | `"backtest/holdout.json"` | Where the holdout start and openings are kept. |
| `tax` | `schedule` | 3 dated rows (2008-04-01, 2018-04-01, 2024-07-23) | STCG, LTCG, LTCG exemption and cess by sale date. |
| | `confirmed` | `true` | Reports call the schedule a draft while false. |
| `account` | path | `backtest/config/accounts/default.json` | The account.json every order is reviewed against (`--account FILE` wins); its SHA-256 is in the config hash. Its values paths are not read. |
| `drawdownRestart` | `enabled`, `afterSessions` | `true`, `126` | The simulated owner restarts a drawdown cap locked at 0% after that many sessions (the account's `restartFrom` set to that day; not the live rule; labelled). See 5.1. |
| `stress` | named spans | 2008 crisis, 2013 taper and 2015-16, 2020 COVID, 2022 hikes and 2024 election | Spans reported in the stress table. |
| `surv` | `proxy`, `circuit`, `thin` | `false`, thresholds `null` | The surveillance proxy (section 2.5). |
| `overrides` | `risk`, `analyst` | `{}` | In-memory edits of the strategy's settings (its default values file, e.g. `app/strategy/live_rules/values.json`) and of `analyst.json`'s costs (nothing is written). Costs: `overrides.analyst.costs`. |
| `universe` | `mode` | `"pit"` | `"pit"` (point-in-time) or `"today"` (today's names). |
| | `rankWindow`, `rankMinObs`, `scopeTop` | `120`, `60`, `250` | Point-in-time ranking: sessions of traded value, minimum observed, names in scope (section 2.1). |
| | `excludePattern` | `-RE\d*$` | A regular expression: names that match are left out of the universe. |
| `compute` | `workers` | `8` | Processes for `--compare` (1 to 8; the pool never has more processes than cases). |
| `prep` | `bigMovePct`, `dividendStepMin`, `dividendTolerance` | see the file | Anomaly-scan thresholds (`backtest.checks --scan`). |
| `paths` | `data`, `appConfig`, `appData` | `backtest/data`, `app/config`, `app/data` | Where outputs go and inputs come from. Market data comes from the store in `MARKETDATA_HOME`. |

## 10. Troubleshooting

| Message or symptom | What to do |
|---|---|
| `no benchmark row for <first> to <last>: <n> consecutive trading days, more than BENCHMARK_MAX_GAP (5)` | The stored `^NSEI` index misses more than 5 NSE trading days in a row (shorter gaps are carried with `BENCH_GAP`). `backtest.checks --scan` lists every missing day (`calendar.noIndexRow`). Fill the index through the market data module (`python -m marketdata status` shows what is missing), start after the gap (`--start`), or, for that run only, use the old engine's dates (an overlay with `{"engine": {"compat": true}}`; the report labels it). |
| `the end <date> is on or after the holdout start <date>: the holdout is locked` | Pick an earlier `--end`, or open the holdout (section 6). |
| `the holdout has already been opened <n> time(s) for strategy '<label>'` | Add `--reopen-holdout "<reason>"`, or run under a new `strategy.label`. |
| `--open-holdout needs the Nifty 50 TRI: none is stored ...` | Store the TRI first (`python -m marketdata import-tri FILE`, section 2.4), then open the holdout. |
| `the stored Nifty 50 TRI (...) does not cover the run's span` | Import a TRI CSV that covers the data (`python -m marketdata import-tri FILE`), or choose `--start`/`--end` inside it. |
| `no market data store at ...` or `no stored prices or no NIFTY 50 index in the market data store` (exit 3) | Fill the store: `python -m marketdata backfill` (section 2). |
| `the store at ... is at schema ...` | A pull brought a store migration: run `python -m marketdata update` once. |
| `<file>: <key>: unknown key` (or `--set: <key>: unknown key`) | A misspelt or removed key: fix it, or drop it (section 9). Charges and slippage are the analyst's costs (`overrides.analyst.costs`); circuit locks are `execution.circuitBandPct` (ADR 9). |
| `execution.slippage: model sqrt needs k ...` | Give `k` in bps for every bucket. |
| `unknown strategy '<name>'; known: ...` | Register the strategy (section 8) or fix `strategy.name`. |
| `--set expects risk.<path>=value or analyst.<path>=value` | `--set` edits the strategy's settings only; change backtest keys in an overlay and account limits in an account copy (`--account`). |
| `regime.minRows: the index has <n> rows up to the first session ...` | Start later; the message names the first possible day. |
| `--compare: two overlays share a file name` | Rename one overlay. |
| A case or run with 0 fills (`--compare` prints a WARNING naming the case) | The orders fall under the account's minimum order size for the capital; see the next row, and lower the minimums for that run with an account copy (`--account`, section 5). |
| A run stops trading and sits in cash for years (flat NAV, no fills) | Not an engine fault. Under the drawdown cap a run that falls to the account's maximum drawdown is locked flat until the owner restarts it; with `drawdownRestart` off nothing restarts it. Check the report's owner restarts and the `RISK_SELL:RISK_DRAWDOWN` count. Under the old ladder (Beast run of 13 Dec 2026, from April 2013) a drop of 15% or more also left orders under the ₹25,000 minimum, so nothing was bought and the ladder never stepped back; the cushion rule and the NAV-share minimum fix that (risk ADR 0008). To see a smaller minimum, use an account copy with a lower `minOrder` (`--account`). |
| `strategy <name> records no NAV` | The strategy's `nav_row` lacks `nav`. |
| `risk buckets ... differ from the universe buckets` | The risk config's buckets and the analyst composition (with overrides) must name the same buckets. |
| A run refused for a hole in the TRI | The stored TRI misses more than 5 sessions in a row inside the run's span; import a CSV with the full history (`python -m marketdata import-tri FILE`). |
