"""The simple design as its own strategy: live_rules' trading on the config of backtest/config/simple.json (monthly 12-1 month
momentum over volatility, the same rules in every regime, no ATR stops, heat cap, drawdown ladder or regime caps), with its own
eight tunable settings (spec 6.3b) and a check, at build time, that the config carries the design's fixed settings.

Live trading still uses live_rules; nothing live builds this strategy.
"""

from app.strategy.live_rules import LiveRules
from app.strategy.tunable import LinearConstraint, TunableParam, read_value, resolve, write_paths

PARAMS: tuple[TunableParam, ...] = (
    TunableParam("topN", "analyst", ("strategies.*.*.top_n",), "int", 5, 20, 1),
    TunableParam("lookback", "analyst", ("strategies.*.*.lookback",), "int", 126, 273, 21),
    TunableParam("momentumSkipDays", "analyst", ("selector.momentumSkipDays",), "int", 0, 42, 21),
    TunableParam("volAdjustDays", "analyst", ("selector.volAdjustDays",), "int", 63, 252, 21),
    TunableParam("keepRank", "analyst", ("selector.keepRank",), "int", 10, 40, 5),
    TunableParam("largeShare", "analyst", ("composition.LargeCap",), "float", 0.4, 0.7, 0.1),
    TunableParam("smallShare", "analyst", ("composition.SmallCap",), "float", 0.0, 0.3, 0.1),
    TunableParam("nameCap", "risk", ("sizing.nameCapPct.*",), "float", 0.05, 0.2, 0.01),
)

# topN at most keepRank; MidCap's share (what is left) between 0.2 and 0.5
CONSTRAINTS: tuple[LinearConstraint, ...] = (
    LinearConstraint({"topN": 1.0, "keepRank": -1.0}, None, 0.0),
    LinearConstraint({"largeShare": 1.0, "smallShare": 1.0}, 0.5, 0.8),
)

# The settings simple.json fixes (every one it sets that is not a tunable's path), in its order: (config, path, value).
FIXED: tuple[tuple[str, str, object], ...] = (
    ("analyst", "rebalance.schedule", "monthly"),
    ("analyst", "strategies.*.*.stock_trend_ma", 0),
    ("analyst", "selector.rankers.BEAR", "momentum"),
    ("analyst", "selector.rankers.*", "momentum"),  # every regime it names (one not named uses momentum, BEAR above excepted)
    ("analyst", "selector.minMomentum", -1.0),
    ("risk", "sizing.riskPerPositionPct", 1.0),
    ("risk", "sizing.minNewOrderInr", 2000),
    ("risk", "sizing.minAdjustmentInr", 1000),
    ("risk", "sizing.minNewOrderPct", 0.01),
    ("risk", "sizing.minAdjustmentPct", 0.005),
    ("risk", "stops.clampPct.*", [0.9, 0.95]),
    ("risk", "heat.capPct", 1.0),
    ("risk", "ladder.levels", [{"drawdownPct": 0.97, "maxInvestedPct": 1.0}, {"drawdownPct": 0.98, "maxInvestedPct": 1.0},
                               {"drawdownPct": 0.99, "maxInvestedPct": 1.0}, {"drawdownPct": 0.995, "maxInvestedPct": 0.0}]),
    ("risk", "exposure.regimeCap.*", 1.0),
    ("risk", "tax.deferral.requireAboveTrend", False),
)


class Simple(LiveRules):
    """live_rules on the simple design's config; refuses a config without the design's fixed settings."""

    name = "simple"
    version = "0.3.0"  # STRATEGY_KEYS: live_rules' (the same rules on other values)

    def __init__(self, risk_cfg: dict, analyst_cfg: dict, restart_after: int | None, single_path: bool = True):
        self.check_fixed(risk_cfg, analyst_cfg)
        super().__init__(risk_cfg, analyst_cfg, restart_after, single_path)

    @classmethod
    def check_fixed(cls, risk: dict, analyst: dict) -> None:
        """ValueError naming the first fixed setting the configs don't hold."""
        cfgs = {"risk": risk, "analyst": analyst}
        for target, path, value in FIXED:
            try:
                found = resolve(cfgs[target], (path,))
            except KeyError:
                raise ValueError(f"simple: {target}.{path} must be {value!r} (missing)") from None
            for parent, key, where in found:
                if parent[key] != value:
                    raise ValueError(f"simple: {target}.{where} must be {value!r} (got {parent[key]!r})")

    @classmethod
    def tunables(cls) -> tuple[tuple[TunableParam, ...], tuple[LinearConstraint, ...]]:
        return PARAMS, CONSTRAINTS

    @classmethod
    def _paths(cls, param: TunableParam, analyst: dict) -> tuple[str, ...]:
        """topN is read from the buckets with a share (a bucket left out holds top_n 0)."""
        if param.key != "topN":
            return param.paths
        return tuple(f"strategies.*.{bucket}.top_n" for bucket, share in analyst["composition"].items() if share > 0)

    @classmethod
    def _write(cls, values: dict, cfgs: dict) -> None:
        """Write the given settings; MidCap's share is what is left when a share is given; SmallCap's top_n is 0 in every regime when
        its share is 0, else topN (the given one, or LargeCap's in BULL), when topN or smallShare is given."""
        super()._write(values, cfgs)
        analyst = cfgs["analyst"]
        comp = analyst["composition"]
        if "largeShare" in values or "smallShare" in values:
            comp["MidCap"] = round(1 - comp["LargeCap"] - comp["SmallCap"], 6)
        if "topN" in values or "smallShare" in values:
            top_n = values.get("topN", read_value(analyst, ("strategies.BULL.LargeCap.top_n",)))
            write_paths(analyst, ("strategies.*.SmallCap.top_n",), 0 if abs(comp["SmallCap"]) < 1e-9 else top_n)
