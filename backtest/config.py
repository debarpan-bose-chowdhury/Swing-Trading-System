"""Backtest config: load backtest.json and check it. Live app/config/*.json is read as the base and never written.

validate() works per section: `python -m backtest.run --check` validates every section, a run only the sections it uses
(RUN_SECTIONS). An overlay or --set key that backtest.json (or, under overrides, the live config) does not have is refused as
`<file>: <key>: unknown key` (unknown_key).

Also here: apply_overlay (--overlay files, deep-merged in order), apply_set (--set edits of the live configs), deep_merge,
app_configs (the live risk and analyst configs with the overrides applied), config_hash (the hash in a run's manifest and file
name), strategy_label, and the small readers carry_over_days, restart_after and bucket_names.
"""

import copy
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from app.analyst import common as analyst_common
from app.fileio import read_json
from app.market.common import safe_path
from app.risk import common as risk_common
from app.risk import shadow

LABEL_RE = re.compile(r"[A-Za-z0-9._-]+")  # strategy.label: also a part of the run file name

CONFIG_PATH = "backtest/config/backtest.json"
REPO_ROOT = os.path.realpath(Path(__file__).resolve().parents[1])

# Keys an overlay or --set may add that backtest.json (under overrides: the live file) does not set: the strategy's label and
# the selector keys app/analyst/common.py reads with a default. A "_note" is accepted at any depth (nothing reads it).
OPTIONAL = {("strategy", "label"), *(("overrides", "analyst", "selector", k) for k in ("volAdjustDays", "keepRank", "rankers"))}
OPEN = {("stress",)}  # blocks of named entries: an overlay may add a name
# Every section validate() knows. A run validates RUN_SECTIONS (what it uses); --check validates all of them.
SECTIONS = ("window", "capital", "fill", "tax", "ladder", "stress", "surv", "overrides", "prep", "bhav", "universe", "compute",
            "strategy", "engine", "ledger", "execution", "evaluation")
RUN_SECTIONS = tuple(s for s in SECTIONS if s not in ("prep", "bhav"))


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
        raise ValueError("fill: carryOverDays null (use risk.json shadow.carryOverDays) or an integer of 0 or more")


def _tax(cfg: dict) -> None:
    sched = cfg["tax"]["schedule"]
    froms = [r["from"] for r in sched]
    if not sched or froms != sorted(set(froms)) or not all(_is_date(d) for d in froms):
        raise ValueError("tax.schedule: rows with ascending, unique ISO 'from' dates")
    if not all(_num(r[k]) for r in sched for k in ("stcgPct", "ltcgPct", "ltcgExemptionInr", "cessPct")):
        raise ValueError("tax.schedule: rates, exemption and cess must be numbers of 0 or more")


def _ladder(cfg: dict) -> None:
    ar = cfg.get("ladder", {}).get("autoRestart", {"enabled": False, "afterSessions": 1})
    if not (isinstance(ar["enabled"], bool) and isinstance(ar["afterSessions"], int) and ar["afterSessions"] >= 1):
        raise ValueError("ladder.autoRestart: enabled true/false and afterSessions an integer of 1 or more")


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
        raise ValueError("overrides: risk and analyst must be objects (in-memory edits applied over app/config/*.json)")


def _prep(cfg: dict) -> None:
    pr = cfg["prep"]
    if not (_is_date(pr["dividendsFrom"]) and _num(pr["bigMovePct"], 0, 1) and _num(pr["dividendStepMin"], 0, 1) and _num(pr["dividendTolerance"], 0, 1)):
        raise ValueError("prep: dividendsFrom an ISO date; bigMovePct, dividendStepMin, dividendTolerance in [0, 1]")


def _bhav(cfg: dict) -> None:
    bh = cfg["bhav"]
    cols = {"symbol", "series", "open", "high", "low", "close", "prevClose", "volume", "value", "isin"}
    if not (_is_date(bh["from"]) and bh["seriesKeep"] and all(isinstance(x, str) for x in bh["seriesKeep"])
            and _is_date(bh["formats"]["legacy"]["until"]) and _is_date(bh["formats"]["udiff"]["from"])
            and bh["formats"]["legacy"]["until"] < bh["formats"]["udiff"]["from"]
            and all(set(f["columns"]) == cols and "{" in f["url"] for f in bh["formats"].values())
            and all(_num(bh["crosscheck"][k], 0, 1) for k in ("closeTolerance", "volumeTolerance"))
            and _num(bh["client"]["gapSeconds"]) and isinstance(bh["client"]["abortAfterFailures"], int) and bh["client"]["abortAfterFailures"] >= 1
            and set(bh["probeDays"]) == set(bh["formats"]) and all(days and all(_is_date(d) for d in days) for days in bh["probeDays"].values())):
        raise ValueError(
            "bhav: from/probe dates ISO, seriesKeep non-empty, legacy.until before udiff.from, both formats map every column, tolerances in [0, 1]"
        )


def _universe(cfg: dict) -> None:
    un = cfg["universe"]
    ly, ad = un["symbolChange"]["layout"], un["adjust"]
    if not (
        un["mode"] in ("today", "pit")
        and isinstance(un["rankWindow"], int)
        and un["rankWindow"] >= 20
        and isinstance(un["rankMinObs"], int)
        and 1 <= un["rankMinObs"] <= un["rankWindow"]
        and isinstance(un["scopeTop"], int)
        and un["scopeTop"] >= 1
        and _num(ad["minMove"], 0.05, 0.9)
        and _num(ad["niceTolerance"], 0, 0.1)
        and _num(ad["volumeTolerance"], 0, 0.9)
        and _num(ad["tightTolerance"], 0, 0.1)
        and _num(ad["crashSpike"], 1, 100)
        and isinstance(ad["volumeWindow"], int)
        and ad["volumeWindow"] >= 5
        and isinstance(ad["minPost"], int)
        and 1 <= ad["minPost"] <= ad["volumeWindow"]
        and isinstance(un["excludePattern"], str)
        and isinstance(un["adjustValidated"], bool)
        and (ly is None or (set(ly["fromEnd"]) == {"old", "new", "date"} and isinstance(ly["dateFormat"], str)))
    ):
        raise ValueError(
            "universe: mode today/pit, rankWindow >= 20, 1 <= rankMinObs <= rankWindow, scopeTop >= 1, adjust settings in range, "
            "excludePattern a regex, symbolChange.layout null or {fromEnd: {old, new, date}, dateFormat}"
        )


MAX_WORKERS = 8  # the largest compute.workers and --workers


def _compute(cfg: dict) -> None:
    c = cfg["compute"]
    if not (isinstance(c["workers"], int) and 1 <= c["workers"] <= MAX_WORKERS):
        raise ValueError(f"compute: workers an integer from 1 to {MAX_WORKERS}")


_CHECKS = {"window": _window, "capital": _capital, "fill": _fill, "tax": _tax, "ladder": _ladder, "stress": _stress,
           "surv": _surv, "overrides": _overrides, "prep": _prep, "bhav": _bhav, "universe": _universe, "compute": _compute,
           "strategy": _strategy, "engine": _engine, "ledger": _ledger, "evaluation": _evaluation}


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
    """backtest.json, validated in `sections` (default all; () to validate later, once overlays are merged)."""
    cfg = contain_paths(read_json(safe_path(path)))
    validate(cfg, sections)
    return cfg


def contain_paths(cfg: dict) -> dict:
    """cfg with each paths.* entry resolved and required to stay inside the working directory (the app's loaders do the same)."""
    if "paths" in cfg:
        cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    return cfg


def bucket_names(cfg: dict) -> list[str]:
    """The universe's buckets: the keys of the analyst composition (app/config/analyst.json with overrides.analyst applied).

    Reads the file alone: its validation (and the files it reads) is app_configs' job."""
    live = read_json(safe_path(analyst_common.CONFIG_PATH))["composition"]
    return list({**live, **cfg.get("overrides", {}).get("analyst", {}).get("composition", {})})


def carry_over_days(cfg: dict, risk: dict) -> int:
    """Calendar days an unfilled signal is retried: fill.carryOverDays, or the live shadow.carryOverDays when that is null."""
    own = cfg["fill"]["carryOverDays"]
    return shadow.carry_over_days(risk) if own is None else own


def restart_after(cfg: dict) -> int | None:
    """Sessions a flat-locked ladder waits before the simulated owner restarts it, None when the rule is off (the live behaviour)."""
    ar = cfg.get("ladder", {}).get("autoRestart", {})
    return ar["afterSessions"] if ar.get("enabled") else None


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def app_configs(cfg: dict) -> tuple[dict, dict]:
    """(risk config, analyst config): the live files with the backtest overrides applied and validated.

    The risk config's costs are the Analyst's cost model (risk validate reads them from analyst.json on disk), so they are set
    from the analyst config with overrides.analyst applied; overrides.risk.costs would be overwritten and is refused."""
    if "costs" in cfg["overrides"]["risk"]:
        raise ValueError("overrides.risk.costs has no effect (the risk config reads the Analyst's costs): set overrides.analyst.costs")
    analyst = deep_merge(analyst_common.load_config(), cfg["overrides"]["analyst"])
    analyst_common.validate(analyst)
    risk = deep_merge(risk_common.load_config("run"), cfg["overrides"]["risk"])
    risk_common.validate(risk, "run")
    risk["costs"] = copy.deepcopy(analyst["costs"])
    return risk, analyst


def config_hash(cfg: dict, risk: dict, analyst: dict) -> str:
    """The first 16 hex digits of a SHA-256 over the whole backtest config and the risk and analyst configs as the run used them.

    Only the risk and analyst configs' own `paths` blocks are left out. Everything in the backtest config is hashed, including
    keys that do not change a result: its `paths` block, `evaluation.holdoutFile` and any overlay's `_note` text, so two runs
    that differ only there get different hashes."""
    blob = json.dumps({"backtest": cfg, "risk": {k: v for k, v in risk.items() if k != "paths"},
                       "analyst": {k: v for k, v in analyst.items() if k != "paths"}}, sort_keys=True, default=str)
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
    """The keys an overlay or --set may set over cfg: cfg's own, and under overrides the live risk and analyst files as stored."""
    live = {t: read_json(safe_path(p)) for t, p in (("risk", risk_common.CONFIG_PATH), ("analyst", analyst_common.CONFIG_PATH))}
    return {**cfg, "overrides": live}


def apply_set(cfg: dict, items: list[str]) -> dict:
    """--set risk.<path>=value / analyst.<path>=value: an in-memory edit of the live app configs, added to cfg["overrides"].

    The value is read as JSON (numbers, true/false, null, lists, objects), otherwise kept as text. A path the live config does not
    have is refused. Returns a new backtest config.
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


def contained(path: str | Path) -> str:
    """path resolved, refused unless it is inside the working directory or the repository (a file named on the command line)."""
    full = os.path.realpath(path)
    for base in (os.path.realpath(os.getcwd()), REPO_ROOT):
        try:
            if os.path.commonpath([full, base]) == base:
                return full
        except ValueError:  # another drive on Windows
            continue
    raise ValueError(f"{path}: outside the working directory and the repository")


def apply_overlay(cfg: dict, path: str | list[str] | None) -> dict:
    """--overlay FILE: deep-merge a partial backtest.json (usually just {"overrides": {...}}) over cfg. Returns a new config.

    A list of files is merged in order, so a later file wins a key both set. A key that cfg (under overrides: the live config)
    does not have is refused naming the file, and so is a file outside the working directory and the repository."""
    for p in [path] if isinstance(path, str) else path or []:
        over = read_json(contained(p))
        if bad := unknown_key(_schema(cfg), over):
            raise ValueError(f"{p}: {bad}: unknown key")
        cfg = deep_merge(cfg, over)
    return cfg
