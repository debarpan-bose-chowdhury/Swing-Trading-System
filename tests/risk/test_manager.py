"""The review as a whole: trading states, risk sells overriding the strategy, strategy sells, the limits view and determinism."""

import pytest

from risk.core.drawdown import CapState
from risk.core.manager import Caps, LimitsView, Review, Verdict, caps, limits, review
from risk.core.ports import ProposedOrder
from tests.risk.factory import Rate, account, buy, facts, held, sell, surveillance

GSM_DDD = surveillance(exit_lists={"GSM": frozenset({"DDD"})})


def test_sells_only_keeps_sells_and_risk_sells_and_refuses_buys():
    f = facts(holdings=[held("BBB", 300), held("DDD", 200)], surv=GSM_DDD)
    rv = review(account(tradingState="sellsOnly"), [buy("AAA", 300), sell("BBB", 300)], f)
    assert rv.verdicts == (Verdict("DDD", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 200, 200, "RISK_SURVEILLANCE"),
                           Verdict("BBB", "SELL", "APPROVED", None, 300, 300, "EXIT"),
                           Verdict("AAA", "BUY", "REFUSED", "TRADING_STATE", 300, 0, "ENTRY"))
    assert [(o.ticker, o.side) for o in rv.orders] == [("DDD", "SELL"), ("BBB", "SELL")]


def test_halted_refuses_every_order_and_shows_the_risk_sells_it_would_make():
    f = facts(holdings=[held("BBB", 300), held("DDD", 200)], surv=GSM_DDD)
    rv = review(account(tradingState="halted"), [buy("AAA", 300), sell("BBB", 300)], f)
    assert rv.orders == ()
    assert rv.verdicts == (Verdict("DDD", "SELL", "REFUSED", "TRADING_STATE", 200, 0, "RISK_SURVEILLANCE"),
                           Verdict("BBB", "SELL", "REFUSED", "TRADING_STATE", 300, 0, "EXIT"),
                           Verdict("AAA", "BUY", "REFUSED", "TRADING_STATE", 300, 0, "ENTRY"))
    assert rv.limits.trading_state == "halted"


@pytest.mark.parametrize(("order", "status", "rule"), [(buy("DDD", 300), "REFUSED", "RISK_OVERRIDE"),
                                                      (sell("DDD", 100), "MERGED", "MERGED_INTO_RISK_SELL")])
def test_a_risk_sell_overrides_a_buy_and_takes_in_a_smaller_sell_on_the_same_ticker(order, status, rule):
    rv = review(account(), [order], facts(holdings=[held("DDD", 200)], surv=GSM_DDD))
    assert rv.verdicts == (Verdict("DDD", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 200, 200, "RISK_SURVEILLANCE"),
                           Verdict("DDD", order.side, status, rule, order.qty, 0, order.reason))
    assert rv.orders == (ProposedOrder("DDD", "SELL", 200, "RISK_SURVEILLANCE", 0, None),)


def test_strategy_sells_own_part_not_held_and_capped_at_held():
    f = facts(holdings=[held("BBB", 200)], own={"EEE"})
    rv = review(account(), [sell("EEE", 10), sell("ZZZ", 10, priority=2), sell("BBB", 500, priority=3)], f)
    assert rv.verdicts == (Verdict("EEE", "SELL", "REFUSED", "OWN_PART", 10, 0, "EXIT"),
                           Verdict("ZZZ", "SELL", "REFUSED", "NOT_HELD", 10, 0, "EXIT"),
                           Verdict("BBB", "SELL", "TRIMMED", "HELD_QTY", 500, 200, "EXIT"))
    assert rv.orders == (ProposedOrder("BBB", "SELL", 200, "EXIT", 3, None),)


def test_a_ticker_in_both_parts_sells_only_the_strategy_part():
    rv = review(account(), [sell("BBB", 500)], facts(holdings=[held("BBB", 200)], own={"BBB"}))
    assert rv.verdicts == (Verdict("BBB", "SELL", "TRIMMED", "HELD_QTY", 500, 200, "EXIT"),)


def test_limits_after_risk_sells_before_strategy_orders():
    lists = surveillance(exit_lists={"GSM": frozenset({"DDD"})}, entry_blocked=frozenset({"YYY"}), band_pct={"ZZZ": 5.0, "AAA": 10.0})
    f = facts(holdings=[held("BBB", 1000), held("DDD", 500, stop=None)], surv=lists)  # cash 850,000; DDD sells for 50,000
    view = limits(account(doNotTrade=["XXX"]), f)
    assert view == LimitsView(base_inr=1_000_000.0, invested_cap_pct=1.0, drawdown=view.drawdown, vol_cap_pct=1.0,
                              name_cap_inr=view.name_cap_inr, heat_room_inr=pytest.approx(110_000.0),
                              cash_room_inr=pytest.approx(880_000.0), min_new_inr=25_000.0, min_adjust_inr=10_000.0,
                              blocked=frozenset({"XXX", "YYY", "ZZZ"}), trading_state="active")
    assert dict(view.name_cap_inr) == pytest.approx({"LargeCap": 100_000.0, "MidCap": 80_000.0, "SmallCap": 60_000.0})
    assert review(account(doNotTrade=["XXX"]), [buy("AAA", 300)], f).limits == view


def test_halted_limits_count_no_risk_sale_proceeds():
    f = facts(holdings=[held("DDD", 500)], surv=GSM_DDD)
    assert limits(account(tradingState="halted"), f).cash_room_inr == pytest.approx(950_000.0 - 20_000.0)


def test_the_review_is_deterministic_and_orders_by_side_then_priority_then_proposal_order():
    f = facts(holdings=[held("BBB", 300), held("CCC", 300)], charges=Rate(0.001, 0.001))
    proposal = [buy("AAA", 300, priority=2), sell("CCC", 300, priority=1), buy("DDD", 300, priority=1), sell("BBB", 300, priority=1)]
    first, second = review(account(), proposal, f), review(account(), list(proposal), f)
    assert first == second
    assert isinstance(first, Review)
    assert [(v.ticker, v.side) for v in first.verdicts] == [("CCC", "SELL"), ("BBB", "SELL"), ("DDD", "BUY"), ("AAA", "BUY")]
    assert [o.ticker for o in first.orders] == ["CCC", "BBB", "DDD", "AAA"]


def test_warnings_are_listed_once_each_in_the_order_found():
    f = facts(holdings=[held("AAA", 100, close=None)], bucket={}, surv=surveillance(exit_lists={"GSM": frozenset({"AAA"})}))
    rv = review(account(), [buy("BBB", 300), buy("CCC", 300, priority=2)], f)
    assert rv.warnings == ("NO_ROW:AAA", "UNKNOWN_BUCKET:BBB", "UNKNOWN_BUCKET:CCC")


@pytest.mark.parametrize(("qty", "status", "rule", "out"), [(200, "APPROVED", None, 200), (500, "TRIMMED", "HELD_QTY", 200)])
def test_a_strategy_sell_at_least_the_risk_sell_is_kept_and_no_risk_sell_is_made(qty, status, rule, out):
    rv = review(account(), [sell("DDD", qty)], facts(holdings=[held("DDD", 200)], surv=GSM_DDD))
    assert rv.verdicts == (Verdict("DDD", "SELL", status, rule, qty, out, "EXIT"),)
    assert rv.orders == (ProposedOrder("DDD", "SELL", 200, "EXIT", 1, None),)


def test_verdicts_carry_the_order_reason_and_a_halted_risk_sell_keeps_its_risk_reason():
    f = facts(holdings=[held("BBB", 300), held("DDD", 200)], surv=GSM_DDD)
    rv = review(account(tradingState="halted"), [buy("AAA", 300, reason="BREAKOUT"), sell("BBB", 300, reason="STOP_HIT")], f)
    assert [v.reason for v in rv.verdicts] == ["RISK_SURVEILLANCE", "STOP_HIT", "BREAKOUT"]


def test_a_holding_close_that_differs_from_the_session_close_is_an_adapter_fault():
    f = facts(holdings=[held("AAA", 100, close=100.0)], closes={"AAA": 101.0})
    with pytest.raises(ValueError, match="AAA"):
        review(account(), [], f)
    with pytest.raises(ValueError, match="AAA"):
        limits(account(), f)


@pytest.mark.parametrize("field", ["nav", "cash"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_nav_or_cash_that_is_not_a_finite_number_is_an_adapter_fault(field, value):
    f = facts(**{field: value, "cash" if field == "nav" else "nav": 1_000_000.0})
    with pytest.raises(ValueError, match=field):
        review(account(), [buy("AAA", 300)], f)
    with pytest.raises(ValueError, match=field):
        limits(account(), f)


def test_caps_handed_in_are_used_and_equal_caps_gives_the_same_review():
    """A caller that keeps its own drawdown Stepper (the backtest) hands in the session's caps; the review is the one it would
    replay, and the caps handed in are the ones it uses."""
    acct = account(volatilityCap={"targetPct": 0.15, "windowDays": 2})
    twr = [("2026-12-17", 1.0), ("2026-12-18", 0.80), ("2026-12-21", 0.85), ("2026-12-22", 0.78)]
    f = facts(holdings=[held("BBB", 5000), held("DDD", 200)], twr=twr, surv=GSM_DDD)
    proposal = [buy("AAA", 300), sell("BBB", 100)]
    c = caps(acct, f)
    assert c.drawdown.cap < 1.0 and c.vol < 1.0
    assert review(acct, proposal, f, c) == review(acct, proposal, f)
    assert limits(acct, f, c) == limits(acct, f)
    assert c.day == "2026-12-22"
    flat = Caps(CapState(0.0, 0.3, 1.0, True, "2026-12-18", None, "DRAWDOWN"), 1.0, "2026-12-22")
    assert review(acct, proposal, f, flat).limits.invested_cap_pct == 0.0
    assert limits(acct, f, flat).drawdown == flat.drawdown


def test_caps_of_another_day_than_the_facts_series_are_refused():
    """Caps carry the last day of the series they were worked out on: caps handed in for another day (a Stepper a session behind
    or ahead) would size the review on another day's drawdown, so limits and review raise naming both days."""
    acct = account()
    twr = [("2026-12-18", 1.0), ("2026-12-21", 0.9), ("2026-12-22", 0.85)]
    f = facts(holdings=[held("BBB", 50)], twr=twr)
    behind = Caps(caps(acct, facts(twr=twr[:-1])).drawdown, 1.0, "2026-12-21")
    for call in (lambda: review(acct, [buy("AAA", 10)], f, behind), lambda: limits(acct, f, behind)):
        with pytest.raises(ValueError, match="caps of 2026-12-21 handed in for facts whose series ends on 2026-12-22"):
            call()
    assert caps(acct, facts()).day is None  # an empty series: no day, and caps of no day fit it
    assert review(acct, [], facts(), caps(acct, facts())).orders == ()
