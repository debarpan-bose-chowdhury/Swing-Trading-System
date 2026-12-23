"""Shared helpers for the Stock Analyst stages (signals and probe)."""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path

from app import fileio, stage
from app.analyst import rankers
from app.analyst.regime import UNKNOWN_EXTRA
from app.cli import Gate
from app.shared import market
from app.shared.clock import iso
from app.shared.files import run_lock, safe_path
from app.strategy.values import merge_part

CONFIG_PATH = "app/config/analyst.json"
REGIMES = ("BULL", "TREND", "WEAK", "BEAR")


def load_base(path: str | None = None) -> dict:
    """analyst.json (at path, default CONFIG_PATH) alone, its paths resolved inside the working directory and its own settings checked (validate_base):
    the Analyst's costs, signal retries, paths, lock and mail. The selection settings (strategies, selector, regime, composition,
    rebalance) are the strategy's values file's, never this file's (app.strategy.configs)."""
    cfg = fileio.read_json(safe_path(path or CONFIG_PATH))
    cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    validate_base(cfg)
    return cfg


def load_config(values: dict) -> dict:
    """analyst.json with the analyst part of a strategy's values file inserted (app.strategy.values.merge_part: a key in both
    raises), validated."""
    cfg = merge_part(load_base(), values, "analyst")
    validate(cfg)
    return cfg


def stage_config(stage: str) -> dict:
    """A stage's config. signals builds the live targets, so it reads analyst.json with the live strategy's values as accepted
    in RISK_HOME (risk.api.accepted: refused, naming what to do, when RISK_HOME is unset or the files are not the accepted
    version; live_values checks the pin and the file's shape), with `account`: the accepted version {version, sha256} it was
    built from, which signals records in the targets file (the live run warns when the version it runs under differs). Any other
    stage (the probe) reads analyst.json alone."""
    if stage != "signals":
        return load_base()
    from risk import api as risk_api  # here: only the stage that builds the live targets reads RISK_HOME

    accepted = risk_api.accepted()
    cfg = load_config(live_values(accepted)[1])
    cfg["account"] = account_of(accepted)
    return cfg


def account_of(accepted) -> dict:
    """{version, sha256} of an accepted account version (risk.api.accepted()): what a targets file and a signal file record."""
    return {"version": accepted.version_no, "sha256": accepted.sha256}


def live_values(accepted) -> tuple[type, dict]:
    """(class, values) of the live strategy of an accepted account (risk.api.accepted()): its class by name, a version its pin
    matches and its accepted values file, shape-checked (app.strategy.configs.check_shape, the one check the live run uses too).
    ValueError naming the account entry otherwise."""
    from app.strategy import configs  # here: the strategies import this module

    ref = accepted.account.live
    cls = pinned_class(ref, "live")
    values = json.loads(json.dumps(dict(accepted.values[ref.values])))  # a plain copy of the accepted (read-only) mapping
    configs.check_shape(values, cls, f"{ref.values} (live)")
    return cls, values


def pinned_class(ref, where: str) -> type:
    """The strategy class an account entry (risk.api's StrategyRef) names, by name, when its version matches the entry's pin.
    ValueError naming the entry (where: "live", "paper[0]", ...) for an unknown strategy or a pin the version does not match."""
    from app.strategy import registry  # here: the strategies import this module
    from risk.core.account import pin_matches

    try:
        cls = registry.strategy_class(ref.strategy)
    except ValueError as e:
        raise ValueError(f"account.json {where}.strategy: {e}") from None
    if not pin_matches(ref.pin, cls.version):
        raise ValueError(f"account.json {where}.pin {ref.pin} does not match {ref.strategy} version {cls.version}: the pin and the "
                         "strategy's version must agree (change the pin and accept, or run the pinned version)")
    return cls


def _int(v, minimum: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= minimum


def _num(v, minimum: float = 0) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v >= minimum


def validate_base(cfg: dict) -> None:
    """analyst.json's own settings (signal retries, costs): ValueError naming the first violation."""
    sig = cfg["signals"]
    if not (_int(sig["retryEveryMinutes"], 1) and _int(sig["maxHoldingsSnapshotAgeDays"], 0) and _int(sig["targetsRetentionWeeks"], 1)):
        raise ValueError("signals: retryEveryMinutes >= 1, maxHoldingsSnapshotAgeDays >= 0, targetsRetentionWeeks >= 1 must be integers")
    if not re.fullmatch(r"(?:\w{3} )?\d{2}:\d{2}", str(sig["retryUntil"])):
        raise ValueError("signals.retryUntil must look like 'Sun 22:00' or '22:00'")
    bad = [k for k, v in _leaves(cfg["costs"]) if not _num(v)]
    if bad:
        raise ValueError(f"costs must be numbers of 0 or more: {bad}")


def validate(cfg: dict) -> None:
    """Config rules from the TDD ("Validation at load") for analyst.json with a strategy's selection settings in it: validate_base,
    then the selection settings. Raises ValueError naming the first violation."""
    validate_base(cfg)
    buckets = {b["name"] for b in fileio.read_json(cfg["paths"]["metadataConfig"])["filter"]["capBuckets"]}
    comp = cfg["composition"]
    if not set(comp) <= buckets:
        raise ValueError(f"composition buckets not in the Metadata config: {sorted(set(comp) - buckets)}")
    if abs(sum(comp.values()) - 1.0) > 0.001:
        raise ValueError("composition must sum to 1.0 (within 0.001)")
    if not _int(cfg["regime"]["persistenceWeeks"], 1):
        raise ValueError("regime.persistenceWeeks must be an integer of 1 or more")
    if set(cfg["strategies"]) != set(REGIMES):
        raise ValueError(f"strategies must have exactly the regimes {REGIMES}")
    for regime, per_bucket in cfg["strategies"].items():
        for bucket in comp:
            s = per_bucket.get(bucket)
            if s is None:
                raise ValueError(f"strategies.{regime} is missing bucket {bucket}")
            if not (_int(s.get("top_n"), 0) and _int(s.get("lookback"), 1) and _int(s.get("stock_trend_ma"), 0)):
                raise ValueError(f"strategies.{regime}.{bucket}: top_n >= 0, lookback >= 1 and stock_trend_ma >= 0 (0 = no trend test) must be integers")
    if cfg["rebalance"]["schedule"] not in ("weekly", "monthly") or cfg["rebalance"]["execution"] != "monday_open":
        raise ValueError("rebalance: schedule weekly or monthly (the last weekly date of each month), execution monday_open")
    sel = cfg["selector"]
    if sel["maxStaleTradingDays"] != 0:
        raise ValueError("selector.maxStaleTradingDays: only 0 is supported (a ticker needs a row on the rebalance date)")
    if not _int(sel["momentumSkipDays"], 0):
        raise ValueError("selector.momentumSkipDays must be an integer of 0 or more")
    if not (_int(sel.get("volAdjustDays", 0), 0) and sel.get("volAdjustDays", 0) != 1 and _int(sel.get("keepRank", 0), 0)):
        raise ValueError("selector: volAdjustDays 0 (off) or an integer of 2 or more, keepRank an integer of 0 or more")
    named = sel.get("rankers", {})
    if not (isinstance(named, dict) and set(named) <= set(cfg["strategies"]) | {"Unknown"} and set(named.values()) <= set(rankers.RANKERS)):
        raise ValueError(f"selector.rankers: regime -> one of {sorted(rankers.RANKERS)}")
    if not (_int(sel["liquidity"]["windowDays"], 1) and _num(sel["liquidity"]["minAdvCr"]) and sel["liquidity"]["statistic"] in ("median", "mean")):
        raise ValueError("selector.liquidity: windowDays >= 1, minAdvCr >= 0, statistic median or mean")
    bear = sel["bearScore"]
    weights = {k: v for k, v in bear.items() if k not in rankers.BEAR_OPTIONS}
    if set(weights) != {"mom20", "mom63", "hit20", "vol20", "dd63"} or not all(_num(v, -1e9) for v in weights.values()):
        raise ValueError("selector.bearScore needs numeric weights for mom20, mom63, hit20, vol20, dd63")
    windows = bear.get("windows", {})
    if not (set(windows) <= set(rankers.BEAR_WINDOWS) and all(_int(v, 2) for v in windows.values())):
        raise ValueError("selector.bearScore.windows: only shortDays, longDays, hitDays, volDays, ddDays, integers of 2 or more")
    if not _num(bear.get("confirmThreshold", 0.0), -1):
        raise ValueError("selector.bearScore.confirmThreshold must be a number of -1 or more")
    if not (_num(sel.get("minMomentum", 0.0), -1) and _num(sel.get("trendBuffer", 0.0), -1)):
        raise ValueError("selector.minMomentum and selector.trendBuffer must be numbers of -1 or more")
    if not (_num(sel["maxMissingShare"]) and sel["maxMissingShare"] <= 1 and _int(sel["maxBucketFileAgeDays"], 0)):
        raise ValueError("selector: maxMissingShare must be 0..1 and maxBucketFileAgeDays an integer of 0 or more")
    if not _int(cfg["regime"]["minRows"], 1):
        raise ValueError("regime.minRows must be an integer of 1 or more")
    fast, slow, mom = (cfg["regime"].get(k, d) for k, d in (("smaFast", 50), ("smaSlow", 200), ("momentumDays", 63)))
    if not (_int(fast, 1) and _int(slow, 1) and _int(mom, 1) and fast < slow):
        raise ValueError("regime: smaFast < smaSlow and momentumDays must be integers of 1 or more")
    extra = cfg["regime"].get("unknownExtra", UNKNOWN_EXTRA)
    if not (_int(extra, 0) and _num(cfg["regime"].get("momentumThreshold", 0.0), -1)):
        raise ValueError("regime.unknownExtra must be an integer of 0 or more and regime.momentumThreshold a number of -1 or more")
    if cfg["regime"]["minRows"] < max(slow, mom) + extra + 1:
        raise ValueError("regime.minRows must be at least max(smaSlow, momentumDays) + unknownExtra + 1, or the regime is always Unknown")


def _leaves(d: dict, prefix: str = ""):
    for k, v in d.items():
        if isinstance(v, dict):
            yield from _leaves(v, f"{prefix}{k}.")
        elif k != "asOf":
            yield f"{prefix}{k}", v


@dataclass
class Report:
    """What one run did; its `block` becomes this stage's entry in analyst_status.json and the digest email."""

    stage: str
    block: dict = field(default_factory=dict)  # stage-specific status fields
    lines: list = field(default_factory=list)  # digest lines
    partial: bool = False
    error: str | None = None
    quiet: bool = False  # nothing to persist or send (read-only replay, nothing to do)

    def status(self) -> str:
        return "failed" if self.error else "partial" if self.partial else "ok"

    def digest(self, now: datetime) -> tuple[str, str]:
        lines = [f"Run date: {iso(now.date())}", *self.lines]
        if self.error:
            lines.append(f"FATAL: {self.error}")
        return f"[Analyst] {self.stage} {self.status().upper()} {iso(now.date())}", "\n".join(lines)


def write_status(cfg: dict, report: Report, now: datetime) -> None:
    """Merge this stage's block into analyst_status.json. lastGoodRunDate survives a later failed run."""
    path = Path(cfg["paths"]["analyst"]) / "analyst_status.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    good = iso(now.date()) if report.status() == "ok" else data.get(report.stage, {}).get("lastGoodRunDate")
    data[report.stage] = {
        "status": report.status(), "runDate": iso(now.date()), "finishedAt": now.isoformat(timespec="seconds"),
        **report.block, "lastGoodRunDate": good,
    }
    fileio.write_text_atomic(path, json.dumps(data, indent=2))


def _call(run, cfg: dict, now: datetime, log, report: Report, args) -> None:
    """Run an analyst stage; a read the market data update held past lock.readerWaitSeconds is a gate (exit 3), retried like data
    not ready yet. No market data store (market.NoStore) is a failure whose console line is its message."""
    with market.busy_as(Gate):
        run(cfg, now, log, report, args)


COMPONENT = stage.Component(
    "analyst", load_config=stage_config, config_file=lambda: CONFIG_PATH, logs=lambda cfg: Path(cfg["paths"]["logs"]),
    call=_call, check=lambda cfg: market.check_config(), lock=lambda cfg: run_lock(cfg, "analyst"), report=Report,
    finish=write_status, force=True)
run_stage = partial(stage.run_stage, COMPONENT)
check_stage = partial(stage.check_stage, COMPONENT)
