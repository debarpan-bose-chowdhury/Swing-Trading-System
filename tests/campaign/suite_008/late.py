"""The record when a fact reaches it late: every kind of corporate action learned after every kind of later event must leave the book
that was told in time."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_007.record import BOOK

LATE = BOOK + '''
def first(g, part="strategy"):
    """One or two buys before anything else; counts of 20, so no split leaves a fraction."""
    return [buy("AAA", 20 * g.randint(1, 9), price(g), D(i), part, key=f"b{i}", c=2.0) for i in range(g.randint(1, 2))]
def owned(e): return sum(x.get("qty") for x in e)
def EARLY(kind, g, day=5, key="early"):
    """What is learned late, with ex-date D(5)."""
    k = {"Dividend": dict(perShare=g.randint(1, 80) / 4), "Split": dict(ratio=g.choice([2.0, 5.0, 10.0])), "Consolidation": dict(ratio=0.1), "Bonus": dict(ratio=g.choice([2.0, 1.5, 3.0])), "Demerger": dict(ratio=g.choice([1.25, 2.0]), valuePerShare=g.randint(1, 50))}[kind]
    return act("Split" if kind == "Consolidation" else kind, D(day), key, **k)
def factor(e): return e.get("ratio") if e.kind in ("Split", "Bonus") else 1.0
def whole(b):
    """The book as it stands, whatever order it heard things in."""
    s = state(b); return [s[0], {k: [v[0], v[1], v[2], sorted(v[3], key=lambda l: (l[3], l[0], l[1]))] for k, v in s[1].items()}, sorted(s[2]), sorted(s[3]), sorted(s[4])]
def both(before, early, later): return whole(run(*before, early, *later)), whole(run(*before, *later, early))
def saved(before, early, later):
    """Told in time, against learned late by a book that was saved and read back in between."""
    b = Book.restore(json.loads(json.dumps(run(*before, *later).snapshot()))); return whole(run(*before, early, *later)), whole(fold(b, [early]))
'''
LATER = {
    "a later buy": "z = [buy('AAA', 7, price(g), D(9), key='z', c=1.0)]",
    "a later sale of some": "z = [sell('AAA', 2, price(g), D(9), key='z', c=1.0)]",
    "a later sale of all": "z = [sell('AAA', round(owned(f) * factor(e)), price(g), D(9), key='z', c=1.0)]",
    "a later split": "z = [act('Split', D(9), 'z', ratio=g.choice([2.0, 5.0]))]",
    "a later consolidation": "z = [act('Split', D(9), 'z', ratio=0.1)]",
    "a later bonus": "z = [act('Bonus', D(9), 'z', ratio=g.choice([2.0, 3.0]))]",
    "a later demerger": "z = [act('Demerger', D(9), 'z', ratio=1.25, valuePerShare=4.0)]",
    "a later dividend": "z = [act('Dividend', D(9), 'z', perShare=1.5)]",
    "a later move to the owner's part": "z = [ev('Move', D(9), 'z', ticker='AAA', qty=10, to='own', closeValue=500.0)]",
    "a later buy and a split after it": "z = [buy('AAA', 20, price(g), D(8), key='y'), act('Split', D(9), 'z', ratio=5.0)]",
}
KEY = "key='z'"
WHAT = {"Dividend": "dividend", "Split": "split", "Bonus": "bonus", "Demerger": "demerger"}
CHANGES = ("a later split", "a later consolidation", "a later bonus", "a later demerger")


def real(kind, later):
    """Whether it can happen. Two changes of the share count within the days the sync looks back: no stock in the store in 18 years. A
    sale or move in new shares before the split is known: ADR 0009 accepts it (the sale stays in the old shares' units)."""
    if kind == "Dividend":
        return True
    return later not in CHANGES and not (kind == "Split" and ("sale" in later or "move" in later))


rows = [law("data", f"A {name} learned after {later} leaves the book it would have left in time",
            f"f = first(g); e = EARLY('{kind}', g); {z}; return both(f, e, z)", "high" if kind == "Dividend" else "medium", 60)
        for kind, name in WHAT.items() for later, z in LATER.items() if real(kind, later)]
rows += [law("data", f"The same for shares in the owner's own part: a {name} after {later}",
             f"f = first(g, 'own'); e = EARLY('{kind}', g); {LATER[later].replace(KEY, "part='own', " + KEY)}; return both(f, e, z)", "medium", 60)
         for kind, name in WHAT.items() for later in LATER if real(kind, later) and "move" not in later]
rows += [law("architect", f"A book saved in between takes a late {name} as well as one that ran on: after {later}",
             f"f = first(g); e = EARLY('{kind}', g); {LATER[later]}; return saved(f, e, z)", "high", 60)
         for kind, name in WHAT.items() for later in LATER if real(kind, later) and ("buy" in later or "sale" in later)]
rows += [
    law("data", "A dividend between two splits counts the first and not the second", "n = 10 * g.randint(1, 9); d = g.randint(1, 20) / 4; b = run(buy('AAA', n, 50, D(1)), act('Split', D(3), 'a', ratio=2.0), act('Split', D(9), 'b', ratio=5.0), act('Dividend', D(6), 'd', perShare=d)); return b.income[0][3], 2 * n * d"),
    law("data", "On one ex-date the dividend is per share of before the split, whichever is heard first", "f = first(g); d = EARLY('Dividend', g, 5, 'd'); s = act('Split', D(5), 's', ratio=5.0); return whole(run(*f, d, s)), whole(run(*f, s, d))"),
    law("data", "Shares sold between the ex-date and the split, and after it, all earn the late dividend", "n = 20 * g.randint(2, 9); b = buy('AAA', n, 50, D(1)); k = g.randint(1, n - 1); d = EARLY('Dividend', g); s = act('Split', D(8), 's', ratio=2.0); z = [sell('AAA', k, 50, D(6), key='x'), s, sell('AAA', g.randint(1, 2 * (n - k)), 25, D(9), key='y')]; return both([b], d, z)"),
    law("data", "Shares bought between the ex-date and the split earn none of the late dividend", "f = first(g); d = EARLY('Dividend', g); z = [buy('AAA', 20, 50, D(6), key='x'), act('Split', D(8), 's', ratio=5.0)]; return both(f, d, z)"),
    law("data", "A split of another stock changes nothing for the late dividend", "f = first(g); d = EARLY('Dividend', g); z = [buy('BBB', 20, 50, D(1), key='x'), ev('Split', D(8), 's', source='STORE_ACTION', ticker='BBB', ratio=5.0)]; return run(*f, *z, d).income, run(*f, d).income"),
    law("architect", "A split taken back is forgotten: the late dividend pays as if it never was", "f = first(g); d = EARLY('Dividend', g); s = act('Split', D(8), 's', ratio=5.0); b = run(*f, s); b.apply(ev('Reverse', D(9), 'r', keys=['s'])); b.apply(d); return b.income, run(*f, d).income"),
    law("market", "The late dividend of shares in both parts goes to each part's own", "f = first(g) + [buy('AAA', 40, 50, D(2), 'own', key='o')]; d = EARLY('Dividend', g); s = act('Split', D(8), 's', ratio=5.0); return sorted(run(*f, s, d).income), sorted(run(*f, d, s).income)"),
    law("market", "Shares moved to the owner's part after a split keep their late dividend", "f = [buy('AAA', 40, 50, D(1))]; d = EARLY('Dividend', g); s = act('Split', D(8), 's', ratio=5.0); m = ev('Move', D(9), 'm', ticker='AAA', qty=200, to='own', closeValue=1.0); return sum(x[3] for x in run(*f, s, m, d).income), sum(x[3] for x in run(*f, d, s, m).income)"),
    law("support", "A consolidation that leaves a fraction still pays the late dividend on the shares there were", "n = g.randint(11, 99); d = act('Dividend', D(5), 'd', perShare=2.0); s = act('Split', D(8), 's', ratio=0.1); return run(buy('AAA', n, 50, D(1)), s, d).income[0][3], 2.0 * n"),
    law("chaos", "The same dividend told a hundred days late is the same dividend", "f = first(g); d = EARLY('Dividend', g); z = [act('Split', D(10 * i), f's{i}', ratio=2.0) for i in range(1, 6)]; return run(*f, *z, d).income, run(*f, d).income"),
]
table("S8-LAT", 1, "portfolio", "portfolio", LATE, rows)
