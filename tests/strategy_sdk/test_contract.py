"""strategy_sdk.contract.check_market_port: a port that keeps every MarketPort rule passes; each broken rule is named."""

import pandas as pd
import pytest

from strategy_sdk.contract import ContractBroken, check_market_port
from strategy_sdk.core.errors import LookaheadRefused

DAYS = ["2026-09-21", "2026-09-22", "2026-09-23"]


class Port:
    """A small port over two stocks and one index that keeps every rule; tests break one at a time."""

    def __init__(self, **broken):
        self.broken = broken

    def _cut(self, end):
        if end > DAYS[-1] and not self.broken.get("lookahead"):
            raise LookaheadRefused(f"after {DAYS[-1]}")

    def panel(self, field_name, tickers, start, end):
        self._cut(end)
        days = [d for d in DAYS if (start is None or d >= start) and d <= end]
        if self.broken.get("descending"):
            days = days[::-1]
        out = pd.DataFrame({t: [1.0] * len(days) for t in tickers}, index=pd.Index(days, dtype=object))
        return out.astype(int) if self.broken.get("ints") else out

    def bars(self, ticker, start, end):
        self._cut(end)
        cols = ["open", "high", "low", "close", "adj_close", "volume"] if not self.broken.get("columns") else ["close"]
        if ticker == "NONE":
            return pd.DataFrame(columns=cols)
        return pd.DataFrame({c: [1.0] * len(DAYS) for c in cols}, index=pd.Index(DAYS, dtype=object))

    def index_closes(self, name, start, end):
        self._cut(end)
        return pd.Series([100.0, 101.0, float("nan") if self.broken.get("nan") else 102.0], index=pd.Index(DAYS, dtype=object))

    def universe(self, kind, rules, day):
        return {"LargeCap": ["A"]}

    def symbols(self):
        return {"A", "NONE"}

    def first_day(self):
        return "2026-09-22" if self.broken.get("first") else DAYS[0]


def check(port):
    check_market_port(port, DAYS[-1], ["A", "NONE"], "NIFTY 50", "cap_buckets")


def test_a_port_that_keeps_every_rule_passes():
    check(Port())


@pytest.mark.parametrize("broken, rule", [("lookahead", "not refused"), ("descending", "not ascending"), ("ints", "not float"),
                                          ("columns", "columns are not"), ("nan", "not a finite"), ("first", "first_day")])
def test_each_broken_rule_is_named(broken, rule):
    with pytest.raises(ContractBroken, match=rule):
        check(Port(**{broken: True}))


def test_a_late_read_refused_with_another_error_is_a_broken_rule():
    class Wrong(Port):
        def _cut(self, end):
            if end > DAYS[-1]:
                raise KeyError(end)

    with pytest.raises(ContractBroken, match="KeyError, not LookaheadRefused"):
        check(Wrong())
