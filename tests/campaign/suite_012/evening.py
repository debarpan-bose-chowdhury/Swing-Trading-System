"""The Engine's evening late, twice or out of order: it runs at any hour its tries allow, before or after the sync and the update, a day is left out,
or the evaluation comes before the run. What it decides must depend on the day, never on when or how often it was asked."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_011.again import EVENING

LATE = EVENING + '''
from datetime import datetime
from app.cli import Gate
from app.services import evaluate
from app.services.common import Report
from strategy_sdk.api import StateInvalid
from tests.app.live_helpers import LOG
import argparse
def t(s): return datetime.fromisoformat(s + ":00+05:30")
EARLY, LAST = t("2026-09-25T21:45"), t("2026-09-28T07:45")
def told(rep): return rep.status(), " ".join(map(str, rep.lines)) + str(rep.error or "")
def tried(w, now=NOW, force=False):
    """One try: what it came to."""
    try: rep = w.run_risk(now=now, force=force)
    except Gate as e: return "waits", str(e)
    except (ValueError, StateInvalid) as e: return "refused", str(e)
    return ("quiet", "") if rep.quiet else told(rep)
def judged(w, now):
    rep = Report("evaluate")
    try: evaluate.run(w.cfg, now, LOG, rep, argparse.Namespace(force=False, check=False), w.md)
    except Gate as e: return "waits", str(e)
    return ("quiet", "") if rep.quiet else told(rep)
def friday(what, f):
    w, held, cash, flow = day(what)
    try: w.strategy_home(); return f(w)
    finally: w.doCleanups()
def orders(w): x = facts(w); return {k: x[k] for k in ("orders", "intents", "navs")}
def at(what, *when):
    """The day's orders after tries at these moments."""
    return friday(what, lambda w: ([tried(w, x) for x in when], orders(w))[1])
def nothing(w): x = facts(w); return [x["orders"], x["intents"], x["memory"], x["done"]] == [None, [], False, False]
'''
once = lambda *a, **k: law(*a, n=1, **k)
WHEN = {"2026-09-25T23:59": "at 23:59", "2026-09-26T00:00": "at midnight", "2026-09-26T11:00": "on Saturday morning", "2026-09-27T20:30": "on Sunday evening", "2026-09-28T07:45": "on Monday at 07:45", "2026-09-28T09:20": "on Monday after the market opened"}
DAYS = {(): "a plain Friday", ("split",): "a Friday with a split", ("drawdown",): "a Friday in a deep drawdown", ("withdraw",): "a Friday with a large withdrawal", ("t2t", "gsm"): "a Friday with two held shares on lists"}
rows = [once("support", f"The run of {name} made {word}: its orders are those of 21:45", f"return at({what!r}, t({when!r})), at({what!r}, EARLY)") for when, word in WHEN.items() for what, name in DAYS.items()]
rows += [once("chaos", f"{name[0].upper() + name[1:]} is tried every few hours until Monday: one set of orders, one value of the day", f"return at({what!r}, EARLY, *map(t, {list(WHEN)[:5]!r})), at({what!r}, EARLY)") for what, name in DAYS.items()]
BEHIND = {
    "the day's sync has not run": ("w.ledger_status(good=THURSDAY)", "w.ledger_status()", "sync"),
    "the day's sync failed": ("w.ledger_status('failed', good=THURSDAY)", "w.ledger_status()", "sync"),
    "the index has no row for the day": ("w.index(days=w.days[:-1])", "w.index()", "2026-09-25"),
    "most held shares have no price of the day": ("[w.price(x, [250.0] * (len(w.days) - 1), days=w.days[:-1]) for x in ('OLD', 'KEEP')]; w.changed()", "[w.price(x, [p] * len(w.days), volume=1e7) for x, p in (('OLD', 250.0), ('KEEP', 240.0))]; w.changed()", "held tickers"),
}
for name, (broken, mended, word) in BEHIND.items():
    rows += [
        once("support", f"Friday at 21:45 {name}: the try waits, names it, and nothing is written", f"def f(w):\n    {broken}; s, x = tried(w, EARLY); return [s, {word!r} in x, nothing(w)]\nreturn friday((), f), ['waits', True, True]"),
        once("support", f"Friday at 21:45 {name}, an hour later it is there: the orders are those of a run without the wait", f"def f(w):\n    {broken}; tried(w, EARLY); {mended}; tried(w, t('2026-09-25T22:45')); return orders(w)\nreturn friday((), f), at((), EARLY)"),
        once("support", f"{name[0].upper() + name[1:]} until the last try on Monday morning: that one fails and says so, and writes no order", f"def f(w):\n    {broken}; a = tried(w, t('2026-09-27T20:45'))[0]; s, x = tried(w, LAST); return [a, s, 'no signals for 2026-09-25' in x, nothing(w)]\nreturn friday((), f), ['waits', 'failed', True, True]"),
    ]
rows += [
    once("support", "The evaluation comes before the run: it waits and writes nothing", "def f(w): s, x = judged(w, EARLY); return [s, '2026-09-25' in x, (w.risk / 'nav' / 'positions_daily.csv').exists()]\nreturn friday((), f), ['waits', True, False]"),
    once("support", "The evaluation came too early, then the run, then the evaluation again: it is done", "def f(w): a = judged(w, EARLY)[0]; tried(w, EARLY); return [a, judged(w, t('2026-09-25T23:30'))[0]]\nreturn friday((), f), ['waits', 'ok']"),
    once("support", "The run never came: the evaluation's last try fails and names the day", "def f(w): s, x = judged(w, LAST); return [s, '2026-09-25' in x]\nreturn friday((), f), ['failed', True]"),
    once("architect", "The evaluation changes neither the orders nor the day's value", "def f(w): tried(w, EARLY); a = facts(w); judged(w, EARLY); return facts(w), a\nreturn friday((), f)"),
    once("support", "The evaluation made on Monday morning writes the position rows of Friday evening", "def f(now):\n    def g_(w): tried(w, EARLY); judged(w, now); return (w.risk / 'nav' / 'positions_daily.csv').read_text()\n    return friday((), g_)\nreturn f(LAST), f(EARLY)"),
    once("support", "The evaluation made twice leaves each position row once", "def f(w): tried(w, EARLY); judged(w, EARLY); p = w.risk / 'nav' / 'positions_daily.csv'; a = p.read_text(); judged(w, LAST); return p.read_text(), a\nreturn friday((), f)"),
    once("market", "The clock stands before Friday's session is final: no run decides on Friday's unfinished day", "def f(w): tried(w, t('2026-09-25T19:59')); return (w.risk / 'signals' / 'signals_2026-09-25.json').exists()\nreturn friday((), f), False"),
    once("chaos", "The clock was set back to Thursday after Friday's run: Friday's orders and value stay as they are", "def f(w): tried(w, EARLY); a = orders(w); tried(w, t('2026-09-24T21:45')); return orders(w), a\nreturn friday((), f)"),
    once("chaos", "Two forced runs of the same Friday: the orders are in the record once, and one value", "def f(w): tried(w, EARLY); a = orders(w); tried(w, EARLY, True); tried(w, LAST, True); return orders(w), a\nreturn friday((), f)"),
    once("chaos", "A try while the market data update still writes waits, and the next one decides as ever", "def f(w):\n    w.running = EARLY; w.changed(); s = tried(w, EARLY)[0]; a = nothing(w); w.running = None; w.changed(); tried(w, LAST); return [s, a, orders(w)]\nreturn friday((), f), ['waits', True, at((), EARLY)]"),
]
for what, name in DAYS.items():
    rows += [
        once("architect", f"The report and the signal file of {name}, run late: nothing in the orders names another day", f"def f(w): tried(w, LAST); s = w.signals(); return [s['asOf'], s['executionDate']]\nreturn friday({what!r}, f), ['2026-09-25', '2026-09-28']"),
        once("support", f"The strategy's memory after {name} is the same run at 21:45 or on Monday morning", f"def f(now):\n    def g_(w): tried(w, now); m = w.memory(); return {{k: v for k, v in m.items() if 'At' not in k and k != 'fingerprint'}}\n    return friday({what!r}, g_)\nreturn f(LAST), f(EARLY)"),
        once("economist", f"The value of {name} is the same run at 21:45 or on Monday morning", f"def f(now):\n    def g_(w): tried(w, now); return w.nav_rows().to_dict('records')\n    return friday({what!r}, g_)\nreturn f(LAST), f(EARLY)"),
    ]
rows += [once("support", f"The mail of {name}'s run made on Monday morning lists the orders of 21:45", f"def f(now):\n    def g_(w): rep = w.run_risk(now=now); x = rep.digest(now)[1]; return sorted(k for k in PRICE if k in x)\n    return friday({what!r}, g_)\nreturn f(LAST), f(EARLY)") for what, name in DAYS.items()]
rows += [
    once("support", "Friday's run was never made and the computer comes back on Tuesday: nothing is decided for the lost Friday", "def f(w): tried(w, t('2026-09-29T10:00')); return nothing(w)\nreturn friday((), f)"),
    once("support", "A read-only look at the record between two tries changes neither", "def f(w):\n    tried(w, EARLY); a = orders(w); w.nav_rows(); s = tried(w, LAST)[0]; return [s, orders(w)], ['quiet', a]\nreturn friday((), f)"),
    once("market", "The sync of Saturday came between two tries of Friday's run: the orders are Friday's, once", "def f(w): tried(w, EARLY); a = orders(w); w.ledger_status(good='2026-09-25'); tried(w, LAST); return orders(w), a\nreturn friday((), f)"),
    once("security", "A try that waits leaves the accepted limits as they were", "def f(w):\n    w.ledger_status(good=THURSDAY); p = w.risk_home / 'account.json'; a = p.read_bytes(); tried(w, EARLY); return p.read_bytes() == a\nreturn friday((), f)"),
    once("support", "The evaluation waits while the market data update still writes, and is done after it", "def f(w):\n    tried(w, EARLY); w.running = EARLY; w.changed(); a = judged(w, EARLY)[0]; w.running = None; w.changed(); return [a, judged(w, LAST)[0]]\nreturn friday((), f), ['waits', 'ok']"),
]
table("S12-EVE", 1, "app", "app", LATE, rows)
