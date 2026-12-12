"""Strategy layer: how the eligible names of one bucket are ordered. Swap or add a strategy here and name it in selector.rankers.

A ranker takes the eligible candidates (columns momentum, price, trendMa, rankBy; index ticker), their price history (date x ticker
AdjClose) and the selector config. It returns the candidates best first, with a "score" column when it scores them, and the number
of candidates it could not score. Data checks, liquidity and the trend/momentum gate stay in selector.py; sizing stays in the Risk Manager.
"""

from collections.abc import Callable

import pandas as pd

BEAR_WINDOWS = {"shortDays": 20, "longDays": 63, "hitDays": 20, "volDays": 20, "ddDays": 63}  # selector.bearScore.windows defaults
BEAR_ROW_BUFFER = 7  # rows kept beyond the longest BEAR window (70 rows with the defaults)
BEAR_OPTIONS = ("windows", "confirmThreshold")  # bearScore keys that are not score weights
DEFAULT_RANKERS = {"BEAR": "bearComposite"}  # selector.rankers: regime -> ranker; a regime not named here uses "momentum"


def bear_windows(bear: dict) -> dict:
    """The BEAR score windows in trading days; a missing key keeps its default."""
    return {**BEAR_WINDOWS, **bear.get("windows", {})}


def bear_rows(bear: dict) -> int:
    """Rows of history the BEAR composite needs per ticker: the longest window plus a buffer (70 by default)."""
    return max(bear_windows(bear).values()) + BEAR_ROW_BUFFER


def momentum(frame: pd.DataFrame, hist: pd.DataFrame, sel: dict) -> tuple[pd.DataFrame, int]:
    """By rankBy (momentum, or momentum per unit of volatility when selector.volAdjustDays is set), ties by ticker."""
    ordered = frame.rename_axis("ticker").reset_index().sort_values(["rankBy", "ticker"], ascending=[False, True]).set_index("ticker")
    return (ordered.assign(score=ordered.rankBy) if sel.get("volAdjustDays", 0) else ordered), 0


def bear_composite(frame: pd.DataFrame, hist: pd.DataFrame, sel: dict) -> tuple[pd.DataFrame, int]:
    """Composite defensive score (selector.bearScore weights), momentum-confirmed names ahead of the rest. A name without the
    full history (70 rows with the default windows) is left out and counted."""
    bear = sel["bearScore"]
    w, weights, rows = bear_windows(bear), {k: v for k, v in bear.items() if k not in BEAR_OPTIONS}, bear_rows(bear)
    p = hist[frame.index].tail(rows)
    if len(p) < rows:
        return frame.iloc[:0], len(frame)
    scorable = p.columns[p.notna().all()]
    p = p[scorable]
    last = p.iloc[-1]
    short, long = last / p.iloc[-1 - w["shortDays"]] - 1, last / p.iloc[-1 - w["longDays"]] - 1
    ret = p.pct_change()
    score = (
        weights["mom20"] * short + weights["mom63"] * long + weights["hit20"] * (ret.iloc[-w["hitDays"]:] > 0).mean()
        + weights["vol20"] * ret.iloc[-w["volDays"]:].std(ddof=0) + weights["dd63"] * (last / p.iloc[-1 - w["ddDays"]:].max() - 1)
    )
    confirm = bear.get("confirmThreshold", 0.0)
    order = pd.DataFrame({"score": score, "tier": ((short > confirm) & (long > confirm)).map({True: 0, False: 1})})
    order = order.rename_axis("ticker").reset_index().sort_values(["tier", "score", "ticker"], ascending=[True, False, True])
    order = order.set_index("ticker").score
    return frame.loc[order.index].assign(score=order), len(frame) - len(scorable)


RANKERS: dict[str, Callable[[pd.DataFrame, pd.DataFrame, dict], tuple[pd.DataFrame, int]]] = {
    "momentum": momentum,
    "bearComposite": bear_composite,
}


def ranker_for(regime: str, sel: dict) -> str:
    """The ranker named for this regime in selector.rankers (default: bearComposite in BEAR, momentum otherwise)."""
    return {**DEFAULT_RANKERS, **sel.get("rankers", {})}.get(regime, "momentum")
