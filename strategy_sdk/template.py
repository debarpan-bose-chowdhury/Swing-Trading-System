"""The strategy `python -m strategy_sdk new NAME` writes: every section filled in with the SDK's blocks, small enough to read in a
minute and change from there. {name} and {class_name} are filled in."""

TEMPLATE = '''"""{name}: a starting point made by `python -m strategy_sdk new`. Every section is required; change any of them."""

import math

from strategy_sdk import Exit, ExitPlan, Param, Strategy, ranking, schedules, scores, signals, universes

class {class_name}(Strategy):
    name = "{name}"
    version = "0.1.0"
    params = {{
        "lookback_days": Param.int(63, 252, step=21, default=126, doc="momentum window in sessions"),
        "top_n": Param.int(2, 20, default=5, doc="stocks to hold"),
        "atr_multiplier": Param.float(2.0, 5.0, step=0.5, default=3.0, doc="trailing stop width in ATRs"),
    }}
    warmup_days = 260

    def schedule(self, ctx):
        return schedules.every(ctx, "weekly")

    def universe(self, ctx):
        groups = universes.from_store(ctx, "cap_buckets")  # the size groups on the day (a backtest: the run's universe)
        return universes.require_history(ctx, groups, self.p.lookback_days + 1, "adj_close")

    def score(self, ctx, universe):
        closes = ctx.prices("adj_close", sorted(universe.members), days=self.p.lookback_days + 1)
        return scores.finite(scores.momentum(closes, self.p.lookback_days))

    def rank(self, ctx, scores_, universe):
        return ranking.top_n(scores_, universe, self.p.top_n, held=ctx.held())

    def exits(self, ctx):
        stops, sells = {{}}, {{}}
        for h in ctx.holdings:
            bars = ctx.bars(h.ticker, days=260)  # the stock's own rows: a day it has no bar is left out, not a gap
            if bars.empty:
                continue  # no price yet: the holding keeps its stop and the SDK warns NO_PRICE
            path = signals.trailing_stop(bars["high"], bars["low"], bars["close"], h.opened, self.p.atr_multiplier, 20, 0.05, 0.25)
            stop = path.on(ctx.day)
            if stop is not None and math.isfinite(stop):
                stops[h.ticker] = stop
                if bars["close"].iloc[-1] <= stop:
                    sells[h.ticker] = Exit("STOP")
        return ExitPlan(sells, stops)

    def weights(self, ctx, ranked, exits):
        picked = [r.ticker for r in ranked.picked()]
        closes = ctx.prices("close", picked, days=1).iloc[-1] if picked else {{}}
        stops = {{t: float(closes[t]) * (1 - 0.10) for t in picked}}  # a buy's first stop: 10% below the day's close
        return ranking.equal_weight(ranked, total=0.95, stops=stops)
'''
