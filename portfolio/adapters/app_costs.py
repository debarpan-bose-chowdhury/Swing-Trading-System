"""The app's cost model (app.analyst.costs) as the portfolio's charge model: the only module here that imports it.

Angel One charges per order and scrip, not per fill: a sale filled in three tradebook rows pays one brokerage minimum and one
DP charge. So the charges of a (ticker, day, side) group come from the model on the group's whole value, as the old
`app.risk.nav.fill_cash` did, and are split across its rows in proportion to value, the last row taking the remainder so the
rows add up to the group's charge exactly.
"""

from collections.abc import Mapping, Sequence

from app.analyst import costs


class AppCharges:
    def __init__(self, cost_cfg: Mapping):
        """cost_cfg: the "costs" block of the app's analyst.json."""
        self.c = cost_cfg

    def total(self, side: str, value: float) -> float:
        if side == "BUY":
            return costs.buy_charges(self.c, value)
        if side == "SELL":
            return costs.sell_charges(self.c, value)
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
