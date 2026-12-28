# 10. The live_rules_sizing_v1 study is retired

Date: 2026-12-22

## Status

Accepted (made during the build, Task 8b, 2026-12-22; open to Deba's correction).

Amended (27 Dec 2026, docs audit): `STRATEGY_KEYS` and the live_rules strategy are gone; a study tunes a Strategy SDK strategy's
declared settings (hpo ADR 0009 is superseded), and the only study is `hpo/studies/vol_adjusted_monthly_core_v1.json`.
`hpo/tries.json` holds no live_rules_sizing_v1 tries.

## Context

`hpo/studies/live_rules_sizing_v1.json` tuned live_rules' sizing, including the two minimum orders (`sizing.minNewOrderInr` and
`sizing.minAdjustmentInr` with their NAV shares). Those are now account.json's `minOrder`, Deba's limit, not a strategy setting
(ADRs 0001 to 0004): no study may tune them, and the keys no longer exist in the strategy's configs.

## Decision

The study file is deleted. Studies tune only a strategy's own settings (its `STRATEGY_KEYS`); every try runs under an account
file, whose SHA-256 is part of the try's key and the study's fingerprint.

## Consequences

- live_rules has 29 tunable settings (was 43) and no min-order constraint.
- Its tries stay in `hpo/tries.json` (the lifetime ledger only grows); it cannot be resumed.
- To see how a smaller minimum order behaves, run the backtest with an account copy whose `minOrder` is lower (`--account FILE`).
