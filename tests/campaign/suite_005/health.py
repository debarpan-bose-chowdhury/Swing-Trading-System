"""The health layer's reading of a layer's answer: the contract at its limits, the verdict, the drives and the HTTPS answer."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

CONTRACT = '''
import json
from health.core import model as m
def chk(name="a", **k): return {"name": name, "tier": "ready", "status": "ok", "detail": "fine", "data": {}} | k
def rep(*checks, **k): return {"schema": "health/1", "layer": "risk", "mode": "beast", "checks": list(checks) or [chk()], "paths": []} | k
def read(doc, layer="risk", mode="beast", dry=False):
    r = m.parse(doc if isinstance(doc, str) else json.dumps(doc), layer, mode, dry)
    return [r.status.value, len(r.checks), list(r.paths)]
'''
BAD = "Malformed"
M_ROWS = [
    Row("architect", "The worst check is the layer's verdict", "r = read(rep(chk('a'), chk('b', status='unknown'), chk('c', status='degraded')))", ["unknown", 3, []], "high"),
    Row("architect", "A detail of 300 characters is read, one of 301 is refused", "ok = read(rep(chk(detail='x' * 300)))[0]\ntry:\n    read(rep(chk(detail='x' * 301))); r = [ok, 'read']\nexcept m.Malformed:\n    r = [ok, 'refused']", ["ok", "refused"]),
    Row("architect", "100 checks are read, 101 are refused", "def n(k): return rep(*[chk(f'c{i}') for i in range(k)])\nok = read(n(100))[1]\ntry:\n    read(n(101)); r = [ok, 'read']\nexcept m.Malformed:\n    r = [ok, 'refused']", [100, "refused"]),
    Row("security", "An answer of over a million characters is refused before it is read", "r = read(' ' * 1_000_001)", Raises("over", BAD)),
    Row("support", "A line printed before the report is refused as no JSON", "r = read('starting...\\n' + json.dumps(rep()))", Raises("not JSON", BAD)),
    Row("support", "Another layer's report is refused by name", "r = read(rep(layer='news'))", Raises("news", BAD), "high"),
    Row("support", "A CI answer to a question about the real machine is refused", "r = read(rep(mode='ci'))", Raises("mode", BAD)),
    Row("support", "Two checks of one name are refused", "r = read(rep(chk('a'), chk('a')))", Raises("repeats", BAD)),
    Row("support", "A works check nobody asked for is refused", "r = read(rep(chk(tier='works')))", Raises("without a dry run", BAD)),
    Row("data", "Plain figures are read, a list or an object among them is refused", "def d(v):\n    try: return read(rep(chk(data={'x': v})))[0]\n    except m.Malformed: return 'no'\nr = [d(v) for v in (1, 1.5, 'a', True, None, [1], {'y': 1})]", ["ok"] * 5 + ["no"] * 2),
    Row("data", "A figure that is no number (NaN) is refused: it is no JSON", "r = read(rep(chk(data={'x': float('nan')})))", Raises("", BAD), "low"),
    Row("security", "A status given twice in one check is refused, not read from the last", "r = read(json.dumps(rep(chk(status='failed'))).replace('\"detail\"', '\"status\": \"ok\", \"detail\"'))", Raises("status", BAD)),
    Row("chaos", "A status that is a list is refused, it does not stop the health check", "r = read(rep(chk(status=['ok'])))", Raises("status", BAD)),
    Row("chaos", "A tier that is a list is refused", "r = read(rep(chk(tier=['ready'])))", Raises("tier", BAD)),
    Row("chaos", "An answer nested without end is refused, it does not stop the health check", "r = read('[' * 200_000)", Raises("", BAD), "low"),
    Row("chaos", "Null, a number and a text instead of a report are refused", "def t(x):\n    try: read(x); return 'read'\n    except m.Malformed: return 'no'\nr = [t('null'), t('7'), t('\"ok\"'), t(''), t('[]')]", ["no"] * 5),
    Row("support", "A folder without a name among the paths is refused", "r = read(rep(paths=['C:/Risk', '']))", Raises("paths", BAD)),
]

VERDICT = '''
import json
from health.core import verdict as v
from health.core.model import Check, Status
from health.core.ports import Answer, LayerSpec, Volume
GB = 1024 ** 3
SPEC = LayerSpec("risk", "risk", "risk", 60, 600)
def answer(status="ok", code=0, **k):
    return Answer(json.dumps({"schema": "health/1", "layer": "risk", "mode": "beast", "paths": k.pop("paths", []), "checks": [
        {"name": "a", "tier": "ready", "status": status, "detail": "d", "data": {}}]}), code, **k)
def got(a): return [[c.status.value, c.name] for c in v.read_answer(SPEC, a, "beast", False).checks]
class Disk:
    def __init__(self, **free): self.free, self.asked = free, []
    def volume(self, p):
        self.asked.append(p); d = p[0]
        return Volume(d, d + ":", int(self.free[d] * GB)) if d in self.free else None
class Probe:
    def __init__(self, *a): self.a = list(a)
    def ask(self, spec, mode, dry): return self.a.pop(0)
LIM = v.DiskLimits(20, 5)
def drives(paths, **free): return [[c.status.value, c.name, c.data["freeGb"]] for c in v.machine_checks(paths, Disk(**free), LIM)]
'''
V_ROWS = [
    Row("support", "Each verdict's exit code is the repo's", "r = [v.exit_code(Status(s)) for s in ('ok', 'degraded', 'failed', 'unknown')]", [0, 0, 1, 3], "high"),
    Row("support", "An ok report from a command that ended with 1 adds a failed check", "r = got(answer('ok', 1))", [["ok", "a"], ["failed", "health command"]], "high"),
    Row("support", "A could-not-tell report that ended with 3 stands as it is", "r = got(answer('unknown', 3))", [["unknown", "a"]]),
    Row("support", "A crash without a report is failed and shows the last error line", "c = v.read_answer(SPEC, Answer('', 1, 'KeyError: x'), 'beast', False).checks[0]; r = [c.status.value, 'KeyError: x' in c.detail]", ["failed", True], "high"),
    Row("support", "A detail made from a long error stays within one line of 300", "c = v.read_answer(SPEC, Answer(error='a\\nb' * 300), 'beast', False).checks[0]; r = [len(c.detail), '\\n' in c.detail]", [300, False]),
    Row("support", "Exactly the limit is still fine on both sides", "r = drives(['C', 'D', 'E', 'F'], C=20, D=19.9, E=5, F=4.9)", [["ok", "disk C:", 20.0], ["degraded", "disk D:", 19.9], ["degraded", "disk E:", 5.0], ["failed", "disk F:", 4.9]], "high"),
    Row("architect", "Two homes on one drive are one check that names both", "c = v.machine_checks(['C/a', 'C/b', 'C/a'], Disk(C=100), LIM); r = [len(c), 'C/a, C/b' in c[0].detail]", [1, True]),
    Row("architect", "A folder that does not exist gives no drive check", "r = drives(['X/none', 'C/a'], C=100)", [["ok", "disk C:", 100.0]]),
    Row("architect", "A nearly full drive fails the verdict of healthy layers", "s = v.run([SPEC], Probe(answer(paths=['C/r'])), Disk(C=1), LIM, 'beast', False, 'C/repo'); r = [s.status.value, s.exit_code, s.lines()[0]]", ["failed", 1, "health (beast): failed, exit 1: 1 layers (1 ok)"], "high"),
    Row("support", "The summary lists a layer's worst check first and leaves the good ones out", "from health.core.model import LayerReport\nc = lambda n, s: Check(n, 'ready', Status(s), 'd')\ns = v.SystemReport('beast', (LayerReport('risk', 'beast', (c('one', 'ok'), c('two', 'degraded'), c('three', 'failed'))),), ()); r = [x.split()[2].rstrip(':') for x in s.lines()[2:]]", ["three", "two"]),
]

SERVE = '''
import http.client, threading
from http.server import ThreadingHTTPServer
from health.serve import ApplicationHandler
class Quiet(ApplicationHandler):
    def log_message(self, *a): pass
def ask(method, path):
    s = ThreadingHTTPServer(("127.0.0.1", 0), Quiet); threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5); c.request(method, path); a = c.getresponse()
        return a.status, a.read().decode(), dict(a.getheaders())
    finally:
        s.shutdown(); s.server_close()
'''
H_ROWS = [
    Row("support", "A question mark after /health changes nothing", "s, body, _ = ask('GET', '/health?from=probe'); r = [s, body]", [200, '{"status": "ok"}']),
    Row("security", "No other path answers, not even one that begins with /health", "r = [ask('GET', p)[0] for p in ('/', '/healthz', '/health/', '/HEALTH', '/health/../.env')]", [404] * 5),
    Row("security", "A POST is refused and names no Python version", "s, body, h = ask('POST', '/health'); r = [s, h['Server'], 'Python' in body, h['Cache-Control']]", [501, "app", False, "no-store"]),
]

table("S5-HRD", 1, "health", "health", CONTRACT, M_ROWS)
table("S5-HVD", 1, "health", "health", VERDICT, V_ROWS)
table("S5-HSV", 1, "health", "health", SERVE, H_ROWS)
