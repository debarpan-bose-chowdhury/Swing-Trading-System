"""Suite 2, wrong settings (S2-EV-nnn, S2-HL-nnn, S2-BT-nnn): suite 1 found settings of the wrong type accepted in four layers.

One row is one case: a change to the packaged settings file and what must come of it. A bad value must be refused with a message that
names its key (a person fixes the file from that line alone) and never with a traceback; a good value at the edge must be accepted.
The changed document lives in the case's scratch folder; the packaged files and the homes are never written.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from tests.campaign.bench import REPO, Context, case, check

DROP = object()  # the row takes the key out
INF, NAN = float("inf"), float("nan")
OK = ""  # the value must be accepted


def changed(doc: dict, path: str, value: object) -> dict:
    """A copy of doc with the value at path ("tax.schedule.0.from") set, or taken out (DROP)."""
    doc = json.loads(json.dumps(doc))
    *way, last = path.split(".")
    at = doc
    for k in way:
        at = at[int(k)] if isinstance(at, list) else at[k]
    key = int(last) if isinstance(at, list) else last
    if value is DROP:
        del at[key]
    else:
        at[key] = value
    return doc


def judge(refused: bool, said: str, names: str, path: str, value: object) -> None:
    shown = "left out" if value is DROP else f"= {value!r}"
    if names == OK:
        check(not refused, f"{path} {shown} is valid but was refused: {said[-400:]}", "accept it")
        return
    check(refused, f"{path} {shown} was accepted", f"refuse it, naming {names}")
    check("Traceback" not in said, f"{path} {shown} ended in a traceback: {said[-400:]}", "one line naming the key")
    check(names in said, f"{path} {shown} was refused without naming {names}: {said[-400:]}", f"name {names} in the message", "low")


def rows(prefix: str, area: str, ask: Callable[[Context, str, object], tuple[bool, str]], table: list[tuple]) -> None:
    """Register one case per (path, value, the word the refusal must hold or OK, why it matters[, severity])."""
    for n, (path, value, names, why, *severity) in enumerate(table, 1):
        def fn(ctx: Context, path: str = path, value: object = value, names: str = names) -> None:
            judge(*ask(ctx, path, value), names, path, value)

        shown = "left out" if value is DROP else f"set to {value!r}"
        case(f"{prefix}-{n:03d}", area=area, angle="support", title=f"{path} {shown}: {why}",
             expected="accepted" if names == OK else f"refused with a message that names {names}, no traceback",
             severity=severity[0] if severity else "medium")(fn)


# --- the Evaluator: through its own command and the overlay a person would use -------------------------------------------------
def _evaluator(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    doc = changed(json.loads((REPO / "evaluator" / "config.json").read_text(encoding="utf-8")), path, value)
    overlay = ctx.scratch / "evaluator.json"
    # the overlay replaces whole blocks, so the changed block alone is what a person writes
    top = path.split(".")[0]
    overlay.write_text(json.dumps({top: doc[top]} if top in doc else {}), encoding="utf-8")
    r = ctx.run("evaluator", "check", env=ctx.env(EVALUATOR_CONFIG=str(overlay)))
    check(r.code in (0, 1), f"exit {r.code}: {r.text[-400:]}", "0 or 1 (CLAUDE.md, exit codes)")
    return r.code == 1, r.text


rows("S2-EV", "evaluator", _evaluator, [
    ("evaluator.riskFreeRatePct", 5.5, "riskFreeRatePct", "percent typed where a fraction belongs", "high"),
    ("evaluator.riskFreeRatePct", 1, "riskFreeRatePct", "a 100% rate is the first value refused"),
    ("evaluator.riskFreeRatePct", 0, OK, "a zero rate is a plain return, not an error"),
    ("evaluator.riskFreeRatePct", 0.999, OK, "just below the limit"),
    ("evaluator.riskFreeRatePct", -0.01, "riskFreeRatePct", "a negative rate"),
    ("evaluator.riskFreeRatePct", NAN, "riskFreeRatePct", "NaN would make every Sharpe NaN", "high"),
    ("evaluator.riskFreeRatePct", "0.055", "riskFreeRatePct", "a number in quotes"),
    ("evaluator.riskFreeRatePct", None, "riskFreeRatePct", "null"),
    ("evaluator.riskFreeRatePct", True, "riskFreeRatePct", "true is not 1"),
    ("evaluator.riskFreeRatePct", DROP, "riskFreeRatePct", "a missing key is not a default"),
    ("evaluator.tradingDaysPerYear", 0, "tradingDaysPerYear", "a division by zero later"),
    ("evaluator.tradingDaysPerYear", 252.0, "tradingDaysPerYear", "a decimal where a count belongs"),
    ("evaluator.tradingDaysPerYear", 1, OK, "the smallest count the message allows"),
    ("evaluator.tradingDaysPerYear", 25200, "tradingDaysPerYear", "more sessions than a year has days scales volatility tenfold", "high"),
    ("evaluator.minObs", 0, "minObs", "no sample at all"),
    ("evaluator.minObs", True, "minObs", "true is not 1"),
    ("evaluator.minObs", INF, "minObs", "no window would ever be large enough"),
    ("evaluator.benchmark", "", "benchmark", "an empty name"),
    ("evaluator.benchmark", "   ", "benchmark", "a name of spaces matches no index"),
    ("evaluator.benchmark", 50, "benchmark", "a number for a name"),
    ("evaluator.bearRegime", None, "bearRegime", "null for a name"),
    ("evaluator.riskfreeRatePct", 0.05, "riskfreeRatePct", "a typo in the letter case is named, not ignored"),
    ("evaluator", [], "evaluator", "a list for a block"),
    ("tax.confirmed", "true", "confirmed", "a word for true: a DRAFT mark must not vanish by accident", "high"),
    ("tax.confirmed", 1, "confirmed", "1 for true"),
    ("tax.confirmed", False, OK, "an unconfirmed schedule is allowed and marks reports DRAFT"),
    ("tax.schedule", [], "schedule", "no rows: no sale could be taxed", "high"),
    ("tax.schedule", {}, "schedule", "an object for the rows"),
    ("tax.schedule.0.from", "2007-4-1", "schedule", "a date without leading zeros"),
    ("tax.schedule.0.from", "20070401", "schedule", "a date without dashes sorts wrongly as text", "high"),
    ("tax.schedule.0.from", "2007-W13-7", "schedule", "a week date has ten characters too and sorts after every month", "high"),
    ("tax.schedule.1.from", "2007-04-01", "schedule", "two rows for one day"),
    ("tax.schedule.1.from", "2030-01-01", "schedule", "rows out of order"),
    ("tax.schedule.1.from", "2009-02-29", "schedule", "a day that does not exist"),
    ("tax.schedule.3.stcgPct", 20, "2024-07-23", "percent typed where a fraction belongs", "high"),
    ("tax.schedule.3.stcgPct", 1, "2024-07-23", "a 100% tax"),
    ("tax.schedule.3.ltcgPct", -0.125, "2024-07-23", "a negative tax pays the seller", "high"),
    ("tax.schedule.3.ltcgPct", NAN, "2024-07-23", "NaN tax", "high"),
    ("tax.schedule.3.ltcgExemptionInr", INF, "2024-07-23", "an endless exemption makes every long-term gain free", "high"),
    ("tax.schedule.3.ltcgExemptionInr", "125000", "2024-07-23", "a number in quotes"),
    ("tax.schedule.3.ltcgExemptionInr", 0, OK, "no exemption"),
    ("tax.schedule.3.cessPct", 4, "2024-07-23", "percent typed where a fraction belongs", "high"),
    ("tax.schedule.3.cessPct", DROP, "cessPct", "a row without its cess"),
    ("tax.schedule.3.surchargePct", 0.1, "2024-07-23", "a rate the rule does not use must not look used"),
    ("tax.schedule.0", "2007-04-01", "schedule", "text for a row"),
    ("pass.windowYears", 0, "windowYears", "a window of no years"),
    ("pass.windowYears", 2.5, "windowYears", "half a year"),
    ("pass.stepYears", -1, "stepYears", "a step back would never end", "high"),
    ("pass.windowPassShare", 0, "windowPassShare", "a pass rule nothing can fail", "high"),
    ("pass.windowPassShare", 60, "windowPassShare", "percent typed where a share belongs"),
    ("pass.windowPassShare", 1, OK, "every window must win"),
    ("pass.windowPassShare", NAN, "windowPassShare", "NaN: no share compares with it", "high"),
    ("overfitting.pboMax", 1.01, "overfitting", "above 1"),
    ("overfitting.pboMax", 1, OK, "the check switched off by its own limit is the owner's choice"),
    ("overfitting.deflatedSharpeMin", NAN, "overfitting", "NaN: the gate could pass anything", "high"),
    ("overfitting.retentionMin", None, "overfitting", "null"),
    ("overfitting.plateauMin", DROP, "plateauMin", "a missing gate is not an open gate", "high"),
])


# --- health: the document its parser reads -------------------------------------------------------------------------------------
def _health(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    doc = changed(json.loads((REPO / "health" / "config.json").read_text(encoding="utf-8")), path, value)
    file = ctx.scratch / "health.json"
    file.write_text(json.dumps(doc), encoding="utf-8")
    said = ctx.api("health", f"""
from pathlib import Path
from health import config
from health.errors import Refused
try:
    config.load(Path({str(file)!r}))
    print(json.dumps(None))
except Refused as e:
    print(json.dumps(str(e)))
""")
    return said is not None, said or ""


rows("S2-HL", "health", _health, [
    ("layers", [], "layers", "no layer: a verdict of ok about nothing", "high"),
    ("layers", {}, "layers", "an object for the list"),
    ("layers.0", "marketdata", "layers[0]", "a name for a layer's block"),
    ("layers.0.name", "Market Data", "layers[0].name", "a name with a space and capitals"),
    ("layers.0.name", "news", "news", "two layers of one name hide each other", "high"),
    ("layers.0.module", "news", "news", "two layers asking one module: market data would go unasked", "high"),
    ("layers.0.module", "marketdata\n", "layers[0].module", "a line break at the end passes a $ in the pattern"),
    ("layers.0.module", "os", OK, "the parser knows names, not layers"),
    ("layers.0.project", "../marketdata", "layers[0].project", "a path out of the repository", "high"),
    ("layers.0.project", "", "layers[0].project", "an empty folder"),
    ("layers.0.timeoutSeconds", 0, "layers[0]", "no time at all"),
    ("layers.0.timeoutSeconds", -1, "layers[0].timeoutSeconds", "a negative limit"),
    ("layers.0.timeoutSeconds", 0.5, OK, "half a second is a number above 0"),
    ("layers.0.timeoutSeconds", NAN, "layers[0].timeoutSeconds", "NaN never times out", "high"),
    ("layers.0.timeoutSeconds", True, "layers[0].timeoutSeconds", "true is not 1"),
    ("layers.0.timeoutSeconds", "60", "layers[0].timeoutSeconds", "a number in quotes"),
    ("layers.0.dryRunTimeoutSeconds", INF, "layers[0].dryRunTimeoutSeconds", "an endless dry run", "high"),
    ("layers.0.dryRunTimeoutSeconds", DROP, "dryRunTimeoutSeconds", "a missing limit"),
    ("layers.0.timeout", 60, "timeout", "a key nobody reads"),
    ("disk", DROP, "disk", "no disk limits"),
    ("disk.failedBelowGb", 21, "disk.failedBelowGb", "failed above degraded: degraded could never show"),
    ("disk.failedBelowGb", 20, OK, "equal limits"),
    ("disk.degradedBelowGb", -20, "disk.degradedBelowGb", "a negative size"),
    ("disk.degradedBelowGb", None, "disk.degradedBelowGb", "null"),
    ("disk.degradedBelowPct", 5, "degradedBelowPct", "an unknown key"),
])


# --- the backtest: backtest.json as --check validates it -----------------------------------------------------------------------
def _backtest(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    doc = changed(json.loads((REPO / "backtest" / "config" / "backtest.json").read_text(encoding="utf-8")), path, value)
    file = ctx.scratch / "backtest.json"
    file.write_text(json.dumps(doc), encoding="utf-8")
    said = ctx.api("backtest", f"""
from pathlib import Path
from backtest import config
try:
    config.validate(json.loads(Path({str(file)!r}).read_text(encoding="utf-8")))
    print(json.dumps(None))
except ValueError as e:
    print(json.dumps(str(e)))
""")
    return said is not None, said or ""


rows("S2-BT", "backtest", _backtest, [
    ("window.start", "2020-02-30", "window", "a day that does not exist"),
    ("window.start", 20200101, "window", "a number: the run stops later, on a comparison error that names no key", "low"),
    ("window.start", "2020-1-1", "window", "a date without leading zeros"),
    ("window.start", None, OK, "null: from the first day"),
    ("window.start", DROP, "window", "a missing key"),
    ("window.end", "", "window", "an empty text"),
    ("universe.rankMinObs", True, "universe", "true is not 1: a rank from one day"),
    ("capital.inr", 0, "capital", "no money"),
    ("capital.inr", -100000, "capital", "negative money", "high"),
    ("capital.inr", 1, OK, "the smallest amount allowed"),
    ("capital.inr", INF, "capital", "endless money: every return is NaN", "high"),
    ("capital.inr", NAN, "capital", "NaN money", "high"),
    ("capital.inr", "1000000", "capital", "a number in quotes"),
    ("capital.inr", True, "capital", "true is not one rupee"),
    ("fill.carryOverDays", -1, "fill", "a signal cannot expire before it is given"),
    ("fill.carryOverDays", 0, OK, "no retry"),
    ("fill.carryOverDays", 2.5, "fill", "half a day"),
    ("fill.carryOverDays", False, "fill", "false is not 0"),
    ("drawdownRestart.enabled", "yes", "drawdownRestart", "a word for true"),
    ("drawdownRestart.afterSessions", 0, "drawdownRestart", "a restart on the same day undoes the lock", "high"),
    ("drawdownRestart.afterSessions", True, "drawdownRestart", "true is not 1"),
    ("account", "", "account", "no account: no order would be reviewed", "high"),
    ("account", "account.yaml", "account", "a file that is not JSON"),
    ("account", DROP, "account", "a missing key"),
    ("compute.workers", 0, "compute", "no worker"),
    ("compute.workers", 9, "compute", "more than the limit of 8"),
    ("compute.workers", 8, OK, "the limit itself"),
    ("compute.workers", True, "compute", "true is not 1"),
    ("universe.mode", "PIT", "universe", "capitals: the biased list must not be used by accident", "high"),
    ("universe.rankWindow", 19, "universe", "below the least"),
    ("universe.rankMinObs", 0, "universe", "a rank from nothing"),
    ("universe.rankMinObs", 100000, "universe", "more days than the window has"),
    ("universe.scopeTop", 0, "universe", "an empty universe"),
    ("universe.scopeTop", True, "universe", "true is not 1: a universe of one stock"),
    ("universe.excludePattern", "(", "universe", "a pattern that is no regex fails only in the middle of a run"),
    ("universe.groups", [], "universe", "no size group"),
    ("universe.groups", ["LargeCap", "LargeCap"], "universe", "a group named twice"),
    ("universe.groups", ["Largecap"], "universe", "a group that does not exist selects nothing", "high"),
    ("ledger.paise", 1, "ledger", "1 for true"),
    ("ledger.delistGraceSessions", -1, "ledger", "a negative wait"),
    ("ledger.writeOffShare", 1.5, "ledger", "a loss above the whole holding", "high"),
    ("ledger.writeOffShare", 1, OK, "a total loss"),
    ("ledger.writeOffShare", NAN, "ledger", "NaN loss", "high"),
    ("evaluation.holdoutDays", 0, "evaluation", "no holdout: the lock would be open", "high"),
    ("evaluation.holdoutDays", "730", "evaluation", "a number in quotes"),
    ("evaluation.holdoutFile", "", "evaluation", "no file to record an opening in", "high"),
    ("execution.slippage.model", "none", "execution", "a model that does not exist"),
    ("execution.slippage", {"model": "sqrt", "k": None}, "execution", "a model without its factor"),
    ("execution.volumeCapPct", {"LargeCap": 0}, "execution", "a cap of nothing: no order could fill"),
    ("execution.volumeCapPct", {"LargeCap": 101}, "execution", "more than the whole day's volume", "high"),
    ("execution.volumeCapPct", {}, "execution", "an empty object is neither on nor off"),
    ("execution.slippage", {"model": "sqrt", "k": {"LargeCap": INF, "MidCap": 10, "SmallCap": 10}}, "execution", "an endless slippage"),
    ("prep.bigMovePct", 40, "prep", "percent typed where a fraction belongs"),
    ("prep.dividendTolerance", NAN, "prep", "NaN: no difference is ever too large"),
    ("strategy.name", "../other", "strategy", "a path out of STRATEGY_HOME", "high"),
    ("strategy.name", "Momentum", "strategy", "a capital letter"),
    ("strategy.settings", "", "strategy", "no settings file"),
    ("strategy.label", "a/b", "strategy", "a slash in a file name", "high"),
    ("strategy.label", "", "strategy", "an empty label: the holdout entry would have no name"),
    ("strategy.params", [], "strategy", "a list for the settings"),
    ("stress.campaign", [["2020-03-01", "2020-02-01"]], "stress.campaign", "a span that ends before it starts"),
    ("stress.campaign", [], "stress.campaign", "a named stress span without days"),
    ("stress.campaign", [["2020-02-01", "2020-02-01"]], OK, "one day is a span"),
    ("surv", {"proxy": "off", "circuit": {"movePct": 0.05, "rangePct": 0.01, "window": 20, "minHits": 3}, "thin": {"window": 20, "minValueInr": 1000000}},
     "surv", "the word off switches the proxy on once its limits are filled", "high"),
    ("costs", [], "costs", "a list for the cost changes"),
])


# --- the Engine: engine.json through its own loader, as every stage reads it -----------------------------------------------------
def _engine(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    doc = changed(json.loads((REPO / "app" / "config" / "engine.json").read_text(encoding="utf-8")), path, value)
    file = ctx.scratch / "engine.json"
    file.write_text(json.dumps(doc), encoding="utf-8")
    home = ctx.scratch / "engine"
    home.mkdir()
    said = ctx.api("app", f"""
from pathlib import Path
from app.services import common
common.fileio.read_json = lambda path, *a, **k: json.loads(Path({str(file)!r}).read_text(encoding="utf-8"))
try:
    common.load_config("run", {{"ENGINE_HOME": {str(home)!r}}})
    print(json.dumps(None))
except ValueError as e:
    print(json.dumps(str(e)))
except Exception as e:
    print(json.dumps(str(e)))  # any other error is the same one line: app/services/stage.py logs "config invalid: ..."
""")
    return said is not None, said or ""


rows("S2-EN", "engine", _engine, [
    ("placeholders", True, "placeholders", "example values must not start a live run", "high"),
    ("placeholders", "false", "placeholders", "a word for false"),
    ("placeholders", None, "placeholders", "null is neither yes nor no"),
    ("placeholders", DROP, "placeholders", "a missing key"),
    ("gate.index", "NIFTY 50", "gate.index", "the store's name where the gate's symbol belongs"),
    ("gate.index", DROP, "gate", "a missing key is named with its block: the word index alone does not say what is wrong", "low"),
    ("gate.maxMissingShare", 10, "maxMissingShare", "percent typed where a share belongs: a day with no prices would pass", "high"),
    ("gate.maxMissingShare", 0, OK, "no missing stock allowed"),
    ("gate.maxMissingShare", 1, "maxMissingShare", "a gate that lets a day without any price through", "high"),
    ("gate.maxLedgerLagTradingDays", -1, "maxLedgerLagTradingDays", "a record newer than today"),
    ("gate.maxLedgerLagTradingDays", 0.5, "maxLedgerLagTradingDays", "half a day"),
    ("gate.maxLedgerLagTradingDays", True, "maxLedgerLagTradingDays", "true is not 1"),
    ("gate.retryUntil", "8:00", "retryUntil", "a time without its leading zero sorts wrongly"),
    ("gate.retryUntil", "24:00", "retryUntil", "a time that does not exist"),
    ("gate.retryUntil", "08:00\n", "retryUntil", "a line break at the end"),
    ("gate.retryuntil", "08:00", "gate.retryuntil", "a typo in the letter case is named"),
    ("shadow.enabled", 1, "shadow", "1 for true"),
    ("shadow.carryOverDays", -1, "shadow", "a signal cannot expire before it is given"),
    ("shadow.carryOverDays", 0, OK, "no retry"),
    ("signals.retentionWeeks", 0, "retentionWeeks", "every signal file would be deleted", "high"),
    ("signals.retentionWeeks", 1, OK, "the least"),
    ("lock.staleAfterHours", INF, "staleAfterHours", "a dead run's lock would block for ever", "high"),
    ("lock.staleAfterHours", -1, "staleAfterHours", "a live run's lock would be taken", "high"),
    ("mail.smtpPort", 70000, "smtpPort", "no such port"),
    ("mail.smtpPort", "587", "smtpPort", "a number in quotes"),
    ("mail.recipients", "me@example.com", "recipients", "one address without its list"),
    ("mail.recipients", ["me"], "recipients", "no address"),
    ("mail.recipients", ["me@example.com\nBcc: other@example.com"], "recipients", "a line break: the mailer raises, so the stage fails after its work"),
    ("mail.password", "x", "mail.password", "a secret has no place in the committed file", "high"),
    ("mail", DROP, "mail", "a missing block"),
])


# --- the account: what suite 1's malformed files did not hold (S1-RK-060 to 065) ------------------------------------------------
def _account(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    doc = changed(json.loads((REPO / "backtest" / "config" / "accounts" / "default.json").read_text(encoding="utf-8")), path, value)
    said = ctx.api("risk", f"""
from risk.core.account import AccountError, parse_account
try:
    parse_account({json.dumps(doc)!r})
    print(json.dumps(None))
except AccountError as e:
    print(json.dumps(str(e)))
""")
    return said is not None, said or ""


rows("S2-RK", "risk", _account, [
    ("tradingState", "Active", "tradingState", "a capital letter", "high"),
    ("tradingState", None, "tradingState", "null is no state", "high"),
    ("tradingState", ["active"], "tradingState", "a list"),
    ("capitalCapInr", 0, "capitalCapInr", "no capital: null means no cap, 0 is not null", "high"),
    ("capitalCapInr", 1, OK, "the parser knows no least amount"),
    ("capitalCapInr", NAN, "NaN", "NaN compares false with everything", "high"),
    ("maxInvestedPct", 100, "maxInvestedPct", "percent typed where a fraction belongs", "high"),
    ("maxInvestedPct", 1.0000001, "maxInvestedPct", "a hair of leverage", "high"),
    ("heatCapPct", 0, "heatCapPct", "no risk at all: halted is the word for that"),
    ("heatCapPct", 12, "heatCapPct", "percent typed where a fraction belongs", "high"),
    ("cashBufferPct", 1, OK, "all cash is a choice the range allows"),
    ("cashBufferPct", False, "cashBufferPct", "false is not 0"),
    ("nameCapPct.SmallCap", 0.5, OK, "larger than LargeCap's: the owner's choice, in range"),
    ("nameCapPct.smallCap", 0.05, "nameCapPct.smallCap", "a typo in the letter case is named"),
    ("nameCapPct.SmallCap", DROP, "nameCapPct.SmallCap", "a bucket without its cap", "high"),
    ("minOrder.newPctOfNav", 3, "minOrder.newPctOfNav", "percent typed where a fraction belongs"),
    ("minOrder.newInr", -1, "minOrder.newInr", "a negative least order"),
    ("maxOrderInr", 0, "maxOrderInr", "no order at all: null means no limit"),
    ("maxOrdersPerDay", 0, "maxOrdersPerDay", "no order at all"),
    ("maxOrdersPerDay", 1.0, "maxOrdersPerDay", "a decimal for a count"),
    ("volatilityCap.windowDays", 1, "volatilityCap.windowDays", "no volatility from one day"),
    ("volatilityCap.windowDays", 2, OK, "the least window"),
    ("volatilityCap.targetPct", 15, "volatilityCap.targetPct", "percent typed where a fraction belongs", "high"),
    ("liquidity.advDays", 0, "liquidity.advDays", "an average over no day"),
    ("liquidity.maxParticipationPct.MidCap", 1, "liquidity.maxParticipationPct.MidCap", "the whole market's volume in one order", "high"),
    ("surveillance.maxListAgeDays", -1, "surveillance.maxListAgeDays", "a list from tomorrow"),
    ("surveillance.maxListAgeDays", 3650, "surveillance.maxListAgeDays", "a list ten years old would count as fresh", "high"),
    ("surveillance.blockEntryBandPct", 7, "surveillance.blockEntryBandPct", "no such NSE band"),
    ("surveillance.exitOn", ["ASM"], "surveillance.exitOn", "a list the rule does not know"),
    ("surveillance.exitOn", [], OK, "no forced exit is the owner's choice"),
    ("doNotTrade", ["reliance"], "doNotTrade", "small letters match no symbol: the stock would be bought", "high"),
    ("doNotTrade", ["RELIANCE.NS"], "doNotTrade", "Yahoo's name matches no symbol", "high"),
    ("doNotTrade", ["RELIANCE", "RELIANCE"], "doNotTrade", "a symbol twice"),
    ("doNotTrade", ["M&M", "BAJAJ-AUTO", "3MINDIA"], OK, "real NSE symbols with & and - and a leading digit"),
    ("live.since", "2026-13-01", "live.since", "a month that does not exist"),
    ("live.pin", "1.0", "live.pin", "a pin of two parts"),
    ("live.values", "values/../account.json", "live.values", "a path out of values/", "high"),
    ("paper.0.startCapitalInr", 0, "paper[0].startCapitalInr", "a paper portfolio with no money"),
    ("paper.0.values", "values/regime_weekly.json", "paper[0]", "the live entry again on paper"),
    ("drawdown.maxDrawdownPct", 1, "drawdown.maxDrawdownPct", "a cushion that is the whole account", "high"),
    ("drawdown.multiplier", 0, "drawdown.multiplier", "never invested"),
    ("drawdown.multiplier", 0.5, OK, "a cap under 100% even at a high is the owner's choice; `risk check` and `accept` warn (Deba, 30 Dec 2026)"),
    ("drawdown.restartFrom", "2026-02-29", "drawdown.restartFrom", "a day that does not exist"),
    ("drawdown.kind", "none", "drawdown.kind", "no such rule: the lock must not be switched off by a word", "high"),
])


# --- a strategy's declared settings: one Param, one value (strategy_sdk.core.params) -------------------------------------------
def _param(declared: str, value: str) -> Callable[[Context], str | None]:
    return lambda ctx: ctx.api("strategy_sdk", f"""
from strategy_sdk.core.errors import SettingsInvalid
from strategy_sdk.core.params import Param, Settings
inf, nan = float("inf"), float("nan")
try:
    got = Settings.build({{"x": Param.{declared}}}, {{"x": {value}}}, "campaign.json").x
    print(json.dumps(["ok", repr(got)]))
except SettingsInvalid as e:
    print(json.dumps(["refused", str(e)]))
""")


# declaration, value given, the value stored (None: refused, naming x, the file or Param), why
PARAMS = [
    ("int(1, 10, default=5)", "10", "10", "the upper end is inside"),
    ("int(1, 10, default=5)", "11", None, "one above the range"),
    ("int(1, 10, default=5)", "5.0", None, "a decimal for a whole number"),
    ("int(1, 10, default=5)", "True", None, "true is not 1"),
    ("int(1, 10, default=5)", "'5'", None, "a number in quotes"),
    ("int(1, 10, default=5)", "None", None, "null is not the default"),
    ("int(2, 10, default=2, step=4)", "6", "6", "on the grid 2, 6, 10"),
    ("int(2, 10, default=2, step=4)", "4", None, "between two grid points"),
    ("int(0, 10**12, default=0, step=2)", "3", None, "off the grid on a wide range: the tolerance grows with the range"),
    ("int(1, 10, default=11)", "5", None, "a default out of its own range"),
    ("int(10, 1, default=5)", "5", None, "a range upside down"),
    ("int(1, 10, default=5, step=0)", "5", None, "a step of nothing"),
    ("int(1, 1, default=1)", "1", "1", "a range of one value"),
    ("float(0.0, 1.0, default=0.5)", "1", "1.0", "a whole number is stored as a decimal"),
    ("float(0.0, 1.0, default=0.5)", "nan", None, "NaN"),
    ("float(0.0, 1.0, default=0.5)", "inf", None, "endless"),
    ("float(0.0, 1.0, default=0.5)", "-1e-12", None, "just below the range"),
    ("float(0.0, 1.0, default=0.1, step=0.1)", "0.1 + 0.2", "0.3", "0.30000000000000004 is the grid point 0.3"),
    ("float(0.0, 1.0, default=0.1, step=0.1)", "0.35", None, "between two grid points"),
    ("float(0.0, 1.0, default=0.0, step=0.3)", "1.0", None, "the upper end is not on the grid"),
    ("float(0.0, inf, default=0.5)", "0.5", None, "an endless range cannot be searched"),
    ("float(0.0, 1.0, default=0.5, step=nan)", "0.5", None, "a NaN step"),
    ("choice([1, 2], default=1)", "True", None, "true equals 1 in Python but is another choice"),
    ("choice([1, 2], default=1)", "1.0", None, "1.0 equals 1 in Python but is another choice"),
    ("choice(['a', 'b'], default='a')", "'A'", None, "a capital letter"),
    ("choice([1, True], default=1)", "True", "True", "1 and true may both be offered"),
    ("choice([], default=None)", "None", None, "nothing to choose"),
    ("choice(['a', 'a'], default='a')", "'a'", None, "a choice offered twice counts double in HPO"),
    ("bool(default=False)", "1", None, "1 is not true"),
    ("bool(default=False)", "'true'", None, "a word for true"),
]


def _register_param(n: int, declared: str, value: str, stored: str | None, why: str) -> None:
    ask = _param(declared, value)

    @case(f"S2-SDK-{n:03d}", area="sdk", angle="architect", title=f"Param.{declared} given {value}: {why}",
          expected="refused, naming the setting" if stored is None else f"stored as {stored}")
    def _(ctx: Context) -> None:
        verdict, said = ask(ctx)
        if stored is None:
            check(verdict == "refused", f"accepted and stored as {said}", "refuse it")
            check("x: " in said or "Param(" in said, f"refused without naming the setting: {said}", "name it", "low")
        else:
            check(verdict == "ok" and said == stored, f"{verdict}: {said}", f"store {stored}")


for _n, _row in enumerate(PARAMS, 1):
    _register_param(_n, *_row)
