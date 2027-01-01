"""NAV, the time-weighted index and the NAV-jump warning (the cases of tests/app/test_risk_nav.py, against the core)."""

import pandas as pd
import pytest

from portfolio.core.valuation import flow_between, nav_row, positions_value


def prev(nav: float, twr: float = 1.0) -> dict:
    return {"nav": nav, "twr_index": twr}


def test_first_row_starts_the_index_at_one():
    row, jump = nav_row("2026-09-25", 400.0, 600.0, 0.0, None)
    assert (row["nav"], row["twr_index"], jump) == (1000.0, 1.0, False)


def test_deposit_and_withdrawal_do_not_move_the_index():
    assert nav_row("2026-09-25", 500.0, 1500.0, 1000.0, prev(1000.0))[0]["twr_index"] == pytest.approx(1.0)
    assert nav_row("2026-09-25", 300.0, 200.0, -500.0, prev(1000.0))[0]["twr_index"] == pytest.approx(1.0)


def test_market_gain_moves_the_index():
    assert nav_row("2026-09-25", 550.0, 550.0, 0.0, prev(1000.0, 1.0))[0]["twr_index"] == pytest.approx(1.1)


def test_nav_jump_warns_only_without_a_flow():
    assert nav_row("d", 800.0, 400.0, 0.0, prev(1000.0))[1]
    assert not nav_row("d", 800.0, 400.0, 200.0, prev(1000.0))[1]
    assert not nav_row("d", 700.0, 400.0, 0.0, prev(1000.0))[1]


def test_a_pandas_row_works_as_prev_and_gives_the_same_bits():
    row = pd.Series({"date": "2026-09-24", "nav": 1000.123, "twr_index": 1.0371234567})
    assert nav_row("2026-09-25", 612.34, 401.0, 0.0, row) == nav_row("2026-09-25", 612.34, 401.0, 0.0, row.to_dict())


def test_flow_between_takes_the_window_after_the_previous_run():
    flows = [("2026-09-22", 999.0), ("2026-09-23", 50.0), ("2026-09-24", -20.0), ("2026-09-25", -3.0), ("2026-09-26", 7.0)]
    assert flow_between(flows, "2026-09-22", "2026-09-25") == 50 - 20 - 3


def test_positions_value_names_tickers_without_a_close():
    total, missing = positions_value({"A": 10, "B": 2}, {"A": 5.0}, {"B": 7.0})
    assert (total, missing) == (64.0, ["B"])


def test_the_index_carries_on_after_all_the_money_was_taken_out():
    out, _ = nav_row("2026-01-02", 0.0, 0.0, -130000.0, prev(130000.0, 1.3))
    assert (out["nav"], out["twr_index"]) == (0.0, 1.3)
    assert nav_row("2026-01-05", 0.0, 50000.0, 50000.0, out)[0]["twr_index"] == 1.3


def test_a_move_of_exactly_the_alarms_size_is_not_above_it():
    """700 to 595 is -15% and a rounding hair more in floats (campaign suite 8)."""
    alarm = {nav: nav_row("2026-01-06", nav, 0.0, 0.0, {"nav": 700.0, "twr_index": 1.0})[1] for nav in (595.0, 594.99, 805.0, 805.01)}
    assert alarm == {595.0: False, 594.99: True, 805.0: False, 805.01: True}
