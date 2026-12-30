"""The Evaluator's configuration: the packaged config.json, overlaid block by block by the file EVALUATOR_CONFIG names (an unknown
key is refused by its path, so a typo is never ignored), then checked. Nothing here writes a file."""

import json
import math
import os
from collections.abc import Mapping
from datetime import date
from pathlib import Path

PACKAGED = Path(__file__).with_name("config.json")
FREE_KEYS = {"_comment"}
EVALUATOR_KEYS = ("benchmark", "riskFreeRatePct", "tradingDaysPerYear", "minObs", "bearRegime")
RATE_KEYS = ("stcgPct", "ltcgPct", "ltcgExemptionInr", "cessPct")
PASS_KEYS = ("windowYears", "stepYears", "windowPassShare")
OVERFITTING_KEYS = ("pboMax", "deflatedSharpeMin", "retentionMin", "plateauMin")


def _read(path: Path) -> dict:
    def no_twins(pairs):
        keys = [k for k, _ in pairs]
        if dup := sorted({k for k in keys if keys.count(k) > 1}):
            raise ValueError(f"{path}: key(s) named twice: {', '.join(dup)}")
        return dict(pairs)

    try:
        doc = json.loads(path.read_bytes(), object_pairs_hook=no_twins)  # bytes: json reads a byte order mark (Notepad's) too
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: not valid JSON ({e})") from None
    except RecursionError:
        raise ValueError(f"{path}: not valid JSON (nested too deeply)") from None
    except UnicodeDecodeError as e:
        raise ValueError(f"{path}: not UTF-8 text ({e.reason})") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: a JSON object expected")
    return doc


def _overlay(base: dict, extra: dict, where: str) -> dict:
    out = dict(base)
    for key, value in extra.items():
        if key in FREE_KEYS:
            continue
        if key not in base:
            raise ValueError(f"{where}: unknown config key {key!r} (known: {', '.join(sorted(k for k in base if k not in FREE_KEYS))})")
        out[key] = value
    return out


def _num(v: object, low: float = 0.0) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= low


def _is_date(v: object) -> bool:
    try:
        return date.fromisoformat(str(v)).isoformat() == v  # YYYY-MM-DD alone: fromisoformat also reads week dates
    except ValueError:
        return False


def check(cfg: Mapping, where: str = "evaluator/config.json") -> None:
    """ValueError naming the block and key of the first value that is missing or of the wrong kind."""
    for block, keys in (("evaluator", EVALUATOR_KEYS), ("pass", PASS_KEYS), ("overfitting", OVERFITTING_KEYS)):
        got = cfg.get(block)
        if not isinstance(got, dict) or any(k not in got for k in keys):
            raise ValueError(f"{where}: {block} needs {', '.join(keys)}")
        if extra := sorted(set(got) - set(keys) - FREE_KEYS):
            raise ValueError(f"{where}: {block}: unknown key(s) {', '.join(extra)}")
    ev = cfg["evaluator"]
    if not all(isinstance(ev[k], str) and ev[k].strip() for k in ("benchmark", "bearRegime")):
        raise ValueError(f"{where}: evaluator.benchmark and evaluator.bearRegime must be names")
    if not (_num(ev["riskFreeRatePct"]) and ev["riskFreeRatePct"] < 1):
        raise ValueError(f"{where}: evaluator.riskFreeRatePct must be an annual fraction from 0 to below 1 (0.055 for 5.5%)")
    for key in ("tradingDaysPerYear", "minObs"):
        if not (isinstance(ev[key], int) and not isinstance(ev[key], bool) and ev[key] >= 1):
            raise ValueError(f"{where}: evaluator.{key} must be a whole number of 1 or more")
    if ev["tradingDaysPerYear"] > 366:
        raise ValueError(f"{where}: evaluator.tradingDaysPerYear must be at most 366 (NSE has about 250)")
    tax = cfg.get("tax")
    if not isinstance(tax, dict) or not isinstance(tax.get("confirmed"), bool) or not isinstance(tax.get("schedule"), list) or not tax["schedule"]:
        raise ValueError(f"{where}: tax needs schedule (rows) and confirmed (true or false)")
    if extra := sorted(set(tax) - {"schedule", "confirmed"} - FREE_KEYS):
        raise ValueError(f"{where}: tax: unknown key(s) {', '.join(extra)}")
    froms = [r.get("from") if isinstance(r, dict) else None for r in tax["schedule"]]
    if not all(_is_date(d) for d in froms) or froms != sorted(set(froms)):
        raise ValueError(f"{where}: tax.schedule: rows with ascending, unique ISO 'from' dates")
    for r in tax["schedule"]:
        if set(r) - {"from", *RATE_KEYS, *FREE_KEYS} or not all(_num(r.get(k)) for k in RATE_KEYS):
            raise ValueError(f"{where}: tax.schedule row from {r['from']}: {', '.join(RATE_KEYS)} as numbers of 0 or more, nothing else")
        if not all(r[k] < 1 for k in ("stcgPct", "ltcgPct", "cessPct")):
            raise ValueError(f"{where}: tax.schedule row from {r['from']}: rates and cess are fractions below 1 (0.2 for 20%)")
    ps = cfg["pass"]
    if not all(isinstance(ps[k], int) and not isinstance(ps[k], bool) and ps[k] >= 1 for k in ("windowYears", "stepYears")):
        raise ValueError(f"{where}: pass.windowYears and pass.stepYears must be whole numbers of 1 or more")
    if not (_num(ps["windowPassShare"]) and 0 < ps["windowPassShare"] <= 1):
        raise ValueError(f"{where}: pass.windowPassShare must be a share above 0 and at most 1")
    of = cfg["overfitting"]
    if not all(_num(of[k]) and of[k] <= 1 for k in OVERFITTING_KEYS):
        raise ValueError(f"{where}: overfitting limits must be numbers from 0 to 1")


def load(env: Mapping[str, str] | None = None) -> dict:
    """The checked settings: the packaged file, with EVALUATOR_CONFIG's blocks in place of its own."""
    env = os.environ if env is None else env
    cfg = _read(PACKAGED)
    where = str(PACKAGED)
    if extra := env.get("EVALUATOR_CONFIG"):
        path = Path(extra)
        cfg, where = _overlay(cfg, _read(path), str(path)), f"{PACKAGED} with {path}"
    check(cfg, where)
    return cfg
