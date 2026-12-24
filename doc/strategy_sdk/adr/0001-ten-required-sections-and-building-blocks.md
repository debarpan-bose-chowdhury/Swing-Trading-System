# 1. Every strategy fills in ten required sections, built from blocks

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: Deba chose building blocks ("Building blocks") and that the SDK binds a strategy's writer to implement every necessary section ("SDK will bound the the developer of the strategy to implement all the neccessery sections"); the free-form method was dropped ("Drop it"). Ranking and timing belong to the strategy ("Ranking and timings are part of strategy and should be updated by one who implement the strategy and sdk should provide the buulding block for the same").

## Context

The old strategy was one free-form class tied to the live run's internals: a new strategy meant editing the live run, and nothing showed which part of a decision came from where. Platforms read on Dec 23 (QuantConnect LEAN, Freqtrade, NautilusTrader, Zipline, Backtrader) split a strategy into universe, scores, portfolio construction and risk, declare settings on the class and run one code path for backtest and live.

## Decision

- A strategy is a `Strategy` subclass with four attributes (`name`, `version`, `params`, `warmup_days`) and six methods (`schedule`, `universe`, `score`, `rank`, `exits`, `weights`). A class missing any is refused at load, naming every gap.
- Each method returns a fixed type (`RunPlan`, `Universe`, a Series, `Ranked`, `ExitPlan`, `Targets`); the pipeline checks each answer.
- Ready-made blocks (`strategy_sdk.schedules`, `universes`, `scores`, `ranking`, `signals`) cover the common cases; a strategy may write its own.
- The SDK owns the plumbing: the warm-up, the data cut at the run date, targets to whole-share orders, the no-trade band, a stop for every buy and holding, the checks, the trail and the step durations.

## Consequences

- Any strategy runs the same way live, on paper, in the shadow profile, in a backtest and in HPO, and the Engine to come can run it by name.
- The trail can say for every stock which section decided what.
- A strategy that needs another shape of decision changes the SDK's contract (`INTERFACE_VERSION`), not the callers.
