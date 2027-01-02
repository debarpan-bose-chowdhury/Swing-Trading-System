# Portfolio module: architecture (as built)

How the portfolio record is built, for whoever changes it. How to run it is in [guide.md](guide.md); each decision's reasons
are in the [decision records](adr/).

## 1. What it does

`portfolio/` is the only code that books a fill, a lot, cash, a corporate action, realised or unrealised P&L, a NAV row or
an open order, for the live account, the shadow portfolio and the backtest. It replaced three book-keepers: the analyst's
CSV ledger and journal, the old risk run's cash and the shadow's own files, and the backtest's in-memory ledger and lot matcher.
A strategy reads its holdings, cash and NAV through the Strategy SDK's session context, which the daily run and the backtest
build from the book (`strategy_sdk/core/context.py`); strategy rules (stops, cooldown, deferrals) stay with the strategy, and the account's limits (the drawdown cap among them) with the
risk manager (`doc/risk/`).

## 2. Layout

```
portfolio/
  core/          standard library only: the model and its rules
    events.py    the 14 event kinds, their payload checks, the canonical text the store hashes
    lots.py      Lot, FIFO reduction, split and bonus on lots, the 12-month long-term rule
    book.py      Book: the state of one portfolio; fold(events) moves it; snapshot()/restore()
    money.py     Rounding: PER_FILL (live, shadow) or PER_SESSION (the backtest's `ledger.paise` false)
    valuation.py positions value, NAV row, external flow, time-weighted index, NAV jump
    charges.py   Charges: Angel One's charges per (ticker, day, side, exchange) group; the one home of the charge formula,
                 which the app and the backtest import
    fills.py     fill_action: one order filled at a session's open (slippage, a sell capped at what is held, a buy shrunk to
                 the cash); the rule every simulated portfolio and the backtest broker share
    view.py      PortfolioView, the read-only snapshot of one day (`Portfolio.view`, the backtest's `SimLedger.view`)
    routing.py   which part a broker fill belongs to
    reconcile.py the book against the broker's quantities -> adjustment events
    instruments.py how a symbol names its instrument: delivery share, INTRADAY:<symbol> or <exchange>:<tradingsymbol> (ADR 0012)
    ports.py     EventStore and RunRecord
  store/
    sqlite.py    the live store: one file, hash chain, snapshots, backups, triggers against UPDATE and DELETE
    replay.py    load a book from the newest snapshot plus the events after it; as of a day; check a snapshot
  adapters/      the only modules that touch the outside
    angelone.py  the read-only Angel One client and its readers (tradebook rows, observed holdings, NSE symbols)
    marketdata.py StoreActions (corporate actions, closes, the calendar) through marketdata.api only
  services/
    sync.py      the daily broker sync
    inputs.py    your input files (cash flows, seed, moves, corrections, notes)
    exports.py   the Excel copies
    schedule.py  the "Portfolio Sync" Windows task (its own copy of market data's layout)
    mailer.py    the sync's digest by mail
    probe.py     `portfolio probe`: each read endpoint's field names and types, never values
    simulate.py  a simulated portfolio's day (the Engine's shadow and paper portfolios): the store's actions, then the
                 orders the Engine says are due, filled at the raw open; seed and open_with_cash start one
  api.py         the public entry point (open_portfolio, run_sync, check_inputs, exists)
  sim.py         SimLedger: the backtest's ledger over the same core
  cli.py         python -m portfolio sync [--force] [--scheduled] | schedule | status | verify | export | check | probe
  errors.py      exit codes, Busy, Gate, Refused, the parser (a copy of app/cli.py)
  files.py       atomic writer, strict JSON reader, the writer lock (a copy of app/fileio.py)
  credentials.py the Angel One secrets: environment, then the one credentials file
  pyproject.toml, uv.lock  its own environment (ADR 0011); Dockerfile.portfolio at the root builds its image
  config.py, config.json  settings and the PORTFOLIO_CONFIG overlay
```

## 3. Boundaries

- `portfolio/core` imports only the standard library (`tests/portfolio/test_boundary.py`).
- The rest of `portfolio/` imports the standard library, pandas and requests, and `marketdata.api` only in
  `adapters/marketdata.py`; nothing from `app/` (ADR 0011). Its copies of app's exit codes, writer and lock are checked
  against the originals (`tests/hpo/test_fileio_contract.py`, `tests/app/test_conventions.py`). The charge formula is not a
  copy: `core/charges.py` is its one home, and the app and the backtest import it.
- `app/`, `backtest/` and `hpo/` reach the portfolio through `portfolio.api`, its adapters, `portfolio.sim` and the pure
  core, never its store, services or config (`tests/app/test_conventions.py`, `test_layers`). In the live app,
  `app.adapters.record` is the one module that turns the record into the frames the live run and the evaluator read; the risk manager reads it through `portfolio.api` in its adapters.
- No new package: SQLite is in the standard library. Its own environment pins the root lock's versions.

## 4. The events

Each event names its portfolio, its part (`strategy` or `own`), its IST day, its kind, a payload, its source (FILL, SEED,
BROKER_AVG, ESTIMATED, UNKNOWN, STORE_ACTION, MANUAL, SIMULATED, CONVERTED: an intraday buy converted to delivery), a key unique within the portfolio and the run that wrote it.

| Kind | Effect on the book |
|---|---|
| `Buy` | A new lot in the part; cash moves by `cashDelta` (strategy part only) |
| `Sell` | The part's lots reduced oldest first, one realised piece per lot touched; cash moves by `cashDelta` |
| `Split`, `Bonus` | Split: every lot's quantity times the ratio, cost per share divided, dates kept. Bonus: one zero-cost lot dated the ex-date. A fraction of a share is paid in cash at the close |
| `Demerger` | The cost of each lot bought before the ex-date divided by the price ratio; the value that left is an external flow of the strategy part (ADR 0014) |
| `Dividend` | Cash up by the amount per share times the quantity held before the ex-date |
| `CashFlow` | OPENING, DEPOSIT, WITHDRAWAL, OTHER: the strategy part's cash; all but OPENING are external flows for the TWR |
| `Move` | Lots move between parts, oldest first, with their dates and cost; an external flow of shares at the day's close |
| `WriteOff` | A delisted holding sold at its last close less a haircut, no charges |
| `Correct` | An ESTIMATED sale's price or day replaced; its pieces recomputed |
| `Intent` | An open order a strategy wants; routes the next fills; expires after its execution date by the live stage's carry-over (`app/config/engine.json` `shadow.carryOverDays`) |
| `Reverse` | Earlier events stop counting (a forced rerun of a day reverses that day's Intents, Valued and simulated fills) |
| `Valued` | The day's NAV row: closes, positions value, NAV, flow, TWR index |
| `GoLive` | A change of the live strategy and its version from that day (ADR 0013); the book keeps the newest as `live_strategy` |

The book keeps, next to the lots, the running average cost and holding start exactly as the old ledgers computed them, so a
strategy's stops, sizing and tax deferral behave as before; the lots serve tax and the journal. A seeded random test checks
that the lot quantities add up to the position after every session.

## 5. The store

`<home>/portfolio.sqlite`, home outside the repository and OneDrive.

- **Tables:** `events` (the append-only log), `runs` (one row per command: id, command, start, finish, status, summary),
  `snapshots` (the book's state after a run), `meta` (schema version and the chain's head).
- **One transaction per run:** the events, the run row and the snapshot are written together or not at all.
- **Append-only:** triggers refuse UPDATE and DELETE on `events`; a change is a new event.
- **Idempotent:** an event whose key the portfolio holds is skipped; the same key with other values is refused.
- **Hash chain:** `hash = sha256(prev_hash + canonical(event))` from a genesis of 64 zeros. `verify` walks the chain and
  replays every portfolio against every snapshot; an append refuses to write while the chain is broken. The chain is tamper
  evidence, not a lock.
- **Writer lock:** `<home>/writer.lock` (`portfolio.files.exclusive_lock`, the portfolio's own copy) around every write; `Portfolio.record_with` runs the
  caller's build of its events inside the lock, so what it read cannot change before it appends.
- **Loading:** the newest snapshot plus the events after it; a Reverse that reaches before the snapshot, or a book as of an
  earlier day (`book(upto=day)`), replays the whole log.
- **Backups:** after each sync, SQLite's online backup to `<home>/backups/portfolio_<date>.sqlite`.

## 6. The daily sync

`portfolio.services.sync.sync`, under the writer lock, called by `python -m portfolio sync`. Its own Task Scheduler task
(`python -m portfolio schedule`, ADR 0010) runs `sync --scheduled` daily from 16:30 IST every 30 minutes until 23:30, once more at
23:58 (after MCX's 23:55 close), at start-up and at log-on, so a day is synced at least once if the PC is on that evening; the CLI mails the lines.

1. Skip a weekend, a holiday or a day already synced (unless forced). On an NSE holiday that is a weekday, log in and read
   the tradebook: MCX and NCO can trade that evening, so a day with trades is synced (partial until the 23:58 run), and one without
   writes nothing, nor does a login that fails (the next trigger looks again). A special-session day (the calendar's `special`, such as the evening Muhurat session) stays partial
   until the 23:58 run, so every trigger syncs again. The 23:58 run reads the tradebook even on a day already synced `ok`,
   and syncs again only when a fill came in since (an MCX trade after 23:30); a login that fails then writes nothing. A day already synced `ok`
   is also synced again, on any trigger, when the store now has a split, bonus or demerger of a held share that the record
   lacks (`_action_waits`, ADR 0014). A sync before the 15:30 close is partial.
2. Log in; fetch tradebook, positions and holdings (a failed fetch does not stop the others); keep each raw reply. Then
   fetch the funds (only if the tradebook came), for the cash line of step 7.
3. First sync: SEED buys from the seed file (no cash moves). A row the market data store contradicts fails the sync, nothing booked.
4. Cash flows; the store's corporate actions for the held tickers over a window starting `actionGraceDays` before today (or at the newest session the store had at the last sync, or
   before an inferred split, or at the last sync if earlier), never before the day before the first reconciled sync, so an action the
   store learns late is still booked, once by its key, each on the lots bought before its ex-date. The first sync books the
   seeded tickers' actions with the go-live day as their ex-date: the seeded holdings do not show them yet. A store split or
   bonus for a ticker with an inferred split dated on or after its ex-date reverses that one first (ADR 0009).
5. The day's fills of every instrument (ADR 0012, `core/instruments.py`). Delivery shares, NSE and BSE together, are routed to a part
   (`core/routing.py`): a buy is the strategy part's while the stock is on
   its buy list and for 1 trading day after the signal that drops it, up to the quantity the newest listing asks for; shares above that,
   and any buy with no listing, are your own part's (a fill split in two keeps its key for the strategy share and adds
   `-OWN` for the rest). A sale is split the same way, fill by fill: the strategy
   part up to what its open sell orders still ask for (and no more than it holds), then your own part up to what it holds,
   then the rest from the strategy part, flagged SELL_WITHOUT_SIGNAL when no sell order names it. Fills are routed oldest
   first, by fill time, whatever order Angel One lists them in. A buy list ends a stock's buy window only on a rebalance day
   (a Valued event with `rebalance: true`, which the live run writes when the strategy's own session rebalanced: its schedule decides), not on a daily valuation. Intraday trades (`INTRADAY:<symbol>`) and contracts
   (`<exchange>:<tradingsymbol>`) go to your own part and may go short; an intraday buy left open was converted to delivery
   and joins your own part's shares. Charges per (ticker, day, side, exchange) group at the segment's rates (an NSE and a BSE fill of one stock on one day are two groups), brokerage once an order (each order id) and DP once a day, split by value; on a second run the same
   day, a fill already booked keeps its charges and the new fills share the group's total less what is booked (not below 0). A missed
   buy found by reconcile is routed the same way.
6. Moves and corrections from the input files.
7. Contracts that have expired are closed at Angel One's last price, ESTIMATED (`close_expired`); open contracts are
   reconciled with the net positions (`reconcile_contracts`, CONTRACT_GAP). Reconcile the delivery shares with Angel One's
   holdings by quantity (`core/reconcile.py`): MISSED_BUY, MISSED_SELL, UNSEEDED,
   UNPRICED held back unbooked, and for a gap a split or bonus explains AWAITING_CREDIT, CREDIT_OVERDUE, AWAITING_STORE or,
   after the grace, INFERRED_SPLIT (ADR 0009). Skipped when the holdings or the tradebook did not come (the run is partial):
   without the day's fills, today's trades would look missed, and the retry that fetches them would book them twice.
   Compare the record's cash with Angel One's (`cash_check`): a gap over ₹1 is a CASH_GAP line with its change since the last
   day checked, never an event; skipped when the tradebook did not come. It never changes the run's status.
8. Append everything with the run row and a snapshot; then exports, backup and housekeeping.

The live run's gate reads the newest sync run row: it waits until the sync for its day is ok or partial.

## 7. Who reads and writes it

| Caller | Portfolio | Reads | Writes |
|---|---|---|---|
| `python -m portfolio sync` (scheduled) | `live` | the book, open orders | fills, actions, flows, adjustments |
| `app.services.run` | `live` | the strategy part as of its day, cash, flows, own holdings | Intents, the day's Valued and the go-live (ADR 0013) |
| the Engine's shadow and paper days (`portfolio.services.simulate` through `portfolio.api`) | `shadow`, `paper-<label>` | its book | its start (a paper portfolio's from its `startCapitalInr`), simulated fills and the store's actions |
| the risk manager (`risk.adapters.portfolio`) | `live`, `shadow`, `paper-<label>` | the strategy part's NAV, cash, quantities, own tickers and index as of the day | nothing |
| `app.services.evaluate` | `live` | realised pieces, fills, the book | nothing |
| the backtest (`portfolio.sim.SimLedger`) | a book per run, with no store | its book | its fills, dividends, write-offs |

## 8. WAF and SOLID

- **Reliability:** one transaction per run; idempotent keys; reruns by reversal; snapshots checked against a replay on every
  append; backups; a failed fetch makes a partial run, never a half-written one; the live run waits for a good sync.
- **Security:** the broker client has no order, GTT or portfolio-write call (a test lists its routes); secrets only from the
  environment or `credentials.env`, never logged or stored; the record lives outside the repository and OneDrive; input
  files parsed strictly; SQL only with bound parameters.
- **Cost:** no new package or service; a file of a few MB.
- **Operational excellence:** `status`, `verify`, `check`, named sync lines, the repository's exit codes, logs per command, a
  self-installed at-least-once schedule and a digest mail that names a failure once.
- **Performance:** the fold is incremental; the backtest folds a book with no store and no hashing, and its golden numbers
  are unchanged.
- **SOLID:** one job per module; a new broker or store is a new adapter behind a port; strategies depend on the SDK's session
  context (holdings, cash, NAV), not on the store.

## 9. Known shortcuts and limits

- Dividends are credited on the ex-date at the gross amount; the bank pays later, net of TDS. The sync compares
  the record's cash with Angel One's and only flags a gap (CASH_GAP); an OTHER cash-flow row corrects it. The record's cash is
  the strategy part's and Angel One's is the whole account's, so your own part's trades are in the gap.
- A missed buy with no price is held back unbooked (UNPRICED). A split or bonus the store never learns of is booked from
  Angel One's quantities after `actionGraceDays` (INFERRED_SPLIT); its fraction-of-a-share cash is not known and not booked.
- A split the store learns late leaves a sale made since its ex-date in the old shares' units (ADR 0009). A late dividend, bonus or
  demerger counts the shares of the evening before its ex-date, sold or moved since or not.
- Writing an event costs a read of the portfolio's keys (O(events)); fine at today's size of a few thousand events a year.
- The shadow books cash per fill in paise, as the live record does.
- Restoring a backup loses the fills since it; the next sync's holdings check books them as MISSED_BUY or MISSED_SELL, and
  the Engine's next run of that day writes its orders and NAV row again.
