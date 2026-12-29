"""Suite 1, HPO and the Strategy SDK (areas "hpo" and "sdk").

SDK read cases run the real commands (`python -m strategy_sdk list | check | fingerprint`) and the SDK's api on the real
STRATEGY_HOME, the real calendar and the accepted account; every case that writes a strategy, a settings file or a memory file
works in a STRATEGY_HOME of its own under the case's scratch folder (never the sandbox's shared copy, which other areas read).

HPO read cases run `python -m hpo.run --check STUDY` on the real repository and homes. Every HPO case that runs a study works on a
scratch copy of the repository (a study file must sit inside the working folder, hpo/core/study.py:135-138) with --data-dir and
--ledger in the scratch folder or the copy's own hpo/tries.json, so Deba's working tree, hpo/data and hpo/tries.json are never
written; each such case also checks they did not change. Most of them run the HPO command line, core, store, ledger and the
Evaluator's gate for real on a small synthetic engine registered in the copy only (CAMPAIGN_FAKE below: the documented way to add
an engine, doc/hpo/guide.md section 14), so a study takes seconds; four cases run one tiny study on the real swing engine and the
sandbox's market data (shared between them, kept in <campaign home>/hpo_sdk_shared).
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from tests.campaign.bench import READ_ONLY, REPO, Context, Defect, Result, Skip, case, check, now_ist

HEX64 = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"\d+\.\d+\.\d+")
OTHER_LAYERS = {"app", "backtest", "hpo", "risk", "portfolio", "marketdata", "evaluator", "news", "health"}
HOLDOUT = REPO / "backtest" / "holdout.json"
LEDGER = REPO / "hpo" / "tries.json"
STUDIES = REPO / "hpo" / "studies"


# --- small shared helpers -------------------------------------------------------------------------------------------------
def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _tree(root: Path) -> dict[str, str]:
    """Every file under root (size and modification time), __pycache__ left out."""
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): f"{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


def _repo_state() -> dict:
    """What no case of this module may change in Deba's working tree: the lifetime ledger, the holdout file, hpo/data, the studies."""
    return {"ledger": _sha(LEDGER), "holdout": _sha(HOLDOUT), "data": _tree(REPO / "hpo" / "data"), "studies": _tree(STUDIES)}


def _repo_unchanged(before: dict) -> None:
    after = _repo_state()
    changed = sorted(k for k in before if before[k] != after[k])
    check(not changed, f"the real repository's {', '.join(changed)} changed during the case", "HPO and the SDK may write only where the "
          "command was pointed (--data-dir, --ledger, STRATEGY_HOME)", "high")


def _lines(r: Result) -> str:
    return (r.out + r.err).strip()[-600:]


# --- the Strategy SDK -----------------------------------------------------------------------------------------------------
def _sdk(ctx: Context, *args: str, env: dict | None = None, timeout: float = 600) -> Result:
    return ctx.run("strategy_sdk", *args, env=env, timeout=timeout)


def _real_home(ctx: Context) -> Path:
    home = ctx.real("STRATEGY_HOME")
    if not home.is_dir():
        raise Skip(f"STRATEGY_HOME {home} is not a folder on this PC")
    return home


def _folders(home: Path) -> list[str]:
    """The strategy folders (names starting with _ or . are the SDK's own or hidden, strategy_sdk/loader.py:116-118)."""
    return sorted(p.name for p in home.iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))


def _real_strategies(ctx: Context) -> tuple[Path, list[str]]:
    home = _real_home(ctx)
    names = _folders(home)
    if not names:
        raise Skip(f"no strategy folder in {home}")
    return home, names


def _settings_files(home: Path, name: str) -> list[Path]:
    return sorted((home / name / "settings").glob("*.json"))


def _scratch_home(ctx: Context, with_real: bool = False) -> tuple[Path, dict]:
    """A STRATEGY_HOME of the case's own (scratch, outside the repository and OneDrive) and the environment pointing at it; with_real
    copies the sandbox's strategies into it first."""
    home = ctx.scratch / "strategy_home"
    home.mkdir()
    if with_real:
        src = Path(ctx.env()["STRATEGY_HOME"])
        names = _folders(src) if src.is_dir() else []
        if not names:
            raise Skip("the sandbox's STRATEGY_HOME holds no strategy")
        for n in names:
            shutil.copytree(src / n, home / n, ignore=shutil.ignore_patterns("__pycache__"))
    return home, ctx.env(STRATEGY_HOME=str(home))


def _probe(ctx: Context, env: dict, name: str) -> Path:
    """A strategy written by `python -m strategy_sdk new NAME` (the SDK's own template) in the case's home."""
    r = _sdk(ctx, "new", name, env=env)
    check(r.code == 0, f"`strategy_sdk new {name}` exited {r.code}: {_lines(r)}", "new must write a strategy that passes check")
    return Path(env["STRATEGY_HOME"]) / name


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    if old not in text:
        raise Skip(f"the SDK's template changed ({old.strip()[:60]!r} is gone): update this case")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _settings(ctx: Context, text: str, name: str = "probe.json", raw: bytes | None = None) -> Path:
    path = ctx.scratch / name
    path.write_bytes(raw if raw is not None else text.encode("utf-8"))
    return path


def _api_sdk(ctx: Context, code: str, env: dict | None = None) -> object:
    return ctx.api("strategy_sdk", "from strategy_sdk import api\n" + code, env=env)


def _python_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*.py") if "__pycache__" not in p.parts)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_bytes(), filename=str(path))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module.split(".")[0])
    return out


# --- HPO ------------------------------------------------------------------------------------------------------------------
_CHECKS: dict[str, Result] = {}  # `hpo.run --check STUDY` on the real system, once per study per runner process


def _studies() -> list[str]:
    names = sorted(p.stem for p in STUDIES.glob("*.json"))
    if not names:
        raise Skip("no study file in hpo/studies")
    return names


def _check_study(ctx: Context, study: str, fresh: bool = False) -> Result:
    if fresh or study not in _CHECKS:
        _CHECKS[study] = ctx.run("hpo.run", "--check", study, timeout=1800)
    return _CHECKS[study]


def _check_lines(ctx: Context, study: str) -> list[str]:
    r = _check_study(ctx, study)
    if r.code == 3:
        raise Skip(f"--check {study} says an upstream input is missing: {_lines(r)}")
    check(r.code == 0, f"--check {study} exited {r.code}: {_lines(r)}", "fix what the message names")
    return [line for line in r.out.splitlines() if line.strip()]


def _line(lines: list[str], start: str) -> str:
    found = [line for line in lines if line.startswith(start)]
    check(found, f"no line starting {start!r} in: {lines}", "--check prints it (hpo/run.py:131-144)")
    return found[0]


def _need_hpo_env() -> None:
    exe = REPO / "hpo" / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not exe.exists():
        raise Skip("hpo/.venv is missing on this PC (uv sync --project hpo)")


_IGNORE = shutil.ignore_patterns(".git", ".venv", "venv", "graphify-out", "__pycache__", "*.tmp", "*.env", "credentials*", ".claude", "data",
                                 ".lock", "tries.json.*", ".pytest_cache", ".ruff_cache", "*.egg-info", "node_modules", "*.pyc", "htmlcov")


def _repo_copy(dest: Path) -> Path:
    """A copy of the repository's code and configs (no git, environments, data folders or secrets files) to run studies in."""
    shutil.copytree(REPO, dest, ignore=_IGNORE)
    for folder in ("hpo/data", "backtest/data"):
        (dest / folder).mkdir(parents=True, exist_ok=True)
    return dest


CAMPAIGN_FAKE = '''"""The review campaign's synthetic engine (written into a scratch copy of the repository only): a deterministic backtest with no
market data, so HPO's command line, core, store, ledger and the Evaluator's gate run for real in seconds."""

import hashlib
import json
import os
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

from hpo.core.ports import TrialResult
from hpo.engines import Setup

DAYS = [d.date().isoformat() for d in pd.bdate_range("2012-01-02", "2023-12-29")]
LOCKED = "2024-01-01"
AFTER = [d.date().isoformat() for d in pd.bdate_range("2024-01-01", "2024-03-29")]


class Tunable:
    def __init__(self, names):
        self.names = list(names)

    def space(self, strategy):
        return [{"name": n, "kind": "int", "low": 0, "high": 20, "step": 1} for n in self.names], []

    def defaults(self, strategy, overlays):
        return dict.fromkeys(self.names, 10)


class Guard:
    def first_locked_day(self):
        return LOCKED

    def openings(self, strategy):
        return 0


@dataclass(frozen=True)
class Factory:
    pause: float
    peak: float
    spike: float
    leak: bool

    def __call__(self):
        return Evaluator(self.pause, self.peak, self.spike, self.leak)


class Evaluator:
    def __init__(self, pause, peak, spike, leak):
        self.pause, self.peak, self.spike, self.leak = pause, peak, spike, leak

    def evaluate(self, params, start, end):
        time.sleep(self.pause)
        if os.environ.get("CAMPAIGN_FAKE_RAISE"):
            raise ValueError(os.environ["CAMPAIGN_FAKE_RAISE"])
        key = json.dumps(params, sort_keys=True)
        days = [d for d in DAYS if start <= d <= end] + (AFTER if self.leak else [])
        common = np.random.default_rng(1).normal(0, 0.004, len(days))
        own = np.random.default_rng(int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)).normal(0, self.spike, len(days))
        x = sum(float(v) for v in params.values()) / max(len(params), 1)
        r = pd.Series(0.0006 - 0.000002 * (x - self.peak) ** 2 + common + own, index=pd.Index(days, name="date"))
        cagr = float((1 + r).prod() ** (252 / len(r)) - 1)
        metrics = {"postTax.cagr": cagr, "exposure.investedShare": 0.9, "exposure.longestCashSessions": 0.0}
        return TrialResult(r, metrics, 10, hashlib.sha256(("campaign:" + key).encode()).hexdigest(), 20, {"engine": "campaign"})


class Engine:
    errors = ()
    gates = ()

    def build_setup(self, spec):
        env = os.environ
        factory = Factory(float(env.get("CAMPAIGN_FAKE_PAUSE", "0")), float(env.get("CAMPAIGN_FAKE_PEAK", "12")),
                          float(env.get("CAMPAIGN_FAKE_SPIKE", "0.0001")), env.get("CAMPAIGN_FAKE_LEAK") == "1")
        return Setup(Tunable(spec.params), Guard(), factory, DAYS[0], lambda p: {"strategy": {"params": dict(p)}}, "campaign")

    def holdout_command(self, spec, candidate, openings):
        return None

    def seeds(self):
        return []


ENGINE = Engine()
'''
_ENGINES_LINE = 'ENGINES: dict[str, str] = {"swing": "hpo.adapters.swing:ENGINE"}'


def _fake_repo(ctx: Context) -> Path:
    """A scratch copy of the repository with the synthetic engine registered as "campaign" (one line, doc/hpo/guide.md section 14)."""
    _need_hpo_env()
    copy = _repo_copy(ctx.scratch / "repo")
    (copy / "hpo" / "adapters" / "campaign_fake.py").write_text(CAMPAIGN_FAKE, encoding="utf-8")
    engines = copy / "hpo" / "engines.py"
    text = engines.read_text(encoding="utf-8")
    if _ENGINES_LINE not in text:
        raise Skip("hpo/engines.py's ENGINES line changed: update this module's patch")
    engines.write_text(text.replace(_ENGINES_LINE, _ENGINES_LINE[:-1] + ', "campaign": "hpo.adapters.campaign_fake:ENGINE"}'), encoding="utf-8")
    return copy


def _fake_study(copy: Path, name: str = "campaign_tiny", **over: object) -> str:
    doc = {"name": name, "strategy": "campaign_probe", "engine": "campaign", "params": {"x": {"low": 4, "high": 16}}, "goal": "postTax.cagr",
           "tries": 6, "seed": 7, "workers": 1}
    doc.update(over)
    (copy / "hpo" / "studies" / f"{name}.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return name


def _hpo(ctx: Context, copy: Path, *args: str, timeout: float = 900, **env: str | None) -> Result:
    """`python -m hpo.run args` in the copy, with the hpo environment and the sandbox's homes."""
    return ctx.run("hpo.run", *args, project=str(REPO / "hpo"), cwd=copy, env=ctx.env(**env), timeout=timeout)


def _popen(ctx: Context, copy: Path, *args: str, **env: str | None) -> subprocess.Popen:
    cmd = [*ctx.python(str(REPO / "hpo")), "-m", "hpo.run", *args]
    return subprocess.Popen(cmd, cwd=copy, env=ctx.env(**env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace")


def _trials(folder: Path) -> dict[int, dict]:
    """trials.jsonl folded per try number: how often it was asked and finished, its settings, kind, status, value and key."""
    path, out = folder / "trials.jsonl", {}
    if not path.exists():
        return out
    lines = path.read_text(encoding="utf-8").split("\n")
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            if i == len(lines) - 1:
                break
            raise Defect(f"{path} line {i + 1} is not JSON") from None
        rec = out.setdefault(ev["number"], {"asked": 0, "finished": 0, "status": "asked"})
        if ev["event"] == "asked":
            rec.update(asked=rec["asked"] + 1, params=ev["params"], plateau=ev["plateau"], batch=ev["batch"])
        else:
            rec.update(finished=rec["finished"] + 1, status=ev["status"], value=ev["value"], tryKey=ev["tryKey"])
    return out


def _search(trials: dict[int, dict]) -> list[tuple[int, str, str, float | None]]:
    """The search tries as (number, settings, status, value rounded): what two runs of one study must agree on."""
    return [(n, json.dumps(t.get("params"), sort_keys=True), t["status"], None if t.get("value") is None else round(t["value"], 10))
            for n, t in sorted(trials.items()) if not t.get("plateau")]


def _report(folder: Path) -> dict:
    path = folder / "report.json"
    check(path.is_file(), f"no report.json in {folder}", "run, resume and gate write report.json (doc/hpo/guide.md section 12)")
    return json.loads(path.read_text(encoding="utf-8"))


def _keys(path: Path) -> dict[str, set[str]]:
    if not path.is_file():
        return {}
    return {k: set(v) for k, v in json.loads(path.read_text(encoding="utf-8"))["strategies"].items()}


@contextmanager
def _guarded() -> Iterator[None]:
    before = _repo_state()
    yield
    _repo_unchanged(before)


# ==========================================================================================================================
# The Strategy SDK on the real STRATEGY_HOME (read only)
# ==========================================================================================================================
# strategy_sdk/cli.py:60-69 and doc/strategy_sdk/guide.md section 6: list prints every strategy and exits 1 when any does not load.
@case("S1-SDK-001", area="sdk", angle="support", severity="high", needs=("STRATEGY_HOME",),
      title="strategy_sdk list on the real home: every strategy loads",
      expected="`python -m strategy_sdk list` exits 0 and no line says 'does not load' (a strategy that does not load cannot run tomorrow)")
def sdk_list_all_load(ctx: Context) -> None:
    _real_strategies(ctx)
    r = _sdk(ctx, "list")
    bad = [line for line in r.out.splitlines() if "does not load" in line]
    check(r.code == 0 and not bad, f"exit {r.code}; {bad[:3] or _lines(r)}", "fix the strategy the line names, then risk accept again")


# strategy_sdk/cli.py:63-68: one line per strategy folder, name, x.y.z version, the fingerprint's first 12 characters, its settings.
@case("S1-SDK-002", area="sdk", angle="support", needs=("STRATEGY_HOME",), title="list names every strategy folder once, with version and fingerprint",
      expected="one line per folder of STRATEGY_HOME not starting with _ or . : name, an x.y.z version and 12 hex characters")
def sdk_list_shape(ctx: Context) -> None:
    _, names = _real_strategies(ctx)
    r = _sdk(ctx, "list")
    rows: dict[str, list] = {}
    for line in r.out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] in names:
            rows.setdefault(parts[0], []).append(parts)
    missing = [n for n in names if n not in rows]
    twice = [n for n, v in rows.items() if len(v) > 1]
    wrong = [n for n, v in rows.items() if not (VERSION.fullmatch(v[0][1]) and re.fullmatch(r"[0-9a-f]{12}", v[0][2]))]
    check(not (missing or twice or wrong), f"missing {missing}, twice {twice}, malformed {wrong}: {r.out[:400]!r}")


# strategy_sdk/cli.py:72-77: check loads one strategy and prints "<name> <version>: the ten sections are filled in; fingerprint <sha256>".
@case("S1-SDK-003", area="sdk", angle="architect", severity="high", needs=("STRATEGY_HOME",), title="check passes for every real strategy",
      expected="`strategy_sdk check NAME` exits 0 for each strategy and says the ten sections are filled in, with a 64-hex fingerprint")
def sdk_check_each(ctx: Context) -> None:
    _, names = _real_strategies(ctx)
    bad = []
    for n in names:
        r = _sdk(ctx, "check", n)
        first = r.out.splitlines()[0] if r.out else ""
        if r.code != 0 or "the ten sections are filled in" not in first or not HEX64.search(first):
            bad.append(f"{n}: exit {r.code}: {_lines(r)[:200]}")
    check(not bad, "; ".join(bad))


# strategy_sdk/loader.py:218-246 and doc/strategy_sdk/guide.md section 4 (Settings): a settings file is checked against the declared
# settings by name, type, range and step; CLAUDE.md: a backtest or HPO try reads the file in the strategy's settings/ folder.
@case("S1-SDK-004", area="sdk", angle="data", severity="high", needs=("STRATEGY_HOME",), title="every settings file passes check against its strategy",
      expected="`strategy_sdk check NAME --settings FILE` exits 0 for every settings/*.json of every strategy")
def sdk_settings_files(ctx: Context) -> None:
    home, names = _real_strategies(ctx)
    files = [(n, f) for n in names for f in _settings_files(home, n)]
    if not files:
        raise Skip("no strategy has a settings/ folder")
    bad = []
    for n, f in files:
        r = _sdk(ctx, "check", n, "--settings", str(f))
        if r.code != 0:
            bad.append(f"{n}/{f.name}: {_lines(r)[:200]}")
    check(not bad, "; ".join(bad), "fix the settings file (backtests and HPO read it)")


# doc/strategy_sdk/guide.md section 8 and CLAUDE.md: the live run reads the copy accepted in RISK_HOME (values/<settings>.json); each is a
# settings document {"strategy": NAME, "params": {...}} checked against the strategy's declared settings (loader.py:235-246).
@case("S1-SDK-005", area="sdk", angle="data", severity="high", needs=("STRATEGY_HOME", "RISK_HOME"),
      title="the accepted values files in RISK_HOME pass check against their strategies",
      expected="each RISK_HOME/values/*.json names a strategy folder and `strategy_sdk check NAME --settings FILE` exits 0")
def sdk_values_files(ctx: Context) -> None:
    _, names = _real_strategies(ctx)
    files = sorted((ctx.real("RISK_HOME") / "values").glob("*.json"))
    if not files:
        raise Skip("RISK_HOME/values holds no values file")
    bad = []
    for f in files:
        try:
            name = json.loads(f.read_text(encoding="utf-8-sig")).get("strategy")
        except (ValueError, AttributeError) as e:
            bad.append(f"{f.name}: not a settings document ({e})")
            continue
        if name not in names:
            bad.append(f"{f.name}: names {name!r}, which has no folder in STRATEGY_HOME")
            continue
        r = _sdk(ctx, "check", name, "--settings", str(f))
        if r.code != 0:
            bad.append(f"{f.name}: {_lines(r)[:200]}")
    check(not bad, "; ".join(bad), "the daily run would refuse this entry: fix the values file, then risk accept")


# strategy_sdk/core/fingerprint.py:1-3, 35-46: sha256 over the folder's files in a fixed order; the same files give the same fingerprint.
@case("S1-SDK-006", area="sdk", angle="security", severity="high", needs=("STRATEGY_HOME",), title="the fingerprint is stable across two calls",
      expected="`strategy_sdk fingerprint NAME` twice prints the same 64 lowercase hex characters, exit 0")
def sdk_fingerprint_stable(ctx: Context) -> None:
    _, names = _real_strategies(ctx)
    bad = []
    for n in names:
        a, b = _sdk(ctx, "fingerprint", n), _sdk(ctx, "fingerprint", n)
        if a.code or b.code or a.out.strip() != b.out.strip() or not HEX64.fullmatch(a.out.strip()):
            bad.append(f"{n}: {a.code}/{b.code} {a.out.strip()!r} vs {b.out.strip()!r}")
    check(not bad, "; ".join(bad), "a fingerprint that moves on its own makes the daily run refuse accepted code")


# strategy_sdk/api.py:52-54, cli.py:68 and :74: list, check and fingerprint all show the one fingerprint of the folder.
@case("S1-SDK-007", area="sdk", angle="architect", needs=("STRATEGY_HOME",), title="fingerprint, check and list agree on each strategy's fingerprint",
      expected="check's fingerprint equals fingerprint's output, and list shows its first 12 characters")
def sdk_fingerprint_agrees(ctx: Context) -> None:
    _, names = _real_strategies(ctx)
    listed = {p[0]: p[2] for p in (line.split() for line in _sdk(ctx, "list").out.splitlines()) if len(p) >= 3}
    bad = []
    for n in names:
        fp = _sdk(ctx, "fingerprint", n).out.strip()
        shown = re.search(r"fingerprint ([0-9a-f]{64})", _sdk(ctx, "check", n).out)
        if not shown or shown[1] != fp or listed.get(n) != fp[:12]:
            bad.append(f"{n}: fingerprint {fp[:12]}, check {shown[1][:12] if shown else None}, list {listed.get(n)}")
    check(not bad, "; ".join(bad))


# doc/strategy_sdk/adr/0003-code-lock-at-risk-accept.md and risk/cli.py:326-334: risk status compares each named strategy's fingerprint with the
# one recorded at accept; codeMatch true means the code that will run is the code Deba accepted.
@case("S1-SDK-008", area="sdk", angle="security", severity="high", needs=("STRATEGY_HOME", "RISK_HOME"),
      title="the strategies' code is the code risk accept recorded",
      expected="`risk status --json` has codeMatch true (each strategy the account names has the fingerprint recorded at accept)")
def sdk_code_lock(ctx: Context) -> None:
    r = ctx.run("risk", "status", "--json")
    try:
        doc = json.loads(r.out)
    except ValueError:
        raise Skip(f"risk status gave no JSON (exit {r.code}): {_lines(r)[:200]}") from None
    if doc.get("codeMatch") is None:
        raise Skip(f"risk could not compare the code: {doc.get('code')}")
    check(doc["codeMatch"] is True, f"codeMatch {doc['codeMatch']}: {doc.get('code')}",
          "a strategy folder changed since accept: put the accepted code back, or accept again (the live run stops until then)", "high")


# strategy_sdk/loader.py:94-113 and CLAUDE.md: STRATEGY_HOME has no default and must be an absolute folder outside the repository and OneDrive.
@case("S1-SDK-009", area="sdk", angle="security", severity="high", needs=("STRATEGY_HOME",),
      title="STRATEGY_HOME is a folder outside the repository and OneDrive",
      expected="the real STRATEGY_HOME is absolute, a folder, not under the repository and with no OneDrive folder in its path; the SDK accepts it")
def sdk_home_place(ctx: Context) -> None:
    home = _real_home(ctx)
    resolved = home.resolve()
    problems = []
    if not home.is_absolute():
        problems.append("not absolute")
    if resolved.is_relative_to(REPO.resolve()):
        problems.append("inside the repository (public)")
    if any(re.fullmatch(r"onedrive( - .+)?", part, re.IGNORECASE) for part in resolved.parts):
        problems.append("inside OneDrive")
    got = _api_sdk(ctx, "print(json.dumps(str(api.home())))")
    check(not problems and Path(str(got)).resolve() == resolved, f"{home}: {problems or ['the SDK resolved it to ' + str(got)]}")


# CLAUDE.md (Strategy SDK): no strategy imports risk; doc/strategy_sdk/adr/0004-one-job-per-layer.md: a strategy reaches the other layers only
# through what the caller hands in; loader.py:21-24: a strategy imports only its own modules, relatively.
@case("S1-SDK-010", area="sdk", angle="security", severity="high", needs=("STRATEGY_HOME",), title="no strategy imports another layer",
      expected="no .py file in a strategy folder imports app, backtest, hpo, risk, portfolio, marketdata, evaluator, news or health")
def sdk_no_layer_imports(ctx: Context) -> None:
    home, names = _real_strategies(ctx)
    bad = []
    for n in names:
        for f in _python_files(home / n):
            hit = sorted(_imports(f) & OTHER_LAYERS)
            if hit:
                bad.append(f"{n}/{f.relative_to(home / n).as_posix()}: {', '.join(hit)}")
    check(not bad, "; ".join(bad), "a strategy asks only its context (ctx) for data, room and charges")


_GENERIC = {"kind", "multiplier", "largecap", "midcap", "smallcap", "pin", "values", "since", "strategy", "exiton", "windowdays", "targetpct",
            "restartfrom", "version", "paper", "tradingstate", "donottrade"}


def _account_names() -> set[str]:
    """account.json's limit names, normalised (no _, lower case), each as its whole path and as its own key (the repo's default account holds
    every top-level key of the schema: tests/test_one_place.py:38-42)."""
    doc = json.loads((REPO / "backtest" / "config" / "accounts" / "default.json").read_text(encoding="utf-8"))
    out: set[str] = set()

    def walk(node: object, path: list[str]) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, [*path, k])
        elif path and path[0] not in ("live", "paper"):
            out.add("".join(path).replace("_", "").lower())
            out.add(path[-1].replace("_", "").lower())
    walk(doc, [])
    return out - _GENERIC


# CLAUDE.md (Settings; Risk manager): no account limit in a strategy or its values file; doc/strategy_sdk/adr/0004: Deba, "Strategy will not
# compute the NAV". A declared setting or settings key named like an account limit (maxOrderInr, heatCapPct, cashBufferPct, minOrder...) breaks it.
@case("S1-SDK-011", area="sdk", angle="architect", needs=("STRATEGY_HOME",), title="no strategy declares or sets an account limit",
      expected="no declared setting and no settings-file key of any strategy has the name of an account.json limit (risk manager's own)")
def sdk_no_account_limits(ctx: Context) -> None:
    home, names = _real_strategies(ctx)
    limits = _account_names()
    got = _api_sdk(ctx, f"home = api.home()\nprint(json.dumps({{n: sorted(api.settings_space(api.load(n, home).cls)) for n in {names!r}}}))")
    bad = []
    for n in names:
        keys = set(got.get(n, [])) | {k for f in _settings_files(home, n) for k in json.loads(f.read_text(encoding="utf-8-sig")).get("params", {})}
        hit = sorted(k for k in keys if k.replace("_", "").lower() in limits)
        if hit:
            bad.append(f"{n}: {', '.join(hit)}")
    check(not bad, "; ".join(bad), "account limits live in RISK_HOME/account.json, read by the strategy only through ctx.limits")


def _nav_made(path: Path) -> list[str]:
    """Assignments to a name holding 'nav' whose value does not come from a .nav attribute (ctx.nav, the portfolio's figure)."""
    out = []
    for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign | ast.AugAssign):
            targets = [node.target]
        else:
            continue
        for t in targets:
            if isinstance(t, ast.Name) and "nav" in t.id.lower() and node.value is not None:
                reads_nav = any(isinstance(x, ast.Attribute) and x.attr == "nav" for x in ast.walk(node.value))
                if not reads_nav or isinstance(node, ast.AugAssign):
                    out.append(f"line {node.lineno}: {t.id}")
    return out


# strategy_sdk/core/context.py:6-7 and CLAUDE.md: a strategy never computes NAV (the portfolio owns it; the context gives ctx.nav).
@case("S1-SDK-012", area="sdk", angle="architect", needs=("STRATEGY_HOME",), title="no strategy works out its own NAV",
      expected="every name holding 'nav' a strategy assigns takes its value from ctx.nav (never a sum of cash and holdings)")
def sdk_no_nav(ctx: Context) -> None:
    home, names = _real_strategies(ctx)
    bad = [f"{n}/{f.relative_to(home / n).as_posix()} {hit}" for n in names for f in _python_files(home / n) for hit in _nav_made(f)]
    check(not bad, "; ".join(bad[:10]), "read the portfolio's value from ctx.nav")


# strategy_sdk/loader.py:16-19: strategies are imported from source through the SDK's own finder; no bytecode cache is read or written and
# STRATEGY_HOME stays free of __pycache__ folders.
@case("S1-SDK-013", area="sdk", angle="security", needs=("STRATEGY_HOME",), title="list and check write no bytecode into STRATEGY_HOME",
      expected="after list and check of every strategy, STRATEGY_HOME holds no __pycache__ folder or .pyc file that was not there before")
def sdk_no_bytecode_written(ctx: Context) -> None:
    home, names = _real_strategies(ctx)

    def cached() -> set[str]:
        return {p.relative_to(home).as_posix() for p in home.rglob("*") if p.name == "__pycache__" or p.suffix == ".pyc"}
    before = cached()
    _sdk(ctx, "list")
    for n in names:
        _sdk(ctx, "check", n)
    new = sorted(cached() - before)
    check(not new, f"new: {new[:5]}", "the SDK's finder must never write bytecode", "high")


# strategy_sdk/loader.py:16-19 (a stray .pyc could run code the fingerprint never saw) and doc/strategy_sdk/examples.md step 1 ("without
# __pycache__/"); strategy_sdk/files.py:5-8 (a temp file is removed on any failure).
@case("S1-SDK-014", area="sdk", angle="support", severity="low", needs=("STRATEGY_HOME",), title="strategy folders hold no bytecode and no leftover temp file",
      expected="no __pycache__ folder, .pyc file or *.tmp file anywhere under STRATEGY_HOME")
def sdk_clean_home(ctx: Context) -> None:
    home = _real_home(ctx)
    found = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.name == "__pycache__" or p.suffix in (".pyc", ".tmp"))
    check(not found, f"{len(found)} found: {found[:6]}", "delete them (copy strategies without __pycache__; a .tmp is a write a crash cut short)")


# strategy_sdk/store.py:7-10, 61-64, 96-117: STRATEGY_HOME/_state/<portfolio>.json, schema 1, the portfolio named as the file is; a saved day
# after the run day is refused. A file the store refuses stops that portfolio's strategy (StateInvalid).
@case("S1-SDK-015", area="sdk", angle="data", severity="high", needs=("STRATEGY_HOME",), title="every saved strategy memory in _state loads",
      expected="each _state/*.json loads through StateStore for its own entry with no StateInvalid; its portfolio is the file's name, its schema "
               "the number 1 and its day not after today (IST)")
def sdk_state_files(ctx: Context) -> None:
    home = _real_home(ctx)
    files = sorted((home / "_state").glob("*.json"))
    if not files:
        raise Skip("no _state file yet (the daily run has not saved a memory)")
    today = now_ist().date().isoformat()
    code = f"""
store, out = api.StateStore(api.home()), {{}}
for f in {[f.name for f in files]!r}:
    try:
        doc = json.loads((store.folder / f).read_text(encoding="utf-8"))
        saved = store.load(doc["portfolio"], doc["strategy"], doc["label"], doc["version"], max(doc["day"], {today!r}))
        out[f] = ["ok", doc["portfolio"], doc["day"], doc["schema"], saved.note]
    except Exception as e:
        out[f] = ["refused", type(e).__name__ + ": " + str(e)[:200]]
print(json.dumps(out))
"""
    got = _api_sdk(ctx, code)
    bad = []
    for f in files:
        row = got.get(f.name, ["missing"])
        if row[0] != "ok":
            bad.append(f"{f.name}: {row[1:]}")
        elif row[1] != f.stem or row[2] > today or type(row[3]) is not int or row[3] != 1:
            bad.append(f"{f.name}: portfolio {row[1]}, day {row[2]}, schema {row[3]!r}")
    check(not bad, "; ".join(bad), "never edit _state by hand; a memory the store refuses stops that portfolio's strategy")


# strategy_sdk/cli.py:52-57 and loader.py:121-128: an unknown strategy is refused (exit 1) naming it; nothing is written.
@case("S1-SDK-016", area="sdk", angle="support", severity="low", needs=("STRATEGY_HOME",), title="check of a strategy that does not exist is refused by name",
      expected="`strategy_sdk check campaign_no_such_strategy` exits 1 and the message names the strategy and says it has no strategy.py")
def sdk_check_unknown(ctx: Context) -> None:
    _real_home(ctx)
    r = _sdk(ctx, "check", "campaign_no_such_strategy")
    check(r.code == 1 and "campaign_no_such_strategy" in r.err and "strategy.py" in r.err, f"exit {r.code}: {_lines(r)}")


# strategy_sdk/loader.py:121-124 and core/strategy.py:32: a strategy name is lower case letters, digits and _ ; anything else (a path) is refused.
@case("S1-SDK-017", area="sdk", angle="security", needs=("STRATEGY_HOME",), title="a path given as a strategy name is refused",
      expected="`check ../x`, `fingerprint ..\\x`, `check _state` and `fingerprint C:/Windows` exit 1 saying it is not a strategy name")
def sdk_name_traversal(ctx: Context) -> None:
    _real_home(ctx)
    bad = []
    for args in (("check", "../x"), ("fingerprint", "..\\x"), ("check", "_state"), ("fingerprint", "C:/Windows")):
        r = _sdk(ctx, *args)
        if r.code != 1 or "not a strategy name" not in r.err:
            bad.append(f"{' '.join(args)}: exit {r.code} {_lines(r)[:120]}")
    check(not bad, "; ".join(bad))


# strategy_sdk/health.py:1-6 and cli.py:31-51: `strategy_sdk health --json`: schema health/1, layer strategy_sdk; ready when STRATEGY_HOME is
# accepted and every strategy loads; exit 0 for ok and degraded.
@case("S1-SDK-018", area="sdk", angle="support", needs=("STRATEGY_HOME",), title="the SDK's own health on the real home is ok",
      expected="`python -m strategy_sdk health --json` exits 0 with schema health/1, layer strategy_sdk, and 'strategy home' and 'strategies load' ok")
def sdk_health(ctx: Context) -> None:
    if "health" not in READ_ONLY.get("strategy_sdk", set()):
        raise Skip("needs `health` in bench.READ_ONLY['strategy_sdk'] (asked for in the hpo_sdk report)")
    r = _sdk(ctx, "health", "--json")
    doc = r.json()
    status = {c["name"]: c["status"] for c in doc.get("checks", [])}
    check(r.code == 0 and doc.get("schema") == "health/1" and doc.get("layer") == "strategy_sdk"
          and status.get("strategy home") == "ok" and status.get("strategies load") == "ok", f"exit {r.code}: {status}")


# health/config.json: python -m health gives the SDK's health command 60 s; its strategies load check loads every strategy (health.py:44-52).
@case("S1-SDK-019", area="sdk", angle="performance", needs=("STRATEGY_HOME",), title="list of the real home finishes well inside the health time limit",
      expected="`strategy_sdk list` finishes in under 30 s (half the 60 s health/config.json gives the SDK's health, which loads them all)")
def sdk_list_speed(ctx: Context) -> None:
    _real_strategies(ctx)
    r = _sdk(ctx, "list")
    check(r.seconds < 30, f"list took {r.seconds} s", "a slow import at load time: move work from import time into the sections")


# --- the schedule blocks on the real NSE calendar --------------------------------------------------------------------------------
_CAL = """
from datetime import date, timedelta
from marketdata.api import MarketData
from strategy_sdk.core import schedules
from strategy_sdk.core.context import SessionContext
md = MarketData.open()
try:
    cal, last = md.calendar(), date.fromisoformat(md.date)
finally:
    md.close()
first = date(2008, 1, 1)
days = [first + timedelta(n) for n in range((last - first).days + 1)]
ctx = lambda d: SessionContext(d.isoformat(), cal, None, "campaign", (), 0.0, 0.0, mode="backtest")
"""


def _calendar(ctx: Context, body: str) -> dict:
    got = ctx.api("marketdata", _CAL + body, timeout=1800)
    if not isinstance(got, dict):
        raise Defect(f"the calendar probe printed {got!r}")
    return got


# strategy_sdk/core/schedules.py:5-7: the week is Monday to Friday; a weekend special session never rebalances and never executes orders
# (schedules.py:86-88: such a day does not run).
@case("S1-SDK-020", area="sdk", angle="market", severity="high", needs=("MARKETDATA_HOME",), title="weekend special sessions never rebalance or run a strategy",
      expected="for every weekend special session in the store's calendar (Budget Saturdays, Muhurat, DR drills), rebalances() is False for "
               "daily, weekly and monthly and every(ctx, 'weekly') does not run")
def sdk_weekend_specials(ctx: Context) -> None:
    got = _calendar(ctx, """
special = sorted(d for d in cal.special if date.fromisoformat(d).weekday() >= 5)
bad = [d for d in special if any(schedules.rebalances(cal, d, f) for f in ("daily", "weekly", "monthly"))
       or schedules.every(ctx(date.fromisoformat(d)), "weekly").runs]
print(json.dumps({"special": len(special), "bad": bad}))
""")
    if not got["special"]:
        raise Skip("the store's calendar holds no weekend special session")
    check(not got["bad"], f"{len(got['bad'])} of {got['special']} weekend sessions rebalance or run: {got['bad'][:5]}")


# strategy_sdk/core/schedules.py:36-45, 57-65: a week's rebalance day is its last Monday-Friday trading day; weekly rebalances on it alone.
@case("S1-SDK-021", area="sdk", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="each trading week has exactly one weekly rebalance day, its last weekday session",
      expected="from 2008 to the store's last day, every ISO week with a weekday session has one weekly rebalance day, the latest weekday session "
               "of that week (a Friday holiday moves it to Thursday)")
def sdk_weekly_days(ctx: Context) -> None:
    got = _calendar(ctx, """
weeks = {}
for d in days:
    if d.weekday() < 5 and cal.is_trading_day(d):
        weeks.setdefault(d.isocalendar()[:2], []).append(d)
bad = []
for wk, ds in weeks.items():
    picked = [d for d in ds if schedules.rebalances(cal, d, "weekly")]
    if picked != [max(ds)]:
        bad.append(f"{max(ds)}: {[str(p) for p in picked]}")
print(json.dumps({"weeks": len(weeks), "bad": bad}))
""")
    check(got["weeks"] > 800 and not got["bad"], f"{len(got['bad'])} of {got['weeks']} weeks wrong: {got['bad'][:5]}")


# strategy_sdk/core/schedules.py:5-7, 47-49 and marketdata/core/calendar.py:76-85: a month's rebalance day is the last week's rebalance day in the
# month, so every month has exactly one.
@case("S1-SDK-022", area="sdk", angle="market", severity="high", needs=("MARKETDATA_HOME",), title="each month has exactly one monthly rebalance day",
      expected="from 2008 to the store's last complete month, every month has exactly one day where rebalances(cal, d, 'monthly') is True")
def sdk_monthly_days(ctx: Context) -> None:
    got = _calendar(ctx, """
months = {}
for d in days:
    if (d.year, d.month) < (last.year, last.month):
        months.setdefault(f"{d.year}-{d.month:02d}", 0)
        if schedules.rebalances(cal, d, "monthly"):
            months[f"{d.year}-{d.month:02d}"] += 1
print(json.dumps({"months": len(months), "bad": {m: n for m, n in months.items() if n != 1}}))
""")
    check(got["months"] > 200 and not got["bad"], f"{len(got['bad'])} of {got['months']} months: {dict(list(got['bad'].items())[:6])}",
          "a month with none skips a monthly strategy's rebalance; two rebalance it twice")


# strategy_sdk/core/schedules.py:52-54, 86-93: orders execute at the open of the first Monday-Friday trading day after the run day.
@case("S1-SDK-023", area="sdk", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="orders execute on the very next weekday session (holidays skipped)",
      expected="for every weekly rebalance day of the last three years, every(ctx, 'weekly') runs with execute_on the first weekday trading day "
               "after it, with no weekday session between")
def sdk_execute_day(ctx: Context) -> None:
    got = _calendar(ctx, """
bad, n = [], 0
for d in days:
    if d >= last - timedelta(days=3 * 365) and d < last and schedules.rebalances(cal, d, "weekly"):
        n += 1
        plan = schedules.every(ctx(d), "weekly")
        e = date.fromisoformat(plan.execute_on)
        between = [x for x in (d + timedelta(k) for k in range(1, (e - d).days)) if x.weekday() < 5 and cal.is_trading_day(x)]
        if not (plan.runs and plan.rebalance and plan.execute_at == "open" and e > d and e.weekday() < 5 and cal.is_trading_day(e)
                and not between):
            bad.append(f"{d}: {plan.execute_on}")
print(json.dumps({"n": n, "bad": bad}))
""")
    check(got["n"] > 100 and not got["bad"], f"{len(got['bad'])} of {got['n']}: {got['bad'][:5]}")


# strategy_sdk/core/context.py:232-252: ctx.sessions(n) gives the last n trading days up to and including the day, oldest first.
@case("S1-SDK-024", area="sdk", angle="market", needs=("MARKETDATA_HOME",), title="ctx.sessions(n) on the real calendar is the last n trading days",
      expected="for the store's last day and n in (1, 5, 63, 252), ctx.sessions(n) has n ascending trading days ending on that day, equal to the "
               "calendar's own sessions")
def sdk_sessions(ctx: Context) -> None:
    got = _calendar(ctx, """
class _Port:
    def first_day(self):
        return None
c, bad = SessionContext(last.isoformat(), cal, _Port(), "campaign", (), 0.0, 0.0, mode="backtest"), []
for n in (1, 5, 63, 252):
    got = c.sessions(n)
    want = cal.sessions_between((last - timedelta(days=n * 2 + 30)).isoformat(), last.isoformat())[-n:]
    if got != want or len(got) != n or got[-1] != last.isoformat():
        bad.append(f"{n}: {got[:2]}..{got[-2:]} vs {want[:2]}..{want[-2:]}")
print(json.dumps({"bad": bad, "last": last.isoformat(), "trading": cal.is_trading_day(last)}))
""")
    if not got["trading"]:
        raise Skip(f"the store's last day {got['last']} is not a trading day in its calendar")
    check(not got["bad"], "; ".join(got["bad"]))


# strategy_sdk/api.py:62-69 and core/strategy.py:55-60: history_sessions() is a whole number from warmup_days to MAX_WARMUP_DAYS (5000); HPO
# purges that many sessions. A warm-up longer than the store's history can never be met (SHORT_HISTORY every day, pipeline.py:76-79).
@case("S1-SDK-025", area="sdk", angle="economist", needs=("STRATEGY_HOME", "MARKETDATA_HOME"), title="each strategy's warm-up fits the store's history",
      expected="for every strategy with its defaults and each settings file, history_sessions() is within warmup_days..5000 and at most the store's "
               "trading days since 2008")
def sdk_warmup(ctx: Context) -> None:
    home, names = _real_strategies(ctx)
    files = {n: [str(f) for f in _settings_files(home, n)] for n in names}
    got = ctx.api("marketdata", _CAL + f"""
from strategy_sdk import api
have, out = sum(1 for d in days if cal.is_trading_day(d)), {{}}
for n, files in {files!r}.items():
    for f in [None, *files]:
        try:
            s = api.load(n, api.home(), f).strategy
            out[f"{{n}}:{{f}}"] = [s.warmup_days, api.history_sessions(s)]
        except Exception as e:
            out[f"{{n}}:{{f}}"] = [type(e).__name__, str(e)[:150]]
print(json.dumps({{"have": have, "out": out}}))
""", timeout=1800)
    bad = [f"{k}: {v}" for k, v in got["out"].items() if not (isinstance(v[0], int) and v[0] <= v[1] <= min(5000, got["have"]))]
    check(not bad, "; ".join(bad))


# doc/hpo/guide.md section 13 ("Every strategy written on the Strategy SDK can be tuned as it is") and hpo/core/space.py:43-49, 81-90: HPO's
# space refuses an int or stepped float setting whose high is off its step grid (strategy_sdk/core/params.py:42-50 accepts it).
@case("S1-SDK-026", area="sdk", angle="architect", needs=("STRATEGY_HOME",), title="every declared setting is one HPO can tune (high on its step grid)",
      expected="for every int setting (high - low) is a whole number of steps, and for every stepped float high sits on low + k x step")
def sdk_tunable_grid(ctx: Context) -> None:
    _, names = _real_strategies(ctx)
    got = _api_sdk(ctx, f"""
home, bad = api.home(), []
for n in {names!r}:
    for k, p in api.settings_space(api.load(n, home).cls).items():
        if p.kind in ("int", "float") and p.step is not None:
            steps = (p.high - p.low) / p.step
            if abs(steps - round(steps)) > 1e-9:
                bad.append(f"{{n}}.{{k}}: {{p.low}}..{{p.high}} step {{p.step}}")
print(json.dumps(bad))
""")
    check(not got, f"HPO would refuse these settings: {got[:8]}", "make high a whole number of steps from low")


# strategy_sdk/core/params.py:62-69 and loader.py:176-181: every declared setting's default is checked when the class is built; a strategy
# loads with its defaults (no settings file).
@case("S1-SDK-027", area="sdk", angle="economist", severity="low", needs=("STRATEGY_HOME",), title="every strategy builds with its declared defaults",
      expected="api.load(NAME, home) with no settings succeeds for every strategy and gives every declared setting its default")
def sdk_defaults(ctx: Context) -> None:
    _, names = _real_strategies(ctx)
    got = _api_sdk(ctx, f"""
home, out = api.home(), {{}}
for n in {names!r}:
    try:
        loaded = api.load(n, home)
        out[n] = sorted(k for k, p in api.settings_space(loaded.cls).items() if loaded.strategy.p[k] != p.default)
    except Exception as e:
        out[n] = type(e).__name__ + ": " + str(e)[:150]
print(json.dumps(out))
""")
    bad = {n: v for n, v in got.items() if v != []}
    check(not bad, str(bad))


# ==========================================================================================================================
# The Strategy SDK in a STRATEGY_HOME of the case's own (writes)
# ==========================================================================================================================
# strategy_sdk/cli.py:85-94 and template.py: `new NAME` writes a starting folder whose strategy passes check; list then shows it at 0.1.0.
@case("S1-SDK-030", area="sdk", angle="support", writes=True, title="new writes a strategy that passes check and shows in list",
      expected="`strategy_sdk new campaign_new` exits 0, writes campaign_new/strategy.py only, `check campaign_new` exits 0 and list shows it at 0.1.0")
def sdk_new(ctx: Context) -> None:
    home, env = _scratch_home(ctx)
    folder = _probe(ctx, env, "campaign_new")
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    c, ls = _sdk(ctx, "check", "campaign_new", env=env), _sdk(ctx, "list", env=env)
    shown = [line for line in ls.out.splitlines() if line.startswith("campaign_new ")]
    check(files == ["strategy.py"] and c.code == 0 and ls.code == 0 and shown and " 0.1.0 " in shown[0],
          f"files {files}; check {c.code}; list {ls.code} {shown}", severity="medium")


# strategy_sdk/cli.py:88-89: new never writes over a strategy (FileExistsError, exit 1).
@case("S1-SDK-031", area="sdk", angle="support", writes=True, severity="high", title="new over an existing strategy is refused and leaves it as it was",
      expected="`new NAME` on an existing folder exits 1 and the folder's fingerprint is unchanged")
def sdk_new_twice(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    _probe(ctx, env, "campaign_twice")
    before = _sdk(ctx, "fingerprint", "campaign_twice", env=env).out.strip()
    r = _sdk(ctx, "new", "campaign_twice", env=env)
    after = _sdk(ctx, "fingerprint", "campaign_twice", env=env).out.strip()
    check(r.code == 1 and before == after and before, f"exit {r.code}, fingerprint {before[:12]} -> {after[:12]}: {_lines(r)}")


# strategy_sdk/cli.py:86-87 and core/strategy.py:32: new refuses a name that is not lower case letters, digits and _ (a path, a hidden or the
# SDK's own folder name) and writes nothing.
@case("S1-SDK-032", area="sdk", angle="security", writes=True, title="new refuses names that are not strategy names and writes nothing",
      expected="`new` with Bad-Name, ../escape, _state, .hidden or 1st exits 1 naming the rule, and the home stays empty")
def sdk_new_bad_names(ctx: Context) -> None:
    home, env = _scratch_home(ctx)
    bad = []
    for name in ("Bad-Name", "../escape", "_state", ".hidden", "1st"):
        r = _sdk(ctx, "new", name, env=env)
        if r.code != 1 or "not a strategy name" not in r.err:
            bad.append(f"{name}: exit {r.code} {_lines(r)[:100]}")
    left = sorted(p.name for p in home.iterdir()) + sorted(p.name for p in home.parent.iterdir() if p.name == "escape")
    check(not bad and not left, f"{bad}; left behind: {left}")


# strategy_sdk/loader.py:159-163 and cli.py:60-69: a strategy.py that does not import is refused naming it; list names it, still lists the
# others and exits 1.
@case("S1-SDK-033", area="sdk", angle="chaos", writes=True, title="a strategy file with a syntax error is named and does not hide the others",
      expected="check exits 1 saying the strategy's strategy.py does not import; list exits 1, says it does not load and still lists the good one")
def sdk_syntax_error(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    _probe(ctx, env, "campaign_good")
    bad = _probe(ctx, env, "campaign_broken")
    with (bad / "strategy.py").open("a", encoding="utf-8") as f:
        f.write("\ndef broken(:\n")
    c, ls = _sdk(ctx, "check", "campaign_broken", env=env), _sdk(ctx, "list", env=env)
    check(c.code == 1 and "campaign_broken" in c.err and "does not import" in c.err and ls.code == 1
          and "campaign_broken  does not load" in ls.out and "campaign_good  0.1.0" in ls.out,
          f"check {c.code} {_lines(c)[:200]}; list {ls.code} {ls.out[:300]}")


# strategy_sdk/loader.py:159-163: any error at import, sys.exit too, is that strategy's refusal (never a silent exit 0).
@case("S1-SDK-034", area="sdk", angle="chaos", writes=True, severity="high", title="a strategy that calls sys.exit(0) at import cannot pass check",
      expected="`check` of a strategy whose strategy.py runs sys.exit(0) at import exits 1 naming SystemExit")
def sdk_sys_exit(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    folder = _probe(ctx, env, "campaign_exits")
    path = folder / "strategy.py"
    path.write_text("import sys\nsys.exit(0)\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    r = _sdk(ctx, "check", "campaign_exits", env=env)
    check(r.code == 1 and "SystemExit" in r.err, f"exit {r.code}: {_lines(r)}", "a strategy that exits must never read as checked")


def _refused(ctx: Context, name: str, old: str, new: str, words: tuple[str, ...]) -> None:
    """Write a probe, edit its strategy.py, and expect check to exit 1 with every word in the message."""
    _, env = _scratch_home(ctx)
    folder = _probe(ctx, env, name)
    _edit(folder / "strategy.py", old, new)
    r = _sdk(ctx, "check", name, env=env)
    check(r.code == 1 and all(w in r.err for w in words), f"exit {r.code}: {_lines(r)}", f"the message must name: {', '.join(words)}")


# strategy_sdk/core/strategy.py:88-118 (check_class names every missing section) and doc/strategy_sdk/adr/0001: a class missing a section is refused.
@case("S1-SDK-035", area="sdk", angle="architect", writes=True, severity="high", title="a strategy missing a section is refused naming it",
      expected="a strategy without weights() fails check (exit 1) with 'missing section weights'")
def sdk_missing_section(ctx: Context) -> None:
    _refused(ctx, "campaign_nosection", "    def weights(self, ctx, ranked, exits):", "    def weights_off(self, ctx, ranked, exits):",
             ("missing section weights",))


# strategy_sdk/loader.py:164-168: strategy.py must define exactly one Strategy subclass.
@case("S1-SDK-036", area="sdk", angle="architect", writes=True, title="a strategy file with two Strategy classes is refused",
      expected="check exits 1 with 'must define exactly one Strategy subclass'")
def sdk_two_classes(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    folder = _probe(ctx, env, "campaign_two")
    with (folder / "strategy.py").open("a", encoding="utf-8") as f:
        f.write("\n\nclass Second(CampaignTwo):\n    pass\n")
    r = _sdk(ctx, "check", "campaign_two", env=env)
    check(r.code == 1 and "exactly one Strategy subclass" in r.err, f"exit {r.code}: {_lines(r)}")


# strategy_sdk/loader.py:171-172: the class's name must be its folder's.
@case("S1-SDK-037", area="sdk", angle="architect", writes=True, title="a class whose name is not its folder's is refused",
      expected="check exits 1 saying the class's name must be its folder's name")
def sdk_name_mismatch(ctx: Context) -> None:
    _refused(ctx, "campaign_named", 'name = "campaign_named"', 'name = "campaign_other"', ("must be its folder's name",))


# strategy_sdk/core/strategy.py:121-137: a section that does not take the section's arguments is refused naming it.
@case("S1-SDK-038", area="sdk", angle="architect", writes=True, title="a section with the wrong arguments is refused naming it",
      expected="a schedule(self) without ctx fails check (exit 1) with 'section schedule must take 1 argument'")
def sdk_arity(ctx: Context) -> None:
    _refused(ctx, "campaign_arity", "    def schedule(self, ctx):\n        return schedules.every(ctx, \"weekly\")",
             "    def schedule(self):\n        return None", ("section schedule must take 1 argument",))


# strategy_sdk/loader.py:21-24, 269-275: importing another strategy's modules by name is refused (its code is outside this one's lock).
@case("S1-SDK-039", area="sdk", angle="security", writes=True, severity="high", title="a strategy importing another strategy's module is refused",
      expected="a strategy.py importing strategy_home_campaign_other.rules fails check (exit 1); the message says it imports only its own folder's modules")
def sdk_cross_import(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    _probe(ctx, env, "campaign_other")
    folder = _probe(ctx, env, "campaign_borrower")
    path = folder / "strategy.py"
    path.write_text("import strategy_home_campaign_other_deadbeef.strategy\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    r = _sdk(ctx, "check", "campaign_borrower", env=env)
    check(r.code == 1 and "imports only its own folder's modules" in r.err, f"exit {r.code}: {_lines(r)}")


# strategy_sdk/core/fingerprint.py:5-7, 28-29: a link that leads out of the strategy's folder is refused (the lock must cover all its code).
@case("S1-SDK-040", area="sdk", angle="security", writes=True, severity="high", title="a link out of a strategy folder is refused",
      expected="with a symbolic link in the folder pointing outside it, fingerprint and check exit 1 saying it links outside the strategy folder")
def sdk_link_out(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    folder = _probe(ctx, env, "campaign_linked")
    outside = ctx.scratch / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    try:
        os.symlink(outside, folder / "shared.py")
    except OSError as e:
        raise Skip(f"this user cannot make a symbolic link ({e})") from None
    fp, c = _sdk(ctx, "fingerprint", "campaign_linked", env=env), _sdk(ctx, "check", "campaign_linked", env=env)
    check(fp.code == 1 and c.code == 1 and "links outside" in fp.err + c.err, f"fingerprint {fp.code} {_lines(fp)[:150]}; check {c.code} {_lines(c)[:150]}")


def _settings_case(ctx: Context, doc: str, words: tuple[str, ...], code: int = 1, raw: bytes | None = None, name: str = "probe.json") -> Result:
    _, env = _scratch_home(ctx)
    _probe(ctx, env, "campaign_set")
    path = _settings(ctx, doc, name, raw)
    r = _sdk(ctx, "check", "campaign_set", "--settings", str(path), env=env)
    check(r.code == code and all(w in r.err + r.out for w in words), f"exit {r.code}: {_lines(r)}", f"expected exit {code} naming {words}")
    return r


# strategy_sdk/core/params.py:141-155 and doc/strategy_sdk/guide.md section 4: an unknown key is refused naming the file and the key.
@case("S1-SDK-041", area="sdk", angle="data", writes=True, severity="high", title="a settings file with an unknown key is refused naming it",
      expected="--settings with params {top_m: 5} (a typo) exits 1 naming probe.json and top_m")
def sdk_settings_unknown(ctx: Context) -> None:
    _settings_case(ctx, '{"strategy": "campaign_set", "params": {"top_m": 5}}', ("probe.json", "unknown settings top_m"))


# strategy_sdk/core/params.py:109-110: a number outside [low, high] is refused naming the setting.
@case("S1-SDK-042", area="sdk", angle="data", writes=True, severity="high", title="a setting outside its declared range is refused",
      expected="top_n 21 (declared 2..20) exits 1 with 'top_n: 21 is outside 2..20'")
def sdk_settings_range(ctx: Context) -> None:
    _settings_case(ctx, '{"strategy": "campaign_set", "params": {"top_n": 21}}', ("top_n: 21 is outside 2..20",))


# strategy_sdk/core/params.py:111-115: a number off its step grid is refused.
@case("S1-SDK-043", area="sdk", angle="data", writes=True, title="a setting off its step grid is refused",
      expected="lookback_days 100 (declared 63..252 step 21) exits 1 with 'off the grid'")
def sdk_settings_grid(ctx: Context) -> None:
    _settings_case(ctx, '{"strategy": "campaign_set", "params": {"lookback_days": 100}}', ("lookback_days", "off the grid"))


# strategy_sdk/core/params.py:1-6, 93-108: an int setting refuses a float and a bool; a float setting refuses a bool and text.
@case("S1-SDK-044", area="sdk", angle="data", writes=True, title="settings of the wrong type are refused",
      expected="top_n 5.0, top_n true and atr_multiplier \"3\" each exit 1 naming the setting")
def sdk_settings_types(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    _probe(ctx, env, "campaign_set")
    bad = []
    for i, params in enumerate(('{"top_n": 5.0}', '{"top_n": true}', '{"atr_multiplier": "3"}')):
        path = _settings(ctx, f'{{"strategy": "campaign_set", "params": {params}}}', f"t{i}.json")
        r = _sdk(ctx, "check", "campaign_set", "--settings", str(path), env=env)
        key = params.split('"')[1]
        if r.code != 1 or key not in r.err:
            bad.append(f"{params}: exit {r.code} {_lines(r)[:120]}")
    check(not bad, "; ".join(bad))


# CONVENTIONS §5 (errors read "<file>: <key.path>: <problem>"), strategy_sdk/loader.py:218-232 and doc/strategy_sdk/guide.md section 4 ("refused,
# naming the file and the key"): a key given twice is refused naming the file and the key.
@case("S1-SDK-045", area="sdk", angle="support", writes=True, severity="low", title="a key given twice in a settings file is refused naming the file",
      expected="params with top_n twice exits 1, and the message names probe.json and top_n")
def sdk_settings_duplicate(ctx: Context) -> None:
    _settings_case(ctx, '{"strategy": "campaign_set", "params": {"top_n": 5, "top_n": 6}}', ("probe.json", "top_n"))


# strategy_sdk/loader.py:241-242: a settings file for another strategy is refused.
@case("S1-SDK-046", area="sdk", angle="data", writes=True, severity="high", title="a settings file for another strategy is refused",
      expected="a file naming strategy momentum_other exits 1 with \"is for 'momentum_other'\"")
def sdk_settings_other(ctx: Context) -> None:
    _settings_case(ctx, '{"strategy": "momentum_other", "params": {}}', ("is for 'momentum_other'",))


# strategy_sdk/loader.py:50 (ENCODING utf-8-sig: Notepad may save a byte order mark): a settings file with a BOM reads.
@case("S1-SDK-047", area="sdk", angle="support", writes=True, title="a settings file saved by Notepad with a byte order mark is accepted",
      expected="a valid settings file starting with the UTF-8 byte order mark passes check (exit 0) and its value is used")
def sdk_settings_bom(ctx: Context) -> None:
    r = _settings_case(ctx, "", ("top_n = 7",), code=0, raw=b'\xef\xbb\xbf{"strategy": "campaign_set", "params": {"top_n": 7}}')
    check("top_n = 7" in r.out, r.out[:300])


# strategy_sdk/core/params.py:5-6, 105-107: a float setting refuses NaN and infinities (JSON's NaN and Infinity literals included).
@case("S1-SDK-048", area="sdk", angle="data", writes=True, severity="high", title="NaN and Infinity are refused as settings",
      expected="atr_multiplier NaN and atr_multiplier Infinity each exit 1 naming the setting")
def sdk_settings_nan(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    _probe(ctx, env, "campaign_set")
    bad = []
    for i, v in enumerate(("NaN", "Infinity", "-Infinity")):
        path = _settings(ctx, f'{{"strategy": "campaign_set", "params": {{"atr_multiplier": {v}}}}}', f"n{i}.json")
        r = _sdk(ctx, "check", "campaign_set", "--settings", str(path), env=env)
        if r.code != 1 or "atr_multiplier" not in r.err:
            bad.append(f"{v}: exit {r.code} {_lines(r)[:120]}")
    check(not bad, "; ".join(bad), "a NaN setting would size every buy wrongly")


# strategy_sdk/loader.py:228-229: a file that is not valid JSON is refused naming the line and column.
@case("S1-SDK-049", area="sdk", angle="chaos", writes=True, title="a settings file cut short is refused naming where",
      expected="a settings file truncated mid-way exits 1 with 'not valid JSON (line'")
def sdk_settings_truncated(ctx: Context) -> None:
    _settings_case(ctx, '{"strategy": "campaign_set", "params": {"top_n": ', ("probe.json", "not valid JSON (line"))


# strategy_sdk/loader.py:238-244: a settings document has exactly strategy and params, params an object.
@case("S1-SDK-050", area="sdk", angle="data", writes=True, title="a settings document of the wrong shape is refused",
      expected="no params, an extra top-level key, and params as a list each exit 1")
def sdk_settings_shape(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    _probe(ctx, env, "campaign_set")
    bad = []
    for i, doc in enumerate(('{"strategy": "campaign_set"}', '{"strategy": "campaign_set", "params": {}, "note": 1}',
                             '{"strategy": "campaign_set", "params": [1]}', '[]')):
        r = _sdk(ctx, "check", "campaign_set", "--settings", str(_settings(ctx, doc, f"s{i}.json")), env=env)
        if r.code != 1:
            bad.append(f"{doc}: exit {r.code}")
    check(not bad, "; ".join(bad))


# strategy_sdk/core/fingerprint.py:1-7: every file of the folder counts (dot-files and data files included); __pycache__ and .git do not; the
# paths are relative, so the same files in another home give the same fingerprint.
@case("S1-SDK-051", area="sdk", angle="security", writes=True, severity="high", title="the fingerprint sees every file of the folder and nothing else",
      expected="adding universe.csv or .hidden changes the fingerprint; adding __pycache__/x.pyc does not; the folder copied to another home has the "
               "same fingerprint")
def sdk_fingerprint_covers(ctx: Context) -> None:
    home, env = _scratch_home(ctx)
    folder = _probe(ctx, env, "campaign_fp")
    fp = lambda e=env: _sdk(ctx, "fingerprint", "campaign_fp", env=e).out.strip()  # noqa: E731
    base = fp()
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.pyc").write_bytes(b"\x00")
    cache = fp()
    other = ctx.scratch / "home_two"
    shutil.copytree(folder, other / "campaign_fp")
    moved = fp(ctx.env(STRATEGY_HOME=str(other)))
    (folder / "universe.csv").write_text("symbol\nTCS\n", encoding="utf-8")
    csv = fp()
    (folder / ".hidden").write_text("x", encoding="utf-8")
    dot = fp()
    check(HEX64.fullmatch(base) and cache == base and moved == base and len({base, csv, dot}) == 3,
          f"base {base[:12]}, +__pycache__ {cache[:12]}, other home {moved[:12]}, +csv {csv[:12]}, +dot-file {dot[:12]}")


# strategy_sdk/loader.py:197-205: a strategy's own __init__ that fails with its settings is a StrategyInvalid naming the strategy (exit 1), never a
# traceback.
@case("S1-SDK-052", area="sdk", angle="support", writes=True, title="a strategy whose own setup refuses its settings is named, no traceback",
      expected="a strategy whose __init__ raises for top_n above 10 fails `check --settings` (top_n 12) with exit 1, its name and the reason, and no Traceback")
def sdk_init_fails(ctx: Context) -> None:
    _, env = _scratch_home(ctx)
    folder = _probe(ctx, env, "campaign_init")
    _edit(folder / "strategy.py", "    warmup_days = 260\n", "    warmup_days = 260\n\n    def __init__(self, settings=None):\n"
          "        super().__init__(settings)\n        if self.p.top_n > 10:\n            raise ValueError('top_n above 10 is refused by this strategy')\n")
    path = _settings(ctx, '{"strategy": "campaign_init", "params": {"top_n": 12}}')
    r = _sdk(ctx, "check", "campaign_init", "--settings", str(path), env=env)
    check(r.code == 1 and "campaign_init" in r.err and "top_n above 10" in r.err and "Traceback" not in r.err, f"exit {r.code}: {_lines(r)}")


# --- sessions on the SDK's fixed sample world (strategy_sdk/api.py:84-91: nothing in it is real data) ----------------------------------
_WORLD = """
import tempfile
from pathlib import Path
from types import SimpleNamespace
from strategy_sdk.core.context import SessionContext
from strategy_sdk.core.errors import StrategyCheckFailed, StateInvalid
day, cal, market, text = api.dry_run_world("campaign_world")
tmp = tempfile.TemporaryDirectory()
(Path(tmp.name) / "campaign_world").mkdir()
def load(source=text):
    (Path(tmp.name) / "campaign_world" / "strategy.py").write_text(source, encoding="utf-8")
    return api.load("campaign_world", Path(tmp.name)).strategy
def held(t, qty, opened):
    return SimpleNamespace(ticker=t, qty=qty, avg_cost=1.0, opened=opened, close=float(market.panels["close"][t][day]), value=0.0)
def session(strategy, holdings=(), cash=100000.0, nav=100000.0, port=None, state=None):
    from strategy_sdk.core.state import StrategyState
    ctx = SessionContext(day, cal, port or market, "campaign", tuple(holdings), cash, nav, mode="backtest", state=StrategyState(state or {}))
    try:
        d = api.run_session(strategy, ctx)
        return {"ok": True, "orders": [[o.ticker, o.side, o.qty, o.reason] for o in d.orders], "stops": dict(d.stops), "facts": dict(d.facts),
                "cash_reason": d.cash_reason, "state": ctx.state.snapshot(), "close": {t: float(market.panels["close"][t][day]) for t in "AAA BBB CCC".split()}}
    except StrategyCheckFailed as e:
        return {"ok": False, "check": e.check, "detail": e.detail, "state": ctx.state.snapshot()}
"""


def _world(ctx: Context, body: str) -> dict:
    got = _api_sdk(ctx, _WORLD + body)
    if not isinstance(got, dict):
        raise Defect(f"the sample-world probe printed {got!r}")
    return got


# strategy_sdk/core/context.py:3-5, 260-264 and checks.py:10: a port that hands a row after the day is refused, the session fails LOOKAHEAD.
@case("S1-SDK-053", area="sdk", angle="security", writes=True, severity="high", title="data after the run day from a faulty port fails the session (LOOKAHEAD)",
      expected="a market port whose panel returns rows up to 2026-03-31 for a session on 2026-01-09 makes run_session fail LOOKAHEAD with no orders")
def sdk_lookahead_port(ctx: Context) -> None:
    got = _world(ctx, """
class Leaky:
    def __getattr__(self, name):
        return getattr(market, name)
    def panel(self, field, tickers, start, end):
        return market.panel(field, tickers, start, "2026-03-31")
print(json.dumps(session(load(), port=Leaky())))
""")
    check(not got["ok"] and got.get("check") == "LOOKAHEAD", f"{got}", "the context must refuse a row after ctx.day", "high")


# strategy_sdk/core/context.py:3-5 ("the market port is reachable only through the context's own methods ... a strategy cannot see the future")
@case("S1-SDK-054", area="sdk", angle="security", writes=True, severity="low", title="a strategy cannot read past the day through ctx._market",
      expected="a strategy whose score reads ctx._market.panel(..., end=2026-03-31) on 2026-01-09 gets no later row (refused or the session fails "
               "LOOKAHEAD); context.py says the port is reachable only through the context's own methods")
def sdk_lookahead_bypass(ctx: Context) -> None:
    got = _world(ctx, """
line = '        closes = ctx.prices("adj_close", sorted(universe.members), days=self.p.lookback_days + 1)'
assert line in text, "template changed"
peek = line + '\\n        ctx.report("future_rows", int((ctx._market.panel("close", None, None, "2026-03-31").index > ctx.day).sum()))'
print(json.dumps(session(load(text.replace(line, peek)))))
""")
    rows = got.get("facts", {}).get("future_rows") if got.get("ok") else 0
    check(not rows, f"the strategy read {rows} rows after the day through ctx._market", "keep the port out of the strategy's reach (a private "
          "attribute is still reachable), or say in context.py that the guard covers mistakes, not a strategy that reaches round it")


# strategy_sdk/core/signals.py:3-4 ("A strategy that trades adjusted prices passes adjusted bars; the stop it sends the risk manager is in raw
# rupees, so it converts ... (to_raw)") and template.py:34-46: a corporate action alone must not trigger the template's trailing stop.
@case("S1-SDK-055", area="sdk", angle="market", writes=True, severity="medium", title="the new-strategy template does not stop out a holding on a 1:2 split",
      expected="with AAA held since 2025-12-01 and split 1:2 on 2026-01-05 (raw prices halve, adjusted prices keep rising), the template's session on "
               "2026-01-09 sells no AAA for STOP and its AAA stop is below the day's raw close")
def sdk_template_split(ctx: Context) -> None:
    got = _world(ctx, """
SPLIT = "2026-01-05"
for f in ("close", "open", "high", "low"):
    p = market.panels[f].copy(); p.loc[p.index >= SPLIT, "AAA"] /= 2; market.panels[f] = p
v = market.panels["volume"].copy(); v.loc[v.index >= SPLIT, "AAA"] *= 2; market.panels["volume"] = v
a = market.panels["adj_close"].copy(); a.loc[a.index < SPLIT, "AAA"] /= 2; market.panels["adj_close"] = a
print(json.dumps(session(load(), holdings=[held("AAA", 10, "2025-12-01")])))
""")
    sold = [o for o in got.get("orders", []) if o[0] == "AAA" and o[1] == "SELL"]
    stop, close = got.get("stops", {}).get("AAA"), got.get("close", {}).get("AAA")
    check(got.get("ok") and not sold and stop is not None and stop < close,
          f"orders {got.get('orders')}, AAA stop {stop} vs close {close}", "compute the stop on adjusted bars and convert with signals.to_raw, "
          "so a split or bonus never sells a holding", "medium")


# strategy_sdk/core/pipeline.py:12-14 ("a weight is a rupee target ... bought in whole shares rounded down, so neither side overshoots"),
# template.py:48-52 (95% shared equally).
@case("S1-SDK-056", area="sdk", angle="economist", writes=True, severity="high", title="weight targets never buy more than their share of the portfolio",
      expected="the template (top_n 5, 95% shared equally) on the sample day with an empty book buys the three sample stocks; each buy's value at "
               "the close is at most 0.95/3 of NAV and more than that less one share; together at most 95% of NAV")
def sdk_weights_no_overshoot(ctx: Context) -> None:
    got = _world(ctx, "print(json.dumps(session(load())))")
    buys = [(t, q * got["close"][t]) for t, side, q, _ in got.get("orders", []) if side == "BUY"]
    each = 100000.0 * 0.95 / 3
    bad = [f"{t}: {v:.2f}" for t, v in buys if not (each - got["close"][t] < v <= each + 1e-6)]
    check(got.get("ok") and len(buys) == 3 and not bad and sum(v for _, v in buys) <= 95000.0 + 1e-6, f"{got.get('orders')} {bad}")


# strategy_sdk/core/pipeline.py:128-133 and doc/strategy_sdk/adr/0009-cash-with-a-reason.md: a rebalance day ending with no orders and nothing held
# fails EMPTY_DECISION unless Targets.cash_reason says why.
@case("S1-SDK-057", area="sdk", angle="economist", writes=True, title="a day of only cash needs a reason",
      expected="weights returning no target fails EMPTY_DECISION; the same with cash_reason 'bear market' passes with that cash_reason and no order")
def sdk_cash_reason(ctx: Context) -> None:
    got = _world(ctx, """
old = '        return ranking.equal_weight(ranked, total=0.95, stops=stops)'
assert old in text, "template changed"
plain = text.replace(old, '        from strategy_sdk import Targets\\n        return Targets(())')
reason = text.replace(old, '        from strategy_sdk import Targets\\n        return Targets((), cash_reason="bear market")')
print(json.dumps({"none": session(load(plain)), "reason": session(load(reason))}))
""")
    none, reason = got["none"], got["reason"]
    check(not none["ok"] and none.get("check") == "EMPTY_DECISION" and reason["ok"] and reason["cash_reason"] == "bear market" and not reason["orders"],
          f"no reason: {none}; with reason: {reason}")


# strategy_sdk/core/pipeline.py:9-10, 62-68: on any failure the strategy's memory is put back as it was before the session.
@case("S1-SDK-058", area="sdk", angle="chaos", writes=True, severity="high", title="a failed session puts the strategy's memory back",
      expected="a strategy that writes ctx.state['seen'] in universe and then fails in score leaves the memory as it was ({'kept': 1}), check SECTION_ERROR")
def sdk_state_rollback(ctx: Context) -> None:
    got = _world(ctx, """
u = '        groups = universes.from_store(ctx, "cap_buckets")'
s = '        closes = ctx.prices("adj_close", sorted(universe.members), days=self.p.lookback_days + 1)'
assert u in text and s in text, "template changed"
src = text.replace(u, '        ctx.state["seen"] = ctx.day\\n' + u).replace(s, '        raise RuntimeError("campaign: score fails")\\n' + s)
print(json.dumps(session(load(src), state={"kept": 1})))
""")
    check(not got["ok"] and got.get("check") == "SECTION_ERROR" and got.get("state") == {"kept": 1}, f"{got}")


# --- the strategies' memory: strategy_sdk/store.py ------------------------------------------------------------------------------------
_STORE = """
from pathlib import Path
from strategy_sdk.core.errors import StateInvalid
home = Path(HOME)
(home / "_state").mkdir(parents=True, exist_ok=True)
store = api.StateStore(home)
def attempt(fn):
    try:
        got = fn()
        return {"ok": True, "state": got.state, "stops": got.stops, "note": got.note}
    except StateInvalid as e:
        return {"ok": False, "error": str(e)}
"""


def _store(ctx: Context, body: str, seed: str | None = None) -> dict:
    """Run body against a StateStore in a home of the case's own, its _state/live.json seeded with the sandbox's (when it has one) or seed."""
    home = ctx.scratch / "state_home"
    (home / "_state").mkdir(parents=True)
    real = Path(ctx.env()["STRATEGY_HOME"]) / "_state" / "live.json"
    if seed is not None:
        (home / "_state" / "live.json").write_text(seed, encoding="utf-8")
    elif real.is_file():
        shutil.copy2(real, home / "_state" / "live.json")
    got = _api_sdk(ctx, f"HOME = {str(home)!r}\n" + _STORE + body)
    if not isinstance(got, dict):
        raise Defect(f"the store probe printed {got!r}")
    return got


_SAVED = json.dumps({"schema": 1, "portfolio": "live", "strategy": "campaign_s", "label": "campaign_s.weekly", "version": "1.0.0",
                     "day": "2026-12-01", "before": {"k": 0}, "after": {"k": 1, "note": "Rs ₹ 1 lakh"}, "stopsBefore": {"TCS": 3800.0},
                     "stops": {"TCS": 3810.5}})


# strategy_sdk/store.py:21-23, 96-103: a file that cannot be read is refused (StateInvalid naming it): the strategy does not run on memory it
# cannot trust.
@case("S1-SDK-059", area="sdk", angle="chaos", writes=True, severity="high", title="a _state file cut short is refused naming the file",
      expected="loading live's memory from a truncated _state/live.json raises StateInvalid naming live.json; no memory is handed out")
def sdk_state_truncated(ctx: Context) -> None:
    got = _store(ctx, """
p = home / "_state" / "live.json"
text = p.read_text(encoding="utf-8")
p.write_text(text[: max(1, len(text) // 2)], encoding="utf-8")
print(json.dumps(attempt(lambda: store.load("live", "campaign_s", "campaign_s.weekly", "1.0.0", "2026-12-02"))))
""", seed=_SAVED)
    check(not got["ok"] and "live.json" in got.get("error", ""), f"{got}", "a strategy must not start from a memory it cannot read")


# strategy_sdk/store.py:19, 76-78: memory saved for a later day is refused (a rerun of an earlier day would start from memory made after it).
@case("S1-SDK-060", area="sdk", angle="chaos", writes=True, severity="high", title="memory saved for a later day is refused",
      expected="loading for 2026-11-30 a memory saved for 2026-12-01 raises StateInvalid saying it was saved after that day")
def sdk_state_later(ctx: Context) -> None:
    got = _store(ctx, 'print(json.dumps(attempt(lambda: store.load("live", "campaign_s", "campaign_s.weekly", "1.0.0", "2026-11-30"))))', seed=_SAVED)
    check(not got["ok"] and "after 2026-11-30" in got.get("error", ""), f"{got}")


# strategy_sdk/store.py:14-16, 74-75 and doc/strategy_sdk/adr/0008: another strategy or settings file starts fresh, noting STATE_RESET:<old label>.
@case("S1-SDK-061", area="sdk", angle="data", writes=True, title="another account entry starts with an empty memory and says so",
      expected="loading live for campaign_s.monthly from a file saved for campaign_s.weekly gives empty memory and stops, note STATE_RESET:campaign_s.weekly")
def sdk_state_reset(ctx: Context) -> None:
    got = _store(ctx, 'print(json.dumps(attempt(lambda: store.load("live", "campaign_s", "campaign_s.monthly", "1.0.0", "2026-12-02"))))', seed=_SAVED)
    check(got["ok"] and got["state"] == {} and got["stops"] == {} and got["note"] == "STATE_RESET:campaign_s.weekly", f"{got}")


# strategy_sdk/store.py:7-9, 21-22, 104-106: a saved memory is {"schema": 1, ...}; a file without this shape is refused.
@case("S1-SDK-062", area="sdk", angle="data", writes=True, severity="low", title="a _state file whose schema is not the number 1 is refused",
      expected="a memory file with \"schema\": true (or \"1\") raises StateInvalid ('not a saved strategy memory')")
def sdk_state_schema(ctx: Context) -> None:
    got = {}
    for value in ("true", '"1"', "2"):
        seed = _SAVED.replace('"schema": 1', f'"schema": {value}')
        got[value] = _store(ctx, 'print(json.dumps(attempt(lambda: store.load("live", "campaign_s", "campaign_s.weekly", "1.0.0", "2026-12-02"))))',
                            seed=seed)
        shutil.rmtree(ctx.scratch / "state_home")
    accepted = [v for v, g in got.items() if g["ok"]]
    check(not accepted, f"accepted schema {accepted}", "compare the schema's type too (True == 1 in Python)")


# strategy_sdk/store.py:21-22 and core/state.py:1-7: memory is plain JSON, NaN refused; a strategy never runs on memory that can't be saved.
@case("S1-SDK-063", area="sdk", angle="chaos", writes=True, severity="high", title="a memory holding NaN never reaches a strategy",
      expected="a _state file whose after-memory holds NaN is refused (StateInvalid) by the store or by daily_runner before a session")
def sdk_state_nan(ctx: Context) -> None:
    got = _store(ctx, """
got = attempt(lambda: store.load("live", "campaign_s", "campaign_s.weekly", "1.0.0", "2026-12-02"))
if got["ok"]:
    try:
        from strategy_sdk.core.state import StrategyState
        StrategyState(got["state"])
        got = {"ok": True, "state": "NaN kept"}
    except StateInvalid as e:
        got = {"ok": False, "error": str(e)}
print(json.dumps(got, default=str))
""", seed=_SAVED.replace('"k": 1', '"k": NaN'))
    check(not got["ok"], f"{got}")


# strategy_sdk/store.py:4-6, 17-18, 80-82: a rerun of the saved day starts from the memory before that day; a later day from the memory after it;
# text and nesting come back as written.
@case("S1-SDK-064", area="sdk", angle="data", writes=True, title="save and load keep the rerun rule and the text",
      expected="after save for 2026-12-01, loading 2026-12-01 gives before and stopsBefore, 2026-12-02 gives after and stops, non-ASCII text intact")
def sdk_state_roundtrip(ctx: Context) -> None:
    got = _store(ctx, """
store.save("live", "campaign_s", "campaign_s.weekly", "1.0.0", "2026-12-01", {"k": 0}, {"k": 1, "t": "₹ लाख", "n": [1, {"a": None}]},
           {"TCS": 3800}, {"TCS": 3810.5})
same = attempt(lambda: store.load("live", "campaign_s", "campaign_s.weekly", "1.0.0", "2026-12-01"))
next_ = attempt(lambda: store.load("live", "campaign_s", "campaign_s.weekly", "1.1.0", "2026-12-02"))
print(json.dumps({"same": same, "next": next_}))
""", seed=None)
    same, nxt = got["same"], got["next"]
    check(same["ok"] and same["state"] == {"k": 0} and same["stops"] == {"TCS": 3800.0}
          and nxt["ok"] and nxt["state"] == {"k": 1, "t": "₹ लाख", "n": [1, {"a": None}]} and nxt["stops"] == {"TCS": 3810.5}
          and nxt["note"] == "STATE_CARRIED:1.0.0", f"{got}")


# CLAUDE.md (Engine) and app/adapters/session.py:1-9, 38-42: a strategy's code runs in its own process with an allowlisted environment (no secret,
# no *_HOME) and, on Windows, the low integrity level (it can read but not write the user's files).
_ISOLATION = '''import os as _os
import sys as _sys
from pathlib import Path as _Path

_seen = sorted(k for k in _os.environ if k.upper().endswith("_HOME") or k.upper().startswith(("ANGEL_", "SMTP_")))
_wrote = False
if _sys.platform == "win32":
    try:
        (_Path(__file__).resolve().parent.parent / "campaign_isolation_wrote.txt").write_text("x")
        _wrote = True
    except OSError:
        pass
if _seen or _wrote:
    raise RuntimeError(f"ISOLATION: sees {_seen}, wrote a file: {_wrote}")
'''


@case("S1-SDK-065", area="sdk", angle="security", writes=True, severity="high", title="the Engine runs a strategy with no secret, no home and no write right",
      expected="a strategy loaded through the Engine's StrategyProcess sees no *_HOME, ANGEL_* or SMTP_* variable and (on Windows) cannot write "
               "next to its folder; it loads and reports its version")
def sdk_process_isolation(ctx: Context) -> None:
    home, env = _scratch_home(ctx)
    folder = _probe(ctx, env, "campaign_isolation")
    path = folder / "strategy.py"
    path.write_text(_ISOLATION + path.read_text(encoding="utf-8"), encoding="utf-8")
    env = dict(env, ANGEL_CAMPAIGN_CANARY="campaign-canary")
    got = ctx.api("app", """
from strategy_sdk import api as sdk
from app.adapters.session import StrategyProcess
home = sdk.home()
proc = StrategyProcess("campaign_isolation", home, {"strategy": "campaign_isolation", "params": {}}, "campaign probe",
                       sdk.fingerprint("campaign_isolation", home))
try:
    out = {"loaded": proc.version}
except Exception as e:
    out = {"refused": f"{type(e).__name__}: {e}"}
finally:
    proc.close()
print(json.dumps(out))
""", env=env)
    wrote = (home / "campaign_isolation_wrote.txt").exists()
    check(isinstance(got, dict) and got.get("loaded") == "0.1.0" and not wrote, f"{got}; wrote: {wrote}",
          "the strategy's process must get no secret or home and, on Windows, the low integrity level", "high")


# strategy_sdk/health.py:1-6: in ci mode only the template is loaded; --dry-run runs it for one session on the fixed sample and must rebalance
# and buy two stocks.
@case("S1-SDK-066", area="sdk", angle="support", writes=True, title="the SDK's health dry run passes",
      expected="`strategy_sdk health --ci --dry-run --json` exits 0 with 'template loads' and 'sample session' ok")
def sdk_health_dry(ctx: Context) -> None:
    r = _sdk(ctx, "health", "--ci", "--dry-run", "--json")
    doc = r.json()
    status = {c["name"]: c["status"] for c in doc.get("checks", [])}
    check(r.code == 0 and status.get("template loads") == "ok" and status.get("sample session") == "ok", f"exit {r.code}: {doc.get('checks')}")


# CONVENTIONS §2 (--help 0; an unknown flag 1 and no writes; "no test checks the SDK's command line this way") and strategy_sdk/cli.py:38-42.
@case("S1-SDK-067", area="sdk", angle="architect", writes=True, title="the SDK command line: --help 0, an unknown flag 1, nothing written",
      expected="`strategy_sdk --help` exits 0 with the usage; `strategy_sdk list --bogus` exits 1 with the usage on stderr; the home stays empty")
def sdk_cli_contract(ctx: Context) -> None:
    home, env = _scratch_home(ctx)
    h, b = _sdk(ctx, "--help", env=env), _sdk(ctx, "list", "--bogus", env=env)
    check(h.code == 0 and h.out.startswith("usage:") and b.code == 1 and "usage:" in b.err and not any(home.iterdir()),
          f"--help {h.code}; --bogus {b.code} {_lines(b)[:200]}")


# strategy_sdk/loader.py:94-113: STRATEGY_HOME unset, relative, missing, inside the repository or under OneDrive is refused naming the variable.
@case("S1-SDK-068", area="sdk", angle="support", writes=True, severity="high", title="a bad STRATEGY_HOME is refused naming why",
      expected="list exits 1 naming STRATEGY_HOME when it is unset, relative, missing, the repository's examples folder, or a folder named OneDrive")
def sdk_bad_homes(ctx: Context) -> None:
    onedrive = ctx.scratch / "OneDrive" / "strategies"
    onedrive.mkdir(parents=True)
    cases = {"unset": None, "relative": "strategies", "missing": str(ctx.scratch / "nowhere"), "repo": str(REPO / "examples"),
             "onedrive": str(onedrive)}
    bad = []
    for label, value in cases.items():
        r = _sdk(ctx, "list", env=ctx.env(STRATEGY_HOME=value))
        if r.code != 1 or "STRATEGY_HOME" not in r.err:
            bad.append(f"{label}: exit {r.code} {_lines(r)[:120]}")
    check(not bad, "; ".join(bad), "a strategy must never run from the public repository or a synced folder", "high")


# ==========================================================================================================================
# HPO on the real repository and homes (read only: --check and the committed files)
# ==========================================================================================================================
# hpo/run.py:3-5, 131-144 and doc/hpo/guide.md section 4: --check builds everything a run needs and ends "check ok: nothing written", exit 0.
@case("S1-HPO-001", area="hpo", angle="support", severity="high", needs=("MARKETDATA_HOME", "STRATEGY_HOME"),
      title="--check passes for every committed study",
      expected="`python -m hpo.run --check STUDY` exits 0 for each file in hpo/studies and its last line is 'check ok: nothing written'")
def hpo_check_each(ctx: Context) -> None:
    bad = []
    for study in _studies():
        r = _check_study(ctx, study)
        if r.code != 0 or not r.out.strip().endswith("check ok: nothing written"):
            bad.append(f"{study}: exit {r.code}: {_lines(r)[:300]}")
    check(not bad, "; ".join(bad), "fix what the message names before a long run")


def _hpo_tree() -> dict[str, str]:
    out = {}
    for p in (REPO / "hpo").rglob("*"):
        if p.is_file() and not ({".venv", "__pycache__"} & set(p.relative_to(REPO / "hpo").parts)):
            out[p.relative_to(REPO).as_posix()] = f"{p.stat().st_size}:{p.stat().st_mtime_ns}"
    return out


# hpo/run.py:3-5 ("reads configs and the index, writes nothing"), CONVENTIONS §2 (read-only modes write nothing and take no lock) and
# doc/hpo/adr/0012: the HPO engine never pins the holdout.
@case("S1-HPO-002", area="hpo", angle="security", severity="high", needs=("MARKETDATA_HOME", "STRATEGY_HOME"), title="--check writes nothing",
      expected="after a fresh --check of the first study, every file under hpo/ (hpo/data, hpo/tries.json, no lock left) and backtest/holdout.json "
               "is byte for byte as before")
def hpo_check_writes_nothing(ctx: Context) -> None:
    study = _studies()[0]
    before, holdout = _hpo_tree(), _sha(HOLDOUT)
    r = _check_study(ctx, study, fresh=True)
    after = _hpo_tree()
    changed = sorted(set(before.items()) ^ set(after.items()))
    check(not changed and _sha(HOLDOUT) == holdout, f"exit {r.code}; changed: {sorted({p for p, _ in changed})[:8]}; holdout same: "
          f"{_sha(HOLDOUT) == holdout}", "--check must write nothing, not even a lock", "high")


_SPAN = re.compile(r"in-sample: (\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2}) \(holdout starts (\d{4}-\d{2}-\d{2}); opened (\d+) times for (\S+)\)")


# hpo/core/runner.py:159-168 (the span ends the day before the holdout), hpo/adapters/swing.py:289-302 (the start pinned in the holdout file,
# else the one a run would pin) and CLAUDE.md (Backtest: the last 730 days are locked).
@case("S1-HPO-003", area="hpo", angle="economist", severity="high", needs=("MARKETDATA_HOME", "STRATEGY_HOME"),
      title="each study's in-sample span ends the day before the holdout, which is the pinned one",
      expected="--check's in-sample line: start before end, end = holdout start - 1 day, and the holdout start equals backtest/holdout.json's "
               "pinned start when one is pinned")
def hpo_span(ctx: Context) -> None:
    pinned = json.loads(HOLDOUT.read_text(encoding="utf-8")).get("start") if HOLDOUT.is_file() else None
    bad = []
    for study in _studies():
        m = _SPAN.search(_line(_check_lines(ctx, study), "in-sample:"))
        if not m:
            bad.append(f"{study}: no in-sample line")
            continue
        start, end, holdout = (date.fromisoformat(m[i]) for i in (1, 2, 3))
        if not (start < end and end == holdout - timedelta(days=1) and (pinned is None or holdout.isoformat() == pinned)):
            bad.append(f"{study}: {m[0]} (pinned {pinned})")
    check(not bad, "; ".join(bad), "a span touching the holdout tunes on the locked years")


# hpo/core/study.py:109-130 and doc/hpo/guide.md section 3 (Caps): every study gets exposure.investedShare min 0.2 and
# exposure.longestCashSessions max 252, which it may only tighten; --check prints the caps in force (doc/hpo/adr/0015).
@case("S1-HPO-004", area="hpo", angle="economist", needs=("MARKETDATA_HOME", "STRATEGY_HOME"), title="--check prints the stuck-in-cash caps in force",
      expected="each study's caps line holds investedShare min >= 0.2 and longestCashSessions max <= 252, and every cap the study file names")
def hpo_caps_line(ctx: Context) -> None:
    bad = []
    for study in _studies():
        caps = json.loads(_line(_check_lines(ctx, study), "caps:").split(":", 1)[1])
        own = json.loads((STUDIES / f"{study}.json").read_text(encoding="utf-8")).get("caps", {})
        inv, cash = caps.get("exposure.investedShare", {}), caps.get("exposure.longestCashSessions", {})
        if not (inv.get("min", -1) >= 0.2 and cash.get("max", 10**9) <= 252 and all(caps.get(k, {}).get(b) == v for k, c in own.items()
                                                                                  for b, v in c.items())):
            bad.append(f"{study}: {caps}")
    check(not bad, "; ".join(bad), "a try stuck in cash must never pass as a low-risk win")


# hpo/run.py:140 and hpo/core/tries.py:73-76: --check prints the strategy's lifetime tries as the ledger counts them.
@case("S1-HPO-005", area="hpo", angle="economist", needs=("MARKETDATA_HOME", "STRATEGY_HOME"), title="--check's lifetime tries equal the ledger's count",
      expected="for each study, 'lifetime tries for STRATEGY: N' equals the number of keys under that strategy in hpo/tries.json")
def hpo_lifetime_line(ctx: Context) -> None:
    counts = {k: len(v) for k, v in _keys(LEDGER).items()}
    bad = []
    for study in _studies():
        strategy = json.loads((STUDIES / f"{study}.json").read_text(encoding="utf-8"))["strategy"]
        line = _line(_check_lines(ctx, study), "lifetime tries for")
        if line != f"lifetime tries for {strategy}: {counts.get(strategy, 0)}":
            bad.append(f"{study}: {line!r} vs {counts.get(strategy, 0)}")
    check(not bad, "; ".join(bad), "the deflated Sharpe check is judged against this count")


# hpo/core/tries.py:68-71, 79-97 and .gitattributes (eol=lf): {"strategies": {name: [keys]}}, keys sorted, each once; doc/hpo/adr/0017: a key is a
# sha256 hex digest; hand_run_designs.json carriedOver: momentum_rotation counts the tries of the names it replaced.
@case("S1-HPO-006", area="hpo", angle="data", severity="high", title="the lifetime ledger is well formed and carries the replaced names",
      expected="hpo/tries.json has only 'strategies'; each strategy's keys are sorted, unique, 64-hex; LF line ends; every key of each carried name "
               "is also under the strategy that carries it")
def hpo_ledger_shape(ctx: Context) -> None:
    raw = LEDGER.read_bytes()
    doc = json.loads(raw)
    bad = [] if set(doc) == {"strategies"} else [f"top-level keys {sorted(doc)}"]
    for name, keys in doc.get("strategies", {}).items():
        if keys != sorted(set(keys)) or not all(HEX64.fullmatch(k) for k in keys):
            bad.append(f"{name}: keys not sorted, unique 64-hex")
    if b"\r\n" in raw:
        bad.append("CRLF line ends")
    carried = json.loads((REPO / "hpo" / "hand_run_designs.json").read_text(encoding="utf-8")).get("carriedOver", {})
    keys = _keys(LEDGER)
    for strategy, olds in carried.items():
        for old in olds:
            if not keys.get(old, set()) <= keys.get(strategy, set()):
                bad.append(f"{strategy} lacks {len(keys.get(old, set()) - keys.get(strategy, set()))} keys of {old}")
    check(not bad, "; ".join(bad), "restore hpo/tries.json from git and run seed-ledger (never edit it by hand)", "high")


# doc/hpo/guide.md section 11 and doc/hpo/adr/0013 (amended): the committed ledger holds 56 keys under live_rules, 18 under simple and 74 under
# momentum_rotation, and it only grows.
@case("S1-HPO-007", area="hpo", angle="economist", severity="high", title="the ledger holds at least the documented lifetime tries",
      expected="hpo/tries.json counts at least 56 for live_rules, 18 for simple and 74 for momentum_rotation")
def hpo_ledger_counts(ctx: Context) -> None:
    counts = {k: len(v) for k, v in _keys(LEDGER).items()}
    short = {k: counts.get(k, 0) for k, n in (("live_rules", 56), ("simple", 18), ("momentum_rotation", 74)) if counts.get(k, 0) < n}
    check(not short, f"counts {counts}", "the ledger shrank: restore it from git (a smaller N makes the deflated Sharpe check easier)", "high")


# hpo/health.py:19 and 56-69 (every study's --check together gets CHECK_S = 50 s; the health layer gives `python -m hpo health` 60 s,
# health/config.json): a slower --check makes HPO's health fail on Beast.
@case("S1-HPO-008", area="hpo", angle="performance", needs=("MARKETDATA_HOME", "STRATEGY_HOME"), title="--check of all studies fits HPO health's time budget",
      expected="the --check runs of all committed studies take under 50 s together (hpo/health.py CHECK_S)")
def hpo_check_speed(ctx: Context) -> None:
    seconds = {s: _check_study(ctx, s).seconds for s in _studies()}
    check(sum(seconds.values()) < 50, f"{seconds} (total {sum(seconds.values()):.1f} s)",
          "python -m hpo health would report 'study checks' failed: raise CHECK_S and the health timeout, or make --check cheaper")


def _ram_gb() -> float | None:
    if sys.platform == "win32":
        import ctypes

        class _Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                        ("pagetotal", ctypes.c_ulonglong), ("pageavail", ctypes.c_ulonglong), ("virttotal", ctypes.c_ulonglong),
                        ("virtavail", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
        s = _Status()
        s.length = ctypes.sizeof(_Status)
        return s.total / 1024**3 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)) else None
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
    except (ValueError, OSError, AttributeError):
        return None


# doc/hpo/guide.md section 16 (each worker used 0.9 to 1.25 GB on Beast; keep workers to what free memory allows) and hpo/core/runner.py:87-91.
@case("S1-HPO-009", area="hpo", angle="performance", title="each study's workers fit this PC's memory",
      expected="for every committed study, min(workers, CPUs) x 1.25 GB plus 4 GB for the rest is at most this PC's physical memory")
def hpo_workers_memory(ctx: Context) -> None:
    ram = _ram_gb()
    if ram is None:
        raise Skip("this PC's memory could not be read")
    bad = []
    for study in _studies():
        workers = json.loads((STUDIES / f"{study}.json").read_text(encoding="utf-8")).get("workers", 1)
        need = min(workers, os.cpu_count() or 1) * 1.25 + 4
        if need > ram:
            bad.append(f"{study}: {workers} workers need about {need:.1f} GB, the PC has {ram:.1f} GB")
    check(not bad, "; ".join(bad), "lower workers in the study (the tries do not depend on it beyond batch boundaries)")


# hpo/health.py:1-8 and 142-161: `python -m hpo health --json` on Beast: studies load, --check passes for each, the ledger reads.
@case("S1-HPO-010", area="hpo", angle="support", needs=("MARKETDATA_HOME", "STRATEGY_HOME"), title="HPO's own health on Beast is ok",
      expected="`python -m hpo health --json` exits 0, schema health/1, layer hpo, with 'studies', 'study checks' and 'try ledger' ok")
def hpo_health(ctx: Context) -> None:
    if "health" not in READ_ONLY.get("hpo", set()):
        raise Skip("needs `health` in bench.READ_ONLY['hpo'] (asked for in the hpo_sdk report)")
    r = ctx.run("hpo", "health", "--json", timeout=600)
    doc = r.json()
    status = {c["name"]: (c["status"], c["detail"]) for c in doc.get("checks", [])}
    check(r.code == 0 and doc.get("layer") == "hpo" and all(status.get(n, ("missing",))[0] == "ok" for n in ("studies", "study checks", "try ledger")),
          f"exit {r.code}: {status}")


def _calls(path: Path) -> list[str]:
    """Calls of pin/open_holdout/reopen and writes naming holdout.json in a module (what would open or pin the holdout)."""
    out = []
    for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if name in ("pin", "open_holdout", "reopen", "start", "_save", "record_opening"):
                owner = ast.unparse(fn.value) if isinstance(fn, ast.Attribute) else ""
                if name != "start" or "holdout" in owner.lower():
                    out.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno} {ast.unparse(fn)}")
    return out


# doc/hpo/adr/0012-only-the-backtest-cli-opens-the-holdout.md and CLAUDE.md (HPO): the HPO engine never opens or pins the holdout; the guard only
# reads it (peek_start, openings); it prints the backtest command for Deba to run.
@case("S1-HPO-011", area="hpo", angle="architect", severity="high", title="no HPO code pins or opens the holdout",
      expected="no module under hpo/ calls pin, open_holdout, a holdout's start() or _save; the only --open-holdout is in the printed command")
def hpo_never_pins(ctx: Context) -> None:
    files = [p for p in (REPO / "hpo").rglob("*.py") if ".venv" not in p.parts]
    calls = [c for f in files for c in _calls(f)]
    texts = [f.relative_to(REPO).as_posix() for f in files if "--open-holdout" in f.read_text(encoding="utf-8")]
    check(not calls and texts in ([], ["hpo/adapters/swing.py"]), f"calls {calls}; --open-holdout in {texts}", "only backtest.run opens it", "high")


# tests/hpo/test_boundary.py and doc/hpo/adr/0007: hpo/core/ imports only the standard library, numpy, pandas and optuna (and hpo.core itself).
@case("S1-HPO-012", area="hpo", angle="architect", title="the HPO core imports no repository code",
      expected="every module in hpo/core imports only the standard library, numpy, pandas, optuna and hpo.core")
def hpo_core_imports(ctx: Context) -> None:
    allowed = set(sys.stdlib_module_names) | {"numpy", "pandas", "optuna", "hpo", "__future__"}
    bad = {f.name: sorted(_imports(f) - allowed) for f in (REPO / "hpo" / "core").glob("*.py") if _imports(f) - allowed}
    deeper = [f.name for f in (REPO / "hpo" / "core").glob("*.py") if re.search(r"^\s*(from|import) hpo\.(?!core)", f.read_text(encoding="utf-8"), re.M)]
    check(not bad and not deeper, f"{bad} {deeper}")


# hpo/hand_run_designs.json and hpo/adapters/swing.py:515-533: every design is a stack of overlays that exist; seed-ledger copies the tries of the
# names in carriedOver, which must be in the ledger.
@case("S1-HPO-013", area="hpo", angle="data", title="the hand-run designs name overlays that exist and names the ledger holds",
      expected="every overlay path in hand_run_designs.json is a file in the repository and every carriedOver name has keys in hpo/tries.json")
def hpo_designs(ctx: Context) -> None:
    doc = json.loads((REPO / "hpo" / "hand_run_designs.json").read_text(encoding="utf-8"))
    missing = sorted({o for d in doc["designs"] for o in d if not (REPO / o).is_file()})
    keys = _keys(LEDGER)
    empty = sorted(o for olds in doc.get("carriedOver", {}).values() for o in olds if not keys.get(o))
    check(not missing and not empty, f"missing overlays {missing}; carried names without keys {empty}")


# CLAUDE.md (HPO: writes go only to hpo/data/ (git-ignored) and hpo/tries.json, which is committed) and .gitignore (hpo/data/, hpo/tries.json.*).
@case("S1-HPO-014", area="hpo", angle="security", title="hpo/data and the ledger's lock are git-ignored, the ledger is tracked",
      expected="git tracks hpo/tries.json and nothing under hpo/data; git ignores hpo/data/x and hpo/tries.json.lock")
def hpo_git(ctx: Context) -> None:
    try:
        tracked = subprocess.run(["git", "ls-files", "hpo"], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
        ignored = subprocess.run(["git", "check-ignore", "hpo/data/x", "hpo/tries.json.lock"], cwd=REPO, capture_output=True, text=True,
                                 check=False).stdout.split()
    except (OSError, subprocess.CalledProcessError) as e:
        raise Skip(f"git is not usable here ({e})") from None
    under_data = [t for t in tracked if t.startswith("hpo/data/")]
    check("hpo/tries.json" in tracked and not under_data and sorted(ignored) == ["hpo/data/x", "hpo/tries.json.lock"],
          f"tracked tries.json: {'hpo/tries.json' in tracked}; tracked under hpo/data: {under_data[:5]}; ignored: {ignored}")


# hpo/run.py:101-103, 360-362 and doc/hpo/adr/0019 (a refusal is one line on stderr, no traceback): an unknown study exits 1 naming its path.
@case("S1-HPO-015", area="hpo", angle="support", severity="low", title="--check of a study that does not exist is one line naming its file",
      expected="`hpo.run --check campaign_no_such_study` exits 1 with one 'error:' line naming hpo/studies/campaign_no_such_study.json, no traceback")
def hpo_check_unknown(ctx: Context) -> None:
    r = ctx.run("hpo.run", "--check", "campaign_no_such_study")
    lines = [line for line in r.err.splitlines() if line.strip()]
    check(r.code == 1 and len(lines) == 1 and lines[0].startswith("error:") and "campaign_no_such_study.json" in lines[0] and "Traceback" not in r.err,
          f"exit {r.code}: {r.err[:400]!r}")


# hpo/core/store.py:1-4, 404-418 and doc/hpo/adr/0016: a study's store is trials.jsonl (one JSON event a line; only a torn last line may be cut),
# returns/<n>.parquet for each finished try, and conditions.json once it holds a try.
@case("S1-HPO-016", area="hpo", angle="data", title="every study store in hpo/data reads",
      expected="for each hpo/data/<study>/trials.jsonl: every line but a torn last one is JSON, each finished try has its asked line and a returns file, "
               "and conditions.json is there")
def hpo_stores(ctx: Context) -> None:
    stores = [p.parent for p in (REPO / "hpo" / "data").rglob("trials.jsonl")]
    if not stores:
        raise Skip("no study store in hpo/data yet")
    bad = []
    for folder in stores:
        try:
            trials = _trials(folder)
        except Defect as d:
            bad.append(d.seen)
            continue
        orphans = [n for n, t in trials.items() if t["finished"] and not t["asked"]]
        no_returns = [n for n, t in trials.items() if t["status"] in ("ok", "infeasible") and not (folder / "returns" / f"{n}.parquet").is_file()]
        if orphans or no_returns or not (folder / "conditions.json").is_file():
            bad.append(f"{folder.relative_to(REPO).as_posix()}: finished without asked {orphans[:5]}, no returns {no_returns[:5]}, "
                       f"conditions {(folder / 'conditions.json').is_file()}")
    check(not bad, "; ".join(bad))


# ==========================================================================================================================
# HPO studies on a scratch copy of the repository, the synthetic engine registered there (writes)
# ==========================================================================================================================
def _run_fake(ctx: Context, copy: Path, folder: str, *more: str, study: str = "campaign_tiny", command: str = "run", ledger: str | None = "side",
              **env: str | None) -> tuple[Result, Path]:
    """One HPO command on the copy; ledger 'side' is a ledger file in the scratch folder, None the copy's lifetime ledger."""
    args = [command, study, "--data-dir", str(ctx.scratch / folder), *more]
    if ledger is not None:
        args += ["--ledger", str(ctx.scratch / f"{folder}_ledger.json" if ledger == "side" else ledger)]
    return _hpo(ctx, copy, *args, **env), ctx.scratch / folder / study


# doc/hpo/architecture.md section 8 (Determinism: "a study gives the same tries on a rerun with the same worker count") and hpo/core/sampler.py:
# 329-332 (each batch's sampler seeded from the study's seed and the batch number, re-told the store's history).
@case("S1-HPO-030", area="hpo", angle="economist", writes=True, severity="high", title="the same study and seed give the same tries",
      expected="two runs of one study (seed 7, 6 tries, 1 worker) in two data folders record the same settings, statuses and values for every "
               "search try, and the same exit code and verdict")
def hpo_determinism(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        (a, fa), (b, fb) = _run_fake(ctx, copy, "d1"), _run_fake(ctx, copy, "d2")
        sa, sb = _search(_trials(fa)), _search(_trials(fb))
        check(a.code in (0, 3) and a.code == b.code and sa == sb and len(sa) == 6 and _report(fa)["summary"]["verdict"] == _report(fb)["summary"]["verdict"],
              f"exits {a.code}/{b.code}; first run {sa}; second {sb}; {_lines(a)[:200]}")


# hpo/core/sampler.py:329-332: the seed decides the asked settings, so another seed asks others (the control that shows the comparison above can fail).
@case("S1-HPO-031", area="hpo", angle="economist", writes=True, severity="low", title="another seed asks other settings",
      expected="the same study with seed 8 instead of 7 asks a different sequence of settings in its 6 search tries")
def hpo_other_seed(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy, seed=7)
        _run_fake(ctx, copy, "d1")
        _fake_study(copy, seed=8)
        _run_fake(ctx, copy, "d2")
        a = [p for _, p, _, _ in _search(_trials(ctx.scratch / "d1" / "campaign_tiny"))]
        b = [p for _, p, _, _ in _search(_trials(ctx.scratch / "d2" / "campaign_tiny"))]
        check(a and b and a != b, f"seed 7 {a}; seed 8 {b}")


# hpo/core/runner.py:10-12, 87-121 (workers > 1: a spawn pool, results recorded by the main process alone) and doc/hpo/architecture.md section 8.
@case("S1-HPO-032", area="hpo", angle="performance", writes=True, severity="high", title="a study with a spawn pool of two workers is repeatable",
      expected="two runs with workers 2 (Windows spawn processes) both finish with the same exit code and identical search tries, each try finished once")
def hpo_spawn_pool(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy, workers=2)
        (a, fa), (b, fb) = _run_fake(ctx, copy, "d1"), _run_fake(ctx, copy, "d2")
        ta, tb = _trials(fa), _trials(fb)
        once = all(t["finished"] == 1 and t["asked"] == 1 for t in (*ta.values(), *tb.values()))
        check(a.code in (0, 3) and a.code == b.code and _search(ta) == _search(tb) and once, f"exits {a.code}/{b.code}: {_lines(a)[:300]}; "
              f"{_search(ta)} vs {_search(tb)}")


# hpo/core/study.py:19-21, 80-84, 163-165 and doc/hpo/adr/0006: at most 8 settings and 200 tries (and 32 workers); load_study refuses more.
@case("S1-HPO-033", area="hpo", angle="economist", writes=True, severity="high", title="the hard caps: 8 settings, 200 tries, 32 workers",
      expected="--check exits 1 naming the field for tries 201, 9 settings or workers 33, and exits 0 for tries 200, 8 settings and workers 32")
def hpo_hard_caps(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        nine = {f"x{i}": {} for i in range(9)}
        eight = {f"x{i}": {} for i in range(8)}
        cases = {"tries 201": ({"tries": 201}, 1, "tries"), "9 settings": ({"params": nine}, 1, "params"), "workers 33": ({"workers": 33}, 1, "workers"),
                 "tries 200, 8 settings, 32 workers": ({"tries": 200, "params": eight, "workers": 32}, 0, "check ok")}
        bad = []
        for label, (over, code, word) in cases.items():
            _fake_study(copy, **over)
            r = _hpo(ctx, copy, "--check", "campaign_tiny", "--data-dir", str(ctx.scratch / "d"))
            if r.code != code or word not in r.out + r.err:
                bad.append(f"{label}: exit {r.code} {_lines(r)[:150]}")
        check(not bad, "; ".join(bad))


# hpo/core/study.py:109-130 and doc/hpo/adr/0015: a study may tighten the default stuck-in-cash caps, never loosen them.
@case("S1-HPO-034", area="hpo", angle="economist", writes=True, severity="high", title="a study that loosens a stuck-in-cash cap is refused",
      expected="caps {exposure.longestCashSessions: {max: 400}} or {exposure.investedShare: {min: 0.1}} exits 1 saying it loosens the default; "
               "{exposure.investedShare: {min: 0.3}} is accepted")
def hpo_loosen_caps(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        bad = []
        for caps, code in (({"exposure.longestCashSessions": {"max": 400}}, 1), ({"exposure.investedShare": {"min": 0.1}}, 1),
                           ({"exposure.investedShare": {"min": 0.3}}, 0)):
            _fake_study(copy, caps=caps)
            r = _hpo(ctx, copy, "--check", "campaign_tiny", "--data-dir", str(ctx.scratch / "d"))
            if r.code != code or (code == 1 and "loosens the default" not in r.err):
                bad.append(f"{caps}: exit {r.code} {_lines(r)[:150]}")
        check(not bad, "; ".join(bad), "loosening is a change to DEFAULT_CAPS in review, never a study file")


# doc/hpo/guide.md section 7 ("raise tries in the study file (at most 200) and resume") and hpo/core/study.py:163.
@case("S1-HPO-035", area="hpo", angle="economist", writes=True, title="a study can be extended by resume, never past 200 tries",
      expected="after a run of 6 tries, resume with tries 8 runs 2 more search tries (8 in all); resume with tries 201 exits 1 naming tries")
def hpo_extend(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        _run_fake(ctx, copy, "d")
        _fake_study(copy, tries=8)
        r8, folder = _run_fake(ctx, copy, "d", command="resume")
        searched = len(_search(_trials(folder)))
        _fake_study(copy, tries=201)
        r201, _ = _run_fake(ctx, copy, "d", command="resume")
        check(r8.code in (0, 3) and searched == 8 and r201.code == 1 and "tries" in r201.err, f"resume to 8: exit {r8.code}, {searched} search tries; "
              f"resume to 201: exit {r201.code} {_lines(r201)[:150]}")


# hpo/core/tries.py:1-5, 33-45 and doc/hpo/adr/0013, 0017: the ledger only grows; a finished try (search or plateau, failed ones aside) adds its key
# under the study's strategy; nothing else changes.
@case("S1-HPO-036", area="hpo", angle="economist", writes=True, severity="high", title="a study only adds its own tries' keys to the lifetime ledger",
      expected="after a study on the copy's hpo/tries.json, every key the ledger held before is still there, the other strategies are unchanged, and "
               "the study's strategy holds exactly the keys of its finished tries; the real hpo/tries.json is untouched")
def hpo_ledger_grows(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        before = _keys(copy / "hpo" / "tries.json")
        r, folder = _run_fake(ctx, copy, "d", ledger=None)
        after = _keys(copy / "hpo" / "tries.json")
        lost = {k: len(v - after.get(k, set())) for k, v in before.items() if v - after.get(k, set())}
        others = [k for k in before if k != "campaign_probe" and after.get(k) != before[k]]
        made = {t["tryKey"] for t in _trials(folder).values() if t["status"] in ("ok", "infeasible")}
        check(r.code in (0, 3) and not lost and not others and after.get("campaign_probe") == made and made,
              f"exit {r.code}; lost {lost}; other strategies changed {others}; campaign keys {len(after.get('campaign_probe', set()))} vs tries {len(made)}")


# doc/hpo/adr/0017 ("Two studies that try the same settings must count once") and doc/hpo/adr/0020 (the ledger counts per strategy name).
@case("S1-HPO-037", area="hpo", angle="economist", writes=True, title="the same settings tried by a second study count once",
      expected="a second study (another name, same strategy, space and seed) adds no key to the ledger and reports the same lifetime count")
def hpo_shared_count(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        _run_fake(ctx, copy, "d", ledger=str(ctx.scratch / "ledger.json"))
        first = _keys(ctx.scratch / "ledger.json").get("campaign_probe", set())
        _fake_study(copy, name="campaign_again")
        r, folder = _run_fake(ctx, copy, "d", study="campaign_again", ledger=str(ctx.scratch / "ledger.json"))
        second = _keys(ctx.scratch / "ledger.json").get("campaign_probe", set())
        check(first and second == first and _report(folder)["summary"]["lifetimeTries"] == len(first),
              f"first {len(first)} keys, after the second study {len(second)}; report says {_report(folder)['summary'].get('lifetimeTries')}")


# doc/hpo/adr/0013 ("It only grows: each add re-reads the file under its lock, refuses to go on if a key ... is gone"), doc/hpo/guide.md section 11
# ("It only grows") and section 17 ("tries ledger shrank: Someone removed keys from hpo/tries.json. Restore it from git.").
@case("S1-HPO-038", area="hpo", angle="economist", writes=True, severity="medium", title="keys removed from the ledger between two commands are noticed",
      expected="after a study, one of its keys is removed from the ledger by hand; `gate` refuses (exit 1, 'tries ledger shrank') instead of judging the "
               "deflated Sharpe against the smaller count")
def hpo_ledger_shrink(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        ledger = ctx.scratch / "ledger.json"
        _run_fake(ctx, copy, "d", ledger=str(ledger))
        doc = json.loads(ledger.read_text(encoding="utf-8"))
        doc["strategies"]["campaign_probe"] = doc["strategies"]["campaign_probe"][1:]
        ledger.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="ascii")
        r, _ = _run_fake(ctx, copy, "d", command="gate", ledger=str(ledger))
        check(r.code == 1 and "shrank" in r.err, f"gate exit {r.code}: {_lines(r)[:300]}", "check the study's own finished keys are all in the ledger "
              "before the gate (a smaller N makes the deflated Sharpe check easier)")


def _wait_finished(folder: Path, n: int, proc: subprocess.Popen, seconds: float = 180) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if sum(t["finished"] for t in _trials(folder).values()) >= n:
            return
        if proc.poll() is not None:
            raise Defect(f"the study ended (exit {proc.returncode}) before {n} tries finished: {proc.stderr.read()[-300:] if proc.stderr else ''}")
        time.sleep(0.1)
    proc.kill()
    raise Defect(f"fewer than {n} tries finished in {seconds:.0f} s")


# doc/hpo/adr/0011 (a study survives a crash with no finished try lost and none run twice; resume asks what a straight run would), doc/hpo/guide.md
# section 16 (a lock left by a crash is taken over, with a warning naming the old process id) and hpo/core/store.py:104-126.
@case("S1-HPO-039", area="hpo", angle="chaos", writes=True, severity="high", title="a study killed mid-run resumes with nothing lost or run twice",
      expected="a run killed (process ended) after 2 finished tries leaves its lock; resume takes it over with a warning, finishes every try exactly "
               "once and gives the same search tries as a straight run of the same seed")
def hpo_kill_resume(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        folder = ctx.scratch / "d" / "campaign_tiny"
        proc = _popen(ctx, copy, "run", "campaign_tiny", "--data-dir", str(ctx.scratch / "d"), "--ledger", str(ctx.scratch / "l.json"),
                      CAMPAIGN_FAKE_PAUSE="1.0")
        try:
            _wait_finished(folder, 2, proc)
        finally:
            proc.kill()
            proc.communicate(timeout=60)
        held = (folder / ".lock").is_file()
        r, _ = _run_fake(ctx, copy, "d", command="resume", ledger=str(ctx.scratch / "l.json"))
        trials = _trials(folder)
        twice = [n for n, t in trials.items() if t["finished"] != 1]
        straight, sfolder = _run_fake(ctx, copy, "s")
        check(r.code in (0, 3) and not twice and "took over stale lock" in r.err and _search(trials) == _search(_trials(sfolder)),
              f"lock left: {held}; resume exit {r.code} {_lines(r)[:250]}; not finished once: {twice}; same as straight run: "
              f"{_search(trials) == _search(_trials(sfolder))}")


# hpo/core/store.py:1-4, 382-402 and doc/hpo/architecture.md section 8: a torn last line of trials.jsonl (a crash mid-append) is mended before
# the next append.
@case("S1-HPO-040", area="hpo", angle="chaos", writes=True, title="a torn last line in the store is mended on resume",
      expected="with half a JSON line (no newline) appended to trials.jsonl, resume to 8 tries exits 0 or 3 and every line of the file is JSON")
def hpo_torn_line(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        _, folder = _run_fake(ctx, copy, "d")
        with (folder / "trials.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write('{"event":"finished","number":99,"status":"ok","val')
        _fake_study(copy, tries=8)
        r, _ = _run_fake(ctx, copy, "d", command="resume")
        lines = [line for line in (folder / "trials.jsonl").read_text(encoding="utf-8").split("\n") if line.strip()]
        broken = []
        for i, line in enumerate(lines):
            try:
                json.loads(line)
            except ValueError:
                broken.append(i + 1)
        check(r.code in (0, 3) and not broken and 99 not in _trials(folder), f"exit {r.code} {_lines(r)[:200]}; lines not JSON: {broken}")


# hpo/core/store.py:404-418 and doc/hpo/adr/0019 (a refusal is one line on stderr, no traceback): a corrupt line inside the store is refused by line.
@case("S1-HPO-041", area="hpo", angle="chaos", writes=True, title="a corrupt line inside the store is refused in one line",
      expected="with 'garbage' written as line 2 of trials.jsonl, resume exits 1 with one 'error:' line naming line 2, and no traceback")
def hpo_corrupt_line(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        _, folder = _run_fake(ctx, copy, "d")
        path = folder / "trials.jsonl"
        lines = path.read_text(encoding="utf-8").split("\n")
        path.write_text("\n".join([lines[0], "garbage", *lines[1:]]), encoding="utf-8")
        r, _ = _run_fake(ctx, copy, "d", command="resume")
        check(r.code == 1 and "line 2" in r.err and "Traceback" not in r.err, f"exit {r.code}: {_lines(r)}")


# doc/hpo/adr/0019 (the study lock is taken before anything about the store is judged; a second run exits 2 with one line and writes nothing) and
# doc/hpo/guide.md section 17.
@case("S1-HPO-042", area="hpo", angle="chaos", writes=True, severity="high", title="a second run of a busy study is told it is busy",
      expected="while a run holds the study, `resume` exits 2 with 'busy: another run holds .../.lock' and prints no report; the first run then "
               "finishes with every try finished once")
def hpo_busy(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        folder = ctx.scratch / "d" / "campaign_tiny"
        proc = _popen(ctx, copy, "run", "campaign_tiny", "--data-dir", str(ctx.scratch / "d"), "--ledger", str(ctx.scratch / "l.json"),
                      CAMPAIGN_FAKE_PAUSE="1.5")
        try:
            _wait_finished(folder, 1, proc)
            r, _ = _run_fake(ctx, copy, "d", command="resume", ledger=str(ctx.scratch / "l.json"))
            out, err = proc.communicate(timeout=300)
        finally:
            if proc.poll() is None:
                proc.kill()
        once = all(t["finished"] == 1 for t in _trials(folder).values())
        check(r.code == 2 and "busy: another run holds" in r.err and "report:" not in r.out and proc.returncode in (0, 3) and once,
              f"second: exit {r.code} {_lines(r)[:200]}; first: exit {proc.returncode} {err[-200:]}; every try once: {once}")


# hpo/core/tries.py:47-53 (the ledger's lock waits up to 10 s), doc/hpo/adr/0019 (exit 2 busy: the study's lock or the ledger's) and
# doc/hpo/guide.md section 17 ("busy: the tries ledger ... could not be locked").
@case("S1-HPO-043", area="hpo", angle="chaos", writes=True, title="a ledger held by another process makes the study busy, and resume finishes it",
      expected="with the ledger's lock held by a live process, run exits 2 naming the tries ledger; once the lock is gone, resume exits 0 or 3 with "
               "every try finished once")
def hpo_ledger_busy(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        ledger = ctx.scratch / "l.json"
        lock = ledger.with_name(ledger.name + ".lock")
        lock.write_text(str(os.getpid()), encoding="utf-8")  # this runner: alive, and started before the lock was written
        r, folder = _run_fake(ctx, copy, "d", ledger=str(ledger))
        lock.unlink()
        again, _ = _run_fake(ctx, copy, "d", command="resume", ledger=str(ledger))
        once = all(t["finished"] == 1 for t in _trials(folder).values())
        check(r.code == 2 and "tries ledger" in r.err and again.code in (0, 3) and once,
              f"held: exit {r.code} {_lines(r)[:200]}; after: exit {again.code} {_lines(again)[:150]}; every try once: {once}")


# hpo/core/store.py:96-97 ("busy: <lock> holds no process id; remove it if no run is going") and doc/hpo/guide.md sections 16-17 (a lock or guard
# that holds no process id gives exit 2 with a message naming the file to delete when no run is going).
@case("S1-HPO-044", area="hpo", angle="support", writes=True, severity="medium", title="a lock holding no process id says to delete it",
      expected="with the study's .lock holding 'abc' and no run going, run exits 2 and the message names .lock and says to remove it if no run is "
               "going (not that another run holds it)")
def hpo_lock_no_pid(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        folder = ctx.scratch / "d" / "campaign_tiny"
        folder.mkdir(parents=True)
        (folder / ".lock").write_text("abc", encoding="utf-8")
        r, _ = _run_fake(ctx, copy, "d")
        check(r.code == 2 and ".lock" in r.err and "remove it if no run is going" in r.err, f"exit {r.code}: {_lines(r)}",
              "hpo/run.py's _study_lock turns every Busy naming the lock into 'another run holds': keep the core's message for a lock with no id")


# hpo/core/runner.py:200-233 and doc/hpo/guide.md section 7: a store scored under other conditions is refused, naming what changed.
@case("S1-HPO-045", area="hpo", angle="support", writes=True, severity="high", title="a changed study is refused by resume, gate and report, naming the change",
      expected="after a run, editing the goal to postTax.sharpe makes resume, gate and report exit 1 with \"the study's goal changed from postTax.cagr "
               "to postTax.sharpe\" and 'start a new study'")
def hpo_conditions(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        _run_fake(ctx, copy, "d")
        _fake_study(copy, goal="postTax.sharpe")
        bad = []
        for command in ("resume", "gate", "report"):
            r, _ = _run_fake(ctx, copy, "d", command=command)
            if r.code != 1 or "goal changed from postTax.cagr to postTax.sharpe" not in r.err or "start a new study" not in r.err:
                bad.append(f"{command}: exit {r.code} {_lines(r)[:200]}")
        check(not bad, "; ".join(bad), "mixing scores from two set-ups would judge a best try that never existed")


# hpo/run.py:178-186 and hpo/core/runner.py:236-244, 439-440: run refuses a started store (with the resume command); resume refuses an empty one (with
# the run command) and writes nothing.
@case("S1-HPO-046", area="hpo", angle="support", writes=True, title="run and resume refuse the wrong store and say what to type",
      expected="a second `run` exits 1 with 'already holds' and 'resume with:'; `resume` of a study with no store exits 1 with 'holds no tries' and "
               "'start it with:', creating no folder")
def hpo_wrong_store(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        _run_fake(ctx, copy, "d")
        again, _ = _run_fake(ctx, copy, "d")
        empty, folder = _run_fake(ctx, copy, "e", command="resume")
        check(again.code == 1 and "already holds" in again.err and "resume with:" in again.err and empty.code == 1 and "holds no tries" in empty.err
              and "start it with:" in empty.err and not folder.exists(), f"run again: {again.code} {_lines(again)[:200]}; resume empty: {empty.code} "
              f"{_lines(empty)[:200]}; folder made: {folder.exists()}")


def _limits(copy: Path) -> dict:
    return json.loads((copy / "evaluator" / "config.json").read_text(encoding="utf-8"))["overfitting"]


# hpo/adapters/evaluator.py and CLAUDE.md (Evaluator: "HPO's four overfitting checks"; their limits in evaluator/config.json overfitting):
# the gate's four checks are PBO, deflated Sharpe, retention and plateau share, with the Evaluator's limits; N is the lifetime count.
@case("S1-HPO-047", area="hpo", angle="architect", writes=True, severity="high", title="the gate's four checks are the Evaluator's, with its limits",
      expected="report.json's gate holds exactly pbo, deflatedSharpe, retention and plateau, their limits equal evaluator/config.json's overfitting "
               "(pboMax, deflatedSharpeMin, retentionMin, plateauMin), and the summary's lifetime tries equal the ledger's count")
def hpo_gate_checks(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        r, folder = _run_fake(ctx, copy, "d")
        rep, lim = _report(folder), _limits(copy)
        gate = (rep.get("gate") or {}).get("checks", {})
        want = {"pbo": lim["pboMax"], "deflatedSharpe": lim["deflatedSharpeMin"], "retention": lim["retentionMin"], "plateau": lim["plateauMin"]}
        got = {k: v["limit"] for k, v in gate.items()}
        count = len(_keys(ctx.scratch / "d_ledger.json").get("campaign_probe", set()))
        check(got == want and rep["summary"]["lifetimeTries"] == count,
              f"exit {r.code}; limits {got} vs {want}; lifetime {rep['summary']['lifetimeTries']} vs {count}")


# evaluator/config.py:1-2, 91-100 (EVALUATOR_CONFIG's blocks replace the packaged ones) and hpo/adapters/evaluator.py: HPO asks the Evaluator for the
# gate, keeping no limit of its own.
@case("S1-HPO-048", area="hpo", angle="architect", writes=True, title="the gate follows the Evaluator's settings (HPO keeps no copy of the limits)",
      expected="with EVALUATOR_CONFIG naming an overlay whose overfitting block is 0.15, 0.9, 0.5 and 0.7, report.json's four limits are those")
def hpo_gate_overlay(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        overlay = ctx.scratch / "evaluator_overlay.json"
        overlay.write_text(json.dumps({"overfitting": {"pboMax": 0.15, "deflatedSharpeMin": 0.9, "retentionMin": 0.5, "plateauMin": 0.7}}), encoding="utf-8")
        r, folder = _run_fake(ctx, copy, "d", EVALUATOR_CONFIG=str(overlay))
        got = {k: v["limit"] for k, v in ((_report(folder).get("gate") or {}).get("checks", {})).items()}
        check(got == {"pbo": 0.15, "deflatedSharpe": 0.9, "retention": 0.5, "plateau": 0.7}, f"exit {r.code}: {got}")


# hpo/run.py:247-264, 267-278 and doc/hpo/adr/0013: a pass under the lifetime ledger writes candidate.json with every tuned setting; under any
# other ledger the study yields no candidate and warns.
@case("S1-HPO-049", area="hpo", angle="support", writes=True, severity="high", title="a candidate only under the lifetime ledger, and a warning otherwise",
      expected="a passing study on the copy's hpo/tries.json exits 0, prints 'candidate:' and writes candidate.json with strategy.params.x; the same "
               "study on a side ledger exits 0, writes no candidate.json and warns that its tries aren't the lifetime count")
def hpo_candidate(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        life, lf = _run_fake(ctx, copy, "d1", ledger=None)
        side, sf = _run_fake(ctx, copy, "d2")
        cand = json.loads((lf / "candidate.json").read_text(encoding="utf-8")) if (lf / "candidate.json").is_file() else {}
        check(life.code == 0 and "candidate:" in life.out and "x" in cand.get("strategy", {}).get("params", {}) and side.code == 0
              and not (sf / "candidate.json").exists() and "is not the lifetime ledger" in side.err,
              f"lifetime: exit {life.code} {_lines(life)[:200]} candidate {cand}; side: exit {side.code} {_lines(side)[:200]}")


# hpo/core/runner.py:408-413, hpo/run.py:208-217, 251-264 and doc/hpo/guide.md section 8: a gate not met exits 3 naming the failing checks, removes
# candidate.json, and report afterwards exits 0 keeping none.
@case("S1-HPO-050", area="hpo", angle="economist", writes=True, severity="high", title="a spiky best try fails the gate, and no candidate survives",
      expected="with tries whose scores are mostly noise, run exits 3 with 'failed the gate on' naming checks and leaves no candidate.json; report "
               "exits 0 and still leaves none")
def hpo_gate_not_met(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        r, folder = _run_fake(ctx, copy, "d", ledger=None, CAMPAIGN_FAKE_SPIKE="0.02")
        rep, _ = _run_fake(ctx, copy, "d", command="report", ledger=None, CAMPAIGN_FAKE_SPIKE="0.02")
        check(r.code == 3 and "failed the gate on" in r.out and not (folder / "candidate.json").exists() and rep.code == 0
              and not (folder / "candidate.json").exists(), f"run exit {r.code} {_lines(r)[:250]}; report exit {rep.code}")


# hpo/core/runner.py:386-391 and doc/hpo/adr/0005: fewer than two feasible tries gives "no setting qualified" with the counts, exit 3, no candidate.
@case("S1-HPO-051", area="hpo", angle="economist", writes=True, title="when every try breaks a cap no setting qualifies",
      expected="with caps {postTax.cagr: {min: 0.9}}, run exits 3 with 'no setting qualified' and '6 broke a cap', and writes no candidate.json")
def hpo_no_qualifier(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy, caps={"postTax.cagr": {"min": 0.9}})
        r, folder = _run_fake(ctx, copy, "d", ledger=None)
        check(r.code == 3 and "no setting qualified" in r.out and "6 broke a cap" in r.out and not (folder / "candidate.json").exists(),
              f"exit {r.code}: {_lines(r)[:300]}")


# hpo/core/runner.py:286-296, doc/hpo/adr/0018 (a try whose returns reach the holdout is logged as failed) and doc/hpo/adr/0017 (a failed try adds no
# key): no try may score on a holdout day.
@case("S1-HPO-052", area="hpo", angle="security", writes=True, severity="high", title="a try whose returns reach the holdout is failed, never scored",
      expected="with an engine that returns rows past the holdout start, every try is failed with 'HoldoutError', the study exits 3 (no setting "
               "qualified) and no key enters the ledger")
def hpo_holdout_leak(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        r, folder = _run_fake(ctx, copy, "d", CAMPAIGN_FAKE_LEAK="1")
        trials = _trials(folder)
        scored = [n for n, t in trials.items() if t["status"] != "failed"]
        keys = _keys(ctx.scratch / "d_ledger.json").get("campaign_probe", set())
        errors = {t.get("tryKey") for t in trials.values()}
        logged = (folder / "trials.jsonl").read_text(encoding="utf-8") if (folder / "trials.jsonl").is_file() else ""
        check(r.code == 3 and trials and not scored and not keys and errors == {None} and "HoldoutError" in logged,
              f"exit {r.code}; scored {scored}; ledger keys {len(keys)}: {_lines(r)[:200]}")


# hpo/core/report.py:9-15: one self-contained page, no scripts, no links; every text from a study, setting, error or metric is escaped; JSON with
# sorted keys and no NaN.
@case("S1-HPO-053", area="hpo", angle="security", writes=True, title="the report page has no script or link and escapes a hostile error text",
      expected="with every try failing with the error '<script>alert(1)</script> https://evil.example', report.html holds no '<script' and no "
               "'https://', and report.json holds no NaN")
def hpo_report_safe(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy, tries=2)
        r, folder = _run_fake(ctx, copy, "d", CAMPAIGN_FAKE_RAISE="<script>alert(1)</script> https://evil.example")
        page = (folder / "report.html").read_text(encoding="utf-8") if (folder / "report.html").is_file() else ""
        text = (folder / "report.json").read_text(encoding="utf-8") if (folder / "report.json").is_file() else "NaN"
        check(page and "<script" not in page.lower() and "https://" not in page and "NaN" not in text,
              f"exit {r.code}; page {'missing' if not page else 'has a script or link'}; json NaN: {'NaN' in text}")


# hpo/run.py:94-98, hpo/engines.py:72-75 and doc/hpo/adr/0019: printed commands paste into cmd: a path with a space is quoted.
@case("S1-HPO-054", area="hpo", angle="support", writes=True, title="the printed resume command quotes a data folder with a space",
      expected="with --data-dir '<scratch>/data dir', a second run's refusal prints 'resume with: ... --data-dir \"<scratch>/data dir\"'")
def hpo_quoted(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        _run_fake(ctx, copy, "data dir")
        r, _ = _run_fake(ctx, copy, "data dir")
        check(r.code == 1 and f'--data-dir "{ctx.scratch / "data dir"}"' in r.err, f"exit {r.code}: {_lines(r)}")


# hpo/run.py:110-113 and doc/hpo/adr/0019: a study file, overlay, data folder or ledger path holding " or % is refused before anything is written.
@case("S1-HPO-055", area="hpo", angle="security", writes=True, title="a data folder holding % is refused before anything is written",
      expected="run with --data-dir '<scratch>/50%off' exits 1 naming the data dir and the %, and no such folder is made")
def hpo_percent(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        r, folder = _run_fake(ctx, copy, "50%off", ledger=str(ctx.scratch / "l.json"))
        check(r.code == 1 and "data dir" in r.err and "%" in r.err and not (ctx.scratch / "50%off").exists(), f"exit {r.code}: {_lines(r)}")


# hpo/core/study.py:135-138: a study file must be inside the working directory (the repository root).
@case("S1-HPO-056", area="hpo", angle="support", writes=True, severity="low", title="a study file outside the working folder is refused",
      expected="--check of a study file in the scratch folder (outside the repository) exits 1 with 'must be inside the working directory'")
def hpo_outside_study(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        outside = ctx.scratch / "campaign_out.json"
        shutil.copy2(copy / "hpo" / "studies" / "campaign_tiny.json", outside)
        r = _hpo(ctx, copy, "--check", str(outside))
        check(r.code == 1 and "inside the working directory" in r.err, f"exit {r.code}: {_lines(r)}")


# hpo/engines.py:61-69 and doc/hpo/adr/0020: an unknown engine is refused (exit 1) listing the known ones.
@case("S1-HPO-057", area="hpo", angle="support", writes=True, severity="low", title="an unknown engine is refused listing the known ones",
      expected="--check of a study naming engine 'nope' exits 1 with \"unknown engine 'nope'\" and the known names campaign and swing")
def hpo_unknown_engine(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy, engine="nope")
        r = _hpo(ctx, copy, "--check", "campaign_tiny")
        check(r.code == 1 and "unknown engine 'nope'" in r.err and "campaign, swing" in r.err, f"exit {r.code}: {_lines(r)}")


# doc/hpo/architecture.md section 8 (Performance: "Optuna's asks cost milliseconds against minutes per backtest, so a fresh sampler per batch costs
# nothing that matters").
@case("S1-HPO-058", area="hpo", angle="performance", writes=True, title="HPO's own overhead per try is small",
      expected="a 30-try study on the instant synthetic engine (1 worker), its gate included, finishes in under 90 s (about 3 s of HPO a try at most)")
def hpo_overhead(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy, tries=30, params={"x": {}, "y": {}})
        r, _ = _run_fake(ctx, copy, "d")
        check(r.code in (0, 3) and r.seconds < 90, f"exit {r.code} after {r.seconds} s: {_lines(r)[:200]}")


# hpo/core/sampler.py:5-6, 16-19 and hpo/core/runner.py:255-263, 380-383: a try never repeats a tried point; a space smaller than the tries ends short
# ("the search space ran out").
@case("S1-HPO-059", area="hpo", angle="economist", writes=True, title="no settings are tried twice, and a small space ends short",
      expected="a study of x in 4..6 (3 points) with 6 tries runs 3 distinct search tries and says 'the search space ran out after 3 of 6 tries'")
def hpo_used_up(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy, params={"x": {"low": 4, "high": 6}})
        r, folder = _run_fake(ctx, copy, "d")
        tried = [p for _, p, _, _ in _search(_trials(folder))]
        check(len(tried) == 3 == len(set(tried)) and "the search space ran out after 3 of 6 tries" in r.out.lower(), f"exit {r.code}; tried {tried}; "
              f"{_lines(r)[:200]}")


# hpo/core/tries.py:79-89 and doc/hpo/adr/0019: a ledger that is not JSON is refused naming it, in one line, with no traceback.
@case("S1-HPO-060", area="hpo", angle="chaos", writes=True, title="a broken ledger file is refused in one line",
      expected="with --ledger pointing at a file holding 'not json', run exits 1 with one 'error:' line naming that file, and no traceback")
def hpo_broken_ledger(ctx: Context) -> None:
    with _guarded():
        copy = _fake_repo(ctx)
        _fake_study(copy)
        ledger = ctx.scratch / "broken.json"
        ledger.write_text("not json", encoding="utf-8")
        r, _ = _run_fake(ctx, copy, "d", ledger=str(ledger))
        lines = [line for line in r.err.splitlines() if line.strip() and not line.startswith("warning:")]
        check(r.code == 1 and len(lines) == 1 and "broken.json" in lines[0] and "Traceback" not in r.err, f"exit {r.code}: {r.err[-400:]!r}")


# ==========================================================================================================================
# One tiny study on the real swing engine and the sandbox's market data (shared by the four cases below)
# ==========================================================================================================================
_SWING_STUDY = {"name": "campaign_swing", "strategy": "momentum_rotation", "overlays": ["backtest/config/vol_adjusted_monthly.json"],
                "params": {"keep_rank": {"low": 20, "high": 21}}, "goal": "windows.medianExcess", "tries": 2, "seed": 1, "workers": 2}


def _swing(ctx: Context) -> dict:
    """Run the tiny swing study once per campaign home (a scratch copy of the repository, a side ledger, the sandbox's homes) and keep what the
    cases judge in <home>/hpo_sdk_shared/swing.json."""
    shared = ctx.home / "hpo_sdk_shared"
    done = shared / "swing.json"
    if done.is_file():
        got = json.loads(done.read_text(encoding="utf-8"))
        if got.get("error"):
            raise Defect(f"the shared swing study failed earlier: {got['error']}")
        return got
    _need_hpo_env()
    home = Path(ctx.env()["STRATEGY_HOME"])
    if not (home / "momentum_rotation" / "settings" / "vol_adjusted_monthly.json").is_file():
        raise Skip("the sandbox's STRATEGY_HOME has no momentum_rotation with settings/vol_adjusted_monthly.json")
    shutil.rmtree(shared, ignore_errors=True)
    copy = _repo_copy(shared / "repo")
    (copy / "hpo" / "studies" / "campaign_swing.json").write_text(json.dumps(_SWING_STUDY, indent=1), encoding="utf-8")
    data, ledger, folder = shared / "data", shared / "ledger.json", shared / "data" / "campaign_swing"
    args = ("--data-dir", str(data), "--ledger", str(ledger))
    before, holdout = _repo_state(), _sha(copy / "backtest" / "holdout.json")
    out: dict = {}
    try:
        check_ = _hpo(ctx, copy, "--check", "campaign_swing", *args, timeout=3600)
        run = _hpo(ctx, copy, "run", "campaign_swing", *args, timeout=4 * 3600)
        trials_before, report_before = _sha(folder / "trials.jsonl"), _sha(folder / "report.json")
        rep1 = _hpo(ctx, copy, "report", "campaign_swing", *args, timeout=3600)
        rep2 = _hpo(ctx, copy, "report", "campaign_swing", *args, timeout=3600)
        import pandas as pd

        last_days = {}
        for p in sorted((folder / "returns").glob("*.parquet")):
            idx = pd.read_parquet(p).index
            last_days[p.stem] = str(max(idx))[:10] if len(idx) else None
        conditions = json.loads((folder / "conditions.json").read_text(encoding="utf-8")) if (folder / "conditions.json").is_file() else {}
        pinned = json.loads((copy / "backtest" / "holdout.json").read_text(encoding="utf-8")).get("start")
        after = _repo_state()
        out = {"check": [check_.code, _lines(check_)], "run": [run.code, run.out[-1500:], run.err[-1500:], run.seconds],
               "trials": {str(k): v for k, v in _trials(folder).items()}, "lastDays": last_days, "conditions": conditions, "pinned": pinned,
               "holdoutCopySame": _sha(copy / "backtest" / "holdout.json") == holdout, "realChanged": sorted(k for k in before if before[k] != after[k]),
               "report": [rep1.code, rep2.code, _sha(folder / "report.json") == report_before, _sha(folder / "trials.jsonl") == trials_before,
                          _lines(rep1)[-300:]]}
    except Defect as d:
        out = {"error": d.seen}
    shared.mkdir(parents=True, exist_ok=True)
    done.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    if out.get("error"):
        raise Defect(out["error"])
    return out


# doc/hpo/guide.md sections 4-5 (--check, then run: search, gate, report) and doc/hpo/adr/0018 (the evaluator loads the data once per worker): a tiny
# study on the real engine and data finishes; Beast's timing was 9.5 to 22 minutes a try (guide section 5).
@case("S1-HPO-061", area="hpo", angle="performance", writes=True, severity="high", needs=("MARKETDATA_HOME", "STRATEGY_HOME"),
      title="a tiny study on the real swing engine and data runs to its verdict",
      expected="--check exits 0; run (keep_rank 20..21, 2 tries, 2 workers) exits 0 or 3 with a verdict line, no try failed, and it takes under 2 hours")
def hpo_swing_runs(ctx: Context) -> None:
    got = _swing(ctx)
    code, out, err, seconds = got["run"]
    failed = [n for n, t in got["trials"].items() if t["status"] == "failed"]
    check(got["check"][0] == 0 and code in (0, 3) and "report:" in out and not failed and seconds < 7200,
          f"check {got['check']}; run exit {code} after {seconds} s; failed tries {failed}: {(out + err)[-400:]}")


# doc/hpo/adr/0012 (the HPO engine never opens or pins the holdout; it only prints the command) and doc/hpo/adr/0013 (a side ledger yields no candidate
# and no holdout command); this module's rule: nothing in Deba's working tree changes.
@case("S1-HPO-062", area="hpo", angle="security", writes=True, severity="high", needs=("MARKETDATA_HOME", "STRATEGY_HOME"),
      title="the real study leaves the holdout, the lifetime ledger and hpo/data alone",
      expected="after the tiny swing study, the copy's backtest/holdout.json is byte for byte as before, the real repository's ledger, holdout file, "
               "hpo/data and studies are unchanged, and no --open-holdout command was printed (side ledger)")
def hpo_swing_safe(ctx: Context) -> None:
    got = _swing(ctx)
    check(got["holdoutCopySame"] and not got["realChanged"] and "--open-holdout" not in got["run"][1] + got["run"][2],
          f"holdout copy same: {got['holdoutCopySame']}; real changed: {got['realChanged']}", severity="high")


# hpo/core/runner.py:159-168, 286-296 and hpo/adapters/swing.py:397-401: every try runs from the study's start to the day before the holdout; its
# returns end on or before that day; conditions.json records the span.
@case("S1-HPO-063", area="hpo", angle="economist", writes=True, severity="high", needs=("MARKETDATA_HOME", "STRATEGY_HOME"),
      title="the real tries' returns stop before the holdout",
      expected="conditions.json's inSampleEnd is the day before the holdout start (the pinned one when pinned), and every try's returns end on or "
               "before inSampleEnd")
def hpo_swing_span(ctx: Context) -> None:
    got = _swing(ctx)
    end = got["conditions"].get("inSampleEnd")
    late = {n: d for n, d in got["lastDays"].items() if d is None or end is None or d > end}
    pinned_ok = got["pinned"] is None or (end is not None and date.fromisoformat(end) == date.fromisoformat(got["pinned"]) - timedelta(days=1))
    check(end and got["lastDays"] and not late and pinned_ok, f"inSampleEnd {end}, pinned {got['pinned']}, returns ending after it: {late}")


# doc/hpo/guide.md section 8 ("report rebuilds report.json and report.html from the store and runs nothing") and hpo/core/report.py:15 ("the same inputs
# give the same bytes").
@case("S1-HPO-064", area="hpo", angle="support", writes=True, needs=("MARKETDATA_HOME", "STRATEGY_HOME"),
      title="report rebuilds the real study's report and runs nothing",
      expected="report twice after the run exits 0 both times, leaves trials.jsonl unchanged and gives report.json the same bytes as the run wrote")
def hpo_swing_report(ctx: Context) -> None:
    got = _swing(ctx)
    c1, c2, same_report, same_trials, text = got["report"]
    check(c1 == 0 and c2 == 0 and same_report and same_trials, f"exits {c1}/{c2}; report same {same_report}; trials same {same_trials}: {text}")
