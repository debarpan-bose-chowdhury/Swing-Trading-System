"""Configuration: the packaged config.json overlaid by a file of the user's, the database folder, and the sources a run uses.

load_config refuses a key the packaged file doesn't have (a typo would otherwise be ignored silently), except sources.contractMaster and
sources.contractBars (OPTIONAL_SOURCES: futures and options, not fetched unless an overlay names their sources), and inside a block whose
default is null (indexAliases, underlyingAliases, symbolMap, nseFiles.tapeRules, paths.home), which the overlay gives whole;
underlyingAliases must then map names to names, indexAliases names to lists of names, and symbolMap and nseFiles.symbolChangeCopy
must be null or a path. Every source a sources.<dataset>.order names must be one of
SOURCE_NAMES (but in an OPTIONAL_SOURCES block, which names a source the caller registers). Secrets are never in config: SmartAPI
reads ANGEL_* and the mailer SMTP_USER / SMTP_PASSWORD from the environment, filled in from the credentials file (load_env).
"""

import logging
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import TYPE_CHECKING

from marketdata.core.calendar import Calendar
from marketdata.core.models import SourceLimits
from marketdata.core.universe import check_live_rules
from marketdata.credentials import CREDENTIALS, unset
from marketdata.files import read_json
from marketdata.services.ratelimit import Breaker, TokenBucket

if TYPE_CHECKING:
    import requests

PACKAGED = Path(__file__).with_name("config.json")
REPO = Path(__file__).resolve().parents[1]  # nseFiles.localDirs entries that are relative resolve against it
CREDENTIALS_FILE = Path(__file__).with_name("credentials.env")  # git-ignored; credentials.env.example is the template
SECRET_NAMES = (*CREDENTIALS, "SMTP_USER", "SMTP_PASSWORD")
FREE_KEYS = {"_comment"}  # allowed anywhere in an overlay
SOURCE_NAMES = ("nse_files", "nse_site", "smartapi", "yahoo", "niftyindices")
OPTIONAL_SOURCES = ("contractMaster", "contractBars")  # data sets config.json leaves out (none fetched); an overlay may add their blocks
UNDERLYING_ALIASES = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}  # NSE F&O name -> the stored index (config underlyingAliases: null)

log = logging.getLogger("marketdata.config")


_KINDS = {dict: "a block", list: "a list", str: "text", bool: "true or false"}


def _same_kind(default: object, value: object) -> bool:
    """Whether value may stand for the packaged default: null either way, the same JSON type, or any two numbers."""
    number = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    return default is None or value is None or type(default) is type(value) or (number(default) and number(value))


def _overlay(base: dict, extra: dict, where: str) -> dict:
    """base with extra's keys laid over it; a key base lacks raises ValueError naming its path (but an OPTIONAL_SOURCES block)."""
    out = dict(base)
    for key, value in extra.items():
        path = f"{where}.{key}" if where else key
        if key in FREE_KEYS:
            out[key] = value
            continue
        if key not in base and where == "sources" and key in OPTIONAL_SOURCES:
            if not isinstance(value, dict) or not isinstance(value.get("order"), list) or set(value) - {"order", "chosen", *FREE_KEYS}:
                raise ValueError(f"config {path} must be {{\"order\": [source names], \"chosen\": false}}, got {value!r}")
            out[key] = value
            continue
        if key not in base:
            raise ValueError(f"unknown config key {path!r} (known here: {', '.join(sorted(base))})")
        if isinstance(base[key], dict) and isinstance(value, dict):
            out[key] = _overlay(base[key], value, path)
        elif not _same_kind(base[key], value):
            raise ValueError(f"config {path} must be {_KINDS.get(type(base[key]), 'a number')}, got {value!r}")
        else:
            out[key] = value  # a value, a list, or a block whose default is null
    return out


def load_config(path: Path | None = None, env: Mapping[str, str] | None = None) -> dict:
    """The packaged config.json, overlaid by the file at path, else the file MARKETDATA_CONFIG names (if set). Both are read with
    files.read_json (a key named twice is refused); every error names the file: an unknown key raises
    ValueError("<file>: unknown config key '<key.path>' ...")."""
    env = os.environ if env is None else env
    cfg = read_json(PACKAGED)
    extra = path if path is not None else env.get("MARKETDATA_CONFIG")
    if extra:
        overlay = read_json(Path(extra))
        try:
            cfg = _overlay(cfg, overlay, "")
        except ValueError as e:
            raise ValueError(f"{extra}: {e}") from None
    for key, value, parse, form in (("historyStart", cfg["historyStart"], date.fromisoformat, "an ISO date YYYY-MM-DD"),
                                    ("session.finalAfterIST", cfg["session"]["finalAfterIST"], time.fromisoformat, "a time HH:MM")):
        try:
            parse(value)
        except (TypeError, ValueError):
            raise ValueError(f"{extra or PACKAGED}: {key}: must be {form}, got {value!r}") from None
    _check_orders(cfg, extra or PACKAGED)
    _check_aliases(cfg.get("underlyingAliases"))
    _check_index_aliases(cfg.get("indexAliases"))
    check_live_rules(cfg.get("liveBuckets"), f"{extra or PACKAGED}: liveBuckets")
    for key, value in (("symbolMap", cfg.get("symbolMap")), ("nseFiles.symbolChangeCopy", cfg["nseFiles"].get("symbolChangeCopy"))):
        if value is not None and not _names(value):
            raise ValueError(f"{extra or PACKAGED}: {key}: must be null or a file path, got {value!r}")
    return cfg


def _names(*xs: object) -> bool:
    return all(isinstance(x, str) and x for x in xs)


def _check_orders(cfg: dict, where: object) -> None:
    """Every order entry of a data set build_sources serves names one of its sources (SOURCE_NAMES); else ValueError naming the
    file, so a typo (nse_file) is refused instead of dropped from the order. The OPTIONAL_SOURCES data sets are left open: no
    built-in source serves them yet, so their order names a source the caller registers itself."""
    for dataset, block in cfg["sources"].items():
        if dataset in OPTIONAL_SOURCES:
            continue
        for name in block["order"]:
            if name not in SOURCE_NAMES:
                raise ValueError(f"{where}: sources.{dataset}.order: unknown source {name!r} (known: {', '.join(SOURCE_NAMES)})")


def _check_aliases(block: object) -> None:
    """config underlyingAliases is null or maps names to names (non-empty text to non-empty text); else ValueError."""
    if block is not None and not (isinstance(block, dict) and all(_names(k, v) for k, v in block.items())):
        raise ValueError(f"config underlyingAliases must be null or map an F&O source's underlying name to a stored symbol, got {block!r}")


def _check_index_aliases(block: object) -> None:
    """config indexAliases is null or maps index names to lists of older names (all non-empty text); else ValueError."""
    if block is not None and not (isinstance(block, dict) and all(_names(k) and isinstance(v, list) and _names(*v) for k, v in block.items())):
        raise ValueError(f"config indexAliases must be null or map an index's name to a list of its older names, got {block!r}")


def load_env(env: Mapping[str, str] | None = None, path: Path | None = None) -> dict[str, str]:
    """env (default os.environ) with the secrets it leaves unset filled in from the credentials file: path, else the file
    MARKETDATA_CREDENTIALS names, else marketdata/credentials.env. Lines are NAME=value; only SECRET_NAMES are read, a value that
    still reads <placeholder> (starts with < and ends with >) counts as unset, and a set environment variable wins. Values are never logged."""
    out = dict(os.environ if env is None else env)
    chosen = Path(path) if path is not None else Path(out.get("MARKETDATA_CREDENTIALS") or CREDENTIALS_FILE)
    if not chosen.is_file():
        return out
    for number, line in enumerate(chosen.read_text(encoding="utf-8-sig").splitlines(), 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        name, sep, value = (part.strip() for part in text.partition("="))
        if not sep or name not in SECRET_NAMES:
            log.warning("credentials file %s line %d skipped: not a known NAME=value line", chosen.name, number)
            continue
        value = value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"" else value
        if unset(out.get(name)) and not unset(value):
            out[name] = value
    return out


def home(cfg: dict, env: Mapping[str, str] | None = None) -> Path:
    """The database folder: MARKETDATA_HOME, else config paths.home, else C:\\MarketData on Windows and ~/.marketdata elsewhere."""
    env = os.environ if env is None else env
    chosen = env.get("MARKETDATA_HOME") or (cfg.get("paths") or {}).get("home")
    if chosen:
        return Path(chosen).expanduser()
    return Path("C:/MarketData") if sys.platform == "win32" else Path.home() / ".marketdata"


def limits(cfg: dict, source: str) -> SourceLimits:
    """A source's SourceLimits from config limits.<source>."""
    block = cfg["limits"][source]
    return SourceLimits(
        calls_per_second=float(block["callsPerSecond"]),
        min_gap_seconds=float(block.get("minGapSeconds") or 0),
        history_start=block.get("historyStart") or "2007-09-17",
        hourly_budget=block.get("hourlyBudget"),
        symbols_per_call=int(block.get("symbolsPerCall") or 1),
    )


def local_dirs(cfg: dict) -> list[Path]:
    """config nseFiles.localDirs: folders NseFiles reads a day's file from before the network (a relative entry resolves against the
    repository root, so the default backtest/data/bhav/raw is the backtest's bhavcopy cache: <ISO day>.csv and <ISO day>.missing)."""
    return [_repo_path(d) for d in cfg["nseFiles"].get("localDirs") or []]


def _repo_path(entry: str) -> Path:
    """A config path: absolute as given (~ expanded), else against the repository root."""
    p = Path(entry).expanduser()
    return p if p.is_absolute() else REPO / p


def symbol_change_copies(cfg: dict) -> list[Path]:
    """config nseFiles.symbolChangeCopy as a list (empty when null): the saved copy of NSE's symbol-change file NseFiles reads when the
    download fails and it has no cached copy."""
    entry = cfg["nseFiles"].get("symbolChangeCopy")
    return [_repo_path(entry)] if entry else []


def symbol_map(cfg: dict) -> Path | None:
    """config symbolMap: the manual rename map (a CSV of old,new,date), None when null."""
    entry = cfg.get("symbolMap")
    return _repo_path(entry) if entry else None


def orders(cfg: dict) -> dict[str, list[str]]:
    """Data set -> its source names in order (config sources.<dataset>.order); a data set with no block has no sources."""
    return {dataset: list(block["order"]) for dataset, block in cfg["sources"].items()}


def underlying_aliases(cfg: dict) -> dict[str, str]:
    """A contract's underlying as an F&O source names it -> the stored instrument's symbol (config underlyingAliases, given whole; null:
    UNDERLYING_ALIASES), so NSE's "NIFTY" finds the stored "NIFTY 50" instead of becoming a second Nifty."""
    block = cfg.get("underlyingAliases")
    return dict(UNDERLYING_ALIASES if block is None else block)


class CalendarRef:
    """The run's calendar, shared by reference: providers built before the calendar step keep this object, and the run swaps the
    Calendar inside once the step has stored the holidays."""

    def __init__(self, calendar: Calendar):
        self.current = calendar

    def __getattr__(self, name: str):
        return getattr(self.current, name)


@dataclass
class SourceSet:
    """The sources of one run, built once: each provider with its own bucket and breaker. Every step of the run, the sample check
    included, uses these same instances (SmartAPI's login latch is per instance)."""

    registry: dict[str, object]
    breakers: dict[str, Breaker] = field(default_factory=dict)
    buckets: dict[str, TokenBucket] = field(default_factory=dict)

    def close(self) -> None:
        """Log out of every source that holds a session (SmartAPI), best effort."""
        for source in self.registry.values():
            closer = getattr(source, "close", None)
            if callable(closer):
                closer()


def build_sources(
    cfg: dict,
    env: Mapping[str, str],
    *,
    calendar: Calendar | CalendarRef,
    now: Callable[[], datetime] | None = None,
    on_call: Callable | None = None,
    session: "requests.Session | None" = None,
    download: Callable[..., object] | None = None,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> SourceSet:
    """Every provider with its limits from config, its TokenBucket and its Breaker (trip after breaker.tripAfter rate limits in a
    row). A source whose credentials aren't all set in env is left out, with one log line naming the source. on_call receives every
    HttpClient CallRecord and one for each Yahoo download (yahoo.recorded_download); session, download, clock and sleep are for tests
    (None: requests, yfinance, the real clock)."""
    from marketdata.providers import smartapi  # the providers load here, so a reader of config (the read API) loads none
    from marketdata.providers.http import HttpClient
    from marketdata.providers.niftyindices import NiftyIndices
    from marketdata.providers.niftyindices import body_error as tri_body_error
    from marketdata.providers.nse_files import NseFiles
    from marketdata.providers.nse_site import NseSite
    from marketdata.providers.yahoo import Yahoo, recorded_download

    trip = int(cfg["breaker"]["tripAfter"])
    built = SourceSet({})
    for name in SOURCE_NAMES:
        built.buckets[name] = TokenBucket(limits(cfg, name), clock=clock, sleep=sleep)
        built.breakers[name] = Breaker(trip)

    def client(name: str, headers: dict | None = None, body_error: Callable[[object], str | None] | None = None):
        return HttpClient(name, built.buckets[name], built.breakers[name], on_call, headers or {}, session=session, body_error=body_error)

    nse = cfg["nseFiles"]
    cache = nse.get("cacheDir")
    cache_dir = (home(cfg, env) / cache) if cache and not Path(cache).is_absolute() else (Path(cache) if cache else None)
    built.registry["nse_files"] = NseFiles(
        client("nse_files"),
        cache_dir,
        local_dirs(cfg),
        calendar=calendar,
        now=now,
        limits=limits(cfg, "nse_files"),
        tape_rules=nse.get("tapeRules"),
        index_aliases=cfg.get("indexAliases"),
        symbol_change_copies=symbol_change_copies(cfg),
    )
    built.registry["nse_site"] = NseSite(client("nse_site"), calendar=calendar, now=now, limits=limits(cfg, "nse_site"))
    missing = [n for n in CREDENTIALS if unset(env.get(n))]
    if missing:
        log.info("smartapi left out of this run: its credentials are not all set")
    else:
        http = smartapi.client(built.buckets["smartapi"], built.breakers["smartapi"], on_call, session=session)
        built.registry["smartapi"] = smartapi.SmartApi(http, env, limits=limits(cfg, "smartapi"), sleep=sleep)
    yahoo_download = download if on_call is None else recorded_download(on_call, download, clock)  # yfinance's calls reach on_call too
    built.registry["yahoo"] = Yahoo(yahoo_download, built.buckets["yahoo"], built.breakers["yahoo"], limits=limits(cfg, "yahoo"))
    built.registry["niftyindices"] = NiftyIndices(client("niftyindices", body_error=tri_body_error), limits=limits(cfg, "niftyindices"))
    return built
