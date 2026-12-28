# Strategy SDK: user guide

How to write a strategy, check it, backtest and tune it, and put it live. How the SDK is built is in
[architecture.md](architecture.md); each decision's reasons are in the [decision records](adr/). A first strategy, step by step,
is in [tutorial.md](tutorial.md); the worked example, `momentum_rotation`, is in [examples.md](examples.md).

## 1. What it does

`strategy_sdk/` gives a strategy writer the building blocks for buy, sell and hold signals and their timing. A strategy is one
Python class with ten required sections; the SDK runs it the same way in the daily run (live, the shadow profile and every paper
entry), in a backtest and in an HPO try, checks every answer, and returns orders with a stop for every buy and holding, the facts
of the day, a trail that explains each stock, and how long each step took.

The SDK does not compute NAV, place orders, judge whether a strategy is good or hold any account limit: the portfolio gives the
holdings, cash and NAV, the risk manager reviews every order the SDK returns (and issues its own sells), you place the orders, and
whether a strategy passes is the backtest's evaluation and the HPO gate (an Evaluator layer will take this over, ADR 0007).

## 2. Install

The SDK is its own uv project with no dependency beyond numpy and pandas:

```
uv sync --project strategy_sdk
uv run --project strategy_sdk pytest -c strategy_sdk/pyproject.toml tests/strategy_sdk
```

The live run, the backtest and HPO import it from the root environment as well.

## 3. STRATEGY_HOME

Every strategy lives in a folder outside the repository (it is public) and outside OneDrive (a sync client can lock or roll back a
file mid-run). Set `STRATEGY_HOME` to that folder; the SDK refuses a home inside the repository or inside OneDrive, naming why.

```
STRATEGY_HOME\
  momentum_rotation\        the folder's name is the strategy's name
    strategy.py             exactly one Strategy subclass with that name; may import the folder's other modules
    regime.py               (relative imports: from . import regime; never another strategy's)
    universe.csv            files the strategy reads live in its folder, so the code lock covers them
    settings\               the settings files backtests and HPO name (--settings regime_weekly); the daily run reads the copy
                            in RISK_HOME\values\ that account.json names
  _state\                   each portfolio's saved strategy memory (the daily run writes it)
```

Folders whose names start with `_` or `.` are not strategies. Only the strategies account.json names run in the daily run; the
others are there for backtests and HPO.

## 4. Writing a strategy

`python -m strategy_sdk new NAME` writes a starting `strategy.py` that passes `check` and trades in a backtest; change it from
there. The ten sections, all required (a class that leaves one out is refused, naming every gap):

| Section | What it is |
|---|---|
| `name` | the folder's name: lower case letters, digits and `_`, starting with a letter |
| `version` | `x.y.z`; account.json pins it (`1.0.x`) and the daily run refuses another |
| `params` | the settings, each a `Param` with its type, range, default and a line of text; HPO searches these ranges |
| `warmup_days` | the sessions of history the strategy needs before it can trade (`SHORT_HISTORY` before then) |
| `schedule(ctx)` | a `RunPlan`: does it run today, does today rebalance, and when do its orders execute |
| `universe(ctx)` | a `Universe`: the eligible stocks with their group, and every stock left out with the reason |
| `score(ctx, universe)` | a pandas Series of one number per stock, over the whole price table at once |
| `rank(ctx, scores, universe)` | a `Ranked`: the stocks in order, which to hold and which to keep |
| `exits(ctx)` | an `ExitPlan`: sells of holdings and a stop for every holding |
| `weights(ctx, ranked, exits)` | `Targets`: a weight of the portfolio's value or whole shares per stock, with a stop for each buy |

A session runs them in that order. Exits come before weights, so the weights see what is being sold. A day that runs but does not
rebalance runs only the exits: holdings are watched every day, buys wait for the rebalance.

Not a section: `history_sessions()` gives the most sessions of history the strategy, with its settings, reads before a day. HPO
keeps that many sessions between the days a try is fitted on and the days it is checked on. It defaults to `warmup_days` and may not be fewer; a
strategy whose settings read further back (a longer look-back, a slower average) overrides it, as `momentum_rotation` does.

What a strategy keeps from one session to the next (a cooldown date, the last regime) goes in `ctx.state`; the SDK keeps it per
portfolio and puts it back as it was when a session fails. Facts for the record and the report (the market regime, for one) go in
`ctx.report(key, value)`; notes for the trail and the email in `ctx.warn(text)`.

### The context

A section reads the day's world from `ctx` (`strategy_sdk.core.context.SessionContext`). Every read stops at the run date: a data port that hands
a later row is refused (`LOOKAHEAD`).

| Read | Gives |
|---|---|
| `ctx.day`, `ctx.calendar`, `ctx.sessions(n)` | the run date, the trading calendar, the last n sessions |
| `ctx.prices(field, tickers, days=)` | a price panel: close, open, high, low, adj_close, volume, value |
| `ctx.bars(ticker, days=)` | one stock's own rows (a day without a row is not in it) |
| `ctx.index(name, days=)` | an index's closes (`NIFTY 50`) |
| `ctx.universe(kind)` | a universe the market data layer builds (section 5) |
| `ctx.holdings`, `ctx.held()`, `ctx.cash`, `ctx.nav` | the portfolio's holdings, cash and value, from the portfolio |
| `ctx.limits` | the risk manager's room before any order (name caps, heat, cash, minimum orders), to size buys inside it |
| `ctx.charge(side, value)` | the portfolio's estimate of one order's charges |
| `ctx.mode` | live, paper, shadow or backtest |
| `ctx.plan`, `ctx.eligible`, `ctx.ranked`, `ctx.exits_plan` | this session's answers of `schedule`, `universe`, `rank` and `exits` (None before that section ran, and `eligible` and `ranked` on a day without a rebalance) |
| `ctx.scratch` | working values one section leaves for a later section of the same session; never saved |
| `ctx.facts`, `ctx.unknown(tickers)` | what the sections reported this session; the tickers the market data layer has never heard of |

### The blocks

Ready-made blocks for the sections, imported as `from strategy_sdk import schedules, universes, scores, ranking, signals`; a
strategy may use them or write its own.

| Module | Blocks |
|---|---|
| `strategy_sdk.core.schedules` | `every(ctx, "daily" / "weekly" / "monthly")`, `on_weekdays`, `rebalances`, `is_week_end`, `is_month_end`, `next_session` |
| `strategy_sdk.core.universes` | `from_store`, `from_file`, `require_history`, `require_liquidity` |
| `strategy_sdk.core.scores` | `momentum`, `volatility`, `per_risk`, `moving_average`, `distance`, `above`, `drawdown`, `hit_rate`, `finite` |
| `strategy_sdk.core.ranking` | `top_n` (with `keep_rank` so held stocks stay while they rank high enough), `equal_weight`, `group_weights` |
| `strategy_sdk.core.signals` | `atr`, `true_range`, `trailing_stop` (an ATR trailing stop path), `stop_width`, `to_raw` |

### Settings

`params` declares each setting: `Param.int(low, high, default=, step=)`, `Param.float(...)`, `Param.choice(options, default=)`,
`Param.bool(default=)`. Inside the sections they are `self.p.<name>`. A settings file holds one strategy's settings:

```json
{"strategy": "momentum_rotation", "params": {"schedule": "monthly", "keep_rank": 20}}
```

A key it leaves out takes its default; an unknown key, a wrong type or a value out of range is refused, naming the file and the key.
A strategy may check settings together (shares that must add up to 1, for one) and refuse them the same way.

### Orders

The SDK turns the targets into orders: a weight is a rupee target at the day's close, bought or sold in whole shares rounded down,
so neither side overshoots; shares are taken as given. A holding no target names is kept (only the exits sell). Where an exit
sells a stock, a target that would buy it back is dropped. A no-trade band (`Targets.band`) leaves small changes to held stocks
alone. Sells go before buys; within a side, by priority and then in the strategy's own order. Minimum order sizes, name caps and
the rest are the risk manager's.

A rebalance day that ends with no orders and nothing held fails unless `Targets.cash_reason` says why cash is the strategy's choice.

## 5. Universes

- **From the market data layer:** `universes.from_store(ctx, "cap_buckets")`. In the daily run these are the market-cap size groups
  of market data's live cap buckets (`marketdata/config.json` `liveBuckets`) on the day; in a backtest, the size groups `backtest/config/backtest.json` loads (point in time, by
  traded value, or today's).
- **From a file:** `universes.from_file(ctx, path)` reads a CSV in the strategy's folder: a `symbol` column, an optional `group`
  (default `All`), and optional `from` and `to` days (inclusive) for when a stock was a member; a symbol may have several rows.
  A symbol the market data layer has never heard of is refused by name. A list with no dates is today's list: a backtest over
  earlier years then sees only stocks that survived to today, so it warns `SURVIVORSHIP_RISK`.

Then the filters: `require_history` (enough rows) and `require_liquidity` (enough traded value). Each block records why it left a
stock out (`NO_ROW`, `SHORT_HISTORY`, `ILLIQUID`, ...), so the trail shows why a stock was never scored.

## 6. Commands

```
uv run --project strategy_sdk python -m strategy_sdk list                  every strategy: name, version, fingerprint, settings, or why it does not load
uv run --project strategy_sdk python -m strategy_sdk check NAME [--settings FILE]   load one strategy, check its sections and a settings file
uv run --project strategy_sdk python -m strategy_sdk fingerprint NAME      the fingerprint `python -m risk accept` records
uv run --project strategy_sdk python -m strategy_sdk new NAME              write a starting strategy that passes check
```

Exit 0 when the command did what it says, 1 when it refused (the message names the problem); `list` prints every strategy and
exits 1 when any of them does not load. None of them reads a broker or places an order.

## 7. Backtest and tune

`backtest/config/backtest.json`'s `strategy` block names the strategy, its settings file (a name in its `settings/` folder, or a
path) and any setting to change:

```
uv run --project backtest python -m backtest.run --strategy NAME --settings SETTINGS
uv run --project backtest python -m backtest.run --set params.keep_rank=30   # one setting changed, in memory
```

`--settings` takes a settings file's name in the strategy's `settings/` folder, or a path; a run's label is `NAME.SETTINGS`.

Every order is reviewed against the account file the run names (default `backtest/config/accounts/default.json`), as in the daily
run. A run starts on the strategy's first ready day (`RunPlan.ready`) unless you give a start. An HPO study names the strategy and
which settings it searches; the ranges come from the strategy's own `params` (`doc/hpo/guide.md`).

## 8. Putting a strategy live or on paper

1. Copy the strategy's folder to `STRATEGY_HOME` and its settings file to `RISK_HOME\values\`.
2. Name it in `RISK_HOME\account.json`: `live` (one strategy) or an entry in `paper` (any number), each with its version pin and
   settings file.
3. Run `python -m risk accept`. It records the account, the settings files and the code fingerprint of every strategy the account
   names. The daily run refuses code or settings changed after that, before importing any of the code, and mails
   `ACCOUNT_NOT_ACCEPTED` naming the strategy; accept again after an edit.

The live entry runs on the portfolio `live` and its shadow on `shadow`; each paper entry on its own portfolio
`paper-<strategy>.<settings>`. Each keeps its own memory in `STRATEGY_HOME\_state\`. [examples.md](examples.md) shows both entries
for `momentum_rotation`.

## 9. The daily run

`python -m app.services.run` (21:45 IST): the gate (market data, portfolio sync, accepted account, unchanged code), then for the live
strategy, its shadow and each paper entry: one session, the risk manager's review, the signal file, the portfolio record. Each
strategy's schedule decides whether it runs and rebalances that day. The signal file carries the plan, the facts, every check, the
trail, the step durations and the risk manager's verdicts. The run then writes one HTML page for the day,
`app\data\risk\reports\report_<day>.html` (`app.adapters.page`): for each portfolio the plan, the facts, the orders with each
verdict, the trail of every stock, the checks, the warnings and the step durations. The email gives the run time against the
5-minute budget, the counts, any failed check and the page's name.

## 10. Checks

Every session's answers are checked. A failed check stops that strategy's signals for the day (the risk manager's own sells still
go out, the other strategies carry on) and the email names the check:

| Code | Fails when |
|---|---|
| `DATA_NOT_READY` | the caller passes the market data layer's status and it says the day is not complete; today neither the daily run nor the backtest passes it, so this check passes, and the daily run's gate holds its sessions until the day's data is complete |
| `SECTION_ERROR` | a section raised, returned the wrong type, or a value that does not fit; or `ctx.state` holds a value that can't be saved (a numpy value other than a float64, which is saved as a float; a date; NaN), named by its place |
| `SESSION_ERROR` | something outside the sections stopped the session: in a daily run also a session past its 5 minutes, or code that ended its process |
| `LOOKAHEAD` | a section was handed data after the run date |
| `SHORT_HISTORY` | fewer sessions up to the day than the warm-up |
| `CLOSE_NOT_LIVE` | a daily run plans orders at the close (it starts after the close) |
| `EXECUTE_DAY` | a daily run plans orders for a day that is not a later trading day |
| `EMPTY_UNIVERSE` | a rebalance day's universe is empty and the strategy gives no reason |
| `EMPTY_SCORE` | no stock has a score |
| `BAD_SCORE` | a score that is not finite, for a stock outside the universe, or repeated |
| `BAD_EXIT` | an exit of a stock not held or of more shares than held; a stop that is not a price above 0 |
| `BAD_TARGET` | a weight outside 0 to 1, weights above 1 in all, shares worth more than the portfolio, a target that sells more of a stock than its exit does |
| `NO_NAV` | weight targets on a portfolio whose value is not above 0 |
| `MISSING_PRICE` | a stock an order needs has no price on the run date |
| `MISSING_STOP` | a buy without a stop, or with a stop not below its price |
| `EMPTY_DECISION` | a rebalance day ends with no orders and nothing held, and no `cash_reason` |

The daily run gives each portfolio's strategy a process of its own, which ends after the session with every thread and process the strategy
started. A strategy sees nothing of the run there but its context: market data, the calendar, its holdings, cash, NAV, room and memory. A
`print` goes to the run's stderr. A backtest runs the strategy in its own process, so `os._exit` there ends the backtest.

## 11. Troubleshooting

| You see | Do |
|---|---|
| `STRATEGY_HOME` refused | point it at a folder outside the repository and outside OneDrive |
| `does not load: ... missing schedule` | fill in every section; `python -m strategy_sdk check NAME` lists every gap at once |
| `ACCOUNT_NOT_ACCEPTED` naming a strategy's code | the folder changed since `python -m risk accept`: accept again, or put the accepted code back |
| `CHECK_FAILED:SHORT_HISTORY` in a backtest | start later, or lower the warm-up the settings need |
| `SURVIVORSHIP_RISK` | the universe file has no dates: add `from` and `to` for past members, or read the backtest with care |
| `STATE_NEW` in the email | the portfolio's first run, or its saved memory was lost: check `STRATEGY_HOME\_state\` |
