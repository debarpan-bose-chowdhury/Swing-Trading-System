"""Backtest config: load backtest.json and check it. The strategy (a Strategy SDK strategy in STRATEGY_HOME) with its settings file,
app/config/costs.json's cost model and live.json are read as the base and never written.

validate() works per section: `python -m backtest.run --check` validates every section, a run only the sections it uses
(RUN_SECTIONS). An overlay or --set key that backtest.json (or, under costs, the cost model) does not have is refused as
`<file>: <key>: unknown key` (unknown_key); a strategy setting under strategy.params is checked by the strategy's declared settings.

Also here: apply_overlay (--overlay files, deep-merged in order), apply_set (--set edits of the strategy's settings and the costs),
deep_merge, setup (the run's strategy loaded with its settings, the cost model and the size groups: RunSetup),
live_settings (what a run reads of app/config/live.json: the carry-over days and the evaluator), current_tax_row (live.json's
tax.rates, which load() appends to tax.schedule as its last row: today's rates have one place, the live tax report's), load_account (the account.json
every order of the run is reviewed against, `account`: a path inside the working directory or the repository; its values paths
are not read by a backtest), config_hash (the hash in a run's manifest and file name, the account file's SHA-256 included),
strategy_label, and the small readers carry_over_days, restart_after and bucket_names.

The strategy block: {"name": a strategy folder in STRATEGY_HOME, "settings": a settings file in its settings/ folder (by name, without
.json) or a path to one, "params": settings to change over the file's, "label": optional}.
"""

import copy
import hashlib
import json
import os
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from backtest.files import read_json, read_json_inside, safe_path
from portfolio.core.charges import check_costs
from risk.core.account import Account, AccountError, parse_account
from strategy_sdk import api as sdk

SETTINGS_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")  # a strategy or settings name (the SDK's names; safe in a file name)
LABEL_RE = re.compile(r"[A-Za-z0-9._-]+")  # strategy.label: also a part of the run file name

CONFIG_PATH = "backtest/config/backtest.json"
LIVE_CONFIG = "app/config/live.json"  # the evaluator block and today's tax rates (read as files: the backtest imports nothing of the Engine)
ENGINE_CONFIG = "app/config/engine.json"  # the Engine's shadow.carryOverDays
CARRY_OVER_DAYS = 7  # engine.json shadow.carryOverDays when it is left out
COSTS_PATH = "app/config/costs.json"  # the one cost model (portfolio.core.charges reads its rates; the daily run uses it too)
REPO_ROOT = os.path.realpath(Path(__file__).resolve().parents[1])

# Keys an overlay or --set may add that backtest.json does not set: the strategy's label. A "_note" is accepted at any depth.
OPTIONAL = {("strategy", "label")}
OPEN = {("stress",), ("strategy", "params")}  # blocks of named entries: an overlay may add a name (a setting: the strategy checks it)
# Every section validate() knows. A run validates RUN_SECTIONS (what it uses); --check validates all of them.
SECTIONS = ("window", "capital", "fill", "tax", "drawdownRestart", "stress", "surv", "costs", "prep", "universe", "compute",
            "strategy", "ledger", "execution", "evaluation", "account")
RUN_SECTIONS = tuple(s for s in SECTIONS if s != "prep")


def _is_date(v) -> bool:
    try:
        date.fromisoformat(str(v))
        return True
    except ValueError:
        return False


def _num(v, lo: float = 0, hi: float | None = None) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v >= lo and (hi is None or v <= hi)


def _int(v, lo: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= lo


def _block(cfg: dict, name: str) -> dict:
    b = cfg.get(name)
    if not isinstance(b, dict):
        raise ValueError(f"{name}: the block is missing (see backtest/config/backtest.json)")
    return b


def _per_bucket(v, name: str, hi: float | None, buckets: list[str] | None, every: bool) -> None:
    """v: null or {bucket: number} with every number in (0, hi]; with buckets, the keys must be buckets (all of them when every)."""
    if v is None:
        return
    if not (isinstance(v, dict) and v and all(isinstance(k, str) and _num(x) and x > 0 and (hi is None or x <= hi) for k, x in v.items())):
        rng = f"in (0, {hi:g}]" if hi is not None else "greater than 0"
        raise ValueError(f"{name}: null or an object of bucket -> number {rng}, got {v!r}")
    if buckets is not None:
        unknown, missing = set(v) - set(buckets), set(buckets) - set(v)
        if unknown or (every and missing):
            raise ValueError(f"{name}: the buckets are {buckets}" + (f"; unknown {sorted(unknown)}" if unknown else "")
                             + (f"; missing {sorted(missing)}" if every and missing else ""))


def _execution(cfg: dict, buckets: list[str] | None) -> None:
    ex = _block(cfg, "execution")
    sl = ex.get("slippage")
    if not (isinstance(sl, dict) and sl.get("model") in ("fixed", "sqrt")):
        raise ValueError("execution.slippage: {model: fixed or sqrt, k: null or {bucket: k in basis points}}")
    if sl["model"] == "sqrt" and sl.get("k") is None:
        raise ValueError("execution.slippage: model sqrt needs k (basis points, greater than 0) for every bucket")
    _per_bucket(sl.get("k"), "execution.slippage.k", None, buckets, every=sl["model"] == "sqrt")
    _per_bucket(ex.get("volumeCapPct"), "execution.volumeCapPct (percent of the session's volume)", 100, buckets, every=False)
    # circuitBandPct: null (off) or {bucket: band %}; a bucket left out has no band, so no lock for its names (CircuitLock).
    _per_bucket(ex.get("circuitBandPct"), "execution.circuitBandPct (the price band in percent, e.g. 20)", 100, buckets, every=False)


def _strategy(cfg: dict) -> None:
    s = _block(cfg, "strategy")
    if not (isinstance(s.get("name"), str) and s["name"] and isinstance(s.get("settings"), str) and s["settings"]
            and isinstance(s.get("params", {}), dict)):
        raise ValueError("strategy: name a strategy folder in STRATEGY_HOME, settings a settings file of it (a name or a path) and "
                         "params an object of settings to change")
    if not SETTINGS_NAME_RE.fullmatch(s["name"]):
        raise ValueError(f"strategy.name: lower case letters, digits and _ (a folder in STRATEGY_HOME), got {s['name']!r}")
    if not (s["settings"].endswith(".json") or SETTINGS_NAME_RE.fullmatch(s["settings"])):
        raise ValueError(f"strategy.settings: a settings file's name (lower case letters, digits and _) or a path ending in .json, "
                         f"got {s['settings']!r}")
    if "label" in s and not (isinstance(s["label"], str) and LABEL_RE.fullmatch(s["label"])):
        raise ValueError(f"strategy.label: a non-empty text of letters, digits, '.', '_' and '-' (it names the holdout entry and the run "
                         f"file), got {s['label']!r}")


def strategy_label(cfg: dict) -> str:
    """The strategy's label: strategy.label, else NAME.SETTINGS (momentum_rotation.regime_weekly; for a settings file given by its
    path, NAME and the file's name without .json, which must then be a valid settings name). It is the holdout key, the manifest's strategy, the report's line
    under the verdict (the <title> and <h1> stay the verdict) and part of the run file name; strategy.name stays the strategy that
    is loaded. --strategy NAME that changes the strategy drops an overlay's label (run.load_config)."""
    s = cfg["strategy"]
    if s.get("label"):
        return s["label"]
    settings = Path(s["settings"]).stem if s["settings"].endswith(".json") else s["settings"]
    if not SETTINGS_NAME_RE.fullmatch(settings) or not SETTINGS_NAME_RE.fullmatch(s["name"]):
        raise ValueError(f"strategy: the label {s['name']}.{settings} would not be a safe file name; set strategy.label")
    return f"{s['name']}.{settings}"


def _ledger(cfg: dict) -> None:
    lg = _block(cfg, "ledger")
    if not (isinstance(lg.get("paise"), bool) and _int(lg.get("delistGraceSessions"), 0) and _num(lg.get("writeOffShare"), 0, 1)):
        raise ValueError("ledger: paise true/false, delistGraceSessions an integer of 0 or more and writeOffShare a number in [0, 1]")


def _evaluation(cfg: dict) -> None:
    ev = _block(cfg, "evaluation")
    if not (_num(ev.get("windowPassShare"), 0, 1) and ev["windowPassShare"] > 0 and _int(ev.get("windowYears"), 1)
            and _int(ev.get("stepYears"), 1) and _int(ev.get("holdoutDays"), 1) and isinstance(ev.get("holdoutFile"), str) and ev["holdoutFile"]):
        raise ValueError("evaluation: windowPassShare in (0, 1], windowYears, stepYears and holdoutDays integers of 1 or more, holdoutFile a path")


def _window(cfg: dict) -> None:
    w = cfg["window"]
    if not all(w[k] is None or _is_date(w[k]) for k in ("start", "end")):
        raise ValueError("window: start and end null or ISO dates")


def _capital(cfg: dict) -> None:
    if not _num(cfg["capital"]["inr"], 1):
        raise ValueError("capital: inr greater than 0")


def _fill(cfg: dict) -> None:
    carry = cfg["fill"]["carryOverDays"]
    if not (carry is None or _int(carry, 0)):
        raise ValueError("fill: carryOverDays null (use engine.json shadow.carryOverDays) or an integer of 0 or more")


def _tax(cfg: dict) -> None:
    sched = cfg["tax"]["schedule"]
    froms = [r["from"] for r in sched]
    if not sched or froms != sorted(set(froms)) or not all(_is_date(d) for d in froms):
        raise ValueError("tax.schedule: rows with ascending, unique ISO 'from' dates")
    if not all(_num(r[k]) for r in sched for k in ("stcgPct", "ltcgPct", "ltcgExemptionInr", "cessPct")):
        raise ValueError("tax.schedule: rates, exemption and cess must be numbers of 0 or more")


def _drawdown_restart(cfg: dict) -> None:
    ar = cfg.get("drawdownRestart", {"enabled": False, "afterSessions": 1})
    if not (isinstance(ar["enabled"], bool) and isinstance(ar["afterSessions"], int) and ar["afterSessions"] >= 1):
        raise ValueError("drawdownRestart: enabled true/false and afterSessions an integer of 1 or more")


def _account(cfg: dict) -> None:
    path = cfg.get("account")
    if not (isinstance(path, str) and path.endswith(".json")):
        raise ValueError(f"account: the path of an account.json (e.g. backtest/config/accounts/default.json), got {path!r}")


def _stress(cfg: dict) -> None:
    for name, spans in cfg["stress"].items():
        if not spans or not all(len(s) == 2 and _is_date(s[0]) and _is_date(s[1]) and s[0] <= s[1] for s in spans):
            raise ValueError(f"stress.{name}: a list of [start, end] ISO date pairs, start not after end")


def _surv(cfg: dict) -> None:
    sv = cfg["surv"]
    values = [*sv["circuit"].values(), *sv["thin"].values()]
    if sv["proxy"] and not all(_num(v) and v > 0 for v in values):
        raise ValueError("surv.proxy is on but a threshold is unset (null): fill circuit and thin from `python -m backtest.surv_proxy --calibrate`")
    if not all(v is None or _num(v) for v in values):
        raise ValueError("surv: thresholds are null or numbers")


def _costs(cfg: dict) -> None:
    if not isinstance(cfg.get("costs", {}), dict):
        raise ValueError("costs: an object of cost model keys to change (app/config/costs.json's costs)")


def _prep(cfg: dict) -> None:
    pr = cfg["prep"]
    if not (_num(pr["bigMovePct"], 0, 1) and _num(pr["dividendStepMin"], 0, 1) and _num(pr["dividendTolerance"], 0, 1)):
        raise ValueError("prep: bigMovePct, dividendStepMin, dividendTolerance in [0, 1]")


def _universe(cfg: dict) -> None:
    un = cfg["universe"]
    if not (
        un["mode"] in ("today", "pit")
        and isinstance(un["rankWindow"], int)
        and un["rankWindow"] >= 20
        and isinstance(un["rankMinObs"], int)
        and 1 <= un["rankMinObs"] <= un["rankWindow"]
        and isinstance(un["scopeTop"], int)
        and un["scopeTop"] >= 1
        and isinstance(un["excludePattern"], str)
        and isinstance(un.get("groups"), list) and un["groups"] and all(isinstance(g, str) and g for g in un["groups"])
        and len(set(un["groups"])) == len(un["groups"])
    ):
        raise ValueError("universe: mode today/pit, rankWindow >= 20, 1 <= rankMinObs <= rankWindow, scopeTop >= 1, excludePattern a regex, "
                         "groups the size groups (LargeCap, MidCap, SmallCap), each once")


MAX_WORKERS = 8  # the largest compute.workers and --workers


def _compute(cfg: dict) -> None:
    c = cfg["compute"]
    if not (isinstance(c["workers"], int) and 1 <= c["workers"] <= MAX_WORKERS):
        raise ValueError(f"compute: workers an integer from 1 to {MAX_WORKERS}")


_CHECKS = {"window": _window, "capital": _capital, "fill": _fill, "tax": _tax, "drawdownRestart": _drawdown_restart, "stress": _stress,
           "surv": _surv, "costs": _costs, "prep": _prep, "universe": _universe, "compute": _compute,
           "strategy": _strategy, "ledger": _ledger, "evaluation": _evaluation, "account": _account}


def validate(cfg: dict, sections=SECTIONS, buckets: list[str] | None = None) -> None:
    """Raises ValueError naming the first violation in the given sections (default: all, in SECTIONS order).

    buckets: the run's size groups (universe.groups), when known: the per-bucket execution settings may name only these, and sqrt
    slippage needs k for every one of them. Without buckets only the values are checked."""
    unknown = set(sections) - set(SECTIONS)
    if unknown:
        raise ValueError(f"unknown config sections {sorted(unknown)}")
    for s in SECTIONS:
        if s not in sections:
            continue
        if s not in ("account", "costs"):  # account is a path; costs may be left out (no change to the cost model)
            _block(cfg, s)
        try:
            if s == "execution":
                _execution(cfg, buckets)
            else:
                _CHECKS[s](cfg)
        except (KeyError, TypeError, AttributeError) as e:  # a key left out or a value of the wrong shape: named, never a crash
            raise ValueError(f"{s}: a key is missing or has the wrong shape ({type(e).__name__}: {e}); see backtest/config/backtest.json") from None


def load(path: str = CONFIG_PATH, sections=SECTIONS) -> dict:
    """backtest.json with today's tax rates appended to tax.schedule (current_tax_row), validated in `sections` (default all; () to
    validate later, once overlays are merged)."""
    cfg = contain_paths(read_json(safe_path(path)))
    cfg["tax"]["schedule"] = [*cfg["tax"]["schedule"], current_tax_row()]
    validate(cfg, sections)
    return cfg


def current_tax_row(live_path: str | Path | None = None) -> dict:
    """The tax schedule's last row: live.json's tax.rates (the rates in force since its `from` date, which the live tax report
    uses), as a schedule row. live_path: live.json's path, default the working directory's app/config/live.json."""
    rates = read_json(Path(live_path) if live_path is not None else safe_path(LIVE_CONFIG))["tax"]["rates"]
    return {k: rates[k] for k in ("from", "stcgPct", "ltcgPct", "ltcgExemptionInr", "cessPct")}


def contain_paths(cfg: dict) -> dict:
    """cfg with each paths.* entry resolved and required to stay inside the working directory (the app's loaders do the same)."""
    if "paths" in cfg:
        cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    return cfg


def bucket_names(cfg: dict) -> list[str]:
    """The universe's size groups (universe.groups), in order: the groups the strategy's universe reads and the execution models'
    per-group settings name."""
    return list(cfg["universe"]["groups"])


def live_settings() -> dict:
    """What a run reads of the Engine's settings files, their one place: engine.json's shadow.carryOverDays (the days an unfilled
    signal is retried) and live.json's evaluator block (the risk-free rate, the days per year). Read as stored, not validated."""
    engine, live = read_json(safe_path(ENGINE_CONFIG)), read_json(safe_path(LIVE_CONFIG))
    return {"shadow": {"carryOverDays": engine.get("shadow", {}).get("carryOverDays", CARRY_OVER_DAYS)}, "evaluator": live["evaluator"]}


def carry_over_days(cfg: dict) -> int:
    """Calendar days an unfilled signal is retried: fill.carryOverDays, or the live shadow.carryOverDays when that is null."""
    own = cfg["fill"]["carryOverDays"]
    return live_settings()["shadow"]["carryOverDays"] if own is None else own


def restart_after(cfg: dict) -> int | None:
    """Sessions a drawdown cap locked at 0% waits before the simulated owner restarts it (loop.run's restart_after: the account's
    drawdown.restartFrom set to that session), None when the rule is off (the live behaviour: only a manual restartFrom lifts it)."""
    ar = cfg.get("drawdownRestart", {})
    return ar["afterSessions"] if ar.get("enabled") else None


def deep_merge(base: dict, over: dict) -> dict:
    """A copy of base with over merged in: nested objects merge, anything else in over replaces base's value."""
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def base_costs() -> dict:
    """The cost model as stored: app/config/costs.json's costs block (Angel One's delivery charges and slippage by group)."""
    return read_json(safe_path(COSTS_PATH))["costs"]


@dataclass(frozen=True)
class RunSetup:
    """What a run reads beyond backtest.json: the strategy (loaded from STRATEGY_HOME, every SDK check passed) built with its
    settings file and strategy.params, its folder's fingerprint, the cost model with costs applied, and the size groups."""

    loaded: sdk.Loaded
    settings_file: str
    params: dict
    costs: dict
    groups: list

    @property
    def strategy(self):  # noqa: ANN201 - strategy_sdk.Strategy
        return self.loaded.strategy

    @property
    def version(self) -> str:
        return self.loaded.version


def settings_path(name: str, settings: str, home: Path) -> Path:
    """A settings file: a path when it ends in .json, else STRATEGY_HOME/<name>/settings/<settings>.json."""
    return Path(settings) if settings.endswith(".json") else home / name / "settings" / f"{settings}.json"


def setup(cfg: dict, env: dict | None = None) -> RunSetup:
    """The run's strategy and costs. Raises strategy_sdk's StrategyInvalid / SettingsInvalid / HomeRefused naming the problem."""
    s = cfg["strategy"]
    home = sdk.home(env)
    path = settings_path(s["name"], s["settings"], home)
    first = sdk.load(s["name"], home)
    params = {**sdk.read_settings(path, first.cls), **s.get("params", {})}
    loaded = replace(first, strategy=first.cls(params))  # the same import and fingerprint, built with the run's settings
    return RunSetup(loaded, str(path), dict(loaded.strategy.p.as_dict()), run_costs(cfg), bucket_names(cfg))


def run_costs(cfg: dict) -> dict:
    """The run's cost model: app/config/costs.json with the config's costs changes, checked (portfolio.core.charges.check_costs)."""
    costs = deep_merge(base_costs(), cfg.get("costs", {}))
    check_costs(costs, "costs (app/config/costs.json with the run's changes)")
    return costs


def load_account(cfg: dict) -> tuple[Account, str]:
    """(the parsed account.json at cfg["account"], the SHA-256 of its bytes with CRLF read as LF and no BOM). The file must resolve
    inside the working directory or the repository; a Notepad BOM is read; a bad file is refused naming it and every faulty key
    (risk.core.account), never read as defaults."""
    path = cfg["account"]
    full = os.path.realpath(path)
    here = os.path.realpath(os.getcwd())
    if not (full.startswith(here + os.sep) or full.startswith(REPO_ROOT + os.sep)):
        raise ValueError(f"account: {path}: outside the working directory and the repository")
    try:
        with open(full, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        raise FileNotFoundError(f"account: {path}: no such file") from None
    except OSError as error:
        raise OSError(f"account: {path}: can't be read ({error.strerror or error})") from None
    try:
        # a CRLF checkout (Git for Windows' autocrlf) or an editor's BOM hashes as the plain LF file, so HPO try keys and config
        # hashes match across machines
        return parse_account(raw.decode("utf-8-sig")), hashlib.sha256(raw.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")).hexdigest()
    except UnicodeDecodeError as error:
        raise ValueError(f"account: {path}: not UTF-8 text ({error.reason})") from None
    except AccountError as error:
        raise ValueError(f"account: {path}: {error}") from None


def config_hash(cfg: dict, run: RunSetup, account_sha256: str) -> str:
    """The first 16 hex digits of a SHA-256 over the whole backtest config, the strategy's settings as the run used them, its code's
    fingerprint, the cost model, what it read of live.json (live_settings) and the account file's SHA-256 (so an edit of the account
    file or of the strategy's code is another run, though the paths stay the same).

    Everything in the backtest config is hashed, including keys that do not change a result: its `paths` block,
    `evaluation.holdoutFile` and any overlay's `_note` text, so two runs that differ only there get different hashes."""
    blob = json.dumps({"backtest": cfg, "strategy": {"params": run.params, "fingerprint": run.loaded.fingerprint, "version": run.version},
                       "costs": run.costs, "live": live_settings(), "account": account_sha256},
                      sort_keys=True,
                      default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def unknown_key(schema: dict, over: dict, path: tuple = ()) -> str | None:
    """The first key path in `over` (dotted, from `path`) that `schema` does not have, None when every key is known. Below a key
    whose schema value is not an object (null, a number, a list) nothing is checked: the section's validator checks the value."""
    for k, v in over.items():
        p = (*path, k)
        if p in OPTIONAL or k == "_note":
            continue
        if k not in schema:
            return ".".join(p)
        if p not in OPEN and isinstance(v, dict) and isinstance(schema[k], dict) and (bad := unknown_key(schema[k], v, p)):
            return bad
    return None


def _schema(cfg: dict) -> dict:
    """The keys an overlay or --set may set over cfg: cfg's own, and under costs the cost model as stored."""
    return {**cfg, "costs": base_costs()}


def apply_set(cfg: dict, items: list[str]) -> dict:
    """--set params.<setting>=value (one of the strategy's settings, over its settings file) or costs.<path>=value (the cost model).

    The value is read as JSON (numbers, true/false, null, lists, objects), otherwise kept as text. A cost path the model does not
    have is refused here; a setting the strategy does not declare is refused when the run loads it. Returns a new backtest config.
    """
    out = copy.deepcopy(cfg)
    for item in items:
        key, _, raw = item.partition("=")
        target, _, path = key.partition(".")
        if not raw or target not in ("params", "costs") or not path or (target == "params" and "." in path):
            raise ValueError(f"--set expects params.<setting>=value or costs.<path>=value, got {item!r}")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        if target == "params":
            out["strategy"].setdefault("params", {})[path] = value
            continue
        *parents, leaf = path.split(".")
        edit = {leaf: value}
        for k in reversed(parents):
            edit = {k: edit}
        if bad := unknown_key(_schema(cfg), {"costs": edit}):
            raise ValueError(f"--set: {bad}: unknown key")
        node = out.setdefault("costs", {})
        for k in parents:
            node = node.setdefault(k, {})
        node[leaf] = value
    return out


def apply_overlay(cfg: dict, path: str | list[str] | None) -> dict:
    """--overlay FILE: deep-merge a partial backtest.json (often just {"strategy": {"params": {...}}}) over cfg. Returns a new config.

    A list of files is merged in order, so a later file wins a key both set. A key that cfg (under costs: the cost model) does not
    have is refused naming the file, and so is a file outside the working directory and the repository."""
    for p in [path] if isinstance(path, str) else path or []:
        over = read_json_inside(p, os.getcwd(), REPO_ROOT)
        if bad := unknown_key(_schema(cfg), over):
            raise ValueError(f"{p}: {bad}: unknown key")
        cfg = deep_merge(cfg, over)
    return cfg
