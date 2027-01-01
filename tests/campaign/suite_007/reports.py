"""The health report's contract and the press's verdict on a price move, as rules for any report and any headlines."""
# ruff: noqa: E501 - a row is one rule and its example

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

CONTRACT = HOLD + '''
import json
from types import SimpleNamespace as NS
from health.core.model import Check, LayerReport, Malformed, Status, parse, worst
from health.core.ports import Answer, LayerSpec
from health.core.verdict import GIB, DiskLimits, SystemReport, exit_code, machine_checks, read_answer
ST = list(Status)
def check(g, i, tiers=("ready", "fresh", "intact")): return Check(f"c{i}", g.choice(tiers), g.choice(ST), g.choice(["", "fine", "\\u20b9 5", "a" * 300]), {"n": g.choice([1, 2.5, None, True, "x"])})
def rep(g, name="risk"): return LayerReport(name, "beast", tuple(check(g, i) for i in range(g.randint(1, 9))), tuple(g.sample(["C:/A", "C:/B", "D:/C"], g.randint(0, 3))))
def text(r): return json.dumps(r.to_dict() if isinstance(r, LayerReport) else r)
def bad(d): return refused(parse, text(d), "risk", "beast", False, kind=Malformed)
SPEC = LayerSpec(**{f: {"name": "risk", "module": "risk"}.get(f, ".") for f in LayerSpec.__dataclass_fields__})
def answer(out, code): return Answer(**{f: {"stdout": out, "returncode": code, "stderr_tail": "", "error": None}.get(f) for f in Answer.__dataclass_fields__})
'''
table("S7-HEA", 1, "health", "health", CONTRACT, [
    law("architect", "A report a layer prints is read back the same", "r = rep(g); return parse(text(r), 'risk', 'beast', False) == r"),
    law("architect", "A missing key or an unknown one is refused, in the report and in a check", "d = rep(g).to_dict(); e, f, h = (json.loads(text(d)) for _ in range(3)); del d[g.choice(list(d))]; e['more'] = 1; c = g.choice(f['checks']); del c[g.choice(list(c))]; g.choice(h['checks'])['more'] = 1; return bad(d) and bad(e) and bad(f) and bad(h)"),
    law("chaos", "A report cut short anywhere is refused", "t = text(rep(g)); return refused(parse, t[:g.randint(0, len(t) - 1)], 'risk', 'beast', False, kind=Malformed)"),
    law("security", "Another layer's report, or one of another mode, is refused", "t = text(rep(g)); return refused(parse, t, 'news', 'beast', False, kind=Malformed) and refused(parse, t, 'risk', 'ci', False, kind=Malformed) and refused(parse, t, 'risk', 'beast', True, kind=Malformed)"),
    law("support", "A check named twice is refused", "d = rep(g).to_dict(); d['checks'].append(dict(g.choice(d['checks']))); return bad(d)"),
    law("architect", "The worst check decides, in whatever order they come", "s = [g.choice(ST) for _ in range(g.randint(1, 9))]; w = s[:]; g.shuffle(w); return worst(s) is worst(w) and worst(s).rank == max(x.rank for x in s)"),
    law("architect", "One more check never makes a layer better", "s = [g.choice(ST) for _ in range(g.randint(0, 9))]; return worst(s + [g.choice(ST)]).rank >= worst(s).rank"),
    law("support", "An exit code that does not fit the checks is a failure, one that fits is none", "r = rep(g); c = g.choice([0, 1, 2, 3]); x = read_answer(SPEC, answer(text(r), c), 'beast', False); return x == r if c == exit_code(r.status) else x.status is Status.FAILED and len(x.checks) == len(r.checks) + 1"),
    law("support", "Every check that is not fine has its own line, and no other has", "s = SystemReport('beast', tuple(rep(g, n) for n in ('risk', 'news')), ()); n = sum(c.status is not Status.OK for r in s.layers for c in r.checks); return len(s.lines()) == 1 + 2 + n"),
    law("support", "Each drive is measured once and less free space is never better", "k = {'C:/A': 'C', 'C:/B': 'C', 'D:/C': 'D'}; p = [g.choice(list(k)) for _ in range(6)]; f = lambda free: machine_checks(p, NS(volume=lambda x: NS(key=k[x], name=k[x], free_bytes=free * GIB)), DiskLimits(20, 5)); a = g.uniform(0, 40); x, y = f(a), f(a / 2); return len(x) == len({k[q] for q in p}) and worst([c.status for c in y]).rank >= worst([c.status for c in x]).rank"),
    law("chaos", "A status or a tier nobody knows is refused", "d = rep(g).to_dict(); e = json.loads(text(d)); g.choice(d['checks'])['status'] = 'great'; g.choice(e['checks'])['tier'] = 'great'; return bad(d) and bad(e)"),
])

PRESS = HOLD + '''
from datetime import date, timedelta
from news.core.judge import judge, ratio_in, window
from news.core.models import Claim, Item
def claim(g, k=None): return Claim("ZENTEC", "Zen Technologies Limited", (date(2026, 1, 1) + timedelta(days=g.randint(0, 300))).isoformat(), k or g.choice([2.0, 5.0, 10.0]))
def on(c, n=0): return (date.fromisoformat(c.day) + timedelta(days=n)).isoformat()
def split(c): return f"Zen Technologies stock split in the ratio 1:{int(c.k)}"
LINES = ["Zen Technologies shares crash", "Zen Technologies tumbles after results", "Zen Technologies demerger takes effect", "Zen Technologies wins order", "Other company plunges"]
def press(g, c, n=None): return [Item(on(c, g.randint(-9, 6)), g.choice([*LINES, split(c)]), g.choice(["NSE", "Mint", "ET", "BS"])) for _ in range(g.randint(0, 9) if n is None else n)]
def v(x): return [x.kind, x.confidence]
'''
table("S7-NEW", 1, "news", "news", PRESS, [
    law("architect", "The order the news came in does not change the verdict", "c = claim(g); p = press(g, c); q = p[:]; g.shuffle(q); return v(judge(c, p)), v(judge(c, q))", "medium"),
    law("architect", "The same paper saying it again adds nothing", "c = claim(g); p = press(g, c); return v(judge(c, p)), v(judge(c, p + p))"),
    law("market", "One paper alone confirms nothing, however often it writes", "c = claim(g); return not judge(c, [Item(on(c), split(c), 'Mint')] * g.randint(1, 9)).confirmed"),
    law("market", "Each further paper halves the doubt", "c, n = claim(g), g.randint(1, 8); return v(judge(c, [Item(on(c), split(c), f'P{i}') for i in range(n)])), ['split', round(1 - 0.5 ** n, 4)]"),
    law("data", "News from outside the days around the move does not count", "c = claim(g); p = press(g, c); far = [Item(on(c, g.choice([-30, -8, 5, 40])), split(c), f'Q{i}') for i in range(5)]; return v(judge(c, p)), v(judge(c, p + far))"),
    law("data", "News about another company does not count", "c = claim(g); p = press(g, c); return v(judge(c, p)), v(judge(c, p + [Item(on(c), f'Acme Mills stock split in the ratio 1:{int(c.k)}', f'Q{i}') for i in range(5)]))"),
    law("market", "A split of another ratio than the move does not explain it", "c = claim(g, 2.0); return v(judge(c, [Item(on(c), 'Zen Technologies stock split in the ratio 1:10', f'P{i}') for i in range(4)])), [None, 0.0]"),
    law("market", "A confirmed split beats any number of papers that call it a crash", "c = claim(g); p = [Item(on(c), split(c), x) for x in ('NSE', 'Mint')] + [Item(on(c), LINES[0], f'P{i}') for i in range(g.randint(0, 9))]; g.shuffle(p); return judge(c, p).kind == 'split'"),
    law("market", "A bonus of a for b makes (a + b) / b shares of one, a split 1:n makes n", "a, b = g.randint(1, 20), g.randint(1, 20); n = g.randint(2, 50); return [ratio_in(f'bonus issue {a}:{b}', 'bonus'), ratio_in(f'stock split 1:{n}', 'split'), ratio_in(f'stock split {n}-for-1', 'split')], [(a + b) / b, float(n), float(n)]"),
    law("data", "A time of day is no ratio", "h, m = g.randint(0, 23), g.randint(0, 59); return ratio_in(f'stock split record date today, trading from {h:02d}:{m:02d} IST', 'split') is None"),
    law("chaos", "Capitals and small letters read alike", "c = claim(g); p = press(g, c); q = [Item(i.day, g.choice([i.text.upper(), i.text.lower()]), i.publisher) for i in p]; return v(judge(c, p)), v(judge(c, q))"),
    law("support", "The sources that could not be asked are named, whatever was found", "c = claim(g); f = g.sample(['NSE', 'Mint', 'ET'], g.randint(0, 3)); x = judge(c, press(g, c), f); return list(x.failed) == f and all(y in x.line() for y in f)"),
    law("chaos", "A move of nothing, without end or without a date is no claim", "return all(refused(Claim, *a) for a in (('A', None, '2026-01-01', g.choice([0.0, -1.0, float('inf'), float('nan')])), ('', None, '2026-01-01', 2.0), ('A', None, g.choice(['1 Jan', '2026-13-01', '20260101', '']), 2.0)))"),
])
