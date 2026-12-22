"""Review point 2, every instrument (ADR 0012): BSE delivery shares merge with the NSE stock, a stock listed only on BSE is valued
at Angel One's last price, intraday trades and contracts are the own part's alone, a contract can be sold short and bought back
oldest first, an expired contract closes at its last price as an estimate the owner corrects, and each segment is charged at
Angel One's published rates."""

import argparse
import json
import math
from pathlib import Path

import pytest

from portfolio import config
from portfolio.core import instruments
from portfolio.core.book import Book
from portfolio.core.charges import Charges, buy_charges
from portfolio.core.events import Event, validate
from portfolio.core.reconcile import close_expired, reconcile_contracts
from portfolio.core.view import view_of
from portfolio.services import exports
from portfolio.services.sync import SyncReport, sync
from tests.portfolio.costs_fixture import COSTS
from tests.portfolio.test_sync import LOG, MON, TUE, FakeBroker, at, hold, tb

SEGMENTS = config.load_config(env={})["segmentCosts"]
COMMON_SEBI = COSTS["sebiPct"]
OPT = "NFO:NIFTY30DEC2623000CE"
FUT = "NFO:NIFTY29SEP26FUT"


def fill(kind: str, key: str, ticker: str, qty: int, price: float, day: str = MON, part: str = "own", source: str = "FILL",
         charges: float = 0.0) -> Event:
    cash = -(qty * price + charges) if kind == "Buy" else qty * price - charges
    return Event("live", part, day, kind, key, {"ticker": ticker, "qty": qty, "price": price, "charges": charges, "cashDelta": cash}, source)


def booked(*events: Event) -> Book:
    b = Book("live", 0.0, keep_log=True)
    for e in events:
        b.apply(e)
        b.close_session()
    return b


def test_tickers_say_what_they_are():
    assert instruments.is_delivery("TATASTEEL") and instruments.can_short(OPT) and instruments.can_short("INTRADAY:TATASTEEL")
    assert instruments.exchange_of(OPT) == "NFO" and instruments.exchange_of("INTRADAY:X") is None and instruments.underlying("INTRADAY:X") == "X"
    assert instruments.segment("NFO", "FUTIDX", "NIFTY29SEP26FUT", False) == "FUT"
    assert instruments.segment("NFO", "", "NIFTY30DEC2623000PE", False) == "OPT"  # no instrument type: the symbol says
    assert instruments.segment("MCX", "OPTFUT", "GOLD", False) == "COM_OPT" and instruments.segment("CDS", "FUTCUR", "USDINR", False) == "CUR_FUT"
    assert instruments.segment("BSE", "", "AAA", True) == "DELIVERY" and instruments.segment("NSE", "", "AAA", False) == "INTRADAY"
    assert instruments.expiry("30DEC2026", "") == instruments.expiry("", "NIFTY30DEC2623000CE") == "2026-12-30"
    assert instruments.expiry("2026-12-30", "") == "2026-12-30" and instruments.expiry("", "WEIRD") == ""
    assert instruments.expired("2026-12-30", "2026-12-30") and not instruments.expired("2026-12-30", "2026-12-29")
    assert not instruments.expired("", "2027-01-01")
    assert not instruments.expired("2026-12-30", "2026-12-30", "MCX:GOLD30DEC26FUT")  # MCX still trades that evening
    assert instruments.expired("2026-12-30", "2026-12-31", "MCX:GOLD30DEC26FUT")
    assert instruments.expiry("", "360ONE26DEC26FUT") == "2026-12-26"  # the first candidate, 60ONE26, is no date


def test_a_contract_sold_with_nothing_held_opens_a_short_and_buys_close_it_oldest_first():
    b = booked(fill("Sell", "S1", FUT, 75, 200.0, MON, charges=7.5), fill("Sell", "S2", FUT, 75, 210.0, TUE, charges=7.5))
    p = b.position(FUT, "own")
    assert (p.qty, p.avg, [lot.lot_id for lot in p.lots]) == (-150, 205.0, ["S1", "S2"])
    b.apply(fill("Buy", "B1", FUT, 100, 190.0, TUE, charges=10.0))
    b.close_session()
    first, second = b.pieces
    assert (first.short, first.sell_key, first.qty, first.sell_price, first.buy_price) == (True, "B1", 75, 200.0, 190.0)
    assert math.isclose(first.pnl, 75 * 10.0 - 75 * (0.1 + 0.1)) and first.closed_day == TUE
    assert (second.qty, second.sell_price) == (25, 210.0)
    assert b.position(FUT, "own").qty == -50
    b.apply(fill("Buy", "B2", FUT, 60, 180.0, TUE))  # 50 close the short, 10 open a long
    b.close_session()
    p = b.position(FUT, "own")
    assert (p.qty, p.avg, p.lots[0].lot_id) == (10, 180.0, "B2")


def test_a_long_contract_sold_past_its_quantity_flips_short():
    b = booked(fill("Buy", "B1", OPT, 50, 100.0), fill("Sell", "S1", OPT, 75, 120.0, TUE))
    assert [(pc.qty, pc.short) for pc in b.pieces] == [(50, False)] and b.position(OPT, "own").qty == -25
    assert b.sell_opened["S1"] == MON


def test_delivery_shares_never_go_short():
    b = booked(fill("Sell", "S1", "AAA", 5, 100.0))
    assert b.position("AAA", "own") is None and "OVERSELL:AAA" in b.flags


def test_an_intraday_sale_then_buyback_realises_its_pnl_without_touching_delivery_lots():
    b = booked(fill("Buy", "D1", "AAA", 10, 50.0))
    b.apply(fill("Sell", "I1", "INTRADAY:AAA", 5, 60.0, TUE))
    b.apply(fill("Buy", "I2", "INTRADAY:AAA", 5, 58.0, TUE))
    b.close_session()
    assert b.position("AAA", "own").qty == 10 and b.position("INTRADAY:AAA", "own") is None
    assert [(pc.ticker, pc.pnl) for pc in b.pieces] == [("INTRADAY:AAA", 10.0)]


def test_a_zero_price_is_only_for_a_contract():
    validate(fill("Sell", "E1", OPT, 75, 0.0))
    with pytest.raises(ValueError, match="price"):
        validate(fill("Sell", "E2", "AAA", 1, 0.0))


def test_a_short_is_valued_below_zero_and_gains_as_the_price_falls():
    b = booked(fill("Sell", "S1", OPT, 75, 100.0))
    h = view_of(b, TUE, {}, broker={OPT: 80.0}).own_holdings()[OPT]
    assert (h.value, h.unrealised, h.priced, h.lots[0].unrealised) == (-6000.0, 1500.0, "broker", 1500.0)
    assert math.isclose(h.unrealised_pct, 0.2)


def test_the_journal_shows_a_short_entered_by_its_sale():
    b = booked(fill("Sell", "S1", OPT, 75, 100.0), fill("Buy", "B1", OPT, 75, 80.0, TUE))
    row, = exports.journal_rows(b, {})
    assert (row["direction"], row["entry_date"], row["entry_price"], row["exit_date"], row["exit_price"], row["net_pl"]) == (
        "short", MON, "100.0000", TUE, "80.0000", "1500.00")


def test_an_expired_contract_closes_at_its_last_price_as_an_estimate_that_can_be_corrected():
    b = booked(fill("Buy", "B1", OPT, 75, 100.0), fill("Sell", "S1", FUT, 75, 200.0))
    expiry = {OPT: MON, FUT: "2026-09-29"}
    events, lines = close_expired(b, expiry, MON, "r", {OPT: 0.05}.get)
    assert [(e.kind, e.get("ticker"), e.get("qty"), e.get("price"), e.source) for e in events] == [("Sell", OPT, 75, 0.05, "ESTIMATED")]
    assert "EXPIRED" in lines[0]
    for e in events:
        b.apply(e)
    b.close_session()
    assert b.position(OPT, "own") is None and events[0].key in b.estimated
    events, _ = close_expired(b, expiry, "2026-09-29", "r", {}.get)  # the short future: bought back, at its cost when no price is known
    assert [(e.kind, e.get("price")) for e in events] == [("Buy", 200.0)]
    b.apply(events[0])
    b.close_session()
    b.apply(Event("live", "own", "2026-09-30", "Correct", "C1", {"target": events[0].key, "price": 190.0, "day": "2026-09-29"}, "MANUAL"))
    short = next(pc for pc in b.pieces if pc.short)
    assert (short.buy_price, short.pnl) == (190.0, 750.0)


def test_contracts_are_reconciled_with_the_brokers_net_positions():
    b = booked(fill("Buy", "B1", OPT, 75, 100.0), fill("Sell", "S1", FUT, 75, 200.0))
    observed = {OPT: (150, "2026-12-30"), FUT: (0, "2026-12-29"), "NFO:BANKNIFTY29SEP26FUT": (-30, "2026-09-29")}
    events, lines = reconcile_contracts(b, observed, {OPT: "2026-12-30", FUT: "2026-12-29"}, MON, "r", {OPT: 110.0}.get)
    assert sorted((e.kind, e.get("ticker"), e.get("qty"), e.get("price")) for e in events) == [
        ("Buy", FUT, 75, 200.0), ("Buy", OPT, 75, 110.0)]  # FUT: no price known, so its average; BANKNIFTY: none either, so not booked
    assert any("CONTRACT_UNPRICED NFO:BANKNIFTY" in line for line in lines)
    expired_one = {FUT: (0, MON), OPT: (75, "2026-12-30")}
    assert reconcile_contracts(b, expired_one, {}, MON, "r", {}.get)[0] == []  # the future expired: close_expired's, not a gap


def test_each_segment_is_charged_at_angel_ones_rates():
    ch = Charges(COSTS, SEGMENTS)
    opt = ch.group_total("SELL", [{"qty": 75, "price": 100.0, "segment": "OPT", "exchange": "NFO", "order_id": "1"}])
    fees = 7500 * (0.000355299 + COSTS["sebiPct"])
    assert math.isclose(opt, 20 + fees + COSTS["gstPct"] * (20 + fees) + 7500 * 0.0015)
    two_orders = ch.group_total("BUY", [{"qty": 75, "price": 100.0, "segment": "FUT", "exchange": "NFO", "order_id": "1"},
                                        {"qty": 75, "price": 100.0, "segment": "FUT", "exchange": "NFO", "order_id": "2"}])
    fees = 15000 * (1.8299e-05 + COMMON_SEBI)
    assert math.isclose(two_orders, 40 + fees + COSTS["gstPct"] * (40 + fees) + 15000 * 2e-05)  # ₹20 an order, stamp on the buy
    bse = ch.group_total("BUY", [{"qty": 10, "price": 100.0, "segment": "DELIVERY", "exchange": "BSE"}])
    assert math.isclose(bse, buy_charges({**COSTS, "nseTxnPct": 3.75e-05}, 1000.0))
    assert ch.group_total("BUY", [{"qty": 10, "price": 100.0}]) == buy_charges(COSTS, 1000.0)  # NSE delivery: the strategy's own model
    with pytest.raises(ValueError, match="segmentCosts"):
        Charges(COSTS).group_total("BUY", [{"qty": 1, "price": 1.0, "segment": "OPT", "exchange": "NFO"}])


def test_segment_rates_are_checked():
    with pytest.raises(ValueError, match="txnPct"):
        config._check_segments({"OPT": {"brokerage": "flat"}})
    with pytest.raises(ValueError, match="brokerage"):
        config._check_segments({"OPT": {"txnPct": {"NFO": 0.0001}}})
    with pytest.raises(ValueError, match="sttSellPct"):
        config._check_segments({"OPT": {"txnPct": {"NFO": 0.0001}, "brokerage": "flat", "sttSellPct": 2}})


class World:
    def __init__(self, tmp: Path):
        from tests.portfolio.test_sync import Env

        self.env = Env(tmp)

    def day(self, day: str, broker: FakeBroker) -> SyncReport:
        report = SyncReport()
        sync(self.env.cfg, at(day), LOG, report, argparse.Namespace(force=False), broker, self.env.market, self.env.store, Charges(COSTS, SEGMENTS))
        return report


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    Path(w.env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price,part\n", encoding="utf-8")
    yield w
    w.env.store.close()


def opt_row(side: str, qty: int, price: float, fid: str, symbol: str = "NIFTY30DEC2623000CE", expiry: str = "30DEC2026") -> dict:
    return {**tb(symbol, side, qty, price, fid), "exchange": "NFO", "producttype": "CARRYFORWARD", "instrumenttype": "OPTIDX",
            "expirydate": expiry}


def test_a_sync_books_bse_shares_intraday_and_contracts_in_their_places(world):
    world.env.intent("AAA", "BUY", 5)
    bse_buy = {**tb("AAA", "BUY", 5, 101.0, "B"), "exchange": "BSE"}  # on the buy list: the strategy's, NSE or BSE
    intraday = [{**tb("CCC-EQ", "BUY", 4, 40.0, "I1"), "producttype": "INTRADAY"}, {**tb("CCC-EQ", "SELL", 4, 41.0, "I2"), "producttype": "INTRADAY"}]
    broker = FakeBroker(tradebook=[bse_buy, *intraday, opt_row("SELL", 75, 120.0, "O1")],
                        holdings=[hold("AAA-EQ", 5, 101.0), {**hold("SMALLBSE", 3, 9.0, ltp=9.5), "exchange": "BSE"}],
                        positions=[{"tradingsymbol": "NIFTY30DEC2623000CE", "exchange": "NFO", "producttype": "CARRYFORWARD", "netqty": "-75",
                                    "ltp": "118", "expirydate": "30DEC2026"}])
    report = world.day(MON, broker)
    b = world.env.book()
    assert b.position("AAA", "strategy").qty == 5 and b.position("AAA", "own") is None
    assert b.position("INTRADAY:CCC", "own") is None and [pc.ticker for pc in b.pieces] == ["INTRADAY:CCC"]
    assert b.position(OPT, "own").qty == -75 and b.position(OPT, "strategy") is None
    assert b.position("SMALLBSE", "own").qty == 3  # first sync: a BSE-only holding is seeded UNKNOWN like any other
    sold = next(e for e in world.env.store.events("live") if e[1].key == "FILL-2026-09-21-O1")[1]
    assert (sold.get("segment"), sold.get("exchange"), sold.get("expiry")) == ("OPT", "NFO", "2026-12-30")
    assert sold.get("charges") > 20
    assert not any(line.startswith("CONTRACT_GAP") for line in report.lines), report.lines
    rows = {r[1]: r for r in world.env.export("holdings.csv")[1:]}
    assert rows["SMALLBSE"][-1] == "broker" and rows["SMALLBSE"][6] == "9.50"  # the store has no BSE-only stock: Angel One's price
    assert rows[OPT][-1] == "broker" and rows[OPT][7] == "-8850.00"


def test_a_sync_closes_an_expired_contract_and_lists_it_for_correction(world):
    world.day(MON, FakeBroker(tradebook=[opt_row("BUY", 75, 10.0, "O1", "NIFTY22SEP2623000CE", "22SEP2026")],
                              positions=[{"tradingsymbol": "NIFTY22SEP2623000CE", "exchange": "NFO", "producttype": "CARRYFORWARD",
                                          "netqty": "75", "ltp": "11", "expirydate": "22SEP2026"}]))
    report = world.day(TUE, FakeBroker(positions=[{"tradingsymbol": "NIFTY22SEP2623000CE", "exchange": "NFO", "producttype": "CARRYFORWARD",
                                                   "netqty": "75", "ltp": "0.05", "expirydate": "22SEP2026"}]))
    b = world.env.book()
    assert b.position("NFO:NIFTY22SEP2623000CE", "own") is None
    assert any(line.startswith("EXPIRED NFO:NIFTY22SEP2623000CE") for line in report.lines)
    assert any("ESTIMATED sales awaiting your correction" in line and "EXP-NFO:NIFTY22SEP2623000CE" in line for line in report.lines)


def test_an_intraday_buy_left_open_was_converted_to_delivery(world):
    broker = FakeBroker(tradebook=[{**tb("CCC-EQ", "BUY", 4, 40.0, "I1"), "producttype": "INTRADAY"}], holdings=[],
                        positions=[{"tradingsymbol": "CCC-EQ", "exchange": "NSE", "producttype": "DELIVERY", "netqty": "4", "avgnetprice": "40"}])
    report = world.day(MON, broker)
    b = world.env.book()
    p = b.position("CCC", "own")
    assert b.position("INTRADAY:CCC", "own") is None and (p.qty, p.avg) == (4, 40.0)
    assert [round(pc.pnl, 9) for pc in b.pieces] == [0.0] and p.lots[0].cps > 0  # the intraday sale realises nothing; the charges stay with the shares
    assert not any(line.startswith(("MISSED", "UNSEEDED")) for line in report.lines), report.lines


def test_the_shipped_segment_rates_name_their_source_and_date():
    packaged = json.loads(Path(config.PACKAGED).read_text(encoding="utf-8"))["segmentCosts"]
    assert "angelone.in" in packaged["_comment"] and packaged["asOf"]
    assert set(packaged) - {"_comment", "asOf"} == {"DELIVERY", "INTRADAY", "FUT", "OPT", "CUR_FUT", "CUR_OPT", "COM_FUT", "COM_OPT"}


def test_an_unpriced_expired_option_closes_at_zero_and_can_be_corrected_to_zero():
    b = booked(fill("Buy", "B1", OPT, 75, 10.0))
    events, _ = close_expired(b, {OPT: MON}, MON, "r", {}.get)
    assert [(e.kind, e.get("price")) for e in events] == [("Sell", 0.0)]
    b.apply(events[0])
    b.close_session()
    b.apply(Event("live", "own", TUE, "Correct", "C0", {"target": events[0].key, "price": 0.0}, "MANUAL"))
    assert b.pieces[-1].sell_price == 0.0 and math.isclose(b.pieces[-1].pnl, -750.0)


def test_a_price_of_zero_corrects_a_contract_only():
    b = booked(fill("Buy", "B1", "AAA", 5, 10.0), fill("Sell", "S1", "AAA", 5, 9.0, TUE, source="ESTIMATED"))
    with pytest.raises(ValueError, match="contract only"):
        b.apply(Event("live", "own", TUE, "Correct", "C0", {"target": "S1", "price": 0.0}, "MANUAL"))


def test_an_estimated_buy_that_opens_a_contract_long_is_corrected_on_its_open_lot():
    b = booked(fill("Buy", "G1", OPT, 75, 110.0, source="ESTIMATED"))
    assert "G1" in b.estimated
    b.apply(Event("live", "own", TUE, "Correct", "C1", {"target": "G1", "price": 100.0}, "MANUAL"))
    p = b.position(OPT, "own")
    assert (p.avg, p.lots[0].price) == (100.0, 100.0)


def test_shares_bought_on_nse_and_sold_on_bse_the_same_day_net_out():
    from portfolio.adapters.angelone import observed_positions

    pos = [{"tradingsymbol": "AAA-EQ", "producttype": "DELIVERY", "netqty": "100", "avgnetprice": "50", "exchange": "NSE"},
           {"tradingsymbol": "AAA", "producttype": "DELIVERY", "netqty": "-40", "avgnetprice": "52", "exchange": "BSE"},
           {"tradingsymbol": "BBB-EQ", "producttype": "DELIVERY", "netqty": "10", "avgnetprice": "5", "exchange": "NSE"},
           {"tradingsymbol": "BBB", "producttype": "DELIVERY", "netqty": "-10", "avgnetprice": "6", "exchange": "BSE"}]
    assert observed_positions([], pos, ["quantity"], ()) == {"AAA": (60, 50.0)}


def test_every_segment_and_exchange_the_reader_makes_has_a_rate():
    ch = Charges(COSTS, SEGMENTS)
    pairs = [("DELIVERY", x) for x in ("NSE", "BSE")] + [("INTRADAY", x) for x in ("NSE", "BSE")]
    pairs += [(seg, x) for seg in ("FUT", "OPT") for x in ("NFO", "BFO")] + [(seg, x) for seg in ("CUR_FUT", "CUR_OPT") for x in instruments.CURRENCY]
    pairs += [(seg, x) for seg in ("COM_FUT", "COM_OPT") for x in instruments.COMMODITY]
    for seg, x in pairs:
        assert ch.group_total("BUY", [{"qty": 1, "price": 100.0, "segment": seg, "exchange": x, "order_id": "1"}]) > 0, (seg, x)
    assert "NSE" not in SEGMENTS["INTRADAY"]["txnPct"]  # NSE equity's rate is the costsFile's, kept in one place


def test_a_conversion_after_a_partial_intraday_sale_realises_nothing(world):
    broker = FakeBroker(tradebook=[{**tb("CCC-EQ", "BUY", 10, 100.0, "I1"), "producttype": "INTRADAY", "orderid": "A"},
                                   {**tb("CCC-EQ", "BUY", 10, 120.0, "I2"), "producttype": "INTRADAY", "orderid": "B"},
                                   {**tb("CCC-EQ", "SELL", 10, 130.0, "I3"), "producttype": "INTRADAY"}],
                        positions=[{"tradingsymbol": "CCC-EQ", "exchange": "NSE", "producttype": "DELIVERY", "netqty": "10", "avgnetprice": "120"}])
    world.day(MON, broker)
    b = world.env.book()
    conversion = [pc for pc in b.pieces if pc.sell_key.startswith("CONV-")]
    assert len(conversion) == 1 and abs(conversion[0].pnl) < 1e-9
    assert b.position("CCC", "own").avg == 120.0  # the lot still open, not the day's average of 110


def test_a_commodity_position_keeps_the_sync_partial_until_its_evening_close(world):
    row = {**tb("GOLD30DEC26FUT", "BUY", 1, 70000.0, "M1"), "exchange": "MCX", "producttype": "CARRYFORWARD", "instrumenttype": "FUTCOM",
           "expirydate": "30DEC2026"}
    report = world.day(MON, FakeBroker(tradebook=[row], positions=[{"tradingsymbol": "GOLD30DEC26FUT", "exchange": "MCX",
                                                                    "producttype": "CARRYFORWARD", "netqty": "1", "ltp": "70100"}]))
    assert report.partial and any(line.startswith("EVENING SESSION open on MCX") for line in report.lines)
    assert any(line.startswith("CHECK_UNITS MCX:GOLD30DEC26FUT") for line in report.lines)


def test_nse_delivery_fills_keep_their_payload_as_before(world):
    world.env.intent("AAA", "BUY", 5)
    world.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 5, 101.0, "N")], holdings=[hold("AAA-EQ", 5, 101.0)]))
    e = next(e for _, e in world.env.store.events("live") if e.key == "FILL-2026-09-21-N")
    assert not {"exchange", "segment", "expiry"} & set(e.payload)


def test_contracts_and_intraday_trades_never_enter_the_strategy_part_by_hand(tmp_path):
    from portfolio.services import inputs

    seed = tmp_path / "seed.csv"
    seed.write_text(f"ticker,qty,entry_date,entry_price,part\n{OPT},75,2026-09-01,10\n", encoding="utf-8")
    with pytest.raises(ValueError, match="only your own part"):
        inputs.read_seed(seed)
    moves = tmp_path / "moves.csv"
    moves.write_text(f"date,ticker,qty,to\n{MON},{OPT},75,strategy\n", encoding="utf-8")
    with pytest.raises(ValueError, match="can't move"):
        inputs.read_moves(moves, booked(fill("Buy", "B1", OPT, 75, 10.0)), lambda t, d: 1.0, {}, MON)
