# Market Data Module Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A standalone `marketdata` package that owns every piece of market data the system uses (prices, indices, actions, instruments, market caps, calendar, surveillance lists, TRI), keeps it current with one idempotent daily command, and serves every consumer through one read API, live and point in time alike.

**Architecture:** `marketdata/core/` is pure logic (stdlib, pandas, numpy) behind small ports, one per data set. `marketdata/providers/` holds one module per source, each implementing only the ports it can serve. `marketdata/storage/duckdb_store.py` is the only code that knows DuckDB. `marketdata/services/` runs the update, backfill, routing with failover, rate limits and the source comparison. `marketdata/api.py` (`MarketData`) is what consumers call; `app/` and `backtest/` reach it through two thin adapters.

**Tech Stack:** Python 3.12, pandas 3, numpy, pyarrow, duckdb 2.x, requests, yfinance, pytest, ruff, `uv` with a new `marketdata/pyproject.toml`.

**Spec:** `docs/superpowers/specs/2026-12-14-market-data-module-design.md` (approved by Deba on 14 Dec 2026).

## Global Constraints

- Branch `claude/market-data-module` from `refactor-layers`. Commit by path only. Never push, never open a PR, never use `--force` until Deba says yes.
- Never read, print or commit `.env`. SmartAPI secrets come only from `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_MPIN`, `ANGEL_TOTP_SECRET`; they never appear in logs, the `calls` table, exceptions, notes or tests (tests use obviously fake values).
- Read-only broker use: no SmartAPI order, GTT or portfolio endpoint is ever called; only login, logout, `getCandleData` and the scrip master file.
- Never push `laptop-wip` or `backtest-data.zip`. Never open the holdout unless Deba asks. Never edit `hpo/tries.json` by hand.
- `marketdata/` imports nothing from `app`, `backtest` or `hpo`; `marketdata/core/` imports only stdlib, pandas, numpy and `marketdata.core` (enforced by a test).
- Tests are offline: providers are tested with recorded or hand-built responses under `tests/marketdata/fixtures/`; no test opens a socket.
- `ruff check` passes after every task (line length 160, py312, the repo's rule set).
- History starts 2007-09-17. Universe: every NSE stock in series EQ, BE, BZ, plus indices (the three in `app/config/indices.json` and Nifty 50 TRI).
- Database folder: `MARKETDATA_HOME`, else config `paths.home`, else `C:\MarketData` on Windows and `~/.marketdata` elsewhere. Never inside the repo.
- NSE marks a session final at 20:00 IST. IST is UTC+05:30 with no DST.
- Exit codes: 0 ok, 1 failed, 2 busy (another writer holds the lock), 3 upstream input missing or store behind.
- Every source call is rate limited from the source's declared limit: NSE files 2 calls/s, NSE site 1 call/s, SmartAPI 3 calls/s with a 0.4 s floor gap, Yahoo 1 batch of 50 per 15 s and 2,000 requests an hour (today's settings). Limits live in `marketdata/config.json`.
- Until Deba's source test, every source list in config holds all three sources in placeholder order `["nse_files", "smartapi", "yahoo"]` (where they serve the port) with `"chosen": false`; `status` says so.

## Plan decisions (refinements of the spec, for Deba to check)

1. **Three adjustment modes, not a yes/no.** Today the strategies read `Close` adjusted for splits only and `AdjClose` adjusted for splits and dividends. So `bars(..., adjust=)` takes `"raw"`, `"splits"` (default) or `"total"`, and the compat shape `frame_compat()` returns today's columns `Ticker, Date, Open, High, Low, Close, AdjClose, Volume`.
2. **The source test becomes `python -m marketdata verify`.** It runs through the real providers, so what Deba measures is what the module uses. The standalone study script is deleted at cleanup. The daily cross-check of the backup uses the same agreement function.
3. **Instrument ids are integers the store assigns.** A symbol rename or a new ISIN after a face-value split maps to the same id through `symbol_links`, so a stock's history stays one series.
4. **Bucket rules stay in app config.** `marketdata.core.universe` has the rules as pure functions with thresholds passed in; the app passes `app/config/config.json`'s `filter` block, the backtest passes its band sizes. The module holds the data, not the choices.
5. **Generic helpers leave `app/market`.** `IST`, `atomic`, `safe_path`, `write_csv`, `read_json`, `newest_dated`, `read_symbols`, `iso`, `shift`, `Busy`, `run_lock`, the mailer and `Report` move to `app/shared/` first, so deleting `app/market` later is clean.
6. **The daily task runs natively with `uv`, not in Docker**, so start-up and wake triggers work without Docker Desktop. The analyst and risk containers read the database through a read-only bind mount of `MARKETDATA_HOME`; this must be checked on Beast (Review Focus 5).
7. **Parity is proved two ways.** On the same input (a synthetic market), the old loader and the new adapter give identical data and identical fills (a test). On real data the old store holds Yahoo's adjusted closes and the new one holds NSE raw prices adjusted by the module, so fills will differ a little; Beast's run produces a difference report that names the cause of each difference.

## Review Focus

1. A run killed mid-write (Ctrl-C, power cut, PC sleeps): no half day lands, the lock left behind is reclaimed (dead PID, or older than `lock.staleAfterHours`), and the next run fills the same days again. (Task 7 and Task 12 tests.)
2. The run starts before 20:00 IST, or just after midnight, or the PC clock is in UTC: the "newest final session" is still the right one, and a holiday or a Saturday special session (Muhurat trading) is handled from the calendar, not weekday rules. (Task 3 and Task 12 tests.)
3. A stock missing from every source on a day (suspended, renamed, or a bad file): no price is made up; the stock gets an `issues` row and the rest of the day lands. A partial whole-market file (fewer than `quality.minStocksPerDay` = 1,000 rows) is rejected as a whole and the next source is asked. (Task 5 and Task 9 tests.)
4. SmartAPI's false "access rate" rejections in a burst: the circuit breaker opens after 5 in a row, the rest of the run uses the backup, and the SmartAPI calls already made are not repeated. (Task 8 and Task 9 tests.)
5. The database opened read-only by an analyst or risk container through a Windows bind mount while the native update writes: the reader waits (bounded, `lock.readerWaitSeconds` = 120) and then reads the last committed state, never a half day. The container side can't be tested here; Beast step in Task 20.

---

### Task 0: Environment

**Files:** Create `marketdata/pyproject.toml`, `marketdata/__init__.py`, `tests/marketdata/__init__.py`. Modify root `pyproject.toml`.

- [ ] **Step 1:** `marketdata/pyproject.toml` follows `hpo/pyproject.toml`'s pattern: project `swing-trading-marketdata`, `requires-python >=3.12`, dependencies `duckdb>=2,<3`, `pandas>=3.0`, `numpy`, `pyarrow>=20`, `requests>=2.31`, `yfinance>=1.7`; dev group `pytest`; pytest `testpaths = ["../tests/marketdata"]`, `pythonpath = [".."]`; `[tool.setuptools] packages = []`. The root `pyproject.toml` (which `backtest` and `hpo` already depend on) adds `duckdb>=2,<3` to its dependencies and `marketdata*` to `packages.find.include`, so `app`, `backtest` and `hpo` import `marketdata` from the repo root. Deba's "Use DuckDB" is the yes for `duckdb`; no other new package.
- [ ] **Step 2:** `uv lock && uv sync`, `uv sync --project marketdata`, `uv sync --project backtest`, `uv sync --project hpo`; record the resolved duckdb version in the report.
- [ ] **Step 3:** Baseline pass counts: `uv run pytest -q`, `uv run --project backtest pytest -c backtest/pyproject.toml -q`, `uv run --project hpo pytest -c hpo/pyproject.toml -q`. Record them.
- [ ] **Step 4:** Commit `pyproject.toml`, `uv.lock`, `marketdata/pyproject.toml`, `marketdata/uv.lock`, any other lock file the syncs changed, `marketdata/__init__.py`, `tests/marketdata/__init__.py`.

### Task 1: Move the generic helpers to `app/shared`

**Files:** Create `app/shared/__init__.py`, `app/shared/files.py`, `app/shared/clock.py`, `app/shared/runs.py`, `app/shared/mailer.py`. Modify every importer listed by `grep -rn "app.market.common\|app.market import mailer" app backtest hpo`; `app/market/common.py` re-exports from `app/shared` until Task 19.

**Interfaces:**
- Produces: `app.shared.files`: `safe_path`, `atomic`, `write_csv`, `read_json`, `newest_dated`, `read_symbols`; `app.shared.clock`: `IST`, `iso`, `shift`; `app.shared.runs`: `Busy`, `run_lock`, `setup_logging`, `Report`; `app.shared.mailer`: as `app/market/mailer.py`. Same signatures and behaviour as today.

- [ ] **Step 1:** Move the code unchanged; point every importer at `app.shared`.
- [ ] **Step 2:** All three test suites pass with the Task 0 counts; `ruff check`.
- [ ] **Step 3:** Commit.

### Task 2: Models, ports and the import boundary

**Files:** Create `marketdata/core/__init__.py`, `marketdata/core/models.py`, `marketdata/core/ports.py`, `marketdata/errors.py`. Test `tests/marketdata/test_boundary.py`, `tests/marketdata/test_models.py`.

**Interfaces:**
- Produces in `models.py`: `Kind = Literal["equity","index","future","option"]`; frozen dataclasses `Instrument(symbol, kind, segment="CM", isin=None, series=None, name=None, listed=None, delisted=None, underlying=None, expiry=None, strike=None, option_type=None, lot_size=None, tick_size=None)`; `Action(symbol, ex_date, kind: Literal["split","bonus","dividend"], ratio: float | None, amount: float | None, source: str)` (a split/bonus `ratio` is old shares → new shares, e.g. 1:5 split is 5.0); `SourceLimits(calls_per_second, min_gap_seconds=0.0, rows_per_call=None, history_start="2007-09-17", hourly_budget=None)`. Frame schemas as column tuples: `BAR_COLS = ("symbol","date","open","high","low","close","prev_close","volume","value","open_interest")`, `CAP_COLS = ("symbol","date","market_cap")`, `SURV_COLS = ("date","list","symbol","stage")`, `TRI_COLS = ("index","date","value")`. Dates are ISO text everywhere.
- Produces in `ports.py` (Protocols, each with `name: str`, `limits: SourceLimits`, `credentials: tuple[str, ...]`): `DailyBars.bars(day: str, symbols: list[str] | None) -> DataFrame[BAR_COLS]` and `DailyBars.history(symbol: str, start: str, end: str) -> DataFrame[BAR_COLS]` with `whole_market: bool` saying which one is cheap; `IndexBars.index_bars(name: str, start: str, end: str)`; `CorporateActions.actions(start: str, end: str, symbols: list[str] | None) -> list[Action]`; `Instruments.instruments(as_of: str) -> list[Instrument]`; `MarketCaps.caps(day: str)`; `Holidays.holidays(year: int) -> dict[str, str]` (date → "holiday"|"special"); `Surveillance.lists(day: str)`; `TotalReturn.tri(name: str, start: str, end: str)`. Later ports (`ContractMaster`, `SettlementPrices`) are not written now.
- Produces in `errors.py`: `MarketDataError`, `SourceError(source, reason)`, `RateLimited(SourceError)`, `NotPublished(SourceError)` (the day's file isn't out yet), `Busy`, `Stale(missing_sessions: list[str])`.

- [ ] **Step 1: Write the failing tests**
  - `test_core_imports_nothing_from_repo`: walk `marketdata/core/*.py` with `ast`; every top-level import is stdlib, `pandas`, `numpy` or `marketdata.core`.
  - `test_package_imports_nothing_from_app`: no file under `marketdata/` imports `app`, `backtest` or `hpo`.
  - `test_action_ratio_must_be_positive`: `Action(..., kind="split", ratio=0)` raises `ValueError`; a dividend needs `amount > 0` and `ratio is None`.
  - `test_option_needs_contract_terms`: `Instrument("NIFTY25DEC24000CE", kind="option")` without underlying, expiry, strike and option type raises `ValueError`.
- [ ] **Step 2:** `uv run --project marketdata pytest -c marketdata/pyproject.toml tests/marketdata -q` fails.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Tests pass; `ruff check marketdata tests/marketdata`.
- [ ] **Step 5:** Commit.

### Task 3: Calendar

**Files:** Create `marketdata/core/calendar.py`. Test `tests/marketdata/test_calendar.py` (port the cases of `tests/app/test_market_core.py` that cover `app/market/tradingcal.py`).

**Interfaces:**
- Produces: `Calendar(days: dict[str, str])` (date → "trading"|"holiday"|"special"; weekends not listed are closed) with the methods of today's `app.market.tradingcal.Calendar` and the same results: `is_trading_day(day) -> bool`, `days(start, end) -> list[date]`, `last_final_session(now: datetime, final_after: str = "20:00") -> date`, `live_rebalance_date(today) -> date | None`, `execution_date(rebalance) -> date`; module functions `rebalance_dates(index)`, `scheduled(day, schedule)`; plus `sessions_between(after: str, through: str) -> list[str]` (exclusive, inclusive) used by catch-up.

- [ ] **Step 1: Write the failing tests:** the ported cases; `test_last_final_session_before_cutoff` (`2026-12-14 19:59 IST` gives 2026-12-11 when the 12th and 13th are a weekend, `20:00` gives 2026-12-14); `test_now_in_utc_converted` (`2026-12-14 14:45 UTC` equals 20:15 IST and gives 2026-12-14); `test_special_saturday_session` (a "special" Saturday is a trading day and appears in `sessions_between`).
- [ ] **Step 2:** Run; fail.
- [ ] **Step 3:** Implement; a naive `now` is refused with `ValueError` (callers pass aware datetimes).
- [ ] **Step 4:** Pass; ruff.
- [ ] **Step 5:** Commit.

### Task 4: Adjustment

**Files:** Create `marketdata/core/adjust.py`. Test `tests/marketdata/test_adjust.py`.

**Interfaces:**
- Produces: `factors(dates: Sequence[str], closes: ndarray, actions: list[Action], mode: Literal["raw","splits","total"]) -> ndarray` (multiplier per row; the newest row is 1.0); `adjust_frame(bars: DataFrame, actions: list[Action], mode) -> DataFrame` (prices × factor, volume ÷ split part of factor); `implied_actions(bars: DataFrame, tol: float = 0.005) -> list[Action]` (from `prev_close / previous close` on each date: a ratio within `tol` of a whole-number split or bonus ratio from `NICE_RATIOS` is a split/bonus, a smaller drop matching a dividend is not inferred; source `"nse_prev_close"`); `confirm(actions, implied, tol) -> tuple[list[Action], list[str]]` (confirmed actions, text of each disagreement).
- Algorithm (the spec's standard back-adjustment): walk ex-dates newest first; a split/bonus with ratio r multiplies every earlier row by 1/r (and volume by r); a dividend d multiplies every earlier row by (1 − d / close on the day before the ex-date); `"splits"` applies only splits/bonuses, `"total"` both. Vectorised with a cumulative product over the ex-date positions.

- **Amendment (14 Dec, after Task 4's first pass):** the old `backtest/adjust.py` records a real-data check where NSE's bhavcopy `PREVCLOSE` was NOT adjusted on 171 of 171 split ex-dates, which contradicts spec 6.6. Until `verify` measures it on Beast, the module must work either way: (a) `confirm` reports a disagreement only when both sides show an event for the same symbol and ex-date with different ratios, or when `prev_close` shows a split no source has (that implied action is then added, since the exchange's own factor is authoritative); a source split that `prev_close` does not show passes without a note; (b) new `tape_actions(bars: DataFrame, rules: dict | None = None) -> tuple[list[Action], list[str]]` ports `backtest.adjust.events` (split, reverse, move, unresolved, pending; same `DEFAULTS`) and returns split actions with source `"tape"` plus one note per unresolved break; `NseFiles` (Task 10) offers `implied_actions` then `tape_actions` as its `CorporateActions`, so a dead name no other source covers is still adjusted and Task 5 does not reject its split day; (c) `verify` (Task 15) reports how many source splits `prev_close` shows; (d) Task 13 `frame_compat` rounds `Volume` to int64 as the old adjuster did; Task 17 decides whether the PIT loader still cuts series at unresolved breaks.

- [ ] **Step 1: Write the failing tests**
  - `test_split_back_adjusts`: closes `[100, 100, 20, 20]` with a 1:5 split on day 3 give splits-mode closes `[20, 20, 20, 20]` and volumes ×5 before the split.
  - `test_dividend_total_only`: close 100 before a ₹2 ex-date: `"splits"` leaves 100, `"total"` gives 98.0.
  - `test_raw_is_identity`.
  - `test_implied_from_prev_close`: an ex-date row with `prev_close` 20 after a close of 100 yields one split with ratio 5.0; a 0.3% move yields none.
  - `test_confirm_reports_disagreement`: a Yahoo split of 4.0 against an implied 5.0 is reported, not confirmed.
  - `test_matches_old_adjuster`: on the fixture `tests/backtest/` uses for `backtest/adjust.py`, `implied_actions` finds the same events as `backtest.adjust.events`.
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Pass; ruff. **Step 5:** Commit.

### Task 5: Validation

**Files:** Create `marketdata/core/validate.py`. Test `tests/marketdata/test_validate.py`.

**Interfaces:**
- Produces: `Rejection(symbol, date, rule, detail)`; `check_bars(rows: DataFrame, previous: DataFrame, actions: list[Action], rules: dict) -> tuple[DataFrame, list[Rejection]]`; `check_day(rows, rules) -> list[Rejection]` (whole-day checks). Rules come from `config.json` `quality`: `minStocksPerDay` 1000, `maxJumpWithoutAction` 0.35, `rejectShareRollback` 0.20 (today's value).
- Row rules: `low <= min(open, close) <= max(open, close) <= high`; prices > 0; volume ≥ 0; no duplicate (symbol, date); a close-to-close move above `maxJumpWithoutAction` with no action that day is rejected (circuit limits make bigger real moves impossible without an action, except new listings, which pass). Day rule: a whole-market file with fewer than `minStocksPerDay` rows rejects the whole day.

- [ ] **Step 1: Failing tests:** one per rule, and `test_bad_rows_rejected_good_rows_kept` (one bad row among 3 keeps 2), `test_short_day_rejected_whole`, `test_jump_with_split_passes`, `test_new_listing_jump_passes`.
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 6: Universe and symbol links

**Files:** Create `marketdata/core/universe.py`, `marketdata/core/links.py`. Test `tests/marketdata/test_universe.py`, `tests/marketdata/test_links.py` (port the cases of `tests/backtest/test_pituniverse.py` and the link cases of `tests/backtest/test_universe.py`).

**Interfaces:**
- Produces in `universe.py`: `live_buckets(caps: DataFrame, instruments: DataFrame, as_of: str, rules: dict) -> dict[str, list[str]]` (`rules` is the app's `filter` block: `minInceptionDays`, `capBuckets` with `name`, `minMarketCap`, `topN`; highest threshold first; same result as `app/metadata/filter.py` today); `pit_membership(values: DataFrame, sizes: dict[str, int], window: int, min_obs: int, exclude: str | None) -> Membership` with `Membership.at(as_of) -> dict[str, set[str]]` and `hash_bytes()`; same ranks as `backtest/pituniverse.py` today.
- Produces in `links.py`: `isin_links(rows) -> DataFrame`, `combine(*tables)`, `resolve(links) -> dict[str, str]` (old symbol → newest symbol); same results as `backtest/links.py`.

- [ ] **Step 1:** Port the tests; add `test_live_buckets_matches_filter` (the `tests/app/test_metadata.py` filter fixture gives the same bucket files' symbols).
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 7: DuckDB store

**Files:** Create `marketdata/storage/__init__.py`, `marketdata/storage/schema.sql`, `marketdata/storage/migrations.py`, `marketdata/storage/lock.py`, `marketdata/storage/duckdb_store.py`. Test `tests/marketdata/test_store.py`, `tests/marketdata/test_lock.py`.

**Interfaces:**
- Produces in `schema.sql`: the spec's tables (section 6.5) with `instrument_id BIGINT`; `instruments` gains nothing beyond the spec; `bars` and `actions` also carry `first_seen DATE`; a `meta(key, value)` table holds `schema_version`. Primary keys as the spec's Key column.
- Produces in `lock.py`: `WriterLock(home: Path, stale_after_hours: float)` context manager, a lock file created with `os.O_CREAT | os.O_EXCL` holding PID, host and start time; reclaimed when the PID is dead on this host or the file is older than `stale_after_hours`; raises `Busy` otherwise. No `fcntl` (Beast is Windows).
- Produces in `duckdb_store.py`: `Store.open(home: Path, read_only: bool = True, wait_seconds: float = 120) -> Store`; `Store.write(day: str | None, run_id: int) -> ContextManager[Writer]` (one transaction; rollback on any exception); `Writer.upsert_bars(df)`, `upsert_actions(list[Action], first_seen)`, `upsert_instruments(list[Instrument]) -> dict[str, int]` (symbol → id, reusing ids through `symbol_links`), `add_links(df)`, `upsert_caps(df)`, `set_calendar(dict)`, `upsert_surveillance(df)`, `upsert_tri(df)`, `log_call(...)`, `log_issue(...)`; reads `bars(ids, start, end, as_of=None) -> DataFrame`, `actions(ids, start, end, as_of=None) -> list[Action]`, `instruments(kind, as_of)`, `caps(as_of)`, `calendar()`, `surveillance(as_of)`, `tri(name, start, end)`, `last_session(dataset: str) -> str | None`, `runs(limit)`, `issues(since)`; `migrate()` applies numbered migrations in `migrations.py` inside one transaction.
- Reads go through `con.sql(...).fetch_arrow_table().to_pandas()` (measured 0.14 s for a full load against 1.08 s with `.df()`).
- `as_of` cut: bars with `date <= as_of`; actions with `ex_date <= as_of and first_seen <= as_of`.

- [ ] **Step 1: Failing tests**
  - `test_write_is_all_or_nothing`: an exception raised after `upsert_bars` inside `write()` leaves no rows.
  - `test_upsert_replaces_same_key`: writing a bar twice keeps one row with the newer values and source.
  - `test_rename_keeps_one_id`: `OLDNAME` and, after a link row, `NEWNAME` resolve to the same `instrument_id`; bars of both read as one series.
  - `test_as_of_hides_late_action`: an action with ex-date 2020-01-10 and `first_seen` 2020-02-01 is invisible as of 2020-01-20 and visible as of 2020-02-01.
  - `test_reader_waits_then_reads_committed`: a reader opened while a writer holds the lock waits, then sees the committed rows (threads, `wait_seconds=2`).
  - `test_lock_busy_and_stale` (`test_lock.py`): a second `WriterLock` raises `Busy`; a lock file naming a dead PID is reclaimed; one older than `stale_after_hours` is reclaimed.
  - `test_migrate_from_empty_and_idempotent`: `migrate()` twice leaves `schema_version` at the newest number.
  - `test_option_rows_fit`: an option instrument and its bars with `open_interest` store and read back with no schema change.
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 8: Rate limits, retries and the HTTP client

**Files:** Create `marketdata/services/ratelimit.py`, `marketdata/providers/http.py`. Test `tests/marketdata/test_ratelimit.py`, `tests/marketdata/test_http.py`.

**Interfaces:**
- Produces in `ratelimit.py`: `TokenBucket(limits: SourceLimits, clock=time.monotonic, sleep=None)` with `take()`; `Breaker(trip_after: int = 5)` with `record(ok: bool, rate_limited: bool)`, `open: bool`; `retry(call, attempts: int = 3, backoff=(2, 4, 8), jitter: float = 0.25, sleep=None)` retrying `SourceError` but not `NotPublished`; when `sleep is None` use `time.sleep` resolved at call time (the default bound at definition time made a test sleep for real).
- Produces in `http.py`: `HttpClient(source: str, bucket, breaker, recorder, headers: dict, timeout: float = 30)` with `get(url, params=None) -> bytes` and `post_json(url, body, headers) -> dict`; NSE hosts get a browser user agent and a cookie warm-up on `homeUrl` only when a 401/403 asks for it (the NSE home page itself returns 403, so it is never required); every call goes to `recorder` as (source, url without query secrets, status, bytes, seconds, outcome). Header values whose name contains `auth`, `key`, `token` or `password` are never recorded or logged.

- [ ] **Step 1: Failing tests:** `test_bucket_spacing` (fake clock: 3 calls/s with 0.4 s floor gives gaps ≥ 0.4 s); `test_hourly_budget_blocks`; `test_breaker_trips_after_five_rate_limits`; `test_retry_backoff_and_not_published`; `test_recorder_redacts_secrets` (an `Authorization` header and an `api_key` query value never reach the recorder text).
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 9: Routing and failover

**Files:** Create `marketdata/services/routing.py`, `marketdata/services/agreement.py`. Test `tests/marketdata/test_routing.py`, `tests/marketdata/test_agreement.py`.

**Interfaces:**
- Consumes: the ports (Task 2), `Breaker` (Task 8), `validate` (Task 5).
- Produces in `routing.py`: `Router(registry: dict[str, object], order: dict[str, list[str]])` built from config `sources.<dataset>.order`; `Router.fetch_day_bars(day, symbols) -> tuple[DataFrame, list[Rejection], dict[str, str]]` asks sources in order, each for the symbols still missing (a whole-market source once per day, a per-stock source per symbol), skips a source whose breaker is open or whose `history_start` is after `day`, validates each batch before accepting it, and returns rows, rejections and symbol → source used; the same pattern for every other data set: `fetch(dataset, *args)`. A port missing from a source is skipped by `isinstance` against the Protocol, never by name.
- Produces in `agreement.py`: `compare(a: DataFrame, b: DataFrame, price_tol=0.005, volume_tol=0.05) -> AgreementReport` (matched count, mismatches with columns, share agreeing); used by the daily sample check (config `sampleCheck.stocks` = 25 random stocks a day against the next source in order) and by `verify`.

- [ ] **Step 1: Failing tests**
  - `test_main_fails_backup_fills`: main raises `SourceError`; the backup's rows land with `source` = backup.
  - `test_missing_symbols_asked_of_next`: main returns 1,995 of 2,000; only the 5 missing go to the backup.
  - `test_missing_everywhere_is_issue_not_price`: a symbol absent from all sources yields a rejection `missing_all_sources` and no row.
  - `test_open_breaker_skipped`: after 5 rate limits the main is not called again in the run.
  - `test_main_off_in_config`: an order without the main completes from the backup (acceptance 4).
  - `test_history_start_respected`: a source with `history_start` 2010-01-01 is not asked for 2008.
  - `test_agreement_tolerances`: 0.4% close difference agrees, 0.6% doesn't; 4% volume difference agrees, 6% doesn't.
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 10: NSE providers (archive files and site)

**Files:** Create `marketdata/providers/nse_files.py`, `marketdata/providers/nse_site.py`. Test `tests/marketdata/test_nse_files.py`, `tests/marketdata/test_nse_site.py`, `tests/marketdata/contract.py` (shared port contract tests), fixtures under `tests/marketdata/fixtures/nse/` (build them from the repo's existing bhavcopy and API fixtures in `tests/backtest/` and `tests/app/fixtures/`; record new ones on Beast at Task 20 if a format turns out different).

**Interfaces:**
- Produces in `nse_files.py`: `NseFiles(http, cache_dir: Path | None, local_dirs: list[Path])` implementing `DailyBars` (whole market), `IndexBars` (NSE indices from `ind_close_all_{ddmmyyyy}.csv`), `CorporateActions` (implied from `prev_close`), `Instruments` (symbol, series, ISIN from the day's file). URLs: UDiFF `BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip` from 2024-07-08; legacy `/content/historical/EQUITIES/{yyyy}/{MON}/cm{dd}{MON}{yyyy}bhav.csv.zip` before. Series kept: EQ, BE, BZ. `local_dirs` (Beast's `backtest/data/` bhavcopy cache) are read before the network. A 404 on a calendar trading day before 20:00 IST + 2 h raises `NotPublished`.
- Produces in `nse_site.py`: `NseSite(http)` implementing `Instruments` (EQUITY_L.csv: listing dates, names), `MarketCaps` (the daily mcap file found through the daily-reports API, as `app/metadata/data_source.py` does), `Holidays` (holiday-master API), `Surveillance` (ASM and GSM APIs, `sec_list.csv` price bands, `series_change.csv`, as `risk.json` `surveillance.sources` lists today), `CorporateActions` (the corporate-actions API: dividends and splits with ex-dates).
- `tests/marketdata/contract.py`: `def check_<port>(source)` functions every provider test calls for each port it claims: returns the declared columns, ISO dates, no duplicate keys, dates inside the asked range, `limits` and `credentials` set.

- [ ] **Step 1: Failing tests:** contract checks for every port each class claims; `test_both_bhav_formats_same_columns`; `test_series_filter`; `test_local_cache_read_first` (no HTTP call when the file is in `local_dirs`); `test_not_published_before_cutoff`; `test_implied_split_from_fixture`; `test_holidays_special_session`; `test_surveillance_columns`.
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 11: SmartAPI, Yahoo and niftyindices providers

**Files:** Create `marketdata/providers/smartapi.py`, `marketdata/providers/yahoo.py`, `marketdata/providers/niftyindices.py`. Tests `tests/marketdata/test_smartapi.py`, `tests/marketdata/test_yahoo.py`, `tests/marketdata/test_niftyindices.py`, fixtures under `tests/marketdata/fixtures/{smartapi,yahoo,niftyindices}/`.

**Interfaces:**
- Produces in `smartapi.py`: `SmartApi(http, env: Mapping[str, str] = os.environ, clock=time.time)` implementing `DailyBars` (per stock, `getCandleData` `ONE_DAY`, chunks of 400 days, raw prices), `IndexBars` (Nifty 50 token 99926000 and the others from the scrip master's `AMXIDX` rows), `Instruments` (scrip master `OpenAPIScripMaster.json`: symbol, token, lot and tick size, exchange segment). Login `loginByPassword` with client code, `password` = MPIN and an RFC 6238 TOTP computed in code from `ANGEL_TOTP_SECRET` (stdlib `hmac`, `hashlib`, `base64`, 30 s step, 6 digits); logout at close. Missing env vars raise `SourceError("smartapi", "credentials not set: ANGEL_API_KEY, ...")` naming only the variable names. Rate-limit codes `AB1021`, `AB1004` and the text "exceeding access rate" raise `RateLimited`. Only these endpoints exist in the class.
- Produces in `yahoo.py`: `Yahoo(download=yfinance.download)` implementing `DailyBars` (per stock with `auto_adjust=False`, raw `Close`; batches of 50), `IndexBars` (`^NSEI`, `^NSEBANK`, `^BSESN`), `CorporateActions` (dividends and splits). Symbols map `X` → `X.NS`.
- Produces in `niftyindices.py`: `NiftyIndices(http)` implementing `TotalReturn` for Nifty 50 TRI; `import_tri_csv(path) -> DataFrame[TRI_COLS]` reading today's hand-downloaded CSV format (as `backtest/prep.py read_benchmark`).

- [ ] **Step 1: Failing tests:** contract checks per claimed port; `test_totp_rfc6238_vector` (RFC 6238 SHA-1 test vector, secret `12345678901234567890` at T = 59 gives `94287082`'s last 6 digits `287082`); `test_missing_credentials_names_vars_only`; `test_rate_limit_codes`; `test_no_order_endpoints` (no attribute or URL in the module matches `order|gtt|portfolio|holding`); `test_candles_chunked_400_days`; `test_yahoo_raw_close_used`; `test_tri_csv_import_matches_old`.
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 12: Daily update and backfill

**Files:** Create `marketdata/services/update.py`, `marketdata/services/backfill.py`, `marketdata/config.py`, `marketdata/config.json`. Test `tests/marketdata/test_update.py`, `tests/marketdata/test_backfill.py`, `tests/marketdata/fakes.py` (a fake market: 40 stocks, 2 indices, a split, a dividend, a rename, a holiday, a special Saturday, and fake sources that serve it through the ports with injectable failures).

**Interfaces:**
- Produces in `config.py`: `load_config(path: Path | None = None) -> dict` (the packaged `config.json`, overlaid by `MARKETDATA_CONFIG` if set; refuses unknown keys); `home(cfg) -> Path` (rule in Global Constraints); `build_sources(cfg, env) -> dict[str, object]`.
- Produces in `update.py`: `run_update(cfg, now: datetime, sources=None, store=None) -> RunResult(status: Literal["ok","partial","failed","busy","behind"], sessions: list[str], gaps: list[str], exit_code: int)`. Steps in the spec's order (6.8); each step commits on its own; sessions to fetch are `calendar.sessions_between(store.last_session(dataset), newest_final_session)` per dataset; day-only lists (surveillance, market caps) missed on earlier days are written as `issues` rows of kind `gap`; after the bars step, `sampleCheck.stocks` random stocks are fetched from the next source in order and compared (Task 9 `compare`), and disagreements become `issues` rows of kind `drift`; the health summary lists caught-up days, gaps and drift; mail as today when `mail` is set (SMTP from `SMTP_USER` / `SMTP_PASSWORD`).
- Produces in `backfill.py`: `run_backfill(cfg, start: str = "2007-09-17", end: str | None = None, sources=None, store=None) -> RunResult`; whole-market sources by day, per-stock sources by stock; resumable from `last_session`; then rebuilds symbol links and the `pit` membership inputs from stored bars.

- [ ] **Step 1: Failing tests**
  - `test_update_twice_second_does_nothing` (second run: status ok, zero calls to fake sources for bars).
  - `test_week_offline_caught_up_in_one_run` (acceptance 5): store left 5 sessions behind; one run stores all 5; `gaps` lists the 4 surveillance days it could not recover.
  - `test_before_cutoff_fetches_yesterday` and `test_after_midnight` (IST and UTC `now`).
  - `test_killed_mid_run_then_rerun`: a fake source raises `KeyboardInterrupt` on day 3 of 5; days 1–2 committed, no day 3 rows, lock reclaimed; the rerun stores days 3–5.
  - `test_busy_exit_2`: another writer holds the lock; exit code 2, nothing written.
  - `test_failed_step_keeps_earlier_steps`: the index step fails; bars committed; status partial; exit 1.
  - `test_backfill_resumes`: stopped after 100 days, the second call starts at day 101.
  - `test_special_saturday_fetched`.
  - `test_drift_logged`: the backup disagrees by 2% on one sampled stock; one `drift` issue, the main's row kept.
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 13: Read API

**Files:** Create `marketdata/api.py`. Test `tests/marketdata/test_api.py`.

**Interfaces:**
- Consumes: `Store` (Task 7), `adjust` (Task 4), `universe` (Task 6), `Calendar` (Task 3), `run_update` (Task 12).
- Produces: `MarketData.open(home: Path | None = None, cfg: dict | None = None) -> MarketData` (read-only); `as_of(t: str) -> MarketData` (a view cut at `t`); `calendar() -> Calendar`; `bars(symbols, start, end, adjust="splits") -> DataFrame` (long: `symbol, date, open, high, low, close, volume, value, source`); `frame_compat(symbol, start, end) -> DataFrame` (today's `COLS`: `Close` splits-adjusted, `AdjClose` total-adjusted, `Volume` splits-adjusted); `panel(field, symbols, start, end, adjust="splits") -> DataFrame` (date × symbol); `index(name, start, end)`; `tri(name, start, end)`; `instruments(kind="equity", underlying=None, expiry=None)`; `actions(symbols, start, end, basis: Literal["raw","splits"] = "raw") -> DataFrame` (dividends in the asked basis, so the backtest's `Dividends` keeps working on split-adjusted holdings); `universe(kind: Literal["live","pit"], rules: dict) -> dict[str, list[str]]` (as of the view's date); `surveillance()`; `status() -> Status(newest_stored: dict[str, str], newest_final: str, behind: list[str], gaps: list[str], sources: dict[str, dict], chosen: bool, last_run: dict)`; `require_fresh(now, catch_up: bool) -> None` (the freshness guard: runs the update when `catch_up`, else raises `Stale` naming the missing sessions). Adjusted series are cached per (symbol, as-of, mode) with `functools.lru_cache` bounded at 4,096 entries.

- [ ] **Step 1: Failing tests:** `test_as_of_never_sees_future` (no row, action, cap or list after `t` in any method of `as_of(t)`); `test_frame_compat_columns_and_values` (fake split and dividend: `Close` and `AdjClose` equal hand-computed values); `test_panel_shape`; `test_universe_live_and_pit`; `test_require_fresh_raises_with_days`; `test_full_load_under_a_second` (8.6 million synthetic rows written once into a temp store, `panel("close", all, 2008, 2026)` under 1.0 s; marked `slow`, skipped unless `MARKETDATA_SLOW=1`).
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 14: CLI, `check`, `status` and the scheduler helper

**Files:** Create `marketdata/__main__.py`, `marketdata/cli.py`, `marketdata/services/schedule.py`. Test `tests/marketdata/test_cli.py`, `tests/marketdata/test_schedule.py`.

**Interfaces:**
- Produces: `main(argv) -> int` with commands `update`, `backfill [--from] [--to]`, `check` (exit 0 when fresh and the last run was ok or partial; 3 when behind), `status [--json]`, `verify` (Task 15), `import-tri <csv>`, `schedule --install | --show | --remove`.
- Produces in `schedule.py`: `task_xml(python_cmd: list[str], repo: Path, at: str = "20:30") -> str` (Task Scheduler XML: daily trigger at 20:30 IST, boot trigger, logon trigger; `StartWhenAvailable` true, `WakeToRun` true, `LogonType` S4U (runs whether or not the user is logged on, no stored password), `RestartOnFailure` interval PT30M count 6, `MultipleInstancesPolicy` IgnoreNew, `ExecutionTimeLimit` PT4H); `install(xml)` runs `schtasks /Create /TN "MarketData Update" /XML <file> /F`; `show()` runs `schtasks /Query /TN "MarketData Update" /V /FO LIST`; `remove()`. On a non-Windows host each prints the XML or a clear "Windows only" message and returns 1. The command the task runs: `uv run --project <repo>\marketdata python -m marketdata update`.

- [ ] **Step 1: Failing tests:** `test_check_exit_codes`; `test_status_marks_unchosen_order`; `test_task_xml_settings` (parse the XML: three triggers, the six settings above, the exact command); `test_install_calls_schtasks` (fake runner records the argv; no real `schtasks`).
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 15: `verify`: the source test inside the module

**Files:** Create `marketdata/services/compare.py`. Test `tests/marketdata/test_compare.py`. Port the measurements of the build's study script (`/home/claude/study/source_study.py`, kept outside the repo) onto the real providers.

**Interfaces:**
- Produces: `run_compare(cfg, sources: list[str], years: int = 2, limit: int | None = None, stress: bool = False, out: Path) -> Path` writing `summary.md`, `results.json`, `requests.csv`, `mismatches.csv` under `out` (default `<home>/verify/<timestamp>`). Measures per source: calls, seconds, rows a second, rate-limit hits, retries, errors; quality (rule rejections from Task 5); agreement on overlapping stock-days (Task 9 `compare`); corporate actions found and agreeing (splits and dividends against NSE's implied actions); Sensex availability (SmartAPI, Yahoo); depth (earliest date served); `--stress` steps the call rate up until rate limits appear. `summary.md` ends with a suggested order per data set and the numbers behind it, for Deba to accept or change.
- CLI: `python -m marketdata verify --sources nse_files,smartapi,yahoo --years 2 [--limit N] [--stress]`.

- [ ] **Step 1: Failing tests:** port the study's 22 offline tests to the new functions (fake providers); add `test_actions_agreement` and `test_sensex_row`.
- [ ] **Step 2–5:** Run, implement, pass + ruff, commit.

### Task 16: Move the app to the API

**Files:** Create `app/shared/market.py`. Modify `app/analyst/{signals,selector,regime,ledger,common}.py`, `app/risk/{common,run,evaluate,surveillance,probe}.py`, `app/strategy/{base,live_rules}.py`, their tests and `tests/app/market_helpers.py`.

**Interfaces:**
- Consumes: `MarketData` (Task 13).
- Produces in `app/shared/market.py`: `open_market() -> MarketData` (one per process); `history(md, ticker, since, asof) -> DataFrame` (today's `COLS`, through `md.as_of(asof).frame_compat`), replacing `app.risk.common.history(store, ...)`; `index_history(md, key, since, asof)`; `bucket_symbols(md, rules, asof) -> dict[str, list[str]]` (live universe with `app/config/config.json`'s `filter` block, replacing the bucket CSV files); `calendar(md) -> Calendar`. The risk run's gate on `app/data/market/status.json` becomes `md.status()`: behind → exit 3 with the missing sessions named (the freshness guard, never a silent stale run). `app/risk/surveillance.py` stops downloading and reads `md.surveillance()`; its stale-list rule uses the `gaps` from status.
- Test fixtures write a temp DuckDB store through `marketdata` (helper `tests/app/market_helpers.py: make_store(tmp_path, frames)`), not CSV and Parquet files.

- [ ] **Step 1:** Change the tests' fixtures to `make_store`; run `uv run pytest -q`; the moved modules fail.
- [ ] **Step 2:** Move each module; no file under `app/` other than `app/market` and `app/metadata` imports them afterwards (`grep` check in the step).
- [ ] **Step 3:** `uv run pytest -q` passes with the Task 0 count (tests ported, none dropped); ruff.
- [ ] **Step 4:** Commit.

### Task 17: Move the backtest and HPO to the API, and prove parity

**Files:** Create `backtest/data.py`. Modify `backtest/{run,pit,checks,parity,bench,surv_proxy,diagnose,xcheck,config,workers}.py`, `backtest/engine/{clock,feed,loop,report}.py`, `hpo/adapters/swing.py`, their tests. Test `tests/backtest/test_data.py`, `tests/backtest/test_marketdata_parity.py`.

**Interfaces:**
- Consumes: `MarketData` (Task 13).
- Produces in `backtest/data.py`: `load_pit(md, cfg, before: str | None) -> PitData` (series from `frame_compat`, index from `md.index("NIFTY 50")`, membership from `md.universe(kind="pit", ...)` with band sizes from `app/config/config.json`, links applied); `load_dividends(md, symbols, before) -> Dividends` (from `md.actions(basis="splits")`); `load_tri(md, before)`. `PitData`, `PitStore`, `Dividends` keep their classes and methods; only how they are filled changes, so the engine and `hpo/adapters/swing.py` change by one call each. `backtest/run.py` takes the data from `load_pit`. The backtest still never writes `app/` or `app/data/`.

- [ ] **Step 1: Failing tests**
  - `test_marketdata_parity` (acceptance 3, same input): build a fake raw market with a split and a dividend; write it through `marketdata`; write the hand-computed adjusted frames as the old Store files; the old `PitData.load` and the new `load_pit` give equal `data_hash()`, and a compat engine run on each gives the same `digest()`.
  - `test_holdout_cut_unchanged`: `load_pit(..., before=holdout start)` holds no row, dividend or TRI value on or after it.
  - `test_hpo_runs_on_new_data`: the HPO adapter's smoke study (2 tries, fake data) finishes.
- [ ] **Step 2:** Move; `uv run --project backtest pytest -c backtest/pyproject.toml -q` and `uv run --project hpo pytest -c hpo/pyproject.toml -q` pass with the Task 0 counts; ruff.
- [ ] **Step 3:** Commit.

### Task 18: Derivatives readiness test

**Files:** Test `tests/marketdata/test_derivatives_ready.py`.

- [ ] **Step 1:** Write `test_fake_futures_and_option_need_no_core_change` (acceptance 6): a test-only `FakeFno` source implementing a local `ContractMaster` protocol and `DailyBars`; register it in a test config; run `run_update`; `md.instruments(kind="option", underlying="NIFTY", expiry=...)` returns the contract and `md.bars` returns its bars with `open_interest`; `git diff --stat` of `marketdata/core/ports.py`, `schema.sql` and `app/` in this task is empty (checked by the reviewer).
- [ ] **Step 2:** Pass (if it can't pass without changing a port, a key or a consumer, stop and report: the design missed something). Commit.

### Task 19: Cleanup and docs

**Files:** Delete `app/metadata/`, `app/market/`, `app/config/market.json` sections that `marketdata/config.json` now owns, `app/config/nse_calendar.json` (calendar is in the store), the `paths.rawData`/`storage`/`health` and `nse`/`schedule` blocks of `app/config/config.json` (the `filter` block stays), `backtest/{bhav,pituniverse,universe,prep,adjust,links}.py`, the data parts of `backtest/dividends.py` loading, `tests/app/{test_metadata,test_market_core,test_market_data,test_market_stages,test_calendar_sync,test_stage_check}.py`, `tests/backtest/{test_bhav,test_pituniverse,test_universe,test_prep}.py`, `doc/Ticker_Data_System_TDD.md`, `doc/NSE Ticker Metadata Pipeline - TDD.docx`. Modify `Dockerfile.market` (`CMD ["python", "-m", "marketdata", "update"]`, copies `marketdata/`), `README.md`, `CLAUDE.md`, `doc/LOCAL_SETUP.md`. Create `doc/marketdata/architecture.md`, `doc/marketdata/how-to.md`.

- [ ] **Step 0:** Before deleting anything, freeze every test that compares the new code with the old code (Task 4 `test_matches_old_adjuster`, Task 6 `test_live_buckets_matches_filter` and the ported link cases, Task 11 `test_tri_csv_import_matches_old`, Task 17 `test_marketdata_parity`): run the old side once, save its output as a fixture under `tests/marketdata/fixtures/frozen/` or `tests/backtest/fixtures/frozen/`, and change the test to compare with the fixture, so it keeps passing after the old code is gone.
- [ ] **Step 1:** Delete; `grep -rn "app.market\|app.metadata\|backtest.bhav\|pituniverse\|backtest.prep" --include=*.py --include=*.md --include=*.toml --include=Dockerfile* .` returns nothing outside `docs/superpowers/`.
- [ ] **Step 2:** Docs: `architecture.md` (ports table, routing, store tables, read API, at-least-once and missed runs, derivatives path, WAF/SOLID); `how-to.md` (first fill on Beast, set `MARKETDATA_HOME`, set the four `ANGEL_*` variables in Windows user environment variables, `schedule --install`, `status`, `verify`, add a source in 5 steps, change source order); README replaces the metadata and market stage sections with one market data section and the new daily order (Ledger 16:30, MarketData 20:30 + catch-up, Signals 21:30 Fri, Run 21:45, Evaluate 22:30); CLAUDE.md gains the `marketdata` rules (core boundary, no secrets, read-only broker, `MARKETDATA_HOME` outside OneDrive).
- [ ] **Step 3:** All four test suites pass; `ruff check .`; coverage reported for `marketdata`.
- [ ] **Step 4:** Commit.

### Task 20: Final review, temp files, and the Beast checklist

- [ ] **Step 1:** Whole-branch review by a fresh reviewer, then the Ponytail review (`anthropic-skills:ponytail`); fix what they find; re-run all suites and ruff.
- [ ] **Step 2:** Remove the build's temporary files: `/tmp/osrc`, `/tmp/studyvenv`, `/home/claude/study`, `/home/claude/bench`, any `__pycache__` or temp database created by tests outside `tmp_path`; `git status` shows nothing untracked.
- [ ] **Step 3:** Remind Deba of the source test and give the exact Beast commands, in this order, each with what to send back:
  1. `git fetch` and check out the branch (after Deba's yes to push).
  2. `setx MARKETDATA_HOME C:\MarketData`; set the four `ANGEL_*` variables in Windows' user environment settings (never in chat or the repo).
  3. `uv run --project marketdata python -m marketdata verify --sources nse_files,smartapi,yahoo --years 2` (and `--stress` once); send `summary.md`.
  4. From the numbers, set the source order in config with Deba; mark it chosen.
  5. `python -m marketdata backfill --from 2007-09-17`; then `update`; then `status`.
  6. Failover: run `update` with the main source removed from the order (acceptance 4).
  7. `docker run` the risk image with `-v C:\MarketData:/marketdata:ro -e MARKETDATA_HOME=/marketdata` while an update runs (Review Focus 5); if DuckDB can't open over the bind mount, stop and bring the options to Deba.
  8. Backtest compat run on old and new data; the difference report (decision 7).
  9. `python -m marketdata schedule --install`, then `--show`.
- [ ] **Step 4:** PR into `refactor-layers` only after Deba's yes; subscribe to its activity.
