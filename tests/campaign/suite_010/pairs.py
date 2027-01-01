"""Any two happenings in one stock, on one day or one after the other, through the real daily sync: the record must end at the broker's
shares, the cash that really moved and the dividends really earned, with no guess left, and verify."""
# ruff: noqa: E501 - a row is one rule

from itertools import combinations

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_009.days import WORLD

PAIRS = WORLD + '''
T = "AAA"
def free(w): return w.qty[T] - w.owed.get(T, [0])[0]  # the broker sells only shares it has credited
def part(w): return "strategy" if w.parts(T, "strategy") else "own"
def change(kind):
    def act(w):
        new = w.owed.get(T, [0])[0]
        w.action(kind, T, told=w.g.randint(0, 3) if kind == "Bonus" else 0, credit=w.g.randint(0, 3), ratio=2.0)
        if new and T in w.owed: w.owed[T][0] += new  # the first one's shares are still on their way
    return act
def dividend(w): w.action("Dividend", T, told=w.g.randint(0, 3), perShare=2.0)
def buy(w): w.trade(T, "BUY", 20 * w.g.randint(1, 5))
def own_buy(w): w.trade(T, "BUY", 20 * w.g.randint(1, 5), False)
def sell(share):
    def act(w):
        who = part(w); k = min(free(w), w.parts(T, who)); k = k if share == 1 else k // 2
        if k: w.trade(T, "SELL", k, who == "strategy")
    return act
def move(w):
    k = min(free(w), w.parts(T, "strategy")) // 2
    if k: p = w.env.home / "inputs" / "moves.csv"; p.parent.mkdir(exist_ok=True); p.write_text(f"date,ticker,qty,to\\n{w.day},{T},{k},own\\n", encoding="utf-8"); w.moved = True
def blind(w): w.how = {"fail": ("holdings",)}
def unplugged(w): w.how = None
def torn_write(w): w.how = "torn"
def evening(w):
    how, w.how = w.how, {}
    if how is None: return
    if how == "torn":
        st = w.env.store
        def fail(*a, **k): raise OSError("disk full")
        st.append = fail
        try: w.sync()
        except OSError: pass
        finally: del st.append
        how = {}
    w.sync(**how)
def meet(g, a, b, apart):
    """a on the third day, b the same day or `apart` days later; then quiet days until all that was late has arrived."""
    w = World(g); w.how, w.moved = {}, False
    try:
        w.trade(T, "BUY", 20 * g.randint(3, 9)); w.trade("BBB", "BUY", 200); evening(w); w.night(); evening(w); w.night()
        for i in range(apart + 1):
            if i == 0: a(w)
            if i == apart: b(w)
            evening(w); w.night()
        w.rest(5); book = w.book()
        mine, true = [w.held(), sound(w), no_guess(w)[0], paid(w)[0]], [w.qty, True, [], paid(w)[1]]
        if not w.moved: got, want = money(w); mine.append(got); true.append(want)
        return mine, true
    finally: w.close()
'''
DAYS = {  # what happens -> its name in the story; those that come with the morning first, and a dividend before a split: it is earned on the old shares
    "a dividend": "dividend", "a split": "change('Split')", "a bonus issue": "change('Bonus')", "a buy by the strategy": "buy",
    "a buy of the owner's": "own_buy", "a sale of half": "sell(0.5)", "a sale of all": "sell(1)", "a move to the own part": "move",
    "a day the holdings would not load": "blind", "a write that failed once": "torn_write",
}
rows = [law("market" if "split" in a or "bonus" in a or "dividend" in a else "architect", f"{a[0].upper()}{a[1:]} and {b}, {when}",
            f"return meet(g, {DAYS[a]}, {DAYS[b]}, {apart})", "high", 4)
        for a, b in combinations(DAYS, 2) for when, apart in (("on one day", 0), ("the day after", 1))]
rows += [law("market", f"{b[0].upper()}{b[1:]} first and {a} the day after", f"return meet(g, {DAYS[b]}, {DAYS[a]}, 1)", "high", 4)
         for a in ("a split", "a bonus issue", "a dividend") for b in ("a buy by the strategy", "a buy of the owner's", "a sale of half", "a sale of all", "a move to the own part")]
rows += [law("market", f"{a[0].upper()}{a[1:]} first and a dividend the day after", f"return meet(g, {DAYS[a]}, dividend, 1)", "high", 4) for a in ("a split", "a bonus issue")]
rows += [law("support", f"{a[0].upper()}{a[1:]} on a day with no sync at all", f"def both(w): {DAYS[a]}(w); unplugged(w)\nreturn meet(g, both, lambda w: None, 1)", "high", 4)
         for a in ("a split", "a bonus issue", "a dividend")]
rows += [law("market", f"{a[0].upper()}{a[1:]} and a second one two days later", f"return meet(g, {DAYS[a]}, {DAYS[a]}, 2)", "high", 4)
         for a in ("a split", "a bonus issue")]
table("S10-PAR", 1, "portfolio", "portfolio", PAIRS, rows)
