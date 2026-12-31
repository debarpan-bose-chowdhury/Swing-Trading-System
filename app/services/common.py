"""The Engine's plumbing: its config loaded and checked, and the stage runners of app.services. The config is one file and a folder:
app/config/engine.json (the placeholders flag, the gate with the index it needs a row of, shadow, signals, the run lock's staleness
and the mail block; live.json folded in on 28 Dec 2026, values unchanged) and ENGINE_HOME (app.core.home: the Engine's folder, given
to the rest as paths.risk, and its logs, paths.logs).

Every setting has one place: a strategy's settings are its accepted settings file (risk.api), the account's limits account.json,
the cost model the portfolio's (portfolio.api.cost_model, read into the loaded config as costs), the cap buckets market data's
(their names read into it as buckets), the figures' conventions, the tax schedule and the benchmark the stats compare against the
Evaluator's (evaluator/config.json, asked by the evaluate stage), and the rest engine.json. Also here: what one stage run did
(Report) and the status file it writes (risk_status.json), and the stages' timing constants."""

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
from app.core.clock import iso
from app.core.home import LOGS, resolve_home
from app.files import read_json_or_none, run_lock, safe_path, write_json
from app.services import stage
from portfolio.api import check_costs, cost_model

ENGINE_CONFIG = "app/config/engine.json"
SESSION_FINAL = "20:00"  # a session is final after this IST time (the market data store's final cut-off)
# Defaults of the exposed numbers (Parameter Exposure S1): a missing config key falls back to the value that used to be hardcoded.
CARRY_OVER_DAYS = 7  # shadow.carryOverDays: a signal whose Open was missing is retried for this long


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
    data = read_json_or_none(path)
    data = data if isinstance(data, dict) else {}  # a spoiled file is written new
    before = data.get(report.stage)
    block = {"status": report.status(), "runDate": iso(now.date()), "finishedAt": now.isoformat(timespec="seconds"), **report.block}
    for k in report.keep:
        block.setdefault(k, before.get(k) if isinstance(before, dict) else None)
    data[report.stage] = block
    write_json(path, data)


def _num(v, lo: float = 0, hi: float | None = None) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= lo and (hi is None or v <= hi)


# Every key the file may hold, block by block (CONVENTIONS 5: an unknown key at any depth is refused, so a misspelt one is never
# read as its default).
KNOWN_ENGINE = {"placeholders": None, "gate": {"index", "maxMissingShare", "maxLedgerLagTradingDays", "retryUntil"},
                "shadow": {"enabled", "carryOverDays"}, "signals": {"retentionWeeks"}, "lock": {"staleAfterHours"},
                "mail": {"smtpHost", "smtpPort", "sender", "recipients"}}
OPTIONAL_ENGINE = {"shadow.carryOverDays"}  # left out: CARRY_OVER_DAYS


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
    """engine.json, with ENGINE_HOME as paths.risk and its logs folder as paths.logs, the portfolio's cost model (costs,
    portfolio.api.cost_model) and the live cap buckets' names, highest first (buckets, market data's), checked for the stage
    (validate)."""
    cfg = _file(ENGINE_CONFIG, KNOWN_ENGINE)
    home = resolve_home(env)
    cfg["paths"] = {"risk": str(home), "logs": str(home / LOGS)}
    cfg["buckets"] = market.bucket_names()  # market data's liveBuckets, checked when its config loads
    cfg["costs"] = cost_model()  # the portfolio's, checked when it reads it; here also against the size groups
    check_costs(cfg["costs"], "the portfolio's cost model (portfolio/config/costs.json): costs", cfg["buckets"])
    validate(cfg, stage)
    return cfg


def _check_mail(mail: object) -> None:
    """The mail block: a placeholder ("<set at deployment>") is allowed and only skips the mail (app.adapters.mailer)."""
    if not isinstance(mail, dict):
        raise ValueError("mail: missing (an object of smtpHost, smtpPort, sender and recipients)")
    for k in ("smtpHost", "sender"):
        if not isinstance(mail.get(k), str) or not mail[k] or not mail[k].isprintable():
            raise ValueError(f"mail.{k}={mail.get(k)!r}: must be text on one line")
    if not _int(mail.get("smtpPort"), 1) or mail["smtpPort"] > 65535:
        raise ValueError(f"mail.smtpPort={mail.get('smtpPort')!r}: must be a port number, 1 to 65535")
    to = mail.get("recipients")
    if not isinstance(to, list) or not all(isinstance(r, str) and r.isprintable() and ("@" in r or r.startswith("<")) for r in to):
        raise ValueError('mail.recipients must be a list of addresses, each on one line, like ["you@example.com"]')


def validate(cfg: dict, stage: str) -> None:
    """Raises ValueError naming the first broken rule; cfg is load_config's."""
    known = {**KNOWN_ENGINE, "paths": {"risk", "logs"}, "costs": None, "buckets": None}  # the three load_config adds
    if unknown := _unknown(cfg, known):
        raise ValueError(f"engine.json: unknown key {', '.join(unknown)} (a misspelt key is never read as its default)")
    if missing := [f"{b}.{k}" for b, keys in KNOWN_ENGINE.items() if keys and b != "mail" for k in sorted(keys)
                   if k not in cfg[b] and f"{b}.{k}" not in OPTIONAL_ENGINE]:
        raise ValueError(f"engine.json: missing {', '.join(missing)}")
    if not isinstance(cfg["placeholders"], bool):
        raise ValueError(f"engine.json: placeholders must be true or false, got {cfg['placeholders']!r}")
    if stage == "run" and cfg["placeholders"]:
        raise ValueError("engine.json still has placeholders: true (its mail block holds example values); replace the example values "
                         "and set it to false")
    g = cfg["gate"]
    if not (_num(g["maxMissingShare"], 0, 1) and g["maxMissingShare"] < 1 and _int(g["maxLedgerLagTradingDays"], 0) and _clock(g["retryUntil"])):
        raise ValueError("gate: maxMissingShare in [0, 1) (at 1 a day without any price would pass), maxLedgerLagTradingDays integer, "
                         "retryUntil a time of day like '08:00'")
    if g["index"] not in market.INDEX_NAMES:
        raise ValueError(f"gate.index must be one of {sorted(market.INDEX_NAMES)} (the index whose row the gate needs and the NAV row records)")
    if not (isinstance(cfg["shadow"]["enabled"], bool) and _int(cfg["shadow"].get("carryOverDays", CARRY_OVER_DAYS), 0)):
        raise ValueError("shadow: enabled true or false and carryOverDays an integer of 0 or more")
    if not _int(cfg["signals"]["retentionWeeks"], 1):
        raise ValueError("signals.retentionWeeks must be an integer of 1 or more")
    _check_mail(cfg.get("mail"))
    if not _num(cfg["lock"]["staleAfterHours"], 0):
        raise ValueError("lock.staleAfterHours must be a finite number of 0 or more")


def _call(run, cfg: dict, now, log, report: Report, args) -> None:
    """Run a stage; a read the market data update held past lock.readerWaitSeconds is a gate (exit 3), retried like data not
    ready yet."""
    with market.busy_as(Gate):
        run(cfg, now, log, report, args)


def _mail_file() -> str:
    """The file whose mail block a failed run that could not load its config is reported with: engine.json."""
    return str(safe_path(ENGINE_CONFIG))


def component(name: str) -> stage.Component:
    """The stages of app.<name>: engine.json, one run lock in the risk folder (the live run and the evaluation never overlap),
    risk_status.json and the digest mail (engine.json's mail block)."""
    return stage.Component(
        name, load_config=load_config, config_file=_mail_file, logs=lambda cfg: Path(cfg["paths"]["logs"]),
        call=_call, check=lambda cfg: market.check_config(), lock=lambda cfg: run_lock(cfg, "risk"), report=Report,
        finish=write_status, force=True)


COMPONENT = component("live")
REPORT = component("report")
run_stage = partial(stage.run_stage, COMPONENT)
report_stage = partial(stage.run_stage, REPORT)
