# 5. Inject dependencies instead of patching them

Date: 2026-12-12

## Status

Accepted (12 Dec 2026).

Amended by risk ADRs 0001 and 0005 (22 Dec 2026): `decide()` now lives in `app/strategy/live_rules/rules.py` and the live call
is `app.services.run`; the loop also receives the account and its charge model, and the risk manager's review is injected the
same way (no patching).

Amended (27 Dec 2026, docs audit): `app/strategy/` and its registry are gone. The strategy is a Strategy SDK folder in
`STRATEGY_HOME` loaded by `strategy_sdk.api.load` and run through `strategy_sdk.api.backtest_runner`; the engine's protocols are
`Strategy`, `View` and `LimitsLike` (`backtest/engine/strategy.py`), `Slippage` (`backtest/engine/execution.py`) and
`FillFeed`/`FillLedger` (`backtest/engine/broker.py`); there is no `StoreLike`. With one worker every `--compare` case runs in the
parent process, one after another, sharing one market data store object.

Amended (28 Dec 2026, migration): `backtest/engine/strategy.py` is gone. Only SDK strategies run, so the `Strategy`, `View` and
`LimitsLike` protocols went with it; `Order` and `Decision` are in `backtest/engine/orders.py`, and the loop's `View` class is the
session view `SdkStrategy` reads.

## Context

The old engine ran the live `app.risk.run.decide()` by swapping `load_state` and `read_nav` process-wide with
`unittest.mock.patch` and passing fake paths; `decide()` also read the live `analyst_status.json` every simulated day.
Patching hides the real inputs of a call, breaks when the patched names move, and is unsafe with concurrent runs.

## Decision

`decide()` takes its state and NAV history as arguments; the live `run()` loads them from disk and passes them in (the list of
untracked names is read by `run()`, not `decide()`). In the engine every collaborator is an argument: the loop receives the
feed, strategy, broker, ledger, sessions, dividends, surveillance and calendar; the broker receives its execution models; the
strategy is built from the registry with the run's configs. Collaborators are typed as Protocols (`Strategy`, `View`,
`StoreLike`, `Slippage`), so a model can be replaced without touching the loop.

## Consequences

- No `mock.patch` in the engine or the strategy. The live call's signature changed with no change in behaviour; the app's
  parity tests guard it.
- Each `--compare` case runs in its own process with its own objects; nothing global is shared.
- Tests build components directly with small fakes.
