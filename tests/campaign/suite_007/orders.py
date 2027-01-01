"""The risk manager as rules: whatever is held, proposed and allowed, the review keeps within every limit and treats like alike."""
# ruff: noqa: E501 - a row is one rule and its example

from tests.campaign.suite_001.risk import PRELUDE
from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

WORLD = PRELUDE + HOLD + '''
from dataclasses import replace
NAMES = [f"S{i:02d}" for i in range(12)]
LISTS = ("GSM", "T2T")
def book(g, **more):
    """A random account: its limits, tighter and looser than the sample's."""
    name = {b: round(g.uniform(0.03, 0.3), 3) for b in ("LargeCap", "MidCap", "SmallCap")}
    a = dict(maxInvestedPct=round(g.uniform(0.3, 1.0), 3), heatCapPct=round(g.uniform(0.02, 0.3), 3), cashBufferPct=g.choice([0.005, 0.02, 0.1]), nameCapPct=name,
             maxOrderInr=g.choice([None, 40000, 90000]), maxOrdersPerDay=g.choice([None, 2, 5]), capitalCapInr=g.choice([None, None, 700000]),
             minOrder=dict(newInr=g.choice([5000, 25000]), adjustInr=g.choice([2000, 10000]), newPctOfNav=0.03, adjustPctOfNav=0.015),
             doNotTrade=g.sample(NAMES, g.choice([0, 0, 2])))
    return account(**(a | more))
def day(g, **more):
    """A random day: holdings with and without a stop or a price, cash, prices, turnover, size groups, lists, charges."""
    px = {t: round(g.uniform(20, 900), 2) for t in NAMES}
    held = []
    for t in g.sample(NAMES, g.randint(0, 6)):
        c = None if g.random() < 0.08 else px[t]
        held.append(Holding(t, max(1, int(g.uniform(10000, 200000) / px[t])), c, None if g.random() < 0.15 else round(px[t] * g.uniform(0.7, 1.02), 2), px[t] if c is None else None))
        if c is None: del px[t]
    worth, cash = sum(h.qty * (h.close or h.mark) for h in held), g.uniform(0, 400000)
    s = surv({k: g.sample(NAMES, g.choice([0, 1])) for k in LISTS}, g.sample(NAMES, g.choice([0, 2])), {t: g.choice([2, 5, 10, 20]) for t in g.sample(NAMES, 3)}, g.choice([0, 0, 1, 3, 4, None]) if more.pop("stale", False) else 0)
    v, twr = 100.0, []
    for i in range(g.choice([0, 30])): v *= 1 + g.uniform(-0.02, 0.015); twr.append((f"2025-11-{i + 1:02d}", v))
    f = Facts(DAY, worth + cash, cash, tuple(held), frozenset(), tuple(twr), frozenset(), px, {t: g.choice([1e6, 1e8, 1e10]) for t in NAMES if g.random() > 0.05},
              {t: g.choice(["LargeCap", "MidCap", "SmallCap"]) for t in NAMES if g.random() > 0.05}, s, Rate(g.choice([0, 0.002]), g.choice([0, 0.002])))
    return replace(f, **more)
def asked(g, f, buys=True, sells=True):
    """A proposal on different stocks, each with its own place in the queue."""
    out, held, place = [], {h.ticker: h for h in f.holdings}, g.sample(range(100), 12)
    for t, p in zip(g.sample(NAMES, g.randint(1, 12)), place):
        if sells and t in held and g.random() < 0.5: out.append(S(t, max(1, int(held[t].qty * g.choice([0.3, 1.0, 1.5]))), p))
        elif buys: out.append(B(t, max(1, int(g.uniform(3000, 300000) / f.closes.get(t, 100.0))), round(f.closes.get(t, 100.0) * g.uniform(0.7, 0.99), 2), p))
    return out
def after(a, f, r):
    """What is held, worth, at risk and in cash once the review's orders are made at today's prices."""
    q = {h.ticker: h.qty for h in f.holdings}; at = {h.ticker: h for h in f.holdings}
    px = {t: (at[t].close or at[t].mark) if t in at else f.closes.get(t) for t in set(at) | set(f.closes)}
    heat = sum(h.qty * (px[h.ticker] if h.stop is None else max(px[h.ticker] - h.stop, 0)) for h in f.holdings); cash = f.cash
    for o in r.orders:
        x = o.qty * px[o.ticker]
        if o.side == "SELL":
            q[o.ticker] -= o.qty; h = at[o.ticker]
            if h.close is not None: heat -= o.qty * (h.close if h.stop is None else max(h.close - h.stop, 0)); cash += x - f.charges.sell(x)
        else: q[o.ticker] = q.get(o.ticker, 0) + o.qty; heat += o.qty * (px[o.ticker] - o.stop); cash -= x + f.charges.buy(x)
    return NS(q=q, px=px, worth=sum(n * px[t] for t, n in q.items()), heat=heat, cash=cash, base=min(f.nav, a.capital_cap_inr or f.nav))
from types import SimpleNamespace as NS
def buys(r): return [o for o in r.orders if o.side == "BUY"]
def deal(r): return [(o.ticker, o.side, o.qty, o.reason) for o in r.orders]
def one(g, **more):
    """One buy of a stock not held, on a day with holdings."""
    f = day(g, **more); t = g.choice([x for x in NAMES if x in f.closes and x not in {h.ticker for h in f.holdings}]); p = f.closes[t]
    return f, B(t, max(1, int(g.uniform(3000, 300000) / p)), round(p * g.uniform(0.7, 0.99), 2))
def got(a, f, *o): return sum(x.qty for x in buys(review(a, o, f)))
def big(nav): return dict(capitalCapInr=None, minOrder=dict(newInr=nav, adjustInr=nav, newPctOfNav=0.03, adjustPctOfNav=0.015), maxOrderInr=None)
'''
go = "a, f = book(g), day(g); p = asked(g, f); r = review(a, p, f); "
table("S7-ORD", 1, "risk", "risk", WORLD, [
    law("architect", "Every order proposed gets one verdict, and every risk sell one more", go + "own = [v for v in r.verdicts if v.status == 'RISK_SELL']; return sorted(v.ticker for v in r.verdicts if v not in own), sorted(o.ticker for o in p)"),
    law("security", "No order leaves larger than it came", go + "return all(0 <= v.qty_out <= v.qty_in for v in r.verdicts)"),
    law("architect", "The orders are the verdicts with a quantity, in the same order", go + "return [(o.ticker, o.side, o.qty) for o in r.orders], [(v.ticker, v.side, v.qty_out) for v in r.verdicts if v.qty_out]"),
    law("security", "Nothing is sold that is not held, and never more than is held", go + "q = {h.ticker: h.qty for h in f.holdings}; return all(o.qty <= q.get(o.ticker, 0) for o in r.orders if o.side == 'SELL')"),
    law("market", "No stock is both bought and sold, or traded twice", go + "t = [o.ticker for o in r.orders]; return len(t) == len(set(t))"),
    law("security", "After a buy the stock is within its size group's share", go + "x = after(a, f, r); return all(x.q[o.ticker] * x.px[o.ticker] <= a.name_cap_pct[f.bucket.get(o.ticker, 'SmallCap')] * x.base + 0.01 for o in buys(r))"),
    law("security", "When anything was bought, no more is invested than the cap allows", go + "x = after(a, f, r); return not buys(r) or x.worth <= r.limits.invested_cap_pct * x.base + 0.01"),
    law("security", "When anything was bought, no more is at risk than the heat cap allows", go + "x = after(a, f, r); return not buys(r) or x.heat <= a.heat_cap_pct * x.base + 0.01"),
    law("security", "When anything was bought, the cash buffer is still there, charges paid", go + "x = after(a, f, r); return not buys(r) or x.cash >= a.cash_buffer_pct * x.base - 0.01"),
    law("market", "No buy is more than its share of the stock's daily turnover", go + "return all(o.qty * f.closes[o.ticker] <= a.liquidity_max_participation_pct[f.bucket.get(o.ticker, 'SmallCap')] * f.adv_value[o.ticker] + 0.01 for o in buys(r))"),
    law("security", "No buy is above the largest order or below the smallest", go + "q = {h.ticker for h in f.holdings}; L = r.limits; return all((a.max_order_inr is None or o.qty * f.closes[o.ticker] <= a.max_order_inr + 0.01) and o.qty * f.closes[o.ticker] >= (L.min_adjust_inr if o.ticker in q else L.min_new_inr) - 0.01 for o in buys(r))"),
    law("security", "Buys and strategy sells stay within the day's number of orders, unless the sells alone pass it", go + "n = len([v for v in r.verdicts if v.qty_out and v.status != 'RISK_SELL']); s = n - len(buys(r)); return a.max_orders_per_day is None or n <= max(a.max_orders_per_day, s)"),
    law("security", "Nothing on a list, in a narrow band or on the owner's own list is bought", go + "bad = set(a.do_not_trade) | f.surveillance.entry_blocked | {t for t, b in f.surveillance.band_pct.items() if b <= 5}; return not bad & {o.ticker for o in buys(r)} and bad == r.limits.blocked"),
    law("security", "Every held stock on an exit list is sold whole, and it can be priced", go + "on = {t for k in LISTS for t in f.surveillance.exit_lists[k]}; left = after(a, f, r).q; return all(left[h.ticker] == 0 for h in f.holdings if h.ticker in on and h.close is not None)"),
    law("security", "After the sells no more is invested than the cap on NAV, or the review says it was not reached", "a, f = book(g), day(g); p = asked(g, f, buys=False); r = review(a, p, f); return after(a, f, r).worth <= r.limits.invested_cap_pct * f.nav + 0.02 or any(w.startswith('CAP_NOT_REACHED') for w in r.warnings)"),
    law("market", "While less is invested than the cap nothing is cut", "a, f = book(g, maxInvestedPct=1.0), replace(day(g), twr=()); r = review(a, asked(g, f), f); return not [o for o in r.orders if o.reason == 'RISK_INVESTED_CAP']"),
    law("market", "A smaller capital for the strategy never forces a sale", "f = replace(day(g), twr=()); a = book(g, maxInvestedPct=1.0, capitalCapInr=g.randint(50000, 500000)); r = review(a, [], f); return {o.reason for o in r.orders} <= {'RISK_SURVEILLANCE'}"),
    law("market", "The cut never sells more than one stock in part", "a, f = book(g), day(g); r = review(a, [], f); q = {h.ticker: h.qty for h in f.holdings}; return len([o for o in r.orders if o.qty < q[o.ticker]]) <= 1"),
    law("market", "The cut takes no more than it needs, but for one share", "a, f = book(g, maxInvestedPct=round(g.uniform(0.1, 0.6), 2)), day(g); r = review(a, [], f); c = [o for o in r.orders if o.reason in ('RISK_INVESTED_CAP', 'RISK_DRAWDOWN')]; return not c or after(a, f, r).worth >= r.limits.invested_cap_pct * f.nav - 900"),
    law("architect", "The place in the proposal does not matter when each order has its own priority", "a, f = book(g), day(g); p = asked(g, f); w = p[:]; g.shuffle(w); x, y = review(a, p, f), review(a, w, f); return deal(x) == deal(y) and V(x) == V(y) and sorted(x.warnings) == sorted(y.warnings)"),
    law("architect", "The order the holdings are listed in does not matter", "a, f = book(g), day(g); p = asked(g, f); h = list(f.holdings); g.shuffle(h); x, y = review(a, p, f), review(a, p, replace(f, holdings=tuple(h))); return deal(x) == deal(y) and V(x) == V(y)"),
    law("architect", "Buys already approved are all approved when asked again", "a, f = book(g), day(g); r = review(a, asked(g, f, sells=False), f); s = review(a, buys(r), f); return deal(s), deal(r)"),
    law("architect", "A malformed order changes nothing for the others", "a, f = book(g), day(g); p = asked(g, f); bad = [B('ZZZ', g.choice([0, -5, 1.5, None, True])), ProposedOrder('YYY', 'HOLD', 5, 'x', 1, 1.0), B('', 5)]; i = g.randint(0, len(p)); return deal(review(a, p[:i] + bad + p[i:], f)), deal(review(a, p, f))"),
    law("security", "A second order on a stock is refused, whatever it asks, and the first stands", "a, f = book(g), day(g); p = asked(g, f); t = g.choice(p).ticker; r = review(a, p + [g.choice([S, B])(t, g.randint(1, 500), p=0)], f); return deal(r) == deal(review(a, p, f)) and len([v for v in r.verdicts if v.rule == 'BAD_ORDER']) == 1"),
    law("economist", "Every rupee figure times four gives the same quantities", "f = day(g); a = book(g, **big(1e9)); k = 4; p = asked(g, f); z = replace(f, nav=f.nav * k, cash=f.cash * k, closes={t: c * k for t, c in f.closes.items()}, adv_value={t: v * k for t, v in f.adv_value.items()}, holdings=tuple(replace(h, close=h.close and h.close * k, stop=h.stop and h.stop * k, mark=h.mark and h.mark * k) for h in f.holdings)); return deal(review(a, p, f)), deal(review(a, [replace(o, stop=o.stop and o.stop * k) for o in p], z))"),
    law("architect", "The room shown before is the room of an empty proposal", "a, f = book(g), day(g); return limits(a, f) == review(a, [], f).limits"),
    law("architect", "Caps worked out before give the same review", "a, f = book(g), day(g); p = asked(g, f); return V(review(a, p, f, caps(a, f))) == V(review(a, p, f))"),
    law("security", "Caps of another day are refused", "a, f = book(g), day(g); c = caps(a, f); return refused(review, a, [], replace(f, twr=f.twr + (('2026-01-02', 100.0),)), c)"),
    law("architect", "The same review twice is the same answer: nothing is kept between", "a, f = book(g), day(g); p = asked(g, f); return V(review(a, p, f)) == V(review(a, p, f))"),
    law("security", "Halted, nothing is traded and every order is still answered", "a, f = book(g, tradingState='halted'), day(g); p = asked(g, f); r = review(a, p, f); return not r.orders and len(r.verdicts) >= len(p) and all(v.status == 'REFUSED' for v in r.verdicts)"),
    law("security", "With sells only, the sells are those of an active account and nothing is bought", "k = g.randint(0, 10**9); import random\na, b = book(random.Random(k)), book(random.Random(k), tradingState='sellsOnly'); f = day(g); p = asked(g, f); x, y = review(a, p, f), review(b, p, f); return not buys(y) and [o for o in deal(x) if o[1] == 'SELL'] == deal(y)"),
    law("security", "With old or no lists nothing is bought and nothing is sold for a list", "a = book(g); f = day(g); f = replace(f, surveillance=replace(f.surveillance, age_days=g.choice([None, 4, 30]))); r = review(a, asked(g, f), f); return not buys(r) and not [o for o in r.orders if o.reason == 'RISK_SURVEILLANCE'] and 'SURVEILLANCE_STALE' in r.warnings"),
    law("market", "Shares of the owner's own are never sold", "f = day(g); own = frozenset(t for t in NAMES if t not in {h.ticker for h in f.holdings}); f = replace(f, own=own); r = review(book(g), asked(g, f) + [S('S99', 5)], f); return not [o for o in r.orders if o.side == 'SELL' and o.ticker in own]"),
    law("security", "A stop that is not below the price, or is no price, buys nothing", "a = book(g); f, o = one(g); return [got(a, f, replace(o, stop=x)) for x in (None, f.closes[o.ticker], f.closes[o.ticker] * 1.1, float('nan'), float('inf'), -1.0)], [0] * 6"),
    law("market", "A held stock without a price today is neither sold for the cap nor bought", go + "no = {h.ticker for h in f.holdings if h.close is None}; return not [o for o in r.orders if o.ticker in no and (o.side == 'BUY' or o.reason.startswith('RISK'))] and all(f'NO_ROW:{t}' in r.warnings for t in no)"),
    law("market", "A stock of unknown size is treated as a small one", "a = book(g); f, o = one(g); b = {t: v for t, v in f.bucket.items() if t != o.ticker}; return got(a, replace(f, bucket=b), o), got(a, replace(f, bucket=b | {o.ticker: 'SmallCap'}), o)"),
    law("market", "Asking for more never gets less", "a = book(g); f, o = one(g); return got(a, f, replace(o, qty=o.qty + g.randint(1, 500))) >= got(a, f, o)"),
    law("market", "More cash never buys less", "a = book(g, capitalCapInr=500000, maxInvestedPct=1.0); f, o = one(g, twr=()); f = replace(f, nav=f.nav + 500000, cash=f.cash + 500000); m = g.uniform(1, 200000); return got(a, replace(f, nav=f.nav + m, cash=f.cash + m), o) >= got(a, f, o)"),
    law("market", "Dearer charges never buy more", "a = book(g); f, o = one(g); return got(a, replace(f, charges=Rate(0.01, 0.01)), o) <= got(a, replace(f, charges=Rate(0, 0)), o)"),
    law("security", "A tighter limit of any kind never buys more", "import random\nk = g.randint(0, 10**9); f, o = one(g); t = g.choice([dict(heatCapPct=0.01), dict(cashBufferPct=0.2), dict(nameCapPct=dict.fromkeys(('LargeCap', 'MidCap', 'SmallCap'), 0.02)), dict(maxOrderInr=20000), dict(doNotTrade=[o.ticker])]); return got(book(random.Random(k), **t), f, o) <= got(book(random.Random(k)), f, o)"),
    law("market", "The stock first in the queue gets what it would get alone", "a = book(g, maxOrdersPerDay=None); f = day(g, twr=()); p = asked(g, f, sells=False); o = min(p, key=lambda x: x.priority); return {v.ticker: v.qty_out for v in review(a, p, f).verdicts}[o.ticker], {v.ticker: v.qty_out for v in review(a, [o], f).verdicts}[o.ticker]"),
    law("chaos", "A NAV or cash that is not a number is refused, never read as nought", "a, f = book(g), day(g); return refused(review, a, [], replace(f, **{g.choice(['nav', 'cash']): g.choice([float('nan'), float('inf'), None, True])}))"),
    law("chaos", "With no capital nothing is bought and nothing is cut", "a, f = book(g), day(g); f = replace(f, nav=-g.uniform(0, 1e6), cash=-1e6, surveillance=surv()); r = review(a, asked(g, f, sells=False), f); return not r.orders and (not f.holdings or 'NO_CAPITAL' in r.warnings)"),
    law("support", "Each warning is told once", go + "return len(r.warnings) == len(set(r.warnings))"),
])

FALL = PRELUDE + HOLD + '''
from datetime import date, timedelta
from risk.core.drawdown import Stepper, replay_drawdown, volatility_cap
def series(g, n=None, step=0.04, drift=-0.002):
    v, d, out = 100.0, date(2025, 1, 1), []
    for _ in range(n or g.randint(2, 120)):
        d += timedelta(days=g.choice([1, 1, 1, 3])); v *= 1 + g.uniform(-step, step) + drift; out.append((d.isoformat(), v))
    return out
def cushion(g, restart=None): return account(drawdown=dict(kind="cushion", maxDrawdownPct=round(g.uniform(0.05, 0.4), 2), multiplier=round(g.uniform(1, 6), 2), restartFrom=restart)).drawdown
def steps(g, restart=None):
    n = g.randint(2, 5); dd = sorted(g.sample(range(3, 40), n)); inv = sorted(g.sample(range(1, 19), n - 1), reverse=True) + [0]
    return account(drawdown=dict(kind="steps", levels=[dict(drawdownPct=a / 100, maxInvestedPct=b / 20) for a, b in zip(dd, inv)], reRiskAfterWeeks=g.randint(1, 4), rungsPerWeek=g.randint(1, 2), restartFrom=restart)).drawdown
def rule(g, **k): return g.choice([cushion, steps])(g, **k)
def week_ends(s): return {d for d, _ in s if date.fromisoformat(d).weekday() == 4}
def walk(r, s):
    x, out, w = Stepper(r), [], week_ends(s)
    for d, v in s: x.step(d, v, d in w); out.append(x.state())
    return out
'''
table("S7-FAL", 1, "risk", "risk", FALL, [
    law("architect", "Kept from day to day or worked out anew from the start, the cap is the same", "r, s = rule(g), series(g); k = g.randint(1, len(s)); return walk(r, s)[k - 1] == replay_drawdown(r, s[:k], week_ends(s))", n=100),
    law("economist", "The cap does not depend on what the index started from", "r, s = rule(g), series(g); a, b = walk(r, s), walk(r, [(d, v * 4) for d, v in s]); return [(x.cap, x.drawdown_pct, x.locked, x.rung) for x in a] == [(x.cap, x.drawdown_pct, x.locked, x.rung) for x in b]", n=100),
    law("security", "The cap is always from nothing to everything", "return all(0 <= x.cap <= 1 for x in walk(rule(g), series(g)))", n=100),
    law("market", "The peak is the highest value so far", "s = series(g); m, top = 0, []\nfor _, v in s: m = max(m, v); top.append(m)\nreturn [x.peak for x in walk(rule(g), s)] == top", n=100),
    law("market", "At a new high a cushion leaves everything invested, unless it is locked", "s = series(g, drift=0.003); return all(x.cap == 1.0 for x, (_, v) in zip(walk(cushion(g), s), s) if v == x.peak and not x.locked)", n=100),
    law("market", "A deeper fall never leaves more invested", "r = cushion(g); a, b = sorted(g.uniform(0, 0.5) for _ in range(2)); f = lambda x: replay_drawdown(r, [('2026-01-01', 100.0), ('2026-01-02', 100.0 * (1 - x))], set()).cap; return f(b) <= f(a)"),
    law("security", "Once locked it stays locked whatever the market does, until a restart", "x = [y.locked for y in walk(rule(g), series(g, 120, 0.08))]; return x == sorted(x)", n=100),
    law("security", "Locked is nothing invested, and nothing invested is locked", "return all(x.locked == (x.cap == 0) for x in walk(rule(g), series(g, step=0.08)))", n=100),
    law("security", "A restart dated before the lock does not lift it", "r = rule(g); s = series(g, 120, 0.08); x = walk(r, s)[-1]\nif not x.locked: return True\nfrom dataclasses import replace\nreturn walk(replace(r, restart_from=g.choice([d for d, _ in s if d <= x.locked_since])), s)[-1] == x", n=100),
    law("market", "After a restart a cushion goes on as if the record began that day", "r = cushion(g); s = series(g, 120, 0.08); x = walk(r, s)[-1]; later = [d for d, _ in s if x.locked and d > x.locked_since]\nif not later: return True\nfrom dataclasses import replace\nd = g.choice(later); i = [q for q, _ in s].index(d); q = replace(r, restart_from=d); return walk(q, s)[i:] == walk(q, s[i:])", n=100),
    law("market", "On steps the cap is always one of the steps, never above the one the fall calls for", "r, s = steps(g), series(g); ok = {1.0} | {b for _, b in r.levels}; return all(x.cap in ok and x.cap <= min([b for a, b in r.levels if x.drawdown_pct >= a], default=1.0) for x in walk(r, s))", n=100),
    law("market", "On steps the cap rises on rebalance days only, and by no more than allowed", "r, s = steps(g), series(g, 120); x = walk(r, s); w = week_ends(s); return all(b.rung >= a.rung or (d in w and a.rung - b.rung <= r.rungs_per_week) for a, b, (d, _) in zip(x, x[1:], s[1:]))", n=100),
    law("market", "On steps the cap never rises before the weeks are over", "r, s = steps(g), series(g, 120); x, last = walk(r, s), None\nfor a, b, (d, _) in zip(x, x[1:], s[1:]):\n    m = date.fromisoformat(d); m -= timedelta(days=m.weekday())\n    if b.rung < a.rung and last and (m - last).days < 7 * r.re_risk_after_weeks: return False\n    if b.rung != a.rung: last = m\nreturn True", n=100),
    law("chaos", "A day given twice, out of order or with no value is refused", "s = series(g, 20); i = g.randint(1, 19); bad = [s[:i] + [s[i - 1]] + s[i:], s[:i - 1] + [s[i], s[i - 1]] + s[i + 1:], s[:i] + [(s[i][0], g.choice([0.0, -1.0, float('nan'), float('inf')]))]]; return all(refused(replay_drawdown, rule(g), x, set()) for x in bad)"),
    law("economist", "The volatility cap is the same whatever the index started from", "s = series(g, 70, 0.02); return volatility_cap(0.15, 20, s), volatility_cap(0.15, 20, [(d, v * 7) for d, v in s])"),
    law("market", "Only the last days count for the volatility cap", "s = series(g, 70, 0.02); return volatility_cap(0.15, 20, s), volatility_cap(0.15, 20, s[-21:])"),
    law("market", "A higher target never leaves less invested, and the cap is never above everything", "s = series(g, 70, 0.03); t = g.uniform(0.05, 0.4); a, b = volatility_cap(t, 20, s), volatility_cap(t * 1.5, 20, s); return 0 < a <= b <= 1"),
    law("economist", "Twice the target is twice the cap while it binds", "s = series(g, 70, 0.05); a = volatility_cap(0.05, 20, s); return volatility_cap(0.1, 20, s), min(1.0, 2 * a) if a < 1 else 1.0"),
    law("support", "With too few days, no target or an index that lies still, nothing is capped", "s = series(g, 20); return [volatility_cap(0.1, 20, s), volatility_cap(None, 20, s), volatility_cap(0.1, 5, [(d, 100.0) for d, _ in s])], [1.0, 1.0, 1.0]"),
])
