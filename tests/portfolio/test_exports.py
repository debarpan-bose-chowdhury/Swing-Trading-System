"""The Excel copies: journal P&L per lot piece (gross, charges, net, term), sources, notes, NAV and cash rows."""

from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.view import view_of
from portfolio.services import exports


def ev(kind, key, day, part="strategy", source="FILL", **payload):
    return Event("live", part, day, kind, key, payload, source)


def book() -> Book:
    return fold(Book("live", keep_log=True), [
        ev("CashFlow", "OPEN", "2024-01-01", source="MANUAL", type="OPENING", amount=100_000.0),
        ev("Buy", "B1", "2024-01-02", ticker="A", qty=10, price=100.0, charges=10.0, cashDelta=-1010.0),
        ev("Buy", "B2", "2025-01-02", ticker="A", qty=10, price=120.0, charges=20.0, cashDelta=-1220.0),
        ev("Sell", "S1", "2025-02-03", ticker="A", qty=15, price=130.0, charges=15.0, cashDelta=1935.0),
        ev("CashFlow", "DEP", "2025-02-04", source="MANUAL", type="DEPOSIT", amount=5000.0),
        ev("Dividend", "D1", "2025-02-05", source="STORE_ACTION", ticker="A", perShare=3.0),
        ev("Buy", "B3", "2025-02-05", ticker="Z", qty=4, price=50.0, charges=0.0, cashDelta=-200.0),
        ev("WriteOff", "W1", "2025-03-01", source="MANUAL", ticker="Z", lastClose=10.0, haircut=0.5),
        ev("Valued", "V1", "2025-03-01", source="SIMULATED", closes={"A": 131.0}, positionsValue=655.0, nav=104_000.0, flow=0.0, twrIndex=1.01),
    ])


def test_journal_rows_per_lot_piece():
    rows = exports.journal_rows(book(), {"S1#2": {"notes": "second lot", "reason": "", "tags": "x"}}, frozenset({"W1"}))
    first, second, wo = rows
    assert (first["trade_id"], first["qty"], first["entry_date"], first["term"]) == ("S1#1", 10, "2024-01-02", "long")
    assert (second["trade_id"], second["qty"], second["term"], second["notes"]) == ("S1#2", 5, "short", "second lot")
    assert first["charges"] == f"{(1.0 + 1.0) * 10:.2f}"  # buy and sell charges a share x shares
    assert float(first["pl"]) - float(first["charges"]) == float(first["net_pl"]) == (130.0 - 100.0) * 10 - 20.0
    assert first["pl_pct"] == "30.00" and first["source"] == "FILL" and wo["source"] == "WRITEOFF"


def test_nav_and_cash_rows():
    b = book()
    assert exports.nav_rows(b) == [{"date": "2025-03-01", "positions_value": "655.00", "cash": "103345.00", "nav": "104000.00", "flow": "0.00",
                                    "twr_index": "1.010000"}]
    assert exports.cash_rows(b) == [{"date": "2025-02-04", "kind": "FLOW", "ticker": "", "amount": "5000.00"},
                                    {"date": "2025-02-05", "kind": "DIVIDEND", "ticker": "A", "amount": "15.00"}]


def test_holdings_and_lots_rows():
    b = book()
    view = view_of(b, "2025-03-01", {"A": 131.0})
    assert [(r["ticker"], r["qty"], r["close"], r["value"]) for r in exports.holdings_rows(view)] == [("A", 5, "131.00", "655.00")]
    gain = 131.0 / view.holdings()["A"].avg_cost - 1
    assert exports.holdings_rows(view)[0]["unrealised_pct"] == f"{gain * 100:.2f}"  # in percent, as the journal's pl_pct
    assert [(r["lot_id"], r["qty"], r["acquired"]) for r in exports.lot_rows(view, b)] == [("B2", 5, "2025-01-02")]


def test_a_holding_valued_at_its_last_close_shows_that_close():
    """Before the day's update has stored the day's bar, holdings.csv left `close` empty while `value` used the last close
    (found by the end-to-end test): the close shown is the one the value uses, and `priced` says it is the last one."""
    view = view_of(book(), "2025-03-01", {}, [], {"A": 128.0})
    assert [(r["close"], r["value"], r["priced"]) for r in exports.holdings_rows(view)] == [("128.00", "640.00", "last")]
    view = view_of(book(), "2025-03-01", {})
    assert [(r["close"], r["priced"]) for r in exports.holdings_rows(view)] == [("", "cost")]
