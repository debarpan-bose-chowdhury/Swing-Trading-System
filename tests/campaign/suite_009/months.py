"""Months under the risk manager: a portfolio trades every day through the real review, with falls, listings, suspensions, halts and
restarts on the way; the limits must hold on every day, and the drawdown rule must remember exactly what it should."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_004.stored import RISK
from tests.campaign.suite_007.law import HOLD, law
from tests.campaign.suite_008.edges_risk import EDGE

LONG = EDGE + '''
NAMES = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]
def wdays(n, start="2026-01-05"):
    d, out = date.fromisoformat(start), []
    while len(out) < n: out.append(d.isoformat()) if d.weekday() < 5 else None; d += timedelta(days=1)
    return out
def fridays(days): return {d for d in days if date.fromisoformat(d).weekday() == 4}
def walk(g, n=90, vol=0.03, drift=0.0, start="2026-01-05"):
    v, out = 100.0, []
    for d in wdays(n, start): out.append((d, round(v, 6))); v = max(1.0, v * (1 + g.uniform(-vol, vol) + drift))
    return out
def day_caps(rule, s, reb=()): k = Stepper(rule); return [(k.step(d, v, d in reb), k.state())[1] for d, v in s]
def first_lock(states): return next((i for i, x in enumerate(states) if x.locked), None)
def rule(g, **k): return g.choice([cushion(0.2, 4.0, **k), cushion(0.15, 5.0, **k), steps(**k), steps(((0.05, 0.75), (0.1, 0.5), (0.2, 0.0)), 1, 2, **k)])
LOOSE = dict(minOrder=dict(newInr=500.0, adjustInr=200.0, newPctOfNav=1.0, adjustPctOfNav=1.0), maxInvestedPct=0.95, heatCapPct=0.3, cashBufferPct=0.01, maxOrdersPerDay=None, maxOrderInr=None, capitalCapInr=None,
             nameCapPct=dict(LargeCap=0.3, MidCap=0.3, SmallCap=0.3), drawdown=dict(kind="cushion", maxDrawdownPct=0.2, multiplier=4.0, restartFrom=None))
from types import SimpleNamespace as NS
class Life:
    """One strategy part over many days: each day's facts go through review, and its orders fill at that day's close with charges."""
    def __init__(self, g, n=40, vol=0.03, drift=0.0, **acc):
        self.g, self.days, self.vol, self.drift, self.acc = g, wdays(n), vol, drift, LOOSE | acc
        self.cash, self.held, self.stop, self.px = 1e6, {}, {}, {t: paise(g, 40, 900) for t in NAMES}
        self.twr, self.rate, self.log, self.last, self.f = [], Rate(0.001, 0.002), [], {}, None
    def rules(self, d): return account(**self.acc)
    def lists(self, d): return surv()
    def shut(self, d): return ()
    def facts(self, d):
        gone = set(self.shut(d)); closes = {t: p for t, p in self.px.items() if t not in gone}
        hs = tuple(Holding(t, q, closes.get(t), self.stop.get(t), None if t in closes else self.last.get(t, self.px[t])) for t, q in sorted(self.held.items()))
        nav = self.cash + sum(h.qty * (h.close if h.close is not None else h.mark) for h in hs)
        self.twr.append((d, nav / 1e6)); self.last.update(closes)
        return Facts(d, nav, self.cash, hs, frozenset(), tuple(self.twr), frozenset(fridays(self.days)), closes, dict.fromkeys(NAMES, 1e12), dict.fromkeys(NAMES, "LargeCap"), self.lists(d), self.rate)
    def wish(self, d, f):
        g, out = self.g, []
        for i, t in enumerate(g.sample(NAMES, g.randint(0, 4))):
            if self.held.get(t) and g.random() < 0.5: out.append(S(t, g.randint(1, self.held[t]), i))
            elif t in f.closes: out.append(B(t, g.randint(1, 1500), round(f.closes[t] * g.uniform(0.7, 0.98), 2), i))
        return out
    def day(self, d):
        f = self.f = self.facts(d); a = self.rules(d); p = self.wish(d, f); r = review(a, p, f); before = dict(self.held)
        for o in r.orders:
            n = o.qty * self.px[o.ticker]
            if o.side == "BUY": self.held[o.ticker] = self.held.get(o.ticker, 0) + o.qty; self.stop[o.ticker] = o.stop; self.cash -= n + self.rate.buy(n)
            else:
                self.held[o.ticker] -= o.qty; self.cash += n - self.rate.sell(n)
                if not self.held[o.ticker]: del self.held[o.ticker]; self.stop.pop(o.ticker, None)
        self.log.append(NS(day=d, a=a, f=f, p=p, r=r, before=before, after=dict(self.held), cash=self.cash))
        for t in NAMES: self.px[t] = max(1.0, round(self.px[t] * (1 + self.g.uniform(-self.vol, self.vol) + self.drift), 2))
        return self.log[-1]
    def run(self):
        for d in self.days: self.day(d)
        return self.log
def worth(x, t): h = {h.ticker: h for h in x.f.holdings}.get(t); return x.f.closes.get(t) or (h.mark if h else 0.0)
def invested(x): return sum(q * worth(x, t) for t, q in x.after.items())
def bought(x): return {o.ticker for o in x.r.orders if o.side == "BUY"}
def sold(x): return {o.ticker: o.qty for o in x.r.orders if o.side == "SELL"}
def forced(x): return [v for v in x.r.verdicts if v.status == "RISK_SELL"]
'''
FALLS = 'n=40, vol=0.03, drift=g.choice([-0.01, 0.0, 0.006])'
rows = [
    # the drawdown rule over a long series
    law("architect", "The rule stepped a day at a time and replayed from the start agree on every day", "r = rule(g); s = walk(g, 60); reb = fridays([d for d, _ in s]); k = day_caps(r, s, reb); return k, [replay_drawdown(r, s[:i + 1], reb) for i in range(len(s))]", n=40),
    law("architect", "A rule with a restart date, stepped or replayed, agrees on every day", "s = walk(g, 60, drift=-0.01); r = rule(g, restart=g.choice(s)[0]); reb = fridays([d for d, _ in s]); return day_caps(r, s, reb), [replay_drawdown(r, s[:i + 1], reb) for i in range(len(s))]", n=40),
    law("economist", "The index's own scale changes no cap: it may start at 100 or at 1", "r = rule(g); s = walk(g); reb = fridays([d for d, _ in s]); k = g.choice([0.0078125, 0.5, 4.0, 1024.0]); q = lambda x: (x.cap, x.drawdown_pct, x.locked, x.locked_since, x.rung); return [q(x) for x in day_caps(r, s, reb)], [q(x) for x in day_caps(r, [(d, v * k) for d, v in s], reb)]"),
    law("economist", "The cap never depends on days still to come", "r = rule(g); s = walk(g); i = g.randint(1, 80); t = s[:i] + [(d, v * g.uniform(0.3, 2)) for d, v in s[i:]]; reb = fridays([d for d, _ in s]); return day_caps(r, s, reb)[:i], day_caps(r, t, reb)[:i]"),
    law("security", "Once locked it stays locked for good without a restart, whatever the market does", "r = rule(g); s = walk(g, drift=-0.02); t = [(d, 1000.0) for d in wdays(60, '2026-07-06')]; k = day_caps(r, s + t, fridays([d for d, _ in s + t])); i = first_lock(k); return i is None or all(x.locked and x.cap == 0 and x.locked_since == s[i][0] for x in k[i:])"),
    law("economist", "The lock begins on the first day the fall reaches the limit, and never sooner", "s = walk(g, drift=-0.01); k = day_caps(cushion(0.2, 4.0), s); peak = 0; hit = None\nfor i, (d, v) in enumerate(s):\n    peak = max(peak, v)\n    if hit is None and round((peak - v) / peak, 6) >= 0.2: hit = i\nreturn first_lock(k), hit"),
    law("economist", "The highest point so far is what the fall is measured from, until a restart", "r = rule(g); s = walk(g); k = day_caps(r, s, fridays([d for d, _ in s])); return [x.peak for x in k], [max(v for _, v in s[:i + 1]) for i in range(len(s))]"),
    law("economist", "A cushion cap before any lock depends only on today's fall, not on the way there", "s = walk(g, 60); r = cushion(0.5, 1.9); p = max(v for _, v in s); v = s[-1][1]; return day_caps(r, s)[-1].cap, replay_drawdown(r, [('2026-01-01', p), ('2026-01-02', v)], set()).cap"),
    law("economist", "The deeper the fall, the lower the cushion cap", "s = walk(g, 80, drift=-0.003); k = day_caps(cushion(0.3, 3.0), s); i = first_lock(k) or len(k); return all(b.cap <= a.cap for a in k[:i] for b in k[:i] if b.drawdown_pct >= a.drawdown_pct)", n=60),
    law("economist", "A new high with no lock invests everything again under the cushion", "s = walk(g); k = day_caps(cushion(0.4, 2.0), s); return all(x.cap == 1.0 and x.reason == 'NONE' for x, (_, v) in zip(k, s) if v == x.peak and not x.locked)"),
    law("chaos", "Flat days between moves change nothing under the cushion", "s = walk(g, 40, drift=-0.005); ds = wdays(200); rep = [(v, j) for _, v in s for j in range(g.randint(1, 4))]; t = [(ds[i], v) for i, (v, _) in enumerate(rep)]; a, b = day_caps(cushion(0.2, 4.0), s)[-1], day_caps(cushion(0.2, 4.0), t)[-1]; return (a.cap, a.peak, a.locked), (b.cap, b.peak, b.locked)"),
    law("data", "Holidays in the series change nothing under the cushion: only the order of days counts", "s = walk(g, 60); ds = sorted(g.sample(wdays(200), 60)); a, b = (day_caps(cushion(0.2, 4.0), x) for x in (s, [(d, v) for d, (_, v) in zip(ds, s)])); return [(x.cap, x.locked) for x in a], [(x.cap, x.locked) for x in b]"),
    law("economist", "The whole history a year of weeks later gives the same steps", "r = steps(); s = walk(g, drift=-0.003); m = lambda d: (date.fromisoformat(d) + timedelta(weeks=53)).isoformat(); reb = fridays([d for d, _ in s]); a = day_caps(r, s, reb); b = day_caps(r, [(m(d), v) for d, v in s], {m(d) for d in reb}); return [(x.cap, x.rung) for x in a], [(x.cap, x.rung) for x in b]"),
    law("economist", "Steps without a rebalance day only ever go down", "r = steps(); k = [x.rung for x in day_caps(r, walk(g))]; return k, sorted(k)"),
    law("economist", "Steps never stand above what the fall alone asks for", "r = steps(); s = walk(g, drift=-0.003); k = day_caps(r, s, fridays([d for d, _ in s])); return all(x.rung >= sum(x.drawdown_pct >= a for a, _ in r.levels) for x in k)"),
    law("economist", "Steps climb at most their rungs a time, on a rebalance day, and only after the wait", "w, p = g.randint(1, 4), g.randint(1, 2); r = steps(weeks=w, per=p); s = walk(g, 120); reb = fridays([d for d, _ in s]); k = day_caps(r, s, reb); last = None; mon = lambda d: (date.fromisoformat(d).toordinal() - date.fromisoformat(d).weekday()) // 7\nfor i in range(1, len(k)):\n    a, b = k[i - 1].rung, k[i].rung\n    if b < a and not (a - b <= p and s[i][0] in reb and mon(s[i][0]) - mon(last) >= w): return False\n    if a != b: last = s[i][0]\nreturn True"),
    law("economist", "After a recovery the steps do climb all the way back in time", "w = g.randint(1, 3); r = steps(weeks=w); ds = wdays(120); s = [(ds[0], 100.0), (ds[1], g.uniform(71, 89))] + [(d, 101.0) for d in ds[2:]]; return day_caps(r, s, fridays(ds))[-1].cap, 1.0"),
    law("economist", "The cap is always one the steps name, or everything", "r = steps(); s = walk(g, drift=-0.005); return {x.cap for x in day_caps(r, s, fridays([d for d, _ in s]))} <= {1.0, 0.6, 0.3, 0.0}"),
    # restarts
    law("security", "A restart dated before the lock, or on its day, lifts nothing", "s = walk(g, drift=-0.015); r = lambda x=None: cushion(0.2, 4.0, x); i = first_lock(day_caps(r(), s))\nif i is None: return True\nreturn day_caps(r(s[g.randint(0, i)][0]), s), day_caps(r(), s)"),
    law("economist", "After a restart the cushion is that of a history begun on that day", "s = walk(g, drift=-0.015); i = first_lock(day_caps(cushion(0.2, 4.0), s))\nif i is None or i > 80: return True\nj = g.randint(i + 1, len(s) - 1); r = cushion(0.2, 4.0, s[j][0]); return day_caps(r, s)[j:], day_caps(cushion(0.2, 4.0), s[j:])"),
    law("data", "A restart dated on a weekend or a holiday counts from the next day of the series", "s = walk(g, drift=-0.015); i = first_lock(day_caps(cushion(0.2, 4.0), s))\nif i is None or i > 80: return True\nj = next((k for k in range(i + 1, len(s)) if date.fromisoformat(s[k][0]).weekday() == 0), None)\nif j is None: return True\nsat = (date.fromisoformat(s[j][0]) - timedelta(days=2)).isoformat(); return day_caps(cushion(0.2, 4.0, sat), s), day_caps(cushion(0.2, 4.0, s[j][0]), s)"),
    law("security", "One restart date lifts one lock: a second fall locks for good", "s = walk(g, 60, drift=-0.02); i = first_lock(day_caps(cushion(0.1, 8.0), s))\nif i is None or i > 40: return True\nr = cushion(0.1, 8.0, s[i + 1][0]); k = day_caps(r, s); j = next((n for n in range(i + 1, len(k)) if k[n].locked), None); return j is None or all(x.locked for x in k[j:])"),
    law("economist", "A restart while nothing is locked changes nothing", "s = walk(g, vol=0.005); r = cushion(0.4, 2.0, g.choice(s)[0]); return day_caps(r, s), day_caps(cushion(0.4, 2.0), s)"),
    law("economist", "A restart date in the future changes nothing today", "s = walk(g, drift=-0.01); k = rule(g); import dataclasses; r = dataclasses.replace(k, restart_from='2027-06-01'); reb = fridays([d for d, _ in s]); return day_caps(r, s, reb), day_caps(k, s, reb)"),
    law("economist", "Steps restarted stand one above the last and climb from there", "s = [(d, 100.0) for d in wdays(3)] + [(d, 60.0) for d in wdays(100, '2026-01-08')]; i = g.randint(5, 60); r = steps(restart=s[i][0]); k = day_caps(r, s, fridays([d for d, _ in s])); return [k[i - 1].cap, k[i].cap, k[i].peak, k[-1].cap], [0.0, 0.3, 60.0, 1.0]", n=40),
    law("support", "A bad day is refused and the days after it count as if it had never come", "r = rule(g); s = walk(g, 50); reb = fridays([d for d, _ in s]); k, i, bad_ = Stepper(r), g.randint(1, 48), g.choice([float('nan'), 0.0, -5.0, float('inf')]); ok = True\nfor j, (d, v) in enumerate(s):\n    if j == i: ok = refused(k.step, d, bad_, True) and refused(k.step, s[j - 1][0], 50.0, True) and refused(k.step, 'x', 50.0, True)\n    k.step(d, v, d in reb)\nreturn (ok, k.state()), (True, replay_drawdown(r, s, reb))"),
    # volatility
    law("economist", "The volatility cap looks at its window and no further back", "w = g.randint(2, 30); s = walk(g, 60); t = [(d, v * g.uniform(0.2, 3)) for d, v in s[:-(w + 1)]] + s[-(w + 1):]; return volatility_cap(0.1, w, s), volatility_cap(0.1, w, t)"),
    law("economist", "The volatility cap is the target over the window's own swing, worked out a second way", "w = g.randint(5, 40); s = walk(g, 60); x = [math.log(s[i][1]) - math.log(s[i - 1][1]) for i in range(len(s) - w, len(s))]; m = math.fsum(x) / w; sd = math.sqrt(math.fsum((a - m) ** 2 for a in x) / (w - 1) * 252); return volatility_cap(0.12, w, s), min(1.0, 0.12 / sd)"),
    law("economist", "A market twice as calm has a volatility cap twice as high, up to everything", "w = 20; s = walk(g, 40); t = [(d, v ** 0.5) for d, v in s]; return volatility_cap(0.05, w, t), min(1.0, 2 * volatility_cap(0.05, w, s))"),
    law("data", "With fewer days than the window the volatility cap does not bind, and from the day it is full it does", "w = g.randint(5, 30); s = walk(g, 60); return volatility_cap(0.01, w, s[:w]) == 1.0 and volatility_cap(0.01, w, s[:w + 1]) < 1.0"),
    # months of trading
    law("market", "Cash never goes below nothing over forty days of trading", f"return all(x.cash >= -0.01 for x in Life(g, {FALLS}).run())", n=25),
    law("market", "On a day that bought, what is invested is within the day's limit", f"return all(invested(x) <= x.r.limits.invested_cap_pct * x.r.limits.base_inr + 0.01 for x in Life(g, {FALLS}).run() if bought(x))", n=25),
    law("market", "No stock is bought above its own limit on any day", f"return all(x.after[t] * worth(x, t) <= 0.3 * x.r.limits.base_inr + 0.01 for x in Life(g, {FALLS}).run() for t in bought(x))", n=25),
    law("market", "On a day that bought, the rupees at risk down to the stops are within their limit", f"l = Life(g, {FALLS}); ok = True\nfor d in l.days:\n    x = l.day(d)\n    if bought(x): ok = ok and sum(q * (worth(x, t) - l.stop[t] if t in l.stop else worth(x, t)) for t, q in x.after.items() if worth(x, t) > l.stop.get(t, 0)) <= 0.3 * x.r.limits.base_inr + 0.01\nreturn ok", n=25),
    law("market", "Nothing is ever sold that is not held, and no stock is bought and sold on one day", f"return all(q <= x.before.get(t, 0) and t not in bought(x) for x in Life(g, {FALLS}).run() for t, q in sold(x).items())", n=25),
    law("architect", "A review asked twice gives the same answer and changes none of its facts", f"l = Life(g, {FALLS}); ok = True\nfor x in l.run(): ok = ok and review(x.a, x.p, x.f) == x.r\nreturn ok", n=15),
    law("architect", "Caps handed in and caps worked out give the same review every day", f"return all(review(x.a, x.p, x.f, caps(x.a, x.f)) == x.r for x in Life(g, {FALLS}).run())", n=15),
    law("architect", "The order in which holdings are listed changes no order", f"import dataclasses; ok = True\nfor x in Life(g, {FALLS}).run():\n    h = list(x.f.holdings); g.shuffle(h); ok = ok and review(x.a, x.p, dataclasses.replace(x.f, holdings=tuple(h))).orders == x.r.orders\nreturn ok", n=15),
    law("market", "Every order asked gets one verdict, and every order made has one", f"return all(sorted((o.ticker, o.side, o.qty) for o in x.r.orders) == sorted((v.ticker, v.side, v.qty_out) for v in x.r.verdicts if v.qty_out) and len(x.r.verdicts) == len(x.p) + len(forced(x)) for x in Life(g, {FALLS}).run())", n=25),
    law("market", "After the forced sales of a day a second look at the same prices sells nothing more", "l = Life(g, n=40, vol=0.03, drift=-0.012, minOrder=dict(newInr=1.0, adjustInr=0.01, newPctOfNav=1.0, adjustPctOfNav=1.0)); l.rate = Rate(); l.wish = lambda d, f: [] if l.held else [B(t, 3000, 1.0, i) for i, t in enumerate(NAMES)]; import dataclasses\nfor x in l.run():\n    if forced(x):\n        f = dataclasses.replace(x.f, cash=x.cash, holdings=tuple(Holding(h.ticker, x.after[h.ticker], h.close, h.stop) for h in x.f.holdings if h.ticker in x.after))\n        if review(x.a, [], f).orders: return x.day\nreturn True", n=25),
    law("market", "In a long fall the portfolio is out by the time the limit locks, and buys nothing after", "l = Life(g, n=70, vol=0.01, drift=-0.02); k = l.run(); i = next((i for i, x in enumerate(k) if x.r.limits.drawdown.locked), None); return i is None or (not k[i].after and not any(bought(x) for x in k[i:]))", n=25),
    law("economist", "The fall a portfolio can take is bounded: with daily moves of 2% it stops near the limit", "l = Life(g, n=90, vol=0.005, drift=-0.015); k = l.run(); return min(v for _, v in l.twr) > 0.78", n=25),
    law("security", "A halt in the middle makes no order of any kind, and trading goes on after it", f"l = Life(g, {FALLS}); a, b = l.days[10], l.days[20]; l.rules = lambda d: account(**l.acc, tradingState='halted' if a <= d <= b else 'active'); k = l.run(); return not any(x.r.orders for x in k[10:21]) and k[9].after == k[20].after", n=25),
    law("security", "Sells only in the middle: nothing is bought, sales and forced sales go on", f"l = Life(g, {FALLS}); a, b = l.days[10], l.days[20]; l.rules = lambda d: account(**l.acc, tradingState='sellsOnly' if a <= d <= b else 'active'); k = l.run(); m = [x for x in k[10:21]]; return not any(bought(x) for x in m) and all(sum(v.qty_out > 0 for v in x.r.verdicts if v.side == 'SELL') == sum(1 for v in x.r.verdicts if v.side == 'SELL' and v.rule in (None, 'HELD_QTY') or v.status == 'RISK_SELL') for x in m)", n=25),
    law("market", "A stock listed under surveillance goes on its first day and is not bought until it comes off", f"l = Life(g, {FALLS}); a, b = l.days[12], l.days[25]; l.lists = lambda d: surv({{'GSM': ['AAA']}}, ['AAA']) if a <= d <= b else surv(); k = l.run(); return all('AAA' not in x.after and 'AAA' not in bought(x) for x in k[12:26])", n=25),
    law("support", "Lists gone stale stop every buy and force no exit; fresh lists put both back", f"l = Life(g, {FALLS}); a, b = l.days[12], l.days[25]; l.lists = lambda d: surv({{'GSM': ['AAA']}}, ['AAA'], age=99 if a <= d <= b else 0); k = l.run(); m = k[12:26]; return not any(bought(x) for x in m) and not any(v.reason == 'RISK_SURVEILLANCE' for x in m for v in x.r.verdicts) and all('SURVEILLANCE_STALE' in x.r.warnings for x in m) and not any('SURVEILLANCE_STALE' in x.r.warnings for x in k[:12] + k[26:])", n=25),
    law("market", "A suspended stock is neither bought nor cut while it does not trade, and still counts", f"l = Life(g, {FALLS}); a, b = l.days[12], l.days[25]; l.shut = lambda d: ['AAA'] if a <= d <= b else []; k = l.run(); m = k[12:26]; return not any('AAA' in bought(x) for x in m) and not any(v.ticker == 'AAA' and v.status == 'RISK_SELL' for x in m for v in x.r.verdicts) and all(('NO_ROW:AAA' in x.r.warnings) == ('AAA' in x.before) for x in m)", n=25),
    law("market", "A name the owner bars is not bought from that day on, and what is held may still be sold", f"l = Life(g, {FALLS}); a = l.days[12]; l.rules = lambda d: account(**l.acc, doNotTrade=['BBB'] if d >= a else []); k = l.run(); return not any('BBB' in bought(x) for x in k[12:]) and all(x.after.get('BBB', 0) <= x.before.get('BBB', 0) for x in k[12:])", n=25),
    law("economist", "Capital set aside halfway shrinks what is bought after it and sells nothing by itself", "l = Life(g, n=40, vol=0.0005, minOrder=dict(newInr=500.0, adjustInr=9000.0, newPctOfNav=1.0, adjustPctOfNav=1.0), drawdown=dict(kind='cushion', maxDrawdownPct=0.4, multiplier=5.0, restartFrom=None)); a = l.days[20]; l.rules = lambda d: account(**(l.acc | dict(capitalCapInr=300000.0 if d >= a else None))); k = l.run(); return not any(forced(x) for x in k[20:]) and all(invested(x) <= 0.95 * 300000.0 + 0.01 for x in k[20:] if bought(x))", n=25),
    law("support", "No day makes more buys than the day's limit leaves after its sales", "l = Life(g, n=40, maxOrdersPerDay=2); ok = True\nfor x in l.run():\n    s = sum(1 for v in x.r.verdicts if v.side == 'SELL' and v.qty_out and v.status != 'RISK_SELL'); ok = ok and len(bought(x)) <= max(0, 2 - s)\nreturn ok", n=25),
    law("market", "A limit tightened overnight is met by the next day's forced sales", "l = Life(g, n=30, vol=0.004, minOrder=dict(newInr=500.0, adjustInr=0.01, newPctOfNav=1.0, adjustPctOfNav=1.0)); a = l.days[20]; l.wish = lambda d, f: [B(t, 2000, 1.0, i) for i, t in enumerate(NAMES)] if d == l.days[0] else []; l.acc['heatCapPct'] = 1.0; l.rules = lambda d: account(**(l.acc | dict(maxInvestedPct=0.4 if d >= a else 0.95))); k = l.run(); return invested(k[19]) > 0.5e6 and invested(k[20]) <= 0.4 * k[20].f.nav + 0.02", n=25),
    law("support", "The room shown before any order is the room the review starts from", f"ok = True\nfor x in Life(g, {FALLS}).run():\n    if not any(o.side == 'SELL' for o in x.p): ok = ok and limits(x.a, x.f) == x.r.limits\nreturn ok", n=15),
]
table("S9-MON", 1, "risk", "risk", LONG, rows)

KEPT = RISK + HOLD + '''
from datetime import timedelta
import sqlite3
def at(i): return AT + timedelta(days=i)
def day(i): return at(i).date().isoformat()
def weeks(g, s, n=25):
    """Weeks of the owner's changes and the daily reviews; what the store should hold after them."""
    texts, seen = [ACCOUNT], []
    for i in range(1, n):
        if g.random() < 0.3: t = other(maxOrdersPerDay=g.randint(1, 30)); v = s.accept(t, VALUES, at(i), expected_version=len(texts)); texts += [t] if v.version_no > len(texts) else []
        j = json.dumps({"nav": g.randint(1, 10**6)}); s.record_review(g.choice(["live", "paper"]), day(i), "run", j); seen.append(j)
    return texts, seen
def reviews(s): return [r[0] for r in s._con.execute("SELECT review_json FROM reviews ORDER BY seq")]
'''
k_rows = [
    law("data", "Weeks of changed rules and reviews are all kept, in order, and verify", "s = store(); t, v = weeks(g, s); x = s.accepted(); return [x.version_no, x.account_text, reviews(s), s.verify()], [len(t), t[-1], v, []]", n=12),
    law("support", "Closed and opened again every few days, the record goes on where it was", "s = store(); h = s.path.parent; n = 1\nfor i in range(1, 8):\n    s.close(); s = RiskStore.open(h, readonly=False); n += s.accept(other(maxOrdersPerDay=i), VALUES, at(i), expected_version=n).version_no > n; s.record_review('live', day(i), 'r', '{}')\nr = [version(s), len(reviews(s)), s.verify()]; s.close(); return r, [8, 7, []]", n=5),
    law("security", "Any one old review changed by hand is found weeks later", "s = store(); weeks(g, s); i = g.randint(1, 24); sql(s, f\"UPDATE reviews SET review_json = '{{}}' WHERE seq = {i}\"); return bool(s.verify())", n=12),
    law("security", "Any one old review deleted by hand is found weeks later, the last one too", "s = store(); weeks(g, s); i = g.choice([1, 24, g.randint(2, 23)]); sql(s, f\"DELETE FROM reviews WHERE seq = {i}\"); return bool(s.verify())", n=12),
    law("support", "A copy put back after a loss goes on from its day", "s = store(); weeks(g, s, 10); b = s.backup(day(10)); n, k = version(s), len(reviews(s)); weeks_ = [s.record_review('live', day(20 + i), 'r', '{}') for i in range(3)]; h = home(); (h / 'risk.sqlite').write_bytes(b.read_bytes()); c = RiskStore.open(h, readonly=False); c.record_review('live', day(30), 'r', '{}'); r = [version(c), len(reviews(c)), c.verify()]; c.close(); return r, [n, k + 1, []]", n=8),
    law("chaos", "A day's run again after a crash records nothing twice, and another answer for the same run is refused", "s = store(); t, v = weeks(g, s, 10); s.record_review('live', day(50), 'x', '{\"a\": 1}'); s.record_review('live', day(50), 'x', '{\"a\": 1}'); return refused(s.record_review, 'live', day(50), 'x', '{\"a\": 2}', kind=Exception) and len(reviews(s)) == len(v) + 1 and not s.verify()", n=8),
    law("support", "Daily copies over months keep the last thirty days", "s = store(); ds = [(at(i)).date().isoformat() for i in range(0, 70, 2)]; [s.backup(d) for d in ds]; got = sorted(p.stem[5:] for p in (s.path.parent / 'backups').glob('risk_*.sqlite')); keep = (date_(ds[-1]) - timedelta(days=30)).isoformat(); return got, [d for d in ds if d >= keep]".replace("date_(", "__import__('datetime').date.fromisoformat("), n=2),
]
table("S9-RST", 1, "risk", "risk", KEPT, k_rows)
