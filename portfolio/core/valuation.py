"""Valuation: positions at a close, NAV, the time-weighted return index and the NAV-jump warning.

twr = previous twr x (nav - flow) / previous nav, flows treated as arriving at the day's end, so a deposit never looks like a
gain and a withdrawal never like a loss. A daily NAV move above JUMP with no flow is a NAV_JUMP warning (a corporate action
seen by one side before the other is the usual cause); it never blocks anything.
"""

from collections.abc import Iterable, Mapping

JUMP = 0.15


def nav_row(asof: str, positions_value: float, cash: float, flow: float, prev: Mapping | None) -> tuple[dict, bool]:
    """(row without bench/regime/rung, NAV_JUMP). prev is the previous row (a mapping or a pandas row with nav and twr_index);
    the arithmetic and rounding are the old live stage's nav_row's, bit for bit. From a value of zero or less (all the
    money was taken out) there is no return to measure, so the index carries on from where it was."""
    nav = positions_value + cash
    twr = 1.0 if prev is None else float(prev["twr_index"])
    if prev is not None and prev["nav"] > 0:
        twr = twr * (nav - flow) / prev["nav"]
    jump = prev is not None and prev["nav"] > 0 and flow == 0 and abs(nav / prev["nav"] - 1) > JUMP + 1e-12  # a move of exactly JUMP is not above it
    return {"date": asof, "positions_value": round(positions_value, 2), "cash": round(cash, 2), "nav": round(nav, 2),
            "flow": round(flow, 2), "twr_index": round(twr, 10)}, bool(jump)


def flow_between(flows: Iterable[tuple[str, float]], after: str, upto: str) -> float:
    """External flows (the book's (day, amount) list) dated in (after, upto]."""
    return float(sum(a for d, a in flows if after < d <= upto))


def positions_value(qty_by_ticker: Mapping[str, int], closes: Mapping[str, float], fallback: Mapping[str, float]) -> tuple[float, list[str]]:
    """Sum of qty x close; a ticker without a close is valued at its fallback price (its last known close or its cost) and named."""
    total, missing = 0.0, []
    for t, q in qty_by_ticker.items():
        c = closes.get(t)
        if c is None:
            missing.append(t)
            c = fallback.get(t, 0.0)
        total += q * c
    return total, missing
