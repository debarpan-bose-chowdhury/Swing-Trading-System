# Market data module: design

Status: approved by Deba on 14 Dec 2026 (after one revision: at-least-once scheduling, missed runs, derivatives). Base branch: `refactor-layers` (7a76dc1). Work branch: `claude/market-data-module`.

## 1. Intent and why

Deba asked (14 Dec, own words via the channel): go through the metadata and data code and its design; compare it with other
apps that use similar data and how they fetch, store and use it; consider Angel One's SmartAPI, which Deba uses for personal
investing, against the current NSE-website and Yahoo implementation; compare open-source solutions by reading their code;
then plan, choose tools, build, test real scenarios, review and optimise. It must follow WAF and SOLID, ask instead of
assume, remove the old implementation, docs, tests and temporary files, and be a standalone module like `hpo/` and the
backtest engine, usable anywhere market data is needed.

Today the data comes from three places with three designs: `app/metadata` (NSE: listing dates, market caps, cap buckets),
`app/market` (Yahoo prices into CSV + Parquet files, a calendar, a registry), and `backtest/` (its own NSE bhavcopy cache,
point-in-time universe, split detector, Yahoo dividends, a hand-imported Nifty 50 TRI). About 30 files read these stores
directly. Every source is fixed in code, so a Yahoo block stops the whole pipeline.

Success: one package, `marketdata/`, owns every piece of market data the system uses. One daily command keeps it current.
Every consumer (live analyst, risk, strategies, backtest engine, HPO) reads through one small read API, live and point in
time alike. Each data set has a main source and backups chosen in config, and the choice is made from measurements.

## 2. Decisions Deba made (as stated)

| Topic | Decision |
|---|---|
| Scope | "Everything": metadata, prices, calendar, history for backtests, point-in-time universe, dividends and splits, benchmark, surveillance lists |
| Sources | NSE files, SmartAPI and Yahoo. Measure speed, rate limits and data quality of each, "then choose the main source and backup accordingly instead of assumption" |
| Timing of that test | "Remind me of this at the end of the build before that start with the remaining steps" |
| Adjusted prices | "Compute them in the module" (raw prices + splits and dividends table) |
| Base branch | `refactor-layers` |
| Storage | "Use DuckDB" (adds the `duckdb` package) |
| History | "From Sep 2007" |
| Stocks | "All NSE stocks" (plus indices) |
| NSE MCP | "Leave it out" |
| Daily run | "One daily command" |
| Scheduling (design review) | "The task scheduler should be atleast once and what are the solution if a run is missed due to device being offline." |
| Derivatives (design review) | "Make sure this implementation can be extended for derivatives in future." |

## 3. What exists, and what the review found

### 3.1 This repo

- `app/metadata/data_source.py`: `NseClient` (urllib, cookies, retries); EQUITY_L.csv for listing dates; the daily reports
  JSON to find the "Bhavcopy (PR)" zip; market caps from its mcap file; writes `app/data/raw/<date>.csv`.
- `app/metadata/filter.py`: listed 365+ days, then cap buckets (LargeCap ≥ ₹2 lakh crore top 50, MidCap ≥ ₹50,000 crore top
  50, SmallCap ≥ ₹10,000 crore top 50) into `app/data/storage/<Bucket>_<date>.csv`.
- `app/market/`: Yahoo batches of 50 with a 15 s gap and an hourly budget; a block detector; fresh CSV plus aged Parquet per
  ticker; rebuild of a whole series when Yahoo restates it; a registry that marks a stock dead after 5 days with no data; a
  validator; a calendar synced from NSE's holiday API.
- `backtest/bhav.py`, `pituniverse.py`, `universe.py`, `prep.py`: bhavcopy from 17 Sep 2007 in both file formats, a
  liquidity-ranked point-in-time universe (dead names included), symbol links through ISIN changes, a split detector, Yahoo
  dividends, the TRI CSV import.
- Findings: stored `Close` is Yahoo's split-adjusted close, not the traded price, so it can't be reused as raw history; four
  scheduled stages rely on timing gaps instead of locks; one source per data set, no failover; the same NSE client and parsers
  exist twice (app and backtest); consumers read files by path, so the store layout leaks into 30 files.

### 3.2 SmartAPI (read from smartapi-python 1.5.5 and Angel One's forum)

Login with client code, MPIN and TOTP gives a session token. `getCandleData` returns daily candles per stock (about 2,000 days
per call documented; users report a 500-row cap). Documented limit 3 calls a second, with many false "access rate" rejections
reported in 2026. Prices are raw, not adjusted. It has no market caps, listing dates, holidays, dividends or surveillance data.
The official SDK calls a public IP service when imported and logs request headers, so the repo already uses a thin `requests`
client (`app/analyst/broker.py`); the module does the same.

### 3.3 Open-source designs (read from their published source)

- Qlib: separate Calendar, Instrument and Feature providers; instruments carry start and end dates; prices stored with an
  adjustment factor; collect → normalise → dump pipeline.
- Zipline: raw bars stored once; splits, dividends and mergers in their own table and applied when read; assets with start
  and end dates.
- OpenBB: each provider is a Fetcher (transform query → extract → transform data) behind standard models, with a provider
  registry and declared credentials.
- jugaad-data, nselib: NSE archive files with a browser user agent, both bhavcopy formats, a file cache that skips days
  already present.

Taken from them: provider interface per data set (OpenBB), raw bars + actions table + adjust on read (Zipline), instruments
with listing and delisting dates and separate calendar/instrument/price providers (Qlib), resumable day-file cache (jugaad).

## 4. Goals

1. One package, `marketdata/`, with no imports from `app/`, `backtest/` or `hpo/`.
2. One read API for live and point-in-time use, with no look-ahead: a read as of day *t* sees nothing published after *t*.
3. Every data set has an ordered list of sources in config; a failure or a rate limit moves to the next source and is logged.
4. Raw prices stored once; adjusted prices computed from a splits and dividends table, the same way for every source.
5. Quality checks before anything is stored; a bad batch never half-lands.
6. One daily command that runs at least once a day and is safe to run any number of times; a missed or failed run is
   caught up by the next one; one backfill command that resumes where it stopped.
7. Fast: full history for all stocks into memory in under a second on Beast; the daily update in minutes, not hours.
8. Every source, every limit, every path in config; secrets only from environment variables, never logged.
9. Derivatives (futures and options) can be added later as new sources and new instrument kinds, without changing the
   storage keys, the ports already built, or any consumer.

## 5. Non-goals

- No orders, ever. SmartAPI use is read-only market data.
- No intraday data and no BSE stocks (the Sensex index is the one BSE series, as today). Derivatives are not fetched in
  this build, but the model is built for them (section 6.11).
- No strategy logic: the module says what the data is, not what to buy.
- No choice of main source in this build: the order is set after Deba's source test (section 12).

## 6. Architecture

### 6.1 Package layout

```
marketdata/
  core/          pure logic: models, ports, adjustment, validation, calendar, universe ranking (stdlib + pandas only)
  providers/     one module per source: nse_files.py, smartapi.py, yahoo.py, nse_site.py (listings, caps, holidays,
                 surveillance), niftyindices.py (TRI); each implements the ports it can serve
  storage/       duckdb_store.py (the only code that knows DuckDB), schema.sql, migrations
  services/      update.py (the daily run), backfill.py, routing.py (source order + failover), ratelimit.py
  api.py         MarketData: the read API every consumer uses
  cli.py         python -m marketdata update | backfill | check | status | verify | import-tri
  config.json    defaults; overridden by a file outside the repo when set
adapters/        (in the consumers, not in marketdata/) thin glue where the app or backtest needs its own shape
```

### 6.2 Ports (SOLID: dependency inversion, interface segregation)

Small interfaces, one per data set, so a source implements only what it really has:

| Port | Gives | NSE files | SmartAPI | Yahoo | NSE site | niftyindices |
|---|---|---|---|---|---|---|
| `DailyBars` | raw OHLCV + traded value (+ open interest for derivatives) per instrument per day | ✓ all stocks per file | ✓ per stock | ✓ per stock (raw close) | | |
| `IndexBars` | index OHLC | ✓ NSE indices | ✓ | ✓ incl. Sensex | | |
| `CorporateActions` | splits, bonuses, dividends with ex-dates | ✓ derived from previous-close changes | | ✓ | ✓ | |
| `Instruments` | instrument id, kind, symbol, ISIN, series, listing date, name (+ contract terms for derivatives) | ✓ | ✓ scrip master | | ✓ | |
| `MarketCaps` | daily market cap per stock | | | | ✓ | |
| `Holidays` | trading holidays, special sessions | | | | ✓ | |
| `Surveillance` | ASM, GSM, trade-for-trade, price bands | | | | ✓ | |
| `TotalReturn` | Nifty 50 TRI | | | | | ✓ (CSV import as fallback) |

A source declares its limits (calls a second, rows a call, history start) and its credentials (SmartAPI: `ANGEL_*`).

### 6.3 Routing and failover

`config.json` gives, per data set, an ordered source list, e.g. `"dailyBars": ["<main>", "<backup>", "<last resort>"]`. The
router asks the first; on an error, a rate limit that outlasts its retries, or missing stocks, it asks the next source for
what is still missing. Every stored row records its source. A sample of each day's rows is also fetched from the backup and
compared (the same agreement check the source test uses), so a source that drifts is caught. Until Deba's test, the lists hold
all three sources in a placeholder order and are marked unchosen in `status`.

### 6.4 Rate limits and retries

One token bucket per source host, from its declared limit; retries with backoff and jitter; a circuit breaker that stops
calling a source after repeated "too many requests" for the rest of the run and hands over to the next source. Per-stock
sources (SmartAPI, Yahoo) run in a small bounded worker pool under the bucket, so they reach their limit without exceeding it.

### 6.5 Storage (DuckDB)

One database file in a folder set by config or `MARKETDATA_HOME` (default `C:\MarketData` on Beast, outside OneDrive).

| Table | Key | Holds |
|---|---|---|
| `instruments` | instrument_id | kind (equity, index, future, option), segment (CM, FO), symbol, underlying_id, expiry, strike, option_type, lot_size, tick_size, isin, series, name, listed, delisted |
| `bars` | instrument_id, date | open, high, low, close, prev_close, volume, value, open_interest (empty for stocks), source |
| `actions` | instrument_id, ex_date, kind | ratio or amount, source, first_seen |
| `symbol_links` | old, new, date | renames and ISIN chains |
| `market_caps` | instrument_id, date | market cap |
| `calendar` | date | trading / holiday / special |
| `surveillance` | date, list, instrument_id | stage or band |
| `tri` | index, date | value |
| `runs`, `calls`, `issues` | run id | each run, each source call, each rejected row and why |

- Every table is keyed by `instrument_id`, never by a bare symbol, so a stock, an index, a future and an option on the
  same name can sit side by side; symbol and ISIN history live in `instruments` and `symbol_links`.
- One writer at a time: the daily run and backfill take a lock file; a reader that meets a write waits and retries (bounded),
  then opens read-only.
- Writes for a day are one transaction: all of a day's rows land or none do.
- `first_seen` on actions and the run log make point-in-time reads exact (a split announced late is not visible earlier).
- Measured on synthetic data of this size (2,000 stocks, 2008 to 2026, 8.6 million rows): full load 0.14 s, a live 150-stock
  window 0.016 s, one day's append 0.01 s, 288 MB.

### 6.6 Adjusted prices

Factors are computed from `actions`: a split or bonus multiplies earlier prices by its ratio; a dividend multiplies earlier
prices by (1 − dividend / previous close), the standard back-adjustment. NSE's bhavcopy also gives the exchange's own adjusted
previous close on the ex-date, so `prev_close / last close` yields the exchange's factor directly; the module uses it to find
and confirm actions from any other source. Adjusted series are computed on read and cached per (stock, as-of date); raw prices
stay available for money amounts (order sizes, the ₹25,000 minimum).

### 6.7 Read API (what consumers call)

```python
md = MarketData.open()                          # read-only unless asked
md.calendar()                                    # trading days, rebalance and execution dates (today's Calendar API)
md.universe(as_of, kind="live" | "pit")          # live: market-cap buckets as today; pit: liquidity ranks incl. dead names
md.bars(symbols, start, end, adjusted=True, as_of=None)   # one long DataFrame
md.panel(field, symbols, start, end, adjusted=True)       # wide frame for the backtest engine
md.index(name, start, end) ; md.tri(name, start, end)
md.instruments(kind="equity", as_of=None)        # later also kind="future" | "option", with underlying and expiry filters
md.actions(symbols, start, end) ; md.surveillance(as_of)
md.status()                                      # freshness, sources used, open issues
```

The backtest's `PitData`, `AsOfStore` and the app's `Store` reads become calls to this API. `MarketData.as_of(t)` returns a
view whose every method is cut at *t*.

### 6.8 The daily run

`python -m marketdata update` brings the store up to the newest final session (NSE marks a session final at 20:00 IST). It
never means "fetch today": it looks at the last session stored for each data set and fetches every session since, so
running it twice does nothing the second time, and running it after a missed day fills that day too. Order:
calendar → instruments and listing dates → market caps → bars for the newest sessions (and any gap since the last run) →
index bars → actions → surveillance lists → TRI → quality checks → commit → health summary (and mail, as today, if set).
Each step logs to `runs`; a failed step leaves earlier steps committed and is retried next run. Exit codes as the backtest
CLI: 0 ok, 1 failed, 3 upstream input missing.

### 6.9 At least once, and missed runs

Running at least once a day comes from three layers, so no single one has to be perfect:

1. **Windows Task Scheduler, one task, several triggers:** daily at 20:30 IST; at computer start-up; at log-on. Settings:
   "run as soon as possible after a scheduled start is missed", "wake the computer to run this task", "run whether the
   user is logged on or not", and on failure retry every 30 minutes up to 6 times. Extra triggers are harmless because a
   run is idempotent and holds the writer lock. The module ships a `python -m marketdata schedule --install` helper that
   creates this task (and `--show`, `--remove`), so the settings aren't set by hand.
2. **Catch-up inside the run:** every run fills all sessions since the last one stored (section 6.8). After a week offline,
   the first run back fetches the whole week. NSE keeps its daily files for years, and SmartAPI and Yahoo serve any past
   day, so prices, indices and actions always catch up.
3. **A freshness guard in consumers:** the analyst, risk and backtest ask `md.status()` before they use data. If the newest
   stored session is older than the newest final session, they run the catch-up first (live) or stop with a clear message
   naming the missing days. Live decisions are never made on stale data without saying so.

What cannot be recovered after a missed day: NSE publishes some lists only as "today's list" (ASM and GSM stages, price
bands, the day's market-cap file may not be archived for every date). For those the store keeps the last known list,
records the missed date as a gap in `issues`, and `status` shows it; the risk rules then treat the list as stale, as the
`staleExitDays` setting does today. The health summary (and mail, if set) reports every gap and every caught-up day.

### 6.10 Backfill and first fill

`python -m marketdata backfill --from 2007-09-17` fills by day for whole-market files and by stock for per-stock sources,
resumable. Beast's existing bhavcopy cache under `backtest/data/` is read as a local source first, so the first fill downloads
only what is missing. Point-in-time universe and symbol links are rebuilt from the stored bars, as `backtest/pituniverse.py`
does today.

### 6.11 Extending to derivatives

Built now so that derivatives are added, not retrofitted:
- **Instrument model:** `instruments` already has kind, segment, underlying, expiry, strike, option type, lot and tick size.
  An option row points to its underlying stock or index by `instrument_id`.
- **Bars:** `bars` already has `open_interest`; a contract's bars stop at its expiry, as a delisted stock's do.
- **Ports:** a new data set gets a new small port (`ContractMaster` for the contract list, `SettlementPrices` for daily
  settlement and margins if needed); existing ports and sources don't change. Candidate sources already identified: NSE's
  daily F&O bhavcopy (same archive, same day-file pattern as stocks) and SmartAPI's NFO segment (same client).
- **Calendar:** expiry days come from the contract master, not from hard-coded weekday rules, since NSE has moved expiry
  days several times.
- **Adjustment:** corporate actions on an underlying also adjust its contracts' strikes and lot sizes; the `actions` table
  already keys by `instrument_id`, so the same table carries them.
- **Reads:** `md.instruments(kind="option", underlying=..., expiry=...)` and the same `bars`/`panel` calls work for contracts.
- **Size:** options add many instruments a day; DuckDB handles that volume, and the store can split derivatives into their
  own table later without touching the read API.

## 7. WAF and SOLID

| Pillar | How |
|---|---|
| Reliability | at-least-once scheduling with catch-up, freshness guard, ordered failover per data set, retries, circuit breaker, transactional day writes, resumable backfill, lock + bounded waits |
| Security | secrets only from env vars, never logged or stored; read-only broker use; no `.env` reads; inputs validated before storage |
| Cost | one file per day for all stocks where possible; no paid services; small disk footprint |
| Operational excellence | one command, run and call logs in the database, `status` and `verify` commands, health summary |
| Performance | columnar store, sub-second full loads, vectorised adjustment, bounded parallel fetches under each source's limit |

SOLID: one reason to change per module (a source, the store, a rule); new sources added without editing the router (open/
closed); every source passes the same contract tests for each port it claims (Liskov); small ports (interface segregation);
services depend on ports, never on a concrete source or DuckDB (dependency inversion).

## 8. Testing

- Unit tests for core logic (adjustment, validation, calendar, ranking, routing, rate limiter) with no network.
- Contract tests: one shared test set per port, run against every source with recorded responses.
- Store tests on a temporary DuckDB file: transactions, lock waits, point-in-time cuts, migrations.
- End-to-end with fakes: a full `update` and `backfill` on a fake market.
- Parity: the backtest engine's compat run on the new store must match the old run (same fills), as in the engine task.
- Real scenarios on Beast at the end (section 12), plus the source test.
- `ruff check` passes; coverage reported.

## 9. Cleanup

Removed once consumers are moved and parity passes: `app/metadata/`, `app/market/` (and their configs, `Dockerfile.market`'s
old command), `backtest/bhav.py`, `pituniverse.py`, `universe.py`, `prep.py` data parts, `app/risk/surveillance.py` fetching,
their tests (`tests/app/test_metadata.py`, `tests/app/test_market_*.py`, matching backtest tests), `doc/Ticker_Data_System_TDD.md`,
the NSE Ticker Metadata TDD document, and every temporary file of the build. New docs: `doc/marketdata/architecture.md`, a
how-to for running and adding a source, and README and CLAUDE.md updates.

## 10. Acceptance

1. `python -m marketdata update` brings the database to the newest final session with no manual step.
2. Every consumer reads through the API; nothing outside `marketdata/` opens its files.
3. Backtest parity holds; the HPO engine runs unchanged on top.
4. Turning off the main source in config still completes the update from the backup.
5. After the store is left a week behind, one run brings it current, and `status` lists any day-only lists it could not
   recover.
6. A fake futures source and a fake options contract can be added in a test without changing any existing port, table key
   or consumer.
7. Tests and lint pass; old code, docs and tests are gone.

## 11. Approaches considered

- Keep three pipelines and add SmartAPI as a fourth: least work, keeps the duplication and the leaky file layout. Rejected.
- A thin wrapper over the existing `Store` files: no failover or point-in-time model. Rejected.
- This design: one module, ports per data set, DuckDB, adjust on read. Chosen.

## 12. My calls (for Deba to check)

- Package name `marketdata/`, at the top level like `hpo/`.
- Database folder default `C:\MarketData`, set by `MARKETDATA_HOME` or config.
- Daily run at 20:30 IST (after NSE marks the session final at 20:00), plus start-up and log-on triggers; the surveillance
  lists move into it from their own 20:15 task.
- Both universes kept: live buckets by market cap (as today), point-in-time by traded value (as the backtest does today).
- Sensex (a BSE index) comes from SmartAPI or Yahoo, since NSE's files don't carry it.
- Nifty 50 TRI fetched from niftyindices.com, with today's CSV import kept as the fallback.
- No official SmartAPI SDK: a thin `requests` client, as the broker code already does.

## 13. Left for the end of the build

- Deba runs the source test on Beast (NSE files, SmartAPI, Yahoo; prices and actions), and the main and backup order is set
  from the numbers.
- Real-scenario runs on Beast: first fill, daily update, failover with the main source switched off, backtest parity.
