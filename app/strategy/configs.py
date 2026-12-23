"""The configs a strategy runs on, each setting read from its one owner (risk plan Task 10: every setting in one place).

- The strategy's own settings: a values file holding exactly the subtrees its class lists in STRATEGY_KEYS (check_shape, the one
  check of a values file's shape). The live run and the Analyst read the version accepted in RISK_HOME (risk.api, read by
  app.live.run and app.analyst.common: a strategy never imports the risk manager); a backtest, an HPO try and the tests read the
  class's default values file, DEFAULT_VALUES next to its code (default_values), with the run's overrides on top.
- The Analyst's own settings (costs, signal retries, paths, lock, mail): app/config/analyst.json (app.analyst.common.load_base).
- The cap buckets: app/config/config.json (the analyst config's paths.metadataConfig).
- The account's limits are account.json's (risk.core.account) and the live stage's plumbing app/config/live.json's; neither is
  part of a strategy's configs.

build() joins them into the two dicts a strategy is built with: the analyst config (analyst.json with the values' analyst part
inserted, a key in both refused) and the risk config (the values' risk part with the buckets and the Analyst's cost model
added). Nothing here writes a file."""

import copy
from pathlib import Path

from app import fileio
from app.analyst import common as analyst_common
from app.strategy import values as strategy_values

REGIMES = ("BULL", "TREND", "WEAK", "BEAR", "Unknown")
NO_TRADE_FLOOR_PCT = 0.025  # sizing.noTradeBand.floorPct when the values leave it out: the band never goes below this share of NAV


def deep_merge(base: dict, over: dict) -> dict:
    """A copy of base with over merged in: nested objects merge, anything else in over replaces base's value."""
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def first_difference(a, b, path: str) -> str | None:
    """The dotted path of the first place a and b differ (nested dicts), None when equal."""
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}"
            if (d := first_difference(a[k], b[k], f"{path}.{k}")) is not None:
                return d
        return None
    return None if a == b else path


def check_shape(values: dict, cls: type, where: str) -> None:
    """A values file must hold exactly the settings cls owns (its STRATEGY_KEYS), no other part than risk and analyst: ValueError
    starting with where and naming the first missing or foreign setting by its dotted path."""
    if not isinstance(values, dict):
        raise ValueError(f"{where}: a values file is one JSON object")
    if unknown := sorted(set(values) - set(strategy_values.PARTS)):
        raise ValueError(f"{where}: values: unknown part {', '.join(unknown)} (only risk and analyst)")
    try:
        owned = strategy_values.split(values.get("risk", {}), values.get("analyst", {}), cls)
    except ValueError as e:
        raise ValueError(f"{where}: {e}") from None
    if (extra := first_difference(owned, {p: values.get(p, {}) for p in strategy_values.PARTS}, "values")) is not None:
        raise ValueError(f"{where}: {extra} is not a setting of {cls.name} (a values file holds exactly the strategy's settings)")


def default_values(cls: type) -> dict:
    """The strategy class's default values file (its DEFAULT_VALUES), shape-checked: what a backtest or an HPO try runs with
    before its overrides. ValueError naming the class when it has none."""
    path = getattr(cls, "DEFAULT_VALUES", None)
    if path is None:
        raise ValueError(f"{cls.name}: no default values file (DEFAULT_VALUES) to run it with outside the live run")
    values = fileio.read_json(Path(path))
    check_shape(values, cls, f"{cls.name}'s default values {Path(path).as_posix()}")
    return values


def build(values: dict, overrides: dict | None = None, base: dict | None = None) -> tuple[dict, dict]:
    """(risk, analyst): the configs a strategy is built with.

    analyst: base (analyst.json as load_base reads it; read now when None) with the values' analyst part inserted (a key in both
    raises, naming it), then overrides["analyst"] deep-merged, checked by app.analyst.common.validate. risk: the values' risk part
    with overrides["risk"] deep-merged, plus cfg["buckets"] (the cap buckets, highest first) and cfg["costs"] (the analyst
    config's cost model, which overrides["risk"] may not set), checked by validate_risk. overrides is a backtest's in-memory
    edits ({"risk": {...}, "analyst": {...}})."""
    over = overrides or {}
    if "costs" in over.get("risk", {}):
        raise ValueError("overrides.risk.costs has no effect (the risk config reads the Analyst's costs): set overrides.analyst.costs")
    base = analyst_common.load_base() if base is None else base
    analyst = deep_merge(strategy_values.merge_part(base, values, "analyst"), over.get("analyst", {}))
    analyst_common.validate(analyst)
    risk = deep_merge(values.get("risk", {}), over.get("risk", {}))
    risk["buckets"] = [b["name"] for b in fileio.read_json(analyst["paths"]["metadataConfig"])["filter"]["capBuckets"]]
    risk["costs"] = copy.deepcopy(analyst["costs"])
    validate_risk(risk)
    return risk, analyst


def _num(v, lo: float = 0, hi: float | None = None, open_lo: bool = False) -> bool:
    ok = isinstance(v, (int, float)) and not isinstance(v, bool)
    return ok and (v > lo if open_lo else v >= lo) and (hi is None or v <= hi)


def _int(v, minimum: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= minimum


def validate_risk(cfg: dict) -> None:
    """The strategy's risk settings (sizing, stops, regime caps, tax deferral) against the cap buckets in cfg["buckets"]: ValueError
    naming the first broken rule. The account's limits are account.json's (risk.core.account)."""
    buckets = cfg["buckets"]
    sz = cfg["sizing"]
    pcts = [sz["riskPerPositionPct"], sz["noTradeBand"]["relative"], sz["noTradeBand"]["absolutePct"]]
    if not all(_num(p, 0, 1, open_lo=True) for p in pcts):
        raise ValueError("sizing: riskPerPositionPct and noTradeBand percentages must be in (0, 1]")
    if not _num(sz["noTradeBand"].get("floorPct", NO_TRADE_FLOOR_PCT), 0, 1):
        raise ValueError("sizing.noTradeBand.floorPct must be in [0, 1]")
    st = cfg["stops"]
    if not (_int(st["atrPeriod"], 2) and _num(st["atrMultiplier"], 0, open_lo=True) and st["bucketFallback"] in buckets):
        raise ValueError("stops: atrPeriod an integer of 2 or more, atrMultiplier > 0, bucketFallback a bucket name")
    if st["atrMethod"] != "sma" or st["priceBasis"] != "AdjClose":
        raise ValueError("stops.atrMethod and stops.priceBasis: only sma and AdjClose are implemented (changing them has no effect)")
    if set(st["clampPct"]) != set(buckets) or not all(0 < lo < hi < 1 for lo, hi in st["clampPct"].values()):
        raise ValueError("stops.clampPct needs one [lo, hi] per bucket with 0 < lo < hi < 1")
    caps = cfg["exposure"]["regimeCap"]
    if not set(caps) <= set(REGIMES) or not all(_num(v, 0, 1) for v in caps.values()):
        raise ValueError(f"exposure.regimeCap: only {REGIMES} with values in [0, 1]")
    d = cfg["tax"]["deferral"]
    if not (_int(d["windowDays"], 1) and _int(d["trendDays"], 1)):
        raise ValueError("tax.deferral: windowDays and trendDays integers of 1 or more")
