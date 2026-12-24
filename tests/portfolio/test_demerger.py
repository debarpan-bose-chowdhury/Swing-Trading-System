"""A demerger in the record (D20), brokerage an order (D24), and the evening sync that waits for the day's action."""

import pytest

from portfolio.adapters.marketdata import StoreActions
from portfolio.core.book import Book, fold
from portfolio.core.charges import Charges
from portfolio.core.events import Event, validate
from portfolio.core.valuation import flow_between, nav_row
from tests.portfolio.costs_fixture import COSTS
from tests.portfolio.test_adapters import FakeMarketData
from tests.portfolio.test_book import D1, D2, D3, fill
from tests.portfolio.test_sync import MON, TUE, FakeBroker, env, hold  # noqa: F401 (env: a fixture)

VALUE = 773.6 - 289.5


def demerger(day: str, ticker: str = "A", ratio: float = 773.6 / 289.5, value: float = VALUE, book: str = "p") -> Event:
    e = Event(book, "strategy", day, "Demerger", f"ACT-{ticker}-{day}-demerger", {"ticker": ticker, "ratio": ratio, "valuePerShare": value}, "STORE_ACTION")
    validate(e)
    return e


def test_a_demerger_moves_cost_out_and_is_no_loss():
    """D20: VEDL fell from 773.6 to 289.5 on its demerger. The record knew nothing of it: the holding kept its whole cost, and the
    return index fell 63%, which the drawdown cap reads as a loss."""
    b = fold(Book("p", 100_000.0), [fill("Buy", "A", 100, 700.0, D1), demerger(D2), fill("Buy", "A", 10, 290.0, D2)])
    p = b.position("A")
    assert (p.qty, p.opened) == (110, D1)
    assert [lot.price for lot in p.lots] == pytest.approx([700.0 * 289.5 / 773.6, 290.0])  # bought on the ex-date: unchanged
    assert p.avg == pytest.approx((100 * 700.0 * 289.5 / 773.6 + 2900.0) / 110)
    before, _ = nav_row(D1, 100 * 773.6, 30_000.0, 0.0, None)
    after, _ = nav_row(D2, 100 * 289.5, 30_000.0, flow_between(b.flows, D1, D2), {"nav": before["nav"], "twr_index": 1.0})
    assert after["twr_index"] == pytest.approx(1.0)


def test_a_demerger_leaves_a_later_buyer_alone_and_the_own_part_makes_no_flow():
    b = fold(Book("p", 100_000.0), [fill("Buy", "A", 10, 700.0, D1, part="own"), demerger(D2), demerger(D3, "ZZZ")])
    assert b.position("A", "own").avg == pytest.approx(700.0 * 289.5 / 773.6)
    assert b.flows == fold(Book("p", 100_000.0), []).flows


@pytest.mark.parametrize(("ratio", "value"), [(1.0, 5.0), (0.5, 5.0), (2.0, -1.0)])
def test_a_demerger_with_a_bad_figure_is_refused(ratio, value):
    with pytest.raises(ValueError, match="ratio|valuePerShare"):
        demerger(D1, ratio=ratio, value=value)


def test_the_store_gives_the_value_that_left_each_share():
    class Market(FakeMarketData):
        ACTIONS = [("BBB", "2026-08-03", "demerger", 2.5, None)]

    (e,) = StoreActions(Market()).actions(["BBB"], after="2026-08-01", upto="2026-08-03")
    validate(e)
    assert (e.kind, e.get("ratio"), e.get("valuePerShare")) == ("Demerger", 2.5, pytest.approx(6.0))  # 10.0 on 07-31, x (1 - 1/2.5)


def test_two_orders_pay_two_brokerages():
    """D24: two buys of Rs 40,000 on one day were charged as one of Rs 80,000: Rs 118.59, against the Rs 142.19 Angel One bills."""
    rows = [{"qty": 400, "price": 100.0, "order_id": o} for o in ("1", "2")]
    c = Charges(COSTS)
    assert round(c.group_total("BUY", rows), 2) == 142.19
    assert round(c.group_total("BUY", [{**r, "order_id": "1"} for r in rows]), 2) == 118.59  # two fills of one order
    dp = COSTS["dpSellInr"] * (1 + COSTS["dpGstPct"])
    assert c.group_total("SELL", rows) == pytest.approx(2 * c.total("SELL", 40_000.0) - dp)  # one DP charge a day


def test_an_action_that_reaches_the_store_after_the_days_sync_is_booked_by_the_next_try(env):  # noqa: F811 - the fixture imported from test_sync
    """The day's sync runs before the evening update that brings an ex-date's action, so the live run after both valued the holding at
    its new price and its old cost. A synced day is now synced again when the store has an action the record lacks."""
    broker = lambda price: FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0, price)])
    env.day(MON, broker(100.0))
    assert not env.day(TUE, broker(40.0)).error and env.day(TUE, broker(40.0)).quiet
    env.market.acts.append(demerger(TUE, "AAA", 2.5, 60.0, "live"))
    r = env.day(TUE, broker(40.0))
    assert not r.quiet and any(line.startswith(f"DEMERGER AAA {TUE}") for line in r.lines)
    assert env.book().position("AAA", "own").avg == pytest.approx(40.0)
    assert env.day(TUE, broker(40.0)).quiet  # booked once
