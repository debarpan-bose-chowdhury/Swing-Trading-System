# Market data module: architecture (as built)

How the `marketdata` package is built. How to run it is in [guide.md](guide.md). The decisions behind it are in
[adr/](adr/). Where this text and the code differ, the code wins; the module docstrings say the same things in more detail.

## 1. What it does

`marketdata/` owns every piece of market data the system uses: stock and index prices, corporate actions, the instrument
list with symbol history, market caps, the trading calendar, NSE's surveillance lists and the Nifty 50 total return index
(TRI). One command, `python -m marketdata update`, keeps it current. Every consumer reads it through one read API,
`marketdata.api.MarketData`, live and point in time alike.

- History starts on 2007-09-17 (config `historyStart`).
- Stocks: every NSE stock in series EQ, BE and BZ. Indices: config `indices` (`NIFTY 50`, `NIFTY BANK`, `SENSEX`) and the TRI
  of config `tri` (`NIFTY 50`).
- It never places an order. SmartAPI use is read only: login, logout, daily candles and the scrip master.

## 2. Layout

| Folder | Holds | May import |
|---|---|---|
| `marketdata/core/` | Pure logic: models, ports, adjustment, validation, calendar, symbol links, universe ranking. | The standard library, pandas, numpy and `marketdata.core` only. |
| `marketdata/providers/` | One module per source. Each implements only the ports it can serve. `http.py` is the shared HTTP client. | `marketdata` |
| `marketdata/storage/` | `duckdb_store.py` and `migrations.py` (the only code that knows DuckDB), `schema.sql` and its migration files, the writer lock. | `marketdata` |
| `marketdata/services/` | The update, the backfill, routing and failover, rate limits, the source test (`compare.py`), the corporate-action recheck, the schedule helper, the mailer. | `marketdata`, and `news.api` (the sibling `news` package; ADR 0005) |
| `marketdata/read/` | The read side behind the API: sessions, factor caches, views, status. It loads no provider. | `marketdata` |
| `marketdata/api.py` | `MarketData`, the read API. | `marketdata` |
| `marketdata/cli.py` | `python -m marketdata <command>`. | `marketdata` |
| `marketdata/config.json` | Defaults. A file named by `MARKETDATA_CONFIG` overlays it. | |

`marketdata/` imports nothing from `app`, `backtest` or `hpo`. `tests/marketdata/test_boundary.py` fails if it does, or if a
core module imports anything beyond its list.

Consumers reach the module through thin adapters: `app/adapters/market.py` for the live stages, `backtest/data.py` for the
backtest and HPO, `portfolio/adapters/marketdata.py` for the portfolio and `risk/adapters/marketdata.py` for the risk manager.
`backtest/surv_proxy.py` opens `MarketData` itself.

`marketdata/services/` imports the sibling `news` package (`news.api`) to check price-only splits and large moves (section 3).
`news/` sits beside `marketdata/` at the repo root and in `Dockerfile.market`; `marketdata/pyproject.toml` does not list it.

## 3. Ports

A port is a small interface for one data set (`marketdata/core/ports.py`). A source implements only the ports it can
serve. The router checks a source instance against each port with `isinstance`.

| Port | Gives | Sources that serve it |
|---|---|---|
| `DailyBars` | Raw open, high, low, close, volume and traded value per stock and day (`bars(day)` for the whole market, `history(symbol)` per stock) | `nse_files` (whole market), `smartapi`, `yahoo` |
| `IndexBars` | Index open, high, low, close | `nse_files`, `smartapi`, `yahoo` |
| `CorporateActions` | Splits, bonuses, dividends and demergers (no ratio) with ex-dates | `nse_files` (from `prev_close`), `nse_site`, `yahoo` |
| `Instruments` | Symbol, ISIN, series, listing date, name | `nse_site`, `nse_files`, `smartapi` (scrip master) |
| `SymbolChanges` | Renames listed by the source: old symbol, new symbol, the day the new one applies from | `nse_files` (NSE's `symbolchange.csv`) |
| `MarketCaps` | Market cap per stock for one session | `nse_site` |
| `Holidays` | Trading holidays and special sessions for a year | `nse_site` |
| `Surveillance` | ASM, GSM, trade-for-trade and price-band lists for one session | `nse_site` |
| `TotalReturn` | A total return index | `niftyindices` (`import-tri` reads the hand-downloaded CSV) |
| `ContractMaster` | Futures and options listed on a day, with their terms | none yet (section 9) |

Every source declares its name, its limits (`SourceLimits`: calls a second, minimum gap, symbols a call, history
start, hourly budget) and the environment variables it needs (`credentials`). The limits come from config `limits.<source>`.

`DailyBars.whole_market` is true for a source that gives the whole market in one call. On a source that also serves
`Instruments`, it also means the source can give a past day's instrument list, not only today's.

Splits, bonuses, dividends and demergers are kept (ADR 0007). A demerger changes no share count: it scales earlier prices, never volume.
Splits and bonuses count only what changes the number of ordinary shares. A bonus of preference shares, debentures or the like
(NSE's "Bonus Ncrps 4:1": non-convertible redeemable preference shares; also CRPS, "preference", "redeemable", "debenture", NCD) is
not an equity bonus and gives no action: the bhavcopy showed no price jump on such ex-dates (TVSMOTOR, TVSHLTD, SIYSIL). A split
and a bonus on one ex-date are kept as two actions and adjust by their product (AHCL 24 Apr 2026: split 5, bonus 2, a raw jump of
about 10). Sources tell one event differently (NSE files calls the same change one split from `prev_close`), so the store takes a
day's splits and bonuses as one group (`services/actions.py`, `store_actions`). In one run the first source in the
`corporateActions` order that gives the group takes it, and a later source adds nothing to it. A group the store already holds is
replaced whole only by a source that ranks at or above the stored group's source in that order (NSE files' `nse_prev_close` and
`tape` actions rank as NSE files; a source no longer in the order ranks last). A split or bonus of the replaced group that the new
one lacks is deleted and named in the run's notes, and the new members take the group's earliest `first_seen`, so no
point-in-time read sees half an event. A backup source answering while the primary
is down only adds groups the store lacks, so it never rewrites the primary's. When one source gives two different actions of one
kind for a stock-day, the store keeps the first and logs an `action_conflict` issue; `verify` reads a source the same way and
notes it.

A split only the price series shows (source `tape`) is a guess: a 33% crash looks like a 1.5 split. `vet()` (`services/actions.py`)
keeps one only when a source lists it, the news (`news.api.verify`, [doc/news/architecture.md](../news/architecture.md)) confirms
it, or it is 2.5 times or more (`SURE`) and nobody calls the move a crash (a rally, for a consolidation); a demerger the news
confirms is stored as a demerger instead. The backfill asks the news only about shares that traded Rs 1 crore (`LIQUID_INR`) on
the day. The update's `explain_moves()` also asks the news about each one-day close move beyond `1 / (1 - minMove)` (`TAPE_RULES`,
`minMove` 0.30: a fall of more than 30%) of a share that traded Rs 1 crore, when no action explains it, and stores the demerger,
or the split or bonus of a usual ratio, that the news confirms; each move asked about is a run note. `recheck-actions`
(`services/recheck.py`) applies these rules to a store filled before them, and `add-action` stores an action no source gave
(source `owner`, which no source replaces); guide.md, section 8a.

## 4. Routing and failover

Config `sources.<dataset>.order` lists the sources of each data set in order. `services/routing.py` asks the first. It moves
to the next one, for what is still missing, when:

- the source raises a source error after its retries (a `source_failed` warning);
- the source has nothing for that day (`NoData`, a `source_no_data` warning; an empty answer, not a failure);
- the answer is empty, for the data sets where an empty answer means a failure (bars, index bars, TRI, caps, surveillance,
  instruments and the contract data sets);
- its circuit breaker is open, or it paused itself (a refused login);
- its history starts after the date asked.

Index bars are asked this way day by day: the sessions the first source lacks are asked of the ones after it.

Rules that keep this safe:

- **Retries.** A call is tried up to 3 times; after a failure it waits about 2 seconds, then about 4 (each ±25% jitter). "Not
  published yet", "no data" and "paused" are not retried.
- **Rate limits.** Each source has one token bucket. It spaces calls by `max(1 / callsPerSecond, minGapSeconds)` and keeps an
  hour's calls within `hourlyBudget`. Calls are asked one after another; there is no worker pool, because the bucket spaces
  calls from the end of each call.
- **Circuit breaker.** After `breaker.tripAfter` (5) rate-limit refusals in a row, a source is not called again this run and
  the next source takes over. Calls already made are not repeated.
- **A refused SmartAPI login** is recorded in the store. Later runs skip SmartAPI until `clear-refusal smartapi`, so a wrong
  MPIN costs one refused login, not one per retry.
- **A source whose credentials are not all set** is left out of the run with one log line. The other sources still run.
- **Every stored row records its source.**
- **Sample check.** After each session's bars, `sampleCheck.stocks` (25) stocks are fetched again from the next source and
  compared (`priceTol` 0.005, `volumeTol` 0.05). A disagreement is a `drift` issue. The backup's rows are never stored.

The orders for `dailyBars`, `indexBars` and `corporateActions` were chosen from the source test (`verify`) run on Beast on
21 Dec 2026 and are marked `"chosen": true`: NSE files took 4 s for a day's bars against Yahoo's 70 min, the two agreed on 99.2%
of stock-days, and the NSE site gave the most splits and dividends. SmartAPI is last: Angel One refused its candle calls as
rate-limited after exactly 40 calls with calls 1.0 s or 0.4 s apart, and served 104 calls (under 3 minutes) with no refusal 1.6 s
apart, so its cap is about 40 candle calls a minute. Its limits in `limits.smartapi` ([config.json](../../marketdata/config.json))
space calls by the larger of `1 / callsPerSecond` and `minGapSeconds`. An hourly or
daily cap was not tested: measure it before relying on SmartAPI for a backfill. Every other order is still a placeholder
(`"chosen": false`), and `status` says so.

## 5. Quality checks

Rows are checked before anything is stored (`core/validate.py`, config `quality`):

- Row rules drop a bad row: schema, empty value, OHLC order, duplicate in the batch, a non-trading day, a price of 0 or less.
- A jump of more than `maxJumpWithoutAction` (35%) with no action that explains it is a warning, never a rejection.
  A split, bonus or demerger explains any move; a dividend only the fall its amount accounts for.
- A whole-market file with fewer than `minStocksPerDay` (1,000) rows is rejected whole, and the next source is asked.
- A per-stock history fetch with more than `rejectShareRollback` (20%) of its rows rejected is dropped whole.
- A stock missing from every source on a day gets an `issues` row. No price is made up. The rest of the day lands.

## 6. Storage

One DuckDB file, `<home>/marketdata.duckdb`. The home is `MARKETDATA_HOME`, else config `paths.home`, else `C:\MarketData` on
Windows and `~/.marketdata` elsewhere. The store refuses a home inside the repository.

### Tables

Every table is keyed by `instrument_id`, never by a bare symbol. A stock, an index, a future and an option on the same name
can sit side by side.

| Table | Key | Holds |
|---|---|---|
| `instruments` | `instrument_id` | kind (`equity`, `index`, `future`, `option`), segment, current symbol, underlying, expiry, strike, option type, lot and tick size, ISIN, series, name, listed, delisted, first seen |
| `bars` | `instrument_id`, `date` | raw open, high, low, close, previous close, volume, value, open interest (empty for stocks), source, first seen |
| `actions` | `instrument_id`, `ex_date`, `kind` | split, bonus, dividend or demerger: ratio or amount, source, first seen |
| `symbol_links` | `old`, `new`, `date` | renames: ISIN chains, NSE's symbol-change file, the manual map (source, refused, held and inferred flags) |
| `market_caps` | `instrument_id`, `date` | market cap, source |
| `calendar` | `date` | `trading`, `holiday` or `special` |
| `surveillance` | `date`, `list`, `instrument_id` | stage or band, source |
| `tri` | `index`, `date` | value, source |
| `runs` | `run_id` | each update, backfill or maintenance write: start, end, status, kind, whether it is still running |
| `calls` | `call_id` | each source call: source, what, ok, rows, seconds, error |
| `issues` | `issue_id` | each rejected row, gap, drift or failed step, and why |
| `meta` | `key` | the schema version, the generation, and the run marks (where the backfill, actions and contracts have got to) |

Instrument ids are integers the store assigns. A rename, or a new ISIN after a face-value split, keeps the same id through
`symbol_links`, so a stock's history stays one series. A retired symbol that NSE gives to a new company gets a new id.

Renames come from three places (ADR 0003). The day files' ISIN chain links a rename it sees across two sessions. The day files
before about 2011 carry no ISIN, so for those years the `symbolChanges` step (`services/symbols.py`) stores the renames in NSE's
symbol-change file (`nse_files`, `https://nsearchives.nseindia.com/content/equities/symbolchange.csv`, read from the end of each
line: old, new, date as `%d-%b-%Y`, as the old backtest read it) and in the manual map (config `symbolMap`, a CSV of
`old,new,date` for renames the file lacks; its rows win over the file's for the same old symbol). Both are exact links (source
`nse_symbolchange` or `manual`), dated from `historyStart` to the newest session. A pair the store already holds exact or refused
is not added again, and a rename the ISIN chain sees on two sessions replaces the file's link of that pair, so the day the day
files show wins. A link between two instruments whose ISINs are both known and name different securities is refused, as for
any non-ISIN link. Where the files carry no ISIN, a company that takes a symbol after a link moved it away is told apart by
date: listed, else first written, on or after the link's day, it gets a new id. A company that held the new symbol before the
link is told apart the same way: a day file dated before the link that carries both symbols (not both with an ISIN) refuses
the link in that day's write, and a link whose two instruments both have bars on one day before its date is refused instead
of merged (issue `link_conflict` names the pair and the day; `Writer.refuse_crossed_links`, `Writer.add_links`).

Schema changes are numbered migrations (`storage/migrations.py`). An applied migration is never edited. A read-only open of a
store behind the newest migration refuses with "run python -m marketdata update once to migrate it".

### One writer, many readers

- **Writer lock.** The update, the backfill, `verify`, `import-tri`, `clear-refusal`, `recheck-actions` and `add-action` take
  `<home>/writer.lock`, which holds
  the writer's process id from the moment it exists: the id is written and fsynced to a temporary file beside it, which is then
  linked (renamed on Windows) to the lock's name, and that fails when the lock exists. A run killed while taking it leaves at
  most that temporary file, which the next run to take the lock removes, never an empty lock (QA, 23 Dec 2026). It follows the
  repo's lock contract (CONVENTIONS §3; its own copy in `storage/lock.py`, run through `tests/hpo/test_fileio_contract.py`). A
  second writer gets `Busy` (exit 2). A lock whose process is alive is never taken over, whatever its age: past
  `lock.staleAfterHours` (6) the `Busy` names its age, as a run that may be stuck (Task Scheduler ends a scheduled run after 4
  hours, and its lock is then stale). A lock whose process has ended is taken over at once, with a warning in the run log, and
  so is one whose live process started more than 2 s after the lock was last written (its id was reused after a restart; read
  from Windows' creation time, so off Windows such a lock stays busy; `refresh()` never dates the lock back, so a writer's own
  lock never reads that way); one holding no process id (a lock from a version before 23 Dec 2026, such as a JSON lock from
  before 20 Dec 2026) is taken over once the machine has restarted since it was written, and until then is busy, to be removed
  by hand if no run is going. A take-over runs under `<home>/writer.lock.takeover`. The lock knows only this machine's
  processes: one home is written from one machine.
- **Writes.** A write is one transaction: all of its rows land or none do. A day's bars are one write.
- **Short connections.** DuckDB lets one process write a file, and on Windows a writer blocks every other open. So the writer
  opens its read-write connection only inside a write. A reader opens a read-only connection per call and closes it at once.
- **Bounded waits.** A reader that meets a write retries with backoff for up to `lock.readerWaitSeconds` (120), then raises
  `Busy`.
- **Generation counter.** Every committed write adds one to `meta.generation` in the same transaction. A reader reads it when it
  opens a connection and drops its caches when it has moved, so an open `MarketData` sees each new day.
- **Running mark.** An update or backfill marks its `runs` row running from start to finish. The live stages read it and wait
  (exit 3, retried) instead of reading half a run. A mark left by a crash is ignored after `lock.staleAfterHours`; the next
  run closes it and sets that run failed ("ended without finishing").

## 7. Read API

```python
md = MarketData.open()                        # read-only; the home from MARKETDATA_HOME or config
md.calendar()                                 # trading days, rebalance and execution dates
md.bars(symbols, start, end, adjust="splits", adjusted_as_of=None, kind="equity")   # long frame
md.panel(field, symbols, start, end, adjust="splits", adjusted_as_of=None, kind="equity")   # date x symbol
md.frame_compat(symbol, start, end, adjusted_as_of=None)   # Ticker, Date, Open, High, Low, Close, AdjClose, Volume
md.index(name, start, end) ; md.tri(name, start, end)
md.instruments(kind="equity", underlying=None, expiry=None)
md.actions(symbols, start, end, basis="raw", adjusted_as_of=None)
md.universe("live" | "pit", rules) ; md.membership(rules)
md.surveillance() ; md.status()
md.as_of(t)                                   # a view cut at day t
with md.reading(): ...                        # many calls on one connection
```

- **Raw prices, adjusted on read.** The store keeps raw prices and an actions table. `adjust` is `"raw"`, `"splits"` (the
  default) or `"total"` (splits and dividends). A split or bonus scales earlier prices by its ratio. A dividend scales earlier
  prices by `1 - dividend / previous close`. Traded value stays raw, because it is money.
- **`frame_compat`** gives the columns the app and backtest used before: `Close` split-adjusted, `AdjClose` adjusted for splits
  and dividends.
- **`as_of(t)`** is a view whose every method is cut at day `t`: no bar, action, cap, list, rename or run learnt after `t`
  reaches it. Actions carry `first_seen`, so a split announced late is not visible earlier. One exception: calendar rows have
  no first-seen day, so a holiday NSE added later at short notice shows in earlier views too.
- **`adjusted_as_of=d`** adjusts only with the actions known on day `d`, and changes nothing else. A stock renamed after `d` is
  still found by its name now. The backtest uses it to freeze in-sample prices (ADR 6).
- **`kind=`** reads another instrument kind (`"index"`, `"future"`, `"option"`). A future's or an option's rows add
  `open_interest`. `frame_compat` and `actions` are for stocks only.
- **`reading()`** holds one connection across a block of calls: one snapshot, one open. It is for seconds, not hours: the
  update waits while it is held.
- **Unknown symbols** are left out of `bars`, `panel` and `frame_compat` without a warning, and an older symbol comes back under
  the name it holds now.
- **Universe.** `universe("live", rules)` gives the market-cap buckets from the app's `filter` block. `universe("pit", rules)`
  and `membership(rules)` give the point-in-time liquidity membership, dead names included, ranked on the weekly rebalance
  dates from stored traded value. The rules (thresholds, band sizes) are the caller's; the module holds only the data.
- Factor schedules are cached in one LRU cache of 4,096 entries per `MarketData`.

## 8. The daily run, at least once

### Order of steps

`python -m marketdata update` brings the store up to the newest final session. NSE marks a session final at 20:00 IST
(`session.finalAfterIST`). The run never means "fetch today": it looks at the newest stored session of each data set and
fetches every session since.

calendar → symbol changes (NSE's symbol-change file once a week, run mark `symbolChanges`, and the manual map) → stock bars,
one day at a time (each day's instrument list, listings, delistings and renames with its bars; for the newest session, NSE's
listing file and the stocks only the day's file names, as the listing file has no ETFs) →
sample check → instruments (today's list) → market caps → index bars → corporate actions (checked with the news, section 3) →
surveillance lists → TRI →
futures and options → health summary (and mail, when set).

Each step commits on its own. A failed step is an `issues` row; the run goes on with the next step, and the next run tries the
failed one again. Running twice does nothing the second time.

Exit codes follow the repo's one table in [CLAUDE.md, "Exit codes"](../../CLAUDE.md#exit-codes); a partial run exits 1.

### Three layers of "at least once"

1. **Windows Task Scheduler.** `schedule --install` creates the task "MarketData Update": daily at 20:30 IST and again every
   30 minutes for 3 hours, at start-up (5 minutes delay) and at log-on (2 minutes delay). It runs a missed start as soon as it
   can, wakes the PC, runs whether or not the user is logged on, starts no second copy while one runs, and restarts a failed
   run every 30 minutes up to 6 times. `update --scheduled` reports busy and behind to Task Scheduler as 0, because a restart
   can't fix either; the next trigger catches up. Once a run has ended ok for the newest final session, later triggers do
   nothing (run mark `updateOk`).
2. **Catch-up inside the run.** Every run fills all sessions since the newest one stored. After a week offline, the first run
   back fetches the whole week, with its listings and renames on their own days.
3. **A freshness guard in the consumers.** `md.status()` says which final sessions are missing and whether a run is still
   writing. The live stages wait (exit 3, retried) until the store holds their day.

### Missed runs

Bars, indices, actions and the TRI can always be caught up: NSE keeps its day files for years and the other sources serve
any past day. Two lists can't: NSE serves the market-cap file and the surveillance lists for the newest session only. For a
missed day the store keeps the last known list, logs the day as a `gap` issue, and `status` shows gaps from the last 30 days.
The risk manager then treats the lists as stale once they are older than account.json's `surveillance.maxListAgeDays`: it
refuses every buy (`NO_SURVEILLANCE_DATA`) and makes no surveillance sell.

### Backfill

`python -m marketdata backfill --from 2007-09-17` fills every session from the start to the newest final session that the
store lacks. It goes day by day from the whole-market source (one write a session) and stock by stock from per-stock sources
for any range the day files don't reach. It is resumable: a stopped backfill keeps what it stored and the next call goes on.
`nseFiles.localDirs` (default `backtest/data/bhav/raw`, the backtest's old bhavcopy cache) is read before the network, so a
first fill on Beast downloads only what is missing. Until a backfill has covered `historyStart`, the update reports behind.
Every backfill fetches the symbol-change file first, before any day is stored, so a day that still shows an old symbol already
knows its rename. When the download fails it reads the cached copy, else `nseFiles.symbolChangeCopy` (default
`backtest/data/bhav/samples/symbolchange.csv`, where the old backtest's `--probe-symbolchange` saved it), with a note.
After the calendar, step `specialSessions` adds the sessions of the range in `SPECIAL_SESSIONS` (`core/calendar.py`), the
hand-kept list of weekend and holiday sessions NSE's holiday list lacks (Budget days, Muhurat); only a backfill adds them, as it
then fetches their prices. After the index bars, step `inferredHolidays` stores as holidays the weekdays before 2011, which no
source lists, that no day file and no index file had a bar for while the next session had. The index pass does the same after each
year it stores, so a run stopped there does not ask that year's holidays again.

## 9. Adding derivatives

The store and the read API are ready for futures and options; no source fetches them yet.

- `instruments` already has kind, segment, underlying, expiry, strike, option type, lot and tick size. `bars` already has
  `open_interest`.
- The `ContractMaster` port gives the contracts listed on a day. A contract's day bars come through the existing `DailyBars`
  port as the data set `contractBars`.
- The update's last step (`services/contracts.py`) stores, per session, the contract list and the contracts' day bars. Bars
  get the index bars' checks (prices, OHLC order, the day asked), not the stock rules. A failure there fails that step only.
- `md.bars(..., kind="future")`, `md.panel(..., kind="option")` and `md.instruments(kind="option", underlying=..., expiry=...)`
  read them.
- `tests/marketdata/test_derivatives_ready.py` adds a fake futures source and a fake option without changing a port, a table
  key or a consumer.

### How to add an F&O source

1. Write the provider in `marketdata/providers/`. It implements `ContractMaster` (`contracts(as_of)`, returning `Instrument`s
   of kind `future` or `option`) and `DailyBars` (`whole_market`, `bars(day, symbols)` with `open_interest`, and
   `history`): the router checks every member of a port.
2. Register it and build it: steps 2 and 3 of the guide's [Add a source in 5 steps](guide.md#add-a-source-in-5-steps).
3. In the overlay file named by `MARKETDATA_CONFIG`, add `"sources": {"contractMaster": {"order": ["<name>"], "chosen": false},
   "contractBars": {"order": ["<name>"], "chosen": false}}`. The step runs only when both orders name a source. With one alone
   it fetches nothing and stores nothing.
4. If the source names an underlying differently from the store, set `underlyingAliases` in the overlay. It is given whole and
   replaces the default (`null`: `NIFTY` → `NIFTY 50`, `BANKNIFTY` → `NIFTY BANK`). A contract whose underlying the store
   doesn't hold is an `instrument_refused` issue; the others are stored.

A name in an order that is not in the run's sources is dropped from the run's order without a message, and `status` shows
the configured order, so spell the name exactly.

### Limits today

- **No history before the first run.** The step starts where the run's stock pass starts (at the latest the session before
  the newest). There is no derivatives backfill.
- **The backfill skips contracts.** Only the update runs the contracts step.
- **No chunking.** `contractBars` asks for all of a session's contracts in one call. A source with a per-call symbol limit
  needs chunking first.

## 10. WAF and SOLID

| Pillar | How |
|---|---|
| Reliability | At-least-once schedule with catch-up; freshness guard in consumers; ordered failover per data set; retries; circuit breaker; one transaction per write; resumable backfill; writer lock with bounded reader waits; a running mark readers respect. |
| Security | Secrets only from environment variables or the git-ignored credentials file, never logged or stored (`status` says only whether they are set); read-only broker use; inputs validated before storage; no store inside the repository. |
| Cost | One file a day for the whole market where possible; no paid service; one DuckDB file. |
| Operational excellence | One command; `runs`, `calls` and `issues` in the store; `check`, `status` and `verify`; a run log under `<home>/logs/`; a mail when a run has news. |
| Performance | Columnar store; short read connections; adjustment vectorised with numpy and cached; each source paced at its declared limit. |

SOLID:

- **Single responsibility.** One module per source, one for the store, one per run step.
- **Open/closed.** A new source is a provider, a name and a limits block; the router doesn't change.
- **Liskov.** Every provider passes the shared contract checks (`tests/marketdata/contract.py`) for each port it claims.
- **Interface segregation.** One small port per data set.
- **Dependency inversion.** Services depend on ports, never on a concrete source; only `marketdata/storage/` knows DuckDB
  (`duckdb_store.py` and `migrations.py`).

## 11. Known shortcuts and risks

- **Corporate actions fetched before the preference-bonus fix are not repaired.** Before that fix, the NSE site's "Bonus Ncrps 4:1"
  (and the like) was stored as an equity bonus (TVSMOTOR 25 Aug 2025, TVSHLTD 8 Sep 2026, SIYSIL 21 Aug 2026), cutting earlier
  prices by 5, 47 and 20. Fetching those days again does not remove such a row: no source gives a group for that day any more, so
  nothing replaces it. A store whose corporate actions were fetched before the fix must be filled fresh (delete
  `marketdata.duckdb` and backfill; guide.md, First fill).

- **One link per old symbol resolves.** The store follows one link for each old symbol (an exact one before an inferred one,
  then the latest). A symbol renamed away twice by two different companies (renamed in 2009, retired, reused, renamed again in
  2020) resolves only through the later link; the earlier company's rows were merged when its link was judged, but a later read
  by that old symbol follows the newer chain. NSE's symbol-change file reaches back to the early 2000s, so this is likelier than
  with the ISIN chain alone; rows dated before `historyStart` are left out for that reason.
- **The symbol-change file's layout and dates are unconfirmed.** It is read as the old backtest's config said (fields from the
  end of each line, `%d-%b-%Y`), but its `--probe-symbolchange` step was never run on Beast. Check the header and a few dates
  against the day files before relying on it (guide.md, First fill). A layout change makes the step fail ("no line of the
  symbol-change file ends in ..."), never link nothing.
- **A rename into a symbol another company held before it is refused, not split.** Before about 2011 nothing tells the
  earlier holder of the new symbol from the renamed company, so such a link is refused (`link_conflict`, final review 2 I-B):
  the renamed company's rows before the rename stay on its old symbol's id, and its rows under the new symbol join the earlier
  holder's instrument, as with no link. Giving the renamed company its own id there would need a date-split of the new symbol
  that the store doesn't do; the manual map can't fix it either. How often NSE renamed into a symbol another listed company
  held during 2007 to 2011 is unknown: count them on Beast (guide.md, First fill).
- **A backfill of an earlier span after a later one** can still split a retired-and-reused symbol wrongly: an instrument first
  written by the later backfill has no listing date, so its rows start on the day it was first written. Fill from
  `historyStart` in one backfill.

- **`delisted` is never set.** No source reports a delisting, so every stored instrument has `delisted` NULL unless a row
  was written by hand. `instruments(as_of=...)` and the expected names of a day pass (`daypass.listed_on`) therefore keep a
  stock that has left, and the read views take listed-as-of from the stored bars instead. Setting it needs a source of
  delistings and a step that stores them.
- **The containers read the store over a Docker Desktop bind mount.** On Beast the live container reads
  `MARKETDATA_HOME` through a bind mount (`-v C:\MarketData:/data/marketdata`) while the native Windows writer writes the same
  file. Whether DuckDB's file lock crosses that share (Windows host, Linux VM) is untested; the README's live `docker run`
  gives the mount with no note on this. Until it is tried, treat a container read during a write as a known race: the running mark and the
  generation counter still apply, but a reader may not be stopped by the writer's lock.
