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
    ("window.start", 20200101, "window", "a number reads as a date but is no text the engine can compare", "high"),
    ("window.start", "20200101", "window", "without dashes it sorts wrongly against the store's days", "high"),
    ("window.start", None, OK, "null: from the first day"),
    ("window.start", DROP, "window", "a missing key"),
    ("window.end", "", "window", "an empty text"),
    ("window", {"start": "2024-01-01", "end": "2020-01-01"}, "window", "a window that ends before it starts"),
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
    ("execution.slippage.k", {"LargeCap": INF}, "execution", "an endless slippage"),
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
    ("surv.proxy", "off", "surv", "a word for false counts as true"),
    ("costs", [], "costs", "a list for the cost changes"),
])
