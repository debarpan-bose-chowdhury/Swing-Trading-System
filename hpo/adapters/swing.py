"""The core's three ports over this repo's backtest engine and the Strategy SDK: SwingTunable reads a strategy's declared settings
(strategy_sdk.api.settings_space: each with its kind, range and step) and their values in a study's settings, SwingGuard reads where
backtest/holdout.json puts the holdout (never pinning or opening it), and SwingEvaluator runs one try on the backtest engine
(backtest/run.py) with the try's settings written into the run's strategy.params; SwingFactory builds an evaluator inside a spawn
worker. Also the lifetime try key, the fingerprint of the configs, account, strategy, in-sample inputs and code a study runs on, the
candidate overlay of a set of settings, the study's in-sample start and the check that a study's overlays give valid settings.
ENGINE puts it together for the CLI (hpo/engines.py registers it as "swing"): the study's setup, the backtest command that opens the
holdout for a candidate, and the designs already run by hand.

A study names its strategy by the strategy's name (momentum_rotation): its lifetime tries are counted per strategy, whichever
settings file a study starts from (Deba, Dec 23: "One count for the strategy"), and hpo/hand_run_designs.json carries the tries of
the names a strategy replaced (live_rules and simple for momentum_rotation). The overlays choose the settings; the holdout openings
stay keyed by the run's label (backtest.config.strategy_label: NAME.SETTINGS, e.g. momentum_rotation.vol_adjusted_monthly), as the
backtest keys them. A study setting is one of the
strategy's declared settings, or a tie: a name of the study's own with "settings" listing two or more declared settings that take
one value together (momentum_rotation's top_n in every regime and size group). Which settings a study searches, and which it ties,
is the study's choice; what each setting means is the strategy's.

An evaluation never pins or opens the holdout: it builds the run's plan itself (the checks of backtest.run.validate that apply to
a locked run; it never calls backtest.run.pin) and the engine cuts the data before the holdout start. The data (prices, index,
universe, dividends, TRI and calendar) comes from the market data store through backtest.data, read-only, loaded cut before the
holdout start: its prices and dividends are adjusted with the actions known the day before it, so a later split or dividend
changes no try and no fingerprint. md arguments name the store a caller already opened (None: open it)."""

import ast
import contextlib
import copy
import hashlib
import io
import itertools
import json
import math
import numbers
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import config, workers
from backtest import data as bt_data
from backtest import errors as backtest_errors
from backtest import run as backtest_run
from backtest.engine.holdout import HoldoutError
from evaluator import api as evaluator
from hpo.core.objectives import GOALS
from hpo.core.ports import TrialResult
from hpo.core.runner import in_sample_end, study_spaces
from hpo.core.study import StudySpec
from hpo.engines import Setup, shell_arg
from strategy_sdk import api as sdk
from strategy_sdk.api import HomeRefused
from strategy_sdk.core.errors import SettingsInvalid, StrategyInvalid

REPO = Path(__file__).resolve().parents[2]  # the checkout this adapter runs from
CASH_SHARE = 0.05  # a session with less than this share of the NAV invested counts as in cash
DESIGNS = REPO / "hpo" / "hand_run_designs.json"  # the designs already run by hand (seed-ledger counts them)
MAX_START_PROBES = 40  # settings tried for the in-sample start (each costs one bisection of the index)


def _canonical(value):
    """value with every whole float written as an int, so 0 and 0.0 give one key."""
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_canonical(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _sha(blob: dict) -> str:
    text = json.dumps(_canonical(blob), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def try_key(label: str, settings: Mapping, costs: dict, account_sha256: str) -> str:
    """The lifetime try key: sha256 of the canonical JSON (keys sorted, no spaces, ASCII, whole floats as ints) of {"strategy",
    "settings", "costs", "account"}: the run's label, every setting the try runs with (the settings file, the overlays' params and
    the try's own), the cost model, and the SHA-256 of the account.json every order of the try is reviewed against (the same design
    under another account is another try). Where the data or the strategy folder lives is not a new try."""
    if not (isinstance(account_sha256, str) and len(account_sha256) == 64):
        raise ValueError(f"try_key: the account file's SHA-256 (64 hex digits), got {account_sha256!r}")
    return _sha({"strategy": label, "settings": dict(settings), "costs": costs, "account": account_sha256})


def _unnoted(value):
    """value without its "_note" keys, at every level."""
    if isinstance(value, dict):
        return {k: _unnoted(v) for k, v in value.items() if k != "_note"}
    if isinstance(value, list):
        return [_unnoted(v) for v in value]
    return value


def config_fingerprint(full: dict, inputs: dict | None = None) -> str:
    """sha256 of the canonical JSON of what a study runs on: the backtest config `full` (backtest.json, then the study's overlays)
    without "paths" and without notes, the strategy's resolved settings and cost model (backtest.config.setup), the fingerprint of
    the strategy's folder (its code and settings files), the Evaluator's settings (evaluator.api.settings: the conventions, the
    tax schedule, the pass rule and the overfitting limits), the SHA-256 of the account.json it names (an edit of the account
    file refuses a resume though its path stays the same), and the inputs when given (in_sample_inputs). An edited overlay,
    settings file, strategy file, account file or Evaluator setting changes it; where the data lives doesn't."""
    run = config.setup(full)
    cfg = {"backtest": {k: v for k, v in full.items() if k != "paths"}, "settings": run.params, "costs": run.costs,
           "strategyFingerprint": run.loaded.fingerprint, "evaluator": evaluator.settings(), "account": config.load_account(full)[1]}
    if inputs is not None:
        cfg["inputs"] = inputs
    return _sha(_unnoted(cfg))


def _frame_hash(df: pd.DataFrame) -> str:
    return hashlib.sha256(pd.util.hash_pandas_object(df, index=False).to_numpy().tobytes()).hexdigest()


def in_sample_data_hash(data, locked: str) -> str:
    """The data hash of point-in-time data cut before the holdout start (load_pit with it), membership table included, so a store
    that grows past the holdout changes nothing; the same as a locked run's manifest dataHash."""
    return bt_data.cut(data, locked).data_hash()


def _module_file(root: Path, name: str) -> Path | None:
    """The file of the module called name under root (a module, or a package's __init__.py); None when root holds neither."""
    base = root.joinpath(*name.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file():
            return path
    return None


def _imported(tree: ast.AST) -> Iterator[str]:
    """Every module name an import statement in tree may load, at any depth; `from a import b` gives a and a.b (b may be a
    module). The repo has no relative imports."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
            yield from (f"{node.module}.{alias.name}" for alias in node.names)


def code_files(root: Path) -> list[str]:
    """The repo-relative POSIX paths, sorted, of the Python files under root that this adapter's imports reach: from
    hpo/adapters/swing.py, every module an import names, and each package on the way (its __init__.py), followed as far as it
    is a file under root. The standard library and installed packages are not, so they are left out; so is the strategy, whose
    folder fingerprint is in the config fingerprint."""
    seen: set[Path] = set()
    todo = [__name__]
    while todo:
        parts = todo.pop().split(".")
        for i in range(1, len(parts) + 1):
            path = _module_file(root, ".".join(parts[:i]))
            if path is not None and path not in seen:
                seen.add(path)
                todo.extend(_imported(ast.parse(path.read_bytes(), filename=str(path))))
    return sorted(path.relative_to(root).as_posix() for path in seen)


def code_hash(root: Path) -> str:
    """sha256 over code_files(root): each path, its length and its bytes with CRLF read as LF. Any edit to a file the adapter
    reaches, a comment included, changes it; where the checkout is and its line endings don't."""
    digest = hashlib.sha256()
    for name in code_files(root):
        data = (root / name).read_bytes().replace(b"\r\n", b"\n")
        digest.update(f"{name}\n{len(data)}\n".encode())
        digest.update(data)
    return digest.hexdigest()


def in_sample_inputs(cfg: dict, locked: str, md=None) -> dict:
    """What a study's tries read besides the configs, as the backtest's manifest names it where it does: dataHash (the
    point-in-time data cut before the holdout start, membership included, in_sample_data_hash), engineVersion and
    strategyVersion (labels: codeHash and the strategy fingerprint tell the code apart); and hashes of the dividends (the store's,
    as the engine reads them, cut before the holdout), of the store's TRI rows before the holdout (None when it holds none), of
    the trading calendar's days before the holdout (the store's calendar, which the config fingerprint doesn't hold) and of the
    code (codeHash, code_hash of this checkout). A row, day or corporate action on or after the holdout start changes nothing;
    neither does a commit that leaves the reached files alone. cfg is the study's backtest config."""
    md = md or bt_data.open_market()
    data = bt_data.load_pit(md, cfg, locked)
    divs = bt_data.load_dividends(md, sorted(data.series), locked)
    rows = {day: sorted(held) for day, held in divs.by_date.items()}
    dividends = json.dumps({"found": divs.found, "rows": rows}, sort_keys=True)
    frame = bt_data.load_tri(md, locked)
    tri = None if frame is None else _frame_hash(frame)
    cal = md.calendar()
    days = {"holidays": sorted(d for d in cal.holidays if d < locked), "open": sorted(d for d in cal.open if d < locked)}
    calendar = json.dumps(days, sort_keys=True)
    return {"dataHash": in_sample_data_hash(data, locked), "engineVersion": backtest_run.ENGINE_VERSION,
            "strategyVersion": config.setup(cfg).version, "dividends": hashlib.sha256(dividends.encode()).hexdigest(), "tri": tri,
            "calendar": hashlib.sha256(calendar.encode()).hexdigest(), "codeHash": code_hash(REPO)}


# ---- the study's settings: declared settings and ties -------------------------------------------------------------------


def ties_of(spec: StudySpec) -> dict[str, tuple[str, ...]]:
    """The study's ties: {study setting: the declared settings it sets}, for the study settings that list "settings". ValueError
    when a declared setting is in two ties (one would overwrite the other's value) or is also tuned on its own."""
    ties = {name: tuple(entry["settings"]) for name, entry in spec.params.items() if entry.get("settings")}
    seen: dict[str, str] = {}
    for name, names in ties.items():
        for n in names:
            if n in seen:
                raise ValueError(f"{n}: in the ties {seen[n]} and {name}; a setting takes one value, so it can be in one tie")
            if n in spec.params:
                raise ValueError(f"{n}: tuned on its own and in the tie {name}; a setting takes one value")
            seen[n] = name
    return ties


def _plain(name: str, p: sdk.Param) -> dict:
    """One declared setting as the core's plain space item (a bool is a choice of False and True)."""
    if p.kind == "int":
        return {"name": name, "kind": "int", "low": p.low, "high": p.high, "step": p.step}
    if p.kind == "float":
        return {"name": name, "kind": "float", "low": p.low, "high": p.high, "step": p.step, "log": False}
    return {"name": name, "kind": "choice", "choices": list(p.options) if p.kind == "choice" else [False, True]}


def _tied_param(tie: str, names: tuple[str, ...], space: Mapping[str, sdk.Param]) -> dict:
    """A tie's plain space item: its settings must share kind, step (and options); the range is what they all allow."""
    if tie in space:
        raise ValueError(f"{tie}: a tie's name can't be a setting the strategy declares")
    unknown = [n for n in names if n not in space]
    if unknown:
        raise ValueError(f"{tie}: ties settings the strategy doesn't declare: {', '.join(unknown)}")
    if len(set(names)) != len(names) or len(names) < 2:
        raise ValueError(f"{tie}: a tie lists two or more different settings (got {list(names)})")
    if len({(space[n].kind, space[n].step, space[n].options) for n in names}) != 1:
        raise ValueError(f"{tie}: its settings differ in kind, step or options, so one value can't set them all: {', '.join(names)}")
    first = space[names[0]]
    item = _plain(tie, first)
    if first.kind in ("int", "float"):
        low, high = max(space[n].low for n in names), min(space[n].high for n in names)
        if low > high:
            raise ValueError(f"{tie}: its settings' ranges don't overlap")
        if first.step is not None and any(not _on_grid(space[n].low - first.low, first.step) for n in names):
            raise ValueError(f"{tie}: its settings' ranges sit on different step grids")
        item |= {"low": low, "high": high}
    return item


def _on_grid(distance: float, step: float) -> bool:
    """Whether distance is a whole number of steps (to a billionth of a step: binary fractions like 0.1 aren't exact)."""
    return abs(distance / step - round(distance / step)) < 1e-9


@dataclass(frozen=True)
class SwingTunable:
    """The strategy's declared settings (strategy_sdk.api.settings_space) under the study's ties, and their values in the
    settings the study's overlays give. `ties` maps each tie to the declared settings it sets; `overlays` are the study's (they
    name the strategy whose space this is: backtest.json's strategy.name unless an overlay sets another)."""

    ties: Mapping[str, tuple[str, ...]]
    overlays: tuple[str, ...] = ()

    def space(self, strategy: str) -> tuple[list[dict], list[dict]]:
        """Every declared setting, a tie in place of its settings. The SDK declares no constraints between settings: a
        combination the strategy refuses (SettingsInvalid when it is built) is a failed try."""
        declared = sdk.settings_space(_cls(list(self.overlays)))
        tied = {n for names in self.ties.values() for n in names}
        items = [_plain(n, p) for n, p in declared.items() if n not in tied]
        return items + [_tied_param(name, names, declared) for name, names in self.ties.items()], []

    def defaults(self, strategy: str, overlays: list[str]) -> dict:
        """The value of every space setting in the settings the overlays give (a tie's: the one value its settings share). The
        overlays are the study's, the same as the tunable's own (ValueError otherwise: the space and the values would disagree)."""
        if self.overlays and tuple(overlays) != tuple(self.overlays):
            raise ValueError(f"{strategy}: defaults asked for the overlays {list(overlays)}, the space is the study's {list(self.overlays)}")
        values = config.setup(backtest_run.load_config(overlays)).params
        out = dict(values)
        for name, names in self.ties.items():
            if len({json.dumps(values[n]) for n in names}) != 1:
                raise ValueError(f"{strategy}: the tie {name}'s settings differ in the study's settings: "
                                 + ", ".join(f"{n}={values[n]!r}" for n in names))
            out[name] = values[names[0]]
        return out

    def expand(self, params: Mapping) -> dict:
        """A try's settings with every tie written into each of its settings."""
        return {n: value for name, value in params.items() for n in self.ties.get(name, (name,))}


def _cls(overlays: list[str]) -> type:
    """The class of the strategy the study's backtest config names (strategy.name), loaded from STRATEGY_HOME."""
    return sdk.load(backtest_run.load_config(overlays)["strategy"]["name"], sdk.home()).cls


class SwingGuard:
    """Where the holdout starts for the config with these overlays: the start pinned in its holdout file, else the start a run
    would pin for the index's last date. Reads only; never pins or opens the holdout. The holdout file and length are
    backtest.json's: backtest.run.load_config refuses an overlay that moves them."""

    def __init__(self, overlays: list[str], md=None):
        self.cfg, self.md = backtest_run.load_config(overlays), md
        self.holdout = backtest_run.holdout_of(self.cfg)

    def first_locked_day(self) -> str:
        dates = backtest_run.index_frame(self.md or bt_data.open_market()).Date
        if dates.empty:
            raise bt_data.MissingInput(f"no {bt_data.INDEX_NAME} index in the market data store; run python -m marketdata backfill first")
        return self.holdout.peek_start(str(dates.iloc[-1]))[0]

    def openings(self, strategy: str) -> int:
        """The holdout openings of the run the overlays give, keyed by its label (strategy names the study's strategy, whose run
        that is)."""
        del strategy  # the backtest keys openings by the run's label, which the overlays choose
        return self.holdout.openings(config.strategy_label(self.cfg))


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _flat(prefix: str, node: dict, out: dict) -> dict:
    for key, value in node.items():
        if isinstance(value, dict):
            _flat(f"{prefix}.{key}", value, out)
        else:
            out[f"{prefix}.{key}"] = _number(value)
    return out


def _exposure(nav: pd.DataFrame) -> dict[str, float | None]:
    """exposure.investedShare (mean over sessions of positions value / NAV) and exposure.longestCashSessions (the longest run of
    sessions with less than CASH_SHARE invested), from the engine's NAV rows."""
    value, positions = nav.nav.to_numpy(float), nav.positions_value.to_numpy(float)
    share = np.divide(positions, value, out=np.zeros_like(value), where=value > 0)
    longest = run = 0
    for in_cash in share < CASH_SHARE:
        run = run + 1 if in_cash else 0
        longest = max(longest, run)
    return {"exposure.investedShare": _number(share.mean()) if len(share) else None, "exposure.longestCashSessions": float(longest)}


def _metrics(result: dict, curve: pd.Series, nav: pd.DataFrame) -> dict[str, float | None]:
    """The run's post-tax metrics as postTax.<key> (nested keys joined by dots), the ulcer index of the post-tax curve as a
    fraction (the root mean square of its drawdowns), the window share and median excess, and the exposure metrics; every goal
    key is present, None when it can't be computed."""
    metrics = _flat("postTax", result["metrics"]["postTax"], {})
    drawdown = (curve / curve.cummax() - 1.0).dropna()
    metrics["postTax.ulcerIndex"] = _number(math.sqrt(float((drawdown**2).mean()))) if len(drawdown) else None
    windows = result["windows"]
    excess = [x for x in (_number(w.get("excess")) for w in windows) if x is not None]
    metrics["windows.share"] = sum(bool(w["won"]) for w in windows) / len(windows) if windows else None
    metrics["windows.medianExcess"] = float(np.median(excess)) if excess else None
    metrics |= _exposure(nav)
    return dict.fromkeys(GOALS) | metrics


def with_settings(cfg: dict, settings: Mapping) -> dict:
    """A copy of the backtest config with the settings written over its strategy.params."""
    out = copy.deepcopy(cfg)
    out["strategy"]["params"] = {**out["strategy"].get("params", {}), **settings}
    return out


def _check_run(cfg: dict, tri: list[str] | None, index_dates: list[str], start: str, end: str) -> None:
    """backtest.run.validate's checks for a locked run: the run sections are valid and the stored TRI (its dates, if any) covers the
    index's sessions from start to end; raises Refused (or ValueError for the config)."""
    config.validate(cfg, config.RUN_SECTIONS)
    why = backtest_run.tri_gap(tri, index_dates, start, end) if tri is not None else None
    if why:
        raise backtest_run.Refused(why)


def check_span(cfg: dict, locked: str, start: str, end: str, md=None) -> None:
    """The checks every try's run makes, made once before the study starts (each try would fail on them): Refused when the
    stored TRI doesn't cover the in-sample span start..end, ValueError when the run config cfg is invalid."""
    md = md or bt_data.open_market()
    _check_run(cfg, backtest_run.tri_dates(md), list(bt_data.index_frame(md, locked).Date.astype(str)), start, end)


class SwingEvaluator:
    """Runs one try of the study's strategy on the backtest engine with the overlays applied: the market data store is opened and
    the point-in-time data loaded once, when the evaluator is built, and every try reuses them."""

    def __init__(self, strategy: str, overlays: list[str], ties: Mapping[str, tuple[str, ...]], md=None):
        self.strategy, self.overlays, self.tunable = strategy, list(overlays), SwingTunable(dict(ties), tuple(overlays))
        self.cfg = backtest_run.load_config(self.overlays)
        self.label = config.strategy_label(self.cfg)  # the run's label: its holdout key and part of each try's key
        self.md = md or bt_data.open_market()
        guard = SwingGuard(self.overlays, self.md)
        self.locked, self.openings = guard.first_locked_day(), guard.openings(strategy)
        self.data = bt_data.load_pit(self.md, self.cfg, self.locked)  # adjusted as of the day before the holdout start
        self.index_dates = [d for d in self.data.index.Date.astype(str) if d < self.locked]
        self.tri = backtest_run.tri_dates(self.md)

    def _plan(self, cfg: dict, start: str, end: str) -> backtest_run.Plan:
        """backtest.run.validate's checks for a locked run (the run sections, the stored TRI covering the span), without pinning."""
        _check_run(cfg, self.tri, self.index_dates, start, end)
        return backtest_run.Plan(cfg, start, end, self.locked, label=f"hpo {self.label}", prior_openings=self.openings)

    def evaluate(self, params: dict, start: str, end: str) -> TrialResult:
        """One try: the settings over the study's (ties written into each of their settings). A combination the strategy refuses
        raises SettingsInvalid (a failed try)."""
        if end >= self.locked:
            raise ValueError(f"the end {end} is on or after the holdout start {self.locked}: the HPO engine never reads the holdout")
        cfg = with_settings(self.cfg, self.tunable.expand(params))
        kept: list = []  # simulate's setup refuses settings out of their declared ranges, or a combination the strategy refuses
        with contextlib.redirect_stdout(io.StringIO()):  # the engine's progress lines; the HPO runner reports its own
            result = backtest_run.simulate(self._plan(cfg, start, end), kept, data=self.data, md=self.md)
        run = kept[0][2]
        curves = result["curves"]
        curve = pd.Series(curves["navPostTax"], index=pd.Index(curves["dates"], name="date"), dtype=float)
        return TrialResult(returns=curve.pct_change().iloc[1:], metrics=_metrics(result, curve, kept[0][0].nav), trades=len(result["trades"]),
                           try_key=try_key(self.label, run.params, run.costs, result["manifest"]["account"]["sha256"]),
                           lookback_sessions=sdk.history_sessions(run.strategy), manifest=result["manifest"])


@dataclass(frozen=True)
class SwingFactory:
    """Builds a SwingEvaluator in a spawn worker (one native thread per worker, as backtest/workers.py asks); pickles."""

    strategy: str
    overlays: tuple[str, ...]
    ties: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def __call__(self) -> SwingEvaluator:
        workers.init_worker()
        return SwingEvaluator(self.strategy, list(self.overlays), dict(self.ties))


def _probes(space, tuned: set[str]) -> Iterator[dict]:
    """Settings that may push the first ready day later: the defaults, every tuned setting alone at each end of its range (every
    option of a choice), then all at their lows and all at their highs."""
    yield {}
    ends = {p.name: (tuple(p.choices) if hasattr(p, "choices") else (p.low, p.high)) for p in space.params if p.name in tuned}
    for name, values in ends.items():
        for v in values:
            yield {name: v}
    for side in (0, -1):
        yield {name: values[side] for name, values in ends.items()}


def in_sample_start(strategy: str, overlays: list[str], locked: str, space, tunable: SwingTunable, tuned: set[str], md=None) -> str:
    """The study's first day: the latest first ready day (backtest.run.first_ready: the strategy's schedule says RunPlan.ready) on
    the index before the holdout start `locked`, over the defaults and the tuned settings at the ends of their limits (_probes; a
    combination the strategy refuses is skipped). Every try then starts on the same day."""
    md = md or bt_data.open_market()
    cfg = backtest_run.load_config(overlays)
    index, cal = bt_data.index_frame(md, locked), md.calendar()
    days = []
    for probe in itertools.islice(_probes(space, tuned), MAX_START_PROBES):
        try:
            run = config.setup(with_settings(cfg, tunable.expand(probe)))
        except (SettingsInvalid, StrategyInvalid):
            continue
        days.append(backtest_run.first_ready(index, backtest_run.build_strategy(run), cal, cfg["capital"]["inr"]))
    if not days:
        raise ValueError(f"{strategy}: the strategy refuses every probe of the study's settings")
    return max(days)


def check_overlays(strategy: str, overlays: list[str], tunable: SwingTunable) -> None:
    """ValueError when with the overlays applied the strategy is not the study's (a study counts its lifetime tries under its
    strategy's name), the settings are invalid (the SDK checks every value against its declaration and the strategy's own
    checks), or a tie's settings hold different values (the study's starting point would be ambiguous), or window.start or
    window.end is set (a study picks its own days, so either was dropped without a word). An overlay that changes
    where the holdout is is refused by backtest.run.load_config. An unknown tuned setting is refused by the study's space."""
    cfg = backtest_run.load_config(overlays)  # refuses an overlay that moves the holdout
    if window := [f"window.{k} {v}" for k, v in cfg["window"].items() if k in ("start", "end") and v is not None]:
        raise ValueError(f"{strategy}: {' and '.join(window)}: a study can't use a window; its tries run from the strategy's first ready day to "
                         "the day before the holdout start. Take it out of the study's overlays (or backtest.json)")
    if cfg["strategy"]["name"] != strategy:
        raise ValueError(f"{strategy}: the overlays run the strategy {cfg['strategy']['name']!r}; a study's strategy is the name of the "
                         "strategy its overlays run (they choose its settings)")
    try:
        tunable.defaults(strategy, overlays)
    except (SettingsInvalid, StrategyInvalid) as error:
        raise ValueError(f"{strategy}: with the overlays {overlays} the settings are invalid: {error}") from error


def candidate_overlay(params: Mapping, tunable: SwingTunable) -> dict:
    """The candidate overlay of a set of settings: strategy.params with every setting of the try (ties written out), to stack after
    the study's overlays."""
    return {"strategy": {"params": tunable.expand(params)}}


class SwingEngine:
    """The backtest engine of backtest/run.py running Strategy SDK strategies, as the CLI uses it."""

    errors = (backtest_run.Refused, HoldoutError, HomeRefused, StrategyInvalid)  # refusals named in one line, never a traceback
    gates = (backtest_errors.Gate,)  # an upstream input missing (backtest.data.MissingInput): a gate not met, retried

    def build_setup(self, spec: StudySpec) -> Setup:
        """Refuses overlays that give invalid settings, a space the strategy doesn't allow, and a stored TRI that doesn't cover
        the in-sample span. With more than one worker, caps this process at one native thread, so the spawn workers it starts
        inherit the cap (backtest/workers.py)."""
        overlays = list(spec.overlays)
        tunable = SwingTunable(ties_of(spec), tuple(overlays))
        check_overlays(spec.strategy, overlays, tunable)
        md = bt_data.open_market()
        guard = SwingGuard(overlays, md)
        cfg, locked = backtest_run.load_config(overlays), guard.first_locked_day()
        limits, _ = study_spaces(spec, tunable)  # refuses a box outside the limits
        start = in_sample_start(spec.strategy, overlays, locked, limits, tunable, set(spec.params), md)  # the limits: plateau
        check_span(cfg, locked, start, in_sample_end(start, locked), md)  # neighbours may step outside the study's box
        if spec.workers > 1:
            workers.limit_threads()
        fingerprint = config_fingerprint(cfg, in_sample_inputs(cfg, locked, md))
        factory = SwingFactory(spec.strategy, tuple(overlays), tuple(sorted(tunable.ties.items())))
        return Setup(tunable, guard, factory, start, lambda params: candidate_overlay(params, tunable), fingerprint)

    def holdout_command(self, spec: StudySpec, candidate: Path, openings: int) -> str:
        """The backtest command that opens the holdout for the candidate: the study's overlays, then the candidate; a strategy
        already opened is reopened with the study as the reason."""
        overlays = " ".join(f"--overlay {shell_arg(path)}" for path in (*spec.overlays, Path(candidate).as_posix()))
        command = f"uv run --project backtest python -m backtest.run {overlays} --open-holdout"
        return command + (f' --reopen-holdout "hpo study {spec.name}"' if openings else "")

    def seeds(self) -> list[tuple[str, str, str]]:
        """The designs already run by hand on this data, as hpo/hand_run_designs.json lists them (stacks of overlays): (strategy
        name, the overlays, the try key). A strategy that carries the tries of the names it replaced (carried_over) gets no seeds:
        its hand-run designs are among those tries already, and seeding them again under new keys would count them twice."""
        doc = json.loads(DESIGNS.read_text(encoding="utf-8"))
        out = []
        for overlays in doc["designs"]:
            cfg = backtest_run.load_config(list(overlays))
            name = cfg["strategy"]["name"]
            if name in doc.get("carriedOver", {}):
                continue
            run, label = config.setup(cfg), config.strategy_label(cfg)
            out.append((name, " + ".join(overlays) or "(no overlay)", try_key(label, run.params, run.costs, config.load_account(cfg)[1])))
        return out

    def carried_over(self) -> dict[str, list[str]]:
        """{strategy: the names it replaced}: the seed-ledger command copies those names' tries under the strategy, so its lifetime
        count keeps every design tried before the rename (hpo/hand_run_designs.json's carriedOver)."""
        return {k: list(v) for k, v in json.loads(DESIGNS.read_text(encoding="utf-8")).get("carriedOver", {}).items()}


ENGINE = SwingEngine()
