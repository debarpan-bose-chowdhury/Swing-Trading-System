"""The live stage's plumbing: app/config/live.json (gate, shadow, evaluator, signals, surveillance fetch retries, today's tax rates,
which are also the backtest's last tax schedule row, the risk folder and where analyst.json is) loaded and checked, and the stage
runners of app.live and app.report.

Every setting has one place: the strategy's settings are its accepted values file (risk.api), the account's limits account.json,
and what the live stage shares with the Analyst (its data and log folders, the metadata config, the run lock's staleness, the
mail block and the placeholders flag) analyst.json's, read from there into the loaded config; live.json holds none of them.
Also here: what one stage run did (Report) and the status file it writes (risk_status.json), and the stages' timing constants.
What the strategy shares with the live stage (Context, Account, its state tables) is app.strategy.context's."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path

from app import fileio, stage
from app.analyst import common as analyst_common
from app.cli import Gate
from app.shared import market
from app.shared.clock import is_date, iso
from app.shared.files import read_json_or_none, run_lock, safe_path, write_json

CONFIG_PATH = "app/config/live.json"
PATHS = ("risk", "analystConfig")
SHARED_PATHS = ("analyst", "metadataConfig", "logs")  # analyst.json's paths the live stage reads too
SESSION_FINAL = "20:00"  # a session is final after this IST time (the market data store's final cut-off)
RETRY_MINUTES = 60
# Defaults of the exposed numbers (Parameter Exposure S1): a missing config key falls back to the value that used to be hardcoded.
CARRY_OVER_DAYS = 7  # shadow.carryOverDays: a signal whose Open was missing is retried for this long
TRADING_DAYS_PER_YEAR = 252  # evaluator.tradingDaysPerYear
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def risk_dir(cfg: dict) -> Path:
    """The live stage's folder (live.json paths.risk): signals, the strategy's state, the shadow and paper portfolios, the status file."""
    return Path(cfg["paths"]["risk"])


@dataclass
class Report:
    """What one run did; its `block` becomes this stage's entry in risk_status.json and the digest email."""

    stage: str
    block: dict = field(default_factory=dict)
    lines: list = field(default_factory=list)  # digest lines
    keep: tuple = ()  # block keys carried over from the previous status when this run did not set them (lastGoodAsOf)
    partial: bool = False
    error: str | None = None
    quiet: bool = False  # nothing to persist or send

    def status(self) -> str:
        return "failed" if self.error else "partial" if self.partial else "ok"

    def digest(self, now: datetime) -> tuple[str, str]:
        lines = [f"Run date: {iso(now.date())}", *self.lines]
        if self.error:
            lines.append(f"FATAL: {self.error}")
        return f"[Risk] {self.stage} {self.status().upper()} {iso(now.date())}", "\n".join(lines)


def write_status(cfg: dict, report: Report, now: datetime) -> None:
    path = risk_dir(cfg) / "risk_status.json"
    data = read_json_or_none(path) or {}
    block = {"status": report.status(), "runDate": iso(now.date()), "finishedAt": now.isoformat(timespec="seconds"), **report.block}
    for k in report.keep:
        block.setdefault(k, data.get(report.stage, {}).get(k))
    data[report.stage] = block
    write_json(path, data)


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
    rates = cfg["tax"]["rates"]
    if not (all(_num(v) for k, v in rates.items() if k not in ("from", "asOf")) and is_date(rates.get("from"))):
        raise ValueError("tax.rates: the rates numbers of 0 or more and from the ISO date they took effect (the backtest's last schedule row)")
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
