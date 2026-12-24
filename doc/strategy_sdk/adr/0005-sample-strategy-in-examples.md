# 5. momentum_rotation is the sample, kept in `examples/`

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: "we dont need to build live_rules and simple seperately as their purpose is same"; one strategy with two settings files ("One strategy, two settings files"); names momentum_rotation, regime_weekly and vol_adjusted_monthly; "Momentum strategy is a sample strategy"; "Put momentum_rotation live on regime_weekly and on paper with vol_adjusted_monthly these should act as example and should not be part of strategy SDK."

## Context

Two strategies, live_rules and simple, ran the same rules on different values. Their rules (market regime, bear-market score, tax deferral, cooldown) are one strategy's, not building blocks.

## Decision

- `examples/momentum_rotation` replaces both, with `settings/regime_weekly.json` (the former live_rules) and `settings/vol_adjusted_monthly.json` (the former simple). It is outside the SDK package; its rules are not SDK blocks.
- It had to make the same orders, quantities and stops as the old code: the golden engine cases and a full-history run on Beast (2008 to 2026) matched with no difference before the old code was removed.
- The repo's backtest accounts name it live on regime_weekly and on paper with vol_adjusted_monthly, as Beast's account.json will.

## Consequences

- The tests and the docs have one worked example of every section.
- Beast's live copy lives in `STRATEGY_HOME`, never run from `examples/`.
