# Strategy SDK: your first strategy

A step-by-step walk from an empty folder to a strategy on paper. Each step ends with something that runs. The reference is
[guide.md](guide.md); the larger worked example is `momentum_rotation` ([examples.md](examples.md)).

## 1. Make the folder

Set `STRATEGY_HOME` to a folder outside the repository and outside OneDrive (in cmd: `set STRATEGY_HOME=C:\Strategies`), then:

```
uv run --project strategy_sdk python -m strategy_sdk new weekly_momentum
uv run --project strategy_sdk python -m strategy_sdk check weekly_momentum
```

`new` writes `STRATEGY_HOME\weekly_momentum\strategy.py` with all ten sections filled in, and `check` loads it and prints its
settings. The rest of this page changes that file one section at a time; run `check` after each change.

## 2. Name, version, settings, warm-up

```python
class WeeklyMomentum(Strategy):
    name = "weekly_momentum"          # the folder's name
    version = "0.1.0"                 # account.json pins it, as 0.1.x
    params = {
        "lookback_days": Param.int(63, 252, step=21, default=126, doc="momentum window in sessions"),
        "top_n": Param.int(2, 20, default=5, doc="stocks to hold"),
        "atr_multiplier": Param.float(2.0, 5.0, step=0.5, default=3.0, doc="trailing stop width in ATRs"),
    }
    warmup_days = 260                 # sessions of history before it can trade
```

Each `Param` gives a type, a range and a default; inside the sections a setting is `self.p.top_n`. HPO searches these ranges, and
a settings file that gives a value outside them is refused by name.

## 3. When it runs: schedule

```python
    def schedule(self, ctx):
        return schedules.every(ctx, "weekly")
```

It runs every trading day (so the exits watch holdings daily) and rebalances on the week's last session; orders execute at the
next session's open. For a monthly strategy use `"monthly"`; for your own rule return a `RunPlan` yourself.

## 4. What it may buy: universe

```python
    def universe(self, ctx):
        groups = universes.from_store(ctx, "cap_buckets")
        return universes.require_history(ctx, groups, self.p.lookback_days + 1, "adj_close")
```

The size groups on the day, keeping only stocks with enough history. Every stock left out carries its reason into the trail. To
trade your own list instead, put `universe.csv` in the strategy's folder (a `symbol` column, optional `group`, `from`, `to`) and
use `universes.from_file(ctx, Path(__file__).parent / "universe.csv")`, adding `from pathlib import Path` at the top of the file.

## 5. Score and rank

```python
    def score(self, ctx, universe):
        closes = ctx.prices("adj_close", sorted(universe.members), days=self.p.lookback_days + 1)
        return scores.finite(scores.momentum(closes, self.p.lookback_days))

    def rank(self, ctx, scores_, universe):
        return ranking.top_n(scores_, universe, self.p.top_n, held=ctx.held())
```

`score` works on the whole price table at once and returns one number per stock. `top_n` picks the best `top_n`; give it
`keep_rank=` to let a held stock stay while it still ranks that high, so the portfolio turns over less.

## 6. Exits and stops

```python
    def exits(self, ctx):
        stops, sells = {}, {}
        for h in ctx.holdings:
            bars = ctx.bars(h.ticker, days=260)
            if bars.empty:
                continue
            path = signals.trailing_stop(bars["high"], bars["low"], bars["close"], h.opened, self.p.atr_multiplier, 20, 0.05, 0.25)
            stop = path.on(ctx.day)
            if stop is not None and math.isfinite(stop):
                stops[h.ticker] = stop
                if bars["close"].iloc[-1] <= stop:
                    sells[h.ticker] = Exit("STOP")
        return ExitPlan(sells, stops)
```

Every holding its prices give a stop for gets one (the risk manager uses them for its heat cap); a close at or below the stop
sells. `ctx.bars` gives the stock's own rows, so a day it has no bar is left out, not a gap (`ctx.prices` has a row for every
session, with NaN where a stock has no bar). A holding with no rows is skipped, and a stop that is not a finite number (no close
on the day, for one) is left out, because a stop that is not a price above 0 fails `BAD_EXIT` for the whole strategy; the SDK
then warns `NO_PRICE` and `NO_STOP` for that holding instead. To sell what no longer ranks, read `ctx.ranked` on a rebalance day and
add an `Exit("DROP")`.

## 7. Weights

```python
    def weights(self, ctx, ranked, exits):
        picked = [r.ticker for r in ranked.picked()]
        closes = ctx.prices("close", picked, days=1).iloc[-1] if picked else {}
        stops = {t: float(closes[t]) * 0.90 for t in picked}
        return ranking.equal_weight(ranked, total=0.95, stops=stops)
```

Equal weights over the picks with 5% kept in cash, each buy with a first stop 10% under the day's close. The SDK turns the weights
into whole-share orders; the risk manager then trims or refuses what breaks the account's limits. To size by risk instead, read
`ctx.limits` and return `Targets([Target(ticker, group, shares=n, stop=stop), ...])`, adding `Target, Targets` to the file's
`from strategy_sdk import` line.

## 8. Backtest it

Give it a settings file, `STRATEGY_HOME\weekly_momentum\settings\default.json` (an empty `params` takes every default):

```json
{"strategy": "weekly_momentum", "params": {}}
```

```
uv run --project backtest python -m backtest.run --strategy weekly_momentum --settings default --losses
```

The run reviews every order against `backtest/config/accounts/default.json`, starts on the first day the strategy is ready, and
writes `backtest/data/runs/run_*.json` and `.html`, labelled `weekly_momentum.default`. A failed check is counted in the run's
warnings as `CHECK_FAILED:<code>`. `--set params.top_n=8` changes one setting for one run.

## 9. Put it on paper

1. Write `RISK_HOME\values\weekly_momentum.json`: `{"strategy": "weekly_momentum", "params": {}}`.
2. Add an entry to `paper` in `RISK_HOME\account.json`:
   `{"strategy": "weekly_momentum", "pin": "0.1.x", "values": "values/weekly_momentum.json", "startCapitalInr": 100000}`.
3. Run `python -m risk accept` and type `yes`.

From the next daily run it trades on its own portfolio `paper-weekly_momentum.weekly_momentum`, with its own signal files under
`app\data\risk\paper\` and its own section on the day's HTML page. Change the code and the run stops naming it until you accept
again.
