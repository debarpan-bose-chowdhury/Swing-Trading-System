"""load_config's values: each number, name and date where it can be meant, and SERVES against what the providers implement."""

import json

import pytest

from marketdata.config import SERVES, build_sources, load_config
from marketdata.core.calendar import Calendar
from marketdata.credentials import CREDENTIALS
from marketdata.services.routing import DATASETS

NAN, INF = float("nan"), float("inf")


def load(tmp_path, key: str, value: object) -> dict:
    for part in reversed(key.split(".")):
        value = {part: value}
    f = tmp_path / "mine.json"
    f.write_text(json.dumps(value), encoding="utf-8")
    return load_config(f, env={})


@pytest.mark.parametrize(("key", "value"), [
    ("historyStart", "20070917"), ("historyStart", "2007-W38-1"), ("historyStart", None),
    ("session.finalAfterIST", "20"), ("session.finalAfterIST", "20:00+00:00"), ("session", None),
    ("lock.staleAfterHours", 0), ("lock.staleAfterHours", INF), ("lock.readerWaitSeconds", -5), ("lock.readerWaitSeconds", INF),
    ("sources.dailyBars.order", []), ("sources.dailyBars.order", ["yahoo", "yahoo"]), ("sources.dailyBars.order", ["niftyindices"]),
    ("sources.dailyBars.order", None), ("sources.dailyBars", None),
    ("limits.nse_files.callsPerSecond", 0), ("limits.nse_files.callsPerSecond", NAN), ("limits.nse_files.callsPerSecond", INF),
    ("limits.yahoo.minGapSeconds", -15), ("limits.yahoo.symbolsPerCall", 0), ("limits.yahoo.symbolsPerCall", 2.9),
    ("limits.yahoo.hourlyBudget", 0), ("limits.nse_files.hourlyBudget", "many"), ("limits.nse_files.historyStart", "yesterday"),
    ("breaker.tripAfter", 0), ("breaker.tripAfter", True), ("quality.minStocksPerDay", 0), ("quality.minStocksPerDay", NAN),
    ("quality.maxJumpWithoutAction", 35), ("quality.maxJumpWithoutAction", NAN), ("quality.rejectShareRollback", 20),
    ("quality.maxFailuresInRow", 0), ("quality.dormantAfterSessions", 2.5), ("sampleCheck.stocks", -5), ("sampleCheck.priceTol", 5),
    ("sampleCheck.volumeTol", -0.05), ("indices", []), ("indices", ["NIFTY 50", "NIFTY 50"]), ("tri", [""]),
    ("nseFiles", None), ("nseFiles.localDirs", [5]), ("mail.smtpPort", 70000), ("mail.recipients", [5]), ("paths.home", 5),
])
def test_a_value_no_one_can_mean_is_refused_by_its_key_and_file(tmp_path, key, value):
    with pytest.raises(ValueError, match="mine.json") as e:
        load(tmp_path, key, value)
    assert key in str(e.value)


@pytest.mark.parametrize(("key", "value"), [
    ("historyStart", "2010-01-04"), ("session.finalAfterIST", "19:30"), ("lock.readerWaitSeconds", 0), ("sources.dailyBars.order", ["nse_files"]),
    ("limits.yahoo.hourlyBudget", None), ("limits.yahoo.minGapSeconds", None), ("quality.maxJumpWithoutAction", 0.5), ("sampleCheck.stocks", 0),
    ("nseFiles.symbolChangeCopy", None),
])
def test_an_unusual_value_that_works_is_kept(tmp_path, key, value):
    got = load(tmp_path, key, value)
    for part in key.split("."):
        got = got[part]
    assert got == value


def test_two_buckets_with_one_floor_are_refused(tmp_path):
    rules = load_config(env={})["liveBuckets"]
    rules["capBuckets"][1]["minMarketCap"] = rules["capBuckets"][0]["minMarketCap"]
    with pytest.raises(ValueError, match=r"capBuckets\[1\].minMarketCap.*same floor"):
        load(tmp_path, "liveBuckets", rules)


def test_a_settings_file_that_holds_a_list_is_refused(tmp_path):
    f = tmp_path / "mine.json"
    f.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="mine.json: must hold an object of settings, got a list"):
        load_config(f, env={})


def test_serves_is_what_the_providers_implement():
    cfg = load_config(env={})
    built = build_sources(cfg, dict.fromkeys(CREDENTIALS, "JBSWY3DPEHPK3PXP"), calendar=Calendar({}))
    try:
        has = {ds: {n for n, s in built.registry.items() if isinstance(s, DATASETS[ds].protocol)} for ds in cfg["sources"]}
    finally:
        built.registry.pop("smartapi")  # never logged in: nothing to close
        built.close()
    assert has == {ds: set(names) for ds, names in SERVES.items()}
