"""Suite 3, settings: the files suite 2 did not ask (market data, portfolio, costs, HPO studies), aimed at what it found elsewhere: numbers
out of any sensible range, true for 1, endless numbers, odd dates, a block set to null, names that match nothing."""
# ruff: noqa: E501 - a row is one question and its answer

from __future__ import annotations

import json

from tests.campaign.bench import REPO, Context
from tests.campaign.suite_002.settings import DROP, OK, changed, rows

NAN, INF = float("nan"), float("inf")


def _nested(path: str, value: object) -> dict:
    for k in reversed(path.split(".")):
        value = {k: value}
    return value


def _load(ctx: Context, project: str, module: str, path: str, value: object, packaged: str) -> tuple[bool, str]:
    """An overlay that sets one key, read by the layer's own load_config. A path through a list needs the whole top block."""
    if any(k.isdigit() for k in path.split(".")):
        top = path.split(".")[0]
        doc = {top: changed(json.loads((REPO / packaged).read_text(encoding="utf-8")), path, value)[top]}
    else:
        doc = _nested(path, value)
    f = ctx.scratch / "overlay.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    said = ctx.api(project, f"""
import traceback
from pathlib import Path
from {module} import load_config
try:
    load_config(Path({str(f)!r}), {{}})
    print(json.dumps(None))
except (ValueError, OSError) as e:
    print(json.dumps(str(e)))
except Exception:
    print(json.dumps(traceback.format_exc()))
""")
    return said is not None, said or ""


def _marketdata(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    return _load(ctx, "marketdata", "marketdata.config", path, value, "marketdata/config.json")


def _portfolio(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    return _load(ctx, "portfolio", "portfolio.config", path, value, "portfolio/config.json")


def _costs(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    doc = changed(json.loads((REPO / "portfolio/config/costs.json").read_text(encoding="utf-8"))["costs"], path, value)
    said = ctx.api("portfolio", f"""
from portfolio.core.charges import check_costs
nan, inf = float("nan"), float("inf")
try:
    check_costs({doc!r}, "costs.json", ["LargeCap", "MidCap", "SmallCap"])
    print(json.dumps(None))
except ValueError as e:
    print(json.dumps(str(e)))
""")
    return said is not None, said or ""


STUDY = {"name": "suite_three", "strategy": "simple", "params": {"top_n": {}, "keep_rank": {}}, "tries": 10}


def _study(ctx: Context, path: str, value: object) -> tuple[bool, str]:
    f = ctx.scratch / "study.json"
    f.write_text(json.dumps(changed(STUDY, path, value)), encoding="utf-8")
    said = ctx.api("hpo", f"""
import os, traceback
os.chdir({str(ctx.scratch)!r})
from hpo.core.study import StudyError, load_study
try:
    load_study("study.json")
    print(json.dumps(None))
except StudyError as e:
    print(json.dumps(str(e)))
except Exception:
    print(json.dumps(traceback.format_exc()))
""")
    return said is not None, said or ""


rows("S3-MD", "marketdata", _marketdata, [
    ("historyStart", "20070917", "historyStart", "days are compared as YYYY-MM-DD text", "high"),
    ("historyStart", "2007-W38-1", "historyStart", "a week date sorts after every month", "high"),
    ("historyStart", 20070917, "historyStart", "a number is no date"),
    ("historyStart", None, "historyStart", "null is no date"),
    ("historyStart", "2010-01-04", OK, "a later start is the owner's choice"),
    ("session.finalAfterIST", "20", "finalAfterIST", "an hour alone: the form is HH:MM", "low"),
    ("session.finalAfterIST", "20:00+00:00", "finalAfterIST", "another time zone's clock: the key says IST", "high"),
    ("session.finalAfterIST", "8pm", "finalAfterIST", "no 24-hour time"),
    ("session.finalAfterIST", "24:00", "finalAfterIST", "no such time"),
    ("session.finalAfterIST", None, "finalAfterIST", "null is no time"),
    ("session.finalAfterIST", "19:30", OK, "a real time"),
    ("session", None, "session", "a block set to null must be named, not end in a traceback", "low"),
    ("lock.staleAfterHours", 0, "staleAfterHours", "every lock would count as left behind, so two updates could write at once", "high"),
    ("lock.staleAfterHours", -1, "staleAfterHours", "a lock older than the future", "high"),
    ("lock.staleAfterHours", True, "staleAfterHours", "true is not 1"),
    ("lock.staleAfterHours", INF, "staleAfterHours", "a lock left by a crash would never be freed"),
    ("lock.staleAfterHours", "6", "staleAfterHours", "text for a number"),
    ("lock.readerWaitSeconds", -5, "readerWaitSeconds", "a negative wait"),
    ("lock.readerWaitSeconds", INF, "readerWaitSeconds", "a reader that waits forever hangs the Engine's run", "high"),
    ("lock.readerWaitSeconds", 30, OK, "a shorter wait"),
    ("sources.dailyBars.order", [], "sources.dailyBars.order", "no source at all: nothing would ever be stored", "high"),
    ("sources.dailyBars.order", ["nse_files", "nse_files"], "sources.dailyBars.order", "a source is no backup of itself"),
    ("sources.dailyBars.order", "nse_files", "sources.dailyBars.order", "one name without its list"),
    ("sources.dailyBars.order", None, "sources.dailyBars", "a list set to null must be named, not end in a traceback", "low"),
    ("sources.dailyBars", None, "sources.dailyBars", "a block set to null must be named, not end in a traceback", "low"),
    ("sources.dailyBars.order", ["nse_file"], "nse_file", "a misspelt source", "high"),
    ("sources.dailyBars.order", ["niftyindices"], "sources.dailyBars.order", "a source that has no stock prices", "high"),
    ("sources.dailyBars.order", ["nse_files"], OK, "one source is enough"),
    ("sources.dailyBars.chosen", "yes", "sources.dailyBars.chosen", "text for true or false"),
    ("sources.contractBars", {"order": "fno"}, "sources.contractBars", "one name without its list"),
    ("limits.nse_files.callsPerSecond", 0, "callsPerSecond", "no call at all: a division by zero in the middle of a run", "high"),
    ("limits.nse_files.callsPerSecond", -2, "callsPerSecond", "a negative rate", "high"),
    ("limits.nse_files.callsPerSecond", INF, "callsPerSecond", "no limit: NSE blocks the address", "high"),
    ("limits.nse_files.callsPerSecond", NAN, "callsPerSecond", "NaN compares false with everything", "high"),
    ("limits.yahoo.minGapSeconds", -15, "minGapSeconds", "a negative gap"),
    ("limits.yahoo.symbolsPerCall", 0, "symbolsPerCall", "batches of no stock: 0 is quietly read as 1", "low"),
    ("limits.yahoo.symbolsPerCall", -1, "symbolsPerCall", "a negative batch asks for nothing and says all is well", "high"),
    ("limits.yahoo.symbolsPerCall", 2.9, "symbolsPerCall", "a part of a stock", "low"),
    ("limits.yahoo.hourlyBudget", 0, "hourlyBudget", "no call an hour: null means no budget"),
    ("limits.nse_files.hourlyBudget", "many", "hourlyBudget", "text where null or a number belongs"),
    ("limits.nse_files.historyStart", "yesterday", "historyStart", "no date"),
    ("limits.nse_filse", {"callsPerSecond": 1}, "limits.nse_filse", "a misspelt source under limits"),
    ("breaker.tripAfter", 0, "tripAfter", "a source stopped before its first failure"),
    ("breaker.tripAfter", -1, "tripAfter", "a breaker that trips at once, or never"),
    ("breaker.tripAfter", 0.5, "tripAfter", "half a failure"),
    ("quality.minStocksPerDay", 0, "minStocksPerDay", "an empty day's file would pass as a full one", "high"),
    ("quality.minStocksPerDay", -1000, "minStocksPerDay", "a negative count", "high"),
    ("quality.minStocksPerDay", NAN, "minStocksPerDay", "NaN: every file, the shortest too, would pass", "high"),
    ("quality.maxJumpWithoutAction", 35, "maxJumpWithoutAction", "percent typed where a fraction belongs: no jump is ever reported", "high"),
    ("quality.maxJumpWithoutAction", -0.35, "maxJumpWithoutAction", "every price would be a jump"),
    ("quality.maxJumpWithoutAction", NAN, "maxJumpWithoutAction", "NaN: no jump is ever reported", "high"),
    ("quality.maxJumpWithoutAction", 0.5, OK, "a looser limit"),
    ("quality.rejectShareRollback", 20, "rejectShareRollback", "percent typed where a fraction belongs: no bad file is ever dropped", "high"),
    ("quality.rejectShareRollback", -0.2, "rejectShareRollback", "every file would be dropped"),
    ("quality.maxFailuresInRow", 0, "maxFailuresInRow", "gives up before the first failure"),
    ("quality.dormantAfterSessions", 0, "dormantAfterSessions", "every stock would count as gone quiet"),
    ("quality.dormantAfterSessions", 2.5, "dormantAfterSessions", "half a session", "low"),
    ("sampleCheck.stocks", -5, "sampleCheck.stocks", "a negative sample"),
    ("sampleCheck.priceTol", 5, "priceTol", "percent typed where a fraction belongs: the nightly comparison would pass anything", "high"),
    ("sampleCheck.priceTol", NAN, "priceTol", "NaN compares false with everything", "high"),
    ("sampleCheck.volumeTol", -0.05, "volumeTol", "a negative tolerance: every stock differs"),
    ("indices", [], "indices", "the Engine's gate needs the Nifty 50", "high"),
    ("indices", ["NIFTY 50", "NIFTY 50"], "indices", "an index twice", "low"),
    ("indices", [50], "indices", "a number for a name"),
    ("tri", [""], "tri", "an empty name"),
    ("liveBuckets", None, "liveBuckets", "no size groups: no limit by size"),
    ("liveBuckets.capBuckets.1.name", "LargeCap", "capBuckets[1].name", "one name for two groups", "high"),
    ("liveBuckets.capBuckets.1.minMarketCap", 2000000000000, "capBuckets[1].minMarketCap", "two groups with one floor: one of them is always empty", "high"),
    ("liveBuckets.capBuckets.0.topN", True, "capBuckets[0].topN", "true is not 1"),
    ("liveBuckets.minInceptionDays", -1, "minInceptionDays", "shares listed tomorrow"),
    ("nseFiles", None, "nseFiles", "a block set to null must be named, not end in a traceback", "low"),
    ("nseFiles.localDirs", [5], "localDirs", "a number for a folder"),
    ("nseFiles.symbolChangeCopy", "", "symbolChangeCopy", "an empty path is neither null nor a file"),
    ("mail.smtpPort", 70000, "smtpPort", "no such port: every digest is lost"),
    ("mail.recipients", [5], "recipients", "a number for an address"),
    ("paths.home", 5, "paths.home", "a number for a folder"),
])

rows("S3-PF", "portfolio", _portfolio, [
    ("syncAfter", "24:00", "syncAfter", "no such time"),
    ("syncAfter", "9:00", "syncAfter", "one digit for the hour"),
    ("syncAfter", "15:45\n", "syncAfter", "a line break at the end"),
    ("syncAfter", 1545, "syncAfter", "a number is no time"),
    ("syncAfter", "16:00", OK, "a later time"),
    ("syncAfter", "00:00", "syncAfter", "a sync before the market opens books an unfinished day", "high"),
    ("snapshotRetentionDays", 0, "snapshotRetentionDays", "nothing kept"),
    ("snapshotRetentionDays", True, "snapshotRetentionDays", "true is not 1"),
    ("snapshotRetentionDays", 90.0, "snapshotRetentionDays", "a decimal for a count"),
    ("backupRetentionDays", -30, "backupRetentionDays", "a negative count", "high"),
    ("backupRetentionDays", None, "backupRetentionDays", "null is no count"),
    ("actionGraceDays", 0, "actionGraceDays", "no day for a split to arrive"),
    ("ignoreSymbols", "GOLDBEES", "ignoreSymbols", "one symbol without its list"),
    ("ignoreSymbols", [""], "ignoreSymbols", "an empty symbol"),
    ("ignoreSymbols", ["goldbees"], "ignoreSymbols", "small letters match no holding: the stock would not be ignored", "high"),
    ("ignoreSymbols", ["GOLDBEES", "M&M"], OK, "real symbols"),
    ("observedQtyFields", [], "observedQtyFields", "no field counts, so nothing is held", "high"),
    ("observedQtyFields", ["quantity", "quantity"], "observedQtyFields", "a field twice doubles every holding", "high"),
    ("observedQtyFields", [""], "observedQtyFields", "an empty name"),
    ("observedQtyFields", ["quantity", "t1quantity"], OK, "two fields that count"),
    ("costsFile", None, "costsFile", "null has no meaning for the cost model"),
    ("costsFile", "", "costsFile", "an empty path"),
    ("costsFile", "../../Windows/win.ini", "costsFile", "a path out of the repository", "high"),
    ("seedFile", 5, "seedFile", "a number for a path"),
    ("seedFile", "C:/Windows/win.ini", "seedFile", "a file outside the allowed folders", "high"),
    ("cashFlowsFile", False, "cashFlowsFile", "false is not null"),
    ("home", 5, "home", "a number for a folder"),
    ("mail.smtpPort", True, "smtpPort", "true is not 1"),
    ("mail.smtpPort", 0, "smtpPort", "no such port"),
    ("mail.recipients", "me@example.com", "recipients", "one address without its list"),
    ("mail.recipients", [5], "recipients", "a number for an address: every digest is lost"),
    ("mail.sender", None, OK, "null means not set: the sender comes from the secrets file"),
    ("mail", None, "mail", "a block set to null"),
    ("mail.password", "x", "mail.password", "a secret has no place in the settings", "high"),
    ("segmentCosts", None, "segmentCosts", "no charges for contracts"),
    ("segmentCosts.FUT", None, "segmentCosts.FUT", "a segment set to null"),
    ("segmentCosts.FUT.brokerage", "free", "segmentCosts.FUT.brokerage", "no such model", "high"),
    ("segmentCosts.FUT.txnPct", {}, OK, "an empty overlay block changes nothing"),
    ("segmentCosts.FUT.txnPct.NFO", NAN, "segmentCosts.FUT.txnPct", "NaN: every contract's charges are lost", "high"),
    ("segmentCosts.FUT.txnPct.NFO", 1, "segmentCosts.FUT.txnPct", "the whole turnover as a charge", "high"),
    ("segmentCosts.FUT.sttSellPct", 0.05, "segmentCosts.FUT.sttSellPct", "percent typed where a fraction belongs: a hundred times the tax", "high"),
    ("segmentCosts.FUT.sttSellPct", -0.0005, "segmentCosts.FUT.sttSellPct", "a tax that pays you", "high"),
    ("segmentCosts.FUT.sttSelPct", 0.0005, "sttSelPct", "a misspelt rate", "high"),
    ("segmentCosts.OPT.dpOnSell", "no", "dpOnSell", "the word no counts as yes"),
    ("segmentCosts.OPTT", {"txnPct": {"NFO": 0.0001}, "brokerage": "flat"}, "OPTT", "a misspelt segment", "high"),
    ("segmentCosts.asOf", "22-12-2026", "asOf", "a date typed day first"),
    ("broker.timeoutSeconds", 0, "timeoutSeconds", "no time to answer"),
    ("broker.timeoutSeconds", INF, "timeoutSeconds", "a call that never ends hangs the sync", "high"),
    ("broker.timeoutSeconds", True, "timeoutSeconds", "true is not 1"),
    ("broker.timeoutSeconds", 7.5, OK, "a decimal is a time"),
    ("broker.minCallGapSeconds", NAN, "minCallGapSeconds", "NaN compares false with everything"),
    ("broker.minCallGapSeconds", -1, "minCallGapSeconds", "a negative gap"),
    ("broker.maxRetries", 2.5, "maxRetries", "half a retry"),
    ("broker.maxRetries", 1000000, "maxRetries", "a million retries on a login the broker locks", "high"),
    ("broker.loginAttempts", 1.5, "loginAttempts", "half a login"),
    ("broker.loginAttempts", 100, "loginAttempts", "the broker locks the account long before", "high"),
    ("broker.backoffSeconds", [], "backoffSeconds", "no waits: the first retry fails on an empty list", "high"),
    ("broker.backoffSeconds", [2, -4], "backoffSeconds", "a negative wait"),
    ("broker.backoffSeconds", [2, "4"], "backoffSeconds", "text among numbers"),
    ("broker.password", "x", "broker.password", "a secret has no place in the settings", "high"),
])

rows("S3-PFC", "portfolio", _costs, [
    ("asOf", "20260930", "asOf", "no YYYY-MM-DD text"),
    ("asOf", "2026-02-30", "asOf", "a day that does not exist"),
    ("asOf", DROP, OK, "the date is a note"),
    ("brokerage", None, "brokerage", "null is no model"),
    ("brokerage.flatInr", INF, "brokerage.flatInr", "an endless fee", "high"),
    ("brokerage.flatInr", True, "brokerage.flatInr", "true is not 1"),
    ("brokerage.minInr", 21, "brokerage.minInr", "a least fee above the most", "high"),
    ("brokerage.minInr", 20, OK, "every order pays the flat fee"),
    ("brokerage.pct", 0.1, "brokerage.pct", "percent typed where a fraction belongs", "high"),
    ("brokerage.max", 20, "brokerage.max", "a key the model does not have"),
    ("sttPct", 0.1, "sttPct", "percent typed where a fraction belongs", "high"),
    ("sttPct", 0, OK, "a rate of nothing is allowed: a study may ask it"),
    ("sttPct", "0.001", "sttPct", "text for a number"),
    ("sttPct", NAN, "sttPct", "NaN spoils every size", "high"),
    ("sttPct", DROP, "sttPct", "a missing tax counts as none", "high"),
    ("nseTxnPct", 0.0030699, "nseTxnPct", "percent typed where a fraction belongs", "high"),
    ("stampBuyPct", 0.015, "stampBuyPct", "percent typed where a fraction belongs", "high"),
    ("stampBuyPct", -0.00015, "stampBuyPct", "a tax that pays you", "high"),
    ("gstPct", 18, "gstPct", "percent typed where a fraction belongs", "high"),
    ("dpGstPct", 18, "dpGstPct", "percent typed where a fraction belongs", "high"),
    ("dpSellInr", -20, "dpSellInr", "a fee that pays you", "high"),
    ("slippageBpsPerSide", {}, "slippageBpsPerSide.LargeCap", "no group at all", "high"),
    ("slippageBpsPerSide.SmallCap", DROP, "slippageBpsPerSide.SmallCap", "a missing group would trade for free", "high"),
    ("slippageBpsPerSide.SmallCap", 1001, "slippageBpsPerSide.SmallCap", "above the most a stress may set"),
    ("slippageBpsPerSide.SmallCap", 1000, OK, "the most a stress may set"),
    ("slippageBpsPerSide.LargeCap", 0, OK, "no slippage is a question a study may ask"),
    ("slippageBpsPerSide.Largecap", 10, "slippageBpsPerSide.Largecap", "a misspelt group beside the right one: a change to it does nothing"),
    ("slipageBpsPerSide", {}, "slipageBpsPerSide", "a misspelt block"),
])

rows("S3-HPO", "hpo", _study, [
    ("tries", 0, "tries", "a study of nothing"),
    ("tries", 201, "tries", "above the hard cap", "high"),
    ("tries", 200, OK, "the hard cap itself"),
    ("tries", True, "tries", "true is not 1"),
    ("tries", 10.0, "tries", "a decimal for a count"),
    ("tries", "10", "tries", "text for a number"),
    ("tries", DROP, "tries", "how many must be said"),
    ("seed", -1, "seed", "the sampler takes no negative seed"),
    ("seed", 2**64, "seed", "a seed above what the sampler takes fails in the middle of a run"),
    ("workers", 0, "workers", "nobody works"),
    ("workers", 33, "workers", "above the hard cap"),
    ("workers", True, "workers", "true is not 1"),
    ("name", "Suite 3", "name", "capitals and a space in a file name"),
    ("name", "suite\n", "name", "a line break at the end passes a $ in the pattern"),
    ("name", "../escape", "name", "a path for a name", "high"),
    ("strategy", "", "strategy", "no strategy"),
    ("strategy", "   ", "strategy", "a name of spaces"),
    ("strategy", ["simple"], "strategy", "a list for a name"),
    ("overlays", "a.json", "overlays", "one path without its list"),
    ("overlays", [""], "overlays", "an empty path"),
    ("params", {}, "params", "nothing to tune"),
    ("params", {f"p{i}": {} for i in range(9)}, "params", "above the hard cap of 8", "high"),
    ("params.top_n", None, "params.top_n", "null is no range"),
    ("params.top_n", {"step": 2}, "params.top_n", "the step is the strategy's own"),
    ("params.top_n", {"settings": ["a"]}, "params.top_n.settings", "a tie of one"),
    ("params.top_n", {"settings": ["a", "a"]}, "params.top_n.settings", "a setting tied to itself"),
    ("goal", "sharpe", "goal", "no such goal"),
    ("goal", ["sharpe"], "goal", "a list for a name"),
    ("sampler", "TPE", "sampler", "capitals"),
    ("caps", [], "caps", "a list for an object"),
    ("caps", {"nosuch": {"min": 1}}, "nosuch", "no such figure", "high"),
    ("engine", "", "engine", "an empty name"),
    ("trys", 5, "trys", "a misspelt key"),
])
