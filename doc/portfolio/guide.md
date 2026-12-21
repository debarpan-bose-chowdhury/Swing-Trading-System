# Portfolio module: user guide

The portfolio record is the one true account of what the Angel One account holds: every fill, lot, cash movement, corporate
action, realised and unrealised P&L and the strategy's NAV, for the live account, the shadow portfolio and the backtest. Any
strategy reads it to decide what to buy, sell or hold. This guide is for running it on Beast; how it is built is in
[architecture.md](architecture.md), and why it is built that way in the [decision records](adr/).

Contents: 1 What it does · 2 Where the record lives · 3 Settings · 4 First sync on Beast · 5 The daily sync · 6 Your input
files · 7 The Excel copies · 8 Check it · 9 What the sync lines mean · 10 When something is wrong · 11 For code that reads
it · 12 Exit codes

## 1. What it does

- Every evening the sync logs in to Angel One with the read-only client, records the day's NSE delivery fills, the market
  data store's splits, bonus issues and dividends, and your cash flows, and checks the result against Angel One's holdings.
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
  writer.lock            held while a sync, risk run or export writes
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
| `seedFile` | `app/config/seed_positions.csv` | Holdings you had before the record started; read on the first sync only |
| `cashFlowsFile` | `app/config/cash_flows.csv` | Opening cash, deposits and withdrawals |
| `costsFile` | `app/config/analyst.json` | The cost model (its `costs` block) the charges come from |
| `ignoreSymbols` | [] | Tickers always routed to your own part |
| `observedQtyFields` | ["quantity"] | Which holdings fields count as held shares |
| `snapshotRetentionDays`, `backupRetentionDays` | 90, 30 | How long raw replies and backups are kept |
| `carryOverDays` | 7 | How long an open order (an Intent) stays open after its execution date |
| `broker` | Angel One settings | Timeouts, retries, call gap and client IP fields; never secrets |

A relative path is read from the repository folder. Secrets are never in the settings: the `ANGEL_*` values come from the
environment or `marketdata/credentials.env`, the same account and file the market data module uses.

## 4. First sync on Beast

The record starts fresh: nothing is imported from the old `app/data/analyst/ledger` files, and the risk run's own history
starts again with it.

1. Pull the branch and update the environment, in the repository folder:
   ```
   git pull
   uv sync --frozen
   ```
2. Fill `app/config/seed_positions.csv` with what you held before today (`ticker,qty,entry_date,entry_price`, from contract
   notes) and add a `part` column with `own` on the rows that are yours and not the strategy's (default `strategy`). A holding
   left out comes in as UNSEEDED in your own part at Angel One's average price; move it later if it is the strategy's
   (section 6).
3. Put one `OPENING` row in `app/config/cash_flows.csv`: the strategy's cash on the first day.
4. If an old risk history exists, move it out of the risk folder (the risk run refuses to continue it on the new record):
   `app\data\risk\nav\nav_actual.csv`, `nav_shadow.csv` and the folders `app\data\risk\state` and `app\data\risk\shadow`.
5. Check the inputs (no network, no writes):
   ```
   .venv\Scripts\python.exe -m portfolio check
   ```
6. Run the first sync, then read the record back:
   ```
   .venv\Scripts\python.exe -m portfolio sync
   .venv\Scripts\python.exe -m portfolio status
   .venv\Scripts\python.exe -m portfolio verify
   ```
   `status` should show both parts with the quantities Angel One shows, and `verify` should say the record verifies.

## 5. The daily sync

The scheduled Ledger task (Mon to Fri 16:30 IST, hourly retry until 20:30) runs `python -m app.analyst.ledger`, which is the
portfolio sync run as an analyst stage: same task, same retries, same digest email. You can also run it by hand:

```
.venv\Scripts\python.exe -m portfolio sync
.venv\Scripts\python.exe -m portfolio sync --force
```

A non-trading day, or a day already synced, does nothing (`--force` syncs again; nothing is added twice). The risk run waits
for a good sync of its day: it is a gate (exit 3, retried) until the sync for that day is ok or partial.

## 6. Your input files

Each new row becomes one event, once. Rows already read must stay as they are: a changed or removed row is refused by
name, so add a new row instead. A bad number, date or column is refused naming the file, row and column.

| File | Columns | What it does |
|---|---|---|
| `app/config/cash_flows.csv` | date, type, amount_inr, note | `OPENING` (exactly one), `DEPOSIT`, `WITHDRAWAL`, `OTHER` move the strategy part's cash. Dividends are no longer typed here: they come from the market data store |
| `app/config/seed_positions.csv` | ticker, qty, entry_date, entry_price, part | First sync only |
| `<home>\inputs\moves.csv` | date, ticker, qty, to | Moves shares to the other part (`strategy` or `own`), keeping their dates and cost; no cash moves |
| `<home>\inputs\corrections.csv` | trade_id, exit_price, exit_date | Fixes an ESTIMATED sale with the real price and date (trade_id as `journal.csv` shows it) |
| `<home>\inputs\notes.csv` | trade_id, notes, reason, tags | Your notes, shown in `journal.csv`; they change nothing in the record |

## 7. The Excel copies

`<home>\exports\` is rewritten after each sync and by `python -m portfolio export`. They are copies: editing them changes
nothing.

- `holdings.csv`: one row per holding of both parts, with average cost, opened, days held, close, value and unrealised P&L.
- `lots.csv`: one row per open lot, with its own date and the day it becomes long term.
- `journal.csv`: one row per sale and lot piece (P&L per lot, short or long term by that lot's date) with your notes.
- `nav.csv`: the strategy's NAV rows. `cash.csv`: the strategy part's external flows and dividends.

## 8. Check it

```
.venv\Scripts\python.exe -m portfolio status
.venv\Scripts\python.exe -m portfolio status --json
.venv\Scripts\python.exe -m portfolio verify
```

`status` shows the last sync, both parts, cash, ESTIMATED sales awaiting a correction, and whether the record verifies.
`verify` walks the hash chain over every event and replays each portfolio against its stored snapshots; it names the first
bad row when one fails.

## 9. What the sync lines mean

| Line | Meaning | What to do |
|---|---|---|
| `MISSED_BUY` | Angel One holds more than the record and no fill explains it; booked at the price implied by Angel One's average (the day's close when that is not usable) | Nothing, or a correction if the price is wrong |
| `MISSED_SELL` | Angel One holds fewer; booked as an ESTIMATED sale at the last known price | Add the real price in `corrections.csv` |
| `UNSEEDED` | First sync: a holding the seed file did not name, booked in your own part | Move it with `moves.csv` if it is the strategy's |
| `ACTION_GAP` | The gap looks like a split or bonus that Angel One or the store has not caught up with; nothing booked | Wait a day; if it stays, look at the ticker |
| `UNPRICED` | A missing buy with no usable price; nothing booked | Look at the ticker |
| `SELL_WITHOUT_SIGNAL` | A sale with no open sell order, booked from the strategy part | Move it back with `moves.csv` if it was yours |
| `FLAG ...` | A rule the book applied (a sale capped at what was held, a fraction of a share paid in cash) | Read the line |

A failed fetch makes the run partial, never half written: the next run catches up.

## 10. When something is wrong

- **Exit 2 (busy):** another sync, risk run or export holds `writer.lock`. Wait for it; the scheduled retry runs again.
- **Exit 3 (gate):** the market data store is missing or its update holds it. Run `python -m marketdata update`, or wait.
- **`verify` fails:** a row was changed by hand or the file is damaged. Every command refuses to write until it verifies.
  With nothing running, copy the newest good file from `<home>\backups\` over `portfolio.sqlite` and run `verify`. The
  next sync's holdings check brings back what changed since that backup as MISSED_BUY or MISSED_SELL lines (Angel One's
  tradebook shows only the day's own fills).
- **A wrong part:** add a row to `moves.csv`. **A wrong estimated price:** add a row to `corrections.csv`.

## 11. For code that reads it

Strategies get a read-only `PortfolioView` (holdings, lots, cash, NAV, open orders, your own part) through
`app.strategy.base.View`. Other code uses `portfolio.api` only:

```python
from portfolio.api import open_portfolio

with open_portfolio("live") as p:          # read-only by default
    book = p.book(upto="2026-09-25")      # the record as of that day
    view = p.view("2026-09-25", closes)
```

`app.shared.record` is the live app's one meeting point with it. The backtest uses `portfolio.sim.SimLedger` over the same
core with an in-memory store.

## 12. Exit codes

0 done (a partial sync too: its lines say what is missing) · 1 failed or refused (a broken record included) · 2 busy ·
3 gate (retry later). The same table as every command in the repository (CLAUDE.md).
