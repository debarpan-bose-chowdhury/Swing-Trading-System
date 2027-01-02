# Portfolio module: user guide

The portfolio record is the one true account of what the Angel One account holds: every fill, lot, cash movement, corporate
action, realised and unrealised P&L and the strategy's NAV, for the live account, the shadow portfolio and the backtest. The
strategy's holdings and cash come from it, and any strategy can read its read-only view to decide what to buy, sell or hold. This guide is for running it on Beast; how it is built is in
[architecture.md](architecture.md), and why it is built that way in the [decision records](adr/).

Contents: 1 What it does · 2 Where the record lives · 3 Settings · 4 First sync on Beast · 5 The daily sync · 6 Your input
files · 7 The Excel copies · 8 Check it · 9 What the sync lines mean · 10 When something is wrong · 11 For code that reads
it · 12 Exit codes

## 1. What it does

- Every evening the sync logs in to Angel One with the read-only client, records the day's fills of every instrument
  (delivery shares on NSE and BSE, intraday trades, futures and options, currency and commodities), the market data store's
  splits, bonus issues and dividends, and your cash flows, and checks the result against Angel One's holdings and positions.
- Shares bought on BSE are the same stock as on NSE. Intraday trades (`INTRADAY:<symbol>`) and contracts
  (`NFO:NIFTY30DEC2623000CE`) are always your own part's, can be sold short, and close at expiry at Angel One's last price
  as an estimate you can correct (ADR 0012).
- Every holding is recorded, in one of two parts: the **strategy** part (the strategy's book, cash, NAV and decisions) and
  your **own** part (valued and shown, never sold or sized by a strategy, and holding no cash).
- Every buy is a lot with its own date and price; a sale uses the oldest lots first (the demat rule). Strategies still see
  the running average cost and the holding's start date, as before.
- Nothing is ever changed or deleted: each change is a new event, and the state is rebuilt from the events. `python -m
  portfolio verify` proves the stored state and the event log agree, and that no row was edited by hand.
- It never places an order. The broker client has no order, GTT or portfolio-write call.

## 2. Where the record lives

One SQLite file, `portfolio.sqlite`, in a home folder outside the repository and outside OneDrive (the record refuses a
home inside either). The home is, in order: the `PORTFOLIO_HOME` environment variable; the `home` key of the settings;
else `C:\Portfolio` on Windows (`~/.portfolio` elsewhere).

```
C:\Portfolio\
  portfolio.sqlite       the record (events, runs, snapshots); never edit it by hand
  writer.lock            held while a sync, live run or export writes
  backups\               portfolio_<date>.sqlite after each sync (backupRetentionDays kept, the newest always)
  exports\               the Excel copies (section 7)
  inputs\                notes.csv, moves.csv, corrections.csv (section 6)
  snapshots\             Angel One's raw replies per day (snapshotRetentionDays kept, the newest of each kind always)
  logs\                  portfolio_<command>_<date>.log for sync and export
```

To use another folder, set it once for your user in cmd and open a new window:

```
setx PORTFOLIO_HOME D:\Portfolio
```

## 3. Settings

`portfolio/config.json` holds the defaults. To change a value, write only that key in a file of your own and point
`PORTFOLIO_CONFIG` at it; an unknown key is refused by name, and a broker value of the wrong type too.

| Key | Default | Meaning |
|---|---|---|
| `home` | null | The record's folder (section 2) |
| `seedFile` | null: `seed_positions.csv` in the home | Holdings you had before the record started; read on the first sync only. Your own money data, so it lives outside the repository |
| `cashFlowsFile` | null: `cash_flows.csv` in the home | Opening cash, deposits and withdrawals (outside the repository, like the seed) |
| `costsFile` | `portfolio/config/costs.json` | The cost model (its `costs` block; the backtest and the Engine ask `portfolio.api.cost_model` for it) NSE delivery charges come from, and the brokerage, SEBI, GST and DP every segment uses |
| `segmentCosts` | Angel One's rates of 22 Dec 2026 | What differs for BSE delivery, intraday, futures, options, currency and commodities: exchange charge by exchange, STT or CTT, stamp duty, IPFT, and brokerage `equity` (the costs block's percentage model) or `flat` (₹20 an order). Every rate is a fraction of turnover, at most 0.01 (1%), so a rate typed in percent is refused. Update `asOf` when you change them |
| `ignoreSymbols` | [] | Tickers always routed to your own part, in capitals |
| `observedQtyFields` | ["quantity"] | Which holdings fields count as held shares |
| `snapshotRetentionDays`, `backupRetentionDays` | 90, 30 | How long raw replies and backups are kept |
| `actionGraceDays` | 10 | Calendar days a split or bonus may take to reach Angel One or the store before the sync acts (section 9) |
| `syncAfter` | "15:45" | The scheduled sync does nothing before this time (IST): the day's tradebook is not final before the close, so a time before 15:30 is refused |
| `mail` | placeholders, no recipients | Where the sync's digest goes: `smtpHost`, `smtpPort`, `sender`, `recipients` (set them in your overlay; `SMTP_USER` and `SMTP_PASSWORD` come from the environment) |
| `broker` | Angel One settings | Timeouts, retries (`maxRetries` at most 10), log-in tries (`loginAttempts` at most 5: Angel One locks a log-in that keeps failing), call gap and client IP fields; never secrets |

A relative path is read from the repository folder. A file the settings name must be inside the repository, the record's
home or the folder of your `PORTFOLIO_CONFIG` file; anywhere else is refused by name. Secrets are never in the settings: the `ANGEL_*` values come from the
environment or the market data module's credentials file (the one `MARKETDATA_CREDENTIALS` names, else
`marketdata/credentials.env`): the same account and the same file.

## 4. First sync on Beast

The record starts fresh: nothing is imported from the old `app/data/analyst/ledger` files, and the live run's own history
starts again with it.

1. Pull the branch and update the environments, in the repository folder (the portfolio has its own, ADR 0011; the app's
   still imports it):
   ```
   git pull
   uv sync --frozen
   uv sync --frozen --project portfolio
   ```
2. Fill `seed_positions.csv` in the home (`PORTFOLIO_HOME`) with what you held before today (`ticker,qty,entry_date,entry_price`, from contract
   notes) and add a `part` column with `own` on the rows that are yours and not the strategy's (default `strategy`). The ticker is the
   NSE symbol as it is today, in capitals (`TCS`, `M&M`, `BAJAJ-AUTO`; Angel One's `TCS-EQ` works too). The record can't take a seed
   back, so the first sync refuses the file, naming the row, and books nothing when the market data store does not know a strategy
   share or has no price of it in the last month (`HDFC`, merged away in 2023; put a suspended share in the `own` part), or when `entry_price` is more than twice, or less than half, every price since `entry_date` (your first buy). It books
   and names a date with no trading session (`SEED_DATE`) and an own share the store does not know (`SEED_UNKNOWN`). A holding
   left out comes in as UNSEEDED in your own part at Angel One's average price; move it later if it is the strategy's
   (section 6).
3. Put one `OPENING` row in `cash_flows.csv` in the home: the strategy's cash on the first day.
4. If an old risk history exists, move the folders `app\data\risk\state` and `app\data\risk\shadow` out of the risk folder (the
   live run refuses to start while an old `ladder_state.json` from before the record is there). Old `nav_actual.csv` and `nav_shadow.csv` files are no
   longer read: the NAV history is the record's.
5. Check the inputs (no network, no writes), then confirm the broker's field names against your account (it logs in, lists
   each read endpoint's field names and types, never values, and names any field the sync relies on that is missing; it writes
   nothing):
   ```
   portfolio\.venv\Scripts\python.exe -m portfolio check
   portfolio\.venv\Scripts\python.exe -m portfolio probe
   ```
6. Run the first sync, then read the record back:
   ```
   portfolio\.venv\Scripts\python.exe -m portfolio sync
   portfolio\.venv\Scripts\python.exe -m portfolio status
   portfolio\.venv\Scripts\python.exe -m portfolio verify
   ```
   `status` should show both parts with as many holdings as Angel One shows (`status --json` lists each ticker's quantity, to
   compare with Angel One's), and `verify` should say the record verifies.
7. Schedule the daily sync (section 5) and, if the old Ledger task is still in Task Scheduler, delete it.

## 5. The daily sync

The sync schedules itself, as the market data update does (ADR 0010). Install the task once, in cmd opened as administrator
in the repository folder:

```
portfolio\.venv\Scripts\python.exe -m portfolio schedule --install
portfolio\.venv\Scripts\python.exe -m portfolio schedule --show
```

The task "Portfolio Sync" runs daily at 16:30 IST and every 30 minutes until 23:30, once more at 23:58, at start-up and at
log-on; a start missed while the PC was off runs as soon as it is back. The 23:58 run looks at the tradebook even after a good
sync and records any trade made since, such as an MCX trade after 23:30. So the day is synced if the PC is on at any point that evening. `--at 17:00`
moves the start; `schedule --remove` deletes the task. The old Ledger stage is gone: delete its task in Task Scheduler
(`schtasks /Delete /TN "<its name>"`).

The task runs the portfolio's own environment, `portfolio\.venv` (ADR 0011), so make it first with
`uv sync --frozen --project portfolio`; `schedule --install` refuses until it exists. A task you installed before this change
still runs the repository's `.venv` and keeps working, but install it again once `portfolio\.venv` exists so it runs the
portfolio's own.

The task runs `python -m portfolio sync --scheduled`, which exits 0 before `syncAfter` (15:45), on a non-trading day, on a day
already synced, and when busy or not ready (the next trigger tries again), so Task Scheduler's result is 1 only for a real
failure. After a sync that ran it mails its lines to the config's `mail` block; a retry that ends with the same status and
lines (a failure or a partial day that has not changed) is not mailed again. You can also run it by hand:

```
portfolio\.venv\Scripts\python.exe -m portfolio sync
portfolio\.venv\Scripts\python.exe -m portfolio sync --force
```

`--force` syncs a day again; nothing is added twice. The live run waits for a good sync of its day: it is a gate (exit 3,
retried) until the sync for that day is ok or partial.

## 6. Your input files

Each new row becomes one event, once. Rows already read must stay as they are: a changed or removed row is refused by
name, so add a new row instead. A bad number, date or column is refused naming the file, row and column.

| File | Columns | What it does |
|---|---|---|
| `cash_flows.csv` (in the home) | date, type, amount_inr, note | `OPENING` (exactly one), `DEPOSIT`, `WITHDRAWAL`, `OTHER` move the strategy part's cash. Dividends are no longer typed here: they come from the market data store. A row dated before `OPENING` is refused (the opening cash holds that money). A `WITHDRAWAL` above the strategy's cash, after the day's trades and the file's other rows, is left out with a line and read again next sync |
| `seed_positions.csv` (in the home) | ticker, qty, entry_date, entry_price, part | First sync only |
| `<home>\inputs\moves.csv` | date, ticker, qty, to | Moves shares to the other part (`strategy` or `own`), keeping their dates and cost; no cash moves. The date values the shares; one before they were bought is refused, and so is the same row twice (put both moves in one row) |
| `<home>\inputs\corrections.csv` | trade_id, exit_price, exit_date | Fixes an ESTIMATED trade with the real price and date (trade_id as `journal.csv` shows it; for a short closed at expiry, the buy-back price) |
| `<home>\inputs\notes.csv` | trade_id, notes, reason, tags | Your notes, shown in `journal.csv`; they change nothing in the record |

## 7. The Excel copies

`<home>\exports\` is rewritten after each sync and by `python -m portfolio export`. They are copies: editing them changes
nothing.

- `holdings.csv`: one row per holding of both parts, with average cost, opened, days held, close, value and unrealised P&L (`unrealised_pct` in percent, as `pl_pct` in the journal). Before
  the market data update has stored the day (it runs at 20:30), `close` is the last known close and `priced` says `last`.
- `lots.csv`: one row per open lot, with its own date and the day it becomes long term.
- `journal.csv`: one row per sale and lot piece (P&L per lot, short or long term by that lot's date) with your notes.
- `nav.csv`: the strategy's NAV rows. `cash.csv`: the strategy part's external flows and dividends.

## 8. Check it

```
portfolio\.venv\Scripts\python.exe -m portfolio status
portfolio\.venv\Scripts\python.exe -m portfolio status --json
portfolio\.venv\Scripts\python.exe -m portfolio verify
```

`status` shows the last sync, both parts, cash, ESTIMATED sales awaiting a correction, and whether the record verifies.
`verify` walks the hash chain over every event and replays each portfolio against its stored snapshots; it names the first
bad row when one fails.

### The end-to-end test

`python -m tests.portfolio_e2e` plays the module as a person would, on this PC: the real commands, the real Angel One account
(read-only: the client has no order route) and the real market data store, in a test folder of its own, `C:\PortfolioE2E`
(never the live record). It keeps two test records there:

- `live-test`: a record on the real store, its seed written slightly off from your real holdings so an unseeded holding, a
  missed buy and a missed sale show. Scenarios 1 to 14: the command line, the go-live sync, reruns, a correction, a move and
  notes, cash flows, the scheduled mode, two writers at once, a hand-edited record and its restore, settings a person gets
  wrong, a missing secret, what a strategy reads, and the logs.
- `corp-test`: a record on a small copy of the store (`corp-market`), where a holiday, a dividend, a split and a bonus are added
  to some of your holdings (none of them real, so Angel One never credits them) and the store is made busy, then empty.
  Scenarios 15 to 21.

On each of the next two or three trading days, `--continue` carries both records on: the daily sync and the daily task (23,
24), and how the added actions settle (22): credits that wait and then turn overdue, a split inferred from Angel One and
replaced when the store learns it was a bonus. Run it on a trading day after the market closes, when no market data fill or
update is running:

```
.venv\Scripts\python.exe -m tests.portfolio_e2e
.venv\Scripts\python.exe -m tests.portfolio_e2e --continue
.venv\Scripts\python.exe -m tests.portfolio_e2e --fresh
```

The end-to-end runner uses the repository's environment (`.venv`, which holds the portfolio and its test helpers), not the
task's `portfolio\.venv`; the portfolio's code and packages are the same in both.

Each run writes `C:\PortfolioE2E\e2e-report\portfolio_e2e_<date>_<time>.md`: each defect numbered (DEF-01, ...) with its
severity, the steps to repeat it, what was expected, what was seen and the fix it needs, then every check. `--fresh` empties a
test folder the runner made before and starts day 1 again. Exit 0: every check passed; 1: it found a defect; 2: it could not
start.

## 9. What the sync lines mean

| Line | Meaning | What to do |
|---|---|---|
| `MISSED_BUY` | Angel One holds more than the record and no fill explains it; booked at the price implied by Angel One's average (the day's close when that is not usable) | Nothing, or a correction if the price is wrong |
| `MISSED_SELL` | Angel One holds fewer; booked as an ESTIMATED sale at the last known price | Add the real price in `corrections.csv` |
| `SEED_DATE` | First sync: a seed row's `entry_date` had no trading session; booked as written | Nothing if the shares were allotted or came off the market; otherwise the tax term is off by those days |
| `SEED_UNKNOWN` | First sync: an own seed row's ticker is no NSE share the store knows | Nothing for a share only BSE lists; otherwise the real holding came in as `UNSEEDED` beside it |
| `UNSEEDED` | First sync: a holding the seed file did not name, booked in your own part | Move it with `moves.csv` if it is the strategy's |
| `STORE_ACTION` | The store's split or bonus replaced what the record had guessed from Angel One's quantity (an INFERRED_SPLIT, or a missed buy of exactly the new shares) | Nothing |
| `AWAITING_CREDIT` | The record has a split or bonus Angel One has not credited yet (the depository takes a few days); nothing booked | Nothing; it settles when Angel One credits the shares |
| `CREDIT_OVERDUE` | The same, still not credited after `actionGraceDays` and Angel One's average price not changed by it either; the ticker is held back and the sync is partial | Ask Angel One about the missing shares |
| `COUNTED_TWICE` | You traded while no sync ran and the stock also split or gave a bonus, so the guessed trade held the new shares too; after `actionGraceDays` Angel One's quantity and average price show it. That guess is taken back and what was really traded booked as a `MISSED_BUY` or `MISSED_SELL` | For a `MISSED_SELL`, type the real price in `corrections.csv` |
| `AWAITING_STORE` | Angel One shows a new quantity at the same value (a split or bonus) and the store has no action for it yet; nothing booked | Nothing; the store usually catches up within days |
| `INFERRED_SPLIT` | The store still had nothing after `actionGraceDays`, so a split at Angel One's ratio was booked (source BROKER_AVG); if the store later has the action, the sync replaces this one with it | Nothing; check the ratio if it looks odd |
| `DEMERGER` | The stock went ex-demerger: part of its cost moved out, and the share count stayed. The new company's shares join your own part when Angel One credits them | For tax, use the cost split in the company's letter |
| `UNPRICED` | A missing buy with no usable price; nothing booked | Look at the ticker |
| `SELL_WITHOUT_SIGNAL` | A sale with no open sell order and more than your own part holds; the rest is booked from the strategy part | Move it back with `moves.csv` if it was yours |
| `NO_ENGINE_RUN` | The record holds no orders of the evening before (the Engine did not run, or the record was put back from a backup made before it ran), so the day's trades named here went to your own part | Move them with `moves.csv` if they were the strategy's |
| `EXPIRED` | A contract reached its expiry; closed at Angel One's last price as an ESTIMATED trade (with no price, an option at 0 and a future at its average cost) | Add the settlement price in `corrections.csv` |
| `CONTRACT_GAP` | Angel One's net position in a contract differs from the record; booked as an ESTIMATED trade at the last price | Add the real price in `corrections.csv` |
| `CONTRACT_UNPRICED` | A contract gap with no known price; nothing booked | Look at the contract |
| `INTRADAY_SHORT_OPEN` | Shares sold intraday and not bought back by the day's end | Check with Angel One |
| `EVENING SESSION open` | You hold a currency or commodity contract, or traded one today, and its exchange is still open; the run is partial and the task runs again | Nothing |
| `NSE HOLIDAY` | NSE is closed but Angel One's tradebook had trades (MCX or NCO trade some holiday evenings); they were synced, and the run stays partial so each scheduled run syncs again until 23:58 | Nothing |
| `SPECIAL SESSION today` | The calendar has a special session today (such as Muhurat in the evening); the run stays partial so each scheduled run syncs again until 23:58 | Nothing |
| `TRADING SESSION open` | A sync run before the 15:30 close (by hand); the run is partial, so the evening's scheduled sync still reads the rest of the day | Nothing |
| `HOLDINGS NOT READ` | Angel One's holdings or positions reply has a value the sync can't read; the day's fills are recorded, reconciliation waits; the run is partial | Nothing if it clears on the next run; tell Claude if it repeats |
| `INPUT NOT READ (<file>)` | After the first sync, `cash_flows.csv`, `moves.csv` or `corrections.csv` did not read (such as a changed row or a move with no close yet), or a withdrawal is more than the cash; that file's rows, or that withdrawal, are not booked, the day's fills are, and the run is partial | Fix the row the line names; the next run reads it |
| `CASH_GAP` | Angel One's available cash differs from the record's by more than ₹1; the line gives the gap and its change since the last day checked. Nothing is booked and the run's status does not change. The record's cash is the strategy's, Angel One's is the whole account's, so some gap is normal: your own part's trades, sale money not yet settled, a dividend not yet paid or paid net of TDS, margin in use | Look when the change has no such reason: a deposit, withdrawal or charge missing from `cash_flows.csv` is added there (`DEPOSIT`, `WITHDRAWAL` or `OTHER`) |
| `CASH NOT CHECKED` | Angel One's funds or the day's tradebook did not come, or the funds reply did not read; the rest of the sync is not affected | Nothing; tell Claude if it repeats |
| `CHECK_UNITS` | A currency or commodity fill, recorded with its quantity as units | Check the contract note once; tell Claude if it counts lots |
| `BSE_SYMBOL` | A BSE delivery fill under a symbol the store does not know; recorded on its own, valued at Angel One's price | Tell Claude if it is an NSE stock under another name |
| `TRADES NOT RECORDED` | Fills on an exchange the sync does not know; the run is partial | Tell Claude, and book them by hand until then |
| `FLAG ...` | A rule the book applied (a sale capped at what was held, a fraction of a share paid in cash) | Read the line |

A failed fetch makes the run partial, never half written: the next run catches up.

## 10. When something is wrong

- **Exit 2 (busy):** another sync, live run or export holds `writer.lock`. Wait for it; the scheduled retry runs again.
- **Exit 3 (gate):** the market data store is missing or its update holds it. With no store yet, run `python -m marketdata
  backfill` (the message says so); otherwise wait for the update, and the next try reads.
- **`verify` fails:** a row was changed by hand or the file is damaged. Every command refuses to write until it verifies.
  With nothing running, move `portfolio.sqlite-wal` and `portfolio.sqlite-shm` away when they are there (SQLite would write the old file's
  last changes into the new one), copy the newest good file from `<home>\backups\` over `portfolio.sqlite` and run `verify`. The
  next sync's holdings check brings back what changed since that backup as MISSED_BUY or MISSED_SELL lines (Angel One's
  tradebook shows only the day's own fills). The backup is made by the afternoon's sync, before the Engine writes the evening's orders: when
  the Engine has already run that day, run it again (`python -m app.services.run`) before you trade, and it writes them again.
- **`FAILED: tradebook` or `FAILED: holdings` in the digest:** the run is partial and skips the holdings check. The scheduled
  retry, or `python -m portfolio sync` later the same day, fetches it again and books the day's fills once.
- **A wrong part:** add a row to `moves.csv`. **A wrong estimated price:** add a row to `corrections.csv`.

## 11. For code that reads it

A strategy does not read the record: the Strategy SDK hands it a session context with the strategy part's holdings (ticker,
quantity, average cost, opening day, close, value), cash and NAV, which the daily run and the backtest build from the book. The
read-only `PortfolioView` (holdings, lots, cash, NAV, open orders, your own part) is what `Portfolio.view` and the backtest's
`SimLedger.view` return. Other code uses `portfolio.api` only:

```python
from portfolio.api import open_portfolio

with open_portfolio("live") as p:          # read-only by default
    book = p.book(upto="2026-09-25")      # the record as of that day
    view = p.view("2026-09-25", closes)
```

The live run records which strategy runs the live portfolio, and from when, with `p.go_live(strategy, version, day, run)`
(ADR 0013): only a change is recorded. The day is the accepted entry's `since` when that is later than the recorded go-live
(or none is recorded), otherwise the run day; a `since` after the run day stops the run. `p.live_strategy()` and
`python -m portfolio status` show it; each paper strategy's portfolio keeps its own (its `since`, else its first run day).

`app.adapters.record` is the live app's one meeting point with it. The backtest uses `portfolio.sim.SimLedger`, which folds the
same core's book with no store.

## 12. Exit codes

0 done (a partial sync too: its lines say what is missing) · 1 failed or refused (a broken record included) · 2 busy ·
3 gate (retry later). The same table as every command in the repository (CLAUDE.md).
