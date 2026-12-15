"""live_rules' tunable settings, the one source of their paths, limits and steps: 43 settings, first taken from the limits Deba
confirmed in the old backtest/config/params.json, with the sizing minimums' upper limits widened to 30,000 and 15,000 so today's
live values are inside (spec call 7). One constraint: a minimum adjustment no larger than a minimum new order.
"""

from app.strategy.tunable import LinearConstraint, TunableParam

PARAMS: tuple[TunableParam, ...] = (
    TunableParam("selector.lookback.BULL", "analyst", ("strategies.BULL.*.lookback",), "int", 63, 189, 21),
    TunableParam("selector.lookback.TREND", "analyst", ("strategies.TREND.*.lookback",), "int", 126, 210, 21),
    TunableParam("selector.lookback.WEAK", "analyst", ("strategies.WEAK.*.lookback",), "int", 42, 126, 21),
    TunableParam("selector.lookback.BEAR", "analyst", ("strategies.BEAR.*.lookback",), "int", 42, 84, 21),
    TunableParam("selector.topN.BULL", "analyst", ("strategies.BULL.*.top_n",), "int", 1, 4, 1),
    TunableParam("selector.topN.TREND", "analyst", ("strategies.TREND.*.top_n",), "int", 2, 6, 1),
    TunableParam("selector.topN.WEAK", "analyst", ("strategies.WEAK.*.top_n",), "int", 3, 9, 1),
    TunableParam("selector.topN.BEAR", "analyst", ("strategies.BEAR.*.top_n",), "int", 4, 12, 1),
    TunableParam("selector.trendMa", "analyst", ("strategies.*.*.stock_trend_ma",), "int", 100, 200, 25),
    TunableParam("selector.minAdvCr", "analyst", ("selector.liquidity.minAdvCr",), "int", 5, 20, 5),
    TunableParam("selector.bear.mom20", "analyst", ("selector.bearScore.mom20",), "float", 0.2, 0.6, 0.1),
    TunableParam("selector.bear.mom63", "analyst", ("selector.bearScore.mom63",), "float", 0.15, 0.55, 0.1),
    TunableParam("selector.bear.hit20", "analyst", ("selector.bearScore.hit20",), "float", 0.0, 0.4, 0.1),
    TunableParam("selector.bear.vol20", "analyst", ("selector.bearScore.vol20",), "float", -0.55, -0.15, 0.1),
    TunableParam("selector.bear.dd63", "analyst", ("selector.bearScore.dd63",), "float", 0.0, 0.3, 0.1),
    TunableParam("stops.atrPeriod", "risk", ("stops.atrPeriod",), "int", 10, 30, 5),
    TunableParam("stops.atrMultiplier", "risk", ("stops.atrMultiplier",), "float", 2.5, 4.5, 0.5),
    TunableParam("stops.clamp.LargeCap.lo", "risk", ("stops.clampPct.LargeCap.0",), "float", 0.08, 0.12, 0.01),
    TunableParam("stops.clamp.LargeCap.hi", "risk", ("stops.clampPct.LargeCap.1",), "float", 0.15, 0.21, 0.01),
    TunableParam("stops.clamp.MidCap.lo", "risk", ("stops.clampPct.MidCap.0",), "float", 0.12, 0.16, 0.01),
    TunableParam("stops.clamp.MidCap.hi", "risk", ("stops.clampPct.MidCap.1",), "float", 0.19, 0.25, 0.01),
    TunableParam("stops.clamp.SmallCap.lo", "risk", ("stops.clampPct.SmallCap.0",), "float", 0.16, 0.2, 0.01),
    TunableParam("stops.clamp.SmallCap.hi", "risk", ("stops.clampPct.SmallCap.1",), "float", 0.25, 0.31, 0.01),
    TunableParam("sizing.riskPerPositionPct", "risk", ("sizing.riskPerPositionPct",), "float", 0.005, 0.025, 0.0025),
    TunableParam("sizing.nameCap.LargeCap", "risk", ("sizing.nameCapPct.LargeCap",), "float", 0.06, 0.15, 0.01),
    TunableParam("sizing.nameCap.MidCap", "risk", ("sizing.nameCapPct.MidCap",), "float", 0.04, 0.12, 0.01),
    TunableParam("sizing.nameCap.SmallCap", "risk", ("sizing.nameCapPct.SmallCap",), "float", 0.03, 0.1, 0.01),
    TunableParam("sizing.heatCap", "risk", ("heat.capPct",), "float", 0.06, 0.2, 0.02),
    TunableParam("sizing.cashBuffer", "risk", ("sizing.cashBufferPct",), "float", 0.01, 0.05, 0.01),
    TunableParam("sizing.minNewOrderInr", "risk", ("sizing.minNewOrderInr",), "int", 2000, 30000, 1000),
    TunableParam("sizing.minAdjustmentInr", "risk", ("sizing.minAdjustmentInr",), "int", 1000, 15000, 500),
    TunableParam("ladder.drawdown1", "risk", ("ladder.levels.0.drawdownPct",), "float", 0.06, 0.14, 0.02),
    TunableParam("ladder.drawdown2", "risk", ("ladder.levels.1.drawdownPct",), "float", 0.11, 0.19, 0.02),
    TunableParam("ladder.drawdown3", "risk", ("ladder.levels.2.drawdownPct",), "float", 0.16, 0.24, 0.02),
    TunableParam("ladder.drawdown4", "risk", ("ladder.levels.3.drawdownPct",), "float", 0.21, 0.29, 0.02),
    TunableParam("ladder.invested1", "risk", ("ladder.levels.0.maxInvestedPct",), "float", 0.65, 0.85, 0.05),
    TunableParam("ladder.invested2", "risk", ("ladder.levels.1.maxInvestedPct",), "float", 0.4, 0.6, 0.05),
    TunableParam("ladder.invested3", "risk", ("ladder.levels.2.maxInvestedPct",), "float", 0.15, 0.35, 0.05),
    TunableParam("cooldown.stopTradingDays", "risk", ("cooldown.stopTradingDays",), "int", 5, 20, 5),
    TunableParam("regime.smaFast", "analyst", ("regime.smaFast",), "int", 30, 70, 10),
    TunableParam("regime.smaSlow", "analyst", ("regime.smaSlow",), "int", 150, 250, 25),
    TunableParam("regime.momentumDays", "analyst", ("regime.momentumDays",), "int", 42, 84, 21),
    TunableParam("regime.persistenceWeeks", "analyst", ("regime.persistenceWeeks",), "int", 2, 6, 1),
)

CONSTRAINTS: tuple[LinearConstraint, ...] = (LinearConstraint({"sizing.minAdjustmentInr": 1.0, "sizing.minNewOrderInr": -1.0}, None, 0.0),)
