# 3. Strategies own their limits; a study can only narrow them

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026).

Amended (27 Dec 2026, docs audit): `app/strategy/`, `TunableParam`, `tunables()`, `read_params()`, `apply_params()`,
`live_rules` and `regime.minRows` are gone. A strategy now declares its settings and limits as Strategy SDK `Param`s in its
`params` section, read with `strategy_sdk.api.settings_space` (`hpo/adapters/swing.py`'s `SwingTunable`), so every SDK
strategy is tunable; the SDK declares no constraints between settings, and a combination the strategy refuses when it is
built (`SettingsInvalid`) is a failed try. Nothing in `strategy_sdk/` imports `hpo`. The narrowing rule and the plateau's
use of the strategy's limits still hold.

## Context

A tuner that can set any number to anything will find nonsense that happens to fit the past. The limits of each setting
belong with the strategy that uses it, not in a tuning file that can drift from the code. The old `params.json` held 43
settings with limits that Deba had confirmed.

## Decision

Each strategy declares its tunable settings and hard limits in `app/strategy/` as plain data: `TunableParam` (key, the
config it writes, the paths it writes, int or float, low, high, step) and `LinearConstraint`, through `tunables()`,
`read_params()` and `apply_params()`. A study may name at most 8 of them and may narrow each one's low and high, never
widen them and never leave the step grid. A strategy with no `tunables()` can't be tuned.

## Consequences

- `live_rules` carries the 43 settings of the old `params.json`, with the sizing minimums' highs widened to 30,000 and
  15,000 so today's live values are inside, and one constraint (minimum adjustment no larger than minimum new order).
- `apply_params` writes the paths, raises settings the values imply (`regime.minRows` follows the slowest regime window),
  checks the constraints and runs the app's own validators, so a bad combination is refused before a run.
- `app/strategy/` imports nothing from `hpo`; the adapter turns the plain data into the core's search space.
- The plateau check takes neighbours within the strategy's limits, not the study's narrower box.
