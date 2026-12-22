"""The live stage's plumbing: app/config/live.json (gate, shadow, evaluator, signals, surveillance fetch retries, tax rates, the risk
folder and where analyst.json is) loaded and checked, and the stage runners of app.live and app.report.

Every setting has one place: the strategy's settings are its accepted values file (risk.api), the account's limits account.json,
and what the live stage shares with the Analyst (its data and log folders, the metadata config, the run lock's staleness, the
mail block and the placeholders flag) analyst.json's, read from there into the loaded config; live.json holds none of them.
Until the risk plan's cleanup moves them, the helpers the strategy shares with the live stage (Context, Account, the state
tables, the status file, Report) stay in app.risk.common and are re-exported here, so the live stage and the reports import
them from one place."""

import re
from functools import partial
from pathlib import Path

from app import fileio, stage
from app.analyst import common as analyst_common
from app.cli import Gate
from app.risk.common import (  # noqa: F401 - re-exported: shared with the strategy until the cleanup moves them
    CARRY_OVER_DAYS,
    RETRY_MINUTES,
    SESSION_FINAL,
    TRADING_DAYS_PER_YEAR,
    WEEKDAYS,
    Account,
    Context,
    Report,
    is_date,
    load_state,
    read_json_or_none,
    risk_dir,
    save_state,
    trading_days_between,
    write_json,
    write_status,
)
from app.shared import market
from app.shared.files import run_lock, safe_path

CONFIG_PATH = "app/config/live.json"
PATHS = ("risk", "analystConfig")
SHARED_PATHS = ("analyst", "metadataConfig", "logs")  # analyst.json's paths the live stage reads too


def _num(v, lo: float = 0, hi: float | None = None) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v >= lo and (hi is None or v <= hi)


def _int(v, minimum: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= minimum


def load_config(stage: str = "run") -> dict:
    """live.json with its paths resolved inside the working directory and analyst.json's shared settings added (shared), checked
    for the stage (validate)."""
    cfg = fileio.read_json(safe_path(CONFIG_PATH))
    missing = [k for k in PATHS if k not in cfg.get("paths", {})]
    if missing:
        raise ValueError(f"live.json paths: missing {', '.join(missing)}")
    cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    shared(cfg, fileio.read_json(cfg["paths"]["analystConfig"]))
    validate(cfg, stage)
    return cfg


def shared(cfg: dict, analyst: dict) -> None:
    """Adds to cfg what the live stage reads from analyst.json (the one place of each): paths analyst, metadataConfig and logs
    (resolved), lock, mail, placeholders and costs (the Analyst's cost model, read-only); and cfg["buckets"] (the cap buckets,
    highest first, from the metadata config). A key live.json sets too is refused, naming it."""
    if both := sorted(k for k in SHARED_PATHS if k in cfg["paths"]) + sorted(k for k in ("lock", "mail", "placeholders", "costs") if k in cfg):
        raise ValueError(f"live.json: {', '.join(both)} set here and in analyst.json; a setting lives in one place (analyst.json)")
    cfg["paths"] |= {k: str(safe_path(analyst["paths"][k])) for k in SHARED_PATHS}
    cfg |= {k: analyst[k] for k in ("lock", "mail", "placeholders", "costs")}
    cfg["buckets"] = [b["name"] for b in fileio.read_json(cfg["paths"]["metadataConfig"])["filter"]["capBuckets"]]


def validate(cfg: dict, stage: str) -> None:
    """Raises ValueError naming the first broken rule; cfg is load_config's (analyst.json's shared settings in it)."""
    if stage == "run" and cfg["placeholders"]:
        raise ValueError("analyst.json still has placeholders: true (the mail block the live stage sends with is there); replace the "
                         "example values and set it to false")
    g = cfg["gate"]
    m = re.fullmatch(r"(\w{3}) \d{2}:\d{2}", g["targetsWaitUntil"])
    if not (_num(g["maxMissingShare"], 0, 1) and _int(g["maxLedgerLagTradingDays"], 0) and m and m.group(1) in WEEKDAYS
            and re.fullmatch(r"\d{2}:\d{2}", g["retryUntil"])):
        raise ValueError("gate: maxMissingShare in [0, 1], maxLedgerLagTradingDays integer, targetsWaitUntil like 'Sun 22:00', retryUntil like '08:00'")
    if not (isinstance(cfg["shadow"]["enabled"], bool) and _int(cfg["shadow"].get("carryOverDays", CARRY_OVER_DAYS), 0)):
        raise ValueError("shadow: enabled true or false and carryOverDays an integer of 0 or more")
    ev = cfg["evaluator"]
    if not _int(ev.get("tradingDaysPerYear", TRADING_DAYS_PER_YEAR), 1) or ev["statsDay"] not in WEEKDAYS:
        raise ValueError("evaluator.tradingDaysPerYear an integer of 1 or more and statsDay a weekday like 'Fri'")
    if ev["benchmark"] not in market.INDEX_NAMES or not _num(ev["riskFreeRatePct"]):
        raise ValueError(f"evaluator.benchmark must be one of {sorted(market.INDEX_NAMES)} and riskFreeRatePct a number of 0 or more")
    if not _int(cfg["signals"]["retentionWeeks"], 1):
        raise ValueError("signals.retentionWeeks must be an integer of 1 or more")
    sv = cfg["surveillance"]
    if not (_int(sv["maxRetries"], 0) and isinstance(sv["backoffSeconds"], list) and all(_num(v) for v in sv["backoffSeconds"])):
        raise ValueError("surveillance: maxRetries an integer >= 0 and backoffSeconds a list of numbers >= 0 (the list fetch's retries)")
    if not all(_num(v) for k, v in cfg["tax"]["rates"].items() if k != "asOf"):
        raise ValueError("tax.rates must be numbers of 0 or more")
    if not _num(cfg["lock"]["staleAfterHours"], 0):
        raise ValueError("lock.staleAfterHours must be a number of 0 or more")


def _call(run, cfg: dict, now, log, report: Report, args) -> None:
    """Run a stage; a read the market data update held past lock.readerWaitSeconds is a gate (exit 3), retried like data not
    ready yet."""
    with market.busy_as(Gate):
        run(cfg, now, log, report, args)


def _mail_file() -> str:
    """The file whose mail block a failed run that could not load its config is reported with: analyst.json, as live.json names it."""
    try:
        return str(safe_path(fileio.read_json(safe_path(CONFIG_PATH))["paths"]["analystConfig"]))
    except (KeyError, TypeError):
        return str(safe_path(analyst_common.CONFIG_PATH))


def component(name: str) -> stage.Component:
    """The stages of app.<name>: live.json, one run lock in the risk folder (the live run and the evaluation never overlap),
    risk_status.json and the digest mail (analyst.json's mail block)."""
    return stage.Component(
        name, load_config=load_config, config_file=_mail_file, logs=lambda cfg: Path(cfg["paths"]["logs"]),
        call=_call, check=lambda cfg: market.check_config(), lock=lambda cfg: run_lock(cfg, "risk"), report=Report,
        finish=write_status, force=True)


COMPONENT = component("live")
REPORT = component("report")
run_stage = partial(stage.run_stage, COMPONENT)
report_stage = partial(stage.run_stage, REPORT)
