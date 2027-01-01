"""The strategy kit's blocks: ranking, weights, stops, schedules and a strategy's memory, as rules that hold for any stocks, prices and days."""
# ruff: noqa: E501 - a row is one rule and its example

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

RANK = HOLD + '''
import math
import pandas as pd
from strategy_sdk import Universe
from strategy_sdk.core.ranking import equal_weight, group_weights, top_n
def world(g, n=None, ties=True):
    """A list of scored stocks in up to three size groups, some of them held; scores repeat when ties."""
    ts = [f"S{i:02d}" for i in range(n or g.randint(1, 30))]
    g.shuffle(ts)
    u = {t: g.choice(["Large", "Mid", "Small"]) for t in ts}
    s = pd.Series({t: float(g.randint(-5, 5)) if ties else g.uniform(-5, 5) for t in ts})
    return s, Universe(u), set(g.sample(ts, g.randint(0, len(ts))))
def rows(r): return [(x.ticker, x.group, x.score, x.rank, x.status) for x in r.rows]
def by(r, *status): return {x.ticker for x in r.rows if x.status in status}
def per(r, group, *status): return [x for x in r.rows if x.group == group and x.status in status]
def mix(g, s): return s.sample(frac=1, random_state=g.randint(0, 10**6))
def w(t): return {x.ticker: x.weight for x in t.items} if hasattr(t, "items") and not callable(t.items) else {x.ticker: x.weight for x in t.targets}
GROUPS = ("Large", "Mid", "Small")
'''
table("S7-RNK", 1, "strategy_sdk", "strategy_sdk", RANK, [
    law("architect", "The order the scores arrive in changes nothing, ties included", "s, u, h = world(g); n = g.randint(0, 12); k = n + g.randint(0, 5); return rows(top_n(s, u, n, k, h)), rows(top_n(mix(g, s), u, n, k, h))"),
    law("data", "Every scored stock gets one row and nothing else does", "s, u, h = world(g); return sorted(x[0] for x in rows(top_n(s, u, g.randint(0, 9), None, h))), sorted(s.index)"),
    law("market", "Ranks in a group run 1, 2, 3 from the best score down", "s, u, h = world(g); r = top_n(s, u, 3, None, h)\nfor p in GROUPS:\n    x = per(r, p, 'new', 'kept', 'out')\n    if [a.rank for a in x] != list(range(1, len(x) + 1)) or any(a.score < b.score for a, b in zip(x, x[1:])): return False\nreturn True"),
    law("market", "Equal scores are ranked by ticker", "s, u, h = world(g); r = top_n(s, u, 3, None, h).rows; return all(a.ticker < b.ticker for a, b in zip(r, r[1:]) if a.group == b.group and a.score == b.score)"),
    law("market", "Without a reserve the best n of each group are picked, held or not", "s, u, h = world(g); n = g.randint(0, 12); r = top_n(s, u, n, None, h); return by(r, 'new', 'kept'), {x.ticker for x in r.rows if x.rank <= n}"),
    law("market", "A group never holds more than the larger of n and its held stocks within the reserve", "s, u, h = world(g); n = g.randint(0, 9); k = n + g.randint(0, 6); r = top_n(s, u, n, k, h); return all(len(per(r, p, 'new', 'kept')) <= max(n, len([x for x in per(r, p, 'kept')])) for p in GROUPS)"),
    law("market", "A held stock is kept exactly while it ranks within the reserve", "s, u, h = world(g); n = g.randint(0, 9); k = n + g.randint(0, 6); r = top_n(s, u, n, k, h); return by(r, 'kept'), {x.ticker for x in r.rows if x.ticker in h and x.rank <= k}"),
    law("market", "Places are filled as far as the stocks go", "s, u, h = world(g); n = g.randint(0, 9); k = n + g.randint(0, 6); r = top_n(s, u, n, k, h)\nfor p in GROUPS:\n    kept, free = len(per(r, p, 'kept')), len([x for x in per(r, p, 'kept', 'new', 'out') if x.ticker not in h])\n    if len(per(r, p, 'new')) != min(max(0, n - kept), free): return False\nreturn True"),
    law("market", "No stock that is not held is passed over for a worse one", "s, u, h = world(g); r = top_n(s, u, g.randint(0, 9), None, h)\nfor p in GROUPS:\n    new, out = [x.rank for x in per(r, p, 'new')], [x.rank for x in per(r, p, 'out') if x.ticker not in h]\n    if new and out and max(new) > min(out): return False\nreturn True"),
    law("market", "Asking again with the picks as holdings picks the same: nothing is traded twice", "s, u, h = world(g); n = g.randint(0, 9); k = n + g.randint(0, 6); a = top_n(s, u, n, k, h); b = top_n(s, u, n, k, by(a, 'new', 'kept')); return by(b, 'kept') == by(a, 'new', 'kept') and not by(b, 'new')"),
    law("market", "A reserve never makes more trades than none", "s, u, h = world(g); n = g.randint(0, 9); a, b = top_n(s, u, n, None, h), top_n(s, u, n, n + g.randint(0, 9), h); return len(by(b, 'new')) <= len(by(a, 'new')) and by(b, 'kept') >= by(a, 'kept')"),
    law("architect", "A reserve equal to n is no reserve", "s, u, h = world(g); n = g.randint(0, 9); return rows(top_n(s, u, n, n, h)), rows(top_n(s, u, n, None, h))"),
    law("economist", "Scores times a positive number, plus any number, rank alike", "s, u, h = world(g); n = g.randint(0, 9); f = lambda r: [(x[0], x[3], x[4]) for x in rows(r)]; return f(top_n(s, u, n, None, h)), f(top_n(s * 4 + g.randint(-9, 9), u, n, None, h))"),
    law("architect", "One number for every group is the same number given group by group", "s, u, h = world(g); n = g.randint(0, 9); return rows(top_n(s, u, n, n + 2, h)), rows(top_n(s, u, dict.fromkeys(GROUPS, n), dict.fromkeys(GROUPS, n + 2), h))"),
    law("architect", "A group is ranked alike alone or with the others", "s, u, h = world(g); n = g.randint(0, 9); p = g.choice(GROUPS); one = s[[t for t in s.index if u.members[t] == p]]; return [x for x in rows(top_n(s, u, n, n + 2, h)) if x[1] == p], rows(top_n(one, u, n, n + 2, h)) if len(one) else []"),
    law("support", "A group that is not named holds nothing", "s, u, h = world(g); r = top_n(s, u, {'Large': 4}, None, h); return not per(r, 'Mid', 'new', 'kept') and not per(r, 'Small', 'new', 'kept')"),
    law("data", "A held stock without a score gets no row", "s, u, h = world(g); return by(top_n(s, u, 3, None, h | {'GONE'}), 'new', 'kept', 'out') == set(s.index)"),
    law("chaos", "One score that is not a number is refused, whichever stock has it", "s, u, h = world(g); s[g.choice(list(s.index))] = g.choice([float('nan'), float('inf'), -float('inf')]); return refused(top_n, s, u, 3, None, h)"),
    law("data", "A scored stock outside the list is refused", "s, u, h = world(g); s['ELSE'] = 1.0; return refused(top_n, s, u, 3, None, h)"),
    law("data", "A stock scored twice is refused", "s, u, h = world(g); return refused(top_n, pd.concat([s, s[[g.choice(list(s.index))]]]), u, 3, None, h)"),
    law("support", "A reserve below n is refused in every group that has stocks", "s, u, h = world(g); n = g.randint(1, 9); return refused(top_n, s, u, n, g.randint(0, n - 1), h)"),
    law("chaos", "Half a stock, a negative number or True is no number to hold", "s, u, h = world(g); return refused(top_n, s, u, g.choice([1.5, -1, True, '3', None]), None, h)"),
    law("market", "Equal weights add up to the total, and are equal", "s, u, h = world(g); t = g.random(); x = list(w(equal_weight(top_n(s, u, g.randint(1, 9), None, h), t)).values()); return abs(sum(x) - t) < 1e-9 and max(x) - min(x) < 1e-12"),
    law("market", "Weights go to the picked stocks and no other", "s, u, h = world(g); r = top_n(s, u, g.randint(0, 9), None, h); return set(w(equal_weight(r))), by(r, 'new', 'kept')"),
    law("market", "Each group gets its share and the share of an empty group stays in cash", "s, u, h = world(g); r = top_n(s, u, g.randint(1, 9), None, h); q = {p: g.uniform(0.05, 0.33) for p in GROUPS}; x = w(group_weights(r, q)); return [sum(v for t, v in x.items() if u.members[t] == p) for p in GROUPS], [q[p] if per(r, p, 'new', 'kept') else 0.0 for p in GROUPS]"),
    law("market", "Spread, the shares of empty groups go to the others and the whole stays the same", "s, u, h = world(g); r = top_n(s, u, g.randint(1, 9), None, h); q = {p: g.uniform(0.05, 0.33) for p in GROUPS}; return sum(w(group_weights(r, q, unused='spread')).values()), sum(q.values())"),
    law("market", "Spread, the groups keep their shares to each other", "s, u, h = world(g, 30); r = top_n(s, u, 9, None, h); q = {p: g.uniform(0.05, 0.33) for p in GROUPS}; x = w(group_weights(r, q, unused='spread')); a = {p: sum(v for t, v in x.items() if u.members[t] == p) for p in GROUPS}; live = [p for p in GROUPS if a[p]]; return all(near(a[p] * q[live[0]], a[live[0]] * q[p]) for p in live)"),
    law("architect", "With every group filled, spread and cash are the same", "s, u, h = world(g, 30)\nif set(u.members.values()) != set(GROUPS): return True\nr = top_n(s, u, 4, None, h); q = {p: g.uniform(0.05, 0.33) for p in GROUPS}; return w(group_weights(r, q)), w(group_weights(r, q, unused='spread'))"),
    law("economist", "Half the total is half of each weight", "s, u, h = world(g); r = top_n(s, u, 4, None, h); q = dict.fromkeys(GROUPS, 0.3); return {t: v / 2 for t, v in w(group_weights(r, q)).items()}, w(group_weights(r, q, 0.5))"),
    law("architect", "One group with the whole share is equal weight", "s, u, h = world(g); u = Universe(dict.fromkeys(u.members, 'All')); r = top_n(s, u, 5, None, h); return w(group_weights(r, {'All': 1.0})), w(equal_weight(r))"),
    law("support", "A pick in a group without a share is refused, never dropped", "s, u, h = world(g); r = top_n(s, u, 3, None, h); p = g.choice(r.picked()).group; return refused(group_weights, r, {x: 0.3 for x in GROUPS if x != p}) and refused(group_weights, r, {x: 0.0 if x == p else 0.3 for x in GROUPS})"),
    law("security", "Shares above the whole are refused", "s, u, h = world(g); r = top_n(s, u, 3, None, h); return refused(group_weights, r, dict.fromkeys(GROUPS, g.uniform(0.34, 1.0))) and refused(equal_weight, r, 1 + g.uniform(0.001, 1))"),
])

STOP = HOLD + '''
import numpy as np
import pandas as pd
from strategy_sdk.core.signals import atr, stop_width, to_raw, trailing_stop, true_range
def bars(g, n=None):
    """high, low, close of one stock over some weekdays."""
    n = n or g.randint(25, 60); p, c = g.uniform(20, 900), []
    for _ in range(n): p *= 1 + g.uniform(-0.06, 0.06); c.append(p)
    i = [d.date().isoformat() for d in pd.bdate_range("2025-01-01", periods=n)]
    c = pd.Series(c, index=i)
    return c * pd.Series([1 + g.uniform(0, 0.03) for _ in i], index=i), c * pd.Series([1 - g.uniform(0, 0.03) for _ in i], index=i), c
def trail(b, s=10, m=3.0, p=14, lo=0.05, hi=0.25): return trailing_stop(*b, b[2].index[s], m, p, lo, hi)
def L(x): return [None if v != v else float(v) for v in x]
'''
table("S7-STP", 1, "strategy_sdk", "strategy_sdk", STOP, [
    law("market", "A stop never falls", "x = trail(bars(g)).stop; return bool((np.diff(x) >= 0).all())"),
    law("market", "A stop is between the widest and the narrowest width below the highest close, or above it from before", "b = bars(g); p = trail(b); return bool((p.stop <= p.hwm * 0.95 + 1e-9).all() and (p.stop >= p.hwm * 0.75 - 1e-9).all())"),
    law("market", "The highest close is the highest close since the start, not before it", "b = bars(g); return L(trail(b).hwm), L(b[2][10:].cummax())"),
    law("data", "No look-ahead: the days to come change no stop of the past", "b = bars(g); k = g.randint(12, 24); a = [x[:k] for x in b]; return L(trail(a).stop), L(trail(b).stop[:k - 10])"),
    law("economist", "Every price times a number gives every stop times it", "b = bars(g); k = g.choice([0.1, 0.5, 2, 10]); return L(trail([x * k for x in b]).stop), L(trail(b).stop * k)"),
    law("market", "A wider multiplier never gives a higher stop", "b = bars(g); m = g.uniform(1, 4); return bool((trail(b, m=m + g.random()).stop <= trail(b, m=m).stop + 1e-9).all())"),
    law("architect", "One width for both limits makes a plain per cent stop", "b = bars(g); w = g.uniform(0.02, 0.5); return L(trail(b, lo=w, hi=w).stop), L(b[2][10:].cummax() * (1 - w))"),
    law("market", "Until the range is known the stop has the widest width", "b = bars(g); p = trail(b, s=0, p=14); return bool(np.isnan(p.atr[:14]).all()) and near(L(p.stop[:14]), L(b[2][:14].cummax() * 0.75))"),
    law("market", "The range uses the days before the position was opened", "b = bars(g); s = g.randint(15, 24); return L(trail(b, s=s).atr), L(atr(*b, 14)[s:])"),
    law("market", "The first breach is the first close at or below its stop, and none before it", "p = trail(bars(g)); x = p.first_breach(p.dates[0], p.dates[-1]); hit = [i for i in range(1, len(p.dates)) if p.close[i] <= p.stop[i]]; return x, ((p.dates[hit[0]], float(p.stop[hit[0]])) if hit else None)"),
    law("architect", "Asked day by day or all at once, the first breach is the same", "p = trail(bars(g)); day = [p.first_breach(None, d) for d in p.dates]; return p.first_breach(p.dates[0], p.dates[-1]), next((x for x in day if x), None)"),
    law("market", "The day a position opens never breaches", "p = trail(bars(g)); return p.first_breach(None, p.dates[0]) is None"),
    law("architect", "A breach already asked about is not told again", "p = trail(bars(g)); a = p.first_breach(p.dates[0], p.dates[-1]); b = a and p.first_breach(a[0], p.dates[-1]); return not b or b[0] > a[0]"),
    law("support", "The stop on a day is the one in the path, and none outside it", "p = trail(bars(g)); i = g.randrange(len(p.dates)); return [p.on(p.dates[i]), p.on('2024-12-31')], [float(p.stop[i]), None]"),
    law("economist", "A true range is at least the day's own range and is never negative", "h, l, c = bars(g); t = true_range(h, l, c)[1:]; return bool((t >= (h - l)[1:] - 1e-9).all() and (t >= 0).all())"),
    law("data", "A day's true range needs only that day and the close before", "b = bars(g); i = g.randint(1, 20); return float(true_range(*b).iloc[i]), float(true_range(*[x[i - 1:i + 1] for x in b]).iloc[1])"),
    law("economist", "An average range is between the least and the most of its days", "b = bars(g); p = g.randint(1, 20); t = true_range(*b); a = atr(*b, p); return bool((a[p:] <= t.rolling(p).max()[p:] + 1e-9).all() and (a[p:] >= t.rolling(p).min()[p:] - 1e-9).all()) and bool(a[:p].isna().all())"),
    law("architect", "An average over one day is that day's range", "b = bars(g); return L(atr(*b, 1)), L(true_range(*b))"),
    law("chaos", "A day without a price leaves no stop that day and the stop after it is no lower", "h, l, c = bars(g); i = g.randint(12, 20)\nfor x in (h, l, c): x.iloc[i] = np.nan\ns = trail((h, l, c)).stop; return bool(np.isnan(s[i - 10])) and bool(s[i - 9] >= s[i - 11])"),
    law("market", "A width is always within its limits, and the widest when the range is unknown", "lo = g.uniform(0.01, 0.1); hi = g.uniform(lo, 0.5); x = stop_width(g.uniform(0, 50), g.uniform(1, 500), g.uniform(0.5, 5), lo, hi); return lo <= x <= hi and stop_width(float('nan'), 100.0, 3, lo, hi) == hi"),
    law("economist", "A width does not change when prices are all times ten", "a, c, m = g.uniform(0, 50), g.uniform(1, 500), g.uniform(0.5, 5); return stop_width(a, c, m, 0.05, 0.25), stop_width(a * 10, c * 10, m, 0.05, 0.25)"),
    law("market", "A stop in rupees is as far below the close as the adjusted one", "a, r = g.uniform(1, 900), g.uniform(1, 9000); s = a * g.uniform(0.5, 1); return to_raw(s, r, a) / r, s / a"),
    law("architect", "Adjusted and back is the same stop", "a, r, s = g.uniform(1, 900), g.uniform(1, 9000), g.uniform(1, 900); return to_raw(to_raw(s, r, a), a, r), s"),
    law("chaos", "Width limits the wrong way round, nought or the whole price are refused", "lo, hi = g.choice([(0.2, 0.1), (0.0, 0.1), (-0.1, 0.1), (0.1, 1.0), (0.1, 1.5), (float('nan'), 0.1)]); return refused(stop_width, 1.0, 10.0, 3.0, lo, hi) and refused(trailing_stop, *bars(g), '2025-01-10', 3.0, 14, lo, hi)"),
])

WHEN = HOLD + '''
from datetime import date, timedelta
from types import SimpleNamespace as NS
from strategy_sdk.core import schedules as Z
class Cal:
    """Weekdays less some holidays, plus now and then a Saturday session."""
    def __init__(self, g):
        days = [date(2025, 12, 1) + timedelta(days=i) for i in range(200)]
        self.open = {d for d in days if d.weekday() < 5 and g.random() > 0.08} | {d for d in days if d.weekday() == 5 and g.random() < 0.05}
    def is_trading_day(self, d): return (d if isinstance(d, date) else date.fromisoformat(d)) in self.open
    def week(self, d):
        m = d - timedelta(days=d.weekday())
        return [x for x in (m + timedelta(days=i) for i in range(5)) if x in self.open]
    def live_rebalance_date(self, d): return max(self.week(d), default=None)
    def scheduled(self, d, schedule):
        x = self.live_rebalance_date(d)
        if x != d: return False
        if schedule == "weekly": return True
        n = d + timedelta(days=7)
        while not self.week(n): n += timedelta(days=7)
        return max(self.week(n)).month != d.month
    def execution_date(self, d):
        d += timedelta(days=1)
        while d.weekday() > 4 or d not in self.open: d += timedelta(days=1)
        return d
DAYS = [date(2026, 1, 1) + timedelta(days=i) for i in range(120)]
def ctx(c, d): return NS(calendar=c, day=d.isoformat())
def reb(c, f): return [d for d in DAYS if Z.rebalances(c, d.isoformat(), f)]
'''
table("S7-WHN", 1, "strategy_sdk", "strategy_sdk", WHEN, [
    law("market", "Every monthly rebalance is a weekly one and every weekly one a daily one", "c = Cal(g); m, w, d = (set(reb(c, f)) for f in ('monthly', 'weekly', 'daily')); return m <= w <= d", n=60),
    law("market", "A week has one rebalance at most, and one when it has a session", "c = Cal(g); w = [d - timedelta(days=d.weekday()) for d in reb(c, 'weekly')]; s = {d - timedelta(days=d.weekday()) for d in DAYS[:114] if c.week(d)}; return len(w) == len(set(w)) and s - set(w) <= {date(2025, 12, 29)}", n=60),
    law("market", "A month has one rebalance at most", "m = [(d.year, d.month) for d in reb(Cal(g), 'monthly')]; return len(m) == len(set(m))", n=60),
    law("market", "Orders never execute on a holiday, at a weekend or on the day they are made", "c = Cal(g); return all(Z.next_session(c, d) > d.isoformat() and Z.is_weekday_session(c, Z.next_session(c, d)) for d in DAYS)", n=60),
    law("market", "No weekday session lies between a day and the day its orders execute", "c = Cal(g); return not [x for d in DAYS for x in DAYS if d < x < date.fromisoformat(Z.next_session(c, d)) and Z.is_weekday_session(c, x)]", n=30),
    law("market", "A Saturday session neither rebalances nor runs", "c = Cal(g); s = [d for d in DAYS if d.weekday() > 4]; return not any(Z.rebalances(c, d, f) for d in s for f in Z.FREQUENCIES) and not any(Z.every(ctx(c, d), 'daily').runs for d in s)", n=60),
    law("architect", "A day as text, as a date and as a time of that day is the same day", "from datetime import datetime\nc = Cal(g); d = g.choice(DAYS); f = lambda x: [Z.is_week_end(c, x), Z.is_month_end(c, x), Z.next_session(c, x), Z.week_rebalance_day(c, x)]; return f(d) == f(d.isoformat()) == f(datetime(d.year, d.month, d.day, 15, 30))"),
    law("market", "The week's rebalance day is the same whichever day of the week asks", "c = Cal(g); m = date(2026, 1, 5) + timedelta(days=7 * g.randint(0, 14)); return len({Z.week_rebalance_day(c, m + timedelta(days=i)) for i in range(7)}) == 1"),
    law("architect", "Five weekdays named one by one are daily", "c = Cal(g); return [Z.on_weekdays(ctx(c, d), Z.WEEKDAYS).rebalance for d in DAYS], [Z.rebalances(c, d, 'daily') for d in DAYS]", n=60),
    law("market", "Chosen weekdays rebalance on those days that trade and no other", "c = Cal(g); k = g.sample(Z.WEEKDAYS, g.randint(1, 5)); return [d for d in DAYS if Z.on_weekdays(ctx(c, d), [x.lower() for x in k]).rebalance], [d for d in DAYS if c.is_trading_day(d) and d.weekday() < 5 and Z.WEEKDAYS[d.weekday()] in k]", n=60),
    law("architect", "Run only on rebalance days, a plan runs exactly on those", "c = Cal(g); f = g.choice(Z.FREQUENCIES); return [d for d in DAYS if Z.every(ctx(c, d), f, 'rebalance_days').runs], reb(c, f)", n=60),
    law("market", "Run every trading day, the exits are checked on each weekday session", "c = Cal(g); f = g.choice(Z.FREQUENCIES); return [d for d in DAYS if Z.every(ctx(c, d), f).runs], [d for d in DAYS if d.weekday() < 5 and c.is_trading_day(d)]", n=60),
    law("architect", "How often it runs does not change when it rebalances", "c = Cal(g); f = g.choice(Z.FREQUENCIES); p = lambda r: [d for d in DAYS if Z.every(ctx(c, d), f, r).rebalance]; return p('rebalance_days') == p('every_trading_day')", n=60),
    law("market", "At the close the orders execute that day, at the open the next session", "c = Cal(g); d = g.choice([x for x in DAYS if x.weekday() < 5 and c.is_trading_day(x)]); return [Z.every(ctx(c, d), 'daily', execute_at=e).execute_on for e in ('close', 'open')], [d.isoformat(), Z.next_session(c, d)]"),
    law("support", "A frequency or weekday that does not exist is refused on any day", "c, d = Cal(g), g.choice(DAYS); return refused(Z.rebalances, c, d, g.choice(['yearly', 'Weekly', '', None])) and refused(Z.on_weekdays, ctx(c, d), g.choice([['SAT'], [], ['MON', 'XYZ']])) and refused(Z.every, ctx(c, d), 'daily', 'sometimes')"),
])

MEMORY = HOLD + '''
import json
from strategy_sdk.core.errors import StateInvalid
from strategy_sdk.core.state import StrategyState
def value(g, deep=3):
    """Any plain JSON value."""
    k = g.randint(0, 7 if deep else 5)
    if k == 6: return [value(g, deep - 1) for _ in range(g.randint(0, 4))]
    if k == 7: return {word(g): value(g, deep - 1) for _ in range(g.randint(0, 4))}
    return [None, g.random() < 0.5, g.randint(-10**12, 10**12), g.uniform(-1e9, 1e9), word(g), 0.1 + g.random() * 1e-9][k]
def word(g): return "".join(g.choice("abcXYZ09 _-./\\"\\\\\\n\\u20b9\\u0939\\U0001f4c8") for _ in range(g.randint(0, 8)))
def memory(g): return {word(g): value(g) for _ in range(g.randint(0, 6))}
def bad(g): return g.choice([float("nan"), float("inf"), {1, 2}, b"x", object(), {1: "a"}, 1j, "\\ud800"])
def deep(g, v):
    for _ in range(g.randint(0, 5)): v = [v] if g.random() < 0.5 else {"k": v}
    return v
'''
table("S7-MEM", 1, "strategy_sdk", "strategy_sdk", MEMORY, [
    law("data", "What is saved reads back the same, whatever it is", "m = memory(g); return StrategyState.from_json(StrategyState(m).to_json()).snapshot() == m"),
    law("architect", "Saving what was read gives the same text", "x = StrategyState(memory(g)).to_json(); return StrategyState.from_json(x).to_json() == x"),
    law("architect", "The order things were remembered in does not change the saved text", "m = memory(g); k = list(m); g.shuffle(k); return StrategyState(m).to_json() == StrategyState({x: m[x] for x in k}).to_json()"),
    law("data", "A change to a value after it was given does not reach the memory", "v = [value(g)]; s = StrategyState({'a': v}); x = s.to_json(); v.append(1); return s.to_json() == x"),
    law("data", "A change to a copy taken does not reach the memory", "s = StrategyState({'a': [value(g)]}); x = s.to_json(); s.snapshot()['a'].append(1); return s.to_json() == x"),
    law("security", "What is not plain JSON is refused however deep it hides", "return refused(StrategyState, {'a': deep(g, bad(g))}, kind=StateInvalid)"),
    law("security", "Put into a stored list afterwards, it is refused at the day's end", "s = StrategyState({'a': [value(g)]}); s['a'].append(deep(g, bad(g))); return refused(s.check, kind=StateInvalid)"),
    law("support", "A refused value leaves what was there before", "s = StrategyState({'a': value(g)}); x = s.to_json(); return refused(s.__setitem__, 'a', bad(g), kind=StateInvalid) and s.to_json() == x"),
    law("architect", "It is used like a dict: set, count, delete", "m = memory(g); s = StrategyState(m); s['new'] = 1; n = len(s); del s['new']; return [n, sorted(s), dict(s)] == [len(set(m) | {'new'}), sorted(set(m) - {'new'}), {k: v for k, v in m.items() if k != 'new'}]"),
    law("chaos", "A saved file cut short anywhere is refused, never half read", "x = StrategyState(memory(g) | {'z': 1}).to_json(); return refused(StrategyState.from_json, x[:g.randint(0, len(x) - 1)], kind=StateInvalid)"),
    law("data", "A pair becomes a list at once, as it will read back", "a, b = g.randint(0, 9), g.random(); return StrategyState({'a': (a, (b,))})['a'] == [a, [b]]"),
])
