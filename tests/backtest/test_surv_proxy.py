"""surv_proxy --snapshot: each day's surveillance lists the market data store holds, written for --calibrate."""

import json

import pandas as pd
import pytest

from backtest import surv_proxy
from tests.backtest.helpers import Market

DAYS = ["2026-12-01", "2026-12-02", "2026-12-03"]


def lists_store(home) -> Market:
    """Three stored days: on the third the ASM list was empty (its newest rows are the second day's)."""
    rows = [
        (DAYS[0], "ASM", "AAA", "1"),
        (DAYS[0], "T2T", "BBB", "BE"),
        (DAYS[0], "BAND", "BBB", "5"),
        (DAYS[1], "ASM", "AAA", "2"),
        (DAYS[1], "GSM", "CCC", "1"),
        (DAYS[2], "T2T", "BBB", "BZ"),
    ]
    return Market(home).write(surveillance=pd.DataFrame(rows, columns=["date", "list", "symbol", "stage"]))


def test_snapshot_writes_each_stored_day_from_the_store(tmp_path):
    """--snapshot copied app/data/risk/surveillance/surveillance_*.json, which app.services.surveillance no longer writes (the lists are in
    the store), so it found nothing and --calibrate had no snapshots. It now writes every stored day's lists from the store."""
    md = lists_store(tmp_path / "marketdata").open()
    cfg = {"paths": {"data": str(tmp_path / "data")}}
    assert surv_proxy.snapshot(cfg, md) == 3
    folder = tmp_path / "data" / "surveillance"
    assert sorted(f.name for f in folder.iterdir()) == [f"surveillance_{d}.json" for d in DAYS]
    third = json.loads((folder / f"surveillance_{DAYS[2]}.json").read_text(encoding="utf-8"))
    assert third == {"asOf": DAYS[2], "asm": {"LT": {}, "ST": {}}, "gsm": {}, "t2t": ["BBB"], "bandPct": {}}
    first = json.loads((folder / f"surveillance_{DAYS[0]}.json").read_text(encoding="utf-8"))
    assert (first["asm"], first["bandPct"]) == ({"LT": {"AAA": 1}, "ST": {}}, {"BBB": 5.0})
    assert surv_proxy.load_snapshots(folder) == {
        DAYS[0]: {"asm": {"AAA"}, "t2t": {"BBB"}},
        DAYS[1]: {"asm": {"AAA"}, "t2t": set()},
        DAYS[2]: {"asm": set(), "t2t": {"BBB"}},
    }


def test_snapshot_of_a_store_without_lists_writes_nothing(tmp_path):
    md = Market(tmp_path / "marketdata").write(caps=pd.DataFrame([("AAA", DAYS[0], 1e9)], columns=["symbol", "date", "market_cap"])).open()
    assert surv_proxy.snapshot({"paths": {"data": str(tmp_path / "data")}}, md) == 0
    assert list((tmp_path / "data" / "surveillance").iterdir()) == []


def test_load_snapshots_skips_an_old_app_file_with_a_failed_source(tmp_path):
    old = {"asOf": DAYS[0], "sources": {"ASM": "ok", "GSM": "failed"}, "asm": {"LT": {"AAA": 1}, "ST": {}}, "t2t": []}
    (tmp_path / f"surveillance_{DAYS[0]}.json").write_text(json.dumps(old), encoding="utf-8")
    good = {**old, "asOf": DAYS[1], "sources": {"ASM": "ok"}}
    (tmp_path / f"surveillance_{DAYS[1]}.json").write_text(json.dumps(good), encoding="utf-8")
    assert surv_proxy.load_snapshots(tmp_path) == {DAYS[1]: {"asm": {"AAA"}, "t2t": set()}}


def test_a_snapshot_with_a_key_named_twice_is_refused_naming_it(tmp_path):
    """CONVENTIONS §5: load_snapshots read with json.loads, so a key named twice kept its last value silently."""
    (tmp_path / "surveillance_2026-01-05.json").write_text('{"asOf": "2026-01-05", "asOf": "2026-01-06"}', encoding="utf-8")
    with pytest.raises(ValueError, match=r"surveillance_2026-01-05\.json: asOf: named twice in one object"):
        surv_proxy.load_snapshots(tmp_path)
