"""The adapters: the readers of Angel One's replies, the charge model's group split and the market data store's actions."""

import math

import pandas as pd
import pytest

from app.analyst import costs
from app.analyst.common import load_config
from portfolio.adapters.angelone import nse_symbol, observed_positions, tradebook_rows
from portfolio.adapters.app_costs import AppCharges
from portfolio.adapters.marketdata import StoreActions
from portfolio.core.events import validate

DAY = "2026-08-03"


def tb(symbol: str, side: str, qty: int, price: float, fid: str, product: str = "DELIVERY", exchange: str = "NSE") -> dict:
    return {"tradingsymbol": symbol, "producttype": product, "exchange": exchange, "transactiontype": side, "fillprice": str(price),
            "fillsize": str(qty), "fillid": fid, "filltime": "10:15:00", "orderid": "O1"}


def test_series_suffix_matching_handles_hyphenated_symbols():
    assert nse_symbol("TATASTEEL-EQ") == "TATASTEEL"
    assert nse_symbol("BAJAJ-AUTO", {"BAJAJ-AUTO"}) == "BAJAJ-AUTO"
    assert nse_symbol("BAJAJ-AUTO-EQ", {"BAJAJ-AUTO"}) == "BAJAJ-AUTO"


def test_tradebook_keeps_nse_delivery_fills_only():
    rows = [tb("AAA-EQ", "BUY", 5, 100.0, "F1"), tb("BBB-EQ", "SELL", 2, 50.0, "F2", product="INTRADAY"), tb("CCC-EQ", "BUY", 1, 9.0, "F3", exchange="BSE")]
    fills = tradebook_rows(rows, DAY)
    assert [(f["key"], f["ticker"], f["side"], f["qty"], f["price"], f["fill_time"]) for f in fills] == [
        ("FILL-2026-08-03-F1", "AAA", "BUY", 5, 100.0, "2026-08-03T10:15:00+05:30")]


def test_fill_key_falls_back_to_a_hash_and_is_stable():
    row = tb("AAA-EQ", "BUY", 5, 100.0, "")
    assert tradebook_rows([row], DAY)[0]["key"] == tradebook_rows([dict(row)], DAY)[0]["key"] != "FILL-2026-08-03-"


def test_unmapped_tradebook_field_fails_naming_it():
    row = tb("AAA-EQ", "BUY", 5, 100.0, "F1")
    del row["fillid"]
    with pytest.raises(ValueError, match="fillid"):
        tradebook_rows([row], DAY)


def hold(symbol: str, qty: int, avg: float, t1: int = 0, exchange: str = "NSE") -> dict:
    return {"tradingsymbol": symbol, "exchange": exchange, "quantity": str(qty), "t1quantity": str(t1), "averageprice": str(avg), "ltp": "1",
            "product": "DELIVERY"}


def test_every_nse_holding_is_observed():
    got = observed_positions([hold("AAA-EQ", 10, 100.0), hold("ZZZ-EQ", 3, 7.0), hold("BSEONLY", 4, 1.0, exchange="BSE")], [], ["quantity"])
    assert got == {"AAA": (10, 100.0), "ZZZ": (3, 7.0)}


def test_positions_cover_shares_bought_today_that_holdings_do_not_show_yet():
    pos = [{"tradingsymbol": "BBB-EQ", "producttype": "DELIVERY", "netqty": "3", "avgnetprice": "50"},
           {"tradingsymbol": "AAA-EQ", "producttype": "DELIVERY", "netqty": "2", "avgnetprice": "99"},
           {"tradingsymbol": "CCC-EQ", "producttype": "INTRADAY", "netqty": "9", "avgnetprice": "1"}]
    assert observed_positions([hold("AAA-EQ", 10, 100.0)], pos, ["quantity"]) == {"AAA": (10, 100.0), "BBB": (3, 50.0)}


def test_observed_quantity_fields_are_configurable_for_the_t1_rule():
    assert observed_positions([hold("AAA-EQ", 10, 100.0, t1=5)], [], ["quantity", "t1quantity"]) == {"AAA": (15, 100.0)}


def test_group_charges_split_by_value():
    cfg = load_config()["costs"]
    rows = [{"qty": 10, "price": 100.0}, {"qty": 5, "price": 100.0}, {"qty": 5, "price": 104.0}]
    shares = AppCharges(cfg).group("SELL", rows)
    whole = costs.sell_charges(cfg, 2020.0)
    assert math.isclose(sum(shares), whole, abs_tol=1e-12) and shares[-1] == whole - shares[0] - shares[1]
    assert math.isclose(shares[0] / shares[1], 2.0)  # proportional to value
    assert sum(shares) < sum(costs.sell_charges(cfg, r["qty"] * r["price"]) for r in rows)  # one DP charge and one minimum, not three


def test_group_charges_refuse_a_bad_side():
    with pytest.raises(ValueError, match="side"):
        AppCharges(load_config()["costs"]).group("SET", [{"qty": 1, "price": 1.0}])


class FakeMarketData:
    def actions(self, symbols, start=None, end=None, basis="raw"):
        assert basis == "raw"
        rows = [("AAA", "2026-08-01", "dividend", None, 2.5), ("AAA", "2026-08-03", "split", 5.0, None), ("BBB", "2026-08-03", "bonus", 2.0, None),
                ("CCC", "2026-08-02", "dividend", None, 1.0)]
        df = pd.DataFrame(rows, columns=["symbol", "ex_date", "kind", "ratio", "amount"]).assign(source="nse")
        return df[df.symbol.isin(symbols) & (df.ex_date >= start) & (df.ex_date <= end)]

    def bars(self, symbols, start=None, end=None, adjust="splits"):
        assert adjust == "raw"
        rows = [("AAA", "2026-08-03", 19.0, 21.0, 20.0), ("BBB", "2026-08-03", 9.0, 11.0, 10.0)]
        df = pd.DataFrame(rows, columns=["symbol", "date", "low", "high", "close"])
        return df[df.symbol.isin(symbols) & (df.date >= start) & (df.date <= end)]


def test_store_actions_to_events():
    events = StoreActions(FakeMarketData()).actions(["BBB", "AAA", "AAA"], after="2026-08-01", upto="2026-08-03")
    assert [(e.day, e.kind, e.key, dict(e.payload), e.source) for e in events] == [
        ("2026-08-03", "Split", "ACT-AAA-2026-08-03-split", {"ticker": "AAA", "ratio": 5.0, "close": 20.0}, "STORE_ACTION"),
        ("2026-08-03", "Bonus", "ACT-BBB-2026-08-03-bonus", {"ticker": "BBB", "ratio": 2.0, "close": 10.0}, "STORE_ACTION")]
    for e in events:
        validate(e)
    divs = StoreActions(FakeMarketData()).actions(["AAA"], after="2026-07-31", upto="2026-08-01")
    assert [(e.kind, dict(e.payload)) for e in divs] == [("Dividend", {"ticker": "AAA", "perShare": 2.5})]
    assert StoreActions(FakeMarketData()).actions([], "2026-08-01", "2026-08-03") == []


def test_closes_and_day_bar_are_raw():
    s = StoreActions(FakeMarketData())
    assert s.closes(["AAA", "BBB", "ZZZ"], "2026-08-03") == {"AAA": 20.0, "BBB": 10.0}
    assert s.day_bar("AAA", "2026-08-03") == (19.0, 21.0, 20.0)
    assert s.day_bar("ZZZ", "2026-08-03") is None
