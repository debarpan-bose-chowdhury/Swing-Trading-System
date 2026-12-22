"""Angel One's delivery charges as the portfolio's charge model, from the rates in the costs block of the file the config's
costsFile names (app/config/analyst.json: one place for the rates). The formula is a copy of app.analyst.costs (the portfolio
imports nothing from app/, ADR 0011); tests/app/test_conventions.py checks that both give the same charges.

Angel One charges per order and scrip, not per fill: a sale filled in three tradebook rows pays one brokerage minimum and one
DP charge. So the charges of a (ticker, day, side) group come from the model on the group's whole value, as the old
risk run's own cash used to, and are split across its rows in proportion to value, the last row taking the remainder so the
rows add up to the group's charge exactly.
"""

from collections.abc import Mapping, Sequence


def _side(c: Mapping, n: float, buy: bool) -> float:
    """Exchange charges for one executed order of notional n, plus GST (DP is added by the caller)."""
    b = c["brokerage"]
    brokerage = max(min(b["flatInr"], b["pct"] * n), b["minInr"])
    exchange = n * (c["nseTxnPct"] + c["sebiPct"] + c["ipftPct"])
    return brokerage + exchange + c["gstPct"] * (brokerage + exchange) + n * c["sttPct"] + (n * c["stampBuyPct"] if buy else 0.0)


def buy_charges(c: Mapping, n: float) -> float:
    return _side(c, n, True)


def sell_charges(c: Mapping, n: float) -> float:
    """Sell side including the DP charge (one sell per scrip per day)."""
    return _side(c, n, False) + c["dpSellInr"] * (1 + c["dpGstPct"])


class Charges:
    def __init__(self, cost_cfg: Mapping):
        """cost_cfg: the "costs" block of the costsFile."""
        self.c = cost_cfg

    def total(self, side: str, value: float) -> float:
        if side == "BUY":
            return buy_charges(self.c, value)
        if side == "SELL":
            return sell_charges(self.c, value)
        raise ValueError(f"side {side!r}: expected BUY or SELL")

    def group(self, side: str, rows: Sequence[Mapping]) -> list[float]:
        """The charges of each row (qty, price) of one (ticker, day, side) group, in order."""
        values = [int(r["qty"]) * float(r["price"]) for r in rows]
        if not values:
            return []
        whole = sum(values)
        total = self.total(side, whole)
        shares = [total * v / whole for v in values[:-1]] if whole > 0 else [0.0] * (len(values) - 1)
        return [*shares, total - sum(shares)]
