"""Suite 11's repairs, from the other side: each must do its work on days other than the one it was made for, and stay silent on every day
that needs no repair."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_011.again import EVENING, MONTH
from tests.campaign.suite_011.restore import RISKS

once = lambda *a, **k: law(*a, n=1, **k)
few = lambda *a, n=2, **k: law(*a, n=n, **k)

TWICE = EVENING + '''
def friday(what, change=None, times=1, force=False):
    """Friday's run on a day on which these things happen, something after it, and the run again: what is there after each, the last report."""
    w, held, cash, flow = day(what)
    try:
        w.strategy_home(); w.mark_nav_history(); old = w.root / "old"; old.mkdir()
        for f in record_files(w): shutil.copyfile(f, old / f.name)
        first = w.run_risk(); a = facts(w) | dict(status=first.status())
        if change: change(w, old)
        for _ in range(times): rep = w.run_risk(force=force)
        return a, facts(w) | dict(status=rep.status()), rep
    finally: w.doCleanups()
def less(f, *names): return {k: v for k, v in f.items() if k not in names}
'''
DAYS = {"split": "a split of a held share", "dividend": "a dividend", "noprice": "a held share without a price", "t2t": "a held share moved to trade-to-trade", "gsm": "a held share on the GSM list",
        "band": "a 5% price band on a wanted share", "nolists": "no surveillance lists", "halted": "a halted account", "sellsonly": "an account that may only sell", "oneorder": "one order a day at most",
        "donottrade": "a share on the do-not-trade list", "heat": "no risk budget left", "sellall": "a strategy that sells all", "withdraw": "a large withdrawal", "deposit": "a deposit",
        "own": "the owner holding a wanted share", "drawdown": "a deep drawdown"}
rows = [once("support", f"A finished Friday with {name} is done: two more tries change nothing and send no mail", f"a, b, rep = friday({(k,)!r}, times=2); return [less(b, 'status'), rep.quiet], [less(a, 'status'), True]") for k, name in DAYS.items()]
rows += [once("chaos", f"A Friday with {name}, its orders lost with the record and the run made again: the same orders, once, and one value of the day", f"a, b, rep = friday({(k,)!r}, put_back_record); return [b['intents'], b['orders'], b['navs']], [a['intents'], a['orders'], a['navs']]") for k, name in DAYS.items()]
rows += [
    once("support", "The record was put back and the day run again: the try after that is quiet", "a, b, rep = friday((), put_back_record, times=2); return rep.quiet"),
    once("support", "The record was put back before a day of a failing strategy is run again: the run says so and no order is there twice", "a, b, rep = friday(('fails',), put_back_record); return [b['intents'], b['navs']], [a['intents'], a['navs']]"),
    once("chaos", "The record put back twice, a run after each: the orders are there once", "a, b, rep = friday((), lambda w, old: (put_back_record(w, old), w.run_risk(), put_back_record(w, old))); return [b['intents'], b['navs']], [a['intents'], 1]"),
    once("support", "The record and the report page are both lost: one run brings both back", "a, b, rep = friday((), lambda w, old: (put_back_record(w, old), gone('data/risk/reports')(w, old))); return [b['page'], b['intents']], [True, a['intents']]"),
]
table("S12-REP", 1, "app", "app", TWICE, rows)
N = len(rows)

KIT = MONTH + '''
from portfolio.core.book import Book
def told_of(w, word): return [(i, x) for i, r in enumerate(w.reports) for x in r.lines if x.startswith(word)]
def evenings(g, skip=(), days=6, do=lambda w, i: None, start="2026-09-21"):
    """Days of syncs, each with the Engine's evening after it but those in skip; do(w, i) is what the owner does on day i."""
    w = World(g); w.d = date.fromisoformat(start); w.days = []
    w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200, False)
    for i in range(days):
        do(w, i); w.sync(); w.days.append(w.day)
        if i not in skip: engine(w)
        w.night()
    return w
def own_buy(*at, t="CCC"): return lambda w, i: i in at and w.trade(t, "BUY", 20, False)
def ask_(w, look):
    try: return look(w)
    finally: w.close()
def hidden(g, kind, ratio, more, grace=3, days=8, held=40, sale=None, known=1, credit=True):
    """`more` shares bought and a split's or bonus's new ones credited on one day whose trade book was empty; the store learns of it `known` days later."""
    w = World(g); w.env.cfg["actionGraceDays"] = grace; w.trade("AAA", "BUY", held); w.sync(); w.night()
    w.action(kind, "AAA", told=known, ratio=ratio)
    if more: w.trade("AAA", "BUY", more, False)
    w.book_rows = []; w.sync(); w.night()
    for i in range(days):
        if i == sale: w.trade("AAA", "SELL", 10, False)
        w.sync(); w.night()
    return w
'''
rows = [
    few("support", "The Engine ran every evening and the owner buys now and then: no evening is called missing", "return ask_(evenings(g, do=lambda w, i: g.random() < 0.6 and w.trade('CCC', 'BUY', 20, False), days=9), lambda w: told_of(w, 'NO_ENGINE_RUN')), []", n=3),
    once("support", "One evening without the Engine, and the owner buys the day after: that evening is named, once", "return ask_(evenings(g, (2,), do=own_buy(3)), lambda w: ([(i, x.split(':')[0]) for i, x in told_of(w, 'NO_ENGINE_RUN')], [(3, 'NO_ENGINE_RUN ' + w.days[2])]))"),
    once("support", "One evening without the Engine, and the owner buys two days after: nothing is said of it", "return ask_(evenings(g, (2,), do=own_buy(4)), lambda w: told_of(w, 'NO_ENGINE_RUN')), []"),
    once("support", "One evening without the Engine and no purchase the day after: nothing is said of it", "return ask_(evenings(g, (2,)), lambda w: told_of(w, 'NO_ENGINE_RUN')), []"),
    once("support", "The Engine never ran: the owner's purchases are no sign of a lost evening", "return ask_(evenings(g, range(9), do=own_buy(1, 3, 5)), lambda w: told_of(w, 'NO_ENGINE_RUN')), []"),
    once("support", "The Engine's first evening was yesterday: today's purchase names nothing", "return ask_(evenings(g, (0, 1, 2), do=own_buy(2, 3, 4)), lambda w: told_of(w, 'NO_ENGINE_RUN')), []"),
    once("market", "The strategy's order is filled the day after an evening without the Engine: it is the strategy's, and nothing is said", "return ask_(evenings(g, (2,), do=lambda w, i: i == 3 and w.trade('CCC', 'BUY', 20)), lambda w: [told_of(w, 'NO_ENGINE_RUN'), w.parts('CCC', 'strategy')]), [[], 20]"),
    once("market", "The Engine ran on Friday and the owner buys on Monday: the weekend is no lost evening", "return ask_(evenings(g, do=own_buy(5), days=7), lambda w: [told_of(w, 'NO_ENGINE_RUN'), date.fromisoformat(w.days[5]).weekday()]), [[], 0]"),
    once("market", "A holiday between the Engine's evening and the purchase is no lost evening", "def do(w, i):\n    if i == 0: w.market.holidays.add('2026-09-24')\n    if w.day == '2026-09-24': w.night()\n    own_buy(3)(w, i)\nreturn ask_(evenings(g, do=do), lambda w: [told_of(w, 'NO_ENGINE_RUN'), w.days[2:4]]), [[], ['2026-09-23', '2026-09-25']]"),
    once("market", "The evening before the holiday was lost: the purchase after the holiday names it", "def do(w, i):\n    if i == 0: w.market.holidays.add('2026-09-24')\n    if w.day == '2026-09-24': w.night()\n    own_buy(3)(w, i)\nreturn ask_(evenings(g, (2,), do=do), lambda w: [x.split(':')[0] for _, x in told_of(w, 'NO_ENGINE_RUN')]), ['NO_ENGINE_RUN 2026-09-23']"),
    once("support", "Two stocks bought after a lost evening are in one line, in order", "return ask_(evenings(g, (2,), do=lambda w, i: i == 3 and (w.trade('CCC', 'BUY', 20, False), w.trade('BBB', 'BUY', 20, False))), lambda w: ['BBB, CCC' in x for _, x in told_of(w, 'NO_ENGINE_RUN')]), [True]"),
    once("support", "Three evenings lost in a row: each day's purchase names the evening before it", "return ask_(evenings(g, (2, 3, 4), do=own_buy(3, 4, 5)), lambda w: ([x.split(':')[0].split()[1] for _, x in told_of(w, 'NO_ENGINE_RUN')], w.days[2:5]))"),
    once("support", "The move the line asks for is made: the shares are the strategy's and the next sync says nothing", "def do(w, i):\n    own_buy(3)(w, i)\n    if i == 4: own_files(w, 'moves.csv', f'{w.days[3]},CCC,20,strategy')\nreturn ask_(evenings(g, (2,), do=do), lambda w: [w.parts('CCC', 'strategy'), [i for i, _ in told_of(w, 'NO_ENGINE_RUN')]]), [20, [3]]"),
    once("support", "A second sync of the day after a lost evening does not book the purchase again", "return ask_(evenings(g, (2,), do=lambda w, i: i == 4 and w.sync() or own_buy(3)(w, i)), lambda w: w.held()), dict(AAA=100, BBB=200, CCC=20)"),
]
for kind, ratio in (("Bonus", 2.0), ("Bonus", 1.5), ("Bonus", 3.0), ("Split", 2.0), ("Split", 5.0)):
    for more in (4, 100):
        rows.append(once("market", f"{more} shares bought on the day a {kind.lower()} to {ratio:g} for one came, both unseen: the record ends at the broker's shares and verifies", f"return ask_(hidden(g, {kind!r}, {ratio}, {more}), lambda w: [w.held()['AAA'], sound(w)] + [w.reports[-1].status()]), [round(40 * {ratio}) + {more}, True, 'ok']"))
rows += [
    once("support", "New shares and a purchase booked twice are taken back in one sync and named in it alone", "return ask_(hidden(g, 'Bonus', 2.0, 4), lambda w: len(told_of(w, 'COUNTED_TWICE'))), 1"),
    once("market", "A bonus credited unseen and no purchase with it: nothing was counted twice", "return ask_(hidden(g, 'Bonus', 2.0, 0), lambda w: [told_of(w, 'COUNTED_TWICE'), w.held()['AAA'], sound(w)]), [[], 80, True]"),
    once("economist", "What was taken back and booked again costs what the purchase cost", "def look(w): p = w.book().position('AAA', 'own'); return abs(sum(l.qty for l in p.lots) - 4) == 0 and len(p.lots) >= 1 or [(l.qty, l.acquired) for l in p.lots]\nreturn ask_(hidden(g, 'Bonus', 2.0, 4), look)"),
    once("architect", "The record after new shares were taken back, read from its first day, is the same", "return ask_(hidden(g, 'Split', 2.0, 4), same_again)"),
    few("market", "Weeks of trades with a bonus the broker credits late: nothing is ever called counted twice", "w = World(g); w.env.cfg['actionGraceDays'] = 3; w.trade('AAA', 'BUY', 100); w.sync(); w.night()\nfor i in range(8):\n    if i == 2 and w.qty['AAA']: w.action('Bonus', 'AAA', credit=2, ratio=2.0)\n    w.some(mine=None); w.sync(); w.night()\nw.rest(); return ask_(w, lambda w: [told_of(w, 'COUNTED_TWICE'), w.held()]), [[], w.qty]", n=3),
    once("market", "Ten of the shares are sold the day after the unseen purchase and bonus: the record still comes to the broker's shares", "return ask_(hidden(g, 'Bonus', 2.0, 4, sale=0), lambda w: [w.held()['AAA'], sound(w)]), [74, True]"),
    once("market", "The store learns of the unseen bonus four days later: the record still comes to the broker's shares", "return ask_(hidden(g, 'Bonus', 2.0, 4, known=4), lambda w: [w.held()['AAA'], sound(w)]), [84, True]"),
]
OLDLIVES = {"plain": "buys and sells", "mixed": "trades of both parts", "one('Split', ratio=two)": "a split", "one('Bonus', ratio=up, told=lag)": "a bonus heard of late", "one('Dividend', perShare=2.5, told=lag)": "a dividend heard of late", "missed": "days without a sync"}
KIT_OLD = KIT + '''
from portfolio.core.book import SINCE_LAYOUT_2
def updated(g, story, at, look, days=8):
    """Days kept by an older version, whose snapshots lack what it did not write, until day `at`; from then on by this one."""
    real, check = Book.snapshot, replay.check_snapshot; w = World(g)
    def older(on):
        Book.snapshot = (lambda b: {k: v for k, v in real(b).items() if k not in SINCE_LAYOUT_2}) if on else real
        replay.check_snapshot = (lambda *a, **k: None) if on else check
    try:
        older(True); w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200); w.sync(); w.night()
        for i in range(days):
            if i == at: older(False); w.restart()
            story(w, i); w.night()
        older(False); w.rest(); return look(w)
    finally: older(False); w.close()
'''
table("S12-REP", N + 1, "portfolio", "portfolio", KIT, rows)
N += len(rows)
rows = [r for code, name in OLDLIVES.items() for r in (
    few("support", f"The program is updated in weeks of {name}: the older record goes on to the broker's shares and verifies", f"return updated(g, {code}, 4, lambda w: ([w.held(), sound(w)], [w.qty, True]))"),)]
rows += [
    few("architect", "The program is updated right after a split: a late dividend from before it is paid on the old count", "def story(w, i):\n    if i == 2: w.action('Dividend', 'AAA', told=3, perShare=2.0)\n    if i == 3: w.action('Split', 'AAA', told=0, ratio=2.0)\n    w.sync()\nreturn updated(g, story, 4, paid)"),
    few("architect", "The record of an updated program, read from its newest snapshot, is the one read from its first day", "return updated(g, mixed, 4, same_again)"),
]
table("S12-REP", N + 1, "portfolio", "portfolio", KIT_OLD, rows)
N += len(rows)

rows = [
    once("support", "A risk record is gone: every command that reads it names the newest backup, without a traceback", "h, s = kept(); spoil(h, 'gone'); out = [told(h, c) for c in ('status', 'verify', 'show-limits')]; return [[c == 0 or 'risk_' + day(3) in t, 'Traceback' in t] for c, t in out], [[True, False]] * 3"),
    once("support", "A new risk home without a record or backups still says to accept, and speaks of no backup", "h, s = kept(); spoil(h, 'gone'); shutil.rmtree(h / 'backups'); c, t = told(h, 'verify'); return [c != 0, 'accept' in t, 'newest backup' in t], [True, True, False]"),
    once("chaos", "An empty file is the newest in the folder of backups: the hint names the last good one", "h, s = kept(); (h / 'backups' / f'risk_{day(9)}.sqlite').write_bytes(b''); spoil(h, 'noise'); c, t = told(h, 'verify'); return ['risk_' + day(3) in t, 'risk_' + day(9) in t], [True, False]"),
    once("support", "A sound risk record is never called damaged, however many evenings it holds", "h, s = kept(8, pad=3000); c, t = told(h, 'verify'); return ['damaged' in t, whole(h)], [False, True]"),
    once("chaos", "Evening after evening one backup each, and no half-written file stays beside them", "h, s = kept(5); return sorted(p.name for p in (h / 'backups').iterdir()), [f'risk_{day(i)}.sqlite' for i in range(5)]"),
]
table("S12-REP", N + 1, "risk", "risk", RISKS, rows)
N += len(rows)
