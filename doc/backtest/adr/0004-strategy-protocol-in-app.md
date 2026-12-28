# 4. A strategy protocol in the app's strategy layer

Date: 2026-12-12

## Status

Accepted (Deba: "the engine runs any strategy added in the strategy code"; 12 Dec 2026).

Superseded (27 Dec 2026, docs audit) by the Strategy SDK (`doc/strategy_sdk/architecture.md`, `doc/strategy_sdk/adr/`): there is no
`app/strategy/`; the engine's protocol is in `backtest/engine/strategy.py`, and a strategy is a Strategy SDK folder in
`STRATEGY_HOME` loaded by `strategy_sdk.api.load` and run by `backtest/engine/sdk_strategy.py`. The body is history.

## Context

The old engine could only run the live rules, reached through `decide()` with patched readers. New strategy ideas had to be
expressed as config overlays. Deba wants each strategy to own its ranking, exits, sizing, drawdown ladder, risk cap and
surveillance blocks, with no shared guards in the engine.

## Decision

`app/strategy/base.py` defines the interface as `typing.Protocol`s and data classes:

- `Strategy`: `name`, `version`, `on_session(view) -> Decision`;
- `View`: a read-only, as-of view of one session (`asof`, `rebalance`, `store`, `cash`, `cal`, `surveillance`, `members()`,
  `panels()`, `bench_close()`, `index_closes()`, `book()`, `open_orders()`);
- `Decision`: the orders, the NAV row, warnings and an optional signal; `Order`: ticker, bucket, side, quantity, reason,
  priority.

`app/strategy/registry.py` maps a name to a factory (`STRATEGIES`, `strategy_for`), as `RANKERS` does for rankers; the backtest
picks the strategy by `strategy.name` in `backtest.json` or `--strategy`. `app/strategy/live_rules.py` (`LiveRules`, name
`live_rules`) is the default. The package lives in `app/`, not in `backtest/`, and imports nothing from `backtest`.

## Consequences

- The engine owns no trading rule. A new strategy is a class and one registry line (guide, "Adding a strategy").
- The live pipeline does not run `app/strategy/` yet; switching the live run to the registry is out of scope.
- Two strategies are registered (`app/strategy/registry.py`): `live_rules` and `simple`. `simple` is `live_rules` on the
  simple design's config, with its own tunable settings and a build-time check of the design's fixed settings; the HPO study
  `simple_core_v1` uses it. The overlays `backtest/config/simple*.json` instead run `live_rules` on that config; each sets
  `strategy.label` (`simple`, `simple_keep30`, `simple_no_small`), which names the run, its files and its holdout entry
  (ADR 13), while `strategy.name` stays `live_rules`.
- Warm-up is the strategy's business (a `warmup_sessions` attribute was planned but is not part of the protocol): `live_rules` sits in cash
  while the regime is Unknown, and the runner starts at the first known regime and checks `regime.minRows` before a run.
