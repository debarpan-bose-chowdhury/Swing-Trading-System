"""The core's three ports over this repo: SwingTunable reads a strategy's limits and defaults from app/strategy, SwingGuard
reads where backtest/holdout.json puts the holdout (never pinning or opening it), and SwingEvaluator runs one try on the
backtest engine (backtest/run.py) with the settings written into the run's overrides; SwingFactory builds an evaluator inside
a spawn worker. Also the lifetime try key, the fingerprint of the configs, account, in-sample inputs and code a study runs on, the overrides a set of settings
changes (and the candidate overlay's overrides), the study's in-sample start and the check that a study's overlays don't
escape the strategy's limits. ENGINE puts it together for the CLI (hpo/engines.py registers it as "swing"): the study's setup,
the backtest command that opens the holdout for a candidate, and the designs already run by hand.

An evaluation never pins or opens the holdout: it builds the run's plan itself (the checks of backtest.run.validate that apply
to a locked run; it never calls backtest.run.pin) and the engine cuts the data before the holdout start. The data (prices,
index, universe, dividends, TRI and calendar) comes from the market data store through backtest.data, read-only, loaded cut
before the holdout start: its prices and dividends are adjusted with the actions known the day before it, so a later split or
dividend changes no try and no fingerprint. md arguments name the store a caller already opened (None: open it)."""

import ast
import contextlib
import copy
import hashlib
import io
import json
import math
import numbers
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from app.strategy import values as strategy_values
from app.strategy.registry import strategy_class
from app.strategy.tunable import as_plain
from backtest import config, workers
from backtest import data as bt_data
from backtest import run as backtest_run
from backtest.config import app_configs, deep_merge
from backtest.engine.evaluation import HoldoutError
from hpo.core.objectives import GOALS
from hpo.core.ports import TrialResult
from hpo.core.runner import in_sample_end, study_spaces
from hpo.core.study import StudySpec
from hpo.engines import Setup, shell_arg

REPO = Path(__file__).resolve().parents[2]  # the checkout this adapter runs from
SIMPLE = "backtest/config/simple.json"
CASH_SHARE = 0.05  # a session with less than this share of the NAV invested counts as in cash
# Settings that need more history the higher they are: they push the first known regime (or the first pick) later.
HISTORY_LEAVES = frozenset({"lookback", "stock_trend_ma", "momentumSkipDays", "volAdjustDays", "smaFast", "smaSlow", "momentumDays",
                            "persistenceWeeks"})


def _canonical(value):
    """value with every whole float written as an int, so 0 and 0.0 give one key."""
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_canonical(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def try_key(strategy: str, risk: dict, analyst: dict, account_sha256: str) -> str:
    """The lifetime try key: sha256 of the canonical JSON (keys sorted, no spaces, ASCII, whole floats as ints) of
    {"strategy", "risk", "analyst", "account"}: the risk and analyst configs with the settings applied (so every strategy value
    the try runs with, app/strategy/values.py's subtrees, is in them) and the SHA-256 of the account.json every order of the try
    is reviewed against (the same design under another account is another try). Dropped: the risk config's top-level "paths"
    (none since the strategy's configs are built from its values file) and "costs" (costs are the analyst's, copied in) and the
    analyst config's top-level "paths"; where the data lives is not a new try."""
    if not (isinstance(account_sha256, str) and len(account_sha256) == 64):
        raise ValueError(f"try_key: the account file's SHA-256 (64 hex digits), got {account_sha256!r}")
    blob = {"strategy": strategy, "risk": {k: v for k, v in risk.items() if k not in ("paths", "costs")},
            "analyst": {k: v for k, v in analyst.items() if k != "paths"}, "account": account_sha256}
    text = json.dumps(_canonical(blob), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _unnoted(value):
    """value without its "_note" keys, at every level."""
    if isinstance(value, dict):
        return {k: _unnoted(v) for k, v in value.items() if k != "_note"}
    if isinstance(value, list):
        return [_unnoted(v) for v in value]
    return value


def config_fingerprint(full: dict, inputs: dict | None = None) -> str:
    """sha256 of the canonical JSON of what a study runs on: the backtest config `full` (backtest.json, then the study's
    overlays, with the strategy's name), the strategy's risk and analyst configs with its overrides applied (its default values
    file and analyst.json), without "paths" and without notes, what a run reads of live.json (config.live_settings: the
    carry-over days and the evaluator), the SHA-256 of the account.json it names (config.load_account: an edit of the account
    file refuses a resume though its path stays the same), and the inputs when given (in_sample_inputs). An edited overlay,
    values file, app config or account file changes it; where the data lives doesn't."""
    risk, analyst = app_configs(full)
    cfg = {"backtest": {k: v for k, v in full.items() if k != "paths"},
           "risk": {k: v for k, v in risk.items() if k != "paths"}, "analyst": {k: v for k, v in analyst.items() if k != "paths"},
           "live": config.live_settings(), "account": config.load_account(full)[1]}
    if inputs is not None:
        cfg["inputs"] = inputs
    text = json.dumps(_canonical(_unnoted(cfg)), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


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
    is a file under root. The standard library and installed packages are not, so they are left out."""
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


def in_sample_inputs(strategy: str, cfg: dict, locked: str, md=None) -> dict:
    """What a study's tries read besides the configs, as the backtest's manifest names it where it does: dataHash (the
    point-in-time data cut before the holdout start, membership included, in_sample_data_hash), engineVersion and
    strategyVersion (labels: codeHash is what tells the code apart); and hashes of the dividends (the store's, as the engine
    reads them, cut before the holdout), of the store's TRI rows before the holdout (None when it holds none), of the trading
    calendar's days before the holdout (the store's calendar, which the config fingerprint doesn't hold) and of the code
    (codeHash, code_hash of this checkout). A row, day or corporate action on or after the holdout start changes nothing;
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
    return {"dataHash": in_sample_data_hash(data, locked),
            "engineVersion": backtest_run.ENGINE_VERSION, "strategyVersion": str(strategy_class(strategy).version),
            "dividends": hashlib.sha256(dividends.encode()).hexdigest(), "tri": tri,
            "calendar": hashlib.sha256(calendar.encode()).hexdigest(), "codeHash": code_hash(REPO)}


def _diff(base: dict, new: dict, where: str) -> dict:
    gone = sorted(set(base) - set(new))
    if gone:
        raise ValueError(f"{where}: the settings remove {', '.join(gone)}; overrides can only set values")
    out = {}
    for key, value in new.items():
        old = base.get(key)
        if isinstance(value, dict) and isinstance(old, dict):
            inner = _diff(old, value, f"{where}.{key}")
            if inner:
                out[key] = inner
        elif key not in base or old != value:
            out[key] = copy.deepcopy(value)
    return out


def changed_overrides(base_risk: dict, base_analyst: dict, risk: dict, analyst: dict) -> dict:
    """{"risk": {...}, "analyst": {...}}: only the leaves of risk and analyst that differ from the base (a list that differs is
    one leaf, written whole, as an override replaces a list), to deep-merge into a run config's overrides."""
    return {"risk": _diff(base_risk, risk, "risk"), "analyst": _diff(base_analyst, analyst, "analyst")}


def owned_only(cls: type, base: tuple[dict, dict], tried: tuple[dict, dict]) -> tuple[dict, dict]:
    """tried, the (risk, analyst) a try's settings gave, when they changed nothing outside the class's own values (its
    STRATEGY_KEYS: the configs without those subtrees, app.strategy.values.remove, are equal before and after). ValueError
    otherwise: checked here for every strategy, whatever its apply_params checks itself, so no try reaches an account limit
    (account.json's) or another config key."""
    if strategy_values.remove(*tried, cls) != strategy_values.remove(*base, cls):
        raise ValueError(f"{cls.name}: the settings changed a config key outside the strategy's values (its STRATEGY_KEYS); an "
                         "account limit is account.json's")
    return tried


def apply_owned(cls: type, params: dict, risk: dict, analyst: dict) -> tuple[dict, dict]:
    """cls.apply_params(params, risk, analyst), refused when it changed anything outside the class's own values (owned_only)."""
    return owned_only(cls, (risk, analyst), cls.apply_params(params, risk, analyst))


def candidate_overrides(strategy: str, overlays: list[str], params: dict) -> dict:
    """The overrides of a candidate overlay: what the settings change in the configs with the study's overlays applied, so the
    candidate stacked after those overlays gives the configs the try ran on."""
    risk, analyst = app_configs(backtest_run.load_config(overlays, strategy=strategy))
    return changed_overrides(risk, analyst, *apply_owned(strategy_class(strategy), params, risk, analyst))


def _index_before(md, locked: str) -> pd.DataFrame:
    return bt_data.index_frame(md, locked)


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
    _check_run(cfg, backtest_run.tri_dates(md), list(_index_before(md, locked).Date.astype(str)), start, end)


def overlay_try_key(strategy: str, overlays: list[str]) -> str:
    """The lifetime try key of the strategy's configs with the overlays applied and no setting changed: a design run by hand."""
    cls, cfg = strategy_class(strategy), backtest_run.load_config(overlays, strategy=strategy)
    return try_key(strategy, *cls.apply_params({}, *app_configs(cfg)), config.load_account(cfg)[1])


class SwingTunable:
    """A strategy's tunable settings, limits and constraints (app/strategy), and their values in its overlaid configs."""

    def space(self, strategy: str) -> tuple[list[dict], list[dict]]:
        return as_plain(*strategy_class(strategy).tunables())

    def defaults(self, strategy: str, overlays: list[str]) -> dict:
        return strategy_class(strategy).read_params(*app_configs(backtest_run.load_config(overlays, strategy=strategy)))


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
        return self.holdout.openings(strategy)


def longest_lookback(analyst: dict) -> int:
    """The longest look-back in sessions of an analyst config: a strategy's lookback plus selector.momentumSkipDays, its trend MA,
    selector.volAdjustDays, and the regime's slow MA and momentum days."""
    sel, regime = analyst["selector"], analyst["regime"]
    per_bucket = [s for buckets in analyst["strategies"].values() for s in buckets.values()]
    return int(max([s["lookback"] + sel.get("momentumSkipDays", 0) for s in per_bucket] + [s["stock_trend_ma"] for s in per_bucket]
                   + [sel.get("volAdjustDays", 0), regime["smaSlow"], regime["momentumDays"]]))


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


class SwingEvaluator:
    """Runs one try of `strategy` on the backtest engine with the overlays applied: the market data store is opened and the
    point-in-time data loaded once, when the evaluator is built, and every try reuses them."""

    def __init__(self, strategy: str, overlays: list[str], md=None):
        self.strategy, self.overlays = strategy, list(overlays)
        self.cls = strategy_class(strategy)
        self.cfg = backtest_run.load_config(self.overlays, strategy=strategy)
        self.risk, self.analyst = app_configs(self.cfg)
        self.md = md or bt_data.open_market()
        guard = SwingGuard(self.overlays, self.md)
        self.locked, self.openings = guard.first_locked_day(), guard.openings(strategy)
        self.data = bt_data.load_pit(self.md, self.cfg, self.locked)  # adjusted as of the day before the holdout start
        self.index_dates = [d for d in self.data.index.Date.astype(str) if d < self.locked]
        self.tri = backtest_run.tri_dates(self.md)

    def _plan(self, cfg: dict, start: str, end: str) -> backtest_run.Plan:
        """backtest.run.validate's checks for a locked run (the run sections, the stored TRI covering the span), without pinning."""
        _check_run(cfg, self.tri, self.index_dates, start, end)
        return backtest_run.Plan(cfg, start, end, self.locked, label=f"hpo {self.strategy}", prior_openings=self.openings)

    def evaluate(self, params: dict, start: str, end: str) -> TrialResult:
        if end >= self.locked:
            raise ValueError(f"the end {end} is on or after the holdout start {self.locked}: the HPO engine never reads the holdout")
        risk, analyst = apply_owned(self.cls, params, self.risk, self.analyst)
        cfg = copy.deepcopy(self.cfg)
        cfg["overrides"] = deep_merge(cfg["overrides"], changed_overrides(self.risk, self.analyst, risk, analyst))
        kept: list = []
        with contextlib.redirect_stdout(io.StringIO()):  # the engine's progress lines; the HPO runner reports its own
            result = backtest_run.simulate(self._plan(cfg, start, end), kept, data=self.data, md=self.md)
        curves = result["curves"]
        curve = pd.Series(curves["navPostTax"], index=pd.Index(curves["dates"], name="date"), dtype=float)
        return TrialResult(returns=curve.pct_change().iloc[1:], metrics=_metrics(result, curve, kept[0][0].nav), trades=len(result["trades"]),
                           try_key=try_key(self.strategy, risk, analyst, result["manifest"]["account"]["sha256"]),
                           lookback_sessions=max(longest_lookback(analyst), int(analyst["regime"]["minRows"])),
                           manifest=result["manifest"])


@dataclass(frozen=True)
class SwingFactory:
    """Builds a SwingEvaluator in a spawn worker (one native thread per worker, as backtest/workers.py asks); pickles."""

    strategy: str
    overlays: tuple[str, ...]

    def __call__(self) -> SwingEvaluator:
        workers.init_worker()
        return SwingEvaluator(self.strategy, list(self.overlays))


def in_sample_start(strategy: str, cfg: dict, locked: str, space, md=None) -> str:
    """The study's first day (spec call 12): the first known regime of the index before the holdout start `locked`, with the
    backtest config cfg and every setting of `space` that needs more history the higher it is (HISTORY_LEAVES) at its high
    limit, and no earlier than the day the index first holds regime.minRows rows. Every try then starts on the same day."""
    cls = strategy_class(strategy)
    by_key = {p.key: p for p in cls.tunables()[0]}
    highs = {p.name: p.high for p in space.params if any(path.rsplit(".", 1)[-1] in HISTORY_LEAVES for path in by_key[p.name].paths)}
    _, analyst = cls.apply_params(highs, *app_configs(cfg))
    index = _index_before(md or bt_data.open_market(), locked)
    first = backtest_run.first_known_regime(index, analyst)
    rows = analyst["regime"]["minRows"]
    if len(index) < rows:
        raise ValueError(f"{strategy}: the index holds {len(index)} sessions before the holdout, fewer than regime.minRows {rows}")
    return max(first, str(index.Date.iloc[rows - 1]))


def check_overlays(strategy: str, overlays: list[str]) -> None:
    """Spec call 8: ValueError when with the overlays applied the configs are invalid, a tunable setting can't be read, is
    outside its limits or off its step grid, a constraint between them doesn't hold, the strategy's fixed settings (its
    class's check_fixed, when it has one) don't hold, or the overlays change where the holdout is (evaluation.holdoutFile or
    evaluation.holdoutDays, refused by backtest.run.load_config) or what its holdout entry is called (strategy.label). An overlay may set a tuned setting: that
    value is the study's starting point, and each try writes its own value over it. An unknown tuned setting is refused by
    the study's space (study_spaces)."""
    cls = strategy_class(strategy)
    params, constraints = cls.tunables()
    cfg = backtest_run.load_config(overlays, strategy=strategy)  # refuses an overlay that moves the holdout
    if config.strategy_label(cfg) != strategy:  # the backtest keys holdout openings by the label, the HPO by the name
        raise ValueError(f"{strategy}: the overlays set strategy.label {config.strategy_label(cfg)!r}; a study's holdout entry is its strategy name")
    check_fixed = getattr(cls, "check_fixed", None)  # a design's settings it doesn't tune (simple's monthly rebalance)
    if check_fixed is not None:
        check_fixed(*app_configs(cfg))
    try:
        values = cls.read_params(*app_configs(cfg))
    except (KeyError, ValueError) as error:
        raise ValueError(f"{strategy}: with the overlays {overlays} a tunable setting can't be read or the config is invalid: {error}") from error
    for p in params:
        if not p.contains(values[p.key]):
            raise ValueError(f"{strategy}: the overlays leave {p.key}={values[p.key]!r} outside its limits {p.low}..{p.high} step {p.step}")
    for c in constraints:
        if not c.holds(values):
            raise ValueError(f"{strategy}: the overlays break the constraint {c} (total {c.total(values):g})")


class SwingEngine:
    """The backtest engine of backtest/run.py over app/strategy, as the CLI uses it."""

    errors = (backtest_run.Refused, HoldoutError)

    def build_setup(self, spec: StudySpec) -> Setup:
        """Refuses overlays that escape the strategy's limits, a space they don't allow, and a stored TRI that doesn't cover
        the in-sample span. With more than one worker, caps this process at one native thread, so the spawn workers it starts
        inherit the cap (backtest/workers.py)."""
        overlays = list(spec.overlays)
        check_overlays(spec.strategy, overlays)
        md = bt_data.open_market()
        tunable, guard = SwingTunable(), SwingGuard(overlays, md)
        cfg, locked = backtest_run.load_config(overlays, strategy=spec.strategy), guard.first_locked_day()
        limits, _ = study_spaces(spec, tunable)  # refuses a box outside the limits
        start = in_sample_start(spec.strategy, cfg, locked, limits, md)  # the limits: plateau neighbours may step outside the box
        check_span(cfg, locked, start, in_sample_end(start, locked), md)
        if spec.workers > 1:
            workers.limit_threads()
        fingerprint = config_fingerprint(cfg, in_sample_inputs(spec.strategy, cfg, locked, md))
        return Setup(tunable, guard, SwingFactory(spec.strategy, tuple(overlays)), start,
                     lambda params: candidate_overrides(spec.strategy, overlays, params), fingerprint)

    def holdout_command(self, spec: StudySpec, candidate: Path, openings: int) -> str:
        """The backtest command that opens the holdout for the candidate: the study's overlays, then the candidate; a strategy
        already opened is reopened with the study as the reason."""
        overlays = " ".join(f"--overlay {shell_arg(path)}" for path in (*spec.overlays, Path(candidate).as_posix()))
        command = f"uv run --project backtest python -m backtest.run {overlays} --strategy {spec.strategy} --open-holdout"
        return command + (f' --reopen-holdout "hpo study {spec.name}"' if openings else "")

    def seeds(self) -> list[tuple[str, str, str]]:
        """The designs already run by hand on this data: live_rules alone and with each ablation overlay, and simple alone and
        with each of its two variants."""
        ablations = sorted(path.as_posix() for path in Path("backtest/config/ablate").glob("*.json"))
        designs = [("live_rules", ()), *(("live_rules", (path,)) for path in ablations), ("simple", (SIMPLE,)),
                   ("simple", (SIMPLE, "backtest/config/simple_keep30.json")), ("simple", (SIMPLE, "backtest/config/simple_no_small.json"))]
        return [(strategy, " + ".join(overlays) or "(no overlay)", overlay_try_key(strategy, list(overlays))) for strategy, overlays in designs]


ENGINE = SwingEngine()
