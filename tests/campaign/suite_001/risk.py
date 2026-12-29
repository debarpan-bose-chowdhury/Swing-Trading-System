"""Suite 1, the risk manager (area "risk", S1-RK-nnn), written while risk/ and doc/risk/ were reviewed (reviews/risk.md).

Three kinds of case:
- read cases on the real RISK_HOME: the read-only commands (status, verify, check, show-limits), risk.api.accepted and facts_for on
  the real record and store, the recorded code fingerprints against the strategies' folders, and the accepted values files;
- the review's rules on synthetic facts under the shipped default account (backtest/config/accounts/default.json, the guide's
  example), through risk.core in the risk manager's own environment: no home is read or written;
- sandbox cases on a copy of RISK_HOME made per case in its scratch folder: an edit that is not accepted, accept with a typed yes,
  malformed limits, the limits of guide §4 end to end (edit, accept, review), a hand-edited or broken risk.sqlite, a held lock.

No case prints an amount: what a case reports is a verdict, a rule, a key path, a count or a share. Every command runs without the
secrets in its environment (the risk manager needs none). Expectations cite the line they come from.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import sqlite3
import subprocess
import time
from datetime import date
from pathlib import Path

from tests.campaign.bench import HOMES, REPO, SECRET_VARS, Context, Defect, Result, Skip, case, check, now_ist
from tests.campaign.suite_001.portfolio import leaked

AREA = "risk"
SUB_COMMANDS = ("accept", "status", "verify", "check", "show-limits", "health")
STATUS_KEYS = {"home", "acceptedVersion", "acceptedAt", "verified", "filesMatch", "codeMatch", "code", "live", "paper", "tradingState"}
ACCOUNT_KEYS = ("version", "live", "paper", "tradingState", "capitalCapInr", "drawdown", "volatilityCap", "maxInvestedPct", "heatCapPct",
                "cashBufferPct", "minOrder", "maxOrderInr", "maxOrdersPerDay", "nameCapPct", "liquidity", "surveillance", "doNotTrade")
LIMIT_NAMES = {*ACCOUNT_KEYS, "maxDrawdownPct", "multiplier", "restartFrom", "targetPct", "windowDays", "newInr", "adjustInr", "newPctOfNav",
               "adjustPctOfNav", "advDays", "maxParticipationPct", "blockEntryBandPct", "exitOn", "maxListAgeDays", "levels"}

# Runs in the risk manager's environment before a case's own code: the shipped default account with keys replaced, synthetic facts
# (every listed ticker at 100 in LargeCap with ample ADV, fresh empty surveillance lists, no charges unless given) and short order
# builders. V(review) is the verdicts as plain lists: ticker, side, status, rule, qty in, qty out, reason.
PRELUDE = '''
import dataclasses
from pathlib import Path
from risk.core.account import parse_account
from risk.core.manager import caps, limits, review
from risk.core.ports import Facts, Holding, ProposedOrder, Surveillance
REPO = Path(sys.path[0])
DEFAULT = json.loads((REPO / "backtest" / "config" / "accounts" / "default.json").read_text(encoding="utf-8"))
DAY = "2026-01-05"
class Rate:
    def __init__(self, b=0.0, s=0.0):
        self.b, self.s = b, s
    def buy(self, n):
        return n * self.b
    def sell(self, n):
        return n * self.s
def account(**changes):
    doc = json.loads(json.dumps(DEFAULT))
    doc.update(changes)
    return parse_account(json.dumps(doc))
def surv(exit_lists=None, entry=(), bands=None, age=0, asof=DAY):
    return Surveillance(asof, {k: frozenset(v) for k, v in (exit_lists or {}).items()}, frozenset(entry), dict(bands or {}), age)
def facts(nav=1_000_000.0, cash=None, holdings=(), own=(), twr=(), closes=None, adv=None, bucket=None, s=None, charges=None, rebalance=()):
    hs = tuple(Holding(*h) for h in holdings)
    px = {"AAA": 100.0, "BBB": 100.0, "CCC": 100.0, "DDD": 100.0}
    closes = dict(px | {h.ticker: h.close for h in hs if h.close is not None}) if closes is None else dict(closes)
    cash = nav - sum(h.qty * h.close for h in hs if h.close is not None) if cash is None else cash
    return Facts(DAY, nav, cash, hs, frozenset(own), tuple(twr), frozenset(rebalance), closes,
                 dict.fromkeys(closes, 1e12) if adv is None else adv, bucket or dict.fromkeys(closes, "LargeCap"), s or surv(), charges or Rate())
def B(t, q, stop=95.0, p=1):
    return ProposedOrder(t, "BUY", q, "ENTRY", p, stop)
def S(t, q, p=1):
    return ProposedOrder(t, "SELL", q, "EXIT", p, None)
def V(rv):
    return [[v.ticker, v.side, v.status, v.rule, v.qty_in, v.qty_out, v.reason] for v in rv.verdicts]
def out(x):
    print(json.dumps(x, default=str))
'''
NOT_ACCEPTED = ("from risk import api\ntry:\n    api.accepted()\n    print(json.dumps('accepted'))\n"
                "except api.NotAccepted as e:\n    print(json.dumps(str(e)))")


# --- helpers -------------------------------------------------------------------------------------------------------------------
def _clean(ctx: Context, **extra: str | None) -> dict[str, str]:
    """The case's environment without the secrets (the risk manager needs none), with extra set (None removes)."""
    return ctx.env(**{**dict.fromkeys(SECRET_VARS), **extra})


def _risk(ctx: Context, *args: str, env: dict[str, str] | None = None, stdin: str | None = None, timeout: float = 300) -> Result:
    return ctx.run("risk", *args, env=env if env is not None else _clean(ctx), stdin=stdin, timeout=timeout)


def _core(ctx: Context, body: str) -> object:
    """body after PRELUDE in the risk manager's environment (no home read); its last printed line is JSON."""
    return ctx.api("risk", PRELUDE + body, env=_clean(ctx))


def _first(text: str) -> str:
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return lines[0][:240] if lines else "(nothing)"


def _status(ctx: Context, env: dict[str, str] | None = None) -> dict:
    r = _risk(ctx, "status", "--json", env=env)
    check(r.code == 0, f"risk status --json exit {r.code}: {_first(r.err)}", "status exits 0 whatever the files hold (guide §7)")
    doc = r.json()
    check(isinstance(doc, dict), "status --json is not one object")
    return doc


def _accepted_status(ctx: Context) -> dict:
    """The real home's status; Skip when nothing is accepted on this PC."""
    doc = _status(ctx)
    if doc.get("acceptedVersion") is None:
        raise Skip("nothing accepted in RISK_HOME on this PC yet")
    return doc


def _home_copy(ctx: Context) -> Path:
    """A copy of the sandbox's RISK_HOME in the case's scratch folder (each sandbox case edits its own)."""
    src = ctx.sandbox / "risk"
    if not (src / "account.json").is_file():
        raise Skip("the sandbox copy of RISK_HOME holds no account.json")
    dest = ctx.scratch / "risk"
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("*-journal", "*.tmp"))
    return dest


def _strategy_copy(ctx: Context) -> Path:
    src = ctx.sandbox / "strategy"
    if not src.is_dir() or not any(src.iterdir()):
        raise Skip("the sandbox copy of STRATEGY_HOME is empty")
    dest = ctx.scratch / "strategy"
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "_state"))
    return dest


def _read_account(home: Path) -> dict:
    return json.loads((home / "account.json").read_text(encoding="utf-8-sig"))


def _write_account(home: Path, doc: dict | str) -> None:
    text = doc if isinstance(doc, str) else json.dumps(doc, indent=2)
    (home / "account.json").write_text(text, encoding="utf-8")


def _sandbox(ctx: Context) -> tuple[Path, dict[str, str]]:
    """A fresh copy of RISK_HOME and the environment that points at it (the other homes: the sandbox's)."""
    home = _home_copy(ctx)
    return home, _clean(ctx, RISK_HOME=str(home))


def _sandbox_version(ctx: Context, env: dict[str, str]) -> int:
    doc = _status(ctx, env)
    if doc.get("acceptedVersion") is None:
        raise Skip("the sandbox copy of RISK_HOME has nothing accepted")
    return int(doc["acceptedVersion"])


def _changed(doc: dict, key: str, a: object, b: object) -> dict:
    """doc with key set to a, or to b when it is a already (so the file really changes)."""
    return {**doc, key: b if doc.get(key) == a else a}


def _default_limits() -> dict:
    return json.loads((REPO / "backtest" / "config" / "accounts" / "default.json").read_text(encoding="utf-8"))


def _accepted_with(ctx: Context, **changes: object) -> tuple[Path, dict[str, str]]:
    """The sandbox account with every limit set to the shipped default account's (live and paper kept: they must load), then
    changes, accepted with a typed yes: the environment a review then reads it from."""
    home, env = _sandbox(ctx)
    doc = _read_account(home)
    for key, value in _default_limits().items():
        if key not in ("version", "live", "paper"):
            doc[key] = value
    doc.update(changes)
    _write_account(home, doc)
    r = _risk(ctx, "accept", env=env, stdin="yes\n")
    check(r.code == 0, f"risk accept of the edited copy exit {r.code}: {_first(r.err)}",
          "the account's own entries must load as the daily run loads them (guide §6)", "high")
    return home, env


def _sandbox_review(ctx: Context, env: dict[str, str], body: str) -> object:
    """body after PRELUDE with ACC = the account accepted in env's RISK_HOME (risk.api.accepted)."""
    return ctx.api("risk", PRELUDE + "from risk import api\nACC = api.accepted().account\n" + body, env=env)


def _refused(ctx: Context, home: Path, env: dict[str, str], text: str, *expect: str) -> None:
    """account.json replaced by text: `risk check` exits 1 and stderr names each expected fragment."""
    _write_account(home, text)
    r = _risk(ctx, "check", env=env)
    check(r.code == 1, f"risk check exit {r.code} on a bad account.json ({expect[0]})", "a bad file is refused, exit 1 (guide §4, §13)")
    missing = [e for e in expect if e not in r.err]
    check(not missing, f"stderr lacks {missing}: {_first(r.err)}", "name the key path and the problem (guide §4)")


def _tamper(path: Path, sql: str) -> None:
    con = sqlite3.connect(path, isolation_level=None)
    try:
        con.executescript(sql)
    finally:
        con.close()


def _live_facts(ctx: Context, code: str) -> dict:
    """code's JSON, run in the risk manager's environment on the real homes: Skip when there is no portfolio record yet; a facts_for
    that raises otherwise is what the daily run's own call would meet (a defect, not a skip)."""
    got = ctx.api("risk", code, env=_clean(ctx))
    if "raised" in got and "no portfolio record" in got["raised"]:
        raise Skip(f"no live facts on this PC: {got['raised']}")
    check("raised" not in got, f"risk.api.facts_for('live', the newest session) raised {got.get('raised')}",
          "the live run asks the same: fix the adapter or say which data it can't read", "high")
    return got


def _imports(path: Path, names: bool = False) -> set[str]:
    """The modules path imports (absolute imports only); names: `from m import n` gives m.n (n may be a module of package m)."""
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out |= {f"{node.module}.{a.name}" for a in node.names} if names else {node.module}
    return out


# ================================================================================================================================
# Read cases on the real RISK_HOME
# ================================================================================================================================

# guide §7: status --json is one object with home, acceptedVersion, acceptedAt, verified, filesMatch, codeMatch, code, live, paper,
# tradingState, exit 0 "always, even when the files changed"
@case("S1-RK-001", area=AREA, angle="support", title="risk status --json answers with the documented keys",
      expected="exit 0 and one object with exactly the ten keys guide §7 lists", needs=("RISK_HOME",))
def status_keys(ctx: Context) -> None:
    doc = _status(ctx)
    check(set(doc) == STATUS_KEYS, f"keys {sorted(set(doc) ^ STATUS_KEYS)} differ from guide §7", "keep status --json and guide §7 the same")


# guide §8, risk/home.py:233-260: a run needs the files to be the accepted version, the record to verify and (home.py:195) the code
# fingerprinted at accept; status shows the three (cli.py:150-162)
@case("S1-RK-002", area=AREA, angle="support", severity="high", title="The real account is accepted, verifies and its code is the accepted code",
      expected="status --json: verified, filesMatch and codeMatch all true (else the daily run stops with ACCOUNT_NOT_ACCEPTED)",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def status_in_force(ctx: Context) -> None:
    doc = _accepted_status(ctx)
    bad = [k for k in ("verified", "filesMatch", "codeMatch") if doc.get(k) is not True]
    check(not bad, f"status: {', '.join(f'{k}={doc.get(k)}' for k in bad)} (code: {str(doc.get('code'))[:200]})",
          "look at the change (python -m risk accept shows it), then accept it or put the file back (guide §8)")


# guide §7: verify "Walks the record's hash chains ... and that the files are the last accepted version": exit 0, "verify ok"
@case("S1-RK-003", area=AREA, angle="support", severity="high", title="risk verify passes on the real record",
      expected="exit 0, 'verify ok' and a 'strategy code:' line", needs=("RISK_HOME",))
def verify_real(ctx: Context) -> None:
    _accepted_status(ctx)
    r = _risk(ctx, "verify")
    check(r.code == 0 and "verify ok" in r.out, f"verify exit {r.code}: {_first(r.err or r.out)}", "guide §11 (recovery)")
    check("strategy code:" in r.out, "verify ok printed no 'strategy code:' line", "cli.py:200 prints it")


# guide §7: check reads RISK_HOME and the files as a run reads them, says whether they are the accepted version; exit 0 when they read
@case("S1-RK-004", area=AREA, angle="support", title="risk check reads the real files and says they are in force",
      expected="exit 0, 'check ok', 'accepted version N: a run uses it' and a doNotTrade line", needs=("RISK_HOME",))
def check_real(ctx: Context) -> None:
    _accepted_status(ctx)
    r = _risk(ctx, "check")
    check(r.code == 0 and "check ok" in r.out, f"check exit {r.code}: {_first(r.err or r.out)}")
    check(": a run uses it" in r.out, "check does not say the files are in force", "accept the change or put the file back (guide §8)", "high")
    check(any(x.startswith(("doNotTrade:", "warning: doNotTrade")) for x in r.out.splitlines()), "no doNotTrade line", "cli.py:219")


# cli.py:223-235: check warns about doNotTrade symbols the market data store has never listed ("a misspelt one blocks nothing")
@case("S1-RK-005", area=AREA, angle="market", title="Every doNotTrade symbol is one the market data store lists",
      expected="risk check prints no 'warning: doNotTrade names ...' line", needs=("RISK_HOME", "MARKETDATA_HOME"))
def do_not_trade_known(ctx: Context) -> None:
    _accepted_status(ctx)
    r = _risk(ctx, "check")
    line = next((x for x in r.out.splitlines() if x.startswith(("doNotTrade:", "warning: doNotTrade"))), "")
    check(not line.startswith("warning"), line[:240], "fix the spelling in account.json and accept: a misspelt symbol blocks nothing")
    check("does not open" not in line, line[:240], "the store must open for the check", "low")


# guide §7: show-limits prints the accepted limits for live (default), one per line; cli.py:254-286 names the version and the rules
@case("S1-RK-006", area=AREA, angle="support", title="risk show-limits shows the version status shows",
      expected="exit 0; 'accepted version N' equals status's acceptedVersion; trading state, drawdown and surveillance lines",
      needs=("RISK_HOME",))
def show_limits_real(ctx: Context) -> None:
    doc = _accepted_status(ctx)
    r = _risk(ctx, "show-limits")
    check(r.code == 0, f"show-limits exit {r.code}: {_first(r.err)}")
    lines = r.out.splitlines()
    check(lines and lines[0].startswith(f"accepted version {doc['acceptedVersion']} "), "the first line names another version than status")
    check(f"trading state: {doc['tradingState']}" in lines, "the trading state line differs from status")
    for head in ("drawdown:", "surveillance:", "max invested:", "heat cap:", "do not trade:"):
        check(any(x.startswith(head) for x in lines), f"no '{head}' line", "cli.py:267-285")


# guide §7 show-limits [--portfolio NAME]: live or a paper entry's label; cli.py:247-248 refuses another name, naming the choices
@case("S1-RK-007", area=AREA, angle="support", title="show-limits answers for each paper label and refuses an unknown one",
      expected="exit 0 for each paper label status lists; exit 1 naming the choices for 'nosuch'", needs=("RISK_HOME",))
def show_limits_paper(ctx: Context) -> None:
    doc = _accepted_status(ctx)
    for paper in doc.get("paper") or []:
        r = _risk(ctx, "show-limits", "--portfolio", paper["label"])
        check(r.code == 0 and "(paper," in r.out, f"show-limits --portfolio {paper['label']} exit {r.code}: {_first(r.err)}")
    r = _risk(ctx, "show-limits", "--portfolio", "nosuch")
    check(r.code == 1 and "one of live" in r.err, f"an unknown portfolio: exit {r.code}, {_first(r.err)}")


# CLAUDE.md Rules and marketdata section: never print or log a secret
@case("S1-RK-008", area=AREA, angle="security", severity="high", title="No risk command shows a secret the PC holds",
      expected="status, check, verify and show-limits print none of the secret values the PC's environment holds", needs=("RISK_HOME",))
def no_secret_shown(ctx: Context) -> None:
    secrets = [v for k in SECRET_VARS if len(v := ctx.env_real.get(k, "")) >= 4]
    if not secrets:
        raise Skip("no secret is set on this PC to look for")
    full = ctx.env()  # with the secrets: what the scheduled tasks run with
    shown = []
    for args in (("status", "--json"), ("status",), ("check",), ("verify",), ("show-limits",)):
        r = _risk(ctx, *args, env=full)
        shown += [" ".join(args)] if leaked(secrets, r.text) else []
    check(not shown, f"a secret value appears in: {sorted(set(shown))}", "never print a secret (CLAUDE.md)")


# risk/api.py:39-42 (the gate every run passes) and cli.py:150-162 (status) read the same last accepted version
@case("S1-RK-009", area=AREA, angle="architect", title="risk.api.accepted hands back the version status shows",
      expected="api.accepted(): same version as status, and its strategies are status's live and paper strategies", needs=("RISK_HOME",))
def api_accepted_real(ctx: Context) -> None:
    doc = _accepted_status(ctx)
    got = ctx.api("risk", "from risk import api\na = api.accepted()\n"
                  "print(json.dumps({'v': a.version_no, 'sha': a.sha256, 's': list(a.account.strategies)}))", env=_clean(ctx))
    check(got["v"] == doc["acceptedVersion"], f"api.accepted() version {got['v']}, status {doc['acceptedVersion']}")
    names = list(dict.fromkeys([doc["live"]["strategy"], *(p["strategy"] for p in doc["paper"])]))
    check(got["s"] == names, f"api strategies {got['s']}, status names {names}")
    check(re.fullmatch(r"[0-9a-f]{64}", got["sha"] or ""), "the accepted sha256 is not 64 hex digits")


# guide §6 and home.py:195-206: accept records the fingerprint of every strategy the account names; strategy_sdk fingerprint NAME
# prints what accept records (strategy_sdk/cli.py:27); a run stops when they differ
@case("S1-RK-010", area=AREA, angle="security", severity="high", title="The recorded code fingerprints are the strategies' folders now",
      expected="for each strategy the account names: a fingerprint recorded at accept, equal to `strategy_sdk fingerprint NAME`",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def fingerprints_real(ctx: Context) -> None:
    _accepted_status(ctx)
    got = ctx.api("risk", "from risk import api\na = api.accepted()\n"
                  "print(json.dumps({'s': list(a.account.strategies), 'fp': dict(a.fingerprints)}))", env=_clean(ctx))
    missing = [s for s in got["s"] if s not in got["fp"]]
    check(not missing, f"no fingerprint recorded for {missing}", "run python -m risk accept (the run refuses them: home.py:201)")
    for name in got["s"]:
        r = ctx.run("strategy_sdk", "fingerprint", name, env=_clean(ctx))
        check(r.code == 0, f"strategy_sdk fingerprint {name} exit {r.code}: {_first(r.err)}")
        check(r.out.strip() == got["fp"][name], f"{name}: its folder's fingerprint is not the one accepted (the live run stops)",
              "read the change in the strategy's folder, then python -m risk accept")


# ADR 0004 and guide §6: a values file holds {"strategy", "params"} of its own strategy only; "an account limit can never come in
# through it"; account.py:20-21 (the account's keys)
@case("S1-RK-011", area=AREA, angle="architect", title="The accepted values files hold only their strategy's settings, no account limit",
      expected="each accepted values file: keys exactly strategy and params, strategy = its entry's, no params key named like an account limit",
      needs=("RISK_HOME",))
def values_one_place(ctx: Context) -> None:
    _accepted_status(ctx)
    got = ctx.api("risk", "from risk import api\na = api.accepted()\nrefs = [a.account.live, *a.account.paper]\n"
                  "print(json.dumps([[r.values, r.strategy, sorted(a.values[r.values]), a.values[r.values].get('strategy'),"
                  " sorted((a.values[r.values].get('params') or {}))] for r in refs]))", env=_clean(ctx))
    for path, strategy, keys, named, params in got:
        check(keys == ["params", "strategy"], f"{path}: keys {keys}", "only strategy and params (guide §6)")
        check(named == strategy, f"{path}: names strategy {named!r}, its entry runs {strategy!r}")
        clash = sorted(set(params) & LIMIT_NAMES)
        check(not clash, f"{path}: params named like account limits: {clash}", "a limit belongs in account.json (ADR 0004)", "high")


# guide §3, store/sqlite.py:76-93: RISK_HOME absolute, outside OneDrive and the repository
@case("S1-RK-012", area=AREA, angle="security", title="The real RISK_HOME is allowed: absolute, outside OneDrive and the repository",
      expected="risk.home.resolve_home accepts the PC's RISK_HOME", needs=("RISK_HOME",))
def home_allowed(ctx: Context) -> None:
    got = ctx.api("risk", "import os\nfrom risk.home import resolve_home\nfrom risk.store.sqlite import REPO\n"
                  "try:\n    print(json.dumps({'ok': str(resolve_home(os.environ, REPO))}))\n"
                  "except Exception as e:\n    print(json.dumps({'refused': str(e)}))", env=_clean(ctx))
    check("ok" in got, f"RISK_HOME refused: {got.get('refused')}", "setx RISK_HOME C:\\Risk (guide §3)", "high")


# risk/api.py:52-74 (facts_for), ports.py:88-105, checks.py:52-77 (bad facts raise): the facts of the live portfolio on the newest
# session are well formed: NAV and cash finite, each holding once with qty > 0, the index ascending and ending on the session, the
# rebalance days trading days up to it, the surveillance lists not after it with age_days = trading days from their day
# (marketdata.py:72-82), every bucket one of the three, every ADV and close above 0
@case("S1-RK-013", area=AREA, angle="data", severity="high", title="The live portfolio's facts on the newest session are well formed",
      expected="facts_for('live', newest session) passes every structural check the review relies on",
      needs=("RISK_HOME", "PORTFOLIO_HOME", "MARKETDATA_HOME"))
def facts_real(ctx: Context) -> None:
    _accepted_status(ctx)
    code = r'''
import math
from datetime import date
from marketdata.api import MarketData
from risk import api
acc = api.accepted().account
md = MarketData.open()
try:
    asof = md.date
    try:
        f = api.facts_for("live", asof, {}, account=acc, md=md)
    except Exception as e:
        print(json.dumps({"raised": f"{type(e).__name__}: {e}"[:300]}))
        raise SystemExit(0)
    cal = md.calendar()
    p = []
    fin = lambda x: isinstance(x, (int, float)) and math.isfinite(x)
    if not (fin(f.nav) and fin(f.cash)): p.append("NAV or cash not finite")
    t = [h.ticker for h in f.holdings]
    if len(t) != len(set(t)): p.append("a ticker twice")
    p += [f"{h.ticker}: qty not above 0" for h in f.holdings if not h.qty > 0]
    p += [f"{h.ticker}: close not above 0" for h in f.holdings if h.close is not None and not h.close > 0]
    days = [d for d, _ in f.twr]
    if days != sorted(set(days)): p.append("index dates not strictly ascending")
    if not days or days[-1] != asof: p.append("index does not end on the session")
    if not all(fin(v) and v > 0 for _, v in f.twr): p.append("an index value not finite and positive")
    p += [f"rebalance day {d} not a weekday trading day up to the session" for d in sorted(f.rebalance_days)
          if d > asof or date.fromisoformat(d).weekday() > 4 or not cal.is_trading_day(date.fromisoformat(d))]
    s = f.surveillance
    if s.asof is not None:
        if s.asof > asof: p.append("surveillance lists after the session")
        want = len(cal.sessions_between(s.asof, asof)) if s.asof < asof else 0
        if s.age_days != want: p.append(f"surveillance age {s.age_days}, trading days since the lists {want}")
    p += [f"{k}: bucket {v}" for k, v in f.bucket.items() if v not in ("LargeCap", "MidCap", "SmallCap")]
    p += [f"{k}: ADV not above 0" for k, v in f.adv_value.items() if not (fin(v) and v > 0)]
    p += [f"{k}: close not above 0" for k, v in f.closes.items() if not (fin(v) and v > 0)]
    print(json.dumps({"problems": p[:20], "held": len(f.holdings)}))
finally:
    md.close()
'''
    got = _live_facts(ctx, code)
    check(not got["problems"], "; ".join(got["problems"]), "a malformed fact is an adapter fault: fix the adapter or the data")


# guide §5 and architecture §Level 2: cushion cap = 1 at a new high, else clamp(m x (maxDD - dd) / (1 - dd), 0, 1) on the rounded
# drawdown (6 decimals), 0 locks until a restartFrom after the lock; worked out here independently on the live index
@case("S1-RK-014", area=AREA, angle="economist", severity="high", title="The live drawdown cap is the guide's cushion formula on the record's index",
      expected="risk.api.caps on the live facts equals the cushion rule replayed by hand over the same index (to 1e-9)",
      needs=("RISK_HOME", "PORTFOLIO_HOME", "MARKETDATA_HOME"))
def cushion_real(ctx: Context) -> None:
    _accepted_status(ctx)
    code = r'''
from marketdata.api import MarketData
from risk import api
acc = api.accepted().account
d = acc.drawdown
md = MarketData.open()
try:
    try:
        f = api.facts_for("live", md.date, {}, account=acc, md=md)
    except Exception as e:
        print(json.dumps({"raised": f"{type(e).__name__}: {e}"[:300]}))
        raise SystemExit(0)
    c = api.caps(acc, f).drawdown
    print(json.dumps({"kind": d.kind, "maxdd": d.max_drawdown_pct, "m": d.multiplier, "restart": d.restart_from,
                      "twr": [list(p) for p in f.twr], "cap": c.cap, "locked": c.locked}))
finally:
    md.close()
'''
    got = _live_facts(ctx, code)
    if got["kind"] != "cushion":
        raise Skip("the accepted drawdown rule is steps, not the cushion")
    peak, cap, locked, since = 0.0, 1.0, False, None
    for day, value in got["twr"]:
        if locked and got["restart"] and since < got["restart"] <= day:
            peak, locked, since = value, False, None
        peak = max(peak, value)
        dd = round((peak - value) / peak, 6)
        if not locked:
            m, mdd = got["m"], got["maxdd"]
            cap = 1.0 if dd <= 0 else 0.0 if dd >= mdd else round(min(1.0, max(0.0, m * (mdd - dd) / (1 - dd))), 6)
            if cap <= 0:
                locked, since = True, day
    check(abs(cap - got["cap"]) < 1e-9 and locked == got["locked"],
          f"replayed by hand: cap {cap:.6f} locked {locked}; risk: cap {got['cap']:.6f} locked {got['locked']}")


# account.py:18 (bands 2, 5, 10, 20) and ports.py:76-85: the store's BAND list is what the entry block compares; NSE's price bands
# for cash equities are 2, 5, 10 and 20 percent
@case("S1-RK-015", area=AREA, angle="market", title="The newest stored price bands are NSE's bands",
      expected="every band on the newest stored day's BAND list is 2, 5, 10 or 20 (a rights entitlement, -RE, has a 40 of its own)", needs=("MARKETDATA_HOME",))
def bands_real(ctx: Context) -> None:
    code = r'''
from marketdata.api import MarketData
with MarketData.open() as md:
    rows = md.surveillance()
if rows.empty:
    print(json.dumps({"skip": True}))
else:
    day = str(rows.date.max())
    band = rows[(rows.date == day) & (rows.list == "BAND")]
    odd = sorted({str(v) for s, v in zip(band.symbol, band.stage)
                  if "-RE" not in s and str(v).strip() not in ("2", "5", "10", "20", "2.0", "5.0", "10.0", "20.0")})
    print(json.dumps({"day": day, "n": int(len(band)), "odd": odd[:10]}))
'''
    got = ctx.api("marketdata", code, env=_clean(ctx))
    if got.get("skip"):
        raise Skip("no surveillance lists stored yet")
    check(got["n"] > 0, f"no BAND rows on {got['day']}: no buy is blocked by its band", "marketdata update stores the BAND list")
    check(not got["odd"], f"bands other than 2/5/10/20 on {got['day']}: {got['odd']}", "a band of 0 or 1 would block a buy wrongly")


# ports.py Surveillance.of and risk ADR 0015: every ASM name blocks entry, one whose stage NSE's list doesn't show readably (0) too
@case("S1-RK-016", area=AREA, angle="market", title="Every ASM name on the newest lists blocks a buy, whatever its stage",
      expected="the review's surveillance facts for the newest stored day block entry for every ASM name, stage 0 included",
      needs=("MARKETDATA_HOME",))
def asm_stage_zero(ctx: Context) -> None:
    code = r'''
from risk.core.ports import Surveillance
from marketdata.api import MarketData
with MarketData.open() as md:
    rows = md.surveillance()
if rows.empty:
    print(json.dumps({"skip": True}))
else:
    day = str(rows.date.max())
    asm = rows[(rows.date == day) & (rows.list == "ASM")]
    blocked = Surveillance.of(day, {"ASM": dict(zip(asm.symbol, asm.stage))}, 0).entry_blocked
    free = sorted(set(map(str, asm.symbol)) - blocked)
    print(json.dumps({"day": day, "free": free[:15], "n": len(free)}))
'''
    got = ctx.api("risk", code, env=_clean(ctx))
    if got.get("skip"):
        raise Skip("no surveillance lists stored yet")
    check(got["n"] == 0, f"{got['n']} ASM names on {got['day']} (e.g. {got['free']}) do not block a buy", "Surveillance.of must block every ASM name")


# guide §4 surveillance.maxListAgeDays: lists older than this refuse every buy (NO_SURVEILLANCE_DATA); marketdata.py:72-82 age
@case("S1-RK-017", area=AREA, angle="data", title="The stored surveillance lists are fresh enough for the account to buy",
      expected="trading days from the newest stored lists to the newest stored session <= the accepted maxListAgeDays",
      needs=("RISK_HOME", "MARKETDATA_HOME"))
def lists_fresh(ctx: Context) -> None:
    _accepted_status(ctx)
    code = r'''
from marketdata.api import MarketData
from risk import api
from risk.adapters.marketdata import surveillance
acc = api.accepted().account
with MarketData.open() as md:
    asof = md.date
    s = surveillance(md.as_of(asof), asof)
print(json.dumps({"asof": asof, "lists": s.asof, "age": s.age_days, "max": acc.surveillance_max_list_age_days}))
'''
    got = ctx.api("risk", code, env=_clean(ctx))
    check(got["lists"] is not None, "no surveillance lists stored: every buy is refused NO_SURVEILLANCE_DATA", "run marketdata update")
    check(got["age"] <= got["max"], f"lists of {got['lists']} are {got['age']} trading days old on {got['asof']} (limit {got['max']})",
          "run marketdata update; check marketdata status (guide §12)")


# ================================================================================================================================
# The review's rules on synthetic facts (risk.core, the shipped default account)
# ================================================================================================================================

# guide §5: "With maxDD 0.30 and m 3.33: 100% at a new high, 74% at a 10% drawdown, 42% at 20%, 0% at 30%"
@case("S1-RK-020", area=AREA, angle="economist", severity="high", title="Cushion cap at 0, 10, 20 and 30% drawdown",
      expected="caps: 1.0, 0.74, 0.41625 (3.33 x 0.1 / 0.8), 0.0 and locked")
def cushion_steps(ctx: Context) -> None:
    got = _core(ctx, '''
res = []
for v in (1.0, 0.9, 0.8, 0.7):
    c = caps(account(), facts(twr=[("2026-01-01", 1.0), ("2026-01-02", v)])).drawdown
    res.append([c.cap, c.locked])
out(res)
''')
    want = [[1.0, False], [0.74, False], [0.41625, False], [0.0, True]]
    check(all(abs(a[0] - b[0]) < 1e-9 and a[1] == b[1] for a, b in zip(got, want, strict=True)), f"caps {got}, want {want}")


# guide §5 "The floor locks ... flat whatever the market does, until you restart it"; restartFrom after the lock, on or before the
# day: "the peak is reset to the index of that day, the cap goes back to 100%"; "A restartFrom that is not after the lock is ignored"
@case("S1-RK-021", area=AREA, angle="economist", severity="high", title="The 0% lock holds through a recovery and lifts once at restartFrom",
      expected="locked at 0 after -30%, still 0 at a new high; restartFrom after the lock: cap 1.0, peak = that day's index; on the lock "
               "day: ignored")
def cushion_lock(ctx: Context) -> None:
    got = _core(ctx, '''
twr = [("2026-01-01", 1.0), ("2026-01-02", 0.7), ("2026-01-05", 1.2)]
held = caps(account(), facts(twr=twr)).drawdown
twr2 = twr + [("2026-01-06", 0.8)]
r = caps(account(drawdown=dict(DEFAULT["drawdown"], restartFrom="2026-01-06")), facts(twr=twr2)).drawdown
early = caps(account(drawdown=dict(DEFAULT["drawdown"], restartFrom="2026-01-02")), facts(twr=twr2)).drawdown
out([held.cap, held.locked, held.locked_since, r.cap, r.locked, r.peak, early.cap, early.locked])
''')
    check(got[:3] == [0.0, True, "2026-01-02"], f"after -30% then a new high: cap {got[0]}, locked {got[1]} since {got[2]}")
    check(got[3:6] == [1.0, False, 0.8], f"restart: cap {got[3]}, locked {got[4]}, peak {got[5]}", "guide §5 restart")
    check(got[6:] == [0.0, True], f"a restartFrom on the lock's own day is not after it: cap {got[6]}, locked {got[7]}")


# guide §5 "Choosing m": the cap is 100% while the drawdown is at most (m x maxDD - 1) / (m - 1): m 5, maxDD 0.30 holds 100% to 12.5%;
# "At a new high the cap is 100% whatever m is"
@case("S1-RK-022", area=AREA, angle="economist", title="A larger multiplier holds 100% to the guide's drawdown; any m is 100% at a high",
      expected="m=5: cap 1.0 at 10% and 12.5%, 5 x 0.15 / 0.85 at 15%; m=1: cap 1.0 at a new high")
def cushion_multiplier(ctx: Context) -> None:
    got = _core(ctx, '''
m5 = dict(DEFAULT["drawdown"], multiplier=5)
res = [caps(account(drawdown=m5), facts(twr=[("2026-01-01", 1.0), ("2026-01-02", v)])).drawdown.cap for v in (0.9, 0.875, 0.85)]
m1 = dict(DEFAULT["drawdown"], multiplier=1)
res.append(caps(account(drawdown=m1), facts(twr=[("2026-01-01", 1.0), ("2026-01-02", 1.1)])).drawdown.cap)
out(res)
''')
    want = [1.0, 1.0, round(5 * 0.15 / 0.85, 6), 1.0]
    check(all(abs(a - b) < 1e-9 for a, b in zip(got, want, strict=True)), f"caps {got}, want {want}")


# guide §5 volatility cap: min(1, targetPct / (stdev of the last windowDays daily log returns x sqrt(252))); 100% with fewer returns
@case("S1-RK-023", area=AREA, angle="economist", title="The volatility cap is target / realised yearly volatility of the index",
      expected="alternating log returns of realised 30% a year, target 15%: vol cap 0.5 (to 1e-9); 59 returns of a 60-day window: 1.0")
def volatility_cap(ctx: Context) -> None:
    got = _core(ctx, '''
import math
from datetime import date, timedelta
a = 0.30 / math.sqrt(252) / math.sqrt(60 / 59)
d0 = date(2025, 1, 1)
lv, twr = 0.0, []
for i in range(61):
    twr.append(((d0 + timedelta(i)).isoformat(), math.exp(lv)))
    lv += a if i % 2 == 0 else -a
acc = account(volatilityCap={"targetPct": 0.15, "windowDays": 60})
out([caps(acc, facts(twr=twr)).vol, caps(acc, facts(twr=twr[:60])).vol, limits(acc, facts(twr=twr)).invested_cap_pct])
''')
    check(abs(got[0] - 0.5) < 1e-9, f"vol cap {got[0]}, want 0.5")
    check(got[1] == 1.0, f"with 59 returns of a 60-day window the cap is {got[1]}, want 1.0 (guide §5)")
    check(abs(got[2] - 0.5) < 1e-9, f"invested cap {got[2]}: the lowest of maxInvested, drawdown and volatility caps is 0.5")


# guide §10 step 2: the excess over cap x NAV is sold: no-stop holdings first (largest first), then rupees at risk; whole stocks while
# they fit, then one trim; the reason names the cap that binds (RISK_INVESTED_CAP when neither drawdown nor volatility is below 100%)
@case("S1-RK-024", area=AREA, angle="economist", severity="high", title="The cap cut sells the riskiest first, whole then one trim",
      expected="maxInvestedPct 0.53, invested 650k of NAV 1m: BBB (no stop) 500 whole, then AAA (risk 30k > CCC's 15k) trimmed 700")
def cap_cut(ctx: Context) -> None:
    got = _core(ctx, '''
f = facts(holdings=[("AAA", 3000, 100.0, 90.0), ("BBB", 500, 100.0, None), ("CCC", 3000, 100.0, 95.0)])
out(V(review(account(maxInvestedPct=0.53), [], f)))
''')
    want = [["BBB", "SELL", "RISK_SELL", "RISK_INVESTED_CAP", 500, 500, "RISK_INVESTED_CAP"],
            ["AAA", "SELL", "RISK_SELL", "RISK_INVESTED_CAP", 700, 700, "RISK_INVESTED_CAP"]]
    check(got == want, f"verdicts {got}")


# guide §10 step 2 and forced.py:196-212: the drawdown cap binds (reason RISK_DRAWDOWN); the cut counts the strategy's sells first
@case("S1-RK-025", area=AREA, angle="economist", severity="high", title="A drawdown cut names RISK_DRAWDOWN and counts the strategy's sells",
      expected="10% drawdown (cap 0.74), invested 900k: the no-stop holding trimmed 1600; with the strategy selling 1000 CCC: trimmed 600")
def drawdown_cut(ctx: Context) -> None:
    got = _core(ctx, '''
f = facts(holdings=[("AAA", 3000, 100.0, 90.0), ("BBB", 3000, 100.0, None), ("CCC", 3000, 100.0, 95.0)], twr=[("2026-01-01", 1.0), ("2026-01-02", 0.9)])
out([V(review(account(), [], f)), V(review(account(), [S("CCC", 1000)], f))])
''')
    check(got[0] == [["BBB", "SELL", "RISK_SELL", "RISK_DRAWDOWN", 1600, 1600, "RISK_DRAWDOWN"]], f"no strategy sell: {got[0]}")
    check(got[1][0] == ["BBB", "SELL", "RISK_SELL", "RISK_DRAWDOWN", 600, 600, "RISK_DRAWDOWN"] and got[1][1][:3] == ["CCC", "SELL", "APPROVED"],
          f"with the strategy selling 100k: {got[1]}", "the cut measures invested after the strategy's approved sells (guide §10)")


# guide §10 step 2: a held strategy stock on an exitOn list is sold whole (RISK_SURVEILLANCE); a strategy buy of it is RISK_OVERRIDE, a
# smaller strategy sell MERGED (MERGED_INTO_RISK_SELL), a sell at least as large goes out instead; the own part is never sold (warned)
@case("S1-RK-026", area=AREA, angle="market", severity="high", title="Surveillance exits: whole sale, override, merge and the own part",
      expected="GSM holding sold whole; buy RISK_OVERRIDE; sell 100 MERGED; sell 300 APPROVED with no risk sell; own GSM name warned only")
def surveillance_exits(ctx: Context) -> None:
    got = _core(ctx, '''
f = facts(holdings=[("DDD", 300, 100.0, 90.0)], own=["EEE"], s=surv(exit_lists={"GSM": ["DDD", "EEE"]}))
out([V(review(account(), [B("DDD", 100)], f)), V(review(account(), [S("DDD", 100)], f)), V(review(account(), [S("DDD", 300)], f)),
     list(review(account(), [], f).warnings)])
''')
    check(got[0] == [["DDD", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 300, 300, "RISK_SURVEILLANCE"],
                     ["DDD", "BUY", "REFUSED", "RISK_OVERRIDE", 100, 0, "ENTRY"]], f"buy of a GSM holding: {got[0]}")
    check(got[1][1] == ["DDD", "SELL", "MERGED", "MERGED_INTO_RISK_SELL", 100, 0, "EXIT"], f"smaller strategy sell: {got[1]}")
    check(got[2] == [["DDD", "SELL", "APPROVED", None, 300, 300, "EXIT"]], f"strategy sell of the whole holding: {got[2]}")
    check("OWN_PART_FLAGGED:EEE" in got[3], f"warnings {got[3]}: the own part's GSM name is not flagged", "guide §10 warnings")


# guide §4 surveillance.blockEntryBandPct ("this or tighter"), ports.py:52-61 (ASM blocks from stage 1; stage 0 unreadable), guide
# §4 maxListAgeDays (older refuses every buy and makes no surveillance sell, warning SURVEILLANCE_STALE)
@case("S1-RK-027", area=AREA, angle="market", severity="high", title="Surveillance entry blocks: bands, ASM stages and stale lists",
      expected="band 5 refused SURVEILLANCE, band 10 approved, ASM stage 0 (unreadable) and 1 refused (ADR 0015); lists 4 days old: every buy "
               "NO_SURVEILLANCE_DATA, SURVEILLANCE_STALE, GSM holding not sold")
def surveillance_entry(ctx: Context) -> None:
    got = _core(ctx, '''
s = Surveillance.of(DAY, {"ASM": {"CCC": "0", "DDD": "1"}, "BAND": {"AAA": "5", "BBB": "10"}}, 0)
fresh = review(account(), [B("AAA", 300, p=1), B("BBB", 300, p=2), B("CCC", 300, p=3), B("DDD", 300, p=4)], facts(s=s))
stale = review(account(), [B("AAA", 300)], facts(holdings=[("DDD", 300, 100.0, 90.0)], s=surv(exit_lists={"GSM": ["DDD"]}, age=4)))
out([[v[2] + ":" + str(v[3]) for v in V(fresh)], V(stale), list(stale.warnings)])
''')
    check(got[0] == ["REFUSED:SURVEILLANCE", "APPROVED:None", "REFUSED:SURVEILLANCE", "REFUSED:SURVEILLANCE"], f"AAA..DDD: {got[0]}")
    check(got[1] == [["AAA", "BUY", "REFUSED", "NO_SURVEILLANCE_DATA", 300, 0, "ENTRY"]], f"stale lists: {got[1]}")
    check("SURVEILLANCE_STALE" in got[2], f"warnings {got[2]}")


# guide §4 capitalCapInr: buys sized on min(NAV, cap); "A NAV grown past it is never sold down"
@case("S1-RK-028", area=AREA, angle="economist", title="capitalCapInr sizes buys on the lower base and never forces a sale",
      expected="cap 200k, NAV 300k: buy trimmed NAME_CAP to 200 (10% of 200k at 100), base 200k; 290k invested: no risk sell")
def capital_cap(ctx: Context) -> None:
    got = _core(ctx, '''
a = account(capitalCapInr=200000)
r = review(a, [B("AAA", 500)], facts(nav=300000.0))
held = review(a, [], facts(nav=300000.0, holdings=[("BBB", 2900, 100.0, 90.0)]))
out([V(r), r.limits.base_inr, V(held)])
''')
    check(got[0] == [["AAA", "BUY", "TRIMMED", "NAME_CAP", 500, 200, "ENTRY"]] and got[1] == 200000.0, f"buy {got[0]}, base {got[1]}")
    check(got[2] == [], f"a NAV past the capital cap was sold down: {got[2]}", "the cap binds buys only (guide §4)")


# guide §4 cashBufferPct: "a buy and its charges must fit in cash less this share of base, plus today's sale proceeds after charges"
@case("S1-RK-029", area=AREA, angle="economist", title="Cash room: buffer, buy charges and net sale proceeds",
      expected="cash 50k, buffer 2% of 1m, 0.1% buy charges: 299 of 500; with a 200-share sale (0.1% sell charges) and cash 30k: 299")
def cash_room(ctx: Context) -> None:
    got = _core(ctx, '''
a = V(review(account(), [B("AAA", 500)], facts(cash=50000.0, charges=Rate(0.001))))
b = V(review(account(), [B("AAA", 500), S("BBB", 200, p=9)], facts(cash=30000.0, holdings=[("BBB", 200, 100.0, 90.0)], charges=Rate(0.001, 0.001))))
out([a, b])
''')
    check(got[0] == [["AAA", "BUY", "TRIMMED", "CASH", 500, 299, "ENTRY"]], f"cash and buffer: {got[0]}")
    check(["AAA", "BUY", "TRIMMED", "CASH", 500, 299, "ENTRY"] in got[1], f"with the sale's net proceeds: {got[1]}")


# guide §10 step 4: the check order (TRADING_STATE ... MAX_ORDERS_PER_DAY); "A check may only lower the quantity; the verdict names the
# last one that cut it"; a malformed order or a second order for one stock is BAD_ORDER
@case("S1-RK-030", area=AREA, angle="architect", title="The buy chain runs in the guide's order and names the last cut",
      expected="CHECKS names in guide §10's order; a buy cut by name cap then cash names CASH; a repeat ticker and a 0-qty order BAD_ORDER")
def chain_order(ctx: Context) -> None:
    got = _core(ctx, '''
from risk.core.checks import CHECKS
r = review(account(), [B("AAA", 1500), B("BBB", 0, p=2), B("AAA", 10, p=3)], facts(cash=70000.0))
out([[c.name for c in CHECKS], V(r)])
''')
    order = ["TRADING_STATE", "NO_CAPITAL", "DO_NOT_TRADE", "SURVEILLANCE", "NO_STOP", "NO_PRICE", "BAD_STOP", "NAME_CAP", "INVESTED_CAP",
             "HEAT_CAP", "LIQUIDITY", "CASH", "MAX_ORDER", "MIN_ORDER", "MAX_ORDERS_PER_DAY"]
    check(got[0] == order, f"order {got[0]}", "guide §10 and architecture §Level 2 list this order")
    rows = {(v[0], v[4]): v for v in got[1]}
    check(rows[("AAA", 1500)][2:6] == ["TRIMMED", "CASH", 1500, 500], f"AAA 1500: {rows[('AAA', 1500)]}")
    check(rows[("BBB", 0)][3] == "BAD_ORDER" and rows[("AAA", 10)][3] == "BAD_ORDER", f"bad orders: {got[1]}")


# guide §4 minOrder: "A buy of a stock the strategy part does not hold is dropped below the lower of the two"; adjust for a top-up
@case("S1-RK-031", area=AREA, angle="economist", title="Minimum order: the lower of rupees and NAV share, new and top-up",
      expected="NAV 1m: 200 x 100 refused MIN_ORDER (25k); NAV 500k: approved (3% = 15k); top-up of a held name: 50 refused, 150 approved")
def min_order(ctx: Context) -> None:
    got = _core(ctx, '''
f = facts(holdings=[("AAA", 100, 100.0, 90.0)])
out([V(review(account(), [B("BBB", 200)], facts()))[0][2:4], V(review(account(), [B("BBB", 200)], facts(nav=500000.0)))[0][2:4],
     V(review(account(), [B("AAA", 50)], f))[0][2:4], V(review(account(), [B("AAA", 150)], f))[0][2:4]])
''')
    check(got == [["REFUSED", "MIN_ORDER"], ["APPROVED", None], ["REFUSED", "MIN_ORDER"], ["APPROVED", None]], f"{got}")


# guide §4 heatCapPct: open risk (each holding to its stop, no stop = full value) plus the buy's within heatCapPct x base; no stop:
# NO_STOP; a stop at or above the close: BAD_STOP
@case("S1-RK-032", area=AREA, angle="economist", title="Heat cap counts a no-stop holding whole; stops are required and below the close",
      expected="BBB 1000 with no stop (100k of 120k room): a buy at stop 50 trimmed to 400 HEAT_CAP; no stop NO_STOP; stop 100 BAD_STOP")
def heat_cap(ctx: Context) -> None:
    got = _core(ctx, '''
f = facts(holdings=[("BBB", 1000, 100.0, None)])
out([V(review(account(), [B("AAA", 800, stop=50.0)], f))[0], V(review(account(), [B("AAA", 300, stop=None)], f))[0][2:4],
     V(review(account(), [B("AAA", 300, stop=100.0)], f))[0][2:4]])
''')
    check(got[0] == ["AAA", "BUY", "TRIMMED", "HEAT_CAP", 800, 400, "ENTRY"], f"heat: {got[0]}")
    check(got[1] == ["REFUSED", "NO_STOP"] and got[2] == ["REFUSED", "BAD_STOP"], f"no stop {got[1]}, stop at the close {got[2]}")


# guide §4 liquidity: at most the bucket's share of ADV; "no average known is no buy" (NO_ADV warning)
@case("S1-RK-033", area=AREA, angle="market", title="Liquidity caps a buy at the bucket's share of ADV; no ADV is no buy",
      expected="ADV 3m LargeCap 1%: 300 of 500; SmallCap 0.5% of 6m: 300; no ADV: REFUSED LIQUIDITY with NO_ADV:AAA")
def liquidity(ctx: Context) -> None:
    got = _core(ctx, '''
r = review(account(), [B("AAA", 500)], facts(adv={}))
out([V(review(account(), [B("AAA", 500)], facts(adv={"AAA": 3e6}, bucket={"AAA": "LargeCap"})))[0][2:6],
     V(review(account(), [B("AAA", 500)], facts(adv={"AAA": 6e6}, bucket={"AAA": "SmallCap"})))[0][2:6], [V(r)[0][2:4], list(r.warnings)]])
''')
    check(got[0] == ["TRIMMED", "LIQUIDITY", 500, 300] and got[1] == ["TRIMMED", "LIQUIDITY", 500, 300], f"{got[:2]}")
    check(got[2][0] == ["REFUSED", "LIQUIDITY"] and "NO_ADV:AAA" in got[2][1], f"no ADV: {got[2]}")


# architecture §Quality goals 2 "the review is pure and deterministic (verdict order fixed)"; manager.py:110 the verdict order
@case("S1-RK-034", area=AREA, angle="architect", title="The review is deterministic and orders verdicts risk sells, sells, buys by priority",
      expected="the same review twice is equal; verdict order: risk sell, then the sell, then buys by priority whatever the proposal order")
def deterministic(ctx: Context) -> None:
    got = _core(ctx, '''
f = facts(holdings=[("BBB", 300, 100.0, 90.0), ("DDD", 300, 100.0, 90.0)], s=surv(exit_lists={"T2T": ["DDD"]}))
p = [B("CCC", 300, p=2), B("AAA", 300, p=1), S("BBB", 300, p=5)]
a, b = review(account(), p, f), review(account(), list(p), f)
out([a == b, [v[0] for v in V(a)]])
''')
    check(got[0] is True, "two reviews of the same input differ")
    check(got[1] == ["DDD", "BBB", "AAA", "CCC"], f"verdict order {got[1]}")


# risk/core/forced.py:208-210 and checks.py:157-163: a NAV at or below 0 takes no buy and forces no cap cut ("a broken record is no
# reason to sell everything"); bad facts (NaN NAV, a ticker twice) raise (architecture §Level 2 step 2)
@case("S1-RK-035", area=AREA, angle="chaos", title="A broken NAV: no buy, no cap cut; NaN NAV or a doubled ticker raises",
      expected="NAV -50k: buys NO_CAPITAL, warning NO_CAPITAL, no cap sell; NaN NAV and a ticker listed twice raise ValueError")
def broken_nav(ctx: Context) -> None:
    got = _core(ctx, '''
r = review(account(), [B("AAA", 300)], facts(nav=-50000.0, cash=0.0, holdings=[("BBB", 300, 100.0, 90.0)]))
bad = []
for kw in ({"nav": float("nan")}, {"holdings": [("BBB", 1, 100.0, 90.0), ("BBB", 2, 100.0, 90.0)]}):
    try:
        review(account(), [], facts(**kw))
        bad.append("none")
    except ValueError:
        bad.append("ValueError")
out([V(r), list(r.warnings), bad])
''')
    check(got[0] == [["AAA", "BUY", "REFUSED", "NO_CAPITAL", 300, 0, "ENTRY"]] and "NO_CAPITAL" in got[1], f"{got[0]} {got[1]}")
    check(got[2] == ["ValueError", "ValueError"], f"bad facts gave {got[2]}", "an adapter fault must raise, never pass silently")


# guide §4 nameCapPct "One stock's position after a buy ... Trims buys only, never forces a sale"; a stock in no bucket gets SmallCap's
@case("S1-RK-036", area=AREA, angle="market", title="Name cap by bucket counts the held shares and never sells",
      expected="MidCap 8%: 800; held 300 LargeCap: 700 more; unknown bucket: SmallCap 6% = 600 with UNKNOWN_BUCKET; 1500 held: no sale")
def name_cap(ctx: Context) -> None:
    got = _core(ctx, '''
a = review(account(), [B("AAA", 1000), B("BBB", 1000, p=2)], facts(bucket={"AAA": "MidCap"}))
b = review(account(), [B("AAA", 1000)], facts(holdings=[("AAA", 300, 100.0, 90.0)]))
c = review(account(), [], facts(holdings=[("AAA", 1500, 100.0, 90.0)]))
out([[v[5] for v in V(a)], list(a.warnings), V(b)[0][5], V(c)])
''')
    check(got[0] == [800, 600] and "UNKNOWN_BUCKET:BBB" in got[1], f"MidCap and unknown bucket: {got[0]} {got[1]}")
    check(got[2] == 700 and got[3] == [], f"held 300: {got[2]}; above the cap: {got[3]}")


# architecture §Level 2 (Caps): "limits and review refuse caps of another day than the facts' last" (manager.py:253-254)
@case("S1-RK-037", area=AREA, angle="chaos", title="Caps worked out for another day are refused",
      expected="review with caps of 2026-01-01 on facts whose index ends 2026-01-02 raises ValueError")
def stale_caps(ctx: Context) -> None:
    got = _core(ctx, '''
a = account()
old = caps(a, facts(twr=[("2026-01-01", 1.0)]))
try:
    review(a, [], facts(twr=[("2026-01-01", 1.0), ("2026-01-02", 0.9)]), old)
    out("accepted")
except ValueError:
    out("ValueError")
''')
    check(got == "ValueError", f"stale caps were {got}")


# CLAUDE.md "one cost model, portfolio/core/charges.py": the risk manager's charges are the portfolio's; delivery STT is charged on both
# sides, so each side's charges on a notional are at least sttPct of it (portfolio/config/costs.json sttPct)
@case("S1-RK-038", area=AREA, angle="market", title="The review's charges are the portfolio's cost model, STT on both sides",
      expected="risk Charges(None).buy and .sell of 100k equal portfolio.api.charges()'s, each at least sttPct x 100k")
def charges_one_model(ctx: Context) -> None:
    got = ctx.api("risk", '''
from risk.adapters.portfolio import Charges
from portfolio.api import charges, cost_model
c, m = Charges(None), charges(None)
print(json.dumps([c.buy(1e5), c.sell(1e5), float(m.total("BUY", 1e5)), float(m.total("SELL", 1e5)), float(cost_model()["sttPct"])]))
''', env=_clean(ctx))
    buy, sell, pbuy, psell, stt = got
    check(abs(buy - pbuy) < 1e-9 and abs(sell - psell) < 1e-9, "the risk manager's charges differ from the portfolio's cost model")
    check(buy >= stt * 1e5 - 1e-6 and sell >= stt * 1e5 - 1e-6, "a side's charges are below the STT on it", "STT is on both sides")


# ================================================================================================================================
# Architecture: the risk manager's place among the layers (static, on this PC's checkout)
# ================================================================================================================================

# ADR 0001 "It holds account limits only", ADR 0011 "The regime is a strategy idea, and the risk manager has no regimes"
@case("S1-RK-040", area=AREA, angle="architect", severity="low", title="No strategy rule in risk/: no regime, ranking, scoring or ATR",
      expected="no name or short string in risk/core or risk/adapters names a regime, momentum, ranking, score, lookback or ATR "
               "(figures.py reads the signal's own regimeCap for finalCap)")
def no_strategy_rule(ctx: Context) -> None:
    words = re.compile(r"(?i)(regime|momentum|atr_|ranking|score|lookback)")
    found = []
    for path in sorted((ctx.repo / "risk").rglob("*.py")):
        if ".venv" in path.parts or path.parent.name not in ("core", "adapters"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 40 else (
                node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None)
            if text and words.search(text) and not (path.name == "figures.py" and text in ("regime", "regimeCap")):
                found.append(f"{path.relative_to(ctx.repo).as_posix()}:{node.lineno} {text}")
    check(not found, f"strategy terms in risk/: {sorted(set(found))[:8]}", "move the figure to the strategy or drop it (ADR 0001, 0011)")


# CLAUDE.md risk: "risk/core/ imports only the standard library; risk/ imports nothing from app/, backtest/ or hpo/, and portfolio.api /
# marketdata.api only in risk/adapters/"
@case("S1-RK-041", area=AREA, angle="architect", title="risk/ imports only what CLAUDE.md allows",
      expected="risk/core: stdlib and risk.core only; nothing of app, backtest or hpo; the portfolio and market data only as portfolio.api "
               "and marketdata.api, in risk/adapters")
def risk_imports(ctx: Context) -> None:
    import sys

    bad = []
    for path in sorted((ctx.repo / "risk").rglob("*.py")):
        if ".venv" in path.parts:
            continue
        rel = path.relative_to(ctx.repo).as_posix()
        for mod in _imports(path):
            top = mod.split(".")[0]
            layer = top in ("app", "backtest", "hpo")
            core = rel.startswith("risk/core/") and top not in sys.stdlib_module_names and not mod.startswith("risk.core")
            other = top in ("portfolio", "marketdata") and (not rel.startswith("risk/adapters/") or mod not in ("portfolio.api", "marketdata.api"))
            if layer or core or other:
                bad.append(f"{rel}: {mod}")
    check(not bad, f"imports outside the rule: {bad[:8]}", "ask the layer's api for the figure (Deba's layer rule)")


# CLAUDE.md Engine: "the Engine asks the other layers only through their api.py"
@case("S1-RK-042", area=AREA, angle="architect", title="The Engine asks the risk manager through risk.api only",
      expected="no module under app/ imports a risk module other than risk.api")
def engine_uses_api(ctx: Context) -> None:
    bad = []
    for path in sorted((ctx.repo / "app").rglob("*.py")):
        if {".venv", "data"} & set(path.relative_to(ctx.repo / "app").parts):
            continue
        bad += [f"{path.relative_to(ctx.repo).as_posix()}: {m}" for m in _imports(path, names=True)
                if m.split(".")[0] == "risk" and m != "risk.api" and not m.startswith("risk.api.")]
    check(not bad, f"{bad[:8]}")


# CONVENTIONS §16 (risk/errors.py row): the risk manager's copy keeps app/cli.py's codes; guide §13: risk commands exit 0 or 1 only
@case("S1-RK-043", area=AREA, angle="architect", title="risk/errors.py keeps app/cli.py's exit codes",
      expected="risk.errors OK and FAILED equal app.cli's OK and FAILED")
def exit_codes_copy(ctx: Context) -> None:
    def consts(path: Path) -> dict[str, int]:
        found = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
                found |= {t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)}
        return found

    risk, app = consts(ctx.repo / "risk" / "errors.py"), consts(ctx.repo / "app" / "cli.py")
    check(all(risk.get(k) == app.get(k) is not None for k in ("OK", "FAILED")), f"risk {risk}, app {[(k, app.get(k)) for k in ('OK', 'FAILED')]}")


# CLAUDE.md Outputs: "<ENGINE_HOME>/signals/signals_<asOf>.json"; doc/app/guide.md:23 (app\data\risk moved into ENGINE_HOME on Dec 28)
@case("S1-RK-044", area=AREA, angle="support", title="The risk guide sends Deba to the Engine's signal folder",
      expected="doc/risk/guide.md names ENGINE_HOME's signals folder for the orders to place, and no app\\data\\risk path")
def guide_paths(ctx: Context) -> None:
    text = (ctx.repo / "doc" / "risk" / "guide.md").read_text(encoding="utf-8")
    old = sorted(set(re.findall(r"app\\data\\risk[^\s`|]*", text)))
    check(not old, f"guide §9 still names {old}", "ENGINE_HOME\\signals\\signals_<asOf>.json and the paper folders in ENGINE_HOME (CLAUDE.md)")


# guide §7 lists the commands; risk/cli.py:53-64 is what the parser offers
@case("S1-RK-045", area=AREA, angle="support", severity="low", title="Every risk command the parser offers is in the guide's table",
      expected="risk --help lists accept, status, verify, check, show-limits and health; guide §7 describes each")
def guide_commands(ctx: Context) -> None:
    r = _risk(ctx, "--help")
    check(r.code == 0, f"--help exit {r.code}")
    offered = [c for c in SUB_COMMANDS if c in r.out]
    text = (ctx.repo / "doc" / "risk" / "guide.md").read_text(encoding="utf-8")
    section = text.split("## 7. Commands", 1)[-1].split("## 8.", 1)[0]
    missing = [c for c in offered if f"`{c}" not in section]
    check(not missing, f"guide §7 lacks {missing}", "add `python -m risk health [--json] [--ci] [--dry-run]` to guide §7 and CLAUDE.md")


# ================================================================================================================================
# Sandbox: a copy of RISK_HOME per case
# ================================================================================================================================

# guide §8: a change to account.json that is not accepted: the run writes nothing; verify exit 1 naming the file; status exit 0,
# filesMatch false; check exit 0 saying it changed; risk.api.accepted raises NotAccepted naming the file (home.py:254-256)
@case("S1-RK-050", area=AREA, angle="support", severity="high", writes=True, title="An edited account.json is not used until accepted",
      expected="verify 1 naming account.json; status 0 filesMatch false; check 0 'changed since accepted version'; api.accepted NotAccepted",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def edit_not_accepted(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    _sandbox_version(ctx, env)
    _write_account(home, _changed(_read_account(home), "heatCapPct", 0.11, 0.10))
    r = _risk(ctx, "verify", env=env)
    check(r.code == 1 and "account.json" in r.err and "risk accept" in r.err, f"verify exit {r.code}: {_first(r.err or r.out)}")
    check(_status(ctx, env)["filesMatch"] is False, "status says the edited files match")
    c = _risk(ctx, "check", env=env)
    check(c.code == 0 and "changed since accepted version" in c.out, f"check exit {c.code}: {_first(c.err or c.out)}")
    got = ctx.api("risk", NOT_ACCEPTED, env=env)
    check(got != "accepted" and "account.json" in str(got), f"api.accepted(): {str(got)[:200]}", "the gate every run passes (ADR 0007)")


# app/services/run.py:529-538 (check_config: `--check` asks risk.api.accepted first) and run.py:1-5: an unaccepted change stops the
# run with exit 1; stage.py:95-108 prints "check FAILED" naming it
@case("S1-RK-051", area=AREA, angle="architect", severity="high", writes=True, title="The Engine's run --check stops on an unaccepted account",
      expected="python -m app run --check: exit 1, stderr names account.json changed since the accepted version",
      needs=("RISK_HOME", "STRATEGY_HOME", "ENGINE_HOME"))
def engine_stops(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    _sandbox_version(ctx, env)
    _write_account(home, _changed(_read_account(home), "cashBufferPct", 0.03, 0.02))
    r = ctx.run("app", "run", "--check", env=env, timeout=600)
    check(r.code == 1, f"app run --check exit {r.code}: {_first(r.err or r.out)}", "the run must stop before anything else (guide §8)")
    check("account.json" in r.err and "changed since accepted" in r.err, f"stderr: {_first(r.err)}", "name the changed file")


# guide §6: a change to a values file also needs accept; verify names the file (cli.py:191-193)
@case("S1-RK-052", area=AREA, angle="support", writes=True, title="An edited values file is named and needs accept",
      expected="risk verify exit 1 naming the values file; status filesMatch false", needs=("RISK_HOME", "STRATEGY_HOME"))
def values_edit(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    _sandbox_version(ctx, env)
    rel = _read_account(home)["live"]["values"]
    path = home / rel
    path.write_text(path.read_text(encoding="utf-8-sig") + "\n", encoding="utf-8")
    r = _risk(ctx, "verify", env=env)
    check(r.code == 1 and rel in r.err, f"verify exit {r.code}: {_first(r.err or r.out)}")
    check(_status(ctx, env)["filesMatch"] is False, "status says the edited values file matches")


# guide §7 accept: "anything but yes" is exit 1 and nothing recorded; cli.py:122-125 (end of input is no)
@case("S1-RK-053", area=AREA, angle="security", severity="high", writes=True, title="Only a typed 'yes' accepts",
      expected="answers '', 'no', 'y', 'YES', 'yes please': exit 1 'not accepted: nothing recorded', the version unchanged",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def only_yes(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    before = _sandbox_version(ctx, env)
    _write_account(home, _changed(_read_account(home), "maxOrdersPerDay", 7, 8))
    for answer in ("", "no\n", "y\n", "YES\n", "yes please\n"):
        r = _risk(ctx, "accept", env=env, stdin=answer)
        check(r.code == 1 and "not accepted: nothing recorded" in r.err, f"answer {answer!r}: exit {r.code}, {_first(r.err)}")
    check(_sandbox_version(ctx, env) == before, "a version was recorded without a typed yes")


# guide §7 accept: prints the change (a diff per changed file) against the last accepted version, asks, records the next version;
# "backup risk_<day>.sqlite"; verify then passes (cli.py:99-130)
@case("S1-RK-054", area=AREA, angle="support", severity="high", writes=True, title="accept shows the diff, takes a typed yes and records it",
      expected="the diff names account.json against the accepted version before the prompt; exit 0 'accepted version N+1'; a backup "
               "risk_<IST day>.sqlite; status filesMatch true; verify 0", needs=("RISK_HOME", "STRATEGY_HOME"))
def accept_yes(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    before = _sandbox_version(ctx, env)
    _write_account(home, _changed(_read_account(home), "maxOrdersPerDay", 7, 8))
    r = _risk(ctx, "accept", env=env, stdin="yes\n")
    check(r.code == 0, f"accept exit {r.code}: {_first(r.err)}")
    head = r.out.split("Type yes to accept:", 1)[0]
    check(f"--- account.json (accepted version {before})" in head and "+++ account.json (current)" in head,
          "the diff against the accepted version is not shown before the question", "ADR 0007")
    check(f"accepted version {before + 1} " in r.out, f"no 'accepted version {before + 1}' line")
    day = now_ist().date().isoformat()
    check((home / "backups" / f"risk_{day}.sqlite").is_file(), f"no backups/risk_{day}.sqlite", "guide §7: a copy after every accept")
    check(_status(ctx, env)["filesMatch"] is True and _risk(ctx, "verify", env=env).code == 0, "after accept the files do not verify")


# guide §7 accept "Exit 0: accepted, or nothing to accept"; cli.py:112-114
@case("S1-RK-055", area=AREA, angle="support", writes=True, title="Accepting unchanged files asks nothing and records nothing",
      expected="exit 0 'nothing to accept', no prompt, the version unchanged", needs=("RISK_HOME", "STRATEGY_HOME"))
def nothing_to_accept(ctx: Context) -> None:
    _, env = _sandbox(ctx)
    before = _sandbox_version(ctx, env)
    if _status(ctx, env)["filesMatch"] is not True:
        raise Skip("the sandbox's files differ from their accepted version already")
    r = _risk(ctx, "accept", env=env, stdin="")
    check(r.code == 0 and "nothing to accept" in r.out and "Type yes" not in r.out, f"exit {r.code}: {_first(r.out or r.err)}")
    check(_sandbox_version(ctx, env) == before, "a version was recorded for unchanged files")


# guide §8 fix: "or put the file back as it was": the same bytes verify again
@case("S1-RK-056", area=AREA, angle="support", writes=True, title="Putting the file back as it was makes it accepted again",
      expected="edit, verify 1; restore the same bytes, verify 0", needs=("RISK_HOME", "STRATEGY_HOME"))
def put_back(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    _sandbox_version(ctx, env)
    if _risk(ctx, "verify", env=env).code != 0:
        raise Skip("the sandbox copy does not verify to begin with")
    raw = (home / "account.json").read_bytes()
    (home / "account.json").write_bytes(raw + b"\n")
    check(_risk(ctx, "verify", env=env).code == 1, "an extra newline was not seen as a change")
    (home / "account.json").write_bytes(raw)
    r = _risk(ctx, "verify", env=env)
    check(r.code == 0, f"the restored file does not verify: {_first(r.err)}")


# CLAUDE.md "A strategy's code runs only in its own process: an allowlisted environment (no secret, no *_HOME)"; ADR 0014 "The secrets
# and the homes ... are left out of its environment". The marker the strategy writes holds variable names only, never a value.
@case("S1-RK-057", area=AREA, angle="security", severity="high", writes=True, title="risk accept runs no strategy code with the secrets in reach",
      expected="a strategy imported during accept sees no ANGEL_*/SMTP_* variable and no home of the system but STRATEGY_HOME (answer 'no')",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def accept_isolation(ctx: Context) -> None:
    home, _ = _sandbox(ctx)
    strategies = _strategy_copy(ctx)
    name = _read_account(home)["live"]["strategy"]
    module = strategies / name / "strategy.py"
    if not module.is_file():
        raise Skip(f"no {name}/strategy.py in the sandbox's STRATEGY_HOME")
    marker = ctx.scratch / "seen_env.json"
    module.write_text(module.read_text(encoding="utf-8") + (
        "\n\nimport os as _campaign_os\nimport json as _campaign_json\n"
        f"with open({str(marker)!r}, 'w', encoding='utf-8') as _campaign_f:\n"
        "    _campaign_json.dump(sorted(k for k in _campaign_os.environ if k.startswith(('ANGEL_', 'SMTP_')) or k.endswith('_HOME')), _campaign_f)\n"),
        encoding="utf-8")
    # the PC's secrets left out (_clean) and one placeholder put in: what the strategy sees is shown by name, and no real secret is in
    # reach of the edited code
    env = _clean(ctx, RISK_HOME=str(home), STRATEGY_HOME=str(strategies), ANGEL_API_KEY="campaign-placeholder-not-a-secret")
    r = _risk(ctx, "accept", env=env, stdin="no\n")
    if not marker.exists():
        check(r.code == 1, f"accept exit {r.code} and the strategy did not run: {_first(r.err)}")
        return
    bad = [k for k in json.loads(marker.read_text(encoding="utf-8")) if k in SECRET_VARS or k.startswith(("ANGEL_", "SMTP_"))
           or (k in HOMES and k != "STRATEGY_HOME")]
    check(not bad, f"strategy code ran inside risk accept (before the typed yes) and saw {bad}",
          "load the entries in a process with the Engine's allowlisted environment (ADR 0014), after the diff is shown")


# guide §6: "an edit to a strategy's folder in STRATEGY_HOME stops the run, naming the strategy, until you accept again"; status shows it
@case("S1-RK-058", area=AREA, angle="security", severity="high", writes=True, title="An edited strategy folder is caught by the code lock",
      expected="status --json codeMatch false naming the strategy; accept's diff labels the '(strategy code fingerprint)' change",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def code_lock(ctx: Context) -> None:
    home, _ = _sandbox(ctx)
    strategies = _strategy_copy(ctx)
    name = _read_account(home)["live"]["strategy"]
    folder = strategies / name
    if not folder.is_dir():
        raise Skip(f"no {name} folder in the sandbox's STRATEGY_HOME")
    (folder / "campaign_note.txt").write_text("an edit\n", encoding="utf-8")
    env = _clean(ctx, RISK_HOME=str(home), STRATEGY_HOME=str(strategies))
    doc = _status(ctx, env)
    check(doc["codeMatch"] is False and name in str(doc["code"]), f"codeMatch {doc['codeMatch']}: {str(doc['code'])[:200]}")
    r = _risk(ctx, "accept", env=env, stdin="no\n")
    check(f"code:{name} (strategy code fingerprint)" in r.out, "accept's diff does not label the strategy's code change", "cli.py:119")


# guide §4 "an unknown key, a key given twice, a wrong type or a value out of range is refused by its path ... every problem is listed
# at once. A half-saved file is refused as not valid JSON"; account.py messages
@case("S1-RK-060", area=AREA, angle="chaos", severity="high", writes=True, title="Malformed account.json: types and ranges refused by path",
      expected="heatCapPct 0, cashBufferPct 1.5, maxInvestedPct '1.0', maxOrderInr -5, maxOrdersPerDay 0 and 1.5: check 1, each by path",
      needs=("RISK_HOME",))
def malformed_ranges(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    base = _read_account(home)
    cases = [("heatCapPct", 0, "heatCapPct: must be a fraction in (0, 1]"), ("cashBufferPct", 1.5, "cashBufferPct: must be a fraction"),
             ("maxInvestedPct", "1.0", "maxInvestedPct: must be a number"), ("maxOrderInr", -5, "maxOrderInr: must be > 0 or null"),
             ("maxOrdersPerDay", 0, "maxOrdersPerDay: must be >= 1 or null"), ("maxOrdersPerDay", 1.5, "maxOrdersPerDay: must be a whole number")]
    for key, value, message in cases:
        _refused(ctx, home, env, json.dumps({**base, key: value}, indent=2), message)


@case("S1-RK-061", area=AREA, angle="chaos", severity="high", writes=True, title="Malformed account.json: structure, keys and JSON",
      expected="unknown key, a key twice, a missing key, NaN, 1e400, a trailing comma, a list: check 1, each named; two faults listed at once",
      needs=("RISK_HOME",))
def malformed_structure(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    base = {**_read_account(home), "heatCapPct": 0.12}
    text = json.dumps(base, indent=2)
    _refused(ctx, home, env, json.dumps({**base, "heatCapPCT": 0.1}), "unknown key: heatCapPCT")
    _refused(ctx, home, env, text[:-1].rstrip() + ',\n  "heatCapPct": 0.1\n}', "heatCapPct: given twice")
    _refused(ctx, home, env, json.dumps({k: v for k, v in base.items() if k != "doNotTrade"}), "doNotTrade: missing")
    _refused(ctx, home, env, text.replace('"heatCapPct": 0.12', '"heatCapPct": NaN', 1), "not valid JSON")
    _refused(ctx, home, env, text.replace('"heatCapPct": 0.12', '"heatCapPct": 1e400', 1), "heatCapPct: number too large")
    _refused(ctx, home, env, text[:-1].rstrip() + ",\n}", "not valid JSON (line")
    _refused(ctx, home, env, "[]", "must be a JSON object")
    _refused(ctx, home, env, json.dumps({**base, "heatCapPct": 0, "cashBufferPct": 2}), "(2 problems)", "heatCapPct:", "cashBufferPct:")


@case("S1-RK-062", area=AREA, angle="chaos", severity="high", writes=True, title="Malformed account.json: the drawdown block",
      expected="maxDrawdownPct 1.0, multiplier 0, kind 'ladder', a steps key on the cushion, steps whose last level is not 0, "
               "restartFrom 2026-02-30: check 1, each by path", needs=("RISK_HOME",))
def malformed_drawdown(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    base = _read_account(home)
    cushion = {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": None}
    steps = {"kind": "steps", "levels": [{"drawdownPct": 0.1, "maxInvestedPct": 0.5}], "reRiskAfterWeeks": 2, "rungsPerWeek": 1}
    for dd, message in (({**cushion, "maxDrawdownPct": 1.0}, "drawdown.maxDrawdownPct: must be a fraction in (0, 1)"),
                        ({**cushion, "multiplier": 0}, "drawdown.multiplier: must be > 0"),
                        ({**cushion, "kind": "ladder"}, 'drawdown.kind: must be "cushion" or "steps"'),
                        ({**cushion, "levels": []}, "unknown key: drawdown.levels"),
                        (steps, "the last level must be 0"),
                        ({**cushion, "restartFrom": "2026-02-30"}, "drawdown.restartFrom: must be a date")):
        _refused(ctx, home, env, json.dumps({**base, "drawdown": dd}), message)


@case("S1-RK-063", area=AREA, angle="security", severity="high", writes=True, title="Malformed account.json: lists, symbols and paths",
      expected="band 3, exitOn ASM, doNotTrade 'infy' and a symbol twice, values '../', a paper label repeated in another case, "
               "startCapitalInr on live: check 1, each by path", needs=("RISK_HOME",))
def malformed_lists(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    base = _read_account(home)
    surv, live = base["surveillance"], base["live"]
    paper = {"strategy": live["strategy"], "pin": live["pin"], "values": "values/campaign_x.json", "startCapitalInr": 100000}
    for change, message in (({"surveillance": {**surv, "blockEntryBandPct": 3}}, "surveillance.blockEntryBandPct: must be one of 2, 5, 10, 20"),
                            ({"surveillance": {**surv, "exitOn": ["ASM"]}}, 'surveillance.exitOn[0]: must be one of "GSM", "T2T"'),
                            ({"doNotTrade": ["infy"]}, "doNotTrade[0]: must be an NSE symbol in capitals"),
                            ({"doNotTrade": ["INFY", "INFY"]}, "INFY listed twice"),
                            ({"live": {**live, "values": "values/../account.json"}}, "live.values: must be a .json path under values/"),
                            ({"paper": [paper, {**paper, "values": "values/CAMPAIGN_X.json"}]}, "is already a paper entry"),
                            ({"live": {**live, "startCapitalInr": 100000}}, "live.startCapitalInr: not allowed on live")):
        _refused(ctx, home, env, json.dumps({**base, **change}), message)


# home.py:137 ENCODING utf-8-sig and guide §4 "Write it in Notepad and save it as UTF-8": a byte order mark is read
@case("S1-RK-064", area=AREA, angle="support", writes=True, title="An account.json saved by Notepad with a byte order mark reads",
      expected="check exit 0 'check ok' (it reads)", needs=("RISK_HOME",))
def bom(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    text = (home / "account.json").read_text(encoding="utf-8-sig")
    (home / "account.json").write_text("\ufeff" + text, encoding="utf-8")
    r = _risk(ctx, "check", env=env)
    check(r.code == 0 and "check ok" in r.out, f"a BOM made check exit {r.code}: {_first(r.err)}")


# ADR 0004 and guide §6: "An unknown key ... stops the run naming the file and the key, so an account limit can never come in through it";
# guide §6: accept refuses, before it asks, "settings it does not allow"
@case("S1-RK-065", area=AREA, angle="security", severity="high", writes=True, title="An account limit put into a values file is refused at accept",
      expected="params.heatCapPct in the live values file: accept exit 1 naming the key, before the question; no version recorded",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def limit_in_values(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    before = _sandbox_version(ctx, env)
    rel = _read_account(home)["live"]["values"]
    doc = json.loads((home / rel).read_text(encoding="utf-8-sig"))
    doc.setdefault("params", {})["heatCapPct"] = 0.5
    (home / rel).write_text(json.dumps(doc), encoding="utf-8")
    r = _risk(ctx, "accept", env=env, stdin="yes\n")
    check(r.code == 1 and "heatCapPct" in r.err, f"accept exit {r.code}: {_first(r.err)}")
    check("Type yes" not in r.out, "the question was asked for a file the run would refuse", "guide §6: refused before it asks")
    check(_sandbox_version(ctx, env) == before, "a version was recorded")


# guide §4 doNotTrade "Never bought"; end to end: the owner's edit, accept, then the review under what was accepted
@case("S1-RK-070", area=AREA, angle="market", severity="high", writes=True, title="doNotTrade, accepted, refuses the buy",
      expected="doNotTrade [AAA] accepted: a buy of AAA REFUSED DO_NOT_TRADE, a buy of BBB APPROVED", needs=("RISK_HOME", "STRATEGY_HOME"))
def do_not_trade_e2e(ctx: Context) -> None:
    _, env = _accepted_with(ctx, doNotTrade=["AAA"])
    got = _sandbox_review(ctx, env, 'out(V(review(ACC, [B("AAA", 300), B("BBB", 300, p=2)], facts())))')
    check(got == [["AAA", "BUY", "REFUSED", "DO_NOT_TRADE", 300, 0, "ENTRY"], ["BBB", "BUY", "APPROVED", None, 300, 300, "ENTRY"]], f"{got}")


# cli.py:223-235 and guide §7 check: "warns about doNotTrade symbols the market data store has never listed"
@case("S1-RK-071", area=AREA, angle="support", writes=True, title="check warns about a doNotTrade symbol the store never listed",
      expected="doNotTrade [CAMPAIGNZZQ]: check exit 0 with 'warning: doNotTrade names CAMPAIGNZZQ'",
      needs=("RISK_HOME", "MARKETDATA_HOME"))
def do_not_trade_typo(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    _write_account(home, {**_read_account(home), "doNotTrade": ["CAMPAIGNZZQ"]})
    r = _risk(ctx, "check", env=env)
    line = next((x for x in r.out.splitlines() if "doNotTrade" in x), _first(r.err))
    check(r.code == 0 and "warning: doNotTrade names CAMPAIGNZZQ" in r.out, f"exit {r.code}: {line[:240]}")


# guide §4 tradingState and architecture §Level 2 trading states: sellsOnly refuses buys, makes sells and risk sells
@case("S1-RK-072", area=AREA, angle="market", severity="high", writes=True, title="sellsOnly, accepted: no buy, sells and risk sells go out",
      expected="risk sell of the T2T holding, the strategy sell APPROVED, the buy REFUSED TRADING_STATE; show-limits 'trading state: sellsOnly'",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def sells_only(ctx: Context) -> None:
    _, env = _accepted_with(ctx, tradingState="sellsOnly")
    got = _sandbox_review(ctx, env, '''
f = facts(holdings=[("BBB", 300, 100.0, 90.0), ("DDD", 300, 100.0, 90.0)], s=surv(exit_lists={"T2T": ["DDD"]}))
out(V(review(ACC, [B("AAA", 300), S("BBB", 100)], f)))
''')
    check(got == [["DDD", "SELL", "RISK_SELL", "RISK_SURVEILLANCE", 300, 300, "RISK_SURVEILLANCE"], ["BBB", "SELL", "APPROVED", None, 100, 100, "EXIT"],
                  ["AAA", "BUY", "REFUSED", "TRADING_STATE", 300, 0, "ENTRY"]], f"{got}")
    check("trading state: sellsOnly" in _risk(ctx, "show-limits", env=env).out, "show-limits does not show sellsOnly")


# guide §4 halted: "no order at all, the risk manager's own sells included (their verdicts still show what it would have sold)"
@case("S1-RK-073", area=AREA, angle="market", severity="high", writes=True, title="halted, accepted: no order at all, risk sells shown",
      expected="every verdict REFUSED TRADING_STATE, the risk sell keeps its RISK_SURVEILLANCE reason, no order", needs=("RISK_HOME", "STRATEGY_HOME"))
def halted(ctx: Context) -> None:
    _, env = _accepted_with(ctx, tradingState="halted")
    got = _sandbox_review(ctx, env, '''
f = facts(holdings=[("BBB", 300, 100.0, 90.0), ("DDD", 300, 100.0, 90.0)], s=surv(exit_lists={"GSM": ["DDD"]}))
r = review(ACC, [B("AAA", 300), S("BBB", 100)], f)
out([V(r), len(r.orders)])
''')
    check(got[0] == [["DDD", "SELL", "REFUSED", "TRADING_STATE", 300, 0, "RISK_SURVEILLANCE"], ["BBB", "SELL", "REFUSED", "TRADING_STATE", 100, 0, "EXIT"],
                     ["AAA", "BUY", "REFUSED", "TRADING_STATE", 300, 0, "ENTRY"]] and got[1] == 0, f"{got}")


# risk/health.py:3-4 "the trading state (halted is degraded: no buys)"; health exit 0 for degraded (CODES)
@case("S1-RK-074", area=AREA, angle="support", writes=True, title="risk health says degraded while halted",
      expected="risk health --json: the 'trading state' check degraded, exit 0", needs=("RISK_HOME", "STRATEGY_HOME"))
def health_halted(ctx: Context) -> None:
    _, env = _accepted_with(ctx, tradingState="halted")
    r = _risk(ctx, "health", "--json", env=env)
    state = next((c for c in r.json()["checks"] if c["name"] == "trading state"), {})
    check(state.get("status") == "degraded" and r.code == 0, f"trading state {state.get('status')}, exit {r.code}")


# guide §4 maxOrderInr "The largest buy in rupees"
@case("S1-RK-075", area=AREA, angle="economist", severity="high", writes=True, title="maxOrderInr, accepted, trims a buy",
      expected="maxOrderInr 30000: a 500-share buy at 100 TRIMMED MAX_ORDER to 300", needs=("RISK_HOME", "STRATEGY_HOME"))
def max_order(ctx: Context) -> None:
    _, env = _accepted_with(ctx, maxOrderInr=30000)
    got = _sandbox_review(ctx, env, 'out(V(review(ACC, [B("AAA", 500)], facts())))')
    check(got == [["AAA", "BUY", "TRIMMED", "MAX_ORDER", 500, 300, "ENTRY"]], f"{got}")


# guide §4 maxOrdersPerDay: "Buys past this count in a day are dropped; the strategy's sells count toward it but are never dropped; the
# risk manager's own sells do not count"
@case("S1-RK-076", area=AREA, angle="economist", severity="high", writes=True, title="maxOrdersPerDay, accepted, drops the late buys",
      expected="limit 2: risk sell (not counted), the strategy sell and the priority-1 buy approved, the priority-2 buy MAX_ORDERS_PER_DAY",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def max_orders(ctx: Context) -> None:
    _, env = _accepted_with(ctx, maxOrdersPerDay=2)
    got = _sandbox_review(ctx, env, '''
f = facts(holdings=[("BBB", 300, 100.0, 90.0), ("DDD", 300, 100.0, 90.0)], s=surv(exit_lists={"GSM": ["DDD"]}))
out([[v[0], v[2], v[3]] for v in V(review(ACC, [B("CCC", 300, p=2), B("AAA", 300, p=1), S("BBB", 300, p=5)], f))])
''')
    check(got == [["DDD", "RISK_SELL", "RISK_SURVEILLANCE"], ["BBB", "APPROVED", None], ["AAA", "APPROVED", None],
                  ["CCC", "REFUSED", "MAX_ORDERS_PER_DAY"]], f"{got}")


# guide §5 restart, end to end: set restartFrom and accept; "On that day the peak is reset ... the cap goes back to 100%"
@case("S1-RK-077", area=AREA, angle="economist", writes=True, title="A restartFrom, accepted, lifts the 0% lock",
      expected="lock on 2026-01-02 (-30%); restartFrom 2026-01-05 accepted: cap 1.0 on 2026-01-05", needs=("RISK_HOME", "STRATEGY_HOME"))
def restart_e2e(ctx: Context) -> None:
    dd = {**_default_limits()["drawdown"], "restartFrom": "2026-01-05"}
    _, env = _accepted_with(ctx, drawdown=dd)
    got = _sandbox_review(ctx, env, '''
c = caps(ACC, facts(twr=[("2026-01-01", 1.0), ("2026-01-02", 0.7), ("2026-01-05", 0.72)])).drawdown
out([c.cap, c.locked, c.peak])
''')
    check(got == [1.0, False, 0.72], f"cap {got[0]}, locked {got[1]}, peak {got[2]}")


# store/sqlite.py:7-12 and guide §11: a hand edit is caught by verify, every write is refused, the run is not accepted
@case("S1-RK-080", area=AREA, angle="chaos", severity="high", writes=True, title="A hand-edited risk.sqlite row is caught",
      expected="accepted row edited (trigger dropped and put back): verify 1 'edited by hand'; status 0 verified false; api.accepted "
               "NotAccepted 'does not verify'; accept refused before the question", needs=("RISK_HOME", "STRATEGY_HOME"))
def tamper_row(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    _sandbox_version(ctx, env)
    _tamper(home / "risk.sqlite", "DROP TRIGGER accepted_no_update; UPDATE accepted SET accepted_at = '2001-01-01T00:00:00+05:30' "
            "WHERE version_no = 1; CREATE TRIGGER accepted_no_update BEFORE UPDATE ON accepted BEGIN SELECT RAISE(ABORT, "
            "'accepted is append-only'); END;")
    r = _risk(ctx, "verify", env=env)
    check(r.code == 1 and "edited by hand" in r.err, f"verify exit {r.code}: {_first(r.err)}")
    check(_status(ctx, env)["verified"] is False, "status says the record verifies")
    got = ctx.api("risk", NOT_ACCEPTED, env=env)
    check("does not verify" in str(got), f"api.accepted(): {str(got)[:200]}")
    _write_account(home, {**_read_account(home), "maxOrdersPerDay": 9})
    a = _risk(ctx, "accept", env=env, stdin="yes\n")
    check(a.code == 1 and "does not verify" in a.err and "Type yes" not in a.out, f"accept on a tampered record: exit {a.code}, {_first(a.err)}")


# architecture §Level 2 store: verify reports "a last row the heads do not record (a deleted last row)" and "a missing ... trigger"
@case("S1-RK-081", area=AREA, angle="chaos", severity="high", writes=True, title="A deleted head and a dropped trigger are caught",
      expected="last heads row deleted: verify 1 naming the rows; a trigger dropped: verify 1 'trigger ... is missing'",
      needs=("RISK_HOME",))
def tamper_heads(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    _sandbox_version(ctx, env)
    db = home / "risk.sqlite"
    clean = db.read_bytes()
    _tamper(db, "DROP TRIGGER heads_no_delete; DELETE FROM heads WHERE seq = (SELECT max(seq) FROM heads); CREATE TRIGGER heads_no_delete "
            "BEFORE DELETE ON heads BEGIN SELECT RAISE(ABORT, 'heads is append-only'); END;")
    r = _risk(ctx, "verify", env=env)
    check(r.code == 1 and ("by hand" in r.err or "deleted" in r.err), f"deleted head: verify exit {r.code}: {_first(r.err)}")
    db.write_bytes(clean)
    _tamper(db, "DROP TRIGGER reviews_no_update;")
    r = _risk(ctx, "verify", env=env)
    check(r.code == 1 and "trigger reviews_no_update is missing" in r.err, f"dropped trigger: verify exit {r.code}: {_first(r.err)}")


# guide §11: "a failed verify names the newest [backup] ... copy it over %RISK_HOME%\risk.sqlite and run verify"
@case("S1-RK-082", area=AREA, angle="support", writes=True, title="A broken risk.sqlite: verify names the backup to restore",
      expected="risk.sqlite cut to 100 bytes: verify exit 1 naming risk.sqlite and the newest backups\\risk_<day>.sqlite; the copy restored, "
               "its chains hold", needs=("RISK_HOME",))
def broken_record(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    copies = sorted((home / "backups").glob("risk_*.sqlite"))
    if not copies:
        raise Skip("no backup in the sandbox's RISK_HOME")
    db = home / "risk.sqlite"
    db.write_bytes(db.read_bytes()[:100])
    r = _risk(ctx, "verify", env=env)
    check(r.code == 1 and "risk.sqlite" in r.err, f"verify exit {r.code}: {_first(r.err)}")
    shutil.copyfile(copies[-1], db)
    got = ctx.api("risk", "import os\nfrom pathlib import Path\nfrom risk.store.sqlite import RiskStore\n"
                  "with RiskStore.open(Path(os.environ['RISK_HOME'])) as s:\n    print(json.dumps(s.verify()))", env=env)
    check(got == [], f"the newest backup does not verify: {got[:2]}", "a backup is taken of a verified record only")
    check(copies[-1].name in r.err, f"verify did not name {copies[-1].name}: {_first(r.err)}",
          "cli.py _restore_hint is skipped when the file does not open: name the newest copy there too (guide §11)")


# guide §7 status: exit 1 only when RISK_HOME is refused; "always, even when the files changed"
@case("S1-RK-083", area=AREA, angle="support", severity="low", writes=True, title="status still answers when risk.sqlite is broken",
      expected="risk.sqlite cut to 100 bytes: status --json exit 0 with verified false", needs=("RISK_HOME",))
def status_broken_record(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    db = home / "risk.sqlite"
    if not db.is_file():
        raise Skip("no risk.sqlite in the sandbox")
    db.write_bytes(db.read_bytes()[:100])
    r = _risk(ctx, "status", "--json", env=env)
    check(r.code == 0, f"status exit {r.code}: {_first(r.err)}", "status shows what it can (guide §7: exit 1 only for a refused RISK_HOME)")
    check(r.json().get("verified") is False, "status does not say the record fails to verify")


# guide §12 "account: not valid JSON (line l, column c: ...)": a half-saved file; home.py:239-240 "fix the file, then run python -m
# risk accept"; a missing file "account.json: not found at"
@case("S1-RK-084", area=AREA, angle="chaos", severity="high", writes=True, title="A half-saved or missing account.json stops the run by name",
      expected="cut in half: check 1 'not valid JSON (line'; api.accepted NotAccepted 'fix the file'; deleted: check 1 'account.json: not found at'",
      needs=("RISK_HOME",))
def half_saved(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    raw = (home / "account.json").read_text(encoding="utf-8-sig")
    _write_account(home, raw[: len(raw) // 2])
    r = _risk(ctx, "check", env=env)
    check(r.code == 1 and "not valid JSON (line" in r.err, f"half file: exit {r.code}, {_first(r.err)}")
    got = ctx.api("risk", NOT_ACCEPTED, env=env)
    check("fix the file" in str(got), f"api.accepted(): {str(got)[:200]}")
    (home / "account.json").unlink()
    r = _risk(ctx, "check", env=env)
    check(r.code == 1 and "account.json: not found at" in r.err, f"no file: exit {r.code}, {_first(r.err)}")


# guide §3 and §12: RISK_HOME unset, relative, inside the repository or in OneDrive is refused by name, exit 1
@case("S1-RK-085", area=AREA, angle="security", severity="high", writes=True, title="A RISK_HOME that is unset, relative, in the repo or OneDrive is refused",
      expected="status exit 1 with 'RISK_HOME is not set' / 'an absolute path' / 'outside the repository' / 'outside OneDrive'")
def home_refused(ctx: Context) -> None:
    one = ctx.scratch / "OneDrive" / "risk"
    for value, message in ((None, "RISK_HOME is not set"), ("risk_home_relative", "must be an absolute path"),
                           (str(ctx.repo / "campaign_risk_home"), "outside the repository"), (str(one), "outside OneDrive")):
        r = _risk(ctx, "status", env=_clean(ctx, RISK_HOME=value))
        check(r.code == 1 and message in r.err, f"RISK_HOME={value!r}: exit {r.code}, {_first(r.err)}")
    check(not (ctx.repo / "campaign_risk_home").exists() and not one.exists(), "a refused RISK_HOME was created")


# store/sqlite.py:17-19 "A file sqlite cannot open (... locked past the busy timeout ...) is Refused naming the file"; _BUSY_MS 10 s
@case("S1-RK-086", area=AREA, angle="chaos", writes=True, title="A risk.sqlite held by another writer: verify waits, then names it",
      expected="an exclusive lock held: verify exit 1 within 60 s naming risk.sqlite; after release verify exit 0", needs=("RISK_HOME",))
def locked_record(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    if _risk(ctx, "verify", env=env).code != 0:
        raise Skip("the sandbox copy does not verify to begin with")
    con = sqlite3.connect(home / "risk.sqlite", isolation_level=None)
    try:
        con.execute("BEGIN EXCLUSIVE")
        start = time.monotonic()
        r = _risk(ctx, "verify", env=env, timeout=120)
        took = time.monotonic() - start
    finally:
        con.execute("ROLLBACK")
        con.close()
    check(r.code == 1 and "risk.sqlite" in r.err, f"locked: verify exit {r.code}: {_first(r.err)}")
    check(took < 60, f"verify took {took:.0f} s on a locked record", "the busy timeout is 10 s")
    check(_risk(ctx, "verify", env=env).code == 0, "verify fails after the lock was released")


# guide §12 "accept: accepted version n was recorded since the change was shown": store/sqlite.py:313-316 (expected_version)
@case("S1-RK-087", area=AREA, angle="chaos", severity="high", writes=True, title="Two accepts at once: the second yes is refused",
      expected="accept A waits at the question; accept B records the change; A's yes: exit 1 'was recorded since', one new version only",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def concurrent_accept(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    before = _sandbox_version(ctx, env)
    _write_account(home, _changed(_read_account(home), "maxOrdersPerDay", 7, 8))
    a = subprocess.Popen([*ctx.python("risk"), "-m", "risk", "accept"], cwd=ctx.repo, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        seen, deadline = "", time.monotonic() + 240
        while "Type yes to accept:" not in seen and time.monotonic() < deadline and a.poll() is None:
            seen += a.stdout.read(1) or ""
        if "Type yes to accept:" not in seen:
            raise Defect(f"accept A never asked (exit {a.poll()})")
        b = _risk(ctx, "accept", env=env, stdin="yes\n")
        check(b.code == 0, f"accept B exit {b.code}: {_first(b.err)}")
        _, err = a.communicate("yes\n", timeout=120)
    finally:
        if a.poll() is None:
            a.kill()
            a.communicate()
    check(a.returncode == 1 and "was recorded since" in err, f"accept A exit {a.returncode}: {_first(err)}")
    check(_sandbox_version(ctx, env) == before + 1, "not exactly one new version")


# health/config.json: each layer's health command answers within timeoutSeconds 60 (dry run 600); risk/health.py report contract
@case("S1-RK-088", area=AREA, angle="performance", title="risk health answers in time, in the health contract",
      expected="health --json under 60 s and --dry-run under 600 s; schema health/1, layer risk; the sample review check ok",
      needs=("RISK_HOME", "STRATEGY_HOME"))
def health_timing(ctx: Context) -> None:
    r = _risk(ctx, "health", "--json")
    check(r.seconds < 60, f"health took {r.seconds} s", "health/config.json timeoutSeconds 60")
    doc = r.json()
    check(doc.get("schema") == "health/1" and doc.get("layer") == "risk", f"schema {doc.get('schema')}, layer {doc.get('layer')}")
    d = _risk(ctx, "health", "--json", "--dry-run")
    check(d.seconds < 600, f"health --dry-run took {d.seconds} s")
    sample = next((c for c in d.json()["checks"] if c["name"] == "sample review"), {})
    check(sample.get("status") == "ok", f"sample review {sample.get('status')}: {str(sample.get('detail'))[:200]}")


# CONVENTIONS §2: --help 0; an unknown flag 1 with the usage; no command 1 (cli.py:74-76); guide §13: never 2 or 3
@case("S1-RK-089", area=AREA, angle="architect", writes=True, title="risk's command line keeps the exit-code table",
      expected="--help 0; --bogus 1 with usage; no command 1; accept --bogus 1", needs=("RISK_HOME",))
def cli_codes(ctx: Context) -> None:
    for args, code in ((("--help",), 0), (("--bogus",), 1), ((), 1), (("accept", "--bogus"), 1)):
        r = _risk(ctx, *args)
        check(r.code == code, f"risk {' '.join(args) or '(none)'}: exit {r.code}, want {code}")
        if code == 1:
            check("usage:" in r.err, f"risk {' '.join(args)}: no usage on stderr")


# guide §6: "A since after today is accepted with a note: the run stops on each day before it" (cli.py:105-107, the IST day)
@case("S1-RK-090", area=AREA, angle="support", writes=True, title="accept notes a since after today (IST)",
      expected="live.since = tomorrow (IST): accept prints 'is after today' before the question", needs=("RISK_HOME", "STRATEGY_HOME"))
def since_note(ctx: Context) -> None:
    home, env = _sandbox(ctx)
    doc = _read_account(home)
    tomorrow = date.fromordinal(now_ist().date().toordinal() + 1).isoformat()
    _write_account(home, {**doc, "live": {**doc["live"], "since": tomorrow}})
    r = _risk(ctx, "accept", env=env, stdin="no\n")
    check(f"since {tomorrow} is after today" in r.out, f"no note for since {tomorrow} (exit {r.code}: {_first(r.err)})")
