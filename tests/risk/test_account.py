"""account.json schema v1: the example parses; every bad key is refused by its path, all problems in one error; version pins."""

import copy
import json
from types import MappingProxyType

import pytest

from risk.core.account import Account, AccountError, Drawdown, StrategyRef, parse_account, pin_matches

EXAMPLE = {
    "version": 1,
    "live": {"strategy": "live_rules", "pin": "1.0.x", "values": "values/live_rules.json", "since": "2026-12-22"},
    "paper": [{"strategy": "simple", "pin": "0.3.x", "values": "values/simple.json", "startCapitalInr": 100000}],
    "tradingState": "active",
    "capitalCapInr": None,
    "drawdown": {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": None},
    "volatilityCap": {"targetPct": None, "windowDays": 60},
    "maxInvestedPct": 1.0,
    "heatCapPct": 0.12,
    "cashBufferPct": 0.02,
    "minOrder": {"newInr": 25000, "adjustInr": 10000, "newPctOfNav": 0.03, "adjustPctOfNav": 0.015},
    "maxOrderInr": None,
    "maxOrdersPerDay": None,
    "nameCapPct": {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06},
    "liquidity": {"advDays": 20, "maxParticipationPct": {"LargeCap": 0.01, "MidCap": 0.01, "SmallCap": 0.005}},
    "surveillance": {"blockEntryBandPct": 5, "exitOn": ["GSM", "T2T"], "maxListAgeDays": 3},
    "doNotTrade": [],
}

STEPS = {
    "kind": "steps",
    "levels": [{"drawdownPct": 0.10, "maxInvestedPct": 0.75}, {"drawdownPct": 0.15, "maxInvestedPct": 0.50},
               {"drawdownPct": 0.20, "maxInvestedPct": 0.25}, {"drawdownPct": 0.25, "maxInvestedPct": 0.0}],
    "reRiskAfterWeeks": 2,
    "rungsPerWeek": 1,
    "restartFrom": None,
}


def body(**changes: object) -> dict:
    """The example with top-level keys replaced (a value of ... removes the key)."""
    out = copy.deepcopy(EXAMPLE)
    for key, value in changes.items():
        if value is ...:
            out.pop(key)
        else:
            out[key] = value
    return out


def refused(doc: dict | str) -> list[str]:
    text = doc if isinstance(doc, str) else json.dumps(doc)
    with pytest.raises(AccountError) as caught:
        parse_account(text)
    return list(caught.value.problems)


def test_the_schema_example_parses():
    acc = parse_account(json.dumps(EXAMPLE))
    assert isinstance(acc, Account)
    assert acc.version == 1
    assert acc.live == StrategyRef("live_rules", "1.0.x", "values/live_rules.json", "2026-12-22", None)
    assert acc.paper == (StrategyRef("simple", "0.3.x", "values/simple.json", None, 100000.0),)
    assert acc.trading_state == "active" and acc.capital_cap_inr is None
    assert acc.drawdown == Drawdown("cushion", 0.30, 3.33, (), None, None, None)
    assert (acc.vol_target_pct, acc.vol_window_days) == (None, 60)
    assert (acc.max_invested_pct, acc.heat_cap_pct, acc.cash_buffer_pct) == (1.0, 0.12, 0.02)
    assert dict(acc.min_order) == {"newInr": 25000, "adjustInr": 10000, "newPctOfNav": 0.03, "adjustPctOfNav": 0.015}
    assert (acc.max_order_inr, acc.max_orders_per_day) == (None, None)
    assert dict(acc.name_cap_pct) == {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06}
    assert acc.liquidity_adv_days == 20
    assert dict(acc.liquidity_max_participation_pct) == {"LargeCap": 0.01, "MidCap": 0.01, "SmallCap": 0.005}
    assert (acc.surveillance_block_entry_band_pct, acc.surveillance_exit_on, acc.surveillance_max_list_age_days) == (5, ("GSM", "T2T"), 3)
    assert acc.do_not_trade == ()


def test_the_account_is_read_only():
    acc = parse_account(json.dumps(EXAMPLE))
    for mapping in (acc.min_order, acc.name_cap_pct, acc.liquidity_max_participation_pct):
        assert isinstance(mapping, MappingProxyType)
        with pytest.raises(TypeError):
            mapping["LargeCap"] = 1.0  # type: ignore[index]
    with pytest.raises(AttributeError):
        acc.heat_cap_pct = 0.5  # type: ignore[misc]


def test_the_steps_drawdown_parses():
    acc = parse_account(json.dumps(body(drawdown=STEPS)))
    assert acc.drawdown == Drawdown("steps", None, None, ((0.10, 0.75), (0.15, 0.50), (0.20, 0.25), (0.25, 0.0)), 2, 1, None)


def test_every_optional_and_nullable_value_set():
    paper = [{"strategy": "simple", "pin": "0.3.0", "values": "values/simple.json", "startCapitalInr": 100000, "since": "2026-12-01"}]
    doc = body(paper=paper, capitalCapInr=500000, maxOrderInr=60000, maxOrdersPerDay=4, doNotTrade=["YESBANK", "RCOM"],
               volatilityCap={"targetPct": 0.20, "windowDays": 60}, tradingState="sellsOnly",
               drawdown={"kind": "cushion", "maxDrawdownPct": 0.3, "multiplier": 3.33, "restartFrom": "2027-01-04"})
    doc["live"]["since"] = None
    acc = parse_account(json.dumps(doc))
    assert acc.paper[0].since == "2026-12-01" and acc.live.since is None
    assert (acc.capital_cap_inr, acc.max_order_inr, acc.max_orders_per_day) == (500000.0, 60000.0, 4)
    assert acc.do_not_trade == ("YESBANK", "RCOM") and acc.vol_target_pct == 0.20 and acc.trading_state == "sellsOnly"
    assert acc.drawdown.restart_from == "2027-01-04"
    no_restart = parse_account(json.dumps(body(drawdown={"kind": "cushion", "maxDrawdownPct": 0.3, "multiplier": 3.33})))
    assert no_restart.drawdown.restart_from is None
    assert parse_account(json.dumps(body(paper=[]))).paper == ()


def test_invalid_json_is_refused_never_read_as_defaults():
    half_saved = json.dumps(EXAMPLE)[:200]
    problems = refused(half_saved)
    assert len(problems) == 1 and problems[0].startswith("account: not valid JSON (line 1, column")
    assert refused("") == [problems[0].split(" (")[0] + " (line 1, column 1: Expecting value)"]
    assert refused("[1, 2]") == ["account: must be a JSON object"]
    assert refused(json.dumps(EXAMPLE).replace("0.12", "NaN")) == ["account: not valid JSON (NaN is not a number)"]
    assert refused("[" * 100_000 + "]" * 100_000) == ["account: not valid JSON (nested too deeply)"]


def test_unknown_keys_are_refused_by_path():
    doc = body(ladder={"levels": []})
    doc["liquidity"]["advDay"] = 20
    doc["live"]["startCapital"] = 1
    assert sorted(refused(doc)) == ["unknown key: ladder", "unknown key: liquidity.advDay", "unknown key: live.startCapital"]


def test_a_key_given_twice_is_refused():
    text = json.dumps(EXAMPLE).replace('"heatCapPct": 0.12', '"heatCapPct": 0.12, "heatCapPct": 0.5')
    assert refused(text) == ["heatCapPct: given twice"]


def test_missing_keys_are_refused_by_path():
    doc = body(heatCapPct=..., surveillance={"blockEntryBandPct": 5, "exitOn": ["GSM"]})
    assert sorted(refused(doc)) == ["heatCapPct: missing", "surveillance.maxListAgeDays: missing"]


def test_wrong_types_are_refused_by_path():
    doc = body(heatCapPct="0.12", maxOrdersPerDay=2.5, doNotTrade="YESBANK", paper={}, live=[], tradingState=True,
               volatilityCap={"targetPct": None, "windowDays": True})
    assert sorted(refused(doc)) == sorted([
        "heatCapPct: must be a number",
        "maxOrdersPerDay: must be a whole number or null",
        "doNotTrade: must be a list of symbols",
        "paper: must be a list",
        "live: must be an object",
        'tradingState: must be one of "active", "sellsOnly", "halted"',
        "volatilityCap.windowDays: must be a whole number",
    ])


@pytest.mark.parametrize(("key", "value"), [("heatCapPct", 1.5), ("maxInvestedPct", 0), ("cashBufferPct", -0.02), ("heatCapPct", 12)])
def test_a_percentage_outside_zero_to_one_is_refused(key, value):
    assert refused(body(**{key: value})) == [f"{key}: must be a fraction in (0, 1], e.g. 0.10 for 10%"]


def test_nested_percentages_are_refused_by_path():
    doc = body()
    doc["nameCapPct"]["MidCap"] = 8
    doc["liquidity"]["maxParticipationPct"]["SmallCap"] = 0
    doc["minOrder"]["newPctOfNav"] = 3
    doc["volatilityCap"]["targetPct"] = 20
    assert sorted(refused(doc)) == sorted([*(f"{p}: must be a fraction in (0, 1], e.g. 0.10 for 10%" for p in (
        "nameCapPct.MidCap", "liquidity.maxParticipationPct.SmallCap", "minOrder.newPctOfNav")),
        "volatilityCap.targetPct: must be a fraction in (0, 1], e.g. 0.10 for 10%, or null"])


def test_a_participation_or_list_age_no_one_means_is_refused():
    doc = body()
    doc["liquidity"]["maxParticipationPct"].update(LargeCap=0.25, MidCap=1)  # 1 typed for 1%
    doc["surveillance"]["maxListAgeDays"] = 31
    assert sorted(refused(doc)) == ["liquidity.maxParticipationPct.MidCap: must be at most 0.25 (a fraction: 0.01 is 1%)",
                                    "surveillance.maxListAgeDays: must be <= 30"]


def test_buckets_must_be_exactly_the_three():
    doc = body(nameCapPct={"LargeCap": 0.1, "MidCap": 0.08})
    doc["liquidity"]["maxParticipationPct"]["MicroCap"] = 0.001
    assert sorted(refused(doc)) == ["nameCapPct.SmallCap: missing", "unknown key: liquidity.maxParticipationPct.MicroCap"]


def test_rupee_figures_and_counts_must_be_positive():
    doc = body(capitalCapInr=0, maxOrderInr=-1, maxOrdersPerDay=0)
    doc["minOrder"]["newInr"] = 0
    doc["liquidity"]["advDays"] = 0
    doc["surveillance"]["maxListAgeDays"] = -1
    doc["surveillance"]["blockEntryBandPct"] = 0
    doc["volatilityCap"]["windowDays"] = 1
    assert sorted(refused(doc)) == sorted([
        "capitalCapInr: must be > 0 or null",
        "maxOrderInr: must be > 0 or null",
        "maxOrdersPerDay: must be >= 1 or null",
        "minOrder.newInr: must be > 0",
        "liquidity.advDays: must be >= 1",
        "surveillance.maxListAgeDays: must be >= 0",
        "surveillance.blockEntryBandPct: must be one of 2, 5, 10, 20 (percent, not a fraction)",
        "volatilityCap.windowDays: must be >= 2",
    ])


def test_surveillance_lists_and_do_not_trade():
    doc = body(doNotTrade=["YESBANK", "YESBANK", ""])
    doc["surveillance"]["exitOn"] = ["GSM", "ESM"]
    assert sorted(refused(doc)) == sorted([
        "doNotTrade: YESBANK listed twice",
        "doNotTrade[2]: must be an NSE symbol in capitals",
        'surveillance.exitOn[1]: must be one of "GSM", "T2T"',
    ])


def test_version_must_be_one():
    assert refused(body(version=2)) == ["version: must be 1 (the schema this risk manager reads)"]


def test_max_drawdown_pct_must_be_below_one():
    for value in (1.0, 0, 1.2):
        dd = {"kind": "cushion", "maxDrawdownPct": value, "multiplier": 3.33}
        assert refused(body(drawdown=dd)) == ["drawdown.maxDrawdownPct: must be a fraction in (0, 1), e.g. 0.30 for 30%"]


def test_cushion_needs_a_positive_multiplier_and_refuses_steps_keys():
    dd = {"kind": "cushion", "maxDrawdownPct": 0.3, "multiplier": 0, "levels": [], "reRiskAfterWeeks": 2}
    assert sorted(refused(body(drawdown=dd))) == ["drawdown.multiplier: must be > 0", "unknown key: drawdown.levels",
                                                  "unknown key: drawdown.reRiskAfterWeeks"]
    assert sorted(refused(body(drawdown={"kind": "cushion"}))) == ["drawdown.maxDrawdownPct: missing", "drawdown.multiplier: missing"]


def test_drawdown_kind_must_be_known():
    assert refused(body(drawdown={"kind": "ladder", "maxDrawdownPct": 0.3})) == ['drawdown.kind: must be "cushion" or "steps"']
    assert refused(body(drawdown={})) == ["drawdown.kind: missing"]


def test_steps_with_descending_drawdowns_are_refused():
    dd = copy.deepcopy(STEPS)
    dd["levels"][1]["drawdownPct"] = 0.05
    assert refused(body(drawdown=dd)) == ["drawdown.levels[1].drawdownPct: must be above the level before (0.1)"]


def test_steps_rules_are_refused_by_path():
    dd = copy.deepcopy(STEPS)
    dd["levels"][2]["maxInvestedPct"] = 0.6
    dd["levels"][1]["maxInvestedPct"] = 0.0
    dd["levels"][3]["drawdownPct"] = 1.0
    dd["levels"][0]["extra"] = 1
    dd["reRiskAfterWeeks"] = 0
    dd["multiplier"] = 3
    del dd["rungsPerWeek"]
    assert sorted(refused(body(drawdown=dd))) == sorted([
        "drawdown.levels[1].maxInvestedPct: only the last level may be 0",
        "drawdown.levels[2].maxInvestedPct: must be below the level before (0.0)",
        "drawdown.levels[3].drawdownPct: must be a fraction in (0, 1), e.g. 0.30 for 30%",
        "unknown key: drawdown.levels[0].extra",
        "drawdown.reRiskAfterWeeks: must be >= 1",
        "drawdown.rungsPerWeek: missing",
        "unknown key: drawdown.multiplier",
    ])


def test_steps_take_one_to_six_levels():
    many = [{"drawdownPct": 0.05 * (i + 1), "maxInvestedPct": 1 - 0.1 * (i + 1)} for i in range(7)]
    assert refused(body(drawdown=dict(STEPS, levels=many))) == ["drawdown.levels: must hold 1 to 6 levels"]
    assert refused(body(drawdown=dict(STEPS, levels=[]))) == ["drawdown.levels: must hold 1 to 6 levels"]
    one = parse_account(json.dumps(body(drawdown=dict(STEPS, levels=[{"drawdownPct": 0.25, "maxInvestedPct": 0}]))))
    assert one.drawdown.levels == ((0.25, 0.0),)


def test_dates_must_be_iso_days_or_null():
    doc = body(drawdown={"kind": "cushion", "maxDrawdownPct": 0.3, "multiplier": 3.33, "restartFrom": "04/01/2027"})
    doc["live"]["since"] = "2026-02-30"
    assert sorted(refused(doc)) == ["drawdown.restartFrom: must be a date YYYY-MM-DD or null", "live.since: must be a date YYYY-MM-DD or null"]


def test_strategy_refs_are_checked():
    live = {"strategy": "live_rules", "pin": "1.0", "values": "/abs/values.json", "startCapitalInr": 100000}
    paper = [{"strategy": "", "pin": "0.3.x", "values": "../outside.json", "startCapitalInr": 0},
             {"strategy": "simple", "pin": "0.3.x", "values": "values/simple.txt"}]
    assert sorted(refused(body(live=live, paper=paper))) == sorted([
        "live.pin: must be x.y.z or x.y.x (e.g. 1.0.x)",
        "live.values: must be a .json path under values/ inside RISK_HOME (relative, no ..), its name of letters, digits, _ and -",
        "live.startCapitalInr: not allowed on live (its capital is the account's NAV)",
        "live.since: missing",
        "paper[0].strategy: must be a strategy name (letters, digits, _)",
        "paper[0].values: must be a .json path under values/ inside RISK_HOME (relative, no ..), its name of letters, digits, _ and -",
        "paper[0].startCapitalInr: must be > 0",
        "paper[1].values: must be a .json path under values/ inside RISK_HOME (relative, no ..), its name of letters, digits, _ and -",
        "paper[1].startCapitalInr: missing",
    ])


def test_paper_entries_are_unique_by_strategy_and_settings_and_differ_from_live():
    entry = {"strategy": "simple", "pin": "0.3.x", "values": "values/simple.json", "startCapitalInr": 100000}
    shadow = dict(entry, strategy="live_rules", pin="1.0.x", values="values/live_rules.json")
    assert sorted(refused(body(paper=[entry, entry, shadow]))) == [
        "paper[1]: simple.simple (strategy and settings file, case ignored) is already a paper entry",
        "paper[2]: live_rules.live_rules is the live entry (the same strategy and settings file, case ignored)"]


def test_paper_may_run_the_live_strategy_with_other_settings():
    other = {"strategy": "live_rules", "pin": "1.0.x", "values": "values/other.json", "startCapitalInr": 100000}
    same_name = dict(other, values="values/more/other.json")  # another folder, the same file name: the same label
    account = parse_account(json.dumps(body(paper=[other])))
    assert [p.label for p in account.paper] == ["live_rules.other"]
    assert account.live.label == "live_rules.live_rules"
    assert account.strategies == ("live_rules",)  # the code lock is per strategy: one fingerprint
    assert refused(body(paper=[other, same_name])) == ["paper[1]: live_rules.other (strategy and settings file, case ignored) is already a paper entry"]


def test_every_problem_is_in_one_error():
    doc = body(ladder=1, heatCapPct=2, version=3)
    with pytest.raises(AccountError) as caught:
        parse_account(json.dumps(doc))
    err = caught.value
    assert isinstance(err, ValueError) and len(err.problems) == 3
    assert str(err).splitlines() == ["account.json refused (3 problems):", *(f"  {p}" for p in err.problems)]


@pytest.mark.parametrize(("pin", "version", "ok"), [
    ("1.0.x", "1.0.7", True), ("1.0.x", "1.1.0", False), ("1.0.3", "1.0.3", True), ("1.0.3", "1.0.4", False),
    ("1.0.x", "1.0.0", True), ("0.3.x", "0.3.12", True), ("1.0.x", "2.0.0", False), ("1.0.x", "1.0", False),
    ("1.0.x", "1.0.x", False), ("1.x", "1.0.0", False), ("1.0.x", "1.0.7-rc1", False),
])
def test_pin_matches(pin, version, ok):
    assert pin_matches(pin, version) is ok


@pytest.mark.parametrize("symbol", ["yesbank", "YES BANK", " RCOM", "-RCOM", "RCOM.NS", "RÉLIANCE", 5, None])
def test_do_not_trade_takes_nse_symbols_in_capitals(symbol):
    assert refused(body(doNotTrade=["YESBANK", symbol])) == ["doNotTrade[1]: must be an NSE symbol in capitals"]


def test_do_not_trade_accepts_symbols_with_ampersand_hyphen_and_digits():
    acc = parse_account(json.dumps(body(doNotTrade=["M&M", "BAJAJ-AUTO", "3MINDIA", "L&TFH"])))
    assert acc.do_not_trade == ("M&M", "BAJAJ-AUTO", "3MINDIA", "L&TFH")


def test_a_number_too_large_is_refused_by_path_at_every_depth():
    huge = "1" + "0" * 400
    text = json.dumps(body(capitalCapInr=0, maxOrdersPerDay=0, doNotTrade=["HUGE"]))
    for key in ("capitalCapInr", "maxOrdersPerDay"):
        text = text.replace(f'"{key}": 0', f'"{key}": {huge}')
    text = text.replace('"newInr": 25000', f'"newInr": {huge}').replace('"advDays": 20', f'"advDays": -{huge}')
    text = text.replace('"HUGE"', huge).replace('"version": 1', f'"version": {huge}')
    text = text.replace('"heatCapPct": 0.12', '"heatCapPct": 1e400').replace('"maxDrawdownPct": 0.3', f'"maxDrawdownPct": {huge}.5')
    assert sorted(refused(text)) == sorted(f"{p}: number too large" for p in (
        "capitalCapInr", "maxOrdersPerDay", "minOrder.newInr", "liquidity.advDays", "doNotTrade[0]", "version", "heatCapPct",
        "drawdown.maxDrawdownPct"))


def test_a_huge_number_in_a_list_or_for_an_object_is_reported_once():
    huge = "1" + "0" * 400
    text = json.dumps(body(paper=["P"], live="L")).replace('"P"', huge).replace('"L"', huge)
    assert sorted(refused(text)) == ["live: number too large", "paper[0]: number too large"]


@pytest.mark.parametrize("band", [0, 0.05, 3, 100, 5.5])
def test_the_entry_block_band_is_an_nse_price_band_in_percent(band):
    doc = body()
    doc["surveillance"]["blockEntryBandPct"] = band
    assert refused(doc) == ["surveillance.blockEntryBandPct: must be one of 2, 5, 10, 20 (percent, not a fraction)"]


@pytest.mark.parametrize("band", [2, 5, 10, 20, 10.0])
def test_every_nse_price_band_is_accepted(band):
    doc = body()
    doc["surveillance"]["blockEntryBandPct"] = band
    assert parse_account(json.dumps(doc)).surveillance_block_entry_band_pct == band


@pytest.mark.parametrize("path", ["live_rules.json", "other/live_rules.json", "valuesx/live_rules.json", "values\\live_rules.json",
                                  "./values/live_rules.json"])
def test_values_files_live_under_values(path):
    doc = body()
    doc["live"]["values"] = path
    assert refused(doc) == ["live.values: must be a .json path under values/ inside RISK_HOME (relative, no ..), its name of letters, digits, _ and -"]


def test_values_under_values_must_still_stay_inside():
    doc = body()
    doc["live"]["values"] = "values/../../secret.json"
    doc["paper"][0]["values"] = "values/simple.txt"
    rule = "must be a .json path under values/ inside RISK_HOME (relative, no ..), its name of letters, digits, _ and -"
    assert sorted(refused(doc)) == [f"live.values: {rule}", f"paper[0].values: {rule}"]


def test_nullable_fields_say_or_null():
    doc = body(capitalCapInr="x", maxOrderInr=0, maxOrdersPerDay="x",
               drawdown={"kind": "cushion", "maxDrawdownPct": 0.3, "multiplier": 3.33, "restartFrom": 5})
    doc["volatilityCap"]["targetPct"] = 1.5
    doc["live"]["since"] = "x"
    doc["paper"][0]["since"] = "2026-13-01"
    assert sorted(refused(doc)) == sorted([
        "capitalCapInr: must be a number or null",
        "maxOrderInr: must be > 0 or null",
        "maxOrdersPerDay: must be a whole number or null",
        "drawdown.restartFrom: must be a date YYYY-MM-DD or null",
        "volatilityCap.targetPct: must be a fraction in (0, 1], e.g. 0.10 for 10%, or null",
        "live.since: must be a date YYYY-MM-DD or null",
        "paper[0].since: must be a date YYYY-MM-DD or null",
    ])
    doc = body(capitalCapInr=-1, maxOrdersPerDay=0)
    doc["volatilityCap"]["targetPct"] = "high"
    assert sorted(refused(doc)) == ["capitalCapInr: must be > 0 or null", "maxOrdersPerDay: must be >= 1 or null",
                                    "volatilityCap.targetPct: must be a number or null"]


def test_an_integer_past_pythons_digit_limit_is_refused_not_a_crash():
    """Regression: an integer of more than 4,300 digits raised ValueError from int() instead of an AccountError."""
    text = json.dumps(body(capitalCapInr=0)).replace('"capitalCapInr": 0', '"capitalCapInr": ' + "1" * 5000)
    assert refused(text) == ["capitalCapInr: number too large"]


def test_steps_last_level_must_be_zero():
    dd = copy.deepcopy(STEPS)
    dd["levels"] = dd["levels"][:3]
    assert refused(body(drawdown=dd)) == ["drawdown.levels[2].maxInvestedPct: the last level must be 0 (it locks until a restartFrom)"]


@pytest.mark.parametrize("values", ["values/my file.json", "values/a.b.json", "values/é.json", "values/.json"])
def test_a_settings_file_name_that_would_make_an_unsafe_label_is_refused(values):
    """An entry's label (strategy.settings) names a paper portfolio, its folder and its memory file: letters, digits, _ and - only."""
    other = {"strategy": "live_rules", "pin": "1.0.x", "values": values, "startCapitalInr": 100000}
    assert refused(body(paper=[other])) == ["paper[0].values: must be a .json path under values/ inside RISK_HOME (relative, no ..), its "
                                            "name of letters, digits, _ and -"]


def test_paper_labels_that_differ_only_in_case_are_one_entry():
    """Windows folders ignore case: paper-live_rules.Other and paper-live_rules.other would share one."""
    a = {"strategy": "live_rules", "pin": "1.0.x", "values": "values/Other.json", "startCapitalInr": 100000}
    b = dict(a, values="values/other.json")
    assert refused(body(paper=[a, b])) == ["paper[1]: live_rules.other (strategy and settings file, case ignored) is already a paper entry"]
