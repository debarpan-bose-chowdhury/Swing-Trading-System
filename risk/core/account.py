"""account.json schema version 1: the owner's hand-edited limits, parsed into a frozen Account. Every unknown key, wrong type and
out-of-range value is refused by its key path, and all problems come back in one AccountError, so a half-saved file or a typo is
never read as a default. Paths in it are relative to RISK_HOME."""

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Any, Literal

SCHEMA_VERSION = 1
TRADING_STATES = ("active", "sellsOnly", "halted")
BUCKETS = ("LargeCap", "MidCap", "SmallCap")
MOST_PARTICIPATION = 0.25  # of a day's traded value: 1 typed for 1% would lift the limit
MOST_LIST_AGE_DAYS = 30
EXIT_LISTS = ("GSM", "T2T")
PRICE_BANDS_PCT = (2, 5, 10, 20)
MAX_LEVELS = 6
TOP_KEYS = ("version", "live", "paper", "tradingState", "capitalCapInr", "drawdown", "volatilityCap", "maxInvestedPct", "heatCapPct",
            "cashBufferPct", "minOrder", "maxOrderInr", "maxOrdersPerDay", "nameCapPct", "liquidity", "surveillance", "doNotTrade")
REF_KEYS = ("strategy", "pin", "values")
CUSHION_KEYS = ("kind", "maxDrawdownPct", "multiplier")
STEPS_KEYS = ("kind", "levels", "reRiskAfterWeeks", "rungsPerWeek")
MIN_ORDER_RUPEES = ("newInr", "adjustInr")
MIN_ORDER_SHARES = ("newPctOfNav", "adjustPctOfNav")

PIN = re.compile(r"(\d+)\.(\d+)\.(\d+|x)")
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
NAME = re.compile(r"[A-Za-z_]\w*", re.ASCII)
SETTINGS_NAME = re.compile(r"[A-Za-z0-9_-]+", re.ASCII)  # a settings file's name, the second half of an entry's label
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&-]*")

FRACTION = "must be a fraction in (0, 1], e.g. 0.10 for 10%"
OPEN_FRACTION = "must be a fraction in (0, 1), e.g. 0.30 for 30%"


class AccountError(ValueError):
    """account.json was refused; problems holds one "<key.path>: <reason>" line per fault."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = tuple(problems)
        count = f"{len(problems)} problem{'' if len(problems) == 1 else 's'}"
        super().__init__("\n".join([f"account.json refused ({count}):", *(f"  {p}" for p in problems)]))


@dataclass(frozen=True)
class StrategyRef:
    """One strategy the account runs: its name, the version pin it must match, its values file and, for paper, its start capital."""

    strategy: str
    pin: str
    values: str
    since: str | None
    start_capital_inr: float | None

    @property
    def label(self) -> str:
        """The entry's name: the strategy and its settings file's name (momentum_rotation.regime_weekly), as a backtest labels a
        run of the same strategy and settings. One strategy can run live with one settings file and on paper with another."""
        stem = re.split(r"[\\/]", self.values)[-1].removesuffix(".json")
        return f"{self.strategy}.{stem}"


@dataclass(frozen=True)
class Drawdown:
    """The drawdown rule: cushion (max drawdown and multiplier) or steps (levels of (drawdownPct, maxInvestedPct) and re-risk pace)."""

    kind: Literal["cushion", "steps"]
    max_drawdown_pct: float | None
    multiplier: float | None
    levels: tuple[tuple[float, float], ...]
    re_risk_after_weeks: int | None
    rungs_per_week: int | None
    restart_from: str | None


@dataclass(frozen=True)
class Account:
    """A parsed account.json: one field per schema key; nested objects are flattened with their key as a prefix."""

    version: int
    live: StrategyRef
    paper: tuple[StrategyRef, ...]
    trading_state: Literal["active", "sellsOnly", "halted"]
    capital_cap_inr: float | None
    drawdown: Drawdown
    vol_target_pct: float | None
    vol_window_days: int
    max_invested_pct: float
    heat_cap_pct: float
    cash_buffer_pct: float
    min_order: Mapping[str, float]
    max_order_inr: float | None
    max_orders_per_day: int | None
    name_cap_pct: Mapping[str, float]
    liquidity_adv_days: int
    liquidity_max_participation_pct: Mapping[str, float]
    surveillance_block_entry_band_pct: float
    surveillance_exit_on: tuple[str, ...]
    surveillance_max_list_age_days: int
    do_not_trade: tuple[str, ...]

    @property
    def strategies(self) -> tuple[str, ...]:
        """Every strategy the account runs, live first, then paper, each once."""
        return tuple(dict.fromkeys(ref.strategy for ref in (self.live, *self.paper)))

    @property
    def values_files(self) -> tuple[str, ...]:
        """Every values file the account names (live, then paper), each once, as paths relative to RISK_HOME."""
        return tuple(dict.fromkeys(ref.values for ref in (self.live, *self.paper)))


def pin_matches(pin: str, version: str) -> bool:
    """True when a strategy's x.y.z version satisfies the pin: "A.B.x" matches any A.B.*, "A.B.C" only itself."""
    p, v = PIN.fullmatch(pin), VERSION.fullmatch(version)
    if not (p and v):
        return False
    return int(p[1]) == int(v[1]) and int(p[2]) == int(v[2]) and (p[3] == "x" or int(p[3]) == int(v[3]))


def parse_account(text: str) -> Account:
    """The Account in account.json's text; raises AccountError listing every bad key path."""
    try:
        doc = json.loads(text, object_pairs_hook=_Obj, parse_constant=_bad_constant, parse_float=_float, parse_int=_int)
    except _NotANumber as exc:
        raise AccountError([f"account: not valid JSON ({exc})"]) from None
    except json.JSONDecodeError as exc:
        raise AccountError([f"account: not valid JSON (line {exc.lineno}, column {exc.colno}: {exc.msg})"]) from None
    except RecursionError:
        raise AccountError(["account: not valid JSON (nested too deeply)"]) from None
    if not isinstance(doc, dict):
        raise AccountError(["account: must be a JSON object"])
    check = _Checker()
    check.too_large(doc, "")
    account = check.account(doc)
    if check.problems:
        raise AccountError(check.problems)
    assert account is not None
    return account


def parse_values(text: str, name: str) -> dict:
    """A values file's text as one JSON object; ValueError naming the file when it is not valid JSON, holds a key twice or NaN or
    Infinity, or is not one object."""
    try:
        doc = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_bad_constant)
    except ValueError as exc:
        raise ValueError(f"{name}: not valid JSON ({exc})") from None
    except RecursionError:
        raise ValueError(f"{name}: not valid JSON (nested too deeply)") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: must be one JSON object")
    return doc


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict:
    keys = [k for k, _ in pairs]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    if twice:
        raise ValueError(f"duplicate key {twice[0]!r}")
    return dict(pairs)


class _Obj(dict):
    """A JSON object that remembers keys given twice (json keeps the last one silently)."""

    def __init__(self, pairs: list[tuple[str, Any]]) -> None:
        super().__init__(pairs)
        keys = [k for k, _ in pairs]
        self.twice = sorted({k for k in keys if keys.count(k) > 1})


class _NotANumber(ValueError):
    """NaN or Infinity in the file."""


class _TooLarge:
    """A number in the file beyond what a float holds (e.g. 1e400); refused by its key path, and no other check sees it as a number."""


def _bad_constant(name: str) -> None:
    raise _NotANumber(f"{name} is not a number")


def _float(text: str) -> float | _TooLarge:
    value = float(text)
    return value if math.isfinite(value) else _TooLarge()


def _int(text: str) -> int | _TooLarge:
    try:
        value = int(text)  # more than sys.get_int_max_str_digits() digits raises ValueError
        float(value)
    except (ValueError, OverflowError):
        return _TooLarge()
    return value


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _is_num(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_day(value: object) -> bool:
    if not (isinstance(value, str) and DAY.fullmatch(value)):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_values_path(value: object) -> bool:
    """values/<...>/<name>.json inside RISK_HOME, no .. part; the file's name (the entry's label is the strategy and this name, and
    names a paper portfolio and its folder) of letters, digits, _ and - only."""
    if not (isinstance(value, str) and value.startswith("values/") and value.endswith(".json")):
        return False
    parts = re.split(r"[\\/]", value)
    return ".." not in parts and bool(SETTINGS_NAME.fullmatch(parts[-1].removesuffix(".json")))


class _Checker:
    """Walks the document, collecting one problem line per fault; each method returns None where its part is bad."""

    def __init__(self) -> None:
        self.problems: list[str] = []
        self.huge: set[str] = set()

    def bad(self, path: str, reason: str) -> None:
        """One problem at path; none for a path already refused as a number too large."""
        if path not in self.huge:
            self.problems.append(f"{path}: {reason}")

    def too_large(self, doc: object, path: str) -> None:
        """Refuses every number too large for a float, at any depth, before the other checks run."""
        if isinstance(doc, _TooLarge):
            self.bad(path, "number too large")
            self.huge.add(path)
        elif isinstance(doc, dict):
            for key, value in doc.items():
                self.too_large(value, _join(path, key))
        elif isinstance(doc, list):
            for i, value in enumerate(doc):
                self.too_large(value, f"{path}[{i}]")

    def obj(self, doc: object, path: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict | None:
        """doc as an object with every required key, no unknown key and no key twice; missing keys are reported, not returned."""
        if not isinstance(doc, dict):
            self.bad(path, "must be an object")
            return None
        for key in getattr(doc, "twice", ()):
            self.bad(_join(path, key), "given twice")
        for key in doc:
            if key not in required and key not in optional:
                self.problems.append(f"unknown key: {_join(path, key)}")
        for key in required:
            if key not in doc:
                self.bad(_join(path, key), "missing")
        return doc

    def fraction(self, doc: dict, key: str, path: str, nullable: bool = False) -> float | None:
        """A share in (0, 1]."""
        value = doc.get(key)
        if key not in doc or (nullable and value is None):
            return None
        if not _is_num(value):
            self.bad(_join(path, key), "must be a number or null" if nullable else "must be a number")
        elif not 0 < value <= 1:
            self.bad(_join(path, key), f"{FRACTION}, or null" if nullable else FRACTION)
        else:
            return float(value)
        return None

    def positive(self, doc: dict, key: str, path: str, nullable: bool = False) -> float | None:
        """A number > 0 (rupees, a multiplier)."""
        value = doc.get(key)
        if key not in doc or (nullable and value is None):
            return None
        tail = " or null" if nullable else ""
        if not _is_num(value):
            self.bad(_join(path, key), f"must be a number{tail}")
        elif value <= 0:
            self.bad(_join(path, key), f"must be > 0{tail}")
        else:
            return float(value)
        return None

    def whole(self, doc: dict, key: str, path: str, least: int, nullable: bool = False) -> int | None:
        """A whole number >= least."""
        value = doc.get(key)
        if key not in doc or (nullable and value is None):
            return None
        tail = " or null" if nullable else ""
        if not _is_int(value):
            self.bad(_join(path, key), f"must be a whole number{tail}")
        elif value < least:
            self.bad(_join(path, key), f"must be >= {least}{tail}")
        else:
            return value
        return None

    def day(self, doc: dict, key: str, path: str) -> str | None:
        """An ISO day or null."""
        value = doc.get(key)
        if value is not None and not _is_day(value):
            self.bad(_join(path, key), "must be a date YYYY-MM-DD or null")
            return None
        return value

    def buckets(self, doc: object, path: str) -> Mapping[str, float] | None:
        """A share for each of LargeCap, MidCap and SmallCap, no other bucket."""
        obj = self.obj(doc, path, BUCKETS)
        if obj is None:
            return None
        values = {b: self.fraction(obj, b, path) for b in BUCKETS}
        return None if None in values.values() else MappingProxyType(values)

    def account(self, doc: dict) -> Account | None:
        self.obj(doc, "", TOP_KEYS)
        version = doc.get("version")
        if "version" in doc and (not _is_int(version) or version != SCHEMA_VERSION):
            self.bad("version", f"must be {SCHEMA_VERSION} (the schema this risk manager reads)")
        live = self.ref(doc["live"], "live", paper=False) if "live" in doc else None
        paper = self.paper(doc["paper"], live) if "paper" in doc else None
        state = doc.get("tradingState")
        if "tradingState" in doc and state not in TRADING_STATES:
            self.bad("tradingState", "must be one of " + ", ".join(f'"{s}"' for s in TRADING_STATES))
        capital_cap = self.positive(doc, "capitalCapInr", "", nullable=True)
        drawdown = self.drawdown(doc["drawdown"]) if "drawdown" in doc else None
        vol = self.obj(doc["volatilityCap"], "volatilityCap", ("targetPct", "windowDays")) if "volatilityCap" in doc else None
        vol_target = self.fraction(vol, "targetPct", "volatilityCap", nullable=True) if vol else None
        vol_window = self.whole(vol, "windowDays", "volatilityCap", 2) if vol else None
        max_invested, heat_cap, cash_buffer = (self.fraction(doc, k, "") for k in ("maxInvestedPct", "heatCapPct", "cashBufferPct"))
        min_order = self.min_order(doc["minOrder"]) if "minOrder" in doc else None
        max_order = self.positive(doc, "maxOrderInr", "", nullable=True)
        max_orders = self.whole(doc, "maxOrdersPerDay", "", 1, nullable=True)
        name_cap = self.buckets(doc["nameCapPct"], "nameCapPct") if "nameCapPct" in doc else None
        liq = self.obj(doc["liquidity"], "liquidity", ("advDays", "maxParticipationPct")) if "liquidity" in doc else None
        adv_days = self.whole(liq, "advDays", "liquidity", 1) if liq else None
        participation = self.buckets(liq["maxParticipationPct"], "liquidity.maxParticipationPct") if liq and "maxParticipationPct" in liq else None
        for bucket, share in (participation or {}).items():
            if share > MOST_PARTICIPATION:
                self.bad(f"liquidity.maxParticipationPct.{bucket}", f"must be at most {MOST_PARTICIPATION} (a fraction: 0.01 is 1%)")
        surv = self.surveillance(doc["surveillance"]) if "surveillance" in doc else None
        do_not_trade = self.symbols(doc["doNotTrade"], "doNotTrade") if "doNotTrade" in doc else None
        if self.problems:
            return None
        assert live and paper is not None and drawdown and vol and min_order and name_cap and liq and participation and surv
        assert vol_window and max_invested and heat_cap and cash_buffer and adv_days and do_not_trade is not None
        return Account(version, live, paper, state, capital_cap, drawdown, vol_target, vol_window, max_invested, heat_cap, cash_buffer,
                       min_order, max_order, max_orders, name_cap, adv_days, participation, *surv, do_not_trade)

    def ref(self, doc: object, path: str, paper: bool) -> StrategyRef | None:
        """A strategy entry: live needs since (date or null) and takes no startCapitalInr; paper needs startCapitalInr, since optional."""
        if paper:
            obj = self.obj(doc, path, (*REF_KEYS, "startCapitalInr"), ("since",))
        else:
            obj = self.obj(doc, path, (*REF_KEYS, "since"), ("startCapitalInr",))
        if obj is None:
            return None
        before = len(self.problems)
        name, pin, values = obj.get("strategy"), obj.get("pin"), obj.get("values")
        if "strategy" in obj and not (isinstance(name, str) and NAME.fullmatch(name)):
            self.bad(_join(path, "strategy"), "must be a strategy name (letters, digits, _)")
        if "pin" in obj and not (isinstance(pin, str) and PIN.fullmatch(pin)):
            self.bad(_join(path, "pin"), "must be x.y.z or x.y.x (e.g. 1.0.x)")
        if "values" in obj and not _is_values_path(values):
            self.bad(_join(path, "values"), "must be a .json path under values/ inside RISK_HOME (relative, no ..), its name of letters, "
                     "digits, _ and -")
        since = self.day(obj, "since", path)
        capital = None
        if paper:
            capital = self.positive(obj, "startCapitalInr", path)
        elif "startCapitalInr" in obj:
            self.bad(_join(path, "startCapitalInr"), "not allowed on live (its capital is the account's NAV)")
        if len(self.problems) > before:
            return None
        return StrategyRef(name, pin, values, since, capital)

    def paper(self, doc: object, live: StrategyRef | None) -> tuple[StrategyRef, ...] | None:
        """The paper entries: each label (strategy and settings file) once, and none the live entry's. A paper entry may run the live
        strategy with another settings file (the live strategy on regime_weekly, the same strategy on paper with
        vol_adjusted_monthly)."""
        if not isinstance(doc, list):
            self.bad("paper", "must be a list")
            return None
        refs, seen = [], set()
        for i, entry in enumerate(doc):
            path = f"paper[{i}]"
            ref = self.ref(entry, path, paper=True)
            if ref is not None:
                key = ref.label.casefold()  # Windows folders ignore case: paper-A.x and paper-a.x would share one
                if key in seen:
                    self.bad(path, f"{ref.label} (strategy and settings file, case ignored) is already a paper entry")
                elif live is not None and key == live.label.casefold():
                    self.bad(path, f"{ref.label} is the live entry (the same strategy and settings file, case ignored)")
                seen.add(key)
            refs.append(ref)
        return None if None in refs else tuple(refs)

    def drawdown(self, doc: object) -> Drawdown | None:
        """The cushion or the steps rule; the other kind's keys are unknown keys."""
        path = "drawdown"
        if not isinstance(doc, dict):
            self.bad(path, "must be an object")
            return None
        kind = doc.get("kind")
        if "kind" not in doc:
            self.bad("drawdown.kind", "missing")
            return None
        if kind not in ("cushion", "steps"):
            self.bad("drawdown.kind", 'must be "cushion" or "steps"')
            return None
        before = len(self.problems)
        obj = self.obj(doc, path, CUSHION_KEYS if kind == "cushion" else STEPS_KEYS, ("restartFrom",))
        assert obj is not None
        restart = self.day(obj, "restartFrom", path)
        if kind == "cushion":
            max_dd, multiplier = self.open_fraction(obj, "maxDrawdownPct", path), self.positive(obj, "multiplier", path)
            return Drawdown("cushion", max_dd, multiplier, (), None, None, restart) if len(self.problems) == before else None
        levels = self.levels(obj["levels"]) if "levels" in obj else None
        weeks, rungs = self.whole(obj, "reRiskAfterWeeks", path, 1), self.whole(obj, "rungsPerWeek", path, 1)
        return Drawdown("steps", None, None, levels, weeks, rungs, restart) if len(self.problems) == before else None

    def open_fraction(self, doc: dict, key: str, path: str) -> float | None:
        """A share in (0, 1): a drawdown of 100% is no limit."""
        if key not in doc:
            return None
        value = doc[key]
        if not _is_num(value):
            self.bad(_join(path, key), "must be a number")
            return None
        fraction = float(value)  # NaN and infinity never get here: the parser refuses them
        if fraction <= 0 or fraction >= 1:
            self.bad(_join(path, key), OPEN_FRACTION)
            return None
        return fraction

    def levels(self, doc: object) -> tuple[tuple[float, float], ...] | None:
        """1 to 6 levels, drawdowns strictly rising, invested shares strictly falling, the last (and only the last) at 0: the last
        rung locks until a restartFrom, and a restart is only from 0% invested (ADR 0008)."""
        path = "drawdown.levels"
        if not isinstance(doc, list) or not 1 <= len(doc) <= MAX_LEVELS:
            self.bad(path, f"must hold 1 to {MAX_LEVELS} levels")
            return None
        out: list[tuple[float, float]] = []
        prev_dd = prev_inv = None
        for i, entry in enumerate(doc):
            where = f"{path}[{i}]"
            obj = self.obj(entry, where, ("drawdownPct", "maxInvestedPct"))
            if obj is None:
                continue
            dd = self.open_fraction(obj, "drawdownPct", where)
            inv = obj.get("maxInvestedPct")
            if "maxInvestedPct" not in obj:
                inv = None
            elif not _is_num(inv):
                self.bad(_join(where, "maxInvestedPct"), "must be a number")
                inv = None
            elif not 0 <= inv <= 1:
                self.bad(_join(where, "maxInvestedPct"), "must be a fraction in [0, 1]")
                inv = None
            else:
                inv = float(inv)
            if dd is not None and prev_dd is not None and dd <= prev_dd:
                self.bad(_join(where, "drawdownPct"), f"must be above the level before ({prev_dd})")
            if inv is not None and prev_inv is not None and inv >= prev_inv:
                self.bad(_join(where, "maxInvestedPct"), f"must be below the level before ({prev_inv})")
            elif inv == 0 and i < len(doc) - 1:
                self.bad(_join(where, "maxInvestedPct"), "only the last level may be 0")
            elif inv not in (None, 0) and i == len(doc) - 1:
                self.bad(_join(where, "maxInvestedPct"), "the last level must be 0 (it locks until a restartFrom)")
            prev_dd, prev_inv = dd if dd is not None else prev_dd, inv if inv is not None else prev_inv
            if dd is not None and inv is not None:
                out.append((dd, inv))
        return tuple(out)

    def min_order(self, doc: object) -> Mapping[str, float] | None:
        """The minimum order: rupee figures > 0 and NAV shares in (0, 1]; the order's minimum is the lower of the two."""
        obj = self.obj(doc, "minOrder", (*MIN_ORDER_RUPEES, *MIN_ORDER_SHARES))
        if obj is None:
            return None
        values = {k: self.positive(obj, k, "minOrder") for k in MIN_ORDER_RUPEES}
        values |= {k: self.fraction(obj, k, "minOrder") for k in MIN_ORDER_SHARES}
        return None if None in values.values() else MappingProxyType(values)

    def surveillance(self, doc: object) -> tuple[float, tuple[str, ...], int] | None:
        """The entry block's NSE price band (2, 5, 10 or 20 percent), the lists that force an exit and how old a list may be."""
        path = "surveillance"
        obj = self.obj(doc, path, ("blockEntryBandPct", "exitOn", "maxListAgeDays"))
        if obj is None:
            return None
        band = obj.get("blockEntryBandPct")
        if "blockEntryBandPct" in obj and not (_is_num(band) and band in PRICE_BANDS_PCT):
            bands = ", ".join(map(str, PRICE_BANDS_PCT))
            self.bad(_join(path, "blockEntryBandPct"), f"must be one of {bands} (percent, not a fraction)")
            band = None
        exit_on = None
        if "exitOn" in obj:
            exit_on = self.symbols(obj["exitOn"], _join(path, "exitOn"), allowed=EXIT_LISTS)
        age = self.whole(obj, "maxListAgeDays", path, 0)
        if age is not None and age > MOST_LIST_AGE_DAYS:
            self.bad(_join(path, "maxListAgeDays"), f"must be <= {MOST_LIST_AGE_DAYS}")
        if band is None or exit_on is None or age is None:
            return None
        return float(band), exit_on, age

    def symbols(self, doc: object, path: str, allowed: tuple[str, ...] = ()) -> tuple[str, ...] | None:
        """A list of distinct names: NSE symbols in capitals (M&M, BAJAJ-AUTO), or list names from allowed."""
        if not isinstance(doc, list):
            self.bad(path, "must be a list of " + ("list names" if allowed else "symbols"))
            return None
        before = len(self.problems)
        seen: set[str] = set()
        for i, item in enumerate(doc):
            if allowed and item not in allowed:
                self.bad(f"{path}[{i}]", "must be one of " + ", ".join(f'"{a}"' for a in allowed))
            elif not allowed and not (isinstance(item, str) and SYMBOL.fullmatch(item)):
                self.bad(f"{path}[{i}]", "must be an NSE symbol in capitals")
            elif item in seen:
                self.bad(path, f"{item} listed twice")
            else:
                seen.add(item)
        return tuple(doc) if len(self.problems) == before else None
