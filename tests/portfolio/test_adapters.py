"""The adapters: the readers of Angel One's replies, the charge model's group split and the market data store's actions."""

import math

import pandas as pd
import pytest

from portfolio.adapters.angelone import nse_symbol, observed_contracts, observed_positions, tradebook_rows, unknown_exchanges
from portfolio.adapters.marketdata import StoreActions
from portfolio.core import charges as costs
from portfolio.core.charges import Charges
from portfolio.core.events import validate
from tests.portfolio.costs_fixture import COSTS

DAY = "2026-08-03"


def tb(symbol: str, side: str, qty: int, price: float, fid: str, product: str = "DELIVERY", exchange: str = "NSE") -> dict:
    return {"tradingsymbol": symbol, "producttype": product, "exchange": exchange, "transactiontype": side, "fillprice": str(price),
            "fillsize": str(qty), "fillid": fid, "filltime": "10:15:00", "orderid": "O1"}


def test_series_suffix_matching_handles_hyphenated_symbols():
    assert nse_symbol("TATASTEEL-EQ", ()) == "TATASTEEL"
    assert nse_symbol("BAJAJ-AUTO", {"BAJAJ-AUTO"}) == "BAJAJ-AUTO"
    assert nse_symbol("BAJAJ-AUTO-EQ", {"BAJAJ-AUTO"}) == "BAJAJ-AUTO"


def test_tradebook_keeps_every_instrument_apart():
    """Review point 2: BSE delivery shares are the NSE stock's; intraday trades and contracts get tickers of their own."""
    rows = [tb("AAA-EQ", "BUY", 5, 100.0, "F1"), tb("BBB-EQ", "SELL", 2, 50.0, "F2", product="INTRADAY"),
            tb("AAA", "BUY", 1, 99.0, "F3", exchange="BSE"),
            {**tb("NIFTY30DEC2623000CE", "SELL", 75, 120.5, "F4", product="CARRYFORWARD", exchange="NFO"), "instrumenttype": "OPTIDX",
             "expirydate": "30DEC2026"},
            tb("XYZ", "BUY", 1, 1.0, "F5", exchange="NCDEXX")]
    fills = tradebook_rows(rows, DAY, {"AAA"})
    assert [(f["key"], f["ticker"], f["side"], f["qty"], f["exchange"], f["segment"], f.get("expiry")) for f in fills] == [
        ("FILL-2026-08-03-F1", "AAA", "BUY", 5, "NSE", "DELIVERY", None),
        ("FILL-2026-08-03-F2", "INTRADAY:BBB", "SELL", 2, "NSE", "INTRADAY", None),
        ("FILL-2026-08-03-F3", "AAA", "BUY", 1, "BSE", "DELIVERY", None),
        ("FILL-2026-08-03-F4", "NFO:NIFTY30DEC2623000CE", "SELL", 75, "NFO", "OPT", "2026-12-30")]
    assert fills[0]["fill_time"] == "2026-08-03T10:15:00+05:30"
    assert unknown_exchanges(rows) == ["NCDEXX"]


def test_fill_key_falls_back_to_a_hash_and_is_stable():
    row = tb("AAA-EQ", "BUY", 5, 100.0, "")
    assert tradebook_rows([row], DAY, ())[0]["key"] == tradebook_rows([dict(row)], DAY, ())[0]["key"] != "FILL-2026-08-03-"


def test_unmapped_tradebook_field_fails_naming_it():
    row = tb("AAA-EQ", "BUY", 5, 100.0, "F1")
    del row["fillid"]
    with pytest.raises(ValueError, match="fillid"):
        tradebook_rows([row], DAY, ())


def hold(symbol: str, qty: int, avg: float, t1: int = 0, exchange: str = "NSE") -> dict:
    return {"tradingsymbol": symbol, "exchange": exchange, "quantity": str(qty), "t1quantity": str(t1), "averageprice": str(avg), "ltp": "1",
            "product": "DELIVERY"}


def test_every_nse_and_bse_holding_is_observed():
    got = observed_positions([hold("AAA-EQ", 10, 100.0), hold("ZZZ-EQ", 3, 7.0), hold("BSEONLY", 4, 1.0, exchange="BSE"),
                              hold("FUND", 1, 1.0, exchange="NFO")], [], ["quantity"], ())
    assert got == {"AAA": (10, 100.0), "ZZZ": (3, 7.0), "BSEONLY": (4, 1.0)}


def test_positions_cover_shares_bought_today_that_holdings_do_not_show_yet():
    pos = [{"tradingsymbol": "BBB-EQ", "producttype": "DELIVERY", "netqty": "3", "avgnetprice": "50"},
           {"tradingsymbol": "AAA-EQ", "producttype": "DELIVERY", "netqty": "2", "avgnetprice": "99"},
           {"tradingsymbol": "CCC-EQ", "producttype": "INTRADAY", "netqty": "9", "avgnetprice": "1"}]
    assert observed_positions([hold("AAA-EQ", 10, 100.0)], pos, ["quantity"], ()) == {"AAA": (10, 100.0), "BBB": (3, 50.0)}


def test_observed_quantity_fields_are_configurable_for_the_t1_rule():
    assert observed_positions([hold("AAA-EQ", 10, 100.0, t1=5)], [], ["quantity", "t1quantity"], ()) == {"AAA": (15, 100.0)}


def test_group_charges_split_by_value():
    cfg = COSTS
    rows = [{"qty": 10, "price": 100.0}, {"qty": 5, "price": 100.0}, {"qty": 5, "price": 104.0}]
    shares = Charges(cfg).group("SELL", rows)
    whole = costs.sell_charges(cfg, 2020.0)
    assert math.isclose(sum(shares), whole, abs_tol=1e-12) and shares[-1] == whole - shares[0] - shares[1]
    assert math.isclose(shares[0] / shares[1], 2.0)  # proportional to value
    assert sum(shares) < sum(costs.sell_charges(cfg, r["qty"] * r["price"]) for r in rows)  # one DP charge and one minimum, not three


def test_group_charges_of_one_row_and_of_none():
    cfg = COSTS
    assert Charges(cfg).group("BUY", [{"qty": 3, "price": 10.0}]) == [costs.buy_charges(cfg, 30.0)]
    assert Charges(cfg).group("BUY", []) == []


def test_positions_missing_a_field_fail_naming_it():
    with pytest.raises(ValueError, match="netqty"):
        observed_positions([], [{"tradingsymbol": "A-EQ", "producttype": "DELIVERY"}], ["quantity"], ())


def test_delivery_positions_on_nse_and_bse_add_up_and_contracts_are_apart():
    pos = [{"tradingsymbol": "BBB", "producttype": "DELIVERY", "netqty": "3", "avgnetprice": "50", "exchange": "BSE"},
           {"tradingsymbol": "BBB-EQ", "producttype": "DELIVERY", "netqty": "1", "avgnetprice": "54", "exchange": "NSE"},
           {"tradingsymbol": "NIFTY30DEC26FUT", "producttype": "CARRYFORWARD", "netqty": "-75", "exchange": "NFO", "expirydate": "30DEC2026"}]
    assert observed_positions([], pos, ["quantity"], ()) == {"BBB": (4, 51.0)}
    assert observed_contracts(pos) == {"NFO:NIFTY30DEC26FUT": (-75, "2026-12-30")}


def test_group_charges_refuse_a_bad_side():
    with pytest.raises(ValueError, match="side"):
        Charges(COSTS).group("SET", [{"qty": 1, "price": 1.0}])


class FakeMarketData:
    """AAA's store name is AAA (it was AAA1 before a rename the store links); ZZZ has no bar near its split."""

    ACTIONS = [("AAA", "2026-08-01", "dividend", None, 2.5), ("AAA", "2026-08-03", "split", 5.0, None), ("AAA", "2026-08-03", "dividend", None, 1.0),
               ("BBB", "2026-08-03", "bonus", 2.0, None), ("CCC", "2026-08-02", "dividend", None, 1.0), ("ZZZ", "2026-08-03", "split", 2.0, None)]
    BARS = [("AAA", "2026-08-03", 19.0, 21.0, 20.0), ("BBB", "2026-07-31", 9.0, 11.0, 10.0)]  # BBB: no bar on its ex-date yet

    def actions(self, symbols, start=None, end=None, basis="raw"):
        assert basis == "raw"
        names = {"AAA1": "AAA"}
        asked = [names.get(s, s) for s in symbols]
        df = pd.DataFrame(self.ACTIONS, columns=["symbol", "ex_date", "kind", "ratio", "amount"]).assign(source="nse")
        return df[df.symbol.isin(asked) & (df.ex_date >= start) & (df.ex_date <= end)]

    def bars(self, symbols, start=None, end=None, adjust="splits"):
        assert adjust == "raw"
        df = pd.DataFrame(self.BARS, columns=["symbol", "date", "low", "high", "close"])
        return df[df.symbol.isin(symbols) & (df.date >= start) & (df.date <= end)]


def test_store_actions_to_events():
    events = StoreActions(FakeMarketData()).actions(["BBB", "AAA", "AAA", "ZZZ"], after="2026-08-01", upto="2026-08-03")
    assert [(e.day, e.kind, e.key, dict(e.payload), e.source) for e in events] == [
        ("2026-08-03", "Dividend", "ACT-AAA-2026-08-03-dividend", {"ticker": "AAA", "perShare": 1.0}, "STORE_ACTION"),  # before the split
        ("2026-08-03", "Split", "ACT-AAA-2026-08-03-split", {"ticker": "AAA", "ratio": 5.0, "close": 20.0}, "STORE_ACTION"),
        ("2026-08-03", "Bonus", "ACT-BBB-2026-08-03-bonus", {"ticker": "BBB", "ratio": 2.0, "close": 10.0}, "STORE_ACTION"),  # last close before
        ("2026-08-03", "Split", "ACT-ZZZ-2026-08-03-split", {"ticker": "ZZZ", "ratio": 2.0}, "STORE_ACTION")]  # no close: fraction flagged
    for e in events:
        validate(e)
    divs = StoreActions(FakeMarketData()).actions(["AAA"], after="2026-07-31", upto="2026-08-01")
    assert [(e.kind, dict(e.payload)) for e in divs] == [("Dividend", {"ticker": "AAA", "perShare": 2.5})]
    assert StoreActions(FakeMarketData()).actions([], "2026-08-01", "2026-08-03") == []


def test_store_actions_name_the_ticker_the_book_holds():
    events = StoreActions(FakeMarketData()).actions(["AAA1"], after="2026-08-02", upto="2026-08-03")
    assert {e.get("ticker") for e in events} == {"AAA1"} and events[0].key == "ACT-AAA1-2026-08-03-dividend"


def test_closes_and_day_bar_are_raw():
    s = StoreActions(FakeMarketData())
    assert s.closes(["AAA", "BBB", "ZZZ"], "2026-08-03") == {"AAA": 20.0}
    assert s.day_bar("AAA", "2026-08-03") == (19.0, 21.0, 20.0)
    assert s.day_bar("ZZZ", "2026-08-03") is None


def test_price_range_covers_the_prices_as_traded_and_split_adjusted():
    """A cost from before a 1:5 split may be written as paid (100) or as the broker shows it now (20)."""

    class Md(FakeMarketData):
        def bars(self, symbols, start=None, end=None, adjust="splits"):
            by = {"raw": 1.0, "splits": 0.2}[adjust]
            df = pd.DataFrame([("AAA", "2026-07-30", 95.0 * by, 105.0 * by, 100.0 * by), ("AAA", "2026-08-03", 19.0, 21.0, 20.0)],
                              columns=["symbol", "date", "low", "high", "close"])
            return df[df.symbol.isin(symbols) & (df.date >= start) & (df.date <= end)]

    s = StoreActions(Md())
    assert s.price_range("AAA", "2026-08-01", "2026-08-03") == (19.0, 105.0)
    assert s.trades("AAA", "2026-08-20") and not s.trades("AAA", "2026-10-01")
    assert s.price_range("AAA", "2026-06-01", "2026-08-03") is None  # the store's prices start later: they can't judge that cost


def test_no_market_data_store_or_a_busy_one_is_a_gate(monkeypatch):
    """The sync waits (exit 3) for a store that doesn't exist yet or that the market data update holds; it never guesses prices."""
    import marketdata.api as md_api
    from portfolio.adapters import marketdata as md_adapter
    from portfolio.errors import Gate

    def missing():
        raise FileNotFoundError("C:/MarketData/market.duckdb")

    monkeypatch.setattr(md_api.MarketData, "open", staticmethod(missing))
    with pytest.raises(Gate, match="no market data store yet .*run python -m marketdata backfill first"):
        md_adapter.open_market()
    with pytest.raises(Gate, match="the market data update holds the store: writer busy; the next try reads it"), md_adapter.reading():
        raise md_api.Busy("writer busy")
    with md_adapter.reading():
        pass  # no error: nothing raised


def test_store_closes_and_symbols():
    """The record's prices from the store: a day's raw closes (a stock that didn't trade is left out), the last close on or before
    a day, and the symbols the store knows."""

    class Md(FakeMarketData):
        def instruments(self, kind):
            assert kind == "equity"
            return pd.DataFrame({"symbol": ["AAA", "BBB"]})

    store = StoreActions(Md())
    assert store.closes(["AAA", "BBB", "AAA"], "2026-08-03") == {"AAA": 20.0}
    assert store.closes([], "2026-08-03") == {}
    assert (store.close_on("BBB", "2026-08-03"), store.close_on("CCC", "2026-08-03")) == (10.0, None)
    assert store.symbols() == frozenset({"AAA", "BBB"})


def test_the_command_runs_as_a_module(capsys):
    import runpy
    import sys


    argv = sys.argv
    sys.argv = ["portfolio", "--help"]
    try:
        with pytest.raises(SystemExit) as done:
            runpy.run_module("portfolio", run_name="__main__")
    finally:
        sys.argv = argv
    assert done.value.code == 0 and "sync" in capsys.readouterr().out
