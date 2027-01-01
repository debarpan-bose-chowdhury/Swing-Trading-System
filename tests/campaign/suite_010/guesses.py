"""What the sync had to guess (a sale or a buy it never saw, a split or bonus the store had not heard of), something else in the same stock,
and then the truth: the record must end as if it had been told in time, and no sync may fail on the way."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_010.pairs import DAYS, PAIRS

GUESSES = PAIRS + '''
def unseen(side, whose="strategy"):
    """A trade whose fills the broker no longer shows at the sync: only the holdings tell of it."""
    def act(w):
        k = 20 * w.g.randint(1, 3) if side == "BUY" else w.parts(T, whose) // 2
        w.trade(T, side, k, whose == "strategy"); w.book_rows = []; w.sold_at = w.px[T]
    return act
def unheard(kind, sold=False):
    """A split or bonus the broker shows at once and the store hears of only when w.hear() is called."""
    def act(w):
        if sold: k = w.qty[T] // 2
        w.action(kind, T, told=99, credit=1 if sold else 0, ratio=2.0)
        if sold: w.trade(T, "SELL", k)
    return act
def hear(w):
    for row in w.news: row[0] = min(row[0], 0) if row[0] > 50 else row[0]
def note(w):
    """The contract notes of every guessed sale, at the price it was really made."""
    done = [e for e in w.events("Sell") if e.source == "ESTIMATED"]
    if done: p = w.env.home / "inputs" / "corrections.csv"; p.parent.mkdir(exist_ok=True); p.write_text("trade_id,exit_price,exit_date\\n" + "".join(f"{e.key},{w.sold_at},{e.day}\\n" for e in done), encoding="utf-8")
def learn(g, guess, between, truth, wait=2, together=False, own=False, cash=True):
    w = World(g); w.how, w.moved = {}, False; w.env.cfg["actionGraceDays"] = 1
    try:
        w.trade(T, "BUY", 40 * g.randint(2, 6)); w.trade("BBB", "BUY", 200); own and w.trade(T, "BUY", 40 * g.randint(1, 4), False); evening(w); w.night(); evening(w); w.night()
        guess(w); evening(w); w.night()
        for _ in range(wait): evening(w); w.night()
        between(w); together and truth(w); evening(w); w.night(); together or truth(w); w.rest(5); book = w.book()
        bad = [r.status() for r in w.reports[-3:] if r.status() != "ok"]
        mine, true = [w.held(), sound(w), paid(w)[0], bad], [w.qty, True, paid(w)[1], []]
        if cash and not w.moved: got, want = money(w); mine.append(got); true.append(want)
        return mine, true
    finally: w.close()
nothing = lambda w: None
def dividend(w): w.action("Dividend", T, told=0, perShare=2.0)  # the grace is one day here: nothing later is asked for
'''
KINDS = {  # the guess -> its name in the story, and what brings the truth
    "a sale the sync never saw": ("unseen('SELL')", "note"), "a buy the sync never saw": ("unseen('BUY')", "nothing"),
    "a split the store had not heard of": ("unheard('Split')", "hear"), "a bonus the store had not heard of": ("unheard('Bonus')", "hear"),
    "a bonus unheard of on a day of a sale": ("unheard('Bonus', True)", "hear"),
}
BETWEEN = {"nothing else": "nothing"} | {k: v for k, v in DAYS.items() if k not in ("a split", "a bonus issue", "a day the holdings would not load", "a write that failed once")}
rows = [law("data" if "sync" in kind else "market", f"{kind[0].upper()}{kind[1:]}, then {what}, then the truth", f"return learn(g, {guess}, {between}, {truth})", "high", 4)
        for kind, (guess, truth) in KINDS.items() for what, between in BETWEEN.items()]
rows += [law("market", f"{kind[0].upper()}{kind[1:]}, and the truth on the day of {what}", f"return learn(g, {KINDS[kind][0]}, {BETWEEN[what]}, {KINDS[kind][1]}, together=True)", "high", 4)
         for kind in list(KINDS)[2:] for what in ("a buy by the strategy", "a sale of half", "a sale of all", "a dividend")]
rows += [law("market", f"{kind[0].upper()}{kind[1:]}, then a sale of three quarters, then the truth", f"return learn(g, {KINDS[kind][0]}, sell(0.75), {KINDS[kind][1]})", "high", 4) for kind in list(KINDS)[2:4]]
rows += [law("economist", f"A sale the sync never saw, then {a}, then its contract note", f"return learn(g, unseen('SELL'), {DAYS[a]}, note)", "high", 4) for a in ("a split", "a bonus issue")]
rows += [
    law("architect", "A sale of the owner's shares the sync never saw, then its contract note", "return learn(g, unseen('SELL', 'own'), nothing, note, own=True)", "high", 4),
    law("architect", "A sale of the owner's shares the sync never saw, then a sale of half, then its contract note", "return learn(g, unseen('SELL', 'own'), sell(0.5), note, own=True)", "high", 4),
    law("support", "A bonus the store never hears of stays as the broker shows it", "return learn(g, unheard('Bonus'), nothing, nothing)", "high", 4),
    law("support", "A split the store never hears of stays as the broker shows it", "return learn(g, unheard('Split'), nothing, nothing)", "high", 4),
    law("market", "A split the store hears of within the grace needs no guess, whatever was sold since", "return learn(g, unheard('Split'), sell(0.5), hear, wait=0)", "high", 4),
    law("market", "A bonus the store hears of within the grace needs no guess, whatever was sold since", "return learn(g, unheard('Bonus'), sell(0.5), hear, wait=0)", "high", 4),
]
table("S10-GUE", 1, "portfolio", "portfolio", GUESSES, rows)
