"""Suite 3, rules: what must hold whatever the numbers are, each tried on some hundreds of random inputs (seeded, so every run asks the
same). The earlier suites asked one question with one answer; a rule finds the input nobody thought of."""
# ruff: noqa: E501 - a row is one rule and its check

from __future__ import annotations

from textwrap import dedent, indent

from tests.campaign.suite_002 import figures, money, orders, prices
from tests.campaign.suite_002.ask import Row, table

# a check gets a random generator and returns nothing while the rule holds, else what broke it
EVERY = '''
import random
def every(check, n):
    for seed in range(n):
        broke = check(random.Random(seed))
        if broke:
            return f"seed {seed}: {broke}"
def near(a, b, rel=1e-9, abs_=1e-9):
    return math.isclose(a, b, rel_tol=rel, abs_tol=abs_)
def days(n, start="2024-01-01"):
    from datetime import date, timedelta
    return [(date.fromisoformat(start) + timedelta(i)).isoformat() for i in range(n)]
'''


def rules(prefix: str, area: str, project: str, prelude: str, angle: str, rows: list[tuple[str, str, str]], tries: int = 300) -> None:
    """(rule, severity, the body of its check)."""
    table(prefix, 1, area, project, prelude + EVERY, [
        Row(angle, title, f"def check(g):\n{indent(dedent(body).strip(), '    ')}\nr = every(check, {tries})", None, severity)
        for title, severity, body in rows])


# --- the portfolio ---------------------------------------------------------------------------------------------------------------
PF = money.PRELUDE + '''
def held(g, n=None):
    return deque(lm.Lot(str(i), g.randint(1, 500), round(g.uniform(5, 5000), 2), round(g.uniform(0, 2), 4), f"2025-01-{i + 1:02d}", "FILL")
                 for i in range(n or g.randint(1, 8)))
def many(q):
    return sum(x.qty for x in q)
def cost(q):
    return sum(x.qty * x.price for x in q)
def paid(q):
    return sum(x.qty * x.cps for x in q)
def out(q, n, price=100.0, cps=0.1):
    return lm.reduce_fifo(q, n, "AAA", "S", price, cps, "2026-06-01")
def rows(g, n):
    return [{"qty": g.randint(1, 900), "price": round(g.uniform(5, 3000), 2), "order_id": g.choice("abc")} for _ in range(n)]
'''
rules("S3-PFR", "portfolio", "portfolio", PF, "architect", [
    ("A sale takes exactly its shares out of the lots", "high", """
        q = held(g); had = many(q); n = g.randint(1, had)
        p = out(q, n)
        return (sum(x.qty for x in p), had - many(q), n) if not sum(x.qty for x in p) == had - many(q) == n else None"""),
    ("A sale's profit is its proceeds less the cost and charges of the shares sold", "high", """
        q = held(g); before = cost(q) + paid(q); n = g.randint(1, many(q))
        got = sum(x.pnl for x in out(q, n, 250.0, 0.3))
        want = n * (250.0 - 0.3) - (before - cost(q) - paid(q))
        return None if near(got, want, abs_=1e-4) else (got, want)"""),
    ("Selling in several steps makes the same profit as selling at once", "high", """
        a = held(g); b = copy.deepcopy(a); n = g.randint(2, 40); n = min(n, many(a))
        whole = sum(x.pnl for x in out(a, n))
        steps = sum(x.pnl for _ in range(n) for x in out(b, 1))
        return None if near(whole, steps, abs_=1e-6) and ls(a) == ls(b) else (whole, steps)"""),
    ("The oldest shares always go first", "high", """
        q = held(g); p = out(q, g.randint(1, many(q)))
        d = [x.buy_day for x in p]
        return None if d == sorted(d) and all(x.acquired >= d[-1] for x in q) else d"""),
    ("A split keeps the holding's total cost and charges", "high", """
        q = held(g); c, f = cost(q), paid(q); k = g.choice([0.1, 0.2, 0.5, 1.5, 2, 5, 10, 5 / 3])
        if many(q) * k < 1: return None
        lm.split(q, k)
        return None if near(cost(q), c, abs_=1e-6) and near(paid(q), f, abs_=1e-6) else (k, cost(q), c)"""),
    ("A split gives the whole shares of the holding and says what fraction is left", "high", """
        q = held(g); k = g.choice([0.1, 0.2, 0.5, 1.5, 2, 5, 10, 5 / 3]); exact = many(q) * k
        left = lm.split(q, k)
        return None if 0 <= left < 1 and near(many(q) + left, exact, abs_=1e-6) else (k, exact, many(q), left)"""),
    ("Two splits in a row equal one split of both", "high", """
        a = held(g); b = copy.deepcopy(a); x, y = g.choice([2, 5, 10]), g.choice([2, 3, 5])
        lm.split(a, x); lm.split(a, y); lm.split(b, x * y)
        same = all(m.qty == n.qty and near(m.price, n.price) for m, n in zip(a, b))
        return None if same else (ls(a), ls(b))"""),
    ("A split undone by the reverse split gives the old lots back", "high", """
        a = held(g); b = copy.deepcopy(a); k = g.choice([2, 4, 5, 10])
        lm.split(a, k); lm.split(a, 1 / k)
        same = len(a) == len(b) and all(m.qty == n.qty and near(m.price, n.price) for m, n in zip(a, b))
        return None if same else (k, ls(a), ls(b))"""),
    ("A split never moves a holding's first day, so long term stays long term", "high", """
        q = held(g); d = {x.lot_id: x.acquired for x in q}
        lm.split(q, g.choice([0.2, 0.5, 2, 5]))
        return None if all(d[x.lot_id] == x.acquired for x in q) else ls(q)"""),
    ("No lot is ever left with no share or less", "high", """
        q = held(g)
        for _ in range(6):
            if not q: break
            if g.random() < 0.5: lm.split(q, g.choice([0.1, 0.3, 2, 1.5]))
            else: out(q, g.randint(1, many(q)))
        return ls(q) if any(x.qty < 1 for x in q) else None"""),
    ("A bonus adds a lot at no cost and leaves the others alone", "high", """
        q = held(g); before = ls(q); n = many(q); k = g.choice([1.1, 1.5, 2, 3, 4 / 3])
        new, left = lm.bonus(q, k, "2026-01-01", "X"); add = new.qty if new else 0
        good = ls(q)[:len(before)] == before and near(add + left, n * (k - 1), abs_=1e-6) and (not new or new.price == new.cps == 0)
        return None if good else (k, n, add, left)"""),
    ("Selling out after splits and bonuses makes the proceeds less the first cost", "high", """
        q = held(g); first = cost(q) + paid(q)
        for _ in range(3):
            k = g.choice([1.5, 2, 5])
            lm.split(q, k) if g.random() < 0.5 else lm.bonus(q, k, "2026-01-01", "X")
        n = many(q); got = sum(x.pnl for x in out(q, n, 90.0, 0.0))
        return None if near(got, n * 90.0 - first, abs_=1e-4) else (got, n * 90.0 - first)"""),
    ("A short closed by a buy makes the sale less the buy, less charges", "high", """
        q = held(g); n = many(q); want = cost(q) - paid(q) - n * (80.0 + 0.2)
        got = sum(x.pnl for x in lm.cover_fifo(q, n, "AAA", "B", 80.0, 0.2, "2026-06-01"))
        return None if near(got, want, abs_=1e-4) else (got, want)"""),
    ("Shares are long term from the day after a full year, on any dates", "high", """
        from datetime import date, timedelta
        a = date(2019, 1, 1) + timedelta(g.randint(0, 2500)); b = a + timedelta(g.choice([364, 365, 366, 367, g.randint(0, 900)]))
        want = (b.year - a.year, b.month, b.day) > (1, a.month, a.day)
        return None if lm.holding_is_long(a.isoformat(), b.isoformat()) == want else (a, b, want)"""),
    ("A larger order never pays less in charges", "medium", """
        a = g.uniform(1, 500000); b = a + g.uniform(0, 500000); c = ch.Charges(C)
        return None if all(c.total(s, a) <= c.total(s, b) + 1e-9 for s in ("BUY", "SELL")) else (a, b)"""),
    ("Splitting one order into two never makes it cheaper", "medium", """
        a, b = g.uniform(1, 90000), g.uniform(1, 90000)
        return None if ch.buy_charges(C, a) + ch.buy_charges(C, b) >= ch.buy_charges(C, a + b) - 1e-9 else (a, b)"""),
    ("A sale pays what a buy pays, less the stamp duty, plus the demat fee", "medium", """
        n = g.uniform(1, 500000)
        want = ch.buy_charges(C, n) - n * C["stampBuyPct"] + 24
        return None if near(ch.sell_charges(C, n), want) else n"""),
    ("Each fill's share of the charges adds up to the day's charges", "high", """
        c = ch.Charges(C); r = rows(g, g.randint(1, 7)); s = g.choice(["BUY", "SELL"])
        return None if near(sum(c.group(s, r)), c.group_total(s, r)) else (s, r)"""),
    ("The order the fills arrive in does not change the day's charges", "high", """
        c = ch.Charges(C); r = rows(g, 6); m = r[:]; g.shuffle(m)
        return None if near(c.group_total("SELL", r), c.group_total("SELL", m)) else r"""),
    ("Fills of one order pay as one order", "high", """
        c = ch.Charges(C); r = [{**x, "order_id": "a"} for x in rows(g, 5)]
        whole = sum(x["qty"] * x["price"] for x in r)
        return None if near(c.group_total("BUY", r), c.total("BUY", whole)) else r"""),
    ("A second sync with more fills keeps the first charges and still adds up", "high", """
        c = ch.Charges(C); r = [{**x, "order_id": "a"} for x in rows(g, 6)]; k = g.randint(1, 5)
        first = c.group("SELL", r[:k]); both = c.group("SELL", r, first + [None] * (6 - k))
        return None if both[:k] == first and near(sum(both), c.group_total("SELL", r)) and min(both) >= 0 else (first, both)"""),
    ("A deposit or withdrawal never changes the return", "high", """
        from portfolio.core.valuation import nav_row
        prev = {"nav": 100000.0, "twr_index": 1.25}; p, c = g.uniform(0, 90000), g.uniform(10000, 90000); f = g.uniform(-9000, 90000)
        a, b = nav_row("2026-01-02", p, c, 0.0, prev)[0], nav_row("2026-01-02", p, c + f, f, prev)[0]
        return None if near(a["twr_index"], b["twr_index"], abs_=2e-10) else (a, b)"""),
    ("Without deposits the return index is the change in value", "high", """
        from portfolio.core.valuation import nav_row
        prev, v = None, 100000.0
        for d in days(60):
            prev = nav_row(d, v * 0.7, v * 0.3, 0.0, prev)[0]; last = v; v *= 1 + g.uniform(-0.04, 0.04)
        return None if near(prev["twr_index"], last / 100000.0, rel=1e-5) else (prev, last)"""),
    ("Cash is the opening cash plus every buy and sale, to the paisa", "high", """
        have, cash, e = 0, 100000.0, []
        for i, d in enumerate(days(30)):
            n, p, c = g.randint(1, 20), round(g.uniform(10, 90), 2), round(g.uniform(0, 30), 2)
            if have >= n and g.random() < 0.5: e.append(sell("AAA", n, p, d, c=c)); have -= n; cash += n * p - c
            else: e.append(buy("AAA", n, p, d, c=c)); have += n; cash -= n * p + c
        b = book(*e)
        return None if near(b.cash, cash, abs_=0.16) and (pos(b) or [0])[0] == have else (b.cash, cash, pos(b), have)"""),
    ("A buy is shared between the two parts without losing a share", "high", """
        n, q = g.randint(1, 100), g.randint(1, 100)
        got = dict(rt.split_buy(book(want("AAA", "BUY", n, "2026-01-02", "2026-01-05", "2026-01-09")), "AAA", "2026-01-05", q, tomorrow))
        return None if sum(got.values()) == q and got.get("strategy", 0) == min(n, q) else (n, q, got)"""),
    ("A sale is shared between the two parts without losing a share", "high", """
        a, b, n = (g.randint(1, 60) for _ in range(3)); q = g.randint(1, a + b)
        k = book(buy("AAA", a, 10.0, "2026-01-01"), buy("AAA", b, 10.0, "2026-01-01", "own"), want("AAA", "SELL", n, "2026-01-02", "2026-01-05", "2026-01-09"))
        got = dict(rt.split_sell(k, "AAA", "2026-01-05", q)[0])
        good = sum(got.values()) == q and got.get("strategy", 0) <= a and got.get("own", 0) <= b
        return None if good else (a, b, n, q, got)"""),
])

# --- the risk manager ------------------------------------------------------------------------------------------------------------
RK = orders.PRELUDE + '''
T = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]
MIN = {"newInr": 25000, "adjustInr": 10000, "newPctOfNav": 0.03, "adjustPctOfNav": 0.015}
def world(g, scale=1, holds=None, **kw):
    """A day of six stocks: some held, each with one order; prices in eighths, so a scale of 4 is exact."""
    px = {t: g.randint(80, 16000) / 8 for t in T}
    nav = g.randint(200000, 3000000)
    hs = [(t, max(1, int(nav * g.uniform(0.01, 0.12) / px[t])), px[t], px[t] * 0.875 if g.random() < 0.8 else None) for t in T if g.random() < (0.5 if holds is None else holds)]
    left = nav - sum(q * p for _, q, p, _ in hs)
    f = dict(nav=nav * scale, cash=left * scale, holdings=[(t, q, p * scale, s and s * scale) for t, q, p, s in hs], closes={t: p * scale for t, p in px.items()},
             adv={t: g.randint(10**5, 10**8) * scale for t in T}, bucket={t: g.choice(["LargeCap", "MidCap", "SmallCap"]) for t in T},
             charges=Rate(0.00125, 0.00125))
    have = {h[0]: h[1] for h in hs}
    o = [S(t, g.randint(1, 2 * have[t]), i) if t in have and g.random() < 0.4 else B(t, g.randint(1, max(1, int(nav * 0.15 / px[t]))), px[t] * scale * g.choice([0.75, 0.875, 0.9375]), i)
         for i, t in enumerate(g.sample(T, len(T)), 1)]
    return o, {**f, **kw}, have
def after(rv, f):
    """What is held, spent and at risk once every order is done."""
    held = {h[0]: h[1] for h in f["holdings"]}; stop = {h[0]: h[3] for h in f["holdings"]}; cash = f["cash"]; risk = 0.0
    for t, q in held.items():
        risk += q * (f["closes"][t] - (stop[t] or 0.0))
    for x in rv.orders:
        p = f["closes"][x.ticker]; n = x.qty * p; sign = 1 if x.side == "BUY" else -1
        risk += sign * x.qty * (p - ((x.stop if sign > 0 else stop[x.ticker]) or 0.0))
        held[x.ticker] = held.get(x.ticker, 0) + sign * x.qty; cash -= sign * n + n * 0.00125
    return held, cash, risk
def bought(rv):
    return [x for x in rv.orders if x.side == "BUY"]
def worth(held, f):
    return sum(q * f["closes"][t] for t, q in held.items())
def series(g, n=60, step=0.03):
    v, s = 100.0, []
    for d in days(n):
        s.append((d, v)); v *= 1 + g.uniform(-step, step)
    return s
CUSHION = Drawdown("cushion", 0.2, 5.0, None, None, None, None)
NAMECAP = {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06}
'''
rules("S3-RKR", "risk", "risk", RK, "market", [
    ("The review never makes a strategy's order larger", "high", """
        o, f, _ = world(g); v = rv(o, **f).verdicts
        return [x for x in v if x.status != "RISK_SELL" and x.qty_out > x.qty_in] or None"""),
    ("No buy takes a stock above the cap of its size group", "high", """
        o, f, _ = world(g); r = rv(o, **f); held = after(r, f)[0]
        return [x for x in bought(r) if held[x.ticker] * f["closes"][x.ticker] > NAMECAP[f["bucket"][x.ticker]] * f["nav"] + 0.01] or None"""),
    ("Whatever is bought, invested stays within the cap", "high", """
        o, f, _ = world(g, adv=dict.fromkeys(T, 1e12)); r = rv(o, {"maxInvestedPct": 0.25}, **f)
        return (worth(after(r, f)[0], f), f["nav"]) if bought(r) and worth(after(r, f)[0], f) > 0.25 * f["nav"] + 0.01 else None"""),
    ("Whatever is bought, the money at risk stays within the cap", "high", """
        o, f, _ = world(g); r = rv(o, {"heatCapPct": 0.05}, **f); risk = after(r, f)[2]
        return (risk, f["nav"]) if bought(r) and risk > 0.05 * f["nav"] + 0.01 else None"""),
    ("Whatever is bought, the cash buffer is left after charges", "high", """
        o, f, _ = world(g, holds=0.9); f["cash"] = g.uniform(0, 0.15) * f["nav"]; r = rv(o, **f)
        return (after(r, f)[1], f["nav"]) if bought(r) and after(r, f)[1] < 0.02 * f["nav"] - 0.01 else None"""),
    ("No buy is larger than its share of the stock's daily trading", "high", """
        o, f, _ = world(g); part = {"LargeCap": 0.01, "MidCap": 0.01, "SmallCap": 0.005}
        return [x for x in bought(rv(o, **f)) if x.qty * f["closes"][x.ticker] > part[f["bucket"][x.ticker]] * f["adv"][x.ticker] + 0.01] or None"""),
    ("No buy is below the smallest order worth its charges", "high", """
        o, f, have = world(g); r = rv(o, **f); held = {**have}
        floor = lambda t: min(10000, 0.015 * f["nav"]) if held.get(t) else min(25000, 0.03 * f["nav"])
        return [x for x in bought(r) if x.qty * f["closes"][x.ticker] < floor(x.ticker) - 0.01] or None"""),
    ("Nothing is sold beyond what is held", "high", """
        o, f, have = world(g, holds=0.9); r = rv(o, {"maxInvestedPct": g.uniform(0.05, 1)}, **f)
        return [x for x in r.orders if x.side == "SELL" and x.qty > have.get(x.ticker, 0)] or None"""),
    ("Each stock gets one order at most", "high", """
        o, f, _ = world(g, holds=0.9); r = rv(o, {"maxInvestedPct": g.uniform(0.05, 1)}, **f); t = [x.ticker for x in r.orders]
        return t if len(t) != len(set(t)) else None"""),
    ("Every order of the strategy gets one verdict", "high", """
        o, f, _ = world(g, holds=0.9); r = rv(o, {"maxInvestedPct": g.uniform(0.05, 1)}, **f)
        mine = sorted((x.ticker, x.side, x.qty_in) for x in r.verdicts if x.status != "RISK_SELL")
        return None if mine == sorted((x.ticker, x.side, x.qty) for x in o) else mine"""),
    ("The orders are exactly the verdicts that let something through", "high", """
        o, f, _ = world(g, holds=0.9); r = rv(o, {"maxInvestedPct": g.uniform(0.05, 1)}, **f)
        a = sorted((x.ticker, x.side, x.qty) for x in r.orders); b = sorted((x.ticker, x.side, x.qty_out) for x in r.verdicts if x.qty_out)
        return None if a == b else (a, b)"""),
    ("Every sale comes before every buy", "high", """
        o, f, _ = world(g); s = [x.side for x in rv(o, **f).orders]
        return None if s == sorted(s, reverse=True) else s"""),
    ("Halted lets nothing through", "high", """
        o, f, _ = world(g, holds=0.9); r = rv(o, {"tradingState": "halted", "maxInvestedPct": 0.1}, **f)
        return r.orders or None"""),
    ("Sells only lets no buy through and every sale", "high", """
        o, f, _ = world(g); a, b = rv(o, {"tradingState": "sellsOnly"}, **f), rv(o, **f)
        sells = lambda r: [(x.ticker, x.qty) for x in r.orders if x.side == "SELL"]
        return None if not bought(a) and sells(a) == sells(b) else (a.orders, b.orders)"""),
    ("The order of the list does not matter when the priorities differ", "high", """
        o, f, _ = world(g); m = o[:]; g.shuffle(m)
        a, b = ([(x.ticker, x.side, x.qty) for x in rv(z, **f).orders] for z in (o, m))
        return None if a == b else (a, b)"""),
    ("Four times the money and the prices gives the same shares", "high", """
        import random
        seed = g.randint(0, 10**6); m = {**MIN, "newInr": 1e12, "adjustInr": 1e12}
        a, b = ([(x.ticker, x.side, x.qty) for x in rv(o, {"minOrder": m}, **f).orders] for o, f, _ in (world(random.Random(seed), k) for k in (1, 4)))
        return None if a == b else (a, b)"""),
    ("A name on the do-not-trade list is never bought", "high", """
        o, f, _ = world(g); no = g.sample(T, 3)
        return [x for x in bought(rv(o, {"doNotTrade": no}, **f)) if x.ticker in no] or None"""),
    ("A held name on an exit list is sold whole", "high", """
        o, f, have = world(g, holds=0.9); bad = g.sample(T, 2); r = rv(o, **f, s=surv({"GSM": bad}, entry=bad))
        sold = {x.ticker: x.qty for x in r.orders if x.side == "SELL"}
        return [(t, have[t], sold.get(t)) for t in bad if t in have and sold.get(t) != have[t]] or None"""),
    ("With an old surveillance list nothing is bought", "high", """
        o, f, _ = world(g)
        return bought(rv(o, **f, s=surv(age=g.choice([4, 9, None])))) or None"""),
    ("The cap cut brings invested down to the cap, or says it did not", "high", """
        _, f, _ = world(g, holds=0.9); cap = g.uniform(0.05, 0.6); r = rv([], {"maxInvestedPct": cap}, **f); left = worth(after(r, f)[0], f)
        said = any(w.startswith("CAP_NOT_REACHED") for w in r.warnings)
        return None if left <= cap * f["nav"] + 0.02 or said else (left, cap * f["nav"])"""),
    ("The cap cut sells no more than it needs: one name in part at most", "high", """
        _, f, have = world(g, holds=0.9); cap = g.uniform(0.05, 0.6); r = rv([], {"maxInvestedPct": cap}, **f); left = worth(after(r, f)[0], f)
        part = [x for x in r.orders if x.qty < have[x.ticker]]; most = max(f["closes"].values())
        return None if len(part) <= 1 and (not r.orders or left > cap * f["nav"] - most - 0.02) else (part, left, cap * f["nav"])"""),
    ("The capital cap bounds what is invested after a buy", "high", """
        o, f, _ = world(g, adv=dict.fromkeys(T, 1e12)); cap = 0.25 * f["nav"]; r = rv(o, {"capitalCapInr": cap}, **f)
        return (worth(after(r, f)[0], f), cap) if bought(r) and worth(after(r, f)[0], f) > cap + 0.01 else None"""),
    ("No more buys than the day's limit", "high", """
        o, f, _ = world(g); n = g.randint(1, 3); r = rv(o, {"maxOrdersPerDay": n}, **f)
        return r.orders if len(bought(r)) > n else None"""),
    ("The room shown before the orders is never less than what they then use", "high", """
        o, f, _ = world(g, holds=0.2); o = [x for x in o if x.side == "BUY"]; r = rv(o, **f)
        spent = sum(x.qty * f["closes"][x.ticker] for x in bought(r)); risk = sum(x.qty * (f["closes"][x.ticker] - x.stop) for x in bought(r))
        return (spent, r.limits) if spent > r.limits.cash_room_inr + 0.01 or risk > r.limits.heat_room_inr + 0.01 and bought(r) else None"""),
    ("The drawdown cap is a share from 0 to 1 on any path", "high", """
        c = [replay_drawdown(CUSHION, s, set()).cap for s in [series(g)]]
        return c if not 0 <= c[0] <= 1 else None"""),
    ("A deeper fall never allows more", "high", """
        a, b = sorted(g.uniform(60, 100) for _ in range(2)); D = days(2)
        x, y = (replay_drawdown(CUSHION, [(D[0], 100.0), (D[1], v)], set()).cap for v in (a, b))
        return (a, x, b, y) if x > y else None"""),
    ("Once the floor is reached the cap stays 0 whatever comes after", "high", """
        s = series(g, 40); D = days(42); t = s + [(D[40], max(v for _, v in s) * 0.79), (D[41], 10000.0)]
        c = replay_drawdown(CUSHION, t, set())
        return None if c.cap == 0 and c.locked else c"""),
    ("Twice the index gives the same drawdown cap", "high", """
        s = series(g)
        a, b = (replay_drawdown(CUSHION, [(d, v * k) for d, v in s], set()) for k in (1, 2))
        return None if (a.cap, a.drawdown if hasattr(a, "drawdown") else 0, a.locked) == (b.cap, b.drawdown if hasattr(b, "drawdown") else 0, b.locked) else (a, b)"""),
    ("The step rule never allows more than the step the fall has reached", "high", """
        s = series(g, 90, 0.05); c = replay_drawdown(STEPS, s, {d for d, _ in s[::5]}); peak = max(v for _, v in s); dd = round(1 - s[-1][1] / peak, 6)
        most = 0.0 if dd >= 0.2001 else 0.5 if dd >= 0.1001 else 1.0
        return (dd, c) if c.cap > most else None"""),
    ("The volatility cap is above 0 and at most 1, and reads its own window only", "high", """
        s = series(g); c = volatility_cap(0.15, 20, s)
        same = volatility_cap(0.15, 20, [(d, v * 3) for d, v in series(g, 39)] + s[39:])
        return None if 0 < c <= 1 and same == c else (c, same)"""),
])

# --- the evaluator ---------------------------------------------------------------------------------------------------------------
EV = figures.PRELUDE + '''
def ret(g, n=None, sd=0.02, drift=0.0005):
    n = n or g.randint(30, 300)
    return pd.Series([g.gauss(drift, sd) for _ in range(n)], index=days(n))
SCHEDULE = CFG["tax"]["schedule"]
def cuts(g, n, sign=0, short=None):
    out = []
    for _ in range(n):
        d = (date(2023, 4, 1) + timedelta(g.randint(0, 1090))).isoformat()
        gain = g.uniform(-300000, 300000) if not sign else sign * g.uniform(1, 300000)
        out.append({"ticker": "AAA", "buy_date": "2020-01-01", "sell_date": d, "qty": 1, "pnl": gain, "long": g.random() < 0.5 if short is None else not short})
    return pd.DataFrame(out)
def owed(p, schedule=SCHEDULE):
    return {y: x["taxInr"] for y, x in T.assess(p, schedule).items()}
def alike(a, b, tol=2e-6):
    return a.keys() == b.keys() and all((a[k] is None) == (b[k] is None) and (a[k] is None or near(a[k], b[k], rel=tol, abs_=tol)) for k in a)
def table_(g, tries=6, n=128):
    return pd.DataFrame({i: [g.gauss(0.0005, 0.01) for _ in range(n)] for i in range(tries)})
'''
rules("S3-EVR", "evaluator", "evaluator", EV, "economist", [
    ("The days' order does not change the total return, the risk or the Sharpe", "high", """
        r = ret(g); m = list(r); g.shuffle(m); a, b = S.perf(r, 0.06), S.perf(pd.Series(m, index=r.index), 0.06)
        k = ("totalReturn", "cagr", "volatility", "sharpe", "sortino", "cvar95")
        return None if alike({x: a[x] for x in k}, {x: b[x] for x in k}) else (a, b)"""),
    ("The largest fall is the worst of every peak and every later low", "high", """
        r = ret(g, 60); v = [1.0]
        for x in r: v.append(v[-1] * (1 + x))
        want = min(b / a - 1 for i, a in enumerate(v) for b in v[i:])
        return None if near(S.perf(r, 0.0)["maxDrawdown"], want, abs_=1e-6) else want"""),
    ("The longest spell under water is the longest gap between two highs", "high", """
        c = pd.Series([round(100 + g.gauss(0, 5)) for _ in range(40)], index=days(40)); best = 0
        for i in range(40):
            if c.iloc[i] < c.iloc[:i + 1].max(): continue
            j = next((j for j in range(i + 1, 40) if c.iloc[j] >= c.iloc[i]), 39)
            if any(c.iloc[k] < c.iloc[i] for k in range(i + 1, j + 1)): best = max(best, j - i)
        return None if S.drawdown_days(c) == best else (S.drawdown_days(c), best, list(c))"""),
    ("With no risk-free rate, twice the bet gives the same Sharpe and Sortino", "high", """
        r = ret(g); a, b = S.perf(r, 0.0), S.perf(r * 2, 0.0)
        return None if near(a["sharpe"], b["sharpe"], abs_=2e-6) and near(a["sortino"], b["sortino"], abs_=2e-6) and near(2 * a["volatility"], b["volatility"], abs_=3e-6) else (a, b)"""),
    ("A higher risk-free rate never makes the Sharpe better", "medium", """
        r = ret(g); a, b = sorted(g.uniform(0, 0.15) for _ in range(2))
        return None if S.perf(r, a)["sharpe"] >= S.perf(r, b)["sharpe"] else (a, b)"""),
    ("A series measured against itself has beta 1, alpha 0 and captures of 1", "high", """
        r = ret(g); v = S.versus(r, r, 0.06)
        return None if alike(v, {"beta": 1.0, "alphaAnnual": 0.0, "upCapture": 1.0, "downCapture": 1.0}) else v"""),
    ("A series that is k times the market plus c a day has beta k and alpha 252 c", "high", """
        b = ret(g); k, c = g.uniform(-1, 2), g.uniform(-0.001, 0.001); v = S.versus(b * k + c, b, 0.0)
        return None if near(v["beta"], k, abs_=2e-6) and near(v["alphaAnnual"], 252 * c, abs_=2e-6) else (k, c, v)"""),
    ("Two halves of a period compound to the whole", "medium", """
        r = ret(g); n = g.randint(1, len(r) - 1); a, b, w = S.compound(r.iloc[:n]), S.compound(r.iloc[n:]), S.compound(r)
        return None if near((1 + a) * (1 + b) - 1, w, abs_=1e-4) else (a, b, w)"""),
    ("Starting with ten times the money changes no figure of the curve", "high", """
        c = 1000 * (1 + ret(g, 120)).cumprod(); a, b = (M.metrics(c * k, None, 0.06, None) for k in (1, 10))
        k = [x for x in a if isinstance(a[x], float)]
        return None if k and alike({x: a[x] for x in k}, {x: b[x] for x in k}) else (a, b)"""),
    ("TradingView's ratios do not depend on the money either", "medium", """
        c = 1000 * (1 + ret(g, 200)).cumprod(); a, b = M.tv_ratios(c), M.tv_ratios(c * 7)
        return None if alike(a, b) else (a, b)"""),
    ("The yearly rate of money with deposits is the rate it grew at", "high", """
        r = g.uniform(-0.3, 0.8); d = days(1200); at = sorted(g.sample(range(1, 1100), 4)); f = [(d[0], -1000.0)] + [(d[i], -g.uniform(-100, 500)) for i in at]
        end = sum(-a * (1 + r) ** ((1199 - d.index(x)) / 365) for x, a in f); got = S.xirr(f + [(d[1199], end)])
        return None if near(got, r, abs_=1e-6) else (got, r)"""),
    ("Tax is never below zero", "high", """
        t = owed(cuts(g, 12))
        return t if any(v < 0 for v in t.values()) else None"""),
    ("Only losses: no tax", "high", """
        t = owed(cuts(g, 8, sign=-1))
        return t if any(t.values()) else None"""),
    ("Tax is never above the highest rate on all the gains", "high", """
        p = cuts(g, 12); up = sum(x for x in p.pnl if x > 0); top = max(max(r["stcgPct"], r["ltcgPct"]) * (1 + r["cessPct"]) for r in SCHEDULE)
        return None if sum(owed(p).values()) <= up * top + 0.05 else owed(p)"""),
    ("The order the sales are listed in does not change the tax", "high", """
        p = cuts(g, 12); m = p.sample(frac=1, random_state=g.randint(0, 9999)).reset_index(drop=True)
        return None if alike(owed(p), owed(m), 0.02) else (owed(p), owed(m))"""),
    ("One sale booked in two pieces pays the same tax", "high", """
        p = cuts(g, 6); k = g.uniform(0.1, 0.9); q = pd.concat([p.assign(pnl=p.pnl * k), p.assign(pnl=p.pnl * (1 - k))], ignore_index=True)
        return None if alike(owed(p), owed(q), 0.02) else (owed(p), owed(q))"""),
    ("One more short-term gain never lowers a year's tax", "high", """
        p = cuts(g, 8); q = pd.concat([p, cuts(g, 1, sign=1, short=True)], ignore_index=True); a, b = owed(p), owed(q)
        return None if all(b[y] >= a[y] - 0.02 for y in a) else (a, b)"""),
    ("Ten times the gains and the exemption is ten times the tax", "high", """
        p = cuts(g, 8); s = [{**r, "ltcgExemptionInr": r["ltcgExemptionInr"] * 10} for r in SCHEDULE]; a, b = owed(p), owed(p.assign(pnl=p.pnl * 10), s)
        return None if all(near(a[y] * 10, b[y], abs_=0.2) for y in a) else (a, b)"""),
    ("The after-tax curve ends at the value less every year's tax", "high", """
        p = cuts(g, 8); t = T.assess(p, SCHEDULE); n = pd.DataFrame({"date": days(1200, "2023-04-01"), "nav": 1e7})
        got = 1e7 - T.post_tax_curve(n, t).iloc[-1]; want = sum(x["taxInr"] for x in t.values())
        return None if near(got, want, abs_=0.01) else (got, want)"""),
    ("A financial year runs from 1 April to 31 March, on any day", "high", """
        d = date(2000, 1, 1) + timedelta(g.randint(0, 15000)); y = d.year if d >= date(d.year, 4, 1) else d.year - 1
        return None if T.fy(d.isoformat()) == f"{y}-{str(y + 1)[2:]}" else d"""),
    ("The overfitting share is from 0 to 1 and does not depend on the tries' order", "high", """
        m = table_(g); k = list(m); g.shuffle(k); a, b = O.pbo(m, 8), O.pbo(m[k], 8)
        return None if a == b and 0 <= a <= 1 else (a, b)"""),
    ("A try with twice the bet counts as the same try", "medium", """
        m = table_(g); a, b = O.pbo(m, 8), O.pbo(m * [g.choice([1, 2, 4]) for _ in m], 8)
        return None if a == b else (a, b)"""),
    ("A try that is far better every day is not overfitting", "high", """
        m = table_(g); m[2] = m[2] / 10 + 0.05
        return O.pbo(m, 8) or None"""),
    ("More tries never make the best one look better", "high", """
        r = ret(g, 250); s = [g.gauss(0.03, 0.05) for _ in range(10)]; a, b = sorted(g.randint(1, 500) for _ in range(2)); x, y = O.deflated_sharpe(r, s, a), O.deflated_sharpe(r, s, b)
        return None if 0 <= y <= x + 1e-12 <= 1 + 1e-9 else (a, x, b, y)"""),
    ("A looser tolerance never shrinks the plateau", "medium", """
        v = [g.uniform(0, 1) for _ in range(8)]; a, b = sorted(g.uniform(0, 0.5) for _ in range(2)); x, y = O.plateau(0.9, v, a), O.plateau(0.9, v, b)
        return None if 0 <= x <= y <= 1 else (x, y)"""),
    ("The same return every day is kept whole out of sample", "medium", """
        k = O.retention(pd.Series([g.uniform(0.0001, 0.002)] * g.randint(1520, 2600)), g.randint(0, 5))
        return None if near(k, 1.0, rel=1e-6) else k"""),
], tries=100)

# --- market data -----------------------------------------------------------------------------------------------------------------
MD = prices.PRELUDE + '''
from datetime import timedelta
def tape(g, n=30, lo=50):
    d = daily(n); c = [100.0]
    for _ in range(n - 1): c.append(max(lo, c[-1] * (1 + g.uniform(-0.05, 0.05))))
    return d, np.array(c)
def some(g, d, kinds=("split", "bonus", "dividend"), n=4):
    return [act(k, x, g.choice([1.5, 2, 5, 0.5]) if k != "dividend" else round(g.uniform(0.5, 9), 2)) for x in g.sample(d, n) for k in [g.choice(kinds)]]
def table_of(g, n=30):
    c = {f"S{i:02d}": float(g.randint(1, 60) * 10) for i in range(n)}
    return list(c.items())
def rules_of(g):
    a, b = sorted(g.sample(range(50, 500, 50), 2))
    return {"minInceptionDays": 0, "capBuckets": [{"name": "Large", "minMarketCap": b, "topN": g.randint(1, 9)}, {"name": "Small", "minMarketCap": a, "topN": g.randint(1, 9)}]}
def groups(rows, r):
    return un.live_buckets(*caps(rows), "2026-01-01", r)
def holidays(g):
    d = [(date(2026, 1, 1) + timedelta(i)).isoformat() for i in range(400)]
    return Calendar({x: g.choice(["holiday", "holiday", "special"]) for x in g.sample(d, 40)})
def someday(g):
    return date(2026, 1, 10) + timedelta(g.randint(0, 330))
'''
rules("S3-MDR", "marketdata", "marketdata", MD, "market", [
    ("The newest price is never changed by an adjustment", "high", """
        d, c = tape(g); f = ad.factors(d, c, some(g, d), "total")
        return None if f[-1] == 1.0 and (f > 0).all() else f.tolist()"""),
    ("The order the corporate actions are listed in does not matter", "high", """
        d, c = tape(g); a = some(g, d); m = a[:]; g.shuffle(m)
        return None if np.allclose(ad.factors(d, c, a, "total"), ad.factors(d, c, m, "total"), rtol=1e-12) else a"""),
    ("Each day's factor is one over every later split", "high", """
        d, c = tape(g); a = some(g, d, ("split", "bonus")); f = ad.factors(d, c, a, "splits")
        want = [math.prod(1 / x.ratio for x in a if x.ex_date > day) for day in d]
        return None if np.allclose(f, want, rtol=1e-12) else a"""),
    ("On an ex-date the adjusted return is the price over yesterday's less the dividend", "high", """
        d, c = tape(g); i = g.randint(1, 29); v = round(g.uniform(0.5, 9), 2); p = c * ad.factors(d, c, [act("dividend", d[i], v)], "total")
        return None if near(p[i] / p[i - 1], c[i] / (c[i - 1] - v)) else (i, v)"""),
    ("On every other day the adjusted return is the return on the screen", "high", """
        d, c = tape(g); a = some(g, d); p = c * ad.factors(d, c, a, "total"); ex = {x.ex_date for x in a}
        bad = [d[i] for i in range(1, 30) if d[i] not in ex and not near(p[i] / p[i - 1], c[i] / c[i - 1])]
        return bad or None"""),
    ("A dividend leaves the split-only prices alone", "high", """
        d, c = tape(g); a = some(g, d)
        return None if (ad.factors(d, c, a, "splits") == ad.factors(d, c, [x for x in a if x.kind != "dividend"], "splits")).all() else a"""),
    ("An action after the last day or on the first changes nothing yet", "high", """
        d, c = tape(g); a = [act("split", "2030-01-01", 5), act("dividend", "2030-01-01", 5.0), act("split", d[0], 2)]
        return None if (ad.factors(d, c, a, "total") == 1).all() else "changed" """),
    ("A new day without an action changes no old adjusted price", "high", """
        d, c = tape(g); a = some(g, d[:29])
        return None if (ad.factors(d[:29], c[:29], a, "total") == ad.factors(d, c, a, "total")[:29]).all() else a"""),
    ("Price times volume is the same before and after a split adjustment", "high", """
        d, c = tape(g); b = bars([(x, float(y), g.randint(1, 10**6)) for x, y in zip(d, c)]); o = ad.adjust_frame(b, some(g, d, ("split", "bonus")), "splits")
        return None if np.allclose(b.close * b.volume, o.close * o.volume, rtol=1e-9) else "differs" """),
    ("The adjusted previous close is the adjusted close of the day before", "high", """
        d, c = tape(g); o = ad.adjust_frame(bars([(x, float(y), 1000, float(y)) for x, y in zip(d, c)]), some(g, d), "total")
        return None if (o.prev_close.to_numpy(float)[1:] == o.close.to_numpy(float)[:-1]).all() else "differs" """),
    ("Raw prices stay as stored", "high", """
        d, c = tape(g); b = bars([(x, float(y)) for x, y in zip(d, c)])
        return None if ad.adjust_frame(b, some(g, d), "raw").equals(b) else "changed" """),
    ("The size groups are what a plain sort gives", "high", """
        t, r = table_of(g), rules_of(g); L, M_ = r["capBuckets"]; s = sorted(t, key=lambda x: (-x[1], x[0]))
        want = {"Large": [k for k, v in s if v >= L["minMarketCap"]][:L["topN"]], "Small": [k for k, v in s if M_["minMarketCap"] <= v < L["minMarketCap"]][:M_["topN"]]}
        return None if groups(t, r) == want else (groups(t, r), want)"""),
    ("The order of the market-cap list does not change the size groups", "high", """
        t, r = table_of(g), rules_of(g); m = t[:]; g.shuffle(m)
        return None if groups(t, r) == groups(m, r) else t"""),
    ("Room for one more in a group removes nobody", "high", """
        t, r = table_of(g), rules_of(g); a = groups(t, r); r["capBuckets"][0]["topN"] += 1; b = groups(t, r)
        return None if b["Large"][:len(a["Large"])] == a["Large"] and b["Small"] == a["Small"] else (a, b)"""),
    ("The groups in reverse order in the settings are the same groups", "high", """
        t, r = table_of(g), rules_of(g); a = groups(t, r); r["capBuckets"].reverse()
        return None if groups(t, r) == a else (a, groups(t, r))"""),
    ("The traded-value median is the plain median of the last days", "high", """
        p = pd.DataFrame({s: [g.choice([None, float(g.randint(1, 99))]) for _ in range(20)] for s in "ABC"}, index=daily(20), dtype="float32"); i = g.randint(0, 19); w = g.randint(1, 10)
        got = un.trailing_median(p, [p.index[i]], w, 3).iloc[0]; cut = p.iloc[max(0, i + 1 - w):i + 1]
        bad = [s for s in "ABC" for x in [cut[s].dropna()] if not (math.isnan(got[s]) if len(x) < 3 else near(got[s], x.median(), rel=1e-6))]
        return bad or None"""),
    ("The traded-value median never looks ahead", "high", """
        p = pd.DataFrame({s: [float(g.randint(1, 99)) for _ in range(20)] for s in "ABC"}, index=daily(20), dtype="float32"); i = g.randint(5, 18); q = p.copy(); q.iloc[i + 1:] = 1e6
        a, b = (un.trailing_median(x, [p.index[i]], 5, 3) for x in (p, q))
        return None if a.equals(b) else i"""),
    ("Three sessions on and two more is five sessions on", "high", """
        c, d = holidays(g), someday(g); a, b = g.randint(0, 9), g.randint(0, 9)
        return None if c.add_sessions(c.add_sessions(d, a), b) == c.add_sessions(d, a + b) else (d, a, b)"""),
    ("The sessions between two days are counted once each", "high", """
        c, d = holidays(g), someday(g); n = g.randint(1, 30); e = c.add_sessions(d, n); s = c.sessions_between(d.isoformat(), e.isoformat())
        return None if len(s) == n == len(set(s)) and s == sorted(s) and s[-1] == e.isoformat() else (d, n, s)"""),
    ("An order is placed on a weekday the exchange is open, after its signal, with no such day skipped", "high", """
        c, d = holidays(g), someday(g); e = c.execution_date(d); between = [d + timedelta(i) for i in range(1, (e - d).days)]
        return None if e > d and e.weekday() < 5 and c.is_trading_day(e) and not any(x.weekday() < 5 and c.is_trading_day(x) for x in between) else (d, e)"""),
    ("The weekly signal day is in its own week and is its last open weekday", "high", """
        c, d = holidays(g), someday(g); x = c.live_rebalance_date(d); mon = d - timedelta(d.weekday()); open_ = [mon + timedelta(i) for i in range(5) if c.is_trading_day(mon + timedelta(i))]
        return None if x == (open_[-1] if open_ else None) else (d, x)"""),
    ("A month has exactly one monthly signal day", "high", """
        c = holidays(g); m = g.randint(1, 11); x = sorted({c.live_rebalance_date(date(2026, m, 1) + timedelta(i)) for i in range(31)} - {None})
        hit = [y for y in x if y.month == m and c.scheduled(y, "monthly")]
        return None if len(hit) == 1 and hit[0] == max(y for y in x if y.month == m) else (m, hit)"""),
    ("The last finished session is never in the future, and today's only after the hour", "high", """
        c, d = holidays(g), someday(g); h = g.randint(0, 23); x = c.last_final_session(datetime(d.year, d.month, d.day, h, 30, tzinfo=IST), "20:00")
        return None if c.is_trading_day(x) and (x < d or (x == d and h >= 20)) and not (h >= 20 and c.is_trading_day(d) and x != d) else (d, h, x)"""),
    ("The clock's time zone does not change which session is finished", "high", """
        c, d = holidays(g), someday(g); t = datetime(d.year, d.month, d.day, g.randint(0, 23), g.randint(0, 59), tzinfo=IST)
        return None if c.last_final_session(t) == c.last_final_session(t.astimezone(timezone.utc)) else t"""),
    ("The backtest's weekly days are the live ones", "high", """
        c, d = holidays(g), someday(g); n = pd.DatetimeIndex([pd.Timestamp(x) for x in c.days(d - timedelta(d.weekday()), d - timedelta(d.weekday()) + timedelta(41))])
        got = [x.date() for x in rebalance_dates(n)]; want = [x for i in range(6) for x in [c.live_rebalance_date(d + timedelta(7 * i))] if x]
        return None if got == want else (got, want)"""),
], tries=200)

# --- the strategy SDK ------------------------------------------------------------------------------------------------------------
SDK = '''
import json, sys
import numpy as np, pandas as pd
from strategy_sdk.core import ranking as rk, scores as sc, signals as sg
from strategy_sdk.core.errors import SettingsInvalid
from strategy_sdk.core.params import Param, Settings
from strategy_sdk.core.types import Universe
def field(g, n=24):
    t = [f"S{i:02d}" for i in range(n)]
    return pd.Series({x: float(g.randint(-9, 9)) for x in t}), Universe({x: g.choice(["LargeCap", "SmallCap"]) for x in t})
def state(x):
    return {r.ticker: (r.rank, r.status) for r in x.rows}
def panel(g, n=40):
    return pd.DataFrame({s: np.cumprod([100.0] + [1 + g.uniform(-0.05, 0.05) for _ in range(n - 1)]) for s in "ABCDE"}, index=days(n))
def candles(g, n=60):
    c = pd.Series(np.cumprod([100.0] + [1 + g.uniform(-0.04, 0.04) for _ in range(n - 1)]), index=days(n))
    return c * (1 + g.uniform(0, 0.03)), c * (1 - g.uniform(0, 0.03)), c
def refused(p, v):
    try: p.check("x", v)
    except SettingsInvalid: return True
    return False
'''
rules("S3-SDR", "strategy", "strategy_sdk", SDK, "market", [
    ("No group ever holds more than its places when nothing is kept in reserve", "high", """
        s, u = field(g); n = g.randint(0, 9); held = g.sample(list(s.index), 8); p = rk.top_n(s, u, n, held=held).picked()
        k = {x: sum(r.group == x for r in p) for x in ("LargeCap", "SmallCap")}
        return k if max(k.values()) > n else None"""),
    ("The order the stocks arrive in changes no rank and no pick", "high", """
        s, u = field(g); held = g.sample(list(s.index), 6); m = list(s.index); g.shuffle(m)
        a, b = (state(rk.top_n(x, u, 4, 7, held)) for x in (s, s[m]))
        return None if a == b else (a, b)"""),
    ("Another scale of the score gives the same picks", "high", """
        s, u = field(g); held = g.sample(list(s.index), 6); a, b = (state(rk.top_n(x, u, 4, 7, held)) for x in (s, s * 3 + 100))
        return None if a == b else (a, b)"""),
    ("A held stock stays while it ranks within the reserve, and only then", "high", """
        s, u = field(g); held = g.sample(list(s.index), 8); bad = [r for r in rk.top_n(s, u, 3, 6, held).rows if r.ticker in held and (r.status == "kept") != (r.rank <= 6)]
        return bad or None"""),
    ("No new stock is picked past a better one that is not held", "high", """
        s, u = field(g); held = g.sample(list(s.index), 6); x = [r for r in rk.top_n(s, u, 4, 7, held).rows if r.ticker not in held]
        bad = [(a.ticker, b.ticker) for a in x for b in x if a.group == b.group and a.rank < b.rank and a.status == "out" and b.status == "new"]
        return bad or None"""),
    ("Equal weights add up to the share to invest", "high", """
        s, u = field(g); t = g.uniform(0, 1); w = [x.weight for x in rk.equal_weight(rk.top_n(s, u, g.randint(1, 9)), t).items]
        return None if near(sum(w), t) and max(w) - min(w) < 1e-12 else w"""),
    ("The groups' weights never add up to more than the share to invest", "high", """
        s, u = field(g); a = g.uniform(0.05, 0.9); sh = {"LargeCap": a, "SmallCap": g.uniform(0.01, 1 - a)}; t = g.uniform(0, 1); r = rk.top_n(s, u, {"LargeCap": g.randint(0, 5), "SmallCap": g.randint(0, 5)})
        w = [sum(x.weight for x in rk.group_weights(r, sh, t, how).items) for how in ("cash", "spread")]; full = t * sum(sh.values())
        return None if w[0] <= full + 1e-9 and (not r.picked() or near(w[1], full)) else (w, full)"""),
    ("Momentum over two stretches compounds to momentum over both", "high", """
        p = panel(g); a, b = g.randint(1, 15), g.randint(1, 15); x = (1 + sc.momentum(p, a)) * (1 + sc.momentum(p, b, skip=a)) - 1
        return None if np.allclose(x, sc.momentum(p, a + b), rtol=1e-9) else (a, b)"""),
    ("Momentum, risk, fall and hit rate do not depend on the price level", "high", """
        p = panel(g); q = p * g.uniform(0.01, 90); k = [np.allclose(f(p), f(q), rtol=1e-7) for f in (lambda x: sc.momentum(x, 20, 5), lambda x: sc.volatility(x, 20), lambda x: sc.drawdown(x, 20), lambda x: sc.hit_rate(x, 20))]
        return None if all(k) else k"""),
    ("A fall from the high is 0 or below, and a hit rate is a share", "high", """
        p = panel(g); a, b = sc.drawdown(p, 20), sc.hit_rate(p, 20)
        return None if a.between(-1, 0).all() and b.between(0, 1).all() else (list(a), list(b))"""),
    ("A price missing in the window gives no score, not a wrong one", "high", """
        p = panel(g); p.iloc[-g.randint(1, 20), 0] = np.nan
        k = [f["A"] for f in (sc.volatility(p, 20), sc.moving_average(p, 20), sc.drawdown(p, 20), sc.hit_rate(p, 20))]
        return None if all(math.isnan(x) for x in k) else k"""),
    ("A price older than the window changes no score", "high", """
        p = panel(g); q = p.copy(); q.iloc[:15] = 1.0
        k = [f(p).equals(f(q)) for f in (lambda x: sc.momentum(x, 20), lambda x: sc.volatility(x, 20), lambda x: sc.moving_average(x, 20), lambda x: sc.drawdown(x, 20))]
        return None if all(k) else k"""),
    ("A trailing stop never falls", "high", """
        h, l, c = candles(g); s = sg.trailing_stop(h, l, c, days(60)[g.randint(0, 40)], g.uniform(1, 5), 14, 0.05, 0.2).stop
        return None if (np.diff(s) >= 0).all() else s.tolist()"""),
    ("A trailing stop keeps within its widest and tightest distance of the high", "high", """
        h, l, c = candles(g); s = sg.trailing_stop(h, l, c, days(60)[g.randint(0, 40)], g.uniform(1, 5), 14, 0.05, 0.2)
        return None if (s.stop >= s.hwm * 0.8 - 1e-9).all() and (s.stop <= s.hwm * 0.95 + 1e-9).all() else s.stop.tolist()"""),
    ("Tomorrow's prices never move today's stop", "high", """
        h, l, c = candles(g); n = g.randint(30, 59); a, b = (sg.trailing_stop(h[:k], l[:k], c[:k], days(60)[20], 3.0, 14, 0.05, 0.2).stop for k in (n, 60))
        return None if (a == b[:len(a)]).all() else n"""),
    ("A split moves the stop with the price", "high", """
        h, l, c = candles(g); a, b = (sg.trailing_stop(h * k, l * k, c * k, days(60)[20], 3.0, 14, 0.05, 0.2).stop for k in (1.0, 0.2))
        return None if np.allclose(a * 0.2, b, rtol=1e-9) else "differs" """),
    ("Every value on a setting's grid is accepted, and as itself", "high", """
        lo = g.randint(0, 20) / 100; st = g.choice([0.01, 0.05, 0.1, 0.25]); p = Param.float(lo, round(lo + st * g.randint(1, 30), 10), default=lo, step=st); q = Param.int(2, 2 + 3 * g.randint(1, 9), default=2, step=3)
        bad = [v for z in (p, q) for v in z.grid() if z.check("x", v) != v]
        return bad or None"""),
    ("A value between two steps of the grid is refused", "high", """
        lo = g.randint(0, 20) / 100; st = g.choice([0.01, 0.05, 0.1, 0.25]); n = g.randint(1, 30); p = Param.float(lo, round(lo + st * n, 10), default=lo, step=st); v = lo + st * (g.randrange(n) + g.uniform(0.2, 0.8))
        return None if refused(p, v) else (lo, st, v)"""),
], tries=200)

# --- the search space ------------------------------------------------------------------------------------------------------------
HP = '''
import json, sys
from itertools import product
from hpo.core import space as sp
def space(g):
    a = sp.IntParam("a", 0, 2 * g.randint(1, 5), 2); b = sp.FloatParam("b", 0.1, round(0.1 + 0.05 * g.randint(1, 6), 10), 0.05); c = sp.Choice("c", ("x", "y", "z")); n = sp.IntParam("n", 1, g.randint(2, 5))
    return sp.SearchSpace((a, b, c, n), (sp.LinearConstraint({"a": 1, "n": -1}, None, g.randint(0, 6)),))
def points(s):
    a, b, c, n = s.params
    v = product(range(a.low, a.high + 1, a.step), [round(b.low + i * b.step, 10) for i in range(round((b.high - b.low) / b.step) + 1)], c.choices, range(n.low, n.high + 1))
    return [p for x in v for p in [dict(zip("abcn", x))] if s.contains(p)]
def no(f):
    try: f()
    except sp.SpaceError: return True
    return False
NAN = float("nan")
'''
rules("S3-HPR", "hpo", "hpo", HP, "architect", [
    ("Every neighbour of a try is itself a try of the space, one setting away", "high", """
        s = space(g); p = g.choice(points(s)); bad = [q for q in s.neighbours(p) if not s.contains(q) or sum(p[k] != q[k] for k in p) != 1]
        return bad or None"""),
    ("If one try is a neighbour of another, the other is a neighbour of it", "high", """
        s = space(g); p = g.choice(points(s)); bad = [q for q in s.neighbours(p) if p not in s.neighbours(q)]
        return (p, bad) if bad else None"""),
    ("A setting has at most two neighbours", "medium", """
        s = space(g); p = g.choice(points(s)); n = s.neighbours(p)
        return n if any(sum(q[k] != p[k] for q in n) > 2 for k in p) else None"""),
    ("Step by step from the low end every decimal value is reached, without drift", "high", """
        k = g.randint(1, 200); st = g.choice([0.01, 0.05, 0.1, 0.025]); p = sp.FloatParam("b", 0.1, round(0.1 + k * st, 10), st); v, n = 0.1, 0
        while (up := [x for x in p.neighbours(v) if x > v]): v, n = up[0], n + 1
        return None if n == k and near(v, p.high) else (n, k, v)"""),
    ("A narrower space holds only tries of the wider one", "high", """
        s = space(g); a = s.params[0]; lo = g.randrange(a.low, a.high + 1, 2); hi = g.randrange(lo, a.high + 1, 2); t = s.narrow({"a": {"low": lo, "high": hi}})
        return None if points(t) == [p for p in points(s) if lo <= p["a"] <= hi] else (lo, hi)"""),
    ("Narrowing to the same limits changes nothing", "medium", """
        s = space(g)
        return None if s.narrow({p.name: {"low": p.low, "high": p.high} for p in s.params if p.name != "c"}) == s else s"""),
    ("A study of fewer settings stays within the limits that tie them to the fixed ones", "high", """
        s = space(g); f = g.choice(points(s)); t = s.subset(["b", "a", "c"], {"n": f["n"]})
        bad = [a for a in range(0, s.params[0].high + 1, 2) if t.contains({"a": a, "b": f["b"], "c": f["c"]}) != s.contains({**f, "a": a})]
        return bad or None"""),
    ("A range upside down, NaN or true for a limit is refused", "high", """
        s = space(g); hi = s.params[0].high; bad = [o for o in ({"low": hi, "high": 0}, {"low": NAN}, {"low": True}, {"high": hi + 2}, {"low": 1}, {"step": 2}) if not no(lambda: s.narrow({"a": o}))]
        return bad or None"""),
], tries=200)
