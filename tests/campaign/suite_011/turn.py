"""The turn of the year and of the tax year: the record lived across it with the real daily sync, the tax of both years worked out by hand,
the calendar where years meet, and next year's holidays that are late or missing."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law
from tests.campaign.suite_009.days import WORLD

ACROSS = WORLD + '''
def across(g, start, story, look, days=6):
    """A story that begins on `start`, with quiet days at its end."""
    w = World(g); w.d = date.fromisoformat(start)
    try:
        w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200); w.sync(); w.night()
        for i in range(days): story(w, i); w.night()
        w.rest(); return look(w)
    finally: w.close()
def end(w): return [shares(w), w.env.store.verify().ok, paid(w)[0], sorted({r.status() for r in w.reports[-4:]})], [(w.qty, w.qty), True, paid(w)[1], ["ok"]]
'''
TURNS = {"2026-12-28": "New Year 2027", "2027-03-29": "1 April 2027", "2027-12-29": "New Year 2028, a Saturday", "2028-02-25": "29 February 2028", "2028-03-29": "1 April 2028"}
LIVES = {"plain": "buys and sells", "mixed": "trades of both parts", "reopened": "a restart every night", "torn": "syncs that stop half way", "no_trades": "days without a trade book",
         "one('Split', ratio=two)": "a split", "one('Bonus', ratio=up, told=lag)": "a bonus heard of late", "one('Dividend', perShare=2.5, told=lag)": "a dividend heard of late"}
few = lambda *a, n=2, **k: law(*a, n=n, **k)
once = lambda *a, **k: law(*a, n=1, **k)
table("S11-TRN", 1, "portfolio", "portfolio", ACROSS, [
    few("market", f"The record lived over {turn} with {name}: the broker's shares, every dividend, and it verifies", f"return across(g, {day!r}, {story}, end)") for day, turn in TURNS.items() for story, name in LIVES.items()])

TAX = HOLD + '''
from datetime import date, timedelta
import pandas as pd
from evaluator import api
CFG = api.settings({}); RATES = CFG["tax"]["schedule"]
def d(s, n=0): return (date.fromisoformat(s) + timedelta(days=n)).isoformat()
def year_later(x):
    a = date.fromisoformat(x); return date(a.year + 1, a.month, 28 if (a.month, a.day) == (2, 29) else a.day)
def long(b, s): return date.fromisoformat(s) > year_later(b)
def rate(day): return [r for r in RATES if r["from"] <= day][-1]
def journal(rows):
    return pd.DataFrame([dict(trade_id=f"t{i}", ticker="AAA", entry_date=b, exit_date=s, qty=10, entry_price=1000.0, exit_price=1000.0 + p / 10, net_pl=float(p), source="FILLS") for i, (b, s, p) in enumerate(rows)],
                        columns=["trade_id", "ticker", "entry_date", "exit_date", "qty", "entry_price", "exit_price", "net_pl", "source"])
def told(rows, asof, held=()): return api.tax_estimate(journal(rows), pd.DataFrame({"date": [asof], "nav": [1e6]}), list(held), asof, stt_pct=0.0, cfg=CFG)
def by_hand(rows, y):
    """One tax year's tax, worked out again from the rules: sales from 1 April y to 31 March y + 1, one rate row in the whole year."""
    mine = [r for r in rows if f"{y}-04-01" <= r[1] <= f"{y + 1}-03-31"]; last = rate(f"{y + 1}-03-31")
    st, lt = (sum(p for b, s, p in mine if long(b, s) is k) for k in (False, True))
    if st < 0 < lt: lt, st = max(lt + st, 0), 0
    tax = max(st, 0) * last["stcgPct"] + max(max(lt, 0) - last["ltcgExemptionInr"], 0) * last["ltcgPct"]; return round(tax * (1 + last["cessPct"]), 2)
def name(y): return f"{y}-{(y + 1) % 100:02d}"
def sales(g, y, n=14):
    """Random sales in the two tax years that meet on 1 April y + 1, most of them close to it."""
    turn, out = f"{y + 1}-04-01", []
    for _ in range(n): s = d(turn, g.choice([-1, 0, g.randint(-300, 300), g.randint(-9, 9)])); out.append((d(s, -g.choice([364, 365, 366, 367, g.randint(1, 900)])), s, g.randint(-90000, 400000)))
    return out
'''
YEARS = (2009, 2014, 2018, 2019, 2022, 2025, 2026, 2027, 2028)  # both tax years that meet have one rate row each
rows = [few("market", f"Sales around 1 April {y + 1}: each tax year's estimate is the one worked out by hand", f"s = sales(g, {y}); t = told(s, '{y + 2}-03-31'); return [t[name({y})]['estimatedTaxInr'], t[name({y + 1})]['estimatedTaxInr']], [by_hand(s, {y}), by_hand(s, {y + 1})]", n=40) for y in YEARS]
rows += [
    once("market", "The same gain sold on 31 March and on 1 April is taxed once in each year, and each has its own exemption", "s = [('2024-09-02', '2027-03-31', 125000), ('2024-09-02', '2027-04-01', 125000)]; t = told(s, '2027-04-01'); return [t[k]['estimatedTaxInr'] for k in ('2026-27', '2027-28')], [0.0, 0.0]"),
    once("market", "A loss of 31 March does not lower the tax of 1 April's gain", "s = [('2026-09-02', '2027-03-31', -50000), ('2026-09-02', '2027-04-01', 50000)]; t = told(s, '2027-04-01'); return [t[k]['estimatedTaxInr'] for k in ('2026-27', '2027-28')], [0.0, 10400.0]"),
    once("market", "On 1 April the estimate opens the new tax year empty and keeps the old one as it was", "s = [('2026-09-02', '2027-03-30', 50000)]; a, b = told(s, '2027-03-31'), told(s, '2027-04-01'); return sorted(a) == ['2026-27'] and sorted(b) == ['2026-27', '2027-28'] and a['2026-27']['estimatedTaxInr'] == b['2026-27']['estimatedTaxInr'] == 10400.0 and b['2027-28']['estimatedTaxInr'] == 0"),
    once("market", "On 1 January nothing changes: the tax year goes on", "s = [('2026-09-02', '2026-12-31', 50000), ('2026-09-02', '2027-01-01', 50000)]; t = told(s, '2027-01-01'); return list(t) == ['2026-27'] and t['2026-27']['estimatedTaxInr'] == 20800.0"),
    once("support", "Only the running tax year names the lots near their twelve months", "h = [dict(ticker='AAA', entry_date='2026-04-10', avg=100.0, close=120.0)]; s = [('2026-09-02', '2027-03-30', 5)]; t = told(s, '2027-04-01', h); return [len(t[k]['nearTwelveMonth']) for k in ('2026-27', '2027-28')], [0, 1]"),
]
for b, last in {"2027-02-28": "2028-02-28", "2028-02-29": "2029-02-28", "2027-03-01": "2028-03-01", "2026-12-31": "2027-12-31", "2027-01-01": "2028-01-01", "2026-04-01": "2027-04-01"}.items():
    rows.append(once("market", f"Bought on {b}: a sale on {last} is short term, a day later long term", f"g = lambda s: told([({b!r}, s, 100000)], '2029-03-31'); f = lambda s: [r for r in g(s).values() if r['realisedNetPlInr']][0]; a, c = f({last!r}), f(d({last!r}, 1)); return (a['netShortTermGainInr'], a['netLongTermGainInr'], c['netShortTermGainInr'], c['netLongTermGainInr']), (100000.0, 0.0, 0.0, 100000.0)"))
table("S11-TRN", 41, "evaluator", "evaluator", TAX, rows)

YEAR = HOLD + '''
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from marketdata.core.calendar import Calendar, IST
from marketdata.services import reference
from marketdata.storage.duckdb_store import Store
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
def D(s): return date.fromisoformat(s)
def year_end(g, y):
    """A calendar around the turn of year y, with holidays and now and then a weekend session at random places."""
    return Calendar({(date(y, 12, 1) + timedelta(days=i)).isoformat(): ("holiday" if (date(y, 12, 1) + timedelta(days=i)).weekday() < 5 else "special") for i in range(75) if g.random() < 0.15})
def opens(c, x): return x.weekday() < 5 and x.isoformat() not in c.holidays
def after(c, x):
    while not opens(c, x := x + timedelta(days=1)): pass
    return x
class Site:
    """The exchange's holiday page: the years it lists, and how often each was asked."""
    def __init__(self, **years): self.years, self.asked = {int(k[1:]): v for k, v in years.items()}, []
    def fetch(self, port, year):
        self.asked.append(year); v = self.years.get(year)
        if v == "not yet": raise reference.NotPublished("nse", "not listed yet")
        return NS(data=v)
def step(site, today, home=None, strict=True):
    """The calendar step of one evening's update on a real store."""
    home = home or Path(tempfile.mkdtemp(dir=_T.name)).resolve(); notes = []
    with Store.open(home, read_only=False) as s:
        @contextmanager
        def write(day, **k):
            with s.write(day, 1) as w: yield w
        run = NS(order={"holidays": ["nse"]}, store=s, router=site, today=lambda: today, notes=notes, calendar=NS(current=None), write=write)
        try: reference.calendar_step(run, strict=strict); said = "ok"
        except Exception as e: said = f"{type(e).__name__}: {e}"
        return NS(said=said, notes=notes, days=s.calendar(), home=home, now=run.calendar.current)
H26, H27, H28 = ({f"{y}-01-26": "holiday", f"{y}-12-25": "holiday"} for y in (2026, 2027, 2028))
'''
rows = []
for y in (2026, 2027, 2028, 2031, 2032):
    rows += [
        law("market", f"Around New Year {y + 1}: an order goes to the first weekday session after its day", f"c = year_end(g, {y}); x = date({y}, 12, 15) + timedelta(days=g.randint(0, 30)); return c.execution_date(x), after(c, x)"),
        law("market", f"Around New Year {y + 1}: every week has its last weekday session as rebalance day, also the week of both years", f"c = year_end(g, {y}); x = date({y}, 12, 20) + timedelta(days=g.randint(0, 20)); m = x - timedelta(days=x.weekday()); w = [m + timedelta(days=i) for i in range(5) if opens(c, m + timedelta(days=i))]; return c.live_rebalance_date(x), (w[-1] if w else None)"),
        law("market", f"December {y} and January {y + 1} have one monthly rebalance each, at their last weekly one", f"c = year_end(g, {y}); ws = [c.live_rebalance_date(date({y}, 12, 1) + timedelta(days=7 * i)) for i in range(10)]; ws = [w for w in ws if w]; got = [w for w in ws if c.scheduled(w, 'monthly') and w.month in (12, 1)]; return got, [max(w for w in ws if w.month == m) for m in (12, 1)]"),
        law("market", f"The newest final session looks back over New Year {y + 1}", f"c = year_end(g, {y}); x = date({y + 1}, 1, 1) + timedelta(days=g.randint(0, 9)); late = g.random() < 0.5; z = x if late else x - timedelta(days=1)\nwhile not c.is_trading_day(z): z -= timedelta(days=1)\nreturn c.last_final_session(datetime(x.year, x.month, x.day, 21 if late else 9, tzinfo=IST)), z"),
    ]
rows += [
    once("support", "An update in December stores next year's holidays too", "r = step(Site(y2025={'2025-12-25': 'holiday'}, y2026=H26, y2027=H27), '2026-12-01'); return r.said == 'ok' and {**H26, **H27}.items() <= r.days.items()"),
    once("support", "An update in November does not ask for next year", "s = Site(y2025={}, y2026=H26, y2027=H27); r = step(s, '2026-11-30'); return 2027 not in s.asked and r.said == 'ok'"),
    once("support", "In December next year's list is not out: the update goes on, says so and keeps this year's", "r = step(Site(y2025={}, y2026=H26, y2027='not yet'), '2026-12-10'); return [r.said, any('2027' in n for n in r.notes), r.days], ['ok', True, H26]"),
    once("support", "In December no source answers for next year: the update goes on and says so", "r = step(Site(y2025={}, y2026=H26), '2026-12-10'); return r.said == 'ok' and any('2027' in n for n in r.notes)"),
    once("support", "Next year's list comes out a day later: it is asked for again and stored", "a = step(Site(y2025={}, y2026=H26, y2027='not yet'), '2026-12-10'); b = step(Site(y2025={}, y2026=H26, y2027=H27), '2026-12-11', a.home); return b.said == 'ok' and H27.items() <= b.days.items() and not b.notes"),
    once("support", "The first update of January stores the new year's holidays when December could not", "a = step(Site(y2025={}, y2026=H26, y2027='not yet'), '2026-12-31'); b = step(Site(y2026=H26, y2027=H27), '2027-01-01', a.home); return b.said == 'ok' and H27.items() <= b.days.items() and not b.now.is_trading_day('2027-01-26')"),
    once("support", "On 1 January no source gives the new year: the step fails and names it, and the old year stays", "a = step(Site(y2025={}, y2026=H26), '2026-12-31'); b = step(Site(y2026=H26), '2027-01-01', a.home); return b.said.startswith('StepFailed') and '2027' in b.said and b.days == H26"),
    once("support", "On 1 January the source is down but December stored the year: the holidays are still known", "a = step(Site(y2025={}, y2026=H26, y2027=H27), '2026-12-31'); b = step(Site(), '2027-01-01', a.home); return H27.items() <= b.days.items()"),
    once("market", "A holiday the exchange adds in January to a list stored in December is stored", "a = step(Site(y2025={}, y2026=H26, y2027=H27), '2026-12-31'); b = step(Site(y2027=H27 | {'2027-03-22': 'holiday'}), '2027-01-04', a.home); return b.days.get('2027-03-22'), 'holiday'"),
    once("support", "Two updates on one day ask for the holidays once", "s = Site(y2025={}, y2026=H26, y2027=H27); a = step(s, '2026-12-31'); n = len(s.asked); step(s, '2026-12-31', a.home); return len(s.asked), n"),
    once("support", "A computer that slept from October to February finds the new year's holidays at its first update", "a = step(Site(y2025={}, y2026=H26), '2026-10-01'); b = step(Site(y2026=H26, y2027=H27), '2027-02-10', a.home); return b.said == 'ok' and H27.items() <= b.days.items()"),
]
table("S11-TRN", 61, "marketdata", "marketdata", YEAR, rows)
