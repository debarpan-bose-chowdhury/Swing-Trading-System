"""The agreement check: two sources' bars for the same stock-days, compared within a price and a volume tolerance."""

import math

import pandas as pd

from marketdata.services.agreement import AgreementReport, compare


def bars(rows):
    """rows: (symbol, date, close, volume); open, high and low equal the close."""
    return pd.DataFrame(
        [{"symbol": s, "date": d, "open": c, "high": c, "low": c, "close": c, "volume": v} for s, d, c, v in rows],
    )


def test_agreement_tolerances():
    a = bars([("AAA", "2024-01-02", 100.0, 1000), ("BBB", "2024-01-02", 100.0, 1000), ("CCC", "2024-01-02", 100.0, 1000)])
    b = bars([("AAA", "2024-01-02", 100.4, 1040), ("BBB", "2024-01-02", 100.6, 1000), ("CCC", "2024-01-02", 100.0, 1060)])
    report = compare(a, b)
    assert isinstance(report, AgreementReport)
    assert report.matched == 3
    assert report.agreeing == 1  # AAA: 0.4% close and 4% volume agree
    assert math.isclose(report.share, 1 / 3)
    bad = report.mismatches
    assert set(zip(bad.symbol, bad.column, strict=True)) == {("BBB", "open"), ("BBB", "high"), ("BBB", "low"), ("BBB", "close"), ("CCC", "volume")}


def test_agreement_only_overlapping_rows_and_symmetric():
    a = bars([("AAA", "2024-01-02", 100.0, 1000), ("AAA", "2024-01-03", 101.0, 1000)])
    b = bars([("AAA", "2024-01-03", 101.0, 1000), ("ZZZ", "2024-01-03", 5.0, 10)])
    assert compare(a, b).matched == 1
    assert compare(a, b).share == 1.0
    x = bars([("AAA", "2024-01-02", 100.0, 1000)])
    y = bars([("AAA", "2024-01-02", 100.6, 1000)])
    assert compare(x, y).agreeing == compare(y, x).agreeing == 0


def test_agreement_nothing_overlaps():
    report = compare(bars([("AAA", "2024-01-02", 1.0, 1)]), bars([("BBB", "2024-01-02", 1.0, 1)]))
    assert report.matched == 0 and report.mismatches.empty and math.isnan(report.share)


def test_agreement_null_on_one_side_disagrees():
    a = bars([("AAA", "2024-01-02", 100.0, 1000)])
    b = bars([("AAA", "2024-01-02", 100.0, 1000)]).assign(close=float("nan"))
    assert list(compare(a, b).mismatches.column) == ["close"]


def test_agreement_duplicate_keys_dropped_keeping_first():
    a = bars([("AAA", "2024-01-02", 100.0, 1000), ("AAA", "2024-01-02", 150.0, 1000)])
    b = bars([("AAA", "2024-01-02", 100.0, 1000), ("AAA", "2024-01-02", 90.0, 1000)])
    report = compare(a, b)
    assert report.matched == 1 and report.agreeing == 1
