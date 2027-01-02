"""The portfolio's record after the computer was off: the owner and the broker went on, and the first sync back runs at 16:30, before the
market data store has caught up with the missed days (20:30). Whatever happened meanwhile, the record must come to the broker's shares."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_011.again import MONTH

AWAY = MONTH + '''
import random
class Away(World):
    """A world whose computer is off on some days. ready: the store has caught up before the first sync back (else it hears of it all the day after)."""
    def __init__(s, g, off=(), ready=False): super().__init__(g); s.off, s.ready, s.i, s.back, s.past = set(off), ready, -1, False, []
    def tell(s):
        s.past += [(t, s.day, s.px[t]) for t in NAMES]
        if s.back and not s.ready: return
        for t, d, p in s.past: s.market.closes_by[t, d] = p
        s.past = []; super().tell()
    def sync(s, **k):
        if s.i in s.off: s.past += [(t, s.day, s.px[t]) for t in NAMES]; s.back = True; return None
        return super().sync(**k)
    def night(s): on = s.i not in s.off; super().night(); s.i += 1; s.back = s.back and not on
def away(g, off, story, look, days=9, ready=False, rest=10):
    w = Away(g, off, ready)
    try:
        w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200, False); w.sync(); w.night()
        for i in range(days): story(w, i); w.night()
        w.rest(rest); return look(w)
    finally: w.close()
def quiet(at=None, *what, **k):
    """Trades on the days the computer is on; on the days it is off nothing but the action."""
    def story(w, i):
        if i == at: w.action(*what, **k)
        if i not in w.quiet: w.some(mine=None)
        w.sync()
    return story
def twin(g, off, story, days=9, **k):
    """The same days lived twice, with the computer off and with it on: what the owner sees of the record."""
    seed, out = g.random(), []
    for o in (off, ()):
        w = Away(random.Random(seed), o, **k); w.quiet = set(off); w.busy = lambda t: t == "AAA"  # the action's share is not traded, so both worlds trade alike
        try:
            w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200, False); w.sync(); w.night()
            for i in range(days): story(w, i); w.night()
            w.rest(10); out.append(owner_sees(w))
        finally: w.close()
    return tuple(out)
def owner_sees(w):
    b = w.book(); return [round(b.cash, 2), {(t, p): (q.qty, round(q.cost, 2) if hasattr(q, "cost") else sorted((l.acquired, l.qty) for l in q.lots)) for p in b.parts for t, q in b.positions(p).items()}, sorted((i[1], round(i[3], 2)) for i in b.income), sound(w)]
def act(kind, at, **k):
    def story(w, i):
        if i == at and w.qty["AAA"]: w.action(kind, "AAA", **{a: (v(w.g) if callable(v) else v) for a, v in k.items()})
        w.some(mine=None); w.sync()
    return story
def named(w): return [d for r in w.reports for d in r.block.get("missedTradingDays", [])]
def lines(w, *words): return [x for r in w.reports for x in r.lines if x.startswith(words)]
def order_then_off(g, side, off, look, t="CCC", ready=False, qty=20):
    """An order of the evening before is filled on the first of the days off."""
    w = Away(g, off, ready)
    try:
        w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200, False); w.sync(); w.night(); w.sync(); w.night()
        for i in range(1, max(off) + 2):
            if i == min(off): w.price = w.px[t]; w.trade(t, side, qty)
            w.sync(); w.night()
        w.rest(3); return look(w)
    finally: w.close()
def bought(w, t): return sum(e.get("qty") for e in w.events("Buy") if e.get("ticker") == t)
def flow(w, *rows):
    f = Path(w.env.cfg["cashFlowsFile"]); f.write_text(f.read_text(encoding="utf-8") + "".join(r + "\\n" for r in rows), encoding="utf-8")
def still(g, look, off=(2, 3), do=lambda w, i: None, days=6, **k):
    """No trades after the first day; do(w, i) happens on day i."""
    def story(w, i): do(w, i); w.sync()
    return away(g, off, story, look, days, rest=3, **k)
'''
once = lambda *a, **k: law(*a, n=1, **k)
few = lambda *a, n=2, **k: law(*a, n=n, **k)
OFF = {"one day": (3,), "two days in a row": (3, 4), "a whole week": (2, 3, 4, 5, 6), "every other day": (1, 3, 5, 7), "all but one day of two weeks": (0, 1, 2, 3, 5, 6, 7, 8), "a month": tuple(range(2, 24))}
days = lambda o: max(9, max(o) + 2)
rows = []
for what, o in OFF.items():
    at, n = o[len(o) // 2], days(o)
    LIVES = {"the strategy trades on": "plain", "both parts trade on": "mixed", "trades and a split": f"act('Split', {at}, ratio=two)", "trades and a bonus": f"act('Bonus', {at}, ratio=up)",
             "trades and a bonus credited late": f"act('Bonus', {at}, credit=3, ratio=2.0)", "trades and a dividend": f"act('Dividend', {at}, perShare=2.5)", "trades and a split on the first day back": f"act('Split', {max(o) + 1}, ratio=two)"}
    QUIET = {"nothing happens": "quiet()", "a split": f"quiet({at}, 'Split', 'AAA', ratio=2.0)", "a bonus": f"quiet({at}, 'Bonus', 'AAA', ratio=1.5)", "a dividend": f"quiet({at}, 'Dividend', 'AAA', perShare=2.5)", "a split credited late": f"quiet({at}, 'Split', 'AAA', credit=2, ratio=5.0)"}
    rows += [few("chaos", f"The computer is off for {what} while {life}: the record comes to the broker's shares and verifies", f"return away(g, {o}, {code}, level, {n})") for life, code in LIVES.items()]
    rows += [few("market", f"The computer is off for {what} and meanwhile no trade but {life}: the record ends as if it had been on", f"return twin(g, {o}, {code}, {n})") for life, code in QUIET.items()]
    rows += [
        few("support", f"The computer is off for {what}: the first sync back names each missed trading day, once", f"def look(w): return named(w), w.gone\ndef story(w, i):\n    w.gone = getattr(w, 'gone', []) + [w.day] * (i in w.off); w.some(); w.sync()\nreturn away(g, {o}, story, look, {n})"),
        few("architect", f"The computer is off for {what} while both parts trade on: every share is one life, and a replay agrees", f"return away(g, {o}, mixed, alone, {n})"),
    ]
for k, span in {1: "a day", 2: "two days", 3: "three days"}.items():
    o = tuple(range(2, 2 + k))
    rows += [
        once("market", f"The strategy's buy order is filled on the first of {span} with the computer off: the shares are the strategy's", f"return order_then_off(g, 'BUY', {o}, lambda w: [w.parts('CCC', 'strategy'), w.parts('CCC', 'own')]), [20, 0]"),
        once("market", f"The strategy's sell order is filled on the first of {span} with the computer off: its shares are gone and the sale awaits the real price", f"return order_then_off(g, 'SELL', {o}, lambda w: [w.parts('AAA', 'strategy'), any('ESTIMATED sales awaiting' in x for x in w.reports[-1].lines)], 'AAA', qty=40), [60, True]"),
        once("market", f"The real price of a sale made in {span} with the computer off is typed in: the cash is the sale's real money", f"def look(w):\n    c = w.book().cash; e = w.events('Sell')[-1]; own_files(w, 'corrections.csv', f'{{e.key}},{{w.price}},{{e.day}}'); w.night(); w.sync(); d = w.events('Sell')[-1]\n    return [round(w.book().cash - c, 2), unread(w.reports[-1])], [round(40 * (w.price - e.get('price')), 2), []]\nreturn order_then_off(g, 'SELL', {o}, lambda w: (lambda a, b: a[1] == [] and abs(a[0] - b[0]) < 2 or (a, b))(*look(w)), 'AAA', qty=40)"),
    ]
rows += [
    once("market", "One purchase on a day the computer was off is booked at the price the broker shows for it", "def look(w): e = w.events('Buy')[-1]; return abs(e.get('price') - w.price) < 0.02 or (e.get('price'), w.price)\nreturn order_then_off(g, 'BUY', (2,), look)"),
    once("economist", "More of a held stock bought on a day the computer was off: the new shares' price is worked out from the broker's average", "def look(w): e = w.events('Buy')[-1]; return [e.get('qty'), abs(e.get('price') - w.price) < 0.05], [20, True]\nreturn order_then_off(g, 'BUY', (2,), look, 'AAA')"),
    once("support", "A purchase made while the computer was off is a MISSED_BUY line of the first sync back, in no later one", "return order_then_off(g, 'BUY', (2, 3), lambda w: [len(lines(w, 'MISSED_BUY CCC')), 'MISSED_BUY' in ' '.join(w.reports[-1].lines)]), [1, False]"),
    once("support", "A sale made while the computer was off is a MISSED_SELL line of the first sync back, in no later one", "return order_then_off(g, 'SELL', (2, 3), lambda w: [len(lines(w, 'MISSED_SELL AAA')), 'MISSED_SELL' in ' '.join(w.reports[-1].lines)], 'AAA'), [1, False]"),
    once("market", "The owner's own purchase while the computer was off goes to the owner's part", "def do(w, i):\n    if i == 2: w.trade('CCC', 'BUY', 30, False)\nreturn still(g, lambda w: [w.parts('CCC', 'strategy'), w.parts('CCC', 'own')], do=do), [0, 30]"),
    once("market", "The owner's own sale while the computer was off leaves the strategy's shares alone", "def do(w, i):\n    if i == 2: w.trade('BBB', 'SELL', 50, False)\nreturn still(g, lambda w: [w.parts('AAA', 'strategy'), w.parts('BBB', 'own')], do=do), [100, 150]"),
    once("market", "Bought and sold again while the computer was off: no share is invented and the record is idle", "def do(w, i):\n    if i in (2, 3): w.trade('CCC', 'BUY' if i == 2 else 'SELL', 30, False)\nreturn still(g, lambda w: [w.held(), bought(w, 'CCC')], do=do), [dict(AAA=100, BBB=200, CCC=0), 0]"),
    once("market", "Everything was sold while the computer was off: the record is empty too", "def do(w, i):\n    if i == 2: w.trade('AAA', 'SELL', 100); w.trade('BBB', 'SELL', 200, False)\nreturn still(g, lambda w: [w.held(), sound(w)], do=do), [dict(AAA=0, BBB=0, CCC=0), True]"),
    once("support", "Money paid in while the computer was off is booked once, in full", "def do(w, i):\n    if i == 2: w.was = w.book().cash; flow(w, f'{w.day},DEPOSIT,5000,more')\nreturn still(g, lambda w: round(w.book().cash - w.was, 2), do=do), 5000.0"),
    once("support", "Money taken out while the computer was off is booked once, in full", "def do(w, i):\n    if i == 2: w.was = w.book().cash; flow(w, f'{w.day},WITHDRAWAL,5000,less')\nreturn still(g, lambda w: round(w.book().cash - w.was, 2), do=do), -5000.0"),
    once("support", "Money in and out on different days off is booked row by row", "def do(w, i):\n    if i == 2: w.was = w.book().cash; flow(w, f'{w.day},DEPOSIT,5000,a')\n    if i == 3: flow(w, f'{w.day},WITHDRAWAL,2000,b')\nreturn still(g, lambda w: round(w.book().cash - w.was, 2), do=do), 3000.0"),
    once("support", "A move dated on a day the computer was off is carried out once", "def do(w, i):\n    if i == 3: own_files(w, 'moves.csv', f'{w.day},BBB,50,strategy')\nreturn still(g, lambda w: [w.parts('BBB', 'strategy'), w.parts('BBB', 'own'), len(w.events('Move')), unread(w.reports[-1])], do=do), [50, 150, 1, []]"),
    once("market", "Two dividends of one share while the computer was off are both paid, each once", "def do(w, i):\n    if i in (2, 3): w.action('Dividend', 'AAA', perShare=1.0 + i)\nreturn still(g, lambda w: (sorted(i[3] for i in w.book().income), [300.0, 400.0]), do=do)"),
    once("market", "A dividend on the old shares and then a split, both while the computer was off: the dividend is paid on the old count", "def do(w, i):\n    if i == 2: w.action('Dividend', 'AAA', perShare=3.0)\n    if i == 3: w.action('Split', 'AAA', ratio=2.0)\nreturn still(g, lambda w: [sorted(i[3] for i in w.book().income), w.held()['AAA'], sound(w)], do=do), [[300.0], 200, True]"),
    once("market", "A split and then a dividend on the new shares, both while the computer was off: the dividend is paid on the new count", "def do(w, i):\n    if i == 2: w.action('Split', 'AAA', ratio=2.0)\n    if i == 3: w.action('Dividend', 'AAA', perShare=3.0)\nreturn still(g, lambda w: [sorted(i[3] for i in w.book().income), w.held()['AAA'], sound(w)], do=do), [[600.0], 200, True]"),
    once("market", "Two splits of one share while the computer was off: the shares are the broker's", "def do(w, i):\n    if i in (2, 3): w.action('Split', 'AAA', ratio=2.0)\nreturn still(g, lambda w: [w.held()['AAA'], sound(w)], do=do), [400, True]"),
    once("economist", "A split while the computer was off changes neither the cash nor what the shares cost", "def do(w, i):\n    if i == 2: w.was = w.book().cash; w.action('Split', 'AAA', ratio=5.0)\nreturn still(g, lambda w: [w.book().cash == w.was, bought(w, 'AAA'), w.events('Sell')], do=do), [True, 100, []]"),
    once("support", "A holiday while the computer was off is not among the missed days", "def do(w, i):\n    if i == 2: w.market.holidays.add(w.day)\n    if i == 3: w.only = w.day\nreturn still(g, lambda w: (named(w), [w.only]), do=do)"),
    once("support", "A Saturday session while the computer was off is among the missed days", "def do(w, i):\n    if w.d.weekday() == 4 and not w.market.special and i in w.off: w.sat = (w.d + timedelta(days=1)).isoformat(); w.market.special.add(w.sat)\nreturn still(g, lambda w: (w.sat in named(w), True), off=(2, 3, 4, 5), do=do, days=8)"),
    once("support", "A weekend with the computer off is no missed day", "return still(g, named, off=(), days=8), []"),
    once("chaos", "The computer goes off again the day after it came back, and again: each missed day is named once", "def do(w, i): w.gone = getattr(w, 'gone', []) + [w.day] * (i in w.off)\nreturn still(g, lambda w: (named(w), w.gone), off=(1, 3, 5, 7, 9), do=do, days=11)"),
    once("chaos", "The login fails on the first evening back and works later the same evening: the missed days are named and the shares are right", "def do(w, i):\n    if i == 4: w.sync(login_fails=True)\n    if i == 2: w.trade('CCC', 'BUY', 30, False)\nreturn still(g, lambda w: [named(w)[:2] != [], w.held(), sound(w)], do=do), [True, dict(AAA=100, BBB=200, CCC=30), True]"),
    once("chaos", "The holdings do not load on the first evening back: the missed purchase is booked the evening after, once", "def do(w, i):\n    if i == 2: w.trade('CCC', 'BUY', 30, False)\n    if i == 4: w.sync(fail=('holdings',)); w.night()\nreturn still(g, lambda w: [w.held(), bought(w, 'CCC')], do=do), [dict(AAA=100, BBB=200, CCC=30), 30]"),
    once("chaos", "The write fails on the first evening back and the sync is made again: the missed trades are booked once", "def do(w, i):\n    if i == 2: w.trade('CCC', 'BUY', 30, False)\n    if i == 4:\n        st = w.env.store\n        def fail(*a, **k): raise OSError('disk full')\n        st.append = fail\n        try: w.sync()\n        except OSError: pass\n        finally: del st.append\nreturn still(g, lambda w: [w.held(), bought(w, 'CCC'), sound(w)], do=do), [dict(AAA=100, BBB=200, CCC=30), 30, True]"),
    once("support", "Three syncs on the first evening back book what one books", "def do(w, i):\n    if i == 2: w.trade('CCC', 'BUY', 30, False); w.trade('AAA', 'SELL', 20)\n    if i == 4: w.sync(); w.sync()\nreturn still(g, lambda w: [w.held(), bought(w, 'CCC'), sum(e.get('qty') for e in w.events('Sell'))], do=do), [dict(AAA=80, BBB=200, CCC=30), 30, 20]"),
    once("support", "Off for two months: the record goes on, verifies, and has a backup to go back to", "def do(w, i): light(False); os.fsync = lambda *a: None; sm.exports.refresh = lambda *a, **k: None\ntry: return still(g, lambda w: [w.held(), sound(w), len(kept(w)) > 0], off=tuple(range(1, 44)), do=do, days=46), [dict(AAA=100, BBB=200, CCC=0), True, True]\nfinally: light()"),
    once("support", "Off for two months with a purchase in it: the record comes to the broker's shares", "def do(w, i):\n    if i == 20: w.trade('CCC', 'BUY', 30, False)\nreturn still(g, lambda w: [w.held(), sound(w)], off=tuple(range(1, 44)), do=do, days=46), [dict(AAA=100, BBB=200, CCC=30), True]"),
    once("support", "The first sync back is a success, not a failure, and the evening after is plain again", "def do(w, i):\n    if i == 2: w.trade('CCC', 'BUY', 30, False)\nreturn still(g, lambda w: [sorted({r.status() for r in w.reports}), any('no sync' in x for x in w.reports[-1].lines)], do=do), [['ok'], False]"),
    once("economist", "Shares that only moved in price while the computer was off: cash and cost stay, nothing is booked", "def do(w, i):\n    if i == 1: w.n = len(w.events())\nreturn still(g, lambda w: (len(w.events()), w.n), do=do)"),
    once("architect", "The record of a computer that was off, read from its newest snapshot, is the one read from its first day", "return away(g, (2, 3, 4), act('Bonus', 3, ratio=2.0), same_again)"),
    once("architect", "Closed and opened again on every day it is on, the record after days off ends at the broker's shares", "return away(g, (2, 3, 6), reopened, level)"),
]
rows += [few("chaos", f"The store has already caught up when the first sync back runs, after {what} with {life}: the record comes to the broker's shares", f"return away(g, {o}, {code}, level, {days(o)}, ready=True)")
         for what, o in (("two days", (3, 4)), ("a whole week", (2, 3, 4, 5, 6))) for life, code in {"trades of both parts": "mixed", "a split": "act('Split', 4, ratio=two)", "a bonus": "act('Bonus', 4, ratio=up)", "a dividend": "act('Dividend', 4, perShare=2.5)"}.items()]
rows += [few("market", f"The same, after {what} without trades but with {life}: the record ends as if the computer had been on", f"return twin(g, {o}, quiet(4, {code}), {days(o)}, ready=True)")
         for what, o in (("two days", (3, 4)), ("a whole week", (2, 3, 4, 5, 6))) for life, code in {"a split": "'Split', 'AAA', ratio=2.0", "a bonus": "'Bonus', 'AAA', ratio=1.5", "a dividend": "'Dividend', 'AAA', perShare=2.5"}.items()]
table("S12-MIS", 1, "portfolio", "portfolio", AWAY, rows)
