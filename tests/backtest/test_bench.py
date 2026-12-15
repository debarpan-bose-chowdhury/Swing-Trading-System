from backtest import bench


def test_the_synthetic_calendar_closes_weekends_and_the_fixed_national_holidays():
    cal = bench.calendar()
    assert cal.is_trading_day("2024-01-25")
    assert not cal.is_trading_day("2024-01-26")  # Republic Day, a Friday
    assert not cal.is_trading_day("2024-01-27")  # a Saturday
    assert not cal.is_trading_day("2025-08-15") and not cal.is_trading_day("2025-10-02") and not cal.is_trading_day("2025-12-25")
    assert cal.is_trading_day("2007-09-17") and cal.is_trading_day("2026-12-11")  # the world's first and last days trade
