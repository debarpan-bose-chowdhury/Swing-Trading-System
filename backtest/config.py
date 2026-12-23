"""Backtest config: load backtest.json and check it. The strategy's default values file, app/config/analyst.json and live.json are
read as the base and never written.

validate() works per section: `python -m backtest.run --check` validates every section, a run only the sections it uses
(RUN_SECTIONS). An overlay or --set key that backtest.json (or, under overrides, the strategy's configs) does not have is refused as
`<file>: <key>: unknown key` (unknown_key).

Also here: apply_overlay (--overlay files, deep-merged in order), apply_set (--set edits of the strategy's configs), deep_merge,
app_configs (the strategy's risk and analyst configs: its default values file with the overrides applied, app.strategy.configs),
live_settings (what a run reads of app/config/live.json: the carry-over days and the evaluator), current_tax_row (live.json's
tax.rates, which load() appends to tax.schedule as its last row: today's rates have one place, the live tax report's), load_account (the account.json
every order of the run is reviewed against, `account`: a path inside the working directory or the repository; its values paths
are not read by a backtest), config_hash (the hash in a run's manifest and file name, the account file's SHA-256 included),
strategy_label, and the small readers carry_over_days, restart_after and bucket_names.
"""

import copy
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from app.analyst import common as analyst_common
from app.fileio import read_json, read_json_inside
from app.live import common as live_common
from app.live import shadow
from app.shared.files import safe_path
from app.strategy import configs as strategy_configs
from app.strategy import registry
from risk.core.account import Account, AccountError, parse_account

LABEL_RE = re.compile(r"[A-Za-z0-9._-]+")  # strategy.label: also a part of the run file name

CONFIG_PATH = "backtest/config/backtest.json"
REPO_ROOT = os.path.realpath(Path(__file__).resolve().parents[1])

# Keys an overlay or --set may add that backtest.json (under overrides: the strategy's configs) does not set: the strategy's label and
# the selector keys app/analyst/common.py reads with a default. A "_note" is accepted at any depth (nothing reads it).
OPTIONAL = {("strategy", "label"), *(("overrides", "analyst", "selector", k) for k in ("volAdjustDays", "keepRank", "rankers"))}
OPEN = {("stress",)}  # blocks of named entries: an overlay may add a name
# Every section validate() knows. A run validates RUN_SECTIONS (what it uses); --check validates all of them.
SECTIONS = ("window", "capital", "fill", "tax", "drawdownRestart", "stress", "surv", "overrides", "prep", "universe", "compute",
            "strategy", "engine", "ledger", "execution", "evaluation", "account")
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
    if not (isinstance(s.get("name"), str) and s["name"] and isinstance(s.get("singlePath"), bool)):
        raise ValueError("strategy: name a non-empty text (a name in app.strategy.registry) and singlePath true/false")
    if "label" in s and not (isinstance(s["label"], str) and LABEL_RE.fullmatch(s["label"])):
        raise ValueError(f"strategy.label: a non-empty text of letters, digits, '.', '_' and '-' (it names the holdout entry and the run "
                         f"file), got {s['label']!r}")


def strategy_label(cfg: dict) -> str:
    """The strategy's label: strategy.label, else strategy.name. It is the holdout key, the manifest's strategy, the report's line
    under the verdict (the <title> and <h1> stay the verdict) and part of the run file name; strategy.name stays the class the
    registry builds. --strategy NAME that changes the class drops an overlay's label (run.load_config)."""
    s = cfg["strategy"]
    return s.get("label") or s["name"]


def _engine(cfg: dict) -> None:
    if not isinstance(_block(cfg, "engine").get("compat"), bool):
        raise ValueError("engine: compat true/false")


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
        raise ValueError("fill: carryOverDays null (use live.json shadow.carryOverDays) or an integer of 0 or more")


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


def _overrides(cfg: dict) -> None:
    if not all(isinstance(cfg["overrides"].get(k), dict) for k in ("risk", "analyst")):
        raise ValueError("overrides: risk and analyst must be objects (in-memory edits of the strategy's configs)")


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
    ):
        raise ValueError("universe: mode today/pit, rankWindow >= 20, 1 <= rankMinObs <= rankWindow, scopeTop >= 1, excludePattern a regex")


MAX_WORKERS = 8  # the largest compute.workers and --workers


def _compute(cfg: dict) -> None:
    c = cfg["compute"]
    if not (isinstance(c["workers"], int) and 1 <= c["workers"] <= MAX_WORKERS):
        raise ValueError(f"compute: workers an integer from 1 to {MAX_WORKERS}")


_CHECKS = {"window": _window, "capital": _capital, "fill": _fill, "tax": _tax, "drawdownRestart": _drawdown_restart, "stress": _stress,
           "surv": _surv, "overrides": _overrides, "prep": _prep, "universe": _universe, "compute": _compute,
           "strategy": _strategy, "engine": _engine, "ledger": _ledger, "evaluation": _evaluation, "account": _account}


def validate(cfg: dict, sections=SECTIONS, buckets: list[str] | None = None) -> None:
    """Raises ValueError naming the first violation in the given sections (default: all, in SECTIONS order).

    buckets: the run's buckets (the risk config's), when known: the per-bucket execution settings may name only these, and sqrt
    slippage needs k for every one of them. Without buckets only the values are checked."""
    unknown = set(sections) - set(SECTIONS)
    if unknown:
        raise ValueError(f"unknown config sections {sorted(unknown)}")
    for s in SECTIONS:
        if s not in sections:
            continue
        if s == "execution":
            _execution(cfg, buckets)
        else:
            _CHECKS[s](cfg)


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
    rates = read_json(Path(live_path) if live_path is not None else safe_path(live_common.CONFIG_PATH))["tax"]["rates"]
    return {k: rates[k] for k in ("from", "stcgPct", "ltcgPct", "ltcgExemptionInr", "cessPct")}


def contain_paths(cfg: dict) -> dict:
    """cfg with each paths.* entry resolved and required to stay inside the working directory (the app's loaders do the same)."""
    if "paths" in cfg:
        cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    return cfg


def bucket_names(cfg: dict) -> list[str]:
    """The universe's buckets: the keys of the analyst composition (the strategy's default values with overrides.analyst applied).

    Reads the values file alone: its validation (and the files it reads) is app_configs' job."""
    values = strategy_configs.default_values(registry.strategy_class(cfg["strategy"]["name"]))
    return list({**values["analyst"]["composition"], **cfg.get("overrides", {}).get("analyst", {}).get("composition", {})})


def live_settings() -> dict:
    """What a run reads of app/config/live.json, the live stage's file and their one place: shadow.carryOverDays (the days an
    unfilled signal is retried) and the evaluator block (the risk-free rate, the days per year). Read as stored, not validated."""
    live = read_json(safe_path(live_common.CONFIG_PATH))
    return {"shadow": {"carryOverDays": shadow.carry_over_days(live)}, "evaluator": live["evaluator"]}


def carry_over_days(cfg: dict) -> int:
    """Calendar days an unfilled signal is retried: fill.carryOverDays, or the live shadow.carryOverDays when that is null."""
    own = cfg["fill"]["carryOverDays"]
    return live_settings()["shadow"]["carryOverDays"] if own is None else own


def restart_after(cfg: dict) -> int | None:
    """Sessions a drawdown cap locked at 0% waits before the simulated owner restarts it (loop.run's restart_after: the account's
    drawdown.restartFrom set to that session), None when the rule is off (the live behaviour: only a manual restartFrom lifts it)."""
    ar = cfg.get("drawdownRestart", {})
    return ar["afterSessions"] if ar.get("enabled") else None


deep_merge = strategy_configs.deep_merge


def app_configs(cfg: dict) -> tuple[dict, dict]:
    """(risk config, analyst config) of the run's strategy: its class's default values file (app.strategy.configs.default_values,
    shape-checked against its STRATEGY_KEYS) built with analyst.json and the cap buckets, with the backtest overrides applied and
    validated (app.strategy.configs.build). The risk config's costs are the Analyst's cost model, copied from the analyst config
    with overrides.analyst applied; overrides.risk.costs is refused."""
    values = strategy_configs.default_values(registry.strategy_class(cfg["strategy"]["name"]))
    return strategy_configs.build(values, cfg["overrides"])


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


def config_hash(cfg: dict, risk: dict, analyst: dict, account_sha256: str) -> str:
    """The first 16 hex digits of a SHA-256 over the whole backtest config, the risk and analyst configs as the run used them, what
    it read of live.json (live_settings) and the account file's SHA-256 (so an edit of the account file is another run, though
    its path stays the same).

    Only the risk and analyst configs' own `paths` blocks are left out. Everything in the backtest config is hashed, including
    keys that do not change a result: its `paths` block, `evaluation.holdoutFile` and any overlay's `_note` text, so two runs
    that differ only there get different hashes."""
    blob = json.dumps({"backtest": cfg, "risk": {k: v for k, v in risk.items() if k != "paths"},
                       "analyst": {k: v for k, v in analyst.items() if k != "paths"}, "live": live_settings(), "account": account_sha256},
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
    """The keys an overlay or --set may set over cfg: cfg's own, and under overrides the strategy's configs as stored (risk: its
    default values' risk part; analyst: analyst.json with its default values' analyst part)."""
    values = strategy_configs.default_values(registry.strategy_class(cfg["strategy"]["name"]))
    analyst = strategy_configs.deep_merge(read_json(safe_path(analyst_common.CONFIG_PATH)), values.get("analyst", {}))
    return {**cfg, "overrides": {"risk": values.get("risk", {}), "analyst": analyst}}


def apply_set(cfg: dict, items: list[str]) -> dict:
    """--set risk.<path>=value / analyst.<path>=value: an in-memory edit of the strategy's configs, added to cfg["overrides"].

    The value is read as JSON (numbers, true/false, null, lists, objects), otherwise kept as text. A path the configs do not have
    is refused. Returns a new backtest config.
    """
    out = copy.deepcopy(cfg)
    for item in items:
        key, _, raw = item.partition("=")
        target, _, path = key.partition(".")
        if not raw or target not in ("risk", "analyst") or not path:
            raise ValueError(f"--set expects risk.<path>=value or analyst.<path>=value, got {item!r}")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        *parents, leaf = path.split(".")
        edit = {leaf: value}
        for k in reversed(parents):
            edit = {k: edit}
        if bad := unknown_key(_schema(cfg), {"overrides": {target: edit}}):
            raise ValueError(f"--set: {bad.removeprefix('overrides.')}: unknown key")
        node = out["overrides"][target]
        for k in parents:
            node = node.setdefault(k, {})
        node[leaf] = value
    return out


def apply_overlay(cfg: dict, path: str | list[str] | None) -> dict:
    """--overlay FILE: deep-merge a partial backtest.json (usually just {"overrides": {...}}) over cfg. Returns a new config.

    A list of files is merged in order, so a later file wins a key both set. A key that cfg (under overrides: the strategy's configs)
    does not have is refused naming the file, and so is a file outside the working directory and the repository."""
    for p in [path] if isinstance(path, str) else path or []:
        over = read_json_inside(p, os.getcwd(), REPO_ROOT)
        if bad := unknown_key(_schema(cfg), over):
            raise ValueError(f"{p}: {bad}: unknown key")
        cfg = deep_merge(cfg, over)
    return cfg
