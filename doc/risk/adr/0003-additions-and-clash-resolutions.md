# 3. The additions to Deba's draft and the clash resolutions

Date: 2026-12-22

## Status

Accepted (Deba, 2026-12-22). Decided: Deba ("Yes, as suggested"), on the risk thread's proposal of five additions and seven clash
resolutions to his account.json draft.

Amended (27 Dec 2026, docs audit): live_rules and simple are now one Strategy SDK strategy, `momentum_rotation` 1.0.0, with the
settings files `regime_weekly` and `vol_adjusted_monthly` (`examples/momentum_rotation/`). A paper portfolio is
`paper-<label>`, the label being the strategy and its settings file's name (`paper-momentum_rotation.vol_adjusted_monthly`), so one
strategy can run on paper with several settings files (`risk/core/account.py`).

## Context

Deba's draft held the version, the live strategy (pin and values file), the paper list, `capitalCapInr`, the stepped ladder
(10/15/20/25% drawdown to 75/50/25/0% invested, `reRiskAfterWeeks` 2), `maxInvestedPct`, `heatCapPct`, `cashBufferPct`,
`minOrder`, `nameCapPct` by bucket, liquidity and surveillance. Some needs were missing (a way to stop trading, an order-size
ceiling, a blocklist), and the draft clashed with how strategies, backtests and HPO worked.

## Decision

Additions: `tradingState` (`active`, `sellsOnly`, `halted`, from NautilusTrader's trading states); the drawdown rule's
`restartFrom` and re-risk pace; `maxOrderInr` and `maxOrdersPerDay` (null is off); `doNotTrade`; `surveillance.maxListAgeDays`.

Clashes settled:

1. Strategies send a stop with every buy and for every holding, so the heat cap and the riskiest-first cut can be worked out.
2. Backtests and HPO run under account.json or a named test copy; these keys leave every strategy's tunables.
3. Strategy versions are `x.y.z` (live_rules 1.0.0, simple 0.3.0); account.json pins them (`1.0.x`).
4. Values files sit in the protected folder (`RISK_HOME/values/`) and are accepted with account.json.
5. `capitalCapInr`: buys are sized on min(NAV, cap); a NAV grown past the cap is never sold down.
6. Paper strategies get their own record portfolios (`paper-<strategy>`); the shadow stays.
7. The review trims to liquidity, drops orders below the minimum and trims buys to keep the cash buffer.

## Consequences

- The schema in `risk/core/account.py` is the draft plus these keys; the drawdown block later became the cushion rule
  (ADR 0008), with the steps kept for comparison.
- A pin mismatch stops the live run naming both versions.
- HPO studies made before the change no longer resume (the limit keys left the tunables, so the config hash changed); the
  live_rules_sizing_v1 study was retired (ADR 0010).
