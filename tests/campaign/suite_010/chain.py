"""Suite 10, one market through every layer (S10-CHN): a made-up Friday goes through the market data store, the strategy, the risk manager,
the record and the report. Two things happen on that day, and all the layers must still tell the same facts.

The day: Rs 7,00,000 cash, OLD 100 shares at 250 and KEEP 200 at 240 held; the strategy wants ABC (260) and DEF (255) at equal weights."""
# ruff: noqa: E501 - a check and its message share a line

from itertools import combinations

from tests.campaign.suite_002 import ask
from tests.campaign.suite_002.ask import Row
from tests.campaign.suite_007.law import HOLDS

PRELUDE = '''
import html, re
from app.adapters import record
from marketdata.core.models import Action
from tests.app.daily_helpers import settings
from tests.app.live_helpers import FRIDAY, NOW, THURSDAY
from tests.app.test_live_run import LIVE_VALUES, LiveEnv
class World(LiveEnv):
    def runTest(self): pass
PRICE = {"ABC": 260.0, "DEF": 255.0, "XYZ": 245.0, "OLD": 250.0, "KEEP": 240.0}
def day(what):
    """The world of a Friday on which these things happen, before its run: the test kit, what is held, the cash and the day's money in or out."""
    w = World(); w.setUp(); acc, par, flow = {}, {}, 0.0
    held = {"OLD": [100, 250.0], "KEEP": [200, 240.0]}; lists = {}
    for t, p in PRICE.items(): w.price(t, [p] * len(w.days), volume=2e4 if t == "ABC" and "thin" in what else 1e7)
    if "split" in what:
        w.price("OLD", [250.0] * (len(w.days) - 1) + [125.0]); w.store_actions.append(Action("OLD", FRIDAY, "split", 2.0, None, "NSE")); held["OLD"] = [200, 125.0]
    if "dividend" in what: w.store_actions.append(Action("KEEP", FRIDAY, "dividend", None, 4.0, "NSE"))
    w.cfg["gate"]["maxMissingShare"] = 0.5  # two stocks are held: at the live 10% one without a price stops the day, as documented
    if "noprice" in what: w.price("KEEP", [240.0] * (len(w.days) - 1), days=w.days[:-1])
    w.buckets(SmallCap=list(PRICE)); w.changed()
    if "t2t" in what: lists["t2t"] = ["OLD"]
    if "gsm" in what: lists["gsm"] = ["KEEP"]
    if "band" in what: lists["bands"] = {"ABC": 5}
    w.no_surveillance() if "nolists" in what else w.surveillance(**lists)
    if "halted" in what: acc["tradingState"] = "halted"
    if "sellsonly" in what: acc["tradingState"] = "sellsOnly"
    if "oneorder" in what: acc["maxOrdersPerDay"] = 1
    if "donottrade" in what: acc["doNotTrade"] = ["ABC"]
    if "heat" in what: acc["heatCapPct"] = 0.01
    if "sellall" in what: par["sell_all"] = True
    if "fails" in what: par["fail"] = True
    w.account(values={LIVE_VALUES: settings(**par)}, **acc)
    if "withdraw" in what: flow = -650000.0
    if "deposit" in what: flow = 300000.0
    w.flows([("2026-01-01", "OPENING", 700000)] + ([(FRIDAY, "WITHDRAWAL" if flow < 0 else "DEPOSIT", abs(flow))] if flow else []))
    w.book([(t, q, p, "2026-08-03") for t, (q, p) in held.items()])
    if "own" in what: w.ledger_status(untracked=("ABC",))
    if "drawdown" in what:  # Thursday's value was Rs 10,00,000, its peak
        (w.risk / "nav").mkdir(parents=True, exist_ok=True)
        (w.risk / "nav" / "nav_actual.csv").write_text("date,positions_value,nav,flow,twr_index,cash,bench_close,active_regime,rung\\n" + THURSDAY + ",300000,1000000,0,1.0,700000,20000,BULL,0\\n", encoding="utf-8")
    return w, held, 700000.0 + flow, flow
def text(page): return html.unescape(re.sub("<[^>]+>", " ", page))
def through(*what):
    """Run the day and compare what each layer says; "holds", or the first difference."""
    w, held, cash, flow = day(what)
    try:
        rep = w.run_risk(); s = w.signals()
        if s is None: return f"no signals: {rep.status()} {rep.error}"
        acts = {(a["ticker"], a["side"], a["qty"]) for a in s["actions"]}; buys = [a for a in s["actions"] if a["side"] == "BUY"]; sells = {a["ticker"]: a["qty"] for a in s["actions"] if a["side"] == "SELL"}
        bad = []
        def must(ok, line): ok or bad.append(line)
        # the same orders in the signal file, the review and the record
        review = next(j for p, d, j in w.reviews() if p == "live"); orders = {(o["ticker"], o["side"], o["qty"]) for o in review["orders"]}
        intents = {(e.payload["ticker"], e.payload["side"], e.payload["qty"]) for e in w.intents()}
        must(acts == orders == intents, f"orders differ: file {sorted(acts)}, review {sorted(orders)}, record {sorted(intents)}")
        must(len(s["actions"]) == len({a["ticker"] for a in s["actions"]}), "a stock has two orders")
        # one value of the account, and it is cash and shares at the last close (money in or out counts from the second valuation on)
        nav = cash + sum(q * p for q, p in held.values()); row = w.nav_rows().iloc[-1]
        must(abs(s["nav"]["navInr"] - nav) < 0.01 and abs(row.nav - nav) < 0.01 and row.date == FRIDAY, f"value {nav} by hand, file {s['nav']['navInr']}, record {row.nav} on {row.date}")
        must(abs(s["nav"]["cashInr"] - cash) < 0.01 and abs(row.cash - cash) < 0.01 and abs(row.flow - (flow if "drawdown" in what else 0)) < 0.01, f"cash {cash}/{flow} by hand, file {s['nav']['cashInr']}, record {row.cash}/{row.flow}")
        grew = (nav - flow) / 1e6 if "drawdown" in what else 1.0
        must(abs(s["nav"]["twrIndex"] - grew) < 1e-4 and abs(row.twr_index - grew) < 1e-4, f"growth {grew} by hand, file {s['nav']['twrIndex']}, record {row.twr_index}")
        must({p["ticker"]: p["qty"] for p in s["positions"]} == {t: q for t, (q, _) in held.items()}, f"held: {s['positions']}")
        # what each happening forbids or asks for
        halted, failed = "halted" in what, "fails" in what
        must(not halted or not acts, f"orders on a halted account: {sorted(acts)}")
        must(not buys or not {"sellsonly", "nolists", "fails"} & set(what), f"buys: {buys}")
        must(not {"band", "donottrade"} & set(what) or all(a["ticker"] != "ABC" for a in buys), "a blocked stock is bought")
        gone = set() if halted else ({"OLD"} if "t2t" in what and "nolists" not in what else set()) | ({"KEEP"} if "gsm" in what and "nolists" not in what else set()) | (set(held) if "sellall" in what and not failed else set())
        if "noprice" in what and not ("sellall" in what and not failed): gone -= {"KEEP"}  # no close today: the risk manager never sells it (ADR 0015)
        want = {t: held[t][0] for t in gone}
        if "drawdown" in what and "withdraw" in what and not halted:  # what is left is worth more than the cap allows: the excess is sold, no more than one trim
            left = sum((q - sells.get(t, 0)) * p for t, (q, p) in held.items()); most = s["exposure"]["finalCap"] * nav
            kept_by_rule = sum(q * p for t, (q, p) in held.items() if t not in gone)
            must(left <= most + 1 or any("CAP_NOT_REACHED" in x for x in s["warnings"]), f"left {left} above the cap {most}")
            must(all(sells.get(t) == q for t, q in want.items()) and all(0 < q <= held[t][0] for t, q in sells.items()), f"sells {sells}, asked for {sorted(gone)}")
            must(kept_by_rule <= most or left >= most - 260 or left == 0, f"sold down to {left}, the cap allows {most}")
        else: must(sells == want, f"sells {sells}, asked for {sorted(gone)}")
        # the limits, by hand
        room = {a["ticker"]: a["notionalInr"] for a in buys}
        must(all(v <= 0.06 * nav + 1 for v in room.values()), f"more than 6% of {nav} in one stock: {room}")
        must(sum(room.values()) <= cash + sum(held[t][0] * held[t][1] for t in gone if not (t == "KEEP" and "noprice" in what)) - 0.02 * nav + 1, f"buys {room} are more than the cash {cash}")
        kept = sum(q * p for t, (q, p) in held.items() if t not in gone); cap = s["exposure"]["finalCap"]
        must(not buys or kept + sum(room.values()) <= cap * nav + 1, f"invested above the cap {cap}")
        must("drawdown" not in what or cap < 1, f"no cap after a fall of {1 - grew:.0%}")
        spent = len(want) if "sellall" in what and not failed else 0  # the strategy's sells count, the risk manager's do not
        must("oneorder" not in what or len(buys) <= max(0, 1 - spent), f"{len(buys)} buys, one order allowed")
        must("heat" not in what or sum(a["qty"] * (a["refPriceInr"] - a["stop"]) for a in buys) <= 0.01 * nav + 1, "the buys risk more than 1%")
        must("thin" not in what or room.get("ABC", 0) <= 0.005 * 2e4 * 260 + 1, f"ABC {room.get('ABC')} is more than half a percent of its daily trade")
        must(failed or halted or {"sellsonly", "nolists", "withdraw", "heat"} & set(what) or {"oneorder", "sellall"} <= set(what) or bool(buys), f"nothing forbids a buy, and none was made: {s['verdicts']}")
        # what the owner reads
        sub, mail = rep.digest(NOW); page = text((w.risk / "reports" / f"report_{FRIDAY}.html").read_text(encoding="utf-8"))
        for t, side, q in acts: must(t in page and str(q) in page.replace(",", ""), f"{side} {q} {t} is not on the page")
        for t in gone - (set(held) if "sellall" in what else set()): must(t in mail, f"the sale of {t} is not in the mail")
        must("noprice" not in what or "NO_ROW:KEEP" in mail, "the mail does not name the stock without a price")
        must(f"{nav:,.0f}" in mail, f"the value {nav:,.0f} is not in the mail: {mail[:300]}")
        must(not failed or rep.status() != "ok" and "FAIL" in (sub + mail).upper(), f"a failed strategy reads as {sub}")
        # the same night again adds nothing
        before = (sorted(intents), len(w.nav_rows()), json.dumps(w.signals()["actions"])); w.run_risk()
        after = (sorted((e.payload["ticker"], e.payload["side"], e.payload["qty"]) for e in w.intents()), len(w.nav_rows()), json.dumps(w.signals()["actions"]))
        must(before == after, "a second run changed the day")
        return "; ".join(bad)[:900] or "holds"
    finally: w.doCleanups()
'''

WORDS = {
    "split": "a 2:1 split of a held stock", "t2t": "a held stock goes to trade-to-trade", "gsm": "a held stock goes under graded surveillance",
    "band": "the best candidate gets a 5% band", "nolists": "the exchange's lists did not arrive", "halted": "the account is halted",
    "sellsonly": "the account only sells", "noprice": "a held stock did not trade", "withdraw": "most of the cash is taken out",
    "sellall": "the strategy sells everything", "fails": "the strategy fails", "drawdown": "the account is far below its peak",
    "oneorder": "one order a day is allowed",
    "dividend": "a held stock goes ex-dividend", "deposit": "money comes in", "own": "Deba owns the candidate too", "donottrade": "the candidate is on the do-not-trade list",
    "heat": "the risk budget is 1%", "thin": "the candidate hardly trades",
}
PAIRED = list(WORDS)[:13]
PAIRS = [p for p in combinations(PAIRED, 2) if p != ("halted", "sellsonly")]  # one account has one state


def say(what: tuple[str, ...]) -> str:
    return " and ".join(WORDS[w] for w in what)


ask.table("S10-CHN", 1, "chain", "app", PRELUDE, [
    Row("market", f"{say(w)[0].upper()}{say(w)[1:]}: every layer tells the same day", f"r = through(*{w!r})", HOLDS, "high")
    for w in [*((x,) for x in list(WORDS)[13:]), *PAIRS]])
