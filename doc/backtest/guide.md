# Backtest engine: user guide

How to prepare data, run a strategy, compare cases, open the holdout and read the report. The design is in
[architecture.md](architecture.md) and the decisions in [adr/](adr/).

Every command runs from the repo root with the backtest's own uv project:

```
uv run --project backtest python -m backtest.<module> <flags>
```

Exit codes: 0 ok, 1 failed or refused (the message says why; a bad command line too), 3 an input is missing (run the upstream
stage it names).

## 1. Install

```
uv sync
uv sync --project backtest
uv run --project backtest python -m backtest.run --check
```

`backtest/pyproject.toml` depends on the root project (editable) plus numpy, pandas and pyarrow. `run --check` validates
`backtest/config/backtest.json`, the compat and compare overlays and the app configs, says where the holdout starts and whether
a Nifty 50 TRI is imported. It needs no network and writes nothing.

Tests (offline, synthetic data):

```
uv run --project backtest pytest -c backtest/pyproject.toml
```

## 2. Prepare data on Beast

The full price history lives on Beast. The backtest reads the Ticker Data System's store under `app/data/market` (prices and
the `^NSEI` index) and writes everything it derives to `backtest/data/` (git-ignored).

### 2.1 The point-in-time universe (once, then when you want newer data)

Needs a machine that can reach NSE.

```
uv run --project backtest python -m backtest.bhav --probe           # one file of each bhavcopy format; must pass first
uv run --project backtest python -m backtest.bhav --download        # slow, resumable
uv run --project backtest python -m backtest.bhav --build
uv run --project backtest python -m backtest.universe --links
uv run --project backtest python -m backtest.universe --validate-adjust
uv run --project backtest python -m backtest.universe --build-pit   # -> backtest/data/pit/
```

`universe.mode` is `"pit"` by default and needs `universe.adjustValidated: true` (shipped true; set it false and re-run
`--validate-adjust` if the split detector changes). `backtest.universe --tune-adjust` scores the split detector against
Yahoo's split list; `backtest.bhav --crosscheck` compares Yahoo with NSE.

### 2.2 Dividends

```
uv run --project backtest python -m backtest.prep --dividends       # Yahoo dividends and splits (network) -> backtest/data/dividends.csv
```

Without this file a run credits no dividends and its report carries the label "No dividends file".

### 2.3 Scan the data before a long run

```
uv run --project backtest python -m backtest.prep --scan
```

Offline. Writes `backtest/data/data_report.json` and `backtest/data/anomalies.csv`. Read `calendar.noIndexRow` in the JSON:
these are NSE trading days with no `^NSEI` row (the real data lacks 2019-02-13 and 2019-03-29, and may lack Muhurat sessions). A
default run still simulates such a day, using the previous index close, and lists it as a `BENCH_GAP` warning (section 7);
a gap before the run's start (in the warm-up) is carried too, without a warning. More than 5 such days in a row that reach the
run stop it ("no benchmark row for <first> to <last>", see Troubleshooting); such a gap wholly before `--start` does not.
`calendar.notTrading` lists index rows on days the calendar calls closed; a run skips them and lists them on the report.

### 2.4 The benchmark: Nifty 50 TRI

Download the Nifty 50 total-return index history as CSV from niftyindices.com (by hand), then import it:

```
uv run --project backtest python -m backtest.prep --benchmark <path to the CSV>
```

The CSV needs a `Date` column and a `Total Returns Index` or `Close` column (header case and spaces are ignored; when both
exist the total-return column is used). The import writes `backtest/data/benchmark/nifty50_tri.parquet`. It refuses (nothing
written) a file with an unreadable date, a missing or non-positive close, two closes on one date, or a gap of more than 5
trading sessions between two rows.

A run also refuses a TRI that is too short or stale: the TRI must cover the run's first and last session, at most 5 sessions
short at either end; otherwise the run stops before anything is opened or recorded. Re-import a newer CSV when you add data.
With no TRI imported, runs compare with the Nifty 50 price index and say so ("this understates the benchmark"), and
`--open-holdout` is refused: the pass rule is "beats the Nifty 50 TRI", so the one-time opening is never spent against the
price index. Import the TRI first.

### 2.5 Optional: the surveillance proxy

Off by default (`surv.proxy: false`; reports say "Surveillance NOT modelled"). `backtest.surv_proxy --snapshot` keeps the app's
surveillance lists, `--calibrate` scores thresholds against them; fill `surv.circuit` and `surv.thin` from its output and set
`surv.proxy: true`. Reports then say "PROVISIONAL".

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
| `--check` | Validate everything a run and a compare would use; say where the holdout starts. No network, no writes. |
| `--overlay FILE` | Deep-merge a partial `backtest.json` over the config; repeatable, merged in order (a later file wins). |
| `--set KEY=VALUE` | Edit one key of the live risk or analyst config in memory, after the overlays; repeatable. |
| `--strategy NAME` | The strategy to run (default `strategy.name`). When it changes the class away from the config's `strategy.name`, the run's label is NAME, not an overlay's `strategy.label`. |
| `--start D`, `--end D` | First and last simulated day (ISO dates). Default start: `window.start`, else the first known regime. Default end: the day before the holdout start. |
| `--open-holdout` | Run through the end of the data and score the holdout (recorded, see section 6). |
| `--reopen-holdout REASON` | With `--open-holdout`: open it again for a strategy already opened, with a reason. |
| `--losses` | Also write `<run>_trades.csv` (every lot with its reasons and costs) and `<run>_losses.txt` (summary tables and an independent accounting check). Single runs only. |
| `--compare [OVERLAY ...]` | One case per overlay, in parallel processes (section 5). |
| `--fixes` | The per-fix table: how much each result-changing fix moves the result (section 11). Never opens the holdout. |
| `--workers N` | `--compare`, `--fixes`: parallel processes (default `compute.workers`; 1 = one after another). |

A bad command line exits 1 with the usage (not argparse's usual 2, which here means busy). Flags of the old CLI are refused
with what replaced them:

| Old command | New command |
|---|---|
| `run --single` | `run` (one run is the only mode now). |
| `run --universe today` | `run --overlay backtest/config/compare/today.json` (the point-in-time universe is the default). |
| `run --no-auto-restart` | `run --overlay FILE`, where FILE holds `{"ladder": {"autoRestart": {"enabled": false}}}` (`--set` edits only the live risk and analyst configs). |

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
| `backtest/config/simple.json` | The simple design (monthly 12-1 momentum over volatility, 10 names a bucket, no ATR stops, heat cap, ladder or BEAR cap). |
| `backtest/config/simple_keep30.json`, `simple_no_small.json` | Stacked on `simple.json`: hold while in the top 30; no small caps. |
| `backtest/config/ablate/*.json` | One layer of the default strategy switched off each (`shipped`, `no_ladder`, `no_stops`, `no_ladder_no_stops`, `no_heat_cap`, `cash_in_bear`, `half_slippage`, `same_strategy_12_1`). |

The simple design and its variants are settings of the `live_rules` strategy, but each sets its own `strategy.label`
(`simple`, `simple_keep30`, `simple_no_small`; a stacked file's label wins), so their runs, files and holdout entries carry that
label, not `live_rules` (section 6).

`--set` edits the live configs only: `risk.<path>=value` or `analyst.<path>=value`. The value is read as JSON (numbers,
`true`/`false`, `null`, lists, objects), otherwise as text. Examples:

```
--set risk.sizing.minNewOrderInr=3000 --set risk.sizing.minAdjustmentInr=1500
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

Pass your own cases as overlay files, for example the ablations:

```
uv run --project backtest python -m backtest.run --compare backtest/config/ablate/*.json
uv run --project backtest python -m backtest.run --overlay backtest/config/simple.json --compare backtest/config/ablate/*.json
```

Two cases may not share a file name. `--compare` never opens the holdout and does not take `--losses`. If a case makes no
fills, the table says so: the live sizing minimums may stop every order at the backtest's capital; re-run with lower
minimums (`--set risk.sizing.minNewOrderInr=3000 --set risk.sizing.minAdjustmentInr=1500`).

## 6. The holdout

The holdout is the last `evaluation.holdoutDays` (730) calendar days of data. Its start is pinned in `backtest/holdout.json`
the first time a run needs it and does not move as data grows. `run --check` shows the start without pinning it.

- **Locked by default.** A run without `--open-holdout` ends the day before the start, and the data, dividends and TRI it gets
  are cut there: nothing on or after the start can be read. An `--end` on or after the start is refused.
- **Open once per strategy.** `--open-holdout` runs through the end of the data, scores the holdout against the taxed Nifty 50
  TRI and records the opening (date, strategy version, config hash, result) under the strategy's label (`strategy.label`,
  else `strategy.name`). It needs the imported TRI (section 2.4): without it the opening is refused before anything is pinned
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
and whether the tax table is confirmed, the owner's ladder restart, surveillance, the engine mode (calendar or compat sessions,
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
| `BENCH_GAP:<date>` | The Nifty index has no row for this trading day; the previous close was used (for the price-index benchmark, the regime and the NAV row; an imported TRI keeps its own dates). The day is still simulated. A label lists the dates. Gaps before the run's start are carried too but are not sessions, so they raise no warning. More than 5 in a row that reach the run stop it. |
| `ATR_UNAVAILABLE`, `LIQUIDITY`, `CAP_NOT_REACHED` | Raised by the live rules: no ATR stop that session; a sell above the liquidity limit; a cap needed a trim below the minimum order size. |

## 8. Adding a strategy

A strategy implements the protocol in `app/strategy/base.py`: a `name`, a `version` and `on_session(view) -> Decision`. The
`view` is read-only and as of the session: `asof`, `rebalance` (the live weekly rebalance day), `store` (the price history,
`read_fresh(key)` and `read_archive(key)`), `cash`, `cal`, `surveillance`, `members()`, `panels()`, `bench_close()`,
`index_closes()`, `book()` (the open positions) and `open_orders()`. The `Decision` holds the orders, the NAV row, warnings and
an optional signal (whose `executionDate` sets when the orders fill; without one they fill at the next session's open).

The strategy owns all of its rules: ranking, exits, sizing, ladder, risk cap, surveillance blocks. The engine adds none. The NAV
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

`backtest/config/backtest.json`. A run validates the sections it uses; `run --check` validates all of them. Keys that were
removed are refused with a hint (`broker`, `fill.mode`, `fill.realism`, `capital.composition`).

| Block | Key | Default | Meaning |
|---|---|---|---|
| `window` | `start`, `end` | `null` | First and last day; `null`: the first known regime, and the day before the holdout start. |
| `capital` | `inr` | `300000` | Starting cash. |
| `fill` | `carryOverDays` | `null` | Calendar days an unfilled order is retried; `null` uses the live `shadow.carryOverDays` (7). |
| `strategy` | `name` | `"live_rules"` | A name in `app.strategy.registry`. Other keys in the block are passed to the strategy's factory. |
| | `label` | `name` | The strategy's label: the holdout key, the manifest's `strategy` (the manifest's `strategyClass` keeps `name`), the strategy named on the report's second line and part of the run file name. Letters, digits, `.`, `_` and `-`. The simple designs set `simple`, `simple_keep30`, `simple_no_small`. `--strategy NAME` that changes the class drops it (the label becomes NAME); to run a class under its own label, set both `name` and `label` in an overlay. |
| | `singlePath` | `true` | `live_rules`: one selection window for both universe modes; compat on today's names forces `false`. |
| `engine` | `compat` | `false` | `true`: simulate the index's own dates (the old engine); `false`: NSE calendar sessions, a day without an index row uses the previous close (`BENCH_GAP`; warm-up gaps are carried too), more than 5 in a row that reach the run stop it. |
| `ledger` | `paise` | `true` | Round cash to paise after every fill; `false`: once a session (compat). |
| | `delistGraceSessions` | `5` | Sessions a held name may go without a row before it is written off; 0 writes off on the first session after the last row (compat). |
| | `writeOffShare` | `0.0` | Share of the last close lost when a held name's series ends (0 to 1). |
| `execution` | `slippage.model` | `"fixed"` | `"fixed"`: the per-bucket bps of the analyst's costs; `"sqrt"`: plus `k * sqrt(order value / ADV value)`. |
| | `slippage.k` | `null` | `{bucket: bps}`, required for every bucket with `"sqrt"`. |
| | `volumeCapPct` | `null` | `null` (off) or `{bucket: percent of the session's volume}`, e.g. `{"SmallCap": 1}`. |
| | `circuitBandPct` | `null` | Circuit locks: `null` (off) or `{bucket: price band in percent}`, e.g. `{"LargeCap": 20, "MidCap": 20, "SmallCap": 10}` (each in (0, 100]). A session whose bar is flat (Open = High = Low = Close) and moved at least the band (less one 0.05 tick) from the previous close is locked: a buy does not fill at an upper lock nor a sell at a lower one, and the order waits like a volume-cap spill (`CIRCUIT_LOCK`). No per-name band history is stored, so every name uses its bucket's band; a bucket left out has no locks. The report's realism label names the bands. The old `circuitLocks` switch is gone: `true` is refused with a hint to this key, `false` is ignored. |
| `evaluation` | `windowPassShare` | `0.6` | Share of rolling windows the strategy must win. |
| | `windowYears`, `stepYears` | `3`, `1` | Rolling window length and step. |
| | `holdoutDays` | `730` | Holdout length in calendar days when its start is first pinned. |
| | `holdoutFile` | `"backtest/holdout.json"` | Where the holdout start and openings are kept. |
| `tax` | `schedule` | 3 dated rows (2008-04-01, 2018-04-01, 2024-07-23) | STCG, LTCG, LTCG exemption and cess by sale date. |
| | `confirmed` | `true` | Reports call the schedule a draft while false. |
| `ladder` | `autoRestart.enabled`, `afterSessions` | `true`, `126` | The simulated owner restarts a flat-locked ladder after that many sessions and a BULL/TREND recovery (not the live rule; labelled). |
| `stress` | named spans | 2008 crisis, 2013 taper and 2015-16, 2020 COVID, 2022 hikes and 2024 election | Spans reported in the stress table. |
| `surv` | `proxy`, `circuit`, `thin` | `false`, thresholds `null` | The surveillance proxy (section 2.5). |
| `overrides` | `risk`, `analyst` | `{}` | In-memory edits of `app/config/risk.json` and `analyst.json` (`app/config` is never written). Costs: `overrides.analyst.costs`. |
| `universe` | `mode` | `"pit"` | `"pit"` (point-in-time) or `"today"` (today's names). |
| | `adjustValidated` | `true` | `pit` is refused while false. |
| | `rankWindow`, `rankMinObs`, `scopeTop` | `120`, `60`, `250` | Point-in-time ranking: sessions of traded value, minimum observed, names in scope. |
| | `symbolMap`, `excludePattern`, `symbolChange`, `adjust` | see the file | Symbol links, excluded series, NSE symbol-change layout, split detector. |
| | `vanishHaircuts` | removed | The old engine's compare levels; an old overlay that still sets it is ignored. The write-off share is `ledger.writeOffShare`. |
| `compute` | `workers` | `8` | Processes for `--compare` and `--fixes` (1 to 8; the pool never has more processes than cases). |
| `prep` | `dividendsFrom`, `bigMovePct`, `dividendStepMin`, `dividendTolerance` | see the file | Dividend fetch start and anomaly-scan thresholds. |
| `bhav` | | see the file | NSE bhavcopy URLs, columns, series kept, client and cross-check settings. |
| `paths` | `data`, `appConfig`, `appData` | `backtest/data`, `app/config`, `app/data` | Where outputs go and inputs come from. |

## 10. Troubleshooting

| Message or symptom | What to do |
|---|---|
| `no benchmark row for <first> to <last>: <n> consecutive trading days, more than BENCHMARK_MAX_GAP (5)` | The stored `^NSEI` index misses more than 5 NSE trading days in a row (shorter gaps are carried with `BENCH_GAP`). `prep --scan` lists every missing day (`calendar.noIndexRow`). Fill the index data through the Ticker Data System, start after the gap (`--start`), or, for that run only, use the old engine's dates (an overlay with `{"engine": {"compat": true}}`; the report labels it). |
| `the end <date> is on or after the holdout start <date>: the holdout is locked` | Pick an earlier `--end`, or open the holdout (section 6). |
| `the holdout has already been opened <n> time(s) for strategy '<label>'` | Add `--reopen-holdout "<reason>"`, or run under a new `strategy.label`. |
| `--open-holdout needs the Nifty 50 TRI: none is imported ...` | Import the TRI first (`prep --benchmark FILE`, section 2.4), then open the holdout. |
| `the imported Nifty 50 TRI (...) does not cover the run's span` | Re-import a TRI CSV that covers the data (`prep --benchmark`), or choose `--start`/`--end` inside it. |
| `no point-in-time universe: run ... --build-pit first` (exit 3) | Build the universe (section 2.1), or run today's names with `--overlay backtest/config/compare/today.json`. |
| `universe.mode is 'pit' but universe.adjustValidated is false` | Run `backtest.universe --validate-adjust`, then set it true. |
| `broker was removed: ...` | Charges and slippage come from the analyst's costs: edit them through `overrides.analyst.costs` in an overlay. The other removed keys (`fill.mode`, `fill.realism`, `capital.composition`) print their replacement the same way. |
| `execution.circuitLocks: true was replaced by execution.circuitBandPct ...` | Set `execution.circuitBandPct` to a band per bucket (section 9) and drop `circuitLocks` (ADR 9). |
| `execution.slippage: model sqrt needs k ...` | Give `k` in bps for every bucket. |
| `unknown strategy '<name>'; known: ...` | Register the strategy (section 8) or fix `strategy.name`. |
| `--set expects risk.<path>=value or analyst.<path>=value` | `--set` edits the live configs only; change backtest keys in an overlay. |
| `regime.minRows: the index has <n> rows up to the first session ...` | Start later; the message names the first possible day. |
| `--compare: two overlays share a file name` | Rename one overlay. |
| A case or run with 0 fills (`--compare` prints a WARNING naming the case) | The orders fall under the live minimum order size for the capital; see the next row, and lower the minimums for that run with `--set` (section 5). |
| A run stops trading and sits in cash for years (flat NAV, no fills) | Not an engine fault: the live rules can get stuck. After a drop of 15% or more the ladder caps investment at 50%; with about ₹3 lakh that budget split across the picks gives orders under `sizing.minNewOrderInr` (₹25,000), so every buy is `BELOW_MIN_NOTIONAL`. Once the book is all cash the NAV cannot rise, the drawdown stays above 15% and the ladder never steps back. The Beast run of 13 Dec 2026 hit this on the calendar clock from April 2013; compat avoided it only because it held stocks when it crossed 15%. To see how a run behaves without it, lower the minimum for that run (`--set risk.sizing.minNewOrderInr=...`); the live value is unchanged. |
| `strategy <name> records no NAV` | The strategy's `nav_row` lacks `nav`. |
| `risk buckets ... differ from the universe buckets` | The risk config's buckets and the analyst composition (with overrides) must name the same buckets. |
| A TRI import refused for a gap | The CSV misses more than 5 trading sessions somewhere; download the full history again. |

## 11. Parity check and the per-fix table

The parity check is done. Before the old core (`backtest/replay.py`, `backtest/legacy_run.py` and their modules) was deleted,
both engines ran once on Beast on the same config and span, ending 2024-12-10: the new engine with `compat.json` and
`compare/today.json` against the old engine on today's names, and `compat.json` and `compare/pit_0.json` against the old
engine on the point-in-time universe. Pass meant final NAV within 0.1% and the same trade
count. The result and the timing are at the end of this section. From now on the golden test keeps the compat profile equal to
the old engine: `tests/backtest/engine/golden.json` holds the old engine's output on the synthetic world, written before it was
deleted. The scripts that wrote it and `old_core.json` are kept beside them (`make_fixtures.py`, `make_fixtures_ledger.py`); they
run only at commit 80f3d02, and their headers say how.

The per-fix table (design §16.1): how much each result-changing fix moves the verdict case. `<D>` is a date before the holdout
start (`run --check` prints "runs without --open-holdout end on <D>").

```
uv run --project backtest python -m backtest.run --fixes --end <D>
```

Six cases, all on the point-in-time universe with 0% write-off, from one start (`--start`, else `window.start`, else the
first known regime) to `<D>` (default: the day before the holdout start; the holdout is never opened, and `--open-holdout`
is refused). They run in parallel processes (`--workers N`, default `compute.workers`); `--overlay`, `--set` and
`--strategy` apply to every case, and each case's own switches are applied last:

| Case | Sets |
|---|---|
| `compat` | `compat.json`: `engine.compat` true, `ledger.paise` false, `ledger.delistGraceSessions` 0 |
| `paise` | compat with `ledger.paise` true (cash rounded to paise per fill) |
| `delist_grace` | compat with `ledger.delistGraceSessions` 5 |
| `single_path` | compat with `strategy.singlePath` true. On the point-in-time universe the old engine already took the single path, so this case's config equals compat's and its row must not differ (the table says so). |
| `calendar_clock` | compat with `engine.compat` false (NSE calendar sessions, index gaps carried) |
| `default` | `backtest.json` with your `--overlay`, `--set` and `--strategy`, on the point-in-time universe with 0% write-off: every fix on |

(Each fix takes the value of the default config.) Each case is a normal run and writes its own files
(`run_<label>_..._fixes_<case>.json` and `.html`). The table (final NAV, post-tax CAGR, post-tax max drawdown, round trips,
fills, and the change in final NAV against `compat` in rupees and percent) is printed and written as
`backtest/data/runs/fixes_<start>_<end>_<config hash of the default case>.json`.

Also, once:

- Open one real run's `.html` in a browser in light mode and in dark mode and check that the text, tables and charts read
  well in both.
- Time the full default run (`time uv run --project backtest python -m backtest.run`; the report's `manifest.wallSeconds` is
  the simulation time). The target is under 15 minutes.

Timing on Beast (13 Dec 2026, 2008-07-25 to 2024-12-10): about 2 min 50 s for one run, 3 min 40 s for the six `--fixes`
cases in parallel.
Result of the check on that day: both pairs matched (final NAV ratio 1.0; fills 552 and 450 on both engines; nothing written off).
