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
    assert sorted(refused(doc)) == sorted(f"{p}: must be a fraction in (0, 1], e.g. 0.10 for 10%" for p in (
        "nameCapPct.MidCap", "liquidity.maxParticipationPct.SmallCap", "minOrder.newPctOfNav", "volatilityCap.targetPct"))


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
        "surveillance.blockEntryBandPct: must be a price band in percent, > 0 and <= 100 (e.g. 5)",
        "volatilityCap.windowDays: must be >= 2",
    ])


def test_surveillance_lists_and_do_not_trade():
    doc = body(doNotTrade=["YESBANK", "YESBANK", ""])
    doc["surveillance"]["exitOn"] = ["GSM", "ESM"]
    assert sorted(refused(doc)) == sorted([
        "doNotTrade: YESBANK listed twice",
        "doNotTrade[2]: must be a non-empty symbol",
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
        "live.values: must be a .json path inside RISK_HOME (relative, no ..)",
        "live.startCapitalInr: not allowed on live (its capital is the account's NAV)",
        "live.since: missing",
        "paper[0].strategy: must be a strategy name (letters, digits, _)",
        "paper[0].values: must be a .json path inside RISK_HOME (relative, no ..)",
        "paper[0].startCapitalInr: must be > 0",
        "paper[1].values: must be a .json path inside RISK_HOME (relative, no ..)",
        "paper[1].startCapitalInr: missing",
    ])


def test_paper_names_are_unique_and_differ_from_live():
    entry = {"strategy": "simple", "pin": "0.3.x", "values": "values/simple.json", "startCapitalInr": 100000}
    shadow = dict(entry, strategy="live_rules", pin="1.0.x", values="values/live_rules.json")
    assert sorted(refused(body(paper=[entry, entry, shadow]))) == ["paper[1].strategy: simple is already a paper strategy",
                                                                   "paper[2].strategy: live_rules is the live strategy"]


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
