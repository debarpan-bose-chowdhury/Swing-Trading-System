"""The Evaluator's API: the one way other layers ask for figures, the tax estimate, the backtest verdict and the overfitting checks.

The Evaluator owns the statistics, the rolling windows, the pass rule, the tax maths and the post-tax curve (Deba, 28 Dec 2026).
It reads only its own config (evaluator/config.json, overlay EVALUATOR_CONFIG) and asks the portfolio (portfolio.api) for the lot
facts: the FIFO pieces, the holding-period rule and the delivery STT rate. It writes nothing: the Engine writes the stats and tax
files, the backtest its report. Every function takes `cfg` (settings()) so a caller that already read it doesn't read it again.
"""

from collections.abc import Callable, Mapping
from datetime import date

import pandas as pd

from evaluator import config
from evaluator.adapters import portfolio
from evaluator.core import metrics as _metrics
from evaluator.core import stats as _stats
from evaluator.core import tax as _tax
from evaluator.core import verdict as _verdict
from evaluator.core.overfitting import CHECK_LABELS, Gate, GateResult  # noqa: F401 - public: what overfitting() judges with
from evaluator.core.tax import fy  # noqa: F401 - public: the financial year of a date

VS_BENCH_KEYS = _metrics.VS_BENCH_KEYS

__all__ = ["CHECK_LABELS", "VS_BENCH_KEYS", "Gate", "GateResult", "fy", "metrics", "overfitting",
           "per_year", "post_tax_curve", "settings", "stress", "tax_by_year", "tax_estimate", "verdict", "versus_taxed_benchmark",
           "weekly_stats", "windows"]


def settings(env: Mapping[str, str] | None = None) -> dict:
    """The checked settings (evaluator/config.json with EVALUATOR_CONFIG's blocks in place of its own)."""
    return config.load(env)


def _cfg(cfg: Mapping | None) -> Mapping:
    return cfg if cfg is not None else settings()


def metrics(nav, bench: pd.Series | None, trades: pd.DataFrame | None = None, *, capital: float | None = None,
            cfg: Mapping | None = None) -> dict:
    """Every run metric of a NAV (series or the loop's frame) against benchmark closes, with the round trips of `trades` (fills) when
    given; the risk-free rate and days per year from the evaluator block (see evaluator.core.metrics for the conventions)."""
    ev = _cfg(cfg)["evaluator"]
    pieces = portfolio.pieces(trades) if trades is not None else None
    return _metrics.metrics(nav, bench, ev["riskFreeRatePct"], trades, days=ev["tradingDaysPerYear"], capital=capital, pieces=pieces)


def per_year(nav) -> dict[str, float]:
    """Each calendar year's return of a NAV (series or frame)."""
    return _metrics.per_year(nav)


def stress(nav: pd.DataFrame, spans: dict) -> dict:
    """The strategy against its benchmark in each named stress span (name -> [[start, end], ...])."""
    return _metrics.stress(nav, spans)


def tax_by_year(fills: pd.DataFrame, *, stt_pct: float | None = None, cfg: Mapping | None = None) -> dict[str, dict]:
    """{financial year: tax report} of a fill list, on the dated schedule, STT added back (stt_pct default: the portfolio's cost
    model)."""
    stt = portfolio.stt_pct() if stt_pct is None else stt_pct
    return _tax.assess(portfolio.pieces(fills), _cfg(cfg)["tax"]["schedule"], stt)


def post_tax_curve(nav: pd.DataFrame, taxes: dict[str, dict]) -> pd.Series:
    """The NAV (date, nav) less each year's tax, taken on its financial year's last simulated day."""
    return _tax.post_tax_curve(nav, taxes)


def windows(post_tax: pd.Series, bench_curve: pd.Series, cfg: Mapping | None = None) -> pd.DataFrame:
    """The rolling windows (pass.windowYears stepped pass.stepYears) of a post-tax curve against the taxed benchmark."""
    c = _cfg(cfg)
    return _verdict.windows(post_tax, bench_curve, c["tax"]["schedule"], c["pass"]["windowYears"], c["pass"]["stepYears"],
                            days=c["evaluator"]["tradingDaysPerYear"], is_long=portfolio.is_long)


def versus_taxed_benchmark(curve: pd.Series, bench_curve: pd.Series, cfg: Mapping | None = None) -> dict:
    """{cagr, benchCagr, excess} of a post-tax curve (two values or more, indexed by ISO date) against a taxed buy-and-hold of the
    benchmark bought with the curve's first value and sold on its last day: the holdout's figures, by the windows' own rule."""
    c = _cfg(cfg)
    return _verdict.versus(curve, bench_curve, c["tax"]["schedule"], days=c["evaluator"]["tradingDaysPerYear"], is_long=portfolio.is_long)


def verdict(windows_df: pd.DataFrame, holdout_excess: float | None, cfg: Mapping | None = None) -> dict:
    """Pass or fail: at least pass.windowPassShare of the windows won AND the holdout beaten (None: not opened)."""
    return _verdict.verdict(windows_df, holdout_excess, _cfg(cfg)["pass"]["windowPassShare"])


def overfitting(cfg: Mapping | None = None) -> Gate:
    """The gate of the four overfitting checks, with the limits of the overfitting block; Gate.judge runs them."""
    of = _cfg(cfg)["overfitting"]
    return Gate(of["pboMax"], of["deflatedSharpeMin"], of["retentionMin"], of["plateauMin"])


def weekly_stats(asof: str, actual: pd.DataFrame, shadow: pd.DataFrame, journal: pd.DataFrame, fills: pd.DataFrame,
                 positions: pd.DataFrame, files: list[tuple[str, dict]], shadow_files: list[dict],
                 add_sessions: Callable[[date, int], date], bench: pd.Series, cfg: Mapping | None = None) -> dict:
    """The live weekly stats report. actual, shadow: the record's NAV histories; bench: the benchmark's total return index closes by
    ISO date (the Engine reads evaluator.benchmark's TRI from the store), in place of the record's price-index bench_close."""
    actual = actual.assign(bench_close=actual.date.map(bench).astype(float))
    return _stats.build(_cfg(cfg)["evaluator"], asof, actual, shadow, journal, fills, positions, files, shadow_files, add_sessions)


def tax_estimate(journal: pd.DataFrame, navs: pd.DataFrame, open_positions: list[dict], asof: str, *, stt_pct: float | None = None,
                 cfg: Mapping | None = None) -> dict[str, dict]:
    """The live tax estimate: {fy: report} from the record's realised lot pieces, on the dated schedule, STT added back."""
    stt = portfolio.stt_pct() if stt_pct is None else stt_pct
    return _tax.estimate(journal, _cfg(cfg)["tax"]["schedule"], navs, open_positions, asof, stt_pct=stt, is_long=portfolio.is_long,
                         anniversary=portfolio.anniversary)
