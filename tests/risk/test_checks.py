"""The buy chain: one test per rule with its exact name and quantities, in the documented order, plus bad input (Review Focus 2)."""

import pytest

from risk.core.checks import CHECKS, NameCap, State
from risk.core.manager import Verdict, review
from risk.core.ports import ProposedOrder
from tests.risk.factory import Rate, account, buy, facts, held, sell, surveillance


def verdict(rv, ticker: str, side: str = "BUY") -> Verdict:
    (found,) = [v for v in rv.verdicts if v.ticker == ticker and v.side == side]
    return found


def test_checks_are_listed_in_the_documented_order():
    assert [c.name for c in CHECKS] == ["TRADING_STATE", "NO_CAPITAL", "DO_NOT_TRADE", "SURVEILLANCE", "NO_STOP", "NO_PRICE", "BAD_STOP", "NAME_CAP",
                                        "INVESTED_CAP", "HEAT_CAP", "LIQUIDITY", "CASH", "MAX_ORDER", "MIN_ORDER", "MAX_ORDERS_PER_DAY"]


def test_a_buy_inside_every_limit_is_approved_whole():
    rv = review(account(), [buy("AAA", 500)], facts())
    assert rv.verdicts == (Verdict("AAA", "BUY", "APPROVED", None, 500, 500, "ENTRY"),)
    assert rv.orders == (ProposedOrder("AAA", "BUY", 500, "ENTRY", 1, 95.0),)
    assert rv.warnings == ()


@pytest.mark.parametrize("bad", [
    ProposedOrder("AAA", "BUY", 0, "ENTRY", 1, 95.0),
    ProposedOrder("AAA", "BUY", -5, "ENTRY", 1, 95.0),
    ProposedOrder("AAA", "HOLD", 10, "ENTRY", 1, 95.0),
    ProposedOrder("", "BUY", 10, "ENTRY", 1, 95.0),
    ProposedOrder("AAA", "BUY", 1.5, "ENTRY", 1, 95.0),
    ProposedOrder("AAA", "BUY", True, "ENTRY", 1, 95.0),
    ProposedOrder("AAA", "BUY", 10, "ENTRY", None, 95.0),
    ProposedOrder("AAA", "BUY", 10, "ENTRY", 1, "95"),
])
def test_bad_input_is_refused_and_the_review_goes_on(bad):
    rv = review(account(), [bad, buy("BBB", 300)], facts())
    assert [v for v in rv.verdicts if v.rule == "BAD_ORDER"] == [Verdict(bad.ticker, bad.side, "REFUSED", "BAD_ORDER", bad.qty, 0, bad.reason)]
    assert verdict(rv, "BBB") == Verdict("BBB", "BUY", "APPROVED", None, 300, 300, "ENTRY")
    assert [o.ticker for o in rv.orders] == ["BBB"]


def test_a_second_order_for_the_same_ticker_is_refused_bad_order():
    rv = review(account(), [buy("AAA", 300), buy("AAA", 200, priority=0)], facts())
    assert rv.verdicts == (Verdict("AAA", "BUY", "REFUSED", "BAD_ORDER", 200, 0, "ENTRY"), Verdict("AAA", "BUY", "APPROVED", None, 300, 300, "ENTRY"))


def test_do_not_trade():
    rv = review(account(doNotTrade=["AAA"]), [buy("AAA", 500)], facts())
    assert rv.verdicts == (Verdict("AAA", "BUY", "REFUSED", "DO_NOT_TRADE", 500, 0, "ENTRY"),)
    assert rv.orders == ()


def test_surveillance_entry_list_blocks_a_buy():
    rv = review(account(), [buy("AAA", 500)], facts(surv=surveillance(entry_blocked=frozenset({"AAA"}))))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "REFUSED", "SURVEILLANCE", 500, 0, "ENTRY")


@pytest.mark.parametrize(("band", "status", "rule", "out"), [(2.0, "REFUSED", "SURVEILLANCE", 0), (5.0, "REFUSED", "SURVEILLANCE", 0),
                                                             (10.0, "APPROVED", None, 500), (20.0, "APPROVED", None, 500)])
def test_a_price_band_at_or_below_block_entry_band_blocks_a_buy(band, status, rule, out):
    rv = review(account(), [buy("AAA", 500)], facts(surv=surveillance(band_pct={"AAA": band})))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", status, rule, 500, out, "ENTRY")


@pytest.mark.parametrize("age", [4, None])
def test_a_stale_or_undated_surveillance_list_refuses_every_buy(age):
    rv = review(account(), [buy("AAA", 500)], facts(surv=surveillance(age_days=age)))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "REFUSED", "NO_SURVEILLANCE_DATA", 500, 0, "ENTRY")
    assert rv.warnings == ("SURVEILLANCE_STALE",)


def test_a_list_exactly_max_list_age_days_old_is_fresh():
    rv = review(account(), [buy("AAA", 500)], facts(surv=surveillance(age_days=3)))
    assert verdict(rv, "AAA").status == "APPROVED"


def test_no_stop():
    rv = review(account(), [buy("AAA", 500, stop=None)], facts())
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "REFUSED", "NO_STOP", 500, 0, "ENTRY")


def test_no_price():
    rv = review(account(), [buy("ZZZ", 500)], facts())
    assert verdict(rv, "ZZZ") == Verdict("ZZZ", "BUY", "REFUSED", "NO_PRICE", 500, 0, "ENTRY")


@pytest.mark.parametrize("stop", [100.0, 105.0, -1.0, float("nan")])
def test_a_stop_at_or_above_the_close_or_not_a_price_is_bad_stop(stop):
    rv = review(account(), [buy("AAA", 500, stop=stop)], facts())
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "REFUSED", "BAD_STOP", 500, 0, "ENTRY")


def test_name_cap_trims_to_the_bucket_share_of_base():
    rv = review(account(), [buy("AAA", 1500)], facts())  # LargeCap 10% of 1,000,000 at 100 = 1000 shares
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "NAME_CAP", 1500, 1000, "ENTRY")
    assert rv.orders[0].qty == 1000


def test_name_cap_counts_the_shares_already_held():
    rv = review(account(), [buy("AAA", 1000)], facts(holdings=[held("AAA", 300)]))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "NAME_CAP", 1000, 700, "ENTRY")


def test_name_cap_by_bucket_and_an_unknown_bucket_uses_smallcap_with_a_warning():
    rv = review(account(), [buy("AAA", 1000), buy("BBB", 1000)], facts(bucket={"AAA": "MidCap"}))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "NAME_CAP", 1000, 800, "ENTRY")
    assert verdict(rv, "BBB") == Verdict("BBB", "BUY", "TRIMMED", "NAME_CAP", 1000, 600, "ENTRY")
    assert rv.warnings == ("UNKNOWN_BUCKET:BBB",)


def test_capital_cap_is_the_base_for_the_name_cap():
    rv = review(account(capitalCapInr=200000), [buy("AAA", 500)], facts(nav=300_000.0))  # 10% of 200,000 = 20,000 = 200 shares
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "NAME_CAP", 500, 200, "ENTRY")
    assert rv.limits.base_inr == 200_000.0
    assert rv.limits.name_cap_inr["LargeCap"] == pytest.approx(20_000.0)


def test_invested_cap():
    rv = review(account(maxInvestedPct=0.5), [buy("AAA", 1000)], facts(holdings=[held("BBB", 4500)]))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "INVESTED_CAP", 1000, 500, "ENTRY")


def test_heat_cap_counts_a_holding_without_a_stop_at_its_full_value():
    rv = review(account(), [buy("AAA", 800, stop=50.0)], facts(holdings=[held("BBB", 1000, stop=None)]))  # room 120,000 - 100,000
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "HEAT_CAP", 800, 400, "ENTRY")


@pytest.mark.parametrize(("bucket", "adv"), [("LargeCap", 3_000_000.0), ("SmallCap", 6_000_000.0)])
def test_liquidity_caps_the_order_at_the_bucket_share_of_adv(bucket, adv):
    rv = review(account(), [buy("AAA", 500)], facts(adv={"AAA": adv}, bucket={"AAA": bucket}))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "LIQUIDITY", 500, 300, "ENTRY")


def test_no_adv_refuses_liquidity_with_a_warning():
    rv = review(account(), [buy("AAA", 500)], facts(adv={}))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "REFUSED", "LIQUIDITY", 500, 0, "ENTRY")
    assert rv.warnings == ("NO_ADV:AAA",)


def test_cash_less_buffer():
    rv = review(account(), [buy("AAA", 500)], facts(cash=50_000.0))  # 50,000 - 2% of 1,000,000 = 30,000
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "CASH", 500, 300, "ENTRY")
    assert rv.limits.cash_room_inr == pytest.approx(30_000.0)


def test_cash_pays_buy_charges():
    rv = review(account(), [buy("AAA", 500)], facts(cash=50_000.0, charges=Rate(buy=0.001)))
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "CASH", 500, 299, "ENTRY")


def test_cash_counts_sale_proceeds_net_of_sell_charges():
    f = facts(cash=30_000.0, holdings=[held("BBB", 200)], charges=Rate(buy=0.001, sell=0.001))
    rv = review(account(), [buy("AAA", 500), sell("BBB", 200, priority=9)], f)  # 10,000 + 20,000 - 20 = 29,980 -> 299 x 100.1
    assert verdict(rv, "BBB", "SELL") == Verdict("BBB", "SELL", "APPROVED", None, 200, 200, "EXIT")
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "CASH", 500, 299, "ENTRY")


def test_an_earlier_buy_spends_cash_and_a_trim_below_the_minimum_is_dropped():
    rv = review(account(), [buy("AAA", 250, priority=1), buy("CCC", 250, priority=2)], facts(cash=60_000.0))  # room 40,000
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "APPROVED", None, 250, 250, "ENTRY")
    assert verdict(rv, "CCC") == Verdict("CCC", "BUY", "REFUSED", "MIN_ORDER", 250, 0, "ENTRY")  # cash cut it to 150 = 15,000 < 25,000


def test_max_order():
    rv = review(account(maxOrderInr=30000), [buy("AAA", 500)], facts())
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "TRIMMED", "MAX_ORDER", 500, 300, "ENTRY")


def test_min_order_new_is_the_lower_of_rupees_and_nav_share():
    assert verdict(review(account(), [buy("AAA", 200)], facts()), "AAA") == Verdict("AAA", "BUY", "REFUSED", "MIN_ORDER", 200, 0, "ENTRY")
    small = review(account(), [buy("AAA", 200)], facts(nav=500_000.0))  # 3% of 500,000 = 15,000 < 25,000
    assert verdict(small, "AAA") == Verdict("AAA", "BUY", "APPROVED", None, 200, 200, "ENTRY")
    assert small.limits.min_new_inr == pytest.approx(15_000.0)


def test_min_order_adjust_applies_to_a_ticker_already_held():
    f = facts(holdings=[held("AAA", 100)])
    assert verdict(review(account(), [buy("AAA", 150)], f), "AAA").status == "APPROVED"
    assert verdict(review(account(), [buy("AAA", 50)], f), "AAA") == Verdict("AAA", "BUY", "REFUSED", "MIN_ORDER", 50, 0, "ENTRY")


def test_max_orders_per_day_counts_sells_first_then_buys_by_priority_and_not_risk_sells_or_refusals():
    f = facts(holdings=[held("BBB", 300), held("DDD", 300)], surv=surveillance(exit_lists={"GSM": frozenset({"DDD"})}))
    proposal = [buy("CCC", 300, priority=2), buy("ZZZ", 300, priority=0), buy("AAA", 300, priority=1), sell("BBB", 300, priority=5)]
    rv = review(account(maxOrdersPerDay=2), proposal, f)
    assert [(v.ticker, v.status, v.rule) for v in rv.verdicts] == [
        ("DDD", "RISK_SELL", "RISK_SURVEILLANCE"), ("BBB", "APPROVED", None), ("ZZZ", "REFUSED", "NO_PRICE"), ("AAA", "APPROVED", None),
        ("CCC", "REFUSED", "MAX_ORDERS_PER_DAY")]
    assert [(o.ticker, o.qty) for o in rv.orders] == [("DDD", 300), ("BBB", 300), ("AAA", 300)]


@pytest.mark.parametrize("nav", [0.0, -50_000.0])
def test_no_capital_refuses_every_buy(nav):
    rv = review(account(), [buy("AAA", 300), buy("BBB", 300, priority=2)], facts(nav=nav, cash=0.0))
    assert rv.verdicts == (Verdict("AAA", "BUY", "REFUSED", "NO_CAPITAL", 300, 0, "ENTRY"),
                           Verdict("BBB", "BUY", "REFUSED", "NO_CAPITAL", 300, 0, "ENTRY"))


def test_a_buy_of_a_held_name_with_no_close_today_is_no_price_even_if_the_session_has_one():
    f = facts(holdings=[held("AAA", 100, close=None)], closes={"AAA": 100.0, "BBB": 100.0})
    rv = review(account(), [buy("AAA", 300)], f)
    assert rv.verdicts == (Verdict("AAA", "BUY", "REFUSED", "NO_PRICE", 300, 0, "ENTRY"),)
    assert rv.warnings == ("NO_ROW:AAA",)


@pytest.mark.parametrize("close", [100.0, None])  # None: suspended today, valued in NAV at its last close
def test_a_suspended_holding_fills_the_invested_and_heat_caps_as_a_priced_one(close):
    f = facts(holdings=[held("AAA", 4000, stop=90.0), held("DDD", 1000, close=close, stop=90.0)])  # 500,000 invested, 50,000 at risk
    full = review(account(maxInvestedPct=0.5), [buy("BBB", 500)], f)
    assert (verdict(full, "BBB").qty_out, verdict(full, "BBB").rule) == (0, "INVESTED_CAP")
    hot = review(account(heatCapPct=0.05), [buy("BBB", 500)], f)
    assert (verdict(hot, "BBB").qty_out, verdict(hot, "BBB").rule) == (0, "HEAT_CAP")


@pytest.mark.parametrize("mark", [None, float("nan"), -1.0])
def test_a_holding_with_neither_a_close_nor_a_value_is_an_adapter_fault(mark):
    with pytest.raises(ValueError, match="'AAA' has no close and no value"):
        review(account(), [], facts(nav=1e6, cash=0.0, holdings=[held("AAA", 100, close=None, mark=mark)]))


def test_max_orders_per_day_counts_strategy_sells_but_never_refuses_them():
    f = facts(holdings=[held("BBB", 300), held("CCC", 300)])
    rv = review(account(maxOrdersPerDay=1), [sell("BBB", 300), sell("CCC", 300, priority=2), buy("AAA", 300)], f)
    assert [(v.ticker, v.status, v.rule) for v in rv.verdicts] == [
        ("BBB", "APPROVED", None), ("CCC", "APPROVED", None), ("AAA", "REFUSED", "MAX_ORDERS_PER_DAY")]


# --- an approved buy shrinks the room of the buys after it (State.buy; QA mutation pass) ------------------------------
def test_an_approved_buy_uses_up_the_invested_room_of_the_next_buy():
    rv = review(account(maxInvestedPct=0.15), [buy("AAA", 1000, priority=1), buy("BBB", 1000, priority=2)], facts())
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "APPROVED", None, 1000, 1000, "ENTRY")  # 100,000 of the 150,000 cap
    assert verdict(rv, "BBB") == Verdict("BBB", "BUY", "TRIMMED", "INVESTED_CAP", 1000, 500, "ENTRY")  # 50,000 left


def test_an_approved_buy_adds_its_risk_down_to_the_stop_to_the_heat_of_the_next_buy():
    proposal = [buy("AAA", 1000, stop=30.0, priority=1), buy("BBB", 1000, stop=30.0, priority=2)]
    rv = review(account(), proposal, facts())  # heat cap 120,000; AAA takes 1000 x 70 = 70,000
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "APPROVED", None, 1000, 1000, "ENTRY")
    assert verdict(rv, "BBB") == Verdict("BBB", "BUY", "TRIMMED", "HEAT_CAP", 1000, 714, "ENTRY")  # 50,000 // 70


def test_an_approved_buy_spends_its_cost_and_its_charges_from_the_cash_room_of_the_next_buy():
    low_minimum = {"newInr": 1000, "adjustInr": 1000, "newPctOfNav": 0.03, "adjustPctOfNav": 0.015}
    f = facts(cash=50_000.0, charges=Rate(buy=0.01))  # room 30,000; AAA costs 10,000 + 100 charges
    rv = review(account(minOrder=low_minimum), [buy("AAA", 100, priority=1), buy("BBB", 250, priority=2)], f)
    assert verdict(rv, "AAA") == Verdict("AAA", "BUY", "APPROVED", None, 100, 100, "ENTRY")
    assert verdict(rv, "BBB") == Verdict("BBB", "BUY", "TRIMMED", "CASH", 250, 197, "ENTRY")  # 19,900 // 101


def test_an_approved_buy_adds_to_the_holding_the_name_cap_counts():
    """A second buy of one ticker in a proposal is BAD_ORDER, so the holding a buy adds is checked on the state itself."""
    state = State.start(account(), facts(), 1.0)
    state.buy(buy("AAA", 600))
    assert state.held["AAA"] == 600
    assert NameCap().apply(buy("AAA", 600), state) == (400, "NAME_CAP")  # LargeCap 10% of 1,000,000 at 100 = 1000 shares


def test_a_small_partial_sale_is_warned_about_and_never_blocked():
    """D27: a partial sale below the smallest top-up passed unremarked, though its charges weigh as much. It is a warning only: a sale
    lowers risk, so nothing blocks one."""
    small = review(account(), [sell("AAA", 20)], facts(holdings=[held("AAA", 500)]))  # Rs 2,000 of Rs 50,000
    assert (small.orders[0].qty, small.warnings) == (20, ("SMALL_SELL:AAA",))
    assert review(account(), [sell("AAA", 200)], facts(holdings=[held("AAA", 500)])).warnings == ()
    assert review(account(), [sell("AAA", 20)], facts(holdings=[held("AAA", 20)])).warnings == ()  # a full exit
