# Strategy SDK examples

Worked examples for the Strategy SDK. They are not part of the SDK package (`strategy_sdk/`): the SDK gives the building blocks,
and each strategy, its rules and its settings files belong to whoever writes it.

## momentum_rotation

The sample strategy: a market regime from the NIFTY 50, momentum ranking inside the cap buckets, stops, tax deferral and a cooldown.
Its code is in `examples/momentum_rotation/` and its two settings files in `examples/momentum_rotation/settings/`:

| Settings file | What it is | Example account entry |
|---|---|---|
| `regime_weekly.json` | weekly rebalance, regime-driven exposure (the former live_rules) | live |
| `vol_adjusted_monthly.json` | monthly rebalance, volatility-adjusted ranking (the former simple) | paper |

The repo's backtest accounts (`backtest/config/accounts/`) name the same two entries, so backtests and HPO run under the account the
example describes.

### Putting it live (on the machine that runs the daily run)

1. Copy `examples/momentum_rotation/` (with `settings/`, without `__pycache__/`) to `STRATEGY_HOME/momentum_rotation/`.
   STRATEGY_HOME is a folder outside the repository and outside OneDrive. Backtests and HPO read the settings files from
   `settings/` there; they are part of the strategy's fingerprint, so editing one needs step 4 again.
2. Copy the two settings files to `RISK_HOME/values/`.
3. Name them in `RISK_HOME/account.json`:

   ```json
   "live": {"strategy": "momentum_rotation", "pin": "1.0.x", "values": "values/regime_weekly.json", "since": null},
   "paper": [{"strategy": "momentum_rotation", "pin": "1.0.x", "values": "values/vol_adjusted_monthly.json", "startCapitalInr": 100000}]
   ```

4. Run `python -m risk accept`. It records the account, the settings files and the strategy's code fingerprint; the daily run
   refuses to run code or settings that changed after it.

The live entry runs on the portfolio `live`, its shadow on `shadow`, and the paper entry on its own portfolio
`paper-momentum_rotation.vol_adjusted_monthly` (an entry's label is the strategy and its settings file's name). Each portfolio keeps
its own strategy memory in `STRATEGY_HOME/_state/`.
