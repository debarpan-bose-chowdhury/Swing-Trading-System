"""The clock: which session each try of the evening's jobs belongs to, which try is the last, and the day the health checks wait for, when
the computer starts at any hour. The answers are worked out again here from the schedule's own triggers, minute by minute."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

CLOCK = HOLD + '''
from datetime import date, datetime, timedelta, timezone
from marketdata.core.calendar import IST, Calendar
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
def days_of(g, first, n=60, p=0.12, sat=0.1):
    """A calendar of n days from first: weekdays closed now and then, weekends open now and then."""
    out = {}
    for i in range(n):
        d = first + timedelta(days=i)
        if d.weekday() < 5 and g.random() < p: out[d.isoformat()] = "holiday"
        if d.weekday() >= 5 and g.random() < sat: out[d.isoformat()] = "special"
    return Calendar(out)
def opens(c, d): return d.isoformat() in c.open or (d.weekday() < 5 and d.isoformat() not in c.holidays)
def final(c, now, at="20:00"):
    """The newest session that is over, looked for from the far past up to now."""
    now = now.astimezone(IST); found = None
    for i in range(25, -1, -1):
        d = now.date() - timedelta(days=i)
        if opens(c, d) and (i or now.strftime("%H:%M") >= at): found = d
    return found
'''
ENGINE = CLOCK + '''
from app import health
from app.adapters import schedule
from app.core import window
from app.services.common import SESSION_FINAL
UNTIL = "08:00"
def dur(t): return health._duration(t)
def task(stage): return next(t for t in schedule.TASKS if t.stage == stage)
def tries(stage, day):
    """When the scheduler starts stage for the evening of day (a date): its trigger and the hourly repeats, while their time lasts."""
    for tr in task(stage).triggers:
        if DAYS[day.weekday()] in tr.days:
            a = datetime.combine(day, datetime.strptime(tr.at, "%H:%M").time(), IST); n = int(dur(tr.duration) / timedelta(hours=1)); return [a + timedelta(hours=i) for i in range(n + 1) if timedelta(hours=i) < dur(tr.duration)]
    return []
def closes(stage, day): x = tries(stage, day); return x and x[0] + next(dur(t.duration) for t in task(stage).triggers if DAYS[day.weekday()] in t.days)
def due(stage, now, c):
    """The newest trading day whose tries are all over at now."""
    for i in range(0, 15):
        d = now.date() - timedelta(days=i)
        if (e := closes(stage, d)) and e <= now and opens(c, d): return d.isoformat()
def week(g, k): return date(2027, 1, 4) + timedelta(days=7 * g.randint(0, 200) + k)
PLAIN = Calendar({})
'''
rows = []
NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
for k, day in enumerate(NAMES):
    rows += [
        law("architect", f"Every try of {day}'s run is for {day}'s session", f"d = week(g, {k}); return [PLAIN.last_final_session(t, SESSION_FINAL) for t in tries('run', d)], [d] * len(tries('run', d))", n=20),
        law("support", f"Of the tries of {day}'s run exactly the last one is the final attempt", f"d = week(g, {k}); return [window.final_attempt(UNTIL, t, d) for t in tries('run', d)], [False] * (len(tries('run', d)) - 1) + [True]", n=20),
        law("support", f"Of the tries of {day}'s evaluation exactly the last one is the final attempt", f"d = week(g, {k}); return [window.final_attempt(UNTIL, t, d) for t in tries('evaluate', d)], [False] * (len(tries('evaluate', d)) - 1) + [True]", n=20),
        law("architect", f"{day}'s evaluation is tried only for the day its run is made for", f"d = week(g, {k}); return {{PLAIN.last_final_session(t, SESSION_FINAL) for t in tries('evaluate', d)}} == {{d}}", n=20),
        law("support", f"The computer wakes at any minute of {day}'s window: the run is for {day}, and is the last try only in the window's last hour", f"d = week(g, {k}); a, e = tries('run', d)[0], closes('run', d); t = a + timedelta(minutes=g.randrange(int((e - a) / timedelta(minutes=1)))); return [PLAIN.last_final_session(t, SESSION_FINAL), window.final_attempt(UNTIL, t, d)], [d, e - t <= timedelta(hours=1)]"),
        law("support", f"{day} is a holiday: the evening's tries are for the session before it, and count as last ones", f"d = week(g, {k}); c = Calendar({{d.isoformat(): 'holiday'}}); s = [c.last_final_session(t, SESSION_FINAL) for t in tries('run', d)]; return [set(s), all(window.final_attempt(UNTIL, t, x) for t, x in zip(tries('run', d), s))], [{{final(PLAIN, tries('run', d)[0] - timedelta(days=1))}}, True]", n=20),
        law("support", f"The health check waits for {day}'s run until the minute its window closes", f"d = week(g, {k}); e = closes('run', d); f = lambda t: health._expected_day('run', t, lambda x: PLAIN.is_trading_day(x)); return [f(e - timedelta(minutes=1)) < d.isoformat(), f(e)], [True, d.isoformat()]", n=20),
        law("support", f"The health check waits for {day}'s evaluation until the minute its window closes", f"d = week(g, {k}); e = closes('evaluate', d); f = lambda t: health._expected_day('evaluate', t, lambda x: PLAIN.is_trading_day(x)); return [f(e - timedelta(minutes=1)) < d.isoformat(), f(e)], [True, d.isoformat()]", n=20),
        law("support", f"The health check waits for {day}'s surveillance lists until the minute their window closes", f"d = week(g, {k}); e = closes('surveillance', d); f = lambda t: health._expected_day('surveillance', t, lambda x: PLAIN.is_trading_day(x)); return [f(e - timedelta(minutes=1)) < d.isoformat(), f(e)], [True, d.isoformat()]", n=20),
    ]
for stage, name in {"run": "the run", "evaluate": "the evaluation", "surveillance": "the surveillance lists"}.items():
    rows += [
        law("support", f"With holidays and weekend sessions, at any minute, the health check expects {name} of the newest day whose tries are over", f"a = week(g, 0); c = days_of(g, a - timedelta(days=30)); t = datetime.combine(a, datetime.min.time(), IST) + timedelta(minutes=g.randrange(20000)); return health._expected_day({stage!r}, t, lambda x: c.is_trading_day(x)), due({stage!r}, t, c)"),
        law("support", f"The day the health check expects of {name} never goes back as time goes on", f"a = week(g, 0); c = days_of(g, a - timedelta(days=30)); t = datetime.combine(a, datetime.min.time(), IST); s = [health._expected_day({stage!r}, t + timedelta(minutes=37 * i), lambda x: c.is_trading_day(x)) or '' for i in range(300)]; return s == sorted(s)", n=40),
        law("chaos", f"{name.capitalize()} done for the day expected is fine, one of the trading day before is not", f"a = week(g, 1); c = days_of(g, a - timedelta(days=30)); t = datetime.combine(a, datetime.min.time(), IST) + timedelta(minutes=g.randrange(10000)); x = health._expected_day({stage!r}, t, lambda v: c.is_trading_day(v)); p = final(c, datetime.combine(date.fromisoformat(x), datetime.min.time(), IST)).isoformat(); f = lambda v: health._stage_fresh({stage!r}, dict(asOf=v, status='ok'), x)['status']; return [f(x), f(p)], ['ok', 'failed']"),
    ]
rows += [
    law("architect", "No two evenings of the week try the same session, holidays aside", "m = week(g, 0); s = [{PLAIN.last_final_session(t, SESSION_FINAL) for t in tries('run', m + timedelta(days=i))} for i in range(5)]; return sum(map(len, s)), len(set().union(*s))", n=20),
    law("architect", "With holidays, the run's tries cover every weekday session of a month", "a = week(g, 0); c = days_of(g, a - timedelta(days=30), 90, sat=0); s = {c.last_final_session(t, SESSION_FINAL) for i in range(28) for t in tries('run', a + timedelta(days=i))}; return {a + timedelta(days=i) for i in range(28) if opens(c, a + timedelta(days=i))} <= s", n=40),
    law("market", "A special Saturday session gets tries of its own before Monday's open", "f = week(g, 4); s = f + timedelta(days=1); c = Calendar({s.isoformat(): 'special'}); t = [x for x in tries('run', f) if c.last_final_session(x, SESSION_FINAL) == s]; return bool(t) and t[-1] < datetime.combine(f + timedelta(days=3), datetime.strptime('09:15', '%H:%M').time(), IST)", n=20),
    law("support", "After a special Saturday session the last try before Monday is its final attempt, and no other is", "f = week(g, 4); s = f + timedelta(days=1); c = Calendar({s.isoformat(): 'special'}); t = [x for x in tries('run', f) if c.last_final_session(x, SESSION_FINAL) == s]; return [window.final_attempt(UNTIL, x, s) for x in t], [False] * (len(t) - 1) + [True]", n=20),
    law("market", "Every session's last try comes before the next market opens", "a = week(g, 0); c = days_of(g, a - timedelta(days=30), 90, sat=0); d = next(a + timedelta(days=i) for i in range(30) if opens(c, a + timedelta(days=i))); x = c.execution_date(d); return tries('run', d)[-1] < datetime.combine(x, datetime.strptime('09:15', '%H:%M').time(), IST)", n=100),
    law("support", "The live configuration's retry end is the scheduler's", "from pathlib import Path\nimport app\nreturn json.loads((Path(app.__file__).parent / 'config' / 'engine.json').read_text(encoding='utf-8'))['gate']['retryUntil'], UNTIL", n=1),
    law("architect", "The Engine and the market data store call a session final at the same minute", "from marketdata.config import load_config as md; return md(env={})['session']['finalAfterIST'], SESSION_FINAL", n=1),
    law("security", "A moment told in any time zone is the same last try or not", "d = week(g, g.randint(0, 4)); t = tries('run', d)[0] + timedelta(minutes=g.randrange(4000)); z = t.astimezone(timezone(timedelta(minutes=15 * g.randint(-48, 56)))); return window.final_attempt(UNTIL, z, d), window.final_attempt(UNTIL, t, d)"),
    law("support", "A moment told in any time zone gives the health check the same expected day", "t = datetime.combine(week(g, 0), datetime.min.time(), IST) + timedelta(minutes=g.randrange(10000)); z = t.astimezone(timezone(timedelta(minutes=15 * g.randint(-48, 56)))); f = lambda x: health._expected_day('run', x.astimezone(IST), lambda v: PLAIN.is_trading_day(v)); return f(z), f(t)"),
    law("chaos", "The clock set back an hour inside the window: the same session", "d = week(g, g.randint(0, 4)); a, e = tries('run', d)[0], closes('run', d); t = a + timedelta(minutes=60 + g.randrange(int((e - a) / timedelta(minutes=1)) - 60)); return PLAIN.last_final_session(t - timedelta(hours=1), SESSION_FINAL), PLAIN.last_final_session(t, SESSION_FINAL)"),
    law("support", "A run that failed is not fine however new it is", "x = week(g, 2).isoformat(); return [health._stage_fresh('run', dict(asOf=x, status=s), x)['status'] for s in ('ok', 'partial', 'failed', None, 'odd')], ['ok', 'degraded', 'failed', 'failed', 'failed']", n=1),
    law("support", "No trading day for two weeks: the health check expects nothing and says so", "t = datetime.combine(week(g, 0), datetime.min.time(), IST); x = health._expected_day('run', t, lambda v: False); return [x, health._stage_fresh('run', None, x)['status']], [None, 'ok']", n=3),
]
table("S12-CLK", 1, "app", "app", ENGINE, rows)
N = len(rows)

MARKET = CLOCK + '''
CUT = ("19:59", "20:00", "00:00", "23:59", "08:00", "20:01")
def at(d, hm): return datetime.combine(d, datetime.strptime(hm, "%H:%M").time(), IST)
def a_day(g): return date(2026, 1, 1) + timedelta(days=g.randrange(900))
'''
rows = []
for hm in ("00:00", "00:01", "09:14", "15:30", "19:59", "20:00", "20:01", "23:59"):
    rows.append(law("market", f"At {hm}, on any day, the newest final session is the last one that is over", f"d = a_day(g); c = days_of(g, d - timedelta(days=40)); return c.last_final_session(at(d, {hm!r})), final(c, at(d, {hm!r}))"))
rows += [
    law("architect", "The newest final session never goes back as time goes on", "d = a_day(g); c = days_of(g, d - timedelta(days=30), 60); s = [c.last_final_session(at(d, '00:00') + timedelta(minutes=53 * i)) for i in range(300)]; return s == sorted(s)", n=40),
    law("architect", "It changes only at the minute a session becomes final", "d = a_day(g); c = days_of(g, d - timedelta(days=30), 60); s = [(t := at(d, '00:30') + timedelta(minutes=30 * i), c.last_final_session(t)) for i in range(480)]; return all(t.strftime('%H:%M') == '20:00' and x == t.date() for (_, o), (t, x) in zip(s, s[1:]) if x != o)", n=40),
    law("data", "The sessions missed while the computer was off are each of them, once, in order", "d = a_day(g); c = days_of(g, d, 90); a, k = d, g.randint(0, 60); b = d + timedelta(days=k); s = c.sessions_between(a.isoformat(), b.isoformat()); return s, [x.isoformat() for i in range(1, k + 1) if opens(c, x := a + timedelta(days=i))]"),
    law("data", "Caught up in two goes or in one: the same sessions", "d = a_day(g); c = days_of(g, d, 90); i, j = sorted((g.randint(0, 40), g.randint(41, 80))); f = lambda a, b: c.sessions_between((d + timedelta(days=a)).isoformat(), (d + timedelta(days=b)).isoformat()); return f(0, i) + f(i, j), f(0, j)"),
    law("chaos", "The clock stands before the newest stored day: nothing is missing and nothing is asked", "d = a_day(g); c = days_of(g, d, 90); return c.sessions_between((d + timedelta(days=g.randint(1, 50))).isoformat(), d.isoformat()), []"),
    law("market", "So many sessions on is the day reached by counting them", "d = a_day(g); c = days_of(g, d, 120); n = g.randint(1, 25); s = [x for i in range(1, 100) if opens(c, x := d + timedelta(days=i))]; return c.add_sessions(d, n), s[n - 1]"),
    law("security", "A clock without a time zone is refused, whatever the hour", "return refused(days_of(g, a_day(g)).last_final_session, datetime(2026, g.randint(1, 12), g.randint(1, 28), g.randint(0, 23)))", n=30),
    law("market", "An order of a week's rebalance day is always executed in a later week or day, before the next rebalance day's own", "d = a_day(g); c = days_of(g, d - timedelta(days=10), 90); r = c.live_rebalance_date(d)\nif r is None: return True\nx = c.execution_date(r); m = d - timedelta(days=d.weekday()) + timedelta(days=7); n = None\nwhile n is None: n, m = c.live_rebalance_date(m), m + timedelta(days=7)\nreturn r < x <= n"),
]
table("S12-CLK", N + 1, "marketdata", "marketdata", MARKET, rows)
N += len(rows)

SYNC = CLOCK + '''
from portfolio import health
from portfolio.services import schedule, sync
AFTER = "15:45"
def due(now, c):
    """(the newest trading day whose sync window is over, whether today's is open)."""
    over = now.strftime("%H:%M") >= "23:59"; d = next(x for i in range(0 if over else 1, 40) if opens(c, x := now.date() - timedelta(days=i)))
    return d.isoformat(), opens(c, now.date()) and AFTER <= now.strftime("%H:%M") < "23:59"
def some(g): d = date(2026, 1, 1) + timedelta(days=g.randrange(900)); return d, days_of(g, d - timedelta(days=40), 80)
'''
rows = [
    law("support", "At any minute the sync's health check expects the newest day whose window is over", "d, c = some(g); t = datetime.combine(d, datetime.min.time(), IST) + timedelta(minutes=g.randrange(1440)); return list(health._expected_day(t, lambda x: c.is_trading_day(x), AFTER)), list(due(t, c))"),
    law("support", "The day it expects never goes back as time goes on", "d, c = some(g); s = [health._expected_day(datetime.combine(d, datetime.min.time(), IST) + timedelta(minutes=41 * i), lambda x: c.is_trading_day(x), AFTER)[0] for i in range(300)]; return s == sorted(s)", n=40),
    law("support", "Thirty days without a session: it says so instead of looking on", "return refused(health._expected_day, datetime(2027, 1, 4, 12, tzinfo=IST), lambda x: False, AFTER)", n=1),
    law("support", "The sync's window closes a minute after its last try", "return [sync.LAST_TRIGGER, health.WINDOW_CLOSES], ['23:58', '23:59']", n=1),
    law("data", "The days between two syncs are each of them, both ends left out", "a = date(2026, 1, 1) + timedelta(days=g.randrange(500)); n = g.randint(1, 50); return sync._days_between(a.isoformat(), (a + timedelta(days=n)).isoformat()), [(a + timedelta(days=i)).isoformat() for i in range(1, n)]"),
    law("chaos", "The last sync lies in the future (the clock was set back): no days between", "a = date(2026, 1, 1) + timedelta(days=g.randrange(500)); return sync._days_between(a.isoformat(), (a - timedelta(days=g.randint(0, 50))).isoformat()), []"),
]
table("S12-CLK", N + 1, "portfolio", "portfolio", SYNC, rows)
N += len(rows)
