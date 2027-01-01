"""Two of the risk manager's rules that bite at once: two limits on one buy, a limit and a ban, two buys after one limit, and weeks with two
troubles at a time. The tighter rule must win, whatever the other says, and a plain second chain must give the same shares."""
# ruff: noqa: E501 - a row is one rule

from itertools import combinations

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_009.months import LONG

BOTH = LONG + '''
N = 1e6
def cap(name, g, p, s):
    """One limit near 10 to 400 shares at price p and stop s: its account change and its change of the facts."""
    room = g.randint(10, 400) * p * g.uniform(1.0, 1.02)
    if name == "NAME_CAP": return dict(nameCapPct=dict(LargeCap=min(1.0, room / N), MidCap=1.0, SmallCap=1.0)), {}
    if name == "INVESTED_CAP": return dict(maxInvestedPct=min(1.0, room / N)), {}
    if name == "HEAT_CAP": return dict(heatCapPct=min(1.0, room / p * (p - s) / N)), {}
    if name == "CASH": return {}, dict(cash=room + 1e-4 * N)
    if name == "LIQUIDITY": return {}, dict(adv={"AAA": room / DEFAULT["liquidity"]["maxParticipationPct"]["LargeCap"]})
    if name == "MAX_ORDER": return dict(maxOrderInr=room), {}
def ask(caps_, p, s, q=5000, acc=None, **fx):
    a, f = dict(acc or {}), dict(fx)
    for x, y in caps_: a |= x; f |= y
    return one(a, facts(nav=N, closes={"AAA": p}, **f), q, s)
def price(g): p = paise(g, 20, 200); return p, round(p * g.uniform(0.7, 0.95), 2)
def tighter(g, *names):
    """All limits at once leave what the tightest alone leaves, and name that one."""
    p, s = price(g); cs = [cap(n, g, p, s) for n in names]; alone = [ask([c], p, s) for c in cs]; low = min(q for q, _ in alone); got = ask(cs, p, s)
    return got[0] == low and got[1] in [r for q, r in alone if q == low]
def small(g, name):
    """A limit and the smallest order: what the limit leaves is bought only when it is worth the minimum."""
    p, s = price(g); c = cap(name, g, p, s); left = ask([c], p, s)[0]; m = round(left * p * g.choice([0.5, 0.99, 1.01, 2]), 2)
    return ask([c], p, s, acc=dict(minOrder=dict(newInr=m, adjustInr=m, newPctOfNav=1.0, adjustPctOfNav=1.0)))[0], left if left * p >= m else 0
BANS = {"halted": (dict(tradingState="halted"), {}), "sells only": (dict(tradingState="sellsOnly"), {}), "a stale list": ({}, dict(s=surv(age=99))),
        "a listed stock": ({}, dict(s=surv(entry=["AAA"]))), "a stock on the owner's own ban": (dict(doNotTrade=["AAA"]), {})}
def chain(a, buys, f, held=None):
    """A plain second buy chain in exact fractions: name, invested, risk, cash, a day's trading and the order's rupees, one buy after the other."""
    base = X(min(f.nav, a["cap"])); px = {t: X(c) for t, c in f.closes.items()}; have = dict(held or {})
    inv = sum(q * px[t] for t, (q, _) in have.items()); heat = sum(q * (px[t] - X(s)) for t, (q, s) in have.items()); cash = X(f.cash) - X(a["buffer"]) * base; res = []
    for t, q, s in buys:
        p = px[t]; fee = X(a["fee"]); mine = have.get(t, (0, 0))[0]
        rooms = [X(a["name"]) * base / p - mine, (X(a["inv"]) * base - inv) / p, (X(a["heat"]) * base - heat) / (p - X(s)), cash / (p * (1 + fee)), X(a["part"]) * X(f.adv_value[t]) / p, X(a["order"]) / p]
        k = max(0, min([q] + [math.floor(r + Fr(1, 10**9)) for r in rooms])); res.append(k)
        inv += k * p; heat += k * (p - X(s)); cash -= k * p * (1 + fee); have[t] = (mine + k, s)
    return res
def rivals(g, held=False, cash=True, fee=0.0, capital=None, scarce=True):
    """Four buys that want the same room: ours and the plain chain give each the same shares."""
    ts = ["AAA", "BBB", "CCC", "DDD"]; px = {t: paise(g, 20, 300) for t in ts}; stop = {t: round(px[t] * g.uniform(0.7, 0.95), 2) for t in ts}
    a = dict(name=g.randint(5, 40) / 100, inv=g.randint(30, 95) / 100, heat=g.randint(2, 12) / 100, buffer=0.01, part=0.01, order=float(g.randint(50000, 400000)), fee=fee, cap=capital or 1e18)
    own = {t: (g.randint(1, 300), stop[t]) for t in ts[:2]} if held else {}
    f = facts(nav=N, cash=paise(g, 50000, 600000) if cash else N, holdings=[(t, q, px[t], s, None) for t, (q, s) in own.items()], closes=px, adv={t: paise(g, 1e6, 6e7) for t in ts}, charges=Rate(fee, fee))
    acc = account(**(OPEN | dict(nameCapPct=dict(LargeCap=a["name"], MidCap=1.0, SmallCap=1.0), maxInvestedPct=a["inv"], heatCapPct=a["heat"], cashBufferPct=0.01, maxOrderInr=a["order"], capitalCapInr=capital, **sub("liquidity", maxParticipationPct=dict(LargeCap=0.01, MidCap=0.01, SmallCap=0.01)), drawdown=dict(kind="cushion", maxDrawdownPct=0.5, multiplier=2.0, restartFrom=None))))
    buys = [(t, g.randint(50, 4000), stop[t]) for t in g.sample(ts, 4)]; r = review(acc, [B(t, q, s, i) for i, (t, q, s) in enumerate(buys)], f)
    if any(v.status == "RISK_SELL" for v in r.verdicts): return True  # the cap cut is asked elsewhere
    return [v.qty_out for v in r.verdicts], chain(a, buys, f, own)
class Troubled(Life):
    """A life with troubles that each last some days."""
    def __init__(self, g, *troubles):
        super().__init__(g, n=36, vol=0.03); self.spans = {t: (self.days[8 + 6 * i], self.days[20 + 6 * i]) for i, t in enumerate(troubles)}
    def on(self, t, d): a, b = self.spans.get(t, ("9", "0")); return a <= d <= b
    def rules(self, d): return account(**self.acc, tradingState="halted" if self.on("halt", d) else "sellsOnly" if self.on("sellsOnly", d) else "active")
    def lists(self, d): return surv({"GSM": ["AAA"]} if self.on("listed", d) else {}, ["AAA"] if self.on("listed", d) else [], age=99 if self.on("stale", d) else 0)
    def shut(self, d): return ["AAA"] if self.on("shut", d) else []
    def day(self, d):
        if self.on("fall", d): self.px = {t: max(1.0, round(p * 0.97, 2)) for t, p in self.px.items()}
        return super().day(d)
def troubled(g, *troubles):
    l = Troubled(g, *troubles)
    for x in l.run():
        on = lambda t: l.on(t, x.day); bad = []
        if on("halt") and x.r.orders: bad.append("an order while halted")
        if (on("sellsOnly") or on("stale")) and bought(x): bad.append("a buy")
        if on("listed") and "AAA" in bought(x): bad.append("a listed stock bought")
        if on("listed") and not (on("stale") or on("shut") or on("halt")) and "AAA" in x.after: bad.append("a listed stock kept")
        if on("shut") and ("AAA" in bought(x) or any(v.ticker == "AAA" for v in forced(x))): bad.append("a trade in a shut stock")
        if x.cash < -0.01: bad.append("no cash")
        if bought(x) and invested(x) > x.r.limits.invested_cap_pct * x.r.limits.base_inr + 0.01: bad.append("too much invested")
        if any(x.after[t] * worth(x, t) > 0.3 * x.r.limits.base_inr + 0.01 for t in bought(x)): bad.append("too much in one stock")
        if any(q > x.before.get(t, 0) for t, q in sold(x).items()): bad.append("sold more than held")
        if bad: return x.day, bad
    return True
LOCKED = tuple((d, v) for d, v in zip(wdays(3, "2025-12-31"), (100.0, 100.0, 60.0)))
def crash(a=None, own=(), s=None, orders=(), hs=(("AAA", 1000, 100.0, 90.0, None), ("BBB", 2000, 100.0, 90.0, None)), twr=LOCKED):
    """A review on the day the drawdown limit is reached: everything has to go."""
    return review(account(**(OPEN | dict(drawdown=dict(kind="cushion", maxDrawdownPct=0.2, multiplier=4.0, restartFrom=None)) | (a or {}))), list(orders), facts(holdings=hs, own=own, s=s, twr=twr))
def sales(r): return {o.ticker: (o.qty, o.reason) for o in r.orders if o.side == "SELL"}
'''
CAPS = {"NAME_CAP": "position size", "INVESTED_CAP": "total invested", "HEAT_CAP": "risk down to the stop", "CASH": "cash", "LIQUIDITY": "the day's trading", "MAX_ORDER": "rupees of one order"}
TROUBLES = {"halt": "a halt", "sellsOnly": "sells only", "stale": "stale lists", "listed": "a surveillance listing", "shut": "a suspended stock", "fall": "a steep fall"}
rows = [law("market", f"Limits on {CAPS[a]} and on {CAPS[b]} together leave what the tighter one leaves", f"return tighter(g, {a!r}, {b!r})", n=100) for a, b in combinations(CAPS, 2)]
rows += [law("market", f"What the limit on {what} leaves is bought only when it is worth the smallest order", f"return small(g, {c!r})", n=100) for c, what in CAPS.items()]
rows += [law("market", "All six limits at once leave what the tightest leaves", "return tighter(g, 'NAME_CAP', 'INVESTED_CAP', 'HEAT_CAP', 'CASH', 'LIQUIDITY', 'MAX_ORDER')")]
rows += [law("security", f"With {ban}, no room under the other limits lets a buy through", f"p, s = price(g); ban = BANS[{ban!r}]; c = cap(g.choice(['NAME_CAP', 'HEAT_CAP', 'MAX_ORDER']), g, p, s); return ask([c, ban], p, s)[0], 0", n=60) for ban in ("halted", "sells only", "a stale list", "a listed stock", "a stock on the owner's own ban")]
rows += [law("security", "Any two bans together still let nothing through", "p, s = price(g); a, b = g.sample(list(BANS.values()), 2)\nif 's' in a[1] and 's' in b[1]: return True\nif 'tradingState' in a[0] and 'tradingState' in b[0]: return True\nreturn ask([a, b], p, s)[0], 0", n=100)]
rows += [law("economist", f"Four buys that want the same room get what a plain second chain gives them{what}", f"return rivals(g{k})", n=150) for what, k in (
    ("", ""), (", on top of holdings", ", held=True"), (", with charges", ", fee=0.002"), (", with plenty of cash", ", cash=False"), (", under a cap on the capital", ", capital=500000.0"), (", on top of holdings and with charges", ", held=True, fee=0.002"), (", with a capital cap, holdings and charges", ", held=True, fee=0.001, capital=700000.0"))]
rows += [law("chaos", f"Weeks with {TROUBLES[a]} and {TROUBLES[b]} that overlap: every rule holds on every day", f"return troubled(g, {a!r}, {b!r})", n=15) for a, b in combinations(TROUBLES, 2)]
rows += [law("chaos", "Weeks with three troubles that overlap: every rule holds on every day", "return troubled(g, *g.sample(['halt', 'sellsOnly', 'stale', 'listed', 'shut', 'fall'], 3))", n=40)]
rows += [
    law("market", "A stock listed on the day the fall limit locks goes once, as a surveillance sale", "r = crash(s=surv({'GSM': ['AAA']}, ['AAA'])); return sales(r), {'AAA': (1000, 'RISK_SURVEILLANCE'), 'BBB': (2000, 'RISK_DRAWDOWN')}", n=1),
    law("market", "The fall limit and the strategy's own smaller sale make one sale of all", "q = g.randint(1, 999); r = crash(orders=[S('AAA', q)]); return {t: x[0] for t, x in sales(r).items()}, {'AAA': 1000, 'BBB': 2000}", n=30),
    law("market", "The fall limit and the strategy's own sale of all make one sale", "r = crash(orders=[S('AAA', 1000)]); return [(o.ticker, o.qty) for o in r.orders if o.side == 'SELL'].count(('AAA', 1000)), 1", n=1),
    law("security", "A buy of the stock the fall limit sells is refused", "r = crash(orders=[B('AAA', 10)]); return [o.side for o in r.orders], ['SELL', 'SELL']", n=1),
    law("security", "Halted on the day the fall limit locks: nothing is sold, and the verdicts show what would have been", "r = crash(dict(tradingState='halted')); return (len(r.orders), sorted(v.ticker for v in r.verdicts)), (0, ['AAA', 'BBB'])", n=1),
    law("security", "Sells only on the day the fall limit locks: everything is sold", "return {t: x[0] for t, x in sales(crash(dict(tradingState='sellsOnly'))).items()}, {'AAA': 1000, 'BBB': 2000}", n=1),
    law("support", "Stale lists on the day the fall limit locks: everything is still sold", "return {t: x[0] for t, x in sales(crash(s=surv({'GSM': ['AAA']}, ['AAA'], age=99))).items()}, {'AAA': 1000, 'BBB': 2000}", n=1),
    law("market", "A suspended stock on the day the fall limit locks: the rest is sold and the day says the cap was not reached", "r = crash(hs=(('AAA', 1000, None, 90.0, 100.0), ('BBB', 2000, 100.0, 90.0, None))); return (sorted(sales(r)), any(w.startswith('CAP_NOT_REACHED') for w in r.warnings)), (['BBB'], True)", n=1),
    law("security", "The owner's shares of the same stock stay out of a forced sale", "r = crash(own=['AAA'], s=surv({'GSM': ['AAA']}, ['AAA'])); return (sales(r)['AAA'][0], 'OWN_PART_FLAGGED:AAA' in r.warnings), (1000, True)", n=1),
    law("market", "The day's most orders never holds back a forced sale, and leaves no room for a buy", "r = crash(dict(maxOrdersPerDay=1), orders=[B('CCC', 1)]); return (sorted(sales(r)), [o.ticker for o in r.orders if o.side == 'BUY']), (['AAA', 'BBB'], [])", n=1),
    law("market", "A forced sale is never cut by the rupee limit of one order", "return {t: x[0] for t, x in sales(crash(dict(maxOrderInr=5000.0))).items()}, {'AAA': 1000, 'BBB': 2000}", n=1),
    law("market", "A stock on the owner's own ban is still sold when the fall limit locks", "return sorted(sales(crash(dict(doNotTrade=['AAA'])))), ['AAA', 'BBB']", n=1),
    law("economist", "Money freed by a listed stock's sale can buy another on the same day, within every limit", "s = surv({'GSM': ['AAA']}, ['AAA']); r = crash(s=s, twr=(), orders=[B('CCC', 99999, 90.0)], hs=(('AAA', 9000, 100.0, 90.0, None),)); q = next(o.qty for o in r.orders if o.side == 'BUY'); return sales(r)['AAA'][0] == 9000 and 1000 < q <= 10000", n=1),
    law("economist", "Two stocks listed on one day both go whole", "return {t: x[1] for t, x in sales(crash(twr=(), s=surv({'GSM': ['AAA', 'BBB']}, ['AAA', 'BBB']))).items()}, {'AAA': 'RISK_SURVEILLANCE', 'BBB': 'RISK_SURVEILLANCE'}", n=1),
    law("data", "A stock on two exit lists at once is sold once", "r = crash(twr=(), s=surv({'GSM': ['AAA'], 'ASM': ['AAA'], 'T2T': ['AAA']}, ['AAA'])); return [(o.ticker, o.qty) for o in r.orders], [('AAA', 1000)]", n=1),
    law("data", "A stock without a size group and on a list is not bought, and that is no error", "f = facts(closes={'AAA': 100.0}, bucket={}, s=surv(entry=['AAA'])); r = review(account(**OPEN), [B('AAA', 5)], f); return r.verdicts[0].qty_out, 0", n=1),
]
table("S10-RSK", 1, "risk", "risk", BOTH, rows)
