"""marketdata.api.surveillance_lists: one day's stored ASM, GSM, trade-for-trade and price-band rows as the rules read them (the
Engine's surveillance stage and the backtest's proxy call it)."""

import pandas as pd

from marketdata.api import surveillance_lists

ROWS = pd.DataFrame([("ASM", "XYZ", "2"), ("ASM", "ABC", "1"), ("GSM", "QRS", "3"), ("T2T", "LMN", "BE"), ("T2T", "ZZZ", "BZ"), ("BAND", "BND", "5"),
                     ("BAND", "WIDE", "20")], columns=["list", "symbol", "stage"])  # fmt: skip


def test_one_days_stored_rows_as_the_rules_read_them():
    d = surveillance_lists(ROWS, "2026-09-25")
    assert d["asOf"] == "2026-09-25"
    assert d["asm"] == {"LT": {"XYZ": 2, "ABC": 1}, "ST": {}}  # the store keeps no ASM term
    assert d["gsm"] == {"QRS": 3}
    assert d["t2t"] == ["LMN", "ZZZ"]
    assert d["bandPct"] == {"BND": 5.0, "WIDE": 20.0}


def test_a_list_without_rows_that_day_is_empty():
    d = surveillance_lists(ROWS[ROWS.list == "BAND"], "2026-09-25")
    assert (d["asm"], d["gsm"], d["t2t"]) == ({"LT": {}, "ST": {}}, {}, [])
