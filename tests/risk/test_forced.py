"""The risk manager's own sells: surveillance exits on held strategy names, then the invested-cap cut, riskiest first."""

import math
from datetime import date, timedelta

import pytest

from risk.core.drawdown import volatility_cap
from risk.core.manager import Verdict, limits, review
from risk.core.ports import ProposedOrder
from tests.risk.factory import account, facts, held, surveillance


def risk_sells(rv) -> list[tuple[str, int, str]]:
    return [(o.ticker, o.qty, o.reason) for o in rv.orders if o.reason.startswith("RISK_")]


def days(n: int) -> list[str]:
    start = date(2026, 9, 1)
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def test_held_names_on_an_exit_list_are_sold_whole_and_other_lists_ignored():
    lists = {"GSM": frozenset({"AAA"}), "T2T": frozenset({"BBB"}), "ASM": frozenset({"CCC"})}
    f = facts(holdings=[held("CCC", 100), held("BBB", 200), held("AAA", 300)], surv=surveillance(exit_lists=lists))
    rv = review(account(), [], f)
    assert rv.orders == (ProposedOrder("AAA", "SELL", 300, "RISK_SURVEILLANCE", 0, None),
                         ProposedOrder("BBB", "SELL", 200, "RISK_SURVEILLANCE", 0, None))
    assert rv.verdicts == (Verdict("AAA", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 300, 300),
                           Verdict("BBB", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 200, 200))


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


def test_invested_above_a_capital_cap_below_nav_is_cut_as_risk_invested_cap():
    rv = review(account(capitalCapInr=200000), [], facts(nav=300_000.0, holdings=[held("AAA", 2500)]))  # 250,000 on a 200,000 base
    assert risk_sells(rv) == [("AAA", 500, "RISK_INVESTED_CAP")]


@pytest.mark.parametrize("twr", [[], [("2026-12-22", 100.0)]])
def test_no_or_one_day_of_history_leaves_every_cap_at_100_percent(twr):
    acc = account(volatilityCap={"targetPct": 0.10, "windowDays": 60})
    view = limits(acc, facts(holdings=[held("AAA", 9000)], twr=twr))
    assert (view.drawdown.cap, view.vol_cap_pct, view.invested_cap_pct) == (1.0, 1.0, 1.0)
    assert review(acc, [], facts(holdings=[held("AAA", 9000)], twr=twr)).orders == ()
