"""The risk manager's own sells: surveillance exits on held strategy names, then the invested-cap cut, riskiest first."""

import math
from datetime import date, timedelta

import pytest

from risk.core.drawdown import CapState, volatility_cap
from risk.core.manager import Caps, Verdict, limits, review
from risk.core.ports import ProposedOrder
from tests.risk.factory import account, buy, facts, held, sell, surveillance


def risk_sells(rv) -> list[tuple[str, int, str]]:
    return [(o.ticker, o.qty, o.reason) for o in rv.orders if o.reason.startswith("RISK_")]


def verdict_of(rv, ticker: str) -> Verdict:
    (found,) = [v for v in rv.verdicts if v.ticker == ticker]
    return found


def days(n: int) -> list[str]:
    start = date(2026, 9, 1)
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def test_held_names_on_an_exit_list_are_sold_whole_and_other_lists_ignored():
    lists = {"GSM": frozenset({"AAA"}), "T2T": frozenset({"BBB"}), "ASM": frozenset({"CCC"})}
    f = facts(holdings=[held("CCC", 100), held("BBB", 200), held("AAA", 300)], surv=surveillance(exit_lists=lists))
    rv = review(account(), [], f)
    assert rv.orders == (ProposedOrder("AAA", "SELL", 300, "RISK_SURVEILLANCE", 0, None),
                         ProposedOrder("BBB", "SELL", 200, "RISK_SURVEILLANCE", 0, None))
    assert rv.verdicts == (Verdict("AAA", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 300, 300, "RISK_SURVEILLANCE"),
                           Verdict("BBB", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 200, 200, "RISK_SURVEILLANCE"))


def test_only_the_lists_named_in_exit_on_force_a_sale():
    surv = {"blockEntryBandPct": 5, "exitOn": ["GSM"], "maxListAgeDays": 3}
    lists = {"GSM": frozenset({"AAA"}), "T2T": frozenset({"BBB"})}
    rv = review(account(surveillance=surv), [], facts(holdings=[held("AAA", 300), held("BBB", 200)], surv=surveillance(exit_lists=lists)))
    assert risk_sells(rv) == [("AAA", 300, "RISK_SURVEILLANCE")]


def test_a_stale_list_forces_no_exit():
    f = facts(holdings=[held("AAA", 300)], surv=surveillance(exit_lists={"GSM": frozenset({"AAA"})}, age_days=9))
    rv = review(account(), [], f)
    assert rv.orders == ()
    assert rv.warnings == ("SURVEILLANCE_STALE",)


def test_an_own_part_ticker_on_gsm_is_never_sold_and_is_flagged():
    f = facts(holdings=[held("AAA", 300)], own={"EEE"}, surv=surveillance(exit_lists={"GSM": frozenset({"EEE"})}))
    rv = review(account(), [], f)
    assert rv.orders == ()
    assert rv.warnings == ("OWN_PART_FLAGGED:EEE",)


def test_a_held_name_with_no_close_is_not_force_sold_and_warns_no_row():
    f = facts(holdings=[held("AAA", 300, close=None)], surv=surveillance(exit_lists={"GSM": frozenset({"AAA"})}))
    rv = review(account(maxInvestedPct=0.1), [], f)
    assert rv.orders == ()
    assert rv.warnings == ("NO_ROW:AAA",)


def test_the_cap_cut_sells_whole_names_riskiest_first_then_one_trim():
    # 600,000 invested, cap 25% of 1,000,000: AAA has no stop (riskiest), BBB risks 20,000, CCC 5,000
    f = facts(holdings=[held("CCC", 1000, stop=95.0), held("BBB", 2000, stop=90.0), held("AAA", 3000, stop=None)])
    rv = review(account(maxInvestedPct=0.25), [], f)
    assert risk_sells(rv) == [("AAA", 3000, "RISK_INVESTED_CAP"), ("BBB", 500, "RISK_INVESTED_CAP")]
    assert rv.limits.invested_cap_pct == 0.25


def test_surveillance_sales_count_before_the_cap_cut():
    lists = {"GSM": frozenset({"AAA"})}
    f = facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 2000)], surv=surveillance(exit_lists=lists))
    rv = review(account(maxInvestedPct=0.25), [], f)
    assert risk_sells(rv) == [("AAA", 3000, "RISK_SURVEILLANCE")]


def test_a_trim_below_the_adjust_minimum_is_not_made_and_warns_cap_not_reached():
    f = facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 3000)])
    rv = review(account(maxInvestedPct=0.595), [], f)  # 5,000 over the cap, adjust minimum 10,000
    assert rv.orders == ()
    assert rv.warnings == ("CAP_NOT_REACHED:5000",)


def test_ties_go_to_the_smaller_bucket_then_the_ticker():
    f = facts(holdings=[held("CCC", 1000, stop=None), held("AAA", 1000, stop=None), held("BBB", 1000, stop=None)],
              bucket={"AAA": "LargeCap", "BBB": "SmallCap", "CCC": "LargeCap"})
    assert risk_sells(review(account(maxInvestedPct=0.2), [], f)) == [("BBB", 1000, "RISK_INVESTED_CAP")]
    assert risk_sells(review(account(maxInvestedPct=0.1), [], f)) == [("BBB", 1000, "RISK_INVESTED_CAP"), ("AAA", 1000, "RISK_INVESTED_CAP")]


def test_equal_stop_risk_ties_the_same_way():
    f = facts(holdings=[held("AAA", 1000, stop=90.0), held("BBB", 1000, stop=90.0)], bucket={"AAA": "LargeCap", "BBB": "MidCap"})
    assert risk_sells(review(account(maxInvestedPct=0.1), [], f)) == [("BBB", 1000, "RISK_INVESTED_CAP")]


def test_the_drawdown_cap_binds_with_reason_risk_drawdown():
    f = facts(holdings=[held("AAA", 5000)], twr=[("2026-12-18", 100.0), ("2026-12-21", 80.0)])
    rv = review(account(), [], f)  # cushion: 3.33 x (0.30 - 0.20) / 0.80 = 0.41625 -> 83,750 over -> 838 shares
    assert rv.limits.drawdown.cap == pytest.approx(0.41625)
    assert rv.limits.invested_cap_pct == pytest.approx(0.41625)
    assert risk_sells(rv) == [("AAA", 838, "RISK_DRAWDOWN")]


def test_the_volatility_cap_binds_with_reason_risk_volatility():
    twr = [(d, 100.0 if i % 2 == 0 else 102.0) for i, d in enumerate(days(61))]
    acc = account(volatilityCap={"targetPct": 0.10, "windowDays": 60})
    cap = volatility_cap(0.10, 60, twr)
    rv = review(acc, [], facts(holdings=[held("AAA", 5000)], twr=twr))
    assert rv.limits.vol_cap_pct == pytest.approx(cap)
    assert risk_sells(rv) == [("AAA", math.ceil((500_000 - cap * 1_000_000) / 100), "RISK_VOLATILITY")]


def test_a_tie_between_caps_names_drawdown_first():
    twr = [("2026-12-18", 100.0), ("2026-12-21", 80.0)]
    rv = review(account(maxInvestedPct=0.41625), [], facts(holdings=[held("AAA", 5000)], twr=twr))
    assert risk_sells(rv) == [("AAA", 838, "RISK_DRAWDOWN")]


def test_a_capital_cap_below_nav_never_forces_a_sale_but_still_refuses_buys():
    f = facts(nav=300_000.0, holdings=[held("AAA", 2500)])  # 250,000 invested, above the 200,000 base but within NAV
    rv = review(account(capitalCapInr=200000), [buy("BBB", 100)], f)
    assert risk_sells(rv) == []
    assert rv.verdicts == (Verdict("BBB", "BUY", "REFUSED", "INVESTED_CAP", 100, 0, "ENTRY"),)


def test_the_cap_cut_measures_invested_against_the_cap_times_nav_not_the_capital_cap():
    f = facts(nav=300_000.0, holdings=[held("AAA", 2500)])  # 250,000 - 50% of 300,000 = 100,000 over -> 1,000 shares
    assert risk_sells(review(account(capitalCapInr=200000, maxInvestedPct=0.5), [], f)) == [("AAA", 1000, "RISK_INVESTED_CAP")]


def test_holdings_without_a_stop_go_first_larger_value_before_smaller_bucket():
    # 300,000 invested, cap 15%: 150,000 over; BBB (200,000, LargeCap) goes before AAA (100,000, SmallCap)
    f = facts(holdings=[held("AAA", 1000, stop=None), held("BBB", 2000, stop=None)], bucket={"AAA": "SmallCap", "BBB": "LargeCap"})
    assert risk_sells(review(account(maxInvestedPct=0.15), [], f)) == [("BBB", 1500, "RISK_INVESTED_CAP")]


def test_the_cap_cut_sells_only_what_is_left_after_the_strategy_sells():
    # 600,000 invested, cap 250,000: the strategy's CCC exit frees 100,000, so 250,000 is left, a trim of AAA (no stop)
    f = facts(holdings=[held("CCC", 1000, stop=95.0), held("BBB", 2000, stop=90.0), held("AAA", 3000, stop=None)])
    rv = review(account(maxInvestedPct=0.25), [sell("CCC", 1000)], f)
    assert rv.verdicts == (Verdict("AAA", "SELL", "RISK_SELL", "RISK_INVESTED_CAP", 2500, 2500, "RISK_INVESTED_CAP"),
                           Verdict("CCC", "SELL", "APPROVED", None, 1000, 1000, "EXIT"))


def test_a_cap_cut_on_a_name_the_strategy_partly_sells_is_one_sell_of_both():
    # 300,000 invested, cap 150,000: the strategy sells 1,000 of AAA, the cut 500 more of the 2,000 left
    rv = review(account(maxInvestedPct=0.15), [sell("AAA", 1000)], facts(holdings=[held("AAA", 3000, stop=None)]))
    assert rv.verdicts == (Verdict("AAA", "SELL", "RISK_SELL", "RISK_INVESTED_CAP", 1500, 1500, "RISK_INVESTED_CAP"),
                           Verdict("AAA", "SELL", "MERGED", "MERGED_INTO_RISK_SELL", 1000, 0, "EXIT"))
    assert risk_sells(rv) == [("AAA", 1500, "RISK_INVESTED_CAP")]


def test_the_cap_cut_counts_a_strategy_sell_only_as_approved_capped_at_held():
    # 400,000 invested, cap 250,000: BBB's sell counts as 1,000 held (100,000), own-part and unheld sells count nothing
    f = facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 1000)], own={"EEE"})
    proposal = [sell("BBB", 5000), sell("EEE", 10, priority=2), sell("ZZZ", 10, priority=3)]
    assert risk_sells(review(account(maxInvestedPct=0.25), proposal, f)) == [("AAA", 500, "RISK_INVESTED_CAP")]


def test_the_cap_cut_does_not_count_a_strategy_sell_refused_bad_order():
    f = facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 1000)])
    rv = review(account(maxInvestedPct=0.25), [buy("BBB", 10), sell("BBB", 1000, priority=0)], f)  # the sell repeats BBB
    assert risk_sells(rv) == [("AAA", 1500, "RISK_INVESTED_CAP")]


def test_halted_counts_no_strategy_sell_against_the_cap_cut():
    f = facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 1000)])
    rv = review(account(maxInvestedPct=0.25, tradingState="halted"), [sell("BBB", 1000)], f)
    assert rv.verdicts == (Verdict("AAA", "SELL", "REFUSED", "TRADING_STATE", 1500, 0, "RISK_INVESTED_CAP"),
                           Verdict("BBB", "SELL", "REFUSED", "TRADING_STATE", 1000, 0, "EXIT"))


@pytest.mark.parametrize("twr", [[], [("2026-12-22", 100.0)]])
def test_no_or_one_day_of_history_leaves_every_cap_at_100_percent(twr):
    acc = account(volatilityCap={"targetPct": 0.10, "windowDays": 60})
    view = limits(acc, facts(holdings=[held("AAA", 9000)], twr=twr))
    assert (view.drawdown.cap, view.vol_cap_pct, view.invested_cap_pct) == (1.0, 1.0, 1.0)
    assert review(acc, [], facts(holdings=[held("AAA", 9000)], twr=twr)).orders == ()


def test_a_nav_at_or_below_zero_forces_no_cap_cut_but_keeps_surveillance_exits():
    """Review finding: with NAV <= 0 the cap (a share of NAV) is 0, so the cut sold every priced holding."""
    f = facts(nav=0.0, cash=-500_000.0, holdings=[held("AAA", 3000, stop=90.0), held("BBB", 2000, stop=90.0)],
              surv=surveillance(exit_lists={"GSM": frozenset({"BBB"})}))
    rv = review(account(maxInvestedPct=0.25), [], f)
    assert [(o.ticker, o.qty) for o in rv.orders] == [("BBB", 2000)]
    assert "NO_CAPITAL" in rv.warnings


# --- QA mutation pass: the paisa threshold, the trim minimum, the riskiest-first order and the strategy's sells -------------
LOCKED = [("2026-12-18", 100.0), ("2026-12-21", 70.0)]  # cushion at a 30% drawdown: cap 0, so the excess is all that is invested


@pytest.mark.parametrize(("close", "sells"), [(0.005, []), (0.01, []), (0.02, [("AAA", 1, "RISK_DRAWDOWN")])])
def test_an_excess_of_a_paisa_or_less_cuts_nothing_and_more_than_a_paisa_cuts(close, sells):
    rv = review(account(), [], facts(holdings=[held("AAA", 1, close=close, stop=None)], twr=LOCKED))
    assert risk_sells(rv) == sells
    assert "CAP_NOT_REACHED" not in " ".join(rv.warnings)


@pytest.mark.parametrize("cap", [0.299999995, 0.300000005])  # 5,000.005 over (a paisa left after AAA), 4,999.995 over
def test_a_name_within_a_paisa_of_the_excess_is_sold_whole_and_a_paisa_left_cuts_nothing_more(cap):
    # AAA (no stop, 5,000) is below the 10,000 adjust minimum: only the whole-name rule sells it; BBB is next in line
    f = facts(holdings=[held("AAA", 50, stop=None), held("BBB", 3000, stop=90.0)])
    rv = review(account(maxInvestedPct=cap), [], f)
    assert risk_sells(rv) == [("AAA", 50, "RISK_INVESTED_CAP")]
    assert rv.warnings == ()


@pytest.mark.parametrize(("cap", "sells", "warnings"), [
    (0.59, [("AAA", 100, "RISK_INVESTED_CAP")], ()),  # 10,000 over: a trim of exactly the adjust minimum is made
    (0.59005, [("AAA", 100, "RISK_INVESTED_CAP")], ()),  # 9,950 over: rounded up to 100 shares = 10,000
    (0.59015, [], ("CAP_NOT_REACHED:9850",)),  # 9,850 over: 99 shares = 9,900, under the minimum
])
def test_the_trim_rounds_up_to_whole_shares_and_is_made_from_the_adjust_minimum(cap, sells, warnings):
    rv = review(account(maxInvestedPct=cap), [], facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 3000)]))
    assert risk_sells(rv) == sells
    assert rv.warnings == warnings


def test_ties_go_smallcap_then_midcap_then_largecap_whatever_the_ticker():
    f = facts(holdings=[held(t, 1000, stop=None) for t in ("AAA", "BBB", "CCC")],
              bucket={"AAA": "LargeCap", "BBB": "MidCap", "CCC": "SmallCap"})
    rv = review(account(maxInvestedPct=0.05), [], f)  # 300,000 invested, 250,000 over
    assert risk_sells(rv) == [("CCC", 1000, "RISK_INVESTED_CAP"), ("BBB", 1000, "RISK_INVESTED_CAP"), ("AAA", 500, "RISK_INVESTED_CAP")]


def test_a_holding_with_no_stop_goes_first_even_when_a_stopped_one_risks_more():
    # AAA has no stop but is worth 10,000; BBB risks 3000 x 50 = 150,000 down to its stop; 10,000 over
    f = facts(holdings=[held("AAA", 100, stop=None), held("BBB", 3000, stop=50.0)])
    assert risk_sells(review(account(maxInvestedPct=0.3), [], f)) == [("AAA", 100, "RISK_INVESTED_CAP")]


def test_the_cut_ranks_what_the_strategy_sells_leave():
    # 500,000 invested, cap 150,000: after the strategy sells 2,000 AAA, AAA has 100,000 left and BBB 200,000, so BBB goes first
    f = facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 2000, stop=None)])
    rv = review(account(maxInvestedPct=0.15), [sell("AAA", 2000)], f)
    assert rv.verdicts == (Verdict("BBB", "SELL", "RISK_SELL", "RISK_INVESTED_CAP", 1500, 1500, "RISK_INVESTED_CAP"),
                           Verdict("AAA", "SELL", "APPROVED", None, 2000, 2000, "EXIT"))


def test_a_strategy_sell_of_a_name_on_an_exit_list_is_not_counted_twice_against_the_cap():
    # AAA (300,000) leaves once, by the strategy's equal sell; BBB's 300,000 is still 150,000 over the cap
    f = facts(holdings=[held("AAA", 3000, stop=None), held("BBB", 3000, stop=None)], surv=surveillance(exit_lists={"GSM": frozenset({"AAA"})}))
    rv = review(account(maxInvestedPct=0.15), [sell("AAA", 3000)], f)
    assert rv.verdicts == (Verdict("BBB", "SELL", "RISK_SELL", "RISK_INVESTED_CAP", 1500, 1500, "RISK_INVESTED_CAP"),
                           Verdict("AAA", "SELL", "APPROVED", None, 3000, 3000, "EXIT"))


def test_a_strategy_sell_of_a_holding_with_no_close_frees_nothing_for_the_cut():
    f = facts(holdings=[held("AAA", 100, close=None), held("BBB", 3000, stop=None)], closes={"BBB": 100.0})
    rv = review(account(maxInvestedPct=0.25), [sell("AAA", 100)], f)  # 310,000 with AAA, which can't be sold today: 60,000 over
    assert risk_sells(rv) == [("BBB", 600, "RISK_INVESTED_CAP")]
    assert verdict_of(rv, "AAA") == Verdict("AAA", "SELL", "APPROVED", None, 100, 100, "EXIT")


def test_a_cap_a_suspended_holding_alone_breaks_sells_the_rest_and_says_what_is_left():
    f = facts(holdings=[held("AAA", 3000, close=None), held("BBB", 500)])
    rv = review(account(maxInvestedPct=0.1), [], f)  # 350,000 invested, cap 100,000
    assert risk_sells(rv) == [("BBB", 500, "RISK_INVESTED_CAP")]
    assert rv.warnings == ("NO_ROW:AAA", "CAP_NOT_REACHED:200000")


def test_a_tie_between_the_drawdown_and_the_volatility_cap_names_drawdown():
    tie = Caps(CapState(0.5, 0.1, 1.0, False, None, None, "DRAWDOWN"), 0.5, None)
    rv = review(account(), [], facts(holdings=[held("AAA", 6000)]), tie)  # 600,000 invested, cap 500,000
    assert risk_sells(rv) == [("AAA", 1000, "RISK_DRAWDOWN")]

