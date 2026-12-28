# Strategy SDK: architecture (arc42)

How the Strategy SDK is built, for whoever changes it. How to use it is in [guide.md](guide.md); each decision's reasons are in the
[decision records](adr/). It was built from the design Deba approved on Dec 23, 2026 (decisions S1 to S16), which replaced the
old strategy layer (`app/strategy`, `app/analyst` and the Friday target file) with one standalone package.

## 1. Introduction and goals

### What it does

`strategy_sdk/` runs a strategy, a Python class with ten required sections, for one portfolio and one session, the same way in
the daily run (live, shadow, paper), a backtest and an HPO try. It checks every section's answer, turns the strategy's targets
into whole-share orders with a stop for every buy and holding, and returns the decision with the facts of the day, the per-stock
trail and how long each step took. It holds no strategy rule, no account limit and no NAV of its own.

### Quality goals

| Priority | Goal | How |
|---|---|---|
| 1 | Correctness: never a wrong, empty or arbitrary output | Sixteen checks around every session (guide §10); a failed one withholds that strategy's signals for the day and names itself; every read stops at the run date (`LOOKAHEAD`) |
| 2 | Security: only the code and settings the owner accepted run | Strategies outside the public repository; the code lock at `python -m risk accept` (ADR 0003); typed, range-checked settings; imports from `.py` source only |
| 3 | Transparency | The trail of every stock, the checks, the facts and the step durations in every signal file and on the day's HTML page |
| 4 | Speed | A day's run within 5 minutes (about 4 s on Beast); one data load per day; scores over the whole price table at once |
| 5 | Ease of writing a strategy | Ten sections, ready-made blocks, `python -m strategy_sdk new`, refusals that name every gap at once |

### Stakeholders

Deba (writes or picks strategies, accepts them, places the orders); whoever writes a strategy (sees `Strategy`, the blocks and
the context); the daily run, the backtest, HPO and the risk manager (call `strategy_sdk.api`); the Engine to come (will pick and
run strategies from account.json through the same interface).

## 2. Constraints

- `strategy_sdk/` imports nothing from `app/`, `backtest/`, `hpo/`, `risk/`, the portfolio or market data; `strategy_sdk/core`
  imports only the standard library, numpy and pandas (`tests/app/test_conventions.py`, `tests/risk/test_boundary.py`).
- Callers use `strategy_sdk.api` and the package's public names only; a strategy uses the public names and never imports `risk`.
- `STRATEGY_HOME` is outside the repository (public) and outside OneDrive; refused by name otherwise.
- No third-party package beyond numpy and pandas; its own uv project (`strategy_sdk/pyproject.toml`).
- A strategy runs at most once a trading day: the market data is end of day.

## 3. Context and scope

```
              account.json (RISK_HOME)           STRATEGY_HOME
                      |                         strategies, _state
                      v                               |
  marketdata ---> app.services.run (daily) ----> strategy_sdk.api <---- backtest (engine) <---- hpo
  portfolio  --->   | LiveMarket port              |                    | PitMarket port
                    v                              v
               risk.api.review  <---------- Decision (orders, stops, trail, checks, durations)
                    |
                    v
      signal files, portfolio record, risk.sqlite, app.adapters.page page, email
```

| Neighbour | What passes |
|---|---|
| Market data (`marketdata.api`) | prices, the calendar, index closes, the size groups: through a port the caller builds (`app.adapters.market_port.LiveMarket`, `backtest.engine.sdk_strategy.PitMarket`) |
| Portfolio (`portfolio.api`) | holdings, cash, NAV and the charge estimate: the caller hands them in; the SDK never computes NAV |
| Risk manager (`risk.api`) | before the session the room (`ctx.limits`); after it the review of every order and its own sells; at accept the code fingerprint (`risk.adapters.strategies`) |
| Backtest and HPO | `strategy_sdk.api.backtest_runner` session after session; the settings and ranges HPO searches (`strategy_sdk.api.settings_space`) |
| Reports | the trail goes into the signal file; `app.adapters.page` renders it; `app.services.run` sends the email |

## 4. Solution strategy

| Goal | Approach |
|---|---|
| One code path | The same pipeline (`strategy_sdk.core.pipeline.run_session`) for every mode; callers differ only in the port they hand in |
| Strategies are easy to write and hard to get wrong | Required sections with fixed types; generic blocks; the SDK owns the plumbing (warm-up, data cut, orders, band, stops, checks, trail) |
| One job per layer | NAV and charges from the portfolio, limits and the review from the risk manager, data from market data, pass or fail from the evaluation |
| No surprise code | The loader imports a strategy's folder through its own finder from source only and fingerprints it before and after |

## 5. Building blocks

| Module | Job |
|---|---|
| `strategy_sdk.core.strategy` | `Strategy`, the ten sections, `check_class` (names every gap) |
| `strategy_sdk.core.params` | `Param` and `Settings`: typed settings with ranges, defaults, steps (HPO's grid) |
| `strategy_sdk.core.types` | `RunPlan`, `Universe`, `Ranked`, `RankRow`, `Exit`, `ExitPlan`, `Target`, `Targets`, `NoTradeBand`, `Order`, `Check`, `Decision` |
| `strategy_sdk.core.context` | `SessionContext` and the ports (`MarketPort`, `CalendarLike`, `HoldingLike`) |
| `strategy_sdk.contract` | `check_market_port`: the MarketPort rules every port must meet (ISO ascending rows, none after the day, float panels, bar columns, a read past the day refused, `first_day` the index's first close); the daily run's and the backtest's port suites both run it |
| `strategy_sdk.core.pipeline` | one session: the sections in order, the checks, targets to orders |
| `strategy_sdk.core.checks` | the check codes and `Checks` |
| `strategy_sdk.core.trace` | the per-stock trail |
| `strategy_sdk.core.state` | `StrategyState`, the strategy's memory (plain JSON) |
| `strategy_sdk.core.fingerprint` | sha256 over a strategy's folder |
| `strategy_sdk.core.schedules`, `universes`, `scores`, `ranking`, `signals` | the ready-made blocks |
| `strategy_sdk.loader` | `STRATEGY_HOME`, discover, load, settings files and documents |
| `strategy_sdk.runner` | `SessionRunner`: one strategy for one portfolio, memory kept between sessions |
| `strategy_sdk.store` | `StateStore`: each portfolio's memory between daily runs, in `STRATEGY_HOME/_state` |
| `strategy_sdk.api` | the one entry point for callers |
| `strategy_sdk.cli` | `list`, `check`, `fingerprint`, `new` |

## 6. Runtime view

### One session (`run_session`)

1. Checks: the data is ready (`DATA_NOT_READY`, which fails only when the caller passes the market data layer's status; neither
   the daily run nor the backtest does today) and enough sessions for the warm-up (`SHORT_HISTORY`); a day that does not run can
   still fail them.
2. `schedule`: a `RunPlan`, then, for a day that runs, the check that the orders' day and time fit the mode. A day that does not
   run returns the plan alone.
3. On a rebalance day: `universe`, `score`, `rank`, each answer checked and noted in the trail.
4. `exits`: sells and a stop for every holding (every day the strategy runs, so holdings are watched daily).
5. On a rebalance day: `weights`, then the targets become whole-share orders (rupee targets at the day's close, rounded down;
   exits win; the no-trade band; sells before buys).
6. Output checks; the decision with the facts, the trail and the durations. On any failure the memory is put back and
   `StrategyCheckFailed` carries the checks, the trail and the warnings so far.

### The daily run (`app.services.run`)

The code lock (each named strategy's fingerprint against the accepted one, before any import), the accepted settings documents
(`strategy_sdk.loader.load_document`), the version pin, the gate; then for live, shadow and each paper entry: the memory from
`STRATEGY_HOME/_state`, one session through `strategy_sdk.api.daily_runner`, the risk review, the record, the memory, the signal
file. Then the day's HTML page and the email. A failed strategy is named with its check; the risk manager's own sells still go
out and the others carry on.

### A backtest

`backtest.engine.sdk_strategy.SdkStrategy` wraps a `SessionRunner`: each engine session builds a context from the engine's view
(`PitMarket` cuts the run's data at the day), runs the session and hands the orders to the engine's risk step and broker. A run
starts on the strategy's first ready day, found by bisection over `RunPlan.ready`.

## 7. Deployment

The SDK is copied into the live image (`Dockerfile.live`, `STRATEGY_HOME=/data/strategies`, mounted); strategies never are. On
Beast it runs from the repository's environment; `STRATEGY_HOME` and `RISK_HOME` are folders outside the repository and OneDrive.

## 8. Cross-cutting concepts

- **No lookahead.** Every context read is cut at `ctx.day`; a port that hands a later row is refused (`LOOKAHEAD`). The backtest's
  look-ahead canary and `tests/examples/test_live_vs_backtest_port.py` (the live and backtest ports give the same reads and the
  same decisions) guard it.
- **Memory.** `ctx.state` is the only thing a strategy keeps between sessions; a failed session puts it back; the daily run saves
  it after the record and before the signal file, with the memory from before the day, so a rerun of the day starts where the
  first run started (`strategy_sdk.store`).
- **Settings.** Declared on the class; a settings file or accepted document is checked against them by name; HPO searches the
  declared ranges.
- **Versions.** `x.y.z`; an account.json entry pins a range such as `1.0.x`; `INTERFACE_VERSION` refuses a strategy built for another
  contract.

## 9. Decisions

See [adr/](adr/): sections and blocks (0001), STRATEGY_HOME (0002), the code lock (0003), one job per layer (0004), the sample in
`examples/` (0005), a failed check stops one strategy (0006), pass or fail outside the SDK (0007), memory per portfolio (0008),
cash with a reason (0009), rebalance days per strategy (0010), the daily HTML page (0011).

## 10. Quality scenarios

| Scenario | Response |
|---|---|
| A strategy leaves out `exits` | Refused at load and by `python -m strategy_sdk check`, naming every missing section |
| A strategy's file is edited after accept | The daily run refuses before importing it and mails `ACCOUNT_NOT_ACCEPTED` naming the strategy |
| A score is NaN for one stock | `BAD_SCORE`: no strategy orders that day; risk sells go out; the email names the check and the stock |
| A rebalance day leaves only cash | `EMPTY_DECISION` unless the strategy gives `cash_reason` |
| A day's data is late | The daily run's gate runs no session until the day's data is complete: it retries, and its final attempt fails the day. No caller passes the data status to a session today, so `DATA_NOT_READY` (which fails only when one does) does not fire |
| Five paper strategies | One data load for the day; each session about a second on Beast; the run time is in the email and on the page |

## 11. Risks and technical debt

- The import check is a guard against mistakes, not a sandbox: a strategy is Python and can do what Python can. The code lock and
  the private folder are what keep unknown code out.
- The code lock covers a strategy's own folder. Importing another strategy's module is refused, whatever was loaded before; code that
  reads another folder's file and runs it (`exec(open(...).read())`), puts that folder on `sys.path` or searches `sys.modules` gets round
  the lock, and an edit there goes unseen. Copy shared code into each strategy's folder.
- The callers build one store universe kind, `cap_buckets`; other store-built universes (top N by traded value, all NSE) need the
  ports to grow. A file universe works everywhere.
- Pass or fail stays in the backtest's evaluation and the HPO gate until the Evaluator layer is built (ADR 0007).

## 12. Glossary

| Term | Meaning |
|---|---|
| Section | one of the ten parts every strategy fills in |
| Block | a ready-made function a section may use |
| Session | one strategy, one portfolio, one day |
| Trail | the per-stock record of why each stock was in or out and what was decided |
| Label | an account entry's strategy and settings file, as `momentum_rotation.regime_weekly` |
| STRATEGY_HOME | the private folder of strategies and their memory |
