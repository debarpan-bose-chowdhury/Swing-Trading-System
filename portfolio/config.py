"""The portfolio's configuration: the packaged config.json, overlaid by the file PORTFOLIO_CONFIG names (an unknown key is
refused by its path, so a typo is never ignored), and the record's home. Relative file paths resolve against the repository.
Secrets are never in config."""

import math
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from portfolio.core.charges import iso_date
from portfolio.files import read_json

PACKAGED = Path(__file__).with_name("config.json")
REPO = Path(__file__).resolve().parents[1]
FREE_KEYS = {"_comment"}
FILES = ("seedFile", "cashFlowsFile", "costsFile")
IN_HOME = {"seedFile": "seed_positions.csv", "cashFlowsFile": "cash_flows.csv"}  # their file in the home when the config leaves them null
MAIL_KEYS = ("smtpHost", "smtpPort", "sender", "recipients")


def _overlay(base: dict, extra: dict, where: str) -> dict:
    out = dict(base)
    for key, value in extra.items():
        path = f"{where}.{key}" if where else key
        if key in FREE_KEYS:
            continue
        if key not in base:
            raise ValueError(f"unknown config key {path!r} (known here: {', '.join(sorted(k for k in base if k not in FREE_KEYS))})")
        out[key] = _overlay(base[key], value, path) if isinstance(base[key], dict) and isinstance(value, dict) else value
    return out


def _same_kind(value: object, default: object) -> bool:
    if isinstance(default, bool) or isinstance(value, bool):
        return type(value) is type(default)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and math.isfinite(value) and value > 0
    if isinstance(default, list):
        return isinstance(value, list) and bool(value) and all(_same_kind(v, default[0]) for v in value) if default else isinstance(value, list)
    return isinstance(value, type(default))


RATE_KEYS = ("sttBuyPct", "sttSellPct", "stampBuyPct", "ipftPct")
HIGHEST_RATE = 0.01  # of turnover: several times any rate charged, and below the same rate typed in percent (0.05 for 0.05%)
MOST = {"maxRetries": 10, "loginAttempts": 5}  # whole numbers; the broker locks a login that keeps failing
MARKET_CLOSE = "15:30"


def _rate(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= HIGHEST_RATE


def _check_segments(segments: object) -> None:
    """segmentCosts: each segment's txnPct (exchange -> a fraction), brokerage equity or flat (not for DELIVERY, which is the
    costsFile's model on another exchange), and fractions only for the optional rates."""
    if not isinstance(segments, dict):
        raise ValueError(f"config segmentCosts must be a mapping of segments, got {segments!r}")
    if "asOf" in segments and not iso_date(segments["asOf"]):
        raise ValueError(f"config segmentCosts.asOf must be a date YYYY-MM-DD, got {segments['asOf']!r}")
    for name, rates in segments.items():
        if name in FREE_KEYS or name == "asOf":
            continue
        where = f"config segmentCosts.{name}"
        if not isinstance(rates, dict) or not isinstance(rates.get("txnPct"), dict) or not rates["txnPct"]:
            raise ValueError(f"{where} needs txnPct: exchange -> its exchange charge as a fraction")
        if not all(isinstance(x, str) and _rate(v) for x, v in rates["txnPct"].items()):
            raise ValueError(f"{where}.txnPct must give each exchange a fraction from 0 to {HIGHEST_RATE}, got {rates['txnPct']!r}")
        if name != "DELIVERY" and rates.get("brokerage") not in ("equity", "flat"):
            raise ValueError(f"{where}.brokerage must be equity or flat, got {rates.get('brokerage')!r}")
        for key in RATE_KEYS:
            if key in rates and not _rate(rates[key]):
                raise ValueError(f"{where}.{key} must be a fraction from 0 to {HIGHEST_RATE}, got {rates[key]!r}")
        unknown = set(rates) - {"txnPct", "brokerage", "dpOnSell", *RATE_KEYS, *FREE_KEYS}
        if unknown:
            raise ValueError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")


def _check(cfg: dict, packaged: dict) -> None:
    for key, kind in (("ignoreSymbols", list), ("observedQtyFields", list), ("broker", dict)):
        if not isinstance(cfg[key], kind):
            raise ValueError(f"config {key} must be a {kind.__name__}, got {cfg[key]!r}")
    for key, default in packaged["broker"].items():
        if key in FREE_KEYS:
            continue
        if not _same_kind(cfg["broker"][key], default):
            above = ", above 0" if isinstance(default, (int, float)) else ""
            raise ValueError(f"config broker.{key} must be like {default!r} (a {type(default).__name__}{above}), got {cfg['broker'][key]!r}")
    for key, most in MOST.items():
        if not isinstance(cfg["broker"][key], int) or cfg["broker"][key] > most:
            raise ValueError(f"config broker.{key} must be a whole number from 1 to {most}, got {cfg['broker'][key]!r}")
    if not all(isinstance(s, str) and re.fullmatch(r"[A-Z0-9&_-]+", s) for s in cfg["ignoreSymbols"]):
        raise ValueError(f"config ignoreSymbols must list symbols in capitals, as the broker writes them, got {cfg['ignoreSymbols']!r}")
    for key in ("snapshotRetentionDays", "backupRetentionDays", "actionGraceDays"):
        if not (isinstance(cfg[key], int) and not isinstance(cfg[key], bool) and cfg[key] >= 1):
            raise ValueError(f"config {key} must be a whole number of days, 1 or more, got {cfg[key]!r}")
    fields = cfg["observedQtyFields"]
    if not fields or not all(isinstance(f, str) and f for f in fields) or len(set(fields)) != len(fields):
        raise ValueError(f"config observedQtyFields must name the holdings fields that count, each once, e.g. [\"quantity\"], got {fields!r}")
    for key in FILES:
        if not (isinstance(cfg[key], str) and cfg[key]) and not (key in IN_HOME and cfg[key] is None):
            raise ValueError(f"config {key} must be a file path" + (" or null (its file in the home)" if key in IN_HOME else ""))
    mail = cfg["mail"]
    if not (isinstance(mail, dict) and set(mail) - FREE_KEYS == set(MAIL_KEYS) and isinstance(mail["recipients"], list)
            and isinstance(mail["smtpPort"], int) and not isinstance(mail["smtpPort"], bool) and 0 < mail["smtpPort"] < 65536):
        raise ValueError(f"config mail must hold {', '.join(MAIL_KEYS)} (recipients a list, smtpPort a port number), got {mail!r}")
    if not all(isinstance(r, str) and "@" in r for r in mail["recipients"]):
        raise ValueError(f"config mail.recipients must be a list of addresses, got {mail['recipients']!r}")
    _check_segments(cfg["segmentCosts"])
    at = cfg["syncAfter"]
    if not (isinstance(at, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at)):
        raise ValueError(f"config syncAfter must be HH:MM IST, got {at!r}")
    if at < MARKET_CLOSE:
        raise ValueError(f"config syncAfter must not be before the market's close, {MARKET_CLOSE} IST: the day's trades would be booked unfinished; got {at!r}")
    if cfg["home"] is not None and not isinstance(cfg["home"], str):
        raise ValueError(f"config home must be null or a folder, got {cfg['home']!r}")


def load_config(path: Path | None = None, env: Mapping[str, str] | None = None) -> dict:
    """The packaged config, overlaid by the file at path, else the one PORTFOLIO_CONFIG names; each error names the file. The
    file paths come back absolute (relative ones against the repository; a null seedFile or cashFlowsFile is its file in the home) and
    confined (confined()), and home resolved (home())."""
    env = os.environ if env is None else env
    cfg = packaged = read_json(PACKAGED)
    extra = path if path is not None else env.get("PORTFOLIO_CONFIG")
    source = Path(extra) if extra else PACKAGED
    try:
        if extra:
            overlay = read_json(source)
            if not isinstance(overlay, dict):
                raise ValueError(f"must hold an object of settings, got a {type(overlay).__name__}")
            cfg = _overlay(cfg, overlay, "")
        _check(cfg, packaged)
    except ValueError as e:
        raise ValueError(f"{source}: {e}") from None
    cfg["home"] = str(home(cfg, env))
    roots = [REPO, Path(cfg["home"]), *([source.parent] if extra else [])]
    for key in FILES:
        if cfg[key] is None:
            cfg[key] = IN_HOME[key]
            p = Path(cfg["home"]) / cfg[key]
            cfg[key] = confined(p, roots, f"{source}: config {key}")
            continue
        p = Path(cfg[key]).expanduser()
        cfg[key] = confined(p if p.is_absolute() else REPO / p, roots, f"{source}: config {key}")
    return cfg


def confined(path: Path, roots: list[Path], what: str) -> str:
    """path, its links resolved, when it lies in one of roots (the repository, the record's home, the overlay file's folder);
    ValueError otherwise. A file the config names is read and its rows recorded, so it can't be just anywhere on the disk."""
    real = os.path.realpath(path)
    for root in roots:
        base = os.path.realpath(root)
        try:
            if os.path.commonpath([base, real]) == base:
                return real
        except ValueError:  # Windows: another drive
            continue
    raise ValueError(f"{what} {path} must be inside the repository, the record's home or the overlay file's folder")


def home(cfg: Mapping, env: Mapping[str, str] | None = None) -> Path:
    """The record's folder: PORTFOLIO_HOME, else config home, else C:/Portfolio on Windows and ~/.portfolio elsewhere."""
    env = os.environ if env is None else env
    chosen = env.get("PORTFOLIO_HOME") or cfg.get("home")
    if chosen:
        path = Path(chosen).expanduser()
        return path if path.is_absolute() else REPO / path  # the scheduled task's working folder may differ
    return Path("C:/Portfolio") if sys.platform == "win32" else Path.home() / ".portfolio"
