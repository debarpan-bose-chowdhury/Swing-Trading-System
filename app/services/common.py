"""The Engine's plumbing: its config loaded and checked, and the stage runners of app.services and app.report. The config is two
files and a folder: app/config/engine.json (the Engine's own keys: gate, shadow, signals, the run lock's staleness, the metadata
config's and the cost model's file), app/config/live.json (the placeholders flag, the evaluator, today's tax rates, which are also
the backtest's last tax schedule row, and the mail block, which the other layers' mail reads too) and ENGINE_HOME (app.core.home:
the Engine's folder, given to the rest as paths.risk, and its logs, paths.logs).

Every setting has one place: a strategy's settings are its accepted settings file (risk.api), the account's limits account.json,
the cost model app/config/costs.json (read into the loaded config as costs), the cap buckets the metadata config (read into it as
buckets), and the rest engine.json and live.json. Also here: what one stage run did (Report) and the status file it writes (risk_status.json), and
the stages' timing constants."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path

from app import fileio
from app.adapters import market
from app.cli import Gate
from app.core.clock import is_date, iso
from app.core.home import LOGS, resolve_home
from app.files import read_json_or_none, run_lock, safe_path, write_json
from app.services import stage
from portfolio.api import check_costs

CONFIG_PATH = "app/config/live.json"
ENGINE_CONFIG = "app/config/engine.json"
PATHS = ("metadataConfig", "costs")  # engine.json paths; paths.risk and paths.logs come from ENGINE_HOME
SESSION_FINAL = "20:00"  # a session is final after this IST time (the market data store's final cut-off)
# Defaults of the exposed numbers (Parameter Exposure S1): a missing config key falls back to the value that used to be hardcoded.
CARRY_OVER_DAYS = 7  # shadow.carryOverDays: a signal whose Open was missing is retried for this long
TRADING_DAYS_PER_YEAR = 252  # evaluator.tradingDaysPerYear
MAX_RISK_FREE_RATE = 0.25  # evaluator.riskFreeRatePct is a fraction: 5.5 for 5.5% is refused, not read as 550%
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def risk_dir(cfg: dict) -> Path:
    """The Engine's folder (ENGINE_HOME, as paths.risk): signals, the strategies' memory, the shadow and paper portfolios, the status
    file."""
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
        """(subject, body): one line per entry; a line break inside one (a strategy's warning or error text) becomes a space, so
        no text can add a line of its own (a forged FATAL)."""
        lines = [f"Run date: {iso(now.date())}", *self.lines]
        if self.error:
            lines.append(f"FATAL: {self.error}")
        return f"[Risk] {self.stage} {self.status().upper()} {iso(now.date())}", "\n".join(_one_line(str(x)) for x in lines)


def _one_line(text: str) -> str:
    return " ".join(text.splitlines())  # every kind of line break, \u2028 included


def write_status(cfg: dict, report: Report, now: datetime) -> None:
    path = risk_dir(cfg) / "risk_status.json"
    data = read_json_or_none(path) or {}
    block = {"status": report.status(), "runDate": iso(now.date()), "finishedAt": now.isoformat(timespec="seconds"), **report.block}
    for k in report.keep:
        block.setdefault(k, data.get(report.stage, {}).get(k))
    data[report.stage] = block
    write_json(path, data)


def _num(v, lo: float = 0, hi: float | None = None) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= lo and (hi is None or v <= hi)


# Every key each file may hold, block by block (CONVENTIONS 5: an unknown key at any depth is refused, so a misspelt one is never
# read as its default). tax.rates is checked by its own rule.
KNOWN_LIVE = {"placeholders": None, "evaluator": {"benchmark", "riskFreeRatePct", "tradingDaysPerYear", "minObs", "statsDay", "bearRegime"},
              "tax": {"rates"}, "mail": {"smtpHost", "smtpPort", "sender", "recipients"}}
KNOWN_ENGINE = {"gate": {"maxMissingShare", "maxLedgerLagTradingDays", "retryUntil"}, "shadow": {"enabled", "carryOverDays"},
                "signals": {"retentionWeeks"}, "lock": {"staleAfterHours"}, "paths": set(PATHS)}


def _unknown(cfg: Mapping, known: Mapping) -> list[str]:
    out = [k for k in cfg if k not in known]
    for block, keys in known.items():
        if keys is not None and isinstance(cfg.get(block), Mapping):
            out += [f"{block}.{k}" for k in cfg[block] if k not in keys]
    return out


def _file(path: str, known: Mapping) -> dict:
    """One config file read inside the working directory: ValueError naming the file and its unknown keys, or a block it lacks."""
    name = Path(path).name
    cfg = fileio.read_json(safe_path(path))
    if not isinstance(cfg, dict):
        raise ValueError(f"{name}: must be one JSON object")
    if unknown := _unknown(cfg, known):
        raise ValueError(f"{name}: unknown key {', '.join(unknown)} (a misspelt key is never read as its default)")
    if missing := [k for k in known if k not in cfg]:
        raise ValueError(f"{name}: missing {', '.join(missing)}")
    return cfg


def _clock(text: object) -> bool:
    """HH:MM, a real time of day (00:00 to 23:59)."""
    return isinstance(text, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text) is not None


def _int(v, minimum: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= minimum


def load_config(stage: str = "run", env: Mapping[str, str] | None = None) -> dict:
    """engine.json and live.json in one dict, with ENGINE_HOME as paths.risk and its logs folder as paths.logs, engine.json's paths
    resolved inside the working directory, the cost model (costs) and the cap buckets, highest first (buckets) added from the files it
    names, checked for the stage (validate)."""
    engine = _file(ENGINE_CONFIG, KNOWN_ENGINE)
    cfg = _file(CONFIG_PATH, KNOWN_LIVE) | engine
    missing = [k for k in PATHS if k not in cfg["paths"]]
    if missing:
        raise ValueError(f"engine.json paths: missing {', '.join(missing)}")
    home = resolve_home(env)
    cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()} | {"risk": str(home), "logs": str(home / LOGS)}
    where = cfg["paths"]["metadataConfig"]
    metadata = fileio.read_json(where)
    cfg["buckets"] = cap_buckets(metadata.get("filter") if isinstance(metadata, dict) else None, f"{where}: filter")
    cfg["costs"] = fileio.read_json(cfg["paths"]["costs"]).get("costs")
    check_costs(cfg["costs"], f"{cfg['paths']['costs']}: costs", cfg["buckets"])
    validate(cfg, stage)
    return cfg


def cap_buckets(rules: object, where: str) -> list[str]:
    """The names of the cap buckets, highest first, of the metadata config's filter; ValueError naming `where` and the first faulty key.
    The store refuses some of these only once the run reads the universe, and a bucket of no names not at all."""
    if not isinstance(rules, dict):
        raise ValueError(f"{where}: missing (an object of minInceptionDays and capBuckets)")
    if not _num(rules.get("minInceptionDays")):
        raise ValueError(f"{where}.minInceptionDays={rules.get('minInceptionDays')!r}: must be a number of days of 0 or more")
    buckets = rules.get("capBuckets")
    if not isinstance(buckets, list) or not buckets:
        raise ValueError(f"{where}.capBuckets must be a list with at least one bucket")
    names: list[str] = []
    for i, b in enumerate(buckets):
        at = f"{where}.capBuckets[{i}]"
        if not isinstance(b, dict):
            raise ValueError(f"{at} must be an object of name, minMarketCap and topN")
        if not isinstance(b.get("name"), str) or not b["name"] or b["name"] in names:
            raise ValueError(f"{at}.name={b.get('name')!r}: must be text, and each bucket's its own")
        if not _num(b.get("minMarketCap")):
            raise ValueError(f"{at}.minMarketCap={b.get('minMarketCap')!r}: must be a number of rupees of 0 or more")
        if not _int(b.get("topN"), 1):
            raise ValueError(f"{at}.topN={b.get('topN')!r}: must be an integer of 1 or more (leave the bucket out to hold none of it)")
        names.append(b["name"])
    return names


def _check_mail(mail: object) -> None:
    """The mail block: a placeholder ("<set at deployment>") is allowed and only skips the mail (app.adapters.mailer)."""
    if not isinstance(mail, dict):
        raise ValueError("mail: missing (an object of smtpHost, smtpPort, sender and recipients)")
    for k in ("smtpHost", "sender"):
        if not isinstance(mail.get(k), str) or not mail[k]:
            raise ValueError(f"mail.{k}={mail.get(k)!r}: must be text")
    if not _int(mail.get("smtpPort"), 1) or mail["smtpPort"] > 65535:
        raise ValueError(f"mail.smtpPort={mail.get('smtpPort')!r}: must be a port number, 1 to 65535")
    to = mail.get("recipients")
    if not isinstance(to, list) or not all(isinstance(r, str) and ("@" in r or r.startswith("<")) for r in to):
        raise ValueError('mail.recipients must be a list of addresses, like ["you@example.com"]')


def validate(cfg: dict, stage: str) -> None:
    """Raises ValueError naming the first broken rule; cfg is load_config's."""
    known = {**KNOWN_LIVE, **KNOWN_ENGINE, "paths": {*PATHS, "risk", "logs"}, "costs": None, "buckets": None}  # the four load_config adds
    if unknown := _unknown(cfg, known):
        where = "engine.json" if unknown[0].split(".")[0] in KNOWN_ENGINE else "live.json"
        raise ValueError(f"{where}: unknown key {', '.join(unknown)} (a misspelt key is never read as its default)")
    if stage == "run" and cfg["placeholders"]:
        raise ValueError("live.json still has placeholders: true (its mail block holds example values); replace the example values "
                         "and set it to false")
    g = cfg["gate"]
    if not (_num(g["maxMissingShare"], 0, 1) and _int(g["maxLedgerLagTradingDays"], 0) and _clock(g["retryUntil"])):
        raise ValueError("gate: maxMissingShare in [0, 1], maxLedgerLagTradingDays integer, retryUntil a time of day like '08:00'")
    if not (isinstance(cfg["shadow"]["enabled"], bool) and _int(cfg["shadow"].get("carryOverDays", CARRY_OVER_DAYS), 0)):
        raise ValueError("shadow: enabled true or false and carryOverDays an integer of 0 or more")
    ev = cfg["evaluator"]
    if not _int(ev.get("tradingDaysPerYear", TRADING_DAYS_PER_YEAR), 1) or ev["statsDay"] not in WEEKDAYS:
        raise ValueError("evaluator.tradingDaysPerYear an integer of 1 or more and statsDay a weekday like 'Fri'")
    if ev["benchmark"] not in market.INDEX_NAMES or not _num(ev["riskFreeRatePct"], 0, MAX_RISK_FREE_RATE):
        raise ValueError(f"evaluator.benchmark must be one of {sorted(market.INDEX_NAMES)} and riskFreeRatePct a fraction from 0 to "
                         f"{MAX_RISK_FREE_RATE}, like 0.055 for 5.5% (it is {ev['riskFreeRatePct']!r})")
    if not _int(cfg["signals"]["retentionWeeks"], 1):
        raise ValueError("signals.retentionWeeks must be an integer of 1 or more")
    rates = cfg["tax"]["rates"]
    if not (all(_num(v) for k, v in rates.items() if k not in ("from", "asOf")) and is_date(rates.get("from"))):
        raise ValueError("tax.rates: the rates numbers of 0 or more and from the ISO date they took effect (the backtest's last schedule row)")
    if high := [k for k, v in rates.items() if k.endswith("Pct") and v >= 1]:
        raise ValueError(f"tax.rates: {', '.join(high)} must be a fraction below 1, like 0.2 for 20%")
    _check_mail(cfg.get("mail"))
    if not _num(cfg["lock"]["staleAfterHours"], 0):
        raise ValueError("lock.staleAfterHours must be a finite number of 0 or more")


def _call(run, cfg: dict, now, log, report: Report, args) -> None:
    """Run a stage; a read the market data update held past lock.readerWaitSeconds is a gate (exit 3), retried like data not
    ready yet."""
    with market.busy_as(Gate):
        run(cfg, now, log, report, args)


def _mail_file() -> str:
    """The file whose mail block a failed run that could not load its config is reported with: live.json."""
    return str(safe_path(CONFIG_PATH))


def component(name: str) -> stage.Component:
    """The stages of app.<name>: live.json, one run lock in the risk folder (the live run and the evaluation never overlap),
    risk_status.json and the digest mail (live.json's mail block)."""
    return stage.Component(
        name, load_config=load_config, config_file=_mail_file, logs=lambda cfg: Path(cfg["paths"]["logs"]),
        call=_call, check=lambda cfg: market.check_config(), lock=lambda cfg: run_lock(cfg, "risk"), report=Report,
        finish=write_status, force=True)


COMPONENT = component("live")
REPORT = component("report")
run_stage = partial(stage.run_stage, COMPONENT)
report_stage = partial(stage.run_stage, REPORT)
