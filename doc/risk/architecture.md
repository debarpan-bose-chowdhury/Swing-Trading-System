# Risk manager: architecture (arc42)

How the risk manager is built, for whoever changes it. How to run it is in [guide.md](guide.md); each decision's reasons are in
the [decision records](adr/). The design it was built from (Dec 22, 2026, decisions R1 to R8) is recorded in ADRs 0001 to 0008.

## 1. Introduction and goals

### What it does

`risk/` is an independent guard between every strategy and the orders. For one portfolio and one session it takes the
strategy's proposed orders and the facts (the portfolio record's strategy part, the market data store's closes, average traded
value, cap buckets and surveillance lists) and returns a review: every order APPROVED, TRIMMED, REFUSED or MERGED (into a risk
sell) with the rule that bound, plus its own sells (status `RISK_SELL`). It reads only `account.json` and its values files in `RISK_HOME`, as last accepted with
`python -m risk accept`. It holds no strategy rule (ADR 0001) and places no order (ADR 0006).

### Quality goals

| Priority | Goal | How |
|---|---|---|
| 1 | Security: no limit changes without the owner | No code writes account.json; a change counts only after a typed `yes`; the record is append-only with hash chains; strategies cannot import `risk` |
| 2 | Reliability: never a silent pass | Strict parsing (every bad key refused by name); a failed fact read or an unaccepted file stops the run; the review is pure and deterministic |
| 3 | One rule, one place | The same `risk.core.manager.review` for live, shadow, paper and every backtest; every setting in one place (ADR 0004) |
| 4 | Performance | A few orders a day through 15 checks; the backtest steps the drawdown rule one day a session (the Stepper) |

### Stakeholders

Deba (owner, edits account.json, places the orders); whoever changes a strategy (sees only `View.limits()`); the backtest and
HPO (run every try under an account file).

## 2. Constraints

- `risk/core` imports only the standard library; nothing in `risk/` imports `app`, `backtest` or `hpo`; `portfolio.api` and
  `marketdata.api` only in `risk/adapters/`, and `strategy_sdk.api` only in `risk/adapters/strategies.py` (the code fingerprints and the entry load at accept);
  neither the Strategy SDK nor the sample strategy imports `risk` (`tests/risk/test_boundary.py`,
  `tests/app/test_conventions.py`).
- `RISK_HOME` outside the repository (public) and outside OneDrive; refused by name otherwise.
- No new third-party package; the store is the standard library's `sqlite3`.
- NSE delivery equity only; the own part is never sold; a stock's bucket comes from the store. Fixed in code, no key.
- Exit codes are the repository's (`risk/errors.py`, a checked copy of `app/cli.py`'s).

## 3. Context and scope

```
   Deba ──edits──▶ RISK_HOME/account.json, values/*.json ──python -m risk accept──▶ RISK_HOME/risk.sqlite (accepted versions)
                                                                                            │
   portfolio record (portfolio.api) ──▶ risk/adapters ──▶ Facts ─┐                           │ require_accepted
   market data store (marketdata.api) ─▶ risk/adapters ─────────┤                           ▼
                                                                 ├──▶ risk.core.manager.review ◀── proposal ── strategy (Strategy SDK)
   backtest loop (risk_facts, SimLedger) ────────────▶ Facts ───┘            │
                                                                             ▼
                              app.services.run: signal file schema 3, Intents in the record, the review in risk.sqlite
                              backtest loop: the broker's queue
```

| Neighbour | Interface |
|---|---|
| The live stage (`app/services/run.py`) | `risk.api.accepted`, `code_check`, `facts_for`, `caps`, `limits`, `review`, `record_review`, `risk_figures` (its own figures in the schema-3 signal file the Engine writes) |
| The Strategy SDK (`risk/adapters/strategies.py`) | `strategy_sdk.api.fingerprint` of every strategy the account names, recorded at accept and checked before every run (Strategy SDK ADR 0003) |
| The backtest (`backtest/engine/loop.py`, `risk_facts.py`, `backtest/config.py`) | `risk.core` only: `parse_account`, `manager.review`, `manager.limits`, `drawdown.Stepper`, `volatility_cap` |
| The HPO engine | Through the backtest; a study's `account` file is part of every try's key |
| Portfolio record | Read-only, `portfolio.api.open_portfolio` (and the core's `nav_row`, `flow_between`, `view_of`, so each rule has one implementation) |
| Market data store | Read-only, `marketdata.api.MarketData` cut at the session |

## 4. Solution strategy

- **A chain of checks between strategy and execution,** as NautilusTrader's RiskEngine, LEAN's risk models and Zipline's
  trading controls do; trading states from Nautilus (active, sells only, halted).
- **A pure core over ports.** `risk/core` sees `Facts` and `ProposedOrder`s, never a file or a database; the adapters build Facts
  live, `backtest/engine/risk_facts.py` builds them in a backtest.
- **No state files.** The drawdown cap is replayed from the record's index on every live run; the backtest keeps one `Stepper`
  and adds a day a session, with the same code.
- **The owner's file, the owner's yes.** account.json is read only as accepted; the accepted texts are stored and parsed from the
  record, so a run never reads the files again after the check.

## 5. Building block view

### Level 1

```
risk/                      its own uv project (pyproject.toml, uv.lock; ADR 0009)
  core/                    standard library only
    account.py             account.json schema v1 -> frozen Account; AccountError lists every bad key path; pin_matches
    drawdown.py            CapState, Stepper (cushion or steps, floor lock, restartFrom), replay_drawdown, volatility_cap
    checks.py              State (the strategy part during a review), one class per check, CHECKS in order, run_chain
    forced.py              the risk manager's own sells: surveillance exits, then the invested-cap cut, riskiest first
    manager.py             caps, limits (LimitsView), review (Review with Verdicts)
    figures.py             risk_figures: its ladder, drawdown and exposure figures in a signal file (daily run and backtest)
    ports.py               ProposedOrder, Holding, Surveillance (and its one rule, Surveillance.of), Facts, ChargeModel
  store/sqlite.py          RISK_HOME/risk.sqlite: accepted versions and reviews, append-only, hash chains, triggers; check_home
  adapters/portfolio.py    the strategy part on a day (NAV, cash, quantities, own tickers, index) and the record's charges
  adapters/marketdata.py   closes, last closes, ADV, buckets, surveillance lists and their age, weekly rebalance days
  adapters/strategies.py   for accept: each named strategy's code fingerprint, and each entry loaded through the Strategy SDK
  home.py                  RISK_HOME, the current files, require_accepted (the gate every run passes)
  api.py                   the one entry point: accepted, code_check, facts_for, caps, limits, review, review_json, record_review
  cli.py, __main__.py      python -m risk accept | status [--json] | verify | check | show-limits [--portfolio NAME]
  errors.py                exit codes, Refused, the parser (a copy of app/cli.py's)
```

There is no risk image: `Dockerfile.live` copies `risk/` and sets `RISK_HOME=/data/risk`, a folder mounted at deployment.

### Level 2: the review (`risk/core/manager.py`)

`review(account, proposal, facts, session_caps=None)` in this order:

1. **Caps.** The drawdown cap (`replay_drawdown` over `facts.twr`, or the caller's `Caps` for the same last day) and the
   volatility cap. Invested cap = min(`maxInvestedPct`, drawdown cap, volatility cap); the reason of a cut names the one that
   binds (ties: drawdown, then volatility), `RISK_INVESTED_CAP` when neither is below 100%.
2. **State.** Base = min(NAV, `capitalCapInr`); invested and heat over every holding, one with no close today at the price
   NAV values it at (it warns `NO_ROW` and is never sold by a risk sell: ADR 0015); cash room = cash − `cashBufferPct` × base. Bad facts (NaN NAV, a ticker twice, two
   closes for one ticker) raise: an adapter fault, never a silent pass.
3. **Risk sells** (`forced.py`), unless halted refuses them: surveillance exits on the strategy part (only with fresh lists), then
   the cut of invested − cap × NAV, after the strategy's approved sells, riskiest first (no stop first by value, then rupees at
   risk, ties smaller bucket then ticker), whole names then at most one trim that reaches the top-up minimum. A strategy sell at
   least as large as a risk sell on the same ticker is made instead of it; a smaller one is `MERGED` into the risk sell
   (`MERGED_INTO_RISK_SELL`, its shares sold under the risk sell); a buy on that ticker is refused `RISK_OVERRIDE`.
4. **Strategy sells,** then **buys** in priority order through `CHECKS`.
5. **Verdicts** in processing order: risk sells, then sells, buys and malformed sides, each by priority, then by place in the
   proposal.

`CHECKS` (each `name` and `apply(order, state) -> (qty, rule)`; a check may only lower the quantity; the chain stops at 0):

| # | Check | Rule | Cuts or refuses when |
|---|---|---|---|
| 1 | `TradingState` | `TRADING_STATE` | the state is not active |
| 2 | `NoCapital` | `NO_CAPITAL` | NAV ≤ 0 |
| 3 | `DoNotTrade` | `DO_NOT_TRADE` | the ticker is in `doNotTrade` |
| 4 | `SurveillanceEntry` | `SURVEILLANCE`, `NO_SURVEILLANCE_DATA` | on GSM, T2T or ASM (at any stage, an unreadable one too: ADR 0015), or a band ≤ `blockEntryBandPct`; lists stale or undated |
| 5 | `NoStop` | `NO_STOP` | the buy has no stop |
| 6 | `NoPrice` | `NO_PRICE` | no close today |
| 7 | `BadStop` | `BAD_STOP` | stop not finite, below 0 or not below the close |
| 8 | `NameCap` | `NAME_CAP` | the position would pass its bucket's share of base |
| 9 | `InvestedCap` | `INVESTED_CAP` | invested would pass the invested cap × base |
| 10 | `HeatCap` | `HEAT_CAP` | open risk would pass `heatCapPct` × base |
| 11 | `Liquidity` | `LIQUIDITY` | above the bucket's share of ADV, or no ADV |
| 12 | `Cash` | `CASH` | the buy and its charges do not fit the cash room |
| 13 | `MaxOrder` | `MAX_ORDER` | above `maxOrderInr` |
| 14 | `MinOrder` | `MIN_ORDER` | below the new or top-up minimum (dropped) |
| 15 | `MaxOrdersPerDay` | `MAX_ORDERS_PER_DAY` | past the day's count (buys only) |

Outside the chain: `BAD_ORDER` (a side other than BUY or SELL, an empty ticker, a quantity not a whole number above 0, a priority
not a whole number, a stop not a number, a repeat ticker), `RISK_OVERRIDE`, `MERGED_INTO_RISK_SELL`, and for strategy sells `HELD_QTY` (trimmed to held), `OWN_PART`, `NOT_HELD`. A new limit is a new class
in `CHECKS` and a key in the schema (open/closed); `tests/risk/test_checks.py` keeps the order documented.

`limits(account, facts)` is the room after today's risk sells and before any strategy order: what `View.limits()` gives a
strategy (`LimitsView`: base, invested cap, the drawdown `CapState`, the volatility cap, name caps in rupees, heat and cash room,
the minimums, the blocked names, the trading state).

### Level 2: trading states

| State | Strategy buys | Strategy sells | Risk sells |
|---|---|---|---|
| `active` | through the chain | made | made |
| `sellsOnly` | refused `TRADING_STATE` | made | made |
| `halted` | refused `TRADING_STATE` | refused `TRADING_STATE` | refused `TRADING_STATE` (the verdicts show them) |

### Level 2: the drawdown cap (`risk/core/drawdown.py`)

`Stepper(rule, smallest)` steps one (day, index value) at a time; `state()` is the `CapState` after the last day (cap, drawdown, peak,
locked, lockedSince, rung, reason). `replay_drawdown` is a fresh Stepper over the whole series. Drawdowns are rounded to 6
decimals before comparing. Cushion: cap = 1 at a new high, else clamp(m × (maxDD − dd) ÷ (1 − dd), 0, 1); 0 locks, and so does a cap
under four smallest orders on an index still for 20 sessions. Steps: the old
ladder without its regime and NAV-above-minimum conditions (ADR 0011). A lock lifts only at a `restartFrom` after the lock and on
or before the day, which resets the peak. Empty and one-day series give 100%.

### Level 2: the store (`risk/store/sqlite.py`)

| Table | Rows | Columns |
|---|---|---|
| `schema_version` | one | `version` (1) |
| `accepted` | one per accepted version, numbered from 1 | `version_no`, `sha256` (files_hash of the texts), `account_text`, `values_json` (path -> text, plus one `code:<strategy>` -> fingerprint per strategy the account names, part of `sha256`), `accepted_at`, `prev_hash`, `row_hash` |
| `reviews` | one per portfolio, session and run (unique) | `seq`, `portfolio`, `asof`, `run_id`, `review_json`, `prev_hash`, `row_hash` |
| `heads` | one after every write | `seq`, `tbl`, `row_no`, `row_hash` |

- Hash chain per table: `row_hash = sha256(prev_hash + canonical JSON of the row's other columns)`, the first `prev_hash` 64 zeros.
- Triggers refuse UPDATE and DELETE on all four tables; no code under `risk/` updates or deletes (a test greps for it).
- `verify()` reports a row that does not match its hash or link, a gap in the numbers, a head that does not match its row, a last
  row the heads do not record (a deleted last row), and a missing or changed trigger. Every write runs `verify()` inside its
  `BEGIN IMMEDIATE` transaction and is refused while it fails.
- `accept` takes `expected_version`, the version the diff was shown against, and refuses if another was recorded since.
- Readers open the file read-only (`mode=ro`), which creates nothing. A read-only open that meets a hot journal (a writer killed
  mid-commit) first opens the file once for writing, which rolls the unfinished commit back.

## 6. Runtime view

### Accept

1. `cli.cmd_accept` reads account.json (UTF-8 with or without a byte order mark) and every values file it names; any refusal
   records nothing.
2. The code lock (`risk/adapters/strategies.py`): the fingerprint of every strategy the account names, from `STRATEGY_HOME`,
   joins the files as a `code:<strategy>` entry; then each entry (live, then each paper entry) is loaded with its settings through
   the Strategy SDK, and an entry the daily run would refuse (a strategy that does not load or whose own setup fails, settings
   that do not fit, a pin its version does not match) is refused before the question. That load imports the
   strategy and runs its `__init__`, so it runs in a process of its own with no secret and no home in its environment, as the
   daily run's does.
3. The record must verify. If the files and fingerprints hash to the last accepted version: "nothing to accept", exit 0 (a
   change to a strategy's code alone is a new version).
4. A unified diff per changed file or fingerprint against the last accepted texts; `Type yes to accept:` on stdin; anything but
   `yes` is exit 1.
5. `RiskStore.accept` re-parses, checks the values files are exactly those named and the fingerprints are those of the named
   strategies, and appends the version with its hash and head; then a backup to `RISK_HOME/backups/risk_<day>.sqlite`.

### Live review (`app.services.run`, once a trading day)

1. `risk.api.accepted()` before anything else: `require_accepted` checks the files against the last accepted version and that the
   record verifies, and returns the `Accepted` parsed from the stored texts. Not accepted: the mail line `ACCOUNT_NOT_ACCEPTED`,
   exit 1, nothing written.
2. `risk.api.code_check`: each strategy the account names must have the code fingerprint recorded at accept, checked before any
   of its code is imported; then each is loaded from `STRATEGY_HOME` with its accepted settings document (Strategy SDK), and its
   version must match the pin.
3. Per portfolio (live, shadow, then each paper `paper-<label>`): `facts_for` (the record as of the day's end, the store cut at
   the session, holdings with the strategy's stops); `limits` on those facts goes into the session's context (`ctx.limits`); one
   SDK session decides; its orders become `ProposedOrder`s with stops; `review`; the record's Valued NAV must equal `facts.nav`.
4. The signal file (schema 3: the review's orders as actions, `verdicts`, `riskSells`, `limits`, `account` {version, sha256}), the
   record's Intents, the review in `risk.sqlite` (`record_review`), and the go-live of the accepted strategy (portfolio ADR 0013).

### Backtest review (`backtest/engine/loop.py`, every session)

1. Fills at the open; then the simulated owner may restart a cap locked at 0% for `drawdownRestart.afterSessions` sessions (the
   account's `restartFrom` set to that session).
2. `Guard.caps` steps its `Stepper` over the days it has not seen (a fresh Stepper when the rule or the series' start changed).
3. The strategy decides with `View.limits()`; the proposal is its new orders plus every order still queued that no new order
   replaces (ADR 0012); `manager.review` with the session's facts (`risk_facts.facts`).
4. The review replaces the queue: approved and trimmed orders stay or go in, refused ones are dropped. Nothing unreviewed fills.

## 7. Deployment view

On Beast: `uv sync --frozen --project risk` makes its environment; the repository's `.venv` also holds it, because `app`,
`backtest` and `hpo` import it. `RISK_HOME` (for example `C:\Risk`) is a user environment variable the scheduled tasks inherit.
In the live image (`Dockerfile.live`) `RISK_HOME=/data/risk`, a mounted folder. CI runs `tests/risk` in the risk project's
environment and checks its lock (`.github/workflows/build.yml`).

## 8. Cross-cutting concepts

### Well-Architected pillars

- **Security.** No write path to account.json or a values file; accept needs a typed `yes` at the console (no flag skips it);
  hash chains, heads and triggers over accepted versions and reviews; the signal file carries the accepted version and its sha256,
  an anchor outside the database; RISK_HOME outside the public repository and OneDrive; strict parsing; strategies cannot import
  `risk`; a values file can hold only its strategy's settings (no back door for a limit); the own part is never sold (test).
- **Reliability.** The review is pure and deterministic (verdict order fixed); the drawdown state is rebuilt from the record, so
  there is no state file to lose; a failed fact read, an unaccepted file or a record that does not verify stops the run; a NaN or
  duplicate in the facts raises; a stale surveillance list blocks buys instead of reading as empty; a paper strategy's failure
  never stops the live signals.
- **Cost.** No new service or package; one SQLite file of a few MB a year.
- **Operational excellence.** Every verdict names its rule; `status`, `show-limits`, `verify` and `check`; the digest's review
  lines; one mail line per stop (`ACCOUNT_NOT_ACCEPTED`); the repository's exit codes; docs and ADRs.
- **Performance.** A session's review is a few orders through 15 checks. The live run replays the whole index (a few hundred days)
  for the limits and again for the review of each portfolio. The backtest, which reviews every session, keeps one `Stepper` per
  run and steps one day a session, works the caps out once a session and hands them to `limits` and `review` as `Caps`;
  `backtest.bench` stayed within the 10% budget of the baseline after this change.

### SOLID mapping

| Principle | Where |
|---|---|
| Single responsibility | account parsing, the drawdown rule, the checks, the forced sells, the store, the adapters: one module each |
| Open/closed | a new limit is a new `Check` class in `CHECKS` and a key in the schema; the manager does not change |
| Liskov | every check honours `Check.apply`'s contract: never returns more than it got |
| Interface segregation | a strategy sees only the read-only `LimitsView`; the core sees only `Facts` and `ChargeModel` |
| Dependency inversion | the manager depends on the ports, not on the portfolio or the store; live and backtest supply their own Facts |

## 9. Architecture decisions

| ADR | Decision |
|---|---|
| [0001](adr/0001-no-strategy-rule-in-the-risk-manager.md) | No strategy rule in the risk manager |
| [0002](adr/0002-account-json-hand-edited-decides-strategies.md) | account.json is hand-edited and decides which strategies run |
| [0003](adr/0003-additions-and-clash-resolutions.md) | The additions to Deba's draft and how the clashes were settled |
| [0004](adr/0004-every-setting-in-one-place.md) | Every setting lives in one place |
| [0005](adr/0005-rebuilt-from-scratch-portfolio-stays.md) | The risk manager is rebuilt from scratch; the portfolio stays |
| [0006](adr/0006-risk-manager-writes-forced-sells.md) | The risk manager writes forced sells; Deba places the orders |
| [0007](adr/0007-accept-command.md) | A change is used only after `python -m risk accept` |
| [0008](adr/0008-cushion-rule-over-the-stepped-ladder.md) | The cushion rule replaces the stepped ladder |
| [0009](adr/0009-risk-is-its-own-uv-project.md) | The risk manager is its own uv project |
| [0010](adr/0010-retire-live-rules-sizing-v1.md) | The live_rules_sizing_v1 study is retired |
| [0011](adr/0011-no-regime-condition-on-re-risking.md) | Re-risking no longer waits for a BULL or TREND regime |
| [0012](adr/0012-queued-orders-re-reviewed-each-session.md) | Queued backtest orders are reviewed again each session |
| [0013](adr/0013-shadow-reviewed-under-the-account.md) | The shadow portfolio is reviewed under the account |
| [0014](adr/0014-each-strategy-session-in-its-own-process.md) | Each strategy session runs in a process of its own |
| [0015](adr/0015-suspended-holdings-and-unreadable-stages.md) | A suspended holding fills the caps; an ASM name is blocked at any stage |

## 10. Quality requirements

### Quality scenarios

| Scenario | Expected |
|---|---|
| account.json saved half-way, or with a typo'd key | Refused by name (`not valid JSON (line, column)`, `unknown key: ...`), exit 1; never read as defaults |
| A strategy sends a buy with no stop, a zero quantity, or a sell of a stock it does not hold | `NO_STOP`, `BAD_ORDER`, `NOT_HELD`; the rest of the review goes on |
| The record has no index history yet, or one day | Drawdown and volatility caps 100%, no division by zero |
| A held stock has no close today (suspended) | `NO_ROW:<t>`, kept, no sale priced on a missing close; it still fills the invested and heat caps at the price NAV values it at, and `CAP_NOT_REACHED` when the other risk sells can't cover an excess |
| RISK_HOME unset, inside OneDrive or inside the repository | Refused naming the variable and the path |
| account.json edited after the last accept | The live run writes nothing, mails `ACCOUNT_NOT_ACCEPTED`, exit 1 |
| A row of risk.sqlite edited by hand | `verify` names the row; every write and every live run refused until it verifies |
| A strategy's folder edited after accept | The live run refuses before importing its code, mails `ACCOUNT_NOT_ACCEPTED` naming it, exit 1 |
| The backtest with the risk manager in the loop | `backtest.bench` within 10% of the baseline |

## 11. Risks and technical debt

- **Tamper evidence, not proof.** Someone who rewrites `risk.sqlite` whole (every hash, head and trigger) gets a file that
  verifies; the outside anchor is the signal files' version and sha256. A trigger added by hand is not reported (only missing or
  changed ones are).
- **Backups live beside the record.** `accept` and each review take an online copy to `RISK_HOME/backups` (30 days, the newest
  always), so a damaged file restores from the same disk; a disk loss needs Deba's own copy of RISK_HOME.
- **show-limits** prints the accepted limits only; the day's rupee figures need the record and the store, and are in the signal
  file's `limits`.
- **The live run refuses an old `ladder_state.json`** (`app/services/run.py` `stale_state`): a one-time migration check. It guards the
  old `app/risk` `state/` files (the ladder state and its CSVs) from before the portfolio record, which would otherwise sit next to
  a record whose NAV index starts again at 1.0. Delete the check, and this line, after the first live run on Beast.
- **`Accepted.values` inner objects are plain dicts**: a caller could change its own copy; the live run hands each strategy's
  process a copy of its settings over a pipe (ADR 0014), so the strategy never holds the accepted object.
- **`.claude/settings.local.json`** still allows the commands of the deleted package; it is Deba's permission file to edit.

- Each strategy session runs in a process of its own and hands its decision over as data (ADR 0014), so nothing a strategy changes in memory
  reaches the review, a signal file or the record. Not closed: that process runs as the same Windows user, so its code can still write to
  `RISK_HOME`, the portfolio record or a signal file on disk. Only another Windows user or a sandbox closes that. Until then the code fingerprint
  you accept is the guard: read a strategy's code before you accept it.

## 12. History

The risk manager replaced `app/risk/` (Oct 2026 to Dec 2026), whose design was `doc/Risk_Manager_TDD.md`, deleted in this change
(read it with `git show 936b483:doc/Risk_Manager_TDD.md`). That package mixed three things: the live_rules strategy's rules (then
`app/strategy/live_rules/`, now the sample strategy `examples/momentum_rotation` on the Strategy SDK), the account's limits (now
`risk/core`, from `app/config/risk.json`, now gone) and the live stage's plumbing and reports (now `app/services/` and the Evaluator,
settings in `app/config/engine.json`). The old stepped ladder survives as `drawdown.kind: "steps"` for comparison runs (ADR 0008).
