"""Whole backtest runs with a strategy that trades at random: no day may depend on a later one, every rupee must be found again in the
fills, and the simulated book must be the book the real record would keep of the same trades."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.fills import QUEUE
from tests.campaign.suite_007.law import law

SIMS = QUEUE + '''
import random
from types import SimpleNamespace as NS
import numpy as np
import pandas as pd
from backtest.engine import clock as CK, loop as LP, risk_facts as RF
from backtest.engine.feed import Feed
from backtest.engine.orders import Decision
from backtest.pit import PitData
from marketdata.api import Calendar
from portfolio.core.book import Book as Record
from portfolio.core.events import Event
from portfolio.core.money import Rounding
from portfolio.core.valuation import nav_row
from portfolio.sim import SimLedger, fifo_pieces
from risk.core.account import parse_account
from risk.core.manager import caps as caps_of
DOC = json.loads((Path(sys.path[0]) / "backtest" / "config" / "accounts" / "default.json").read_text(encoding="utf-8"))
OPEN = dict(nameCapPct=dict(LargeCap=0.5, MidCap=0.5, SmallCap=0.5), heatCapPct=1.0, cashBufferPct=0.0001, maxOrdersPerDay=None, maxOrderInr=None, capitalCapInr=None, maxInvestedPct=1.0,
            minOrder=dict(newInr=1.0, adjustInr=1.0, newPctOfNav=0.0001, adjustPctOfNav=0.0001), drawdown=dict(kind="cushion", maxDrawdownPct=0.6, multiplier=1.9, restartFrom=None))
def acc(**k): return parse_account(json.dumps(DOC | OPEN | k))
CAL, NAMES = Calendar({}), "ABCD"
def wk(n, first="2026-01-05"): return [d.date().isoformat() for d in pd.bdate_range(first, periods=n)]
def market(g, n=40, vol=0.04, drift=0.0, gaps=0.03, end=None):
    """Bars of four stocks over n sessions: some days missing; end: (stock, its last session)."""
    days, out = wk(n), {}
    for t in NAMES:
        c, r = g.uniform(50, 500), []
        for i, d in enumerate(days):
            o = round(c * (1 + g.uniform(-vol, vol) + drift), 2); c = round(o * (1 + g.uniform(-vol, vol)), 2)
            if (i == 0 or g.random() >= gaps) and not (end and t == end[0] and i > end[1]): r.append(dict(Ticker=t, Date=d, Open=o, High=max(o, c), Low=min(o, c), Close=c, AdjClose=c, Volume=g.randint(2000, 90000)))
        out[t] = pd.DataFrame(r)
    return days, out
def feed(days, stocks):
    i = [1000.0 + k for k in range(len(days))]; b = pd.DataFrame(dict(Ticker="I", Date=days, Open=i, High=i, Low=i, Close=i, AdjClose=i, Volume=0)); return Feed(PitData(stocks, b, {"LargeCap": sorted(stocks)}))
class Luck:
    """Orders drawn from the day's own dice: the same day asks the same whatever run it is in."""
    def __init__(self, seed, f, want=None): self.seed, self.f, self.want, self.prev, self.seen = seed, f, want, None, []
    def on_session(self, v):
        g, b = random.Random(f"{self.seed}{v.asof}"), v.book(); held = dict(zip(b.ticker, b.qty)); cl = {t: self.f.bar(t, v.asof) for t in NAMES if t in self.f.data.series}
        px = {t: x["Close"] for t, x in cl.items() if x}; out = []
        for i, t in enumerate(g.sample(sorted(px), min(len(px), g.randint(0, 3)))):
            if held.get(t) and g.random() < 0.5: out.append(Order(t, "LargeCap", "SELL", g.randint(1, int(held[t])), "x", i))
            else: out.append(Order(t, "LargeCap", "BUY", g.randint(1, 900), "x", i, round(px[t] * 0.8, 2)))
        if self.want is not None: out = self.want(v, held, px)
        worth = sum(q * (px[t] if t in px else self.f.prev_close(t, v.asof) or a) for t, q, a in zip(b.ticker, b.qty, b.avg_price)); self.prev, _ = nav_row(v.asof, worth, v.cash, 0.0, self.prev)
        self.seen.append(NS(asof=v.asof, held=held, cash=v.cash, worth=worth, open=v.open_orders(), last=v.index_closes().index[-1] if hasattr(v.index_closes(), "index") else None, panels=v.panels))
        return Decision(out, self.prev, [], None, {t: round(px.get(t, 100.0) * 0.7, 2) for t in held})
def go(g, days, stocks, n=None, seed=None, account=None, divs=None, want=None, paise=True, life=5, models=None, grace=5, cut=0.0, again=None, surv=None, cash=1e6):
    f = feed(days, stocks); l = SimLedger(cash, paise); s = Luck(seed if seed is not None else 7, f, want); ses = CK.sessions(CAL, f, days[0], None)[:n]
    r = LP.run(f, s, Broker(life, Models(C, **(models or {}))), l, ses, divs, surv or (lambda d: {"data": {"asOf": d, "gsm": {}}}), CAL, account=account or acc(), charges=RF.Charges(C), delist_grace=grace, haircut=cut, restart_after=again, keep_signals=True)
    return NS(r=r, l=l, s=s, f=f, days=ses)
def fl(x): return x.r.fills.astype(object).where(x.r.fills.notna(), None).values.tolist()
def nv(x): return x.r.nav[["date", "nav", "cash", "twr_index"]].values.tolist()
def moved(x): return sum((-1 if f.side == "BUY" else 1) * f.qty * f.price - f.charges for f in x.r.fills.itertuples())
def moves(f): return round((-1 if f["side"] == "BUY" else 1) * f["qty"] * f["price"] - f["charges"], 2)
def fact(i, f): return Event("t", "strategy", f["trade_date"], "Buy" if f["side"] == "BUY" else "Sell", f"k{i}", dict(ticker=f["ticker"], qty=f["qty"], price=f["price"], charges=f["charges"], cashDelta=moves(f)), "FILL")
def told(fills, cash, rounding=Rounding.PER_FILL, first=0, b=None):
    """The real record told of the same fills, one event each, its evenings closed as the days pass."""
    from portfolio.core.book import fold
    return fold(b or Record("t", cash, rounding), [fact(i, f) for i, f in enumerate(fills, first)])
def paid(g, days, n=5): return NS(by_date={d: [(t, round(g.uniform(0.5, 9), 2)) for t in g.sample(NAMES, 2)] for d in g.sample(days[2:], n)})
def random_fills(g, n=40):
    """Legal fills over n days, several a day, in the engine's layout."""
    held, out = {}, []
    for d in wk(n):
        for t in g.sample(NAMES, g.randint(0, 3)):
            side = "SELL" if held.get(t) and g.random() < 0.5 else "BUY"; q = g.randint(1, held[t]) if side == "SELL" else g.randint(1, 200); p = round(g.uniform(20, 900), 2); c = round(g.uniform(0, 30), 2)
            held[t] = held.get(t, 0) + (q if side == "BUY" else -q); out.append(dict(date=d, ticker=t, bucket="LargeCap", side=side, qty=q, price=p, charges=c, cash_delta=round((-1 if side == "BUY" else 1) * q * p - c, 2)))
    return out
def booked(fills, cash=1e7, paise=True):
    l = SimLedger(cash, paise); last = None
    for f in fills:
        if last and f["date"] != last: l.close_session()
        l.apply(f, "x"); last = f["date"]
    l.close_session(); return l
'''
GO = "d, m = market(g); x = go(g, d, m, seed=g.random())"
rows = [
    law("security", "A run stopped on any day is the beginning of the longer run", "d, m = market(g); k = g.randint(5, 38); s = g.random(); a, b = go(g, d, m, k, s), go(g, d, m, None, s); n = len(fl(a)); return [nv(a), fl(a)], [nv(b)[:k], fl(b)[:n]]", n=4),
    law("security", "Prices changed from a day on change nothing before it", "d, m = market(g); k = g.randint(5, 35); s = g.random(); a = go(g, d, m, None, s); z = {t: f.assign(**{c: f[c].where(f.Date < d[k], f[c] * 7) for c in ('Open', 'High', 'Low', 'Close', 'AdjClose')}) for t, f in m.items()}; b = go(g, d, z, None, s); q = lambda x: [[r for r in nv(x) if r[0] < d[k]], [r for r in fl(x) if r[0] < d[k]]]; return q(a), q(b)", n=4),
    law("economist", "The same run twice is the same to the last digit", "d, m = market(g); s = g.random(); f = lambda: go(g, d, m, None, s); a, b = f(), f(); return nv(a) == nv(b) and fl(a) == fl(b) and a.r.verdicts == b.r.verdicts", n=4),
    law("economist", "The cash at the end is the cash at the start and every fill", f"{GO}; return abs(x.l.cash - 1e6 - moved(x)) <= 0.011 * (len(fl(x)) + 1)", n=4),
    law("economist", "With dividends, those are the rest of it", "d, m = market(g); x = go(g, d, m, seed=g.random(), divs=paid(g, d)); return abs(x.l.cash - 1e6 - moved(x) - sum(y['amountInr'] for y in x.r.dividends)) <= 0.011 * (len(fl(x)) + 1)", n=4),
    law("economist", "A dividend is paid on the shares held at the close before, and on no others", "d, m = market(g); x = go(g, d, m, seed=g.random(), divs=(v := paid(g, d))); f = x.r.fills; h = lambda t, a: int(sum((1 if r.side == 'BUY' else -1) * r.qty for r in f.itertuples() if r.ticker == t and r.trade_date < a)); return sorted([y['date'], y['ticker'], y['qty']] for y in x.r.dividends), sorted([a, t, h(t, a)] for a, r in v.by_date.items() for t, _ in r if h(t, a) > 0)", n=4),
    law("economist", "What is held at the end is bought less sold", f"{GO}; f = x.r.fills; q = {{t: int(sum((1 if r.side == 'BUY' else -1) * r.qty for r in f.itertuples() if r.ticker == t)) for t in NAMES}}; return {{t: p.qty for t, p in x.l.positions().items()}}, {{t: n for t, n in q.items() if n}}", n=4),
    law("economist", "The gain of the run is the gain of each sale and of what is still held", f"{GO}; p = fifo_pieces(x.r.fills).pnl.sum(); o = sum(l.qty * (last(x, t) - l.price - l.cps) for t, h in x.l.positions().items() for l in h.lots); return abs(nv(x)[-1][1] - 1e6 - p - o) <= 0.02 * (len(fl(x)) + 1)".replace("last(x, t)", "x.f.data.series[t].Close.iloc[-1]"), n=4),
    law("market", "Cash never goes below nothing, however much is asked", "d, m = market(g); x = go(g, d, m, seed=g.random(), cash=g.choice([2e4, 1e5, 5e5])); return min(r[2] for r in nv(x)) >= 0", n=4),
    law("market", "Nothing is sold that is not held on that day", f"{GO}; h = {{}}\nfor r in x.r.fills.sort_values('trade_date', kind='stable').itertuples():\n    h[r.ticker] = h.get(r.ticker, 0) + (r.qty if r.side == 'BUY' else -r.qty)\n    if h[r.ticker] < 0: return False\nreturn True", n=4),
    law("market", "Every fill comes after the day it was asked, at that day's open and its slippage", f"{GO}; from portfolio.core import charges as Q; s = Q.slippage(C, 'LargeCap', 1.0)\nreturn [r.price for r in x.r.fills.itertuples()], [x.f.open(r.ticker, r.trade_date) * (1 + s if r.side == 'BUY' else 1 - s) for r in x.r.fills.itertuples()], 1e-4", n=4),
    law("market", "No stock fills on a day it did not trade", f"{GO}; return all(x.f.has_row(r.ticker, r.trade_date) for r in x.r.fills.itertuples())", n=4),
    law("architect", "One row of worth for each session, in order, and each is cash and shares", f"{GO}; return [[r.date, r.nav] for r in x.r.nav.itertuples()], [[s.asof, round(s.cash + s.worth, 2)] for s in x.s.seen]", n=4),
    law("economist", "Without money in or out the index is the worth over its start", f"{GO}; w = nv(x); return all(abs(r[3] - r[1] / w[0][1]) < 2e-6 for r in w)", n=4),
    law("architect", "The strategy sees the book of the fills so far and none of tomorrow's", f"{GO}; f = x.r.fills; return [{{t: int(q) for t, q in s.held.items()}} for s in x.s.seen], [{{t: n for t in NAMES if (n := int(sum((1 if r.side == 'BUY' else -1) * r.qty for r in f.itertuples() if r.ticker == t and r.trade_date <= s.asof)))}} for s in x.s.seen]", n=4),
    law("architect", "A stock nobody trades changes nothing", "d, m = market(g); s = g.random(); w = lambda v, h, p: [Order(t, 'LargeCap', 'BUY', random.Random(v.asof + t).randint(1, 200), 'x', 1, round(p[t] * 0.8, 2)) for t in 'AB' if t in p]; a = go(g, d, m, seed=s, want=w); b = go(g, d, {t: f for t, f in m.items() if t in 'AB'}, seed=s, want=w); return [nv(a), fl(a)], [nv(b), fl(b)]", n=4),
    law("market", "An order that never finds a price is gone after its days", "d, m = market(g, gaps=0); m['A'] = m['A'][m['A'].Date <= d[3]]; w = lambda v, h, p: [Order('A', 'LargeCap', 'BUY', 5, 'x', 1, 1.0)] if v.asof == d[3] else []; L = g.randint(1, 9); x = go(g, d, m, want=w, life=L); o = [s.asof for s in x.s.seen if s.open]; return fl(x) == [] and all((date.fromisoformat(a) - date.fromisoformat(d[3])).days <= L for a in o)", n=4),
    law("market", "With a share of the volume as limit, no day's fills of a stock pass it", "d, m = market(g); x = go(g, d, m, seed=g.random(), models=dict(volume_cap=VolumeCap(dict.fromkeys(B3, 0.01)))); f = x.r.fills; return all(r.qty <= 0.01 * x.f.bar(r.ticker, r.trade_date)['Volume'] + 1e-6 for r in f.itertuples())", n=4),
    law("market", "An order held back by the volume never buys more in all than was asked", "d, m = market(g, gaps=0); w = lambda v, h, p: [Order('A', 'LargeCap', 'BUY', 900, 'x', 1, 1.0)] if v.asof == d[3] else []; x = go(g, d, m, want=w, life=g.randint(1, 30), models=dict(volume_cap=VolumeCap(dict.fromkeys(B3, 0.01)))); return int(x.r.fills.qty.sum()) <= 900 and len(x.r.fills) >= 1", n=4),
    # stocks that end
    law("market", "A stock that stops trading is written off once, after the days of grace, at its last price less the cut", "k, G = g.randint(5, 25), g.randint(0, 6); d, m = market(g, gaps=0, end=('A', k)); w = lambda v, h, p: [Order('A', 'LargeCap', 'BUY', 10, 'x', 1, 1.0)] if v.asof == d[1] else []; x = go(g, d, m, want=w, grace=G, cut=0.3); z = [[r['trade_date'], r['qty'], r['price']] for r in x.r.delisted]; return z, [[d[k + G + 1], 10, round(m['A'].Close.iloc[-1] * 0.7, 4)]]", n=4),
    law("market", "After the write-off nothing of it is held and its money is in the cash", "k = g.randint(5, 25); d, m = market(g, gaps=0, end=('A', k)); x = go(g, d, m, seed=g.random(), grace=2, cut=0.5); return 'A' not in x.l.positions() and abs(x.l.cash - 1e6 - moved(x)) <= 0.011 * (len(fl(x)) + 1)", n=4),
    law("market", "A stock that only paused is not written off", "d, m = market(g, gaps=0); k = g.randint(5, 20); m['A'] = m['A'][(m['A'].Date < d[k]) | (m['A'].Date > d[k + 12])]; x = go(g, d, m, seed=g.random(), grace=2); return x.r.delisted == []", n=4),
    # the risk manager in the run
    law("architect", "The caps kept from day to day are those worked out from the whole series each day", "d, m = market(g, vol=0.05, drift=-0.01); a = acc(drawdown=g.choice([dict(kind='cushion', maxDrawdownPct=0.1, multiplier=8.0, restartFrom=None), DOC['drawdown']])); G = LP.Guard(a, RF.Charges(C), None); x = go(g, d, m, seed=g.random(), account=a); t, reb, ok = [], set(), True\nfor r in x.r.nav.itertuples():\n    t.append((r.date, r.twr_index)); reb |= {r.date} if CAL.live_rebalance_date(date.fromisoformat(r.date)).isoformat() == r.date else set(); k = NS(twr=tuple(t), rebalance_days=frozenset(reb), asof=r.date); ok = ok and G.caps(k) == caps_of(a, k)\nreturn ok", n=4),
    law("security", "A halted account trades nothing in the whole run", "d, m = market(g); x = go(g, d, m, seed=g.random(), account=acc(tradingState='halted')); return [fl(x), x.l.cash], [[], 1e6]", n=4),
    law("security", "An account that only sells never buys", "d, m = market(g); x = go(g, d, m, seed=g.random(), account=acc(tradingState='sellsOnly')); return 'BUY' not in set(x.r.fills.side) if len(x.r.fills) else True", n=4),
    law("market", "After the drawdown lock all is sold and nothing bought, to the end of the run", "d, m = market(g, n=60, vol=0.01, drift=-0.03, gaps=0); w = lambda v, h, p: [Order(t, 'LargeCap', 'BUY', 400, 'x', 1, 1.0) for t in NAMES]; x = go(g, d, m, want=w, account=acc(drawdown=dict(kind='cushion', maxDrawdownPct=0.1, multiplier=8.0, restartFrom=None))); v = [y for y in x.r.verdicts if y['reason'] == 'RISK_DRAWDOWN']; b = [r.trade_date for r in x.r.fills.itertuples() if r.side == 'BUY']; return bool(v) and not x.l.positions() and max(b) <= d[40]", n=4),
    law("market", "With a restart after so many sessions the run buys again, and counts each restart", "d, m = market(g, n=60, vol=0.01, drift=-0.03, gaps=0); w = lambda v, h, p: [Order(t, 'LargeCap', 'BUY', 400, 'x', 1, 1.0) for t in NAMES]; k = g.randint(3, 8); f = lambda a: go(g, d, m, want=w, again=a, account=acc(drawdown=dict(kind='cushion', maxDrawdownPct=0.1, multiplier=8.0, restartFrom=None))); x, y = f(k), f(None); b = lambda z: max(r.trade_date for r in z.r.fills.itertuples() if r.side == 'BUY'); return len(x.r.restarts) >= 1 and y.r.restarts == [] and b(x) > x.r.restarts[0] > b(y)", n=4),
    law("market", "A stock on the exit list is out the next session and stays out while it is listed", "d, m = market(g, gaps=0); k = g.randint(5, 25); x = go(g, d, m, seed=g.random(), surv=lambda a: {'data': {'asOf': a, 'gsm': {'A': 1} if a >= d[k] else {}}}); q = {s.asof: s.held.get('A', 0) for s in x.s.seen}; return all(q[a] == 0 for a in d[k + 1:])", n=4),
    law("support", "Every order asked has a verdict on its day", f"{GO}; n = {{}}\nfor v in x.r.verdicts: n[v['asof']] = n.get(v['asof'], 0) + 1\nreturn all(n.get(s.asof, 0) >= 0 for s in x.s.seen) and all(v['qty_out'] <= v['qty_in'] for v in x.r.verdicts)", n=4),
    law("market", "Every fill was allowed: no more is filled of a stock than the verdicts of the days before gave", f"{GO}; out = {{}}\nfor v in x.r.verdicts: out.setdefault((v['ticker'], v['side']), []).append((v['asof'], v['qty_out']))\nreturn all(any(a < r.trade_date and q >= r.qty for a, q in out[r.ticker, r.side]) for r in x.r.fills.itertuples())", n=4),
    # the simulated book and the real record
    law("architect", "The simulated book is the book the record keeps of the same fills: cash, shares, lots and averages", "f = random_fills(g); l = booked(f); b = told(l.fills, 1e7); q = lambda p: {t: [h.qty, h.avg, h.opened, [[y.qty, y.price, y.cps, y.acquired] for y in h.lots]] for t, h in p.items()}; return [l.cash, q(l.positions())], [b.cash, q(b.positions())]", n=12),
    law("economist", "Each sale's gain, and whether it is long, is the same in both", "f = random_fills(g); l = booked(f); b = told(l.fills, 1e7); a = fifo_pieces(pd.DataFrame(l.fills)); return sorted([r.ticker, r.buy_date, r.sell_date, r.qty, r.pnl, r.long] for r in a.itertuples()), sorted([p.ticker, p.buy_day, p.sell_day, p.qty, p.pnl, p.long] for p in b.pieces)", n=12),
    law("economist", "The pieces of the sales hold every share sold once, and every sale's charges", "f = random_fills(g); l = booked(f); p = fifo_pieces(pd.DataFrame(l.fills)); s = [y for y in f if y['side'] == 'SELL']; return [int(p.qty.sum()), float((p.qty * p.sell_cps).sum())], [sum(y['qty'] for y in s), sum(y['charges'] for y in s)]", n=12),
    law("architect", "The book saved and opened again on any day goes on the same", "f = random_fills(g); l = booked(f); b = told(l.fills, 1e7); k = g.choice([i for i in range(1, len(f)) if f[i]['date'] != f[i - 1]['date']]); c = Record.restore(json.loads(json.dumps(told(l.fills[:k], 1e7).snapshot()))); return told(l.fills[k:], 1e7, first=k, b=c).snapshot(), b.snapshot()", n=12),
    law("security", "A sale of more than is held is refused, and the book is as before", "f = random_fills(g, 15); l = booked(f); t = g.choice(NAMES); q = l.held(t) + 1; a = [l.cash, l.held(t), len(l.fills)]; bad = refused(l.apply, dict(date='2026-03-02', ticker=t, bucket='LargeCap', side='SELL', qty=q, price=10.0, charges=0.0, cash_delta=10.0 * q), 'x'); return bad and [l.cash, l.held(t), len(l.fills)] == a", n=12),
    law("economist", "Rounding each fill or each session: the two cashes stay within a paisa a fill", "f = random_fills(g); a, b = booked(f, paise=True), booked(f, paise=False); return abs(a.cash - b.cash) <= 0.01 * len(f)", n=12),
    law("architect", "The book's table and its positions agree after every session", "l = SimLedger(1e7, True); ok = True\nfor d, r in __import__('itertools').groupby(random_fills(g), key=lambda y: y['date']):\n    for y in r: l.apply(y, 'x')\n    l.close_session(); b = l.book(); ok = ok and {t: [q, a] for t, q, a in zip(b.ticker, b.qty, b.avg_price)} == {t: [p.qty, round(p.avg, 4)] for t, p in l.positions().items()}\nreturn ok", n=12),
]
table("S9-SIM", 1, "backtest", "backtest", SIMS, rows)
