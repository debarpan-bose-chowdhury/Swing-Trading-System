"""The QA pass's findings on the sync and the broker readers (PR 37 comments, items 1-18), each as the scenario QA saw: a fake
broker and a fake market data store on a real SQLite record in a temporary home."""

import argparse
import json
import math
from collections import deque
from datetime import date, datetime
from pathlib import Path

import pytest

from portfolio.adapters import angelone
from portfolio.adapters.angelone import AngelOne, BrokerError, LoginFailed, last_prices, observed_contracts, observed_positions, tradebook_rows
from portfolio.core import lots as lotmod
from portfolio.core.charges import Charges
from portfolio.core.lots import Lot
from portfolio.services import inputs
from portfolio.services.sync import SyncReport, sync
from tests.portfolio.costs_fixture import COSTS
from tests.portfolio.test_instruments import SEGMENTS
from tests.portfolio.test_sync import LOG, MON, TUE, Env, FakeBroker, hold, tb

KNOWN = frozenset({"AAA", "BBB"})


class World:
    def __init__(self, tmp: Path):
        self.env = Env(tmp)
        Path(self.env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price,part\n", encoding="utf-8")

    def sync(self, when: str, broker: FakeBroker, force: bool = False) -> SyncReport:
        """when: an ISO time with its offset (IST unless it says otherwise)."""
        report = SyncReport()
        sync(self.env.cfg, datetime.fromisoformat(when), LOG, report, argparse.Namespace(force=force), broker, self.env.market,
             self.env.store, Charges(COSTS, SEGMENTS))
        return report

    def runs(self) -> list[tuple[str, str]]:
        return [(r.summary.get("day"), r.status) for r in self.env.store.runs("sync")]

    def fills(self) -> dict[str, dict]:
        return {e.key: e.payload for _, e in self.env.store.events("live") if e.source == "FILL"}


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.env.store.close()


def gold(qty: int, price: float, fid: str, when: str) -> dict:
    return {**tb("GOLD30DEC26FUT", "BUY", qty, price, fid), "exchange": "MCX", "producttype": "CARRYFORWARD", "instrumenttype": "FUTCOM",
            "expirydate": "30DEC2026", "filltime": when}


def gold_position(qty: int) -> dict:
    return {"tradingsymbol": "GOLD30DEC26FUT", "exchange": "MCX", "producttype": "CARRYFORWARD", "netqty": str(qty), "ltp": "70100"}


# --- 18: a second sync the same day after another fill of the same stock and side -------------------------------------------
def test_an_evening_retry_books_a_second_commodity_fill_of_the_same_contract(world):
    first = gold(1, 70000.0, "M1", "10:15:00")
    r1 = world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[first], positions=[gold_position(1)]))
    assert r1.partial  # EVENING SESSION: MCX still trades
    stored = world.fills()["FILL-2026-09-21-M1"]
    second = gold(1, 70010.0, "M2", "19:00:00")
    r2 = world.sync(f"{MON}T23:58:00+05:30", FakeBroker(tradebook=[first, second], positions=[gold_position(2)]))
    assert not r2.error and not r2.partial
    fills = world.fills()
    assert fills["FILL-2026-09-21-M1"] == stored  # the first fill keeps its charges
    total = Charges(COSTS, SEGMENTS).group_total("BUY", [{**f, "qty": 1, "price": p, "segment": "COM_FUT", "exchange": "MCX", "order_id": o}
                                                         for f, p, o in ((first, 70000.0, "O-M1"), (second, 70010.0, "O-M2"))])
    assert math.isclose(fills["FILL-2026-09-21-M1"]["charges"] + fills["FILL-2026-09-21-M2"]["charges"], total, abs_tol=1e-6)
    assert world.env.book().held("MCX:GOLD30DEC26FUT", "own") == 2


def test_a_forced_resync_after_another_buy_of_the_same_stock_books_it(world):
    world.env.intent("AAA", "BUY", 10)
    a = {**tb("AAA-EQ", "BUY", 4, 100.0, "1"), "filltime": "10:00:00"}
    world.sync(f"{MON}T11:00:00+05:30", FakeBroker(tradebook=[a], holdings=[hold("AAA-EQ", 4, 100.0)]))
    b = {**tb("AAA-EQ", "BUY", 3, 102.0, "2"), "filltime": "14:00:00"}
    r = world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[a, b], holdings=[hold("AAA-EQ", 7, 100.86)]), force=True)
    assert not r.error
    assert world.env.book().held("AAA") == 7
    total = Charges(COSTS).group_total("BUY", [{"qty": 4, "price": 100.0}, {"qty": 3, "price": 102.0}])
    got = sum(float(p["charges"]) for p in world.fills().values())
    assert math.isclose(got, total, abs_tol=1e-6)  # the day's charges still add up


def test_a_rerun_still_refuses_a_fill_whose_facts_changed(world):
    a = tb("AAA-EQ", "BUY", 4, 100.0, "1")
    world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[a], holdings=[hold("AAA-EQ", 4, 100.0)]))
    with pytest.raises(ValueError, match="already recorded with other values"):
        world.sync(f"{MON}T17:00:00+05:30", FakeBroker(tradebook=[{**a, "fillsize": "5"}], holdings=[hold("AAA-EQ", 5, 100.0)]), force=True)


def test_charges_keep_what_is_booked_and_never_go_below_zero():
    c = Charges(COSTS)
    rows = [{"qty": 10, "price": 100.0}, {"qty": 10, "price": 100.0}]
    whole = c.group_total("BUY", rows)
    assert c.group("BUY", rows, [5.0, None]) == [5.0, pytest.approx(whole - 5.0)]
    assert c.group("BUY", rows, [whole + 50, None]) == [whole + 50, 0.0]  # more booked than the total: the new fill takes 0
    assert c.group("BUY", rows, [1.0, 2.0]) == [1.0, 2.0]
    with pytest.raises(ValueError, match="2 rows"):
        c.group("BUY", rows, [None])


# --- 17: a sync by hand in market hours ----------------------------------------------------------------------------------
def test_a_sync_in_market_hours_is_partial_so_the_evening_sync_reads_the_rest(world):
    a = {**tb("AAA-EQ", "BUY", 4, 100.0, "1"), "filltime": "10:00:00"}
    r = world.sync(f"{MON}T11:00:00+05:30", FakeBroker(tradebook=[a], holdings=[hold("AAA-EQ", 4, 100.0)]))
    assert r.partial and any(line.startswith("TRADING SESSION open") for line in r.lines)
    b = {**tb("AAA-EQ", "BUY", 2, 101.0, "2"), "filltime": "14:00:00"}
    r = world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[a, b], holdings=[hold("AAA-EQ", 6, 100.3)]))  # not forced
    assert not r.quiet and not r.partial and world.env.book().held("AAA", "own") == 6
    assert world.runs() == [(MON, "partial"), (MON, "ok")]


# --- 9: the record's day is the IST day, whatever clock the caller passes ------------------------------------------------
def test_a_utc_clock_books_the_ist_day(world):
    world.sync("2026-09-21T19:00:00+00:00", FakeBroker())  # 00:30 IST on Tuesday
    assert world.runs()[0][0] == TUE


def test_a_clock_without_a_time_zone_is_refused(world):
    with pytest.raises(ValueError, match="time zone"):
        world.sync(f"{MON}T16:30:00", FakeBroker())


# --- 15: which fills meet the signal follows the fill times, not the reply's order --------------------------------------
def test_the_earliest_fills_meet_the_signal_first(world):
    world.env.intent("AAA", "BUY", 5)
    early = {**tb("AAA-EQ", "BUY", 4, 100.0, "1"), "filltime": "10:15:00"}
    late = {**tb("AAA-EQ", "BUY", 6, 101.0, "2"), "filltime": "11:40:00"}
    world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[late, early], holdings=[hold("AAA-EQ", 10, 100.6)]))
    lots = world.env.book().position("AAA", "strategy").lots
    assert [(lot.qty, lot.price) for lot in lots] == [(4, 100.0), (1, 101.0)]


# --- 5, 16: sales split between the parts -----------------------------------------------------------------------------
def seeded(world, strategy: int, own: int):
    Path(world.env.cfg["seedFile"]).write_text(f"ticker,qty,entry_date,entry_price,part\nAAA,{strategy},2026-09-01,90,strategy\n"
                                               f"AAA,{own},2026-09-01,90,own\n", encoding="utf-8")
    world.sync(f"{MON}T16:30:00+05:30", FakeBroker(holdings=[hold("AAA-EQ", strategy + own, 90.0)]))


def test_one_fill_selling_the_strategys_exit_and_debas_own_shares_is_split(world):
    seeded(world, 10, 20)
    world.env.intent("AAA", "SELL", 10, day=TUE)
    r = world.sync(f"{TUE}T16:30:00+05:30", FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 30, 110.0, "S")], holdings=[]))
    b = world.env.book()
    assert (b.held("AAA"), b.held("AAA", "own")) == (0, 0)
    assert not any("MISSED_SELL" in line or "OVERSELL" in line for line in r.lines), r.lines
    fills = world.fills()
    assert (fills["FILL-2026-09-22-S"]["qty"], fills["FILL-2026-09-22-S-OWN"]["qty"]) == (10, 20)


def test_two_sales_of_one_stock_on_one_day_reach_their_own_parts(world):
    seeded(world, 10, 20)
    world.env.intent("AAA", "SELL", 10, day=TUE)
    exit_ = {**tb("AAA-EQ", "SELL", 10, 110.0, "S1"), "filltime": "10:00:00"}
    mine = {**tb("AAA-EQ", "SELL", 5, 111.0, "S2"), "filltime": "12:00:00"}
    r = world.sync(f"{TUE}T16:30:00+05:30", FakeBroker(tradebook=[exit_, mine], holdings=[hold("AAA-EQ", 15, 90.0)]))
    b = world.env.book()
    assert (b.held("AAA"), b.held("AAA", "own")) == (0, 15)
    assert not any("OVERSELL" in line or "ESTIMATED" in line for line in r.lines), r.lines


# --- 3: any failure before the record still leaves a failed run row ---------------------------------------------------
def test_a_tradebook_row_missing_a_field_fails_the_run_with_its_row(world):
    rows = [tb("AAA-EQ", "BUY", 1, 100.0, "1"), {k: v for k, v in tb("AAA-EQ", "BUY", 1, 100.0, "2").items() if k != "fillprice"}]
    r = world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=rows, holdings=[hold("AAA-EQ", 2, 100.0)]))
    assert "row 2" in r.error and "fillprice" in r.error and world.runs() == [(MON, "failed")]


def test_an_unexpected_error_from_one_endpoint_still_fetches_the_others(world):
    class Odd(FakeBroker):
        def __getattr__(self, name):
            if name == "positions":
                def boom():
                    raise TypeError("odd reply")
                return boom
            return super().__getattr__(name)

    broker = Odd(tradebook=[tb("AAA-EQ", "BUY", 1, 100.0, "1")], holdings=[hold("AAA-EQ", 1, 100.0)])
    r = world.sync(f"{MON}T16:30:00+05:30", broker)
    assert "positions (TypeError)" in r.lines[0] and r.partial and broker.calls == ["tradebook", "holdings", "funds"]
    assert world.env.book().held("AAA", "own") == 1


def test_an_unreadable_store_fails_the_run_with_its_row(world):
    def broken():
        raise OSError("store locked")
    world.env.market.symbols = broken
    with pytest.raises(OSError):
        world.sync(f"{MON}T16:30:00+05:30", FakeBroker())
    assert world.runs() == [(MON, "failed")]


def test_a_snapshot_that_cant_be_written_fails_the_run_with_its_row(world, monkeypatch):
    from portfolio.services import sync as sync_mod

    def full(path, text):
        raise OSError("disk full")
    monkeypatch.setattr(sync_mod, "write_text_atomic", full)
    with pytest.raises(OSError):
        world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 1, 100.0, "1")]))
    assert world.runs() == [(MON, "failed")]


# --- 1, 2: replies that are JSON but not what SmartAPI sends ----------------------------------------------------------
class Reply:
    def __init__(self, body, status: int = 200):
        self.body, self.status_code, self.text = body, status, json.dumps(body)

    def json(self):
        return self.body


class Session:
    def __init__(self, body):
        self.body = body

    def request(self, *a, **k):
        return Reply(self.body)


def client(body) -> AngelOne:
    cfg = {"broker": {"minCallGapSeconds": 0, "timeoutSeconds": 1, "maxRetries": 0, "backoffSeconds": [0], "loginAttempts": 1,
                      "loginRetryGapSeconds": 0, "clientLocalIp": "", "clientPublicIp": "", "clientMacAddress": ""}}
    return AngelOne(cfg, {"ANGEL_API_KEY": "k"}, LOG, session=Session(body), sleep=lambda s: None)


@pytest.mark.parametrize("body", [[1, 2], "maintenance", 42, True])
def test_a_reply_that_is_json_but_not_an_object_is_a_broker_error(body):
    with pytest.raises(BrokerError) as e:
        client(body).holdings()
    assert e.value.code == "NOT_AN_OBJECT"


@pytest.mark.parametrize("data", [{"totalholding": {"x": 1}}, "text", [1, 2]])
def test_rows_that_are_not_a_list_of_objects_are_a_broker_error(data):
    with pytest.raises(BrokerError) as e:
        client({"status": True, "data": data}).holdings()
    assert e.value.code == "NOT_A_LIST"


def test_no_data_is_no_rows_and_a_wrapped_list_is_its_rows():
    assert client({"status": True, "data": None}).tradebook() == []
    assert client({"status": True, "data": {"holdings": None, "totalholding": None}}).holdings() == []  # an empty demat
    assert client({"status": True, "data": {"holdings": []}}).holdings() == []
    with pytest.raises(BrokerError):  # totals but no list: not an empty demat
        client({"status": True, "data": {"holdings": None, "totalholding": {"totalholdingvalue": 5}}}).holdings()
    assert client({"status": True, "data": {"holdings": [{"a": 1}], "totalholding": {}}}).holdings() == [{"a": 1}]


# --- 7: the record's cash against Angel One's, flagged and never booked -------------------------------------------------
def funded(cash, **kw) -> FakeBroker:
    broker = FakeBroker(**kw)
    broker.data["funds"] = {"net": "1", "availablecash": cash}
    return broker


def cash_lines(report: SyncReport) -> list[str]:
    return [line for line in report.lines if line.startswith("CASH")]


def test_cash_that_agrees_with_angel_one_within_a_rupee_adds_no_line(world):
    r = world.sync(f"{MON}T16:30:00+05:30", funded("300000.9"))
    assert r.status() == "ok" and cash_lines(r) == []
    assert world.env.store.runs("sync")[-1].summary["cashGap"] == 0.9


def test_a_cash_gap_is_flagged_with_its_change_and_never_booked(world):
    r = world.sync(f"{MON}T16:30:00+05:30", funded("299000"))
    [line] = cash_lines(r)
    assert line.startswith("CASH_GAP -1000.00: Angel One 299000.00, record 300000.00") and "since" not in line
    assert r.status() == "ok"
    r = world.sync(f"{TUE}T16:30:00+05:30", funded("299250.5"))
    [line] = cash_lines(r)
    assert line.startswith("CASH_GAP -749.50") and f"+250.50 since {MON}" in line
    assert r.status() == "ok" and world.env.book().cash == 300000 and r.block["cashGap"] == -749.5
    assert {e.kind for _, e in world.env.store.events("live")} == {"CashFlow"}  # the OPENING row only


@pytest.mark.parametrize("funds", [{}, {"availablecash": None}, {"availablecash": "nan"}, {"availablecash": "x"}, [1], None])
def test_funds_that_do_not_read_leave_the_sync_ok_and_say_so(world, funds):
    broker = FakeBroker()
    broker.data["funds"] = funds
    r = world.sync(f"{MON}T16:30:00+05:30", broker)
    assert r.status() == "ok" and [x.split(" (")[0] for x in cash_lines(r)] == ["CASH NOT CHECKED"]
    assert "cashGap" not in world.env.store.runs("sync")[-1].summary


@pytest.mark.parametrize("error", [BrokerError("AB2000", "funds"), LoginFailed("broker login failed"), TypeError("odd")])
def test_a_failed_funds_fetch_never_fails_the_sync_or_loses_the_fills(world, error):
    class NoFunds(FakeBroker):
        def funds(self):
            raise error

    r = world.sync(f"{MON}T16:30:00+05:30", NoFunds(tradebook=[tb("AAA-EQ", "BUY", 1, 100.0, "F1")], holdings=[hold("AAA-EQ", 1, 100.0)]))
    assert r.status() == "ok" and list(world.fills()) == [f"FILL-{MON}-F1"] and len(cash_lines(r)) == 1


def test_cash_is_not_compared_when_the_days_fills_did_not_come(world):
    broker = funded("299000", fail=["tradebook"])
    r = world.sync(f"{MON}T16:30:00+05:30", broker)
    assert "funds" not in broker.calls and [x.split(" (")[0] for x in cash_lines(r)] == ["CASH NOT CHECKED"]


def test_the_change_is_counted_from_the_last_sync_that_checked_cash(world):
    world.sync(f"{MON}T16:30:00+05:30", funded("299000"))
    world.sync(f"{TUE}T16:30:00+05:30", FakeBroker(fail=["funds"]))
    [line] = cash_lines(world.sync("2026-09-23T16:30:00+05:30", funded("298000")))
    assert f"-1000.00 since {MON}" in line


# --- 4, 12: numbers and names the readers check ------------------------------------------------------------------------
@pytest.mark.parametrize(("field", "value"), [("fillsize", "10.7"), ("fillsize", "-5"), ("fillsize", "0"), ("fillsize", "nan"),
                                              ("fillsize", "inf"), ("fillprice", "-1"), ("fillprice", "0"), ("fillprice", "1e400"),
                                              ("fillprice", None), ("transactiontype", None), ("transactiontype", "HOLD"),
                                              ("tradingsymbol", "")])
def test_an_impossible_tradebook_value_is_refused_naming_the_fill(field, value):
    row = {**tb("AAA-EQ", "BUY", 10, 100.0, "F9"), field: value}
    with pytest.raises(ValueError, match="fill F9"):
        tradebook_rows([row], MON, KNOWN)


def test_an_option_may_trade_at_zero():
    row = {**tb("NIFTY30DEC2623000CE", "SELL", 50, 0.0, "O"), "exchange": "NFO", "producttype": "CARRYFORWARD", "instrumenttype": "OPTIDX",
           "expirydate": "30DEC2026"}
    assert tradebook_rows([row], MON, KNOWN)[0]["price"] == 0.0


@pytest.mark.parametrize("value", ["inf", [1], "x", "-3", "2.5", "1e306"])
def test_a_holding_quantity_that_is_not_a_whole_number_is_refused(value):
    with pytest.raises(ValueError, match=r"holdings row 1 \('AAA-EQ'\)"):
        observed_positions([{**hold("AAA-EQ", 1, 100.0), "quantity": value}], [], ["quantity"], KNOWN)


@pytest.mark.parametrize("value", ["-1", False, "nan"])
def test_a_holding_average_below_zero_or_not_a_number_is_refused(value):
    with pytest.raises(ValueError, match="averageprice"):
        observed_positions([{**hold("AAA-EQ", 1, 100.0), "averageprice": value}], [], ["quantity"], KNOWN)


def test_a_position_net_quantity_may_be_short_but_must_be_whole():
    row = {"tradingsymbol": "AAA-EQ", "exchange": "NSE", "producttype": "DELIVERY", "netqty": "-2", "avgnetprice": "100"}
    assert observed_positions([], [row], ["quantity"], KNOWN) == {}
    for bad in ("inf", "1.5", [2]):
        with pytest.raises(ValueError, match="netqty"):
            observed_positions([], [{**row, "netqty": bad}], ["quantity"], KNOWN)
        with pytest.raises(ValueError, match="netqty"):
            observed_contracts([{**gold_position(1), "netqty": bad}])


def test_a_negative_net_price_falls_back_to_the_average():
    row = {"tradingsymbol": "AAA-EQ", "exchange": "NSE", "producttype": "DELIVERY", "netqty": "1", "avgnetprice": "-80", "averageprice": "100"}
    assert observed_positions([], [row], ["quantity"], KNOWN) == {"AAA": (1, 100.0)}


def test_a_later_holdings_or_positions_row_without_its_fields_is_refused_by_row():
    with pytest.raises(ValueError, match=r"holdings row 2: field\(s\) not found: quantity"):
        observed_positions([hold("AAA-EQ", 1, 100.0), {k: v for k, v in hold("BBB-EQ", 1, 100.0).items() if k != "quantity"}], [],
                           ["quantity"], KNOWN)
    pos = {"tradingsymbol": "AAA-EQ", "exchange": "NSE", "producttype": "DELIVERY", "netqty": "1", "avgnetprice": "100"}
    with pytest.raises(ValueError, match=r"positions row 2: field\(s\) not found: netqty"):
        observed_positions([], [pos, {k: v for k, v in pos.items() if k != "netqty"}], ["quantity"], KNOWN)


def test_holdings_that_dont_read_still_record_the_days_fills(world):
    bad = {**hold("AAA-EQ", 4, 100.0), "quantity": "inf"}
    r = world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 4, 100.0, "1")], holdings=[bad]))
    assert not r.error and r.partial and any(line.startswith("HOLDINGS NOT READ") for line in r.lines)
    assert world.env.book().held("AAA", "own") == 4


def test_a_failed_login_again_during_the_fetch_fails_the_run(world):
    class Expired(FakeBroker):
        def __getattr__(self, name):
            def relogin():
                raise angelone.LoginFailed("broker login failed: AB1050")
            return relogin

    r = world.sync(f"{MON}T16:30:00+05:30", Expired())  # as the first login failing: a failed row, so the risk gate waits
    assert "AB1050" in r.error and world.runs() == [(MON, "failed")]


def test_an_untimed_fill_meets_the_signal_after_the_timed_ones(world):
    world.env.intent("AAA", "BUY", 4)
    untimed = {**tb("AAA-EQ", "BUY", 3, 99.0, "1"), "filltime": ""}
    timed = {**tb("AAA-EQ", "BUY", 4, 100.0, "2"), "filltime": "11:00:00"}
    world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[untimed, timed], holdings=[hold("AAA-EQ", 7, 99.6)]))
    assert [(lot.qty, lot.price) for lot in world.env.book().position("AAA", "strategy").lots] == [(4, 100.0)]


# --- 11: a last price that is not a finite number ----------------------------------------------------------------------
@pytest.mark.parametrize("ltp", ["nan", "inf", "1e400", "-inf"])
def test_a_last_price_that_is_not_finite_is_skipped(ltp):
    assert last_prices([[{**gold_position(1), "ltp": ltp}, {"tradingsymbol": "AAA-EQ", "exchange": "NSE", "ltp": ltp}]], KNOWN) == {}


# --- 10: an input file saved in the Windows code page ----------------------------------------------------------------
def test_a_csv_saved_in_the_windows_code_page_names_the_file(tmp_path):
    f = tmp_path / "cash_flows.csv"
    f.write_bytes("date,type,amount_inr,note\n2026-09-01,DEPOSIT,100,caf\xe9\n".encode("cp1252"))
    with pytest.raises(ValueError, match="cash_flows.csv: not UTF-8 text; in Excel use Save As > CSV UTF-8"):
        inputs.read_cash_flows(f, {}, MON)


# --- mutation gaps: a reverse split over lots that round both ways; cover_fifo's quantity guard ----------------------
def lots_of(*qtys: int) -> deque:
    return deque(Lot(f"L{i}", q, 100.0, 0.0, f"2026-0{i + 1}-01", "FILL") for i, q in enumerate(qtys))


def test_a_reverse_split_floors_the_holding_and_gives_the_spare_shares_to_the_oldest_lots():
    assert lotmod._spread(lots_of(3, 4, 3), 0.2) == ([1, 1, 0], 0.0)  # 10 shares at 1 for 5: 2, each lot below one share
    assert lotmod._spread(lots_of(2, 2, 2), 1 / 3) == ([1, 1, 0], pytest.approx(0.0, abs=1e-9))
    each, left = lotmod._spread(lots_of(1, 1, 1), 1.5)  # 4.5 shares: 4 whole, the half paid in cash
    assert (each, left) == ([2, 1, 1], pytest.approx(0.5))
    each, _ = lotmod._spread(lots_of(7, 7), 1 / 7 + 1e-12)  # each lot a hair above one share: no lot gets a second
    assert each == [1, 1]


def test_cover_fifo_refuses_more_than_is_short_and_less_than_one():
    with pytest.raises(ValueError, match="exceeds the 2 sold short"):
        lotmod.cover_fifo(lots_of(2), 3, "MCX:X", "k", 90.0, 0.0, "2026-01-02")
    with pytest.raises(ValueError, match="1 or more"):
        lotmod.cover_fifo(lots_of(2), 0, "MCX:X", "k", 90.0, 0.0, "2026-01-02")
    short = lots_of(2, 3)
    pieces = lotmod.cover_fifo(short, 4, "MCX:X", "k", 90.0, 0.0, "2026-01-02")
    assert [p.qty for p in pieces] == [2, 2] and [lot.qty for lot in short] == [1]


def test_angelone_numbers_name_the_row_and_field():
    with pytest.raises(ValueError, match=r"row 7: qty is 'x', not a number"):
        angelone.number({"qty": "x"}, "qty", "row 7")
    assert angelone.number({"q": "0"}, "q", "r", zero=True) == 0.0
    assert angelone.number({"q": "-3"}, "q", "r", above_zero=False, whole=True) == -3.0


# --- 14: MCX trades on an NSE holiday (Deba chose to fix it, 23 Dec 2026) --------------------------------------------
HOLIDAY = "2026-11-10"  # a Tuesday


def test_an_nse_holiday_with_nothing_traded_writes_nothing(world):
    world.env.market.holidays.add(HOLIDAY)
    broker = FakeBroker(holdings=[hold("AAA-EQ", 1, 100.0)])
    r = world.sync(f"{HOLIDAY}T16:30:00+05:30", broker)
    assert r.quiet and not r.lines and world.runs() == [] and broker.calls == ["tradebook"]


def test_an_nse_holiday_whose_tradebook_fails_writes_nothing_and_looks_again_later(world):
    world.env.market.holidays.add(HOLIDAY)
    broker = FakeBroker(fail={"tradebook"})
    assert world.sync(f"{HOLIDAY}T16:30:00+05:30", broker).quiet and world.runs() == [] and broker.calls == ["tradebook"]


def test_mcx_trades_on_an_nse_holiday_are_synced_and_the_evening_runs_go_on(world):
    world.env.market.holidays.add(HOLIDAY)
    row = {**gold(1, 70000.0, "H1", "18:00:00"), "fillid": "H1"}
    r = world.sync(f"{HOLIDAY}T19:00:00+05:30", FakeBroker(tradebook=[row], positions=[gold_position(1)]))
    assert r.partial and any(line.startswith("NSE HOLIDAY") for line in r.lines)
    assert any(line.startswith("EVENING SESSION open on MCX") for line in r.lines)
    assert not any(line.startswith("TRADING SESSION") for line in r.lines)
    assert world.env.book().held("MCX:GOLD30DEC26FUT", "own") == 1
    r = world.sync(f"{HOLIDAY}T23:58:00+05:30", FakeBroker(tradebook=[row], positions=[gold_position(1)]))
    assert not r.partial and world.runs() == [(HOLIDAY, "partial"), (HOLIDAY, "ok")]


def test_a_weekend_is_still_skipped_without_logging_in(world):
    broker = FakeBroker()
    assert world.sync("2026-09-26T16:30:00+05:30", broker).quiet and broker.calls == [] and world.runs() == []


# --- 13: a special session (Muhurat) can be in the evening --------------------------------------------------------------
def test_a_special_session_day_stays_partial_until_the_last_run(world):
    muhurat = "2026-11-08"  # a Sunday with a special session
    world.env.market.special.add(muhurat)
    r = world.sync(f"{muhurat}T16:30:00+05:30", FakeBroker())
    assert r.partial and any(line.startswith("SPECIAL SESSION today") for line in r.lines)
    buy = {**tb("AAA-EQ", "BUY", 2, 100.0, "M"), "filltime": "18:30:00"}
    r = world.sync(f"{muhurat}T19:30:00+05:30", FakeBroker(tradebook=[buy], holdings=[hold("AAA-EQ", 2, 100.0)]))  # not forced
    assert r.partial and world.env.book().held("AAA", "own") == 2
    r = world.sync(f"{muhurat}T23:58:00+05:30", FakeBroker(tradebook=[buy], holdings=[hold("AAA-EQ", 2, 100.0)]))
    assert not r.partial and world.runs()[-1] == (muhurat, "ok")


def test_a_forced_holiday_run_syncs_even_with_nothing_traded(world):
    world.env.market.holidays.add(HOLIDAY)
    r = world.sync(f"{HOLIDAY}T16:30:00+05:30", FakeBroker(), force=True)
    assert not r.quiet and world.runs() == [(HOLIDAY, "partial")]  # partial: a holiday stays open to the last run
    assert not any(line.startswith("TRADING SESSION") for line in r.lines)


def test_a_failed_login_or_tradebook_on_a_holiday_writes_nothing(world):
    world.env.market.holidays.add(HOLIDAY)
    assert world.sync(f"{HOLIDAY}T16:30:00+05:30", FakeBroker(login_fails=True)).quiet

    class Odd(FakeBroker):
        def __getattr__(self, name):
            def boom():
                self.calls.append(name)
                raise TypeError("odd reply")
            return boom

    odd = Odd()
    assert world.sync(f"{HOLIDAY}T16:30:00+05:30", odd).quiet and odd.calls == ["tradebook"]

    class Unbuilt:
        def __getattr__(self, name):
            raise ValueError("ANGEL_MPIN missing")

    assert world.sync(f"{HOLIDAY}T16:30:00+05:30", Unbuilt()).quiet
    assert world.runs() == [] and not (world.env.home / "snapshots" / f"positions_{HOLIDAY}.json").exists()


def test_a_forced_weekend_run_says_nothing_of_a_holiday(world):
    r = world.sync("2026-09-26T16:30:00+05:30", FakeBroker(), force=True)
    assert not any(line.startswith(("NSE HOLIDAY", "TRADING SESSION", "SPECIAL SESSION")) for line in r.lines)
    assert world.runs() == [("2026-09-26", "ok")]


# --- 8: a first MCX trade after the 23:30 run, on a day already synced ok ------------------------------------------------
def test_the_last_run_records_a_trade_made_after_an_ok_run(world):
    world.sync(f"{MON}T16:30:00+05:30", FakeBroker(holdings=[hold("AAA-EQ", 1, 100.0)]))
    assert world.runs() == [(MON, "ok")]
    quiet = FakeBroker(holdings=[hold("AAA-EQ", 1, 100.0)])
    assert world.sync(f"{MON}T23:30:00+05:30", quiet).quiet and quiet.calls == []  # an ok day: the half-hourly retries skip it
    late = gold(1, 70000.0, "L1", "23:40:00")
    r = world.sync(f"{MON}T23:58:00+05:30", FakeBroker(tradebook=[late], holdings=[hold("AAA-EQ", 1, 100.0)], positions=[gold_position(1)]))
    assert not r.quiet and world.env.book().held("MCX:GOLD30DEC26FUT", "own") == 1 and world.runs() == [(MON, "ok"), (MON, "ok")]


def test_the_last_run_writes_nothing_when_nothing_new_traded_or_the_broker_fails(world):
    a = tb("AAA-EQ", "BUY", 1, 100.0, "1")
    world.sync(f"{MON}T16:30:00+05:30", FakeBroker(tradebook=[a], holdings=[hold("AAA-EQ", 1, 100.0)]))
    same = FakeBroker(tradebook=[a], holdings=[hold("AAA-EQ", 1, 100.0)])
    assert world.sync(f"{MON}T23:58:00+05:30", same).quiet and same.calls == ["tradebook"]
    assert world.sync(f"{MON}T23:58:00+05:30", FakeBroker(login_fails=True)).quiet
    assert world.sync(f"{MON}T23:58:00+05:30", FakeBroker(tradebook=[{**a, "fillsize": "x"}])).quiet  # unreadable: the day stays ok
    assert world.runs() == [(MON, "ok")]


def test_a_sunday_special_session_is_not_the_extra_day_after_a_stock_leaves_the_list():
    from portfolio.adapters.marketdata import StoreActions

    class Cal:
        special = {"2026-11-08", "2025-10-21"}  # a Sunday session; Muhurat on Diwali, a weekday holiday

        def is_trading_day(self, day):
            return day in self.special or date.fromisoformat(day).weekday() < 5

        def is_special_day(self, day):
            return day in self.special

    class MD:
        def calendar(self):
            return Cal()

    assert StoreActions(MD()).next_trading_day("2026-11-06") == "2026-11-09"  # Friday -> Monday, past the Sunday session
    assert StoreActions(MD()).next_trading_day("2025-10-20") == "2025-10-22"  # past the weekday Muhurat hour


@pytest.mark.parametrize("field", ["avgnetprice", "netqty"])
def test_a_number_too_large_to_average_is_refused(field):
    row = {"tradingsymbol": "AAA-EQ", "exchange": "NSE", "producttype": "DELIVERY", "netqty": "1", "avgnetprice": "100", field: "1e306"}
    with pytest.raises(ValueError, match="sensible size"):
        observed_positions([], [row], ["quantity"], KNOWN)
