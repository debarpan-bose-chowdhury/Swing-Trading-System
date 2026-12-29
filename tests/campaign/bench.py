"""The campaign's bench: the case catalogue, the real system on the trading PC, a sandbox of copies, the results and the summary.

A case is a function registered with @case. It drives the real commands (each in its layer's own environment, as the scheduled
tasks run them) or a layer's api.py through ctx.api, and raises Defect when it sees something other than what it expects, or Skip
when the PC lacks what it needs. Cases that read use the real homes; every case that writes, breaks or races runs on copies in the
sandbox (Deba's choice, Dec 28). The runner checks the real homes' data files before and after every case: a change is a defect.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
REPO = Path(__file__).resolve().parents[2]
MARKER = ".review-campaign"  # in a campaign home: the runner made it
HOMES = ("MARKETDATA_HOME", "PORTFOLIO_HOME", "RISK_HOME", "ENGINE_HOME", "STRATEGY_HOME")
ANGLES = ("market", "economist", "architect", "support", "security", "chaos", "performance", "data")
SEVERITIES = ("high", "medium", "low")
SECRET_VARS = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_MPIN", "ANGEL_TOTP_SECRET", "ANGEL_PASSWORD", "SMTP_USER", "SMTP_PASSWORD")
DATA_SUFFIXES = (".duckdb", ".sqlite", ".json", ".csv", ".env")
# Commands a read case may run on the real homes: they write no record (logs aside). The first argument must be listed for the
# module (or the module allows "*"), and no argument may be one of NEVER_ON_REAL. Anything else runs in the sandbox (writes=True).
READ_ONLY = {
    "marketdata": {"status", "check", "health", "--help"},
    "portfolio": {"status", "verify", "check", "probe", "health", "--help"},
    "risk": {"status", "verify", "check", "show-limits", "health", "--help"},
    "app": {"status", "check", "health", "schedule", "--help"},  # schedule only with --show: --install and --remove are refused below
    "strategy_sdk": {"list", "check", "fingerprint", "health", "--help"},
    "evaluator": {"check", "health", "--help"},
    "health": {"*"},  # every form except serve reads only (doc/health/guide.md); serve is refused below
    "news": {"check", "verify", "health", "--help"},
    "backtest": {"health", "--help"},
    "backtest.run": {"--check", "--help"},
    "backtest.checks": {"--check", "--help"},
    "backtest.xcheck": {"--start", "--end", "--universe", "--help"},  # prints only and stops at the holdout start
    "hpo": {"health", "--help"},
    "hpo.run": {"--check", "--help"},
}
NEVER_ON_REAL = {"--install", "--remove", "--force", "serve", "--apply", "--confirm", "--open-holdout", "--reopen-holdout", "accept",
                 "update", "backfill", "sync", "run", "resume", "seed-ledger", "import-tri", "add-action", "recheck-actions",
                 "clear-refusal", "new", "export"}
# The homes a module's commands can write: one real home among them is enough to hold the command to the read-only list.
WRITES_TO = {"marketdata": ("MARKETDATA_HOME",), "portfolio": ("PORTFOLIO_HOME",), "risk": ("RISK_HOME",), "strategy_sdk": ("STRATEGY_HOME",),
             "app": ("ENGINE_HOME", "STRATEGY_HOME", "PORTFOLIO_HOME", "RISK_HOME")}


def now_ist() -> datetime:
    return datetime.now(IST)


def default_home() -> Path:
    return Path("C:/ReviewCampaign") if sys.platform == "win32" else Path.home() / ".review-campaign"


# --- the catalogue -----------------------------------------------------------------------------------------------------
class Defect(Exception):  # noqa: N818 - the tester's word
    """What the case saw instead of what it expected."""

    def __init__(self, seen: object, fix: str = "", severity: str | None = None):
        super().__init__(str(seen))
        self.seen, self.fix, self.severity = str(seen), fix, severity


class CaseBug(Exception):  # noqa: N818 - a verdict on the case, not an error of the system
    """The case broke a bench rule (a write command on the real homes): a fault in the case, not in the system."""


class Skip(Exception):  # noqa: N818 - no error: the case can't run here
    """The PC lacks what the case needs (a home, a secret, a trading day): not a pass, not a defect."""


@dataclass(frozen=True)
class Case:
    id: str
    area: str
    angle: str
    title: str
    expected: str
    fn: Callable[[Context], None]
    writes: bool = False
    needs: tuple[str, ...] = ()
    severity: str = "medium"


CASES: dict[str, Case] = {}


def case(id: str, *, area: str, angle: str, title: str, expected: str, writes: bool = False, needs: Iterable[str] = (),
         severity: str = "medium") -> Callable[[Callable], Callable]:
    """Register a case. id: S<suite>-<AREA>-<nnn>; angle: one of ANGLES; writes: True runs it on the sandbox's copies only;
    needs: the homes (MARKETDATA_HOME, ...) or "broker" it cannot run without; severity: high (wrong money, a lost or changed record,
    a secret shown, an order route), medium (wrong exit code, status or file), low (wording, a missing hint)."""
    if angle not in ANGLES or severity not in SEVERITIES or not re.fullmatch(r"S\d+-[A-Z]+-\d{3}", id):
        raise ValueError(f"case {id}: bad id, angle {angle!r} or severity {severity!r}")
    if id in CASES:
        raise ValueError(f"case {id} is registered twice")

    def add(fn: Callable) -> Callable:
        CASES[id] = Case(id, area, angle, title, expected, fn, writes, tuple(needs), severity)
        return fn
    return add


def check(ok: object, seen: object, fix: str = "", severity: str | None = None) -> None:
    """Raise Defect(seen) unless ok."""
    if not ok:
        raise Defect(seen, fix, severity)


# --- the system as the PC has it -----------------------------------------------------------------------------------------
@dataclass
class Result:
    code: int
    out: str
    err: str
    seconds: float

    @property
    def text(self) -> str:
        return self.out + self.err

    def json(self) -> object:
        """stdout as JSON (Defect when it is not)."""
        try:
            return json.loads(self.out)
        except ValueError:
            raise Defect(f"stdout is not JSON: {self.out[:300]!r} (stderr {self.err[:300]!r})") from None


@dataclass
class Context:
    case: Case
    home: Path  # the campaign home
    sandbox: Path  # this suite's copies of the homes
    env_real: dict[str, str]
    scratch: Path = field(init=False)

    def __post_init__(self) -> None:
        self.scratch = self.home / "scratch" / self.case.id
        shutil.rmtree(self.scratch, ignore_errors=True)
        self.scratch.mkdir(parents=True)

    @property
    def repo(self) -> Path:
        return REPO

    def real(self, var: str) -> Path:
        """A real home (Skip when the PC has none)."""
        value = self.env_real.get(var)
        if not value:
            raise Skip(f"{var} is not set on this PC")
        return Path(value)

    def env(self, sandbox: bool | None = None, **extra: str | None) -> dict[str, str]:
        """The environment a command runs with: the real homes for a read case, the sandbox's copies for a case that writes. extra
        sets (or, with None, removes) variables."""
        use_sandbox = self.case.writes if sandbox is None else sandbox
        if self.case.writes and not use_sandbox:
            raise CaseBug(f"{self.case.id} writes: it may not run on the real homes")
        env = dict(self.env_real)
        if use_sandbox:
            for var in HOMES:
                env[var] = str(self.sandbox / var.removesuffix("_HOME").lower())
        for k, v in extra.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        return env

    def python(self, project: str) -> list[str]:
        """The interpreter the scheduled tasks use: the layer's own .venv, else uv's run in that project."""
        exe = REPO / project / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        return [str(exe)] if exe.exists() else ["uv", "run", "--frozen", "--no-sync", "--project", project, "python"]

    def is_real(self, env: Mapping[str, str], var: str) -> bool:
        """Whether env leads to the PC's real home: without MARKETDATA_HOME the store's default folder is read, so that counts too."""
        return env.get(var) == self.env_real.get(var) or (var == "MARKETDATA_HOME" and not env.get(var))

    def run(self, module: str, *args: str, project: str | None = None, env: Mapping[str, str] | None = None,
            timeout: float = 900, cwd: Path | None = None, stdin: str | None = None) -> Result:
        """`python -m module args` in its layer's environment, from the repo folder. On the real homes only READ_ONLY commands run."""
        env = dict(self.env() if env is None else env)
        on_real = all(self.is_real(env, v) for v in HOMES) or any(self.is_real(env, v) for v in WRITES_TO.get(module, ()))
        allowed = READ_ONLY.get(module, set())
        first_ok = "*" in allowed or bool(args and args[0] in allowed)
        if on_real and (not first_ok or set(args) & NEVER_ON_REAL or (module == "app" and args[:1] == ("schedule",) and "--show" not in args)):
            raise CaseBug(f"`{module} {' '.join(args)}` is not on the read-only list; the case must run it in the sandbox (writes=True)")
        cmd = [*self.python(project or module.split(".")[0]), "-m", module, *args]
        start = time.monotonic()
        try:
            p = subprocess.run(cmd, cwd=cwd or REPO, env=env, input=stdin, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, check=False)
        except subprocess.TimeoutExpired as e:
            raise Defect(f"`{module} {' '.join(args)}` still running after {timeout:.0f} s", "it must finish or say what it waits for",
                         "medium") from e
        return Result(p.returncode, p.stdout, p.stderr, round(time.monotonic() - start, 2))

    def api(self, project: str, code: str, *, env: Mapping[str, str] | None = None, timeout: float = 900) -> object:
        """Run code in the layer's environment and return what it prints as JSON (its last line). The code sees REPO on sys.path."""
        prog = f"import sys, json\nsys.path.insert(0, {str(REPO)!r})\n" + code
        env = dict(self.env() if env is None else env)
        try:
            p = subprocess.run([*self.python(project), "-c", prog], cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, check=False)
        except subprocess.TimeoutExpired as e:
            raise Defect(f"the {project} api call still running after {timeout:.0f} s") from e
        if p.returncode != 0:
            raise Defect(f"the {project} api call failed (exit {p.returncode}): {p.stderr[-1500:]}")
        lines = [x for x in p.stdout.splitlines() if x.strip()]
        try:
            return json.loads(lines[-1]) if lines else None
        except ValueError:
            raise Defect(f"the {project} api call printed no JSON: {p.stdout[-500:]!r}") from None


# --- the sandbox ---------------------------------------------------------------------------------------------------------
def make_sandbox(sandbox: Path, env_real: Mapping[str, str], log: Callable[[str], None]) -> None:
    """Copy each real home into the sandbox once per suite, leaving out logs, backups and secret files (credentials.env: a case
    that needs the broker reads the secrets as the runner does). .complete lists the homes copied: a home set on the PC since then
    is copied on the next start, the others are kept."""
    done = sandbox / ".complete"
    try:
        copied = set(json.loads(done.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):  # none yet, cut short, or the first format (a timestamp): a home copied before is not empty
        copied = {v for v in HOMES if (d := sandbox / v.removesuffix("_HOME").lower()).is_dir() and any(d.iterdir())}
    for var in HOMES:
        dest = sandbox / var.removesuffix("_HOME").lower()
        src = env_real.get(var)
        if var in copied or not (src and Path(src).is_dir()):
            dest.mkdir(parents=True, exist_ok=True)
            continue
        log(f"copying {var} into the sandbox")
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("logs", "backup", "*.lock", "*.tmp", "*_before-switch.duckdb", "*.env"))
        copied.add(var)
        tmp = done.with_suffix(".tmp")
        tmp.write_text(json.dumps(sorted(copied)), encoding="utf-8")
        tmp.replace(done)  # whole or not at all, even if the run is stopped here


def fingerprint_homes(env_real: Mapping[str, str]) -> dict[str, str]:
    """Size and modification time of every data file in the real homes (logs and backups left out). A database's write-ahead log
    counts once it holds something: a reader may leave an empty one."""
    out: dict[str, str] = {}
    for var in HOMES:
        root = env_real.get(var)
        if not root or not Path(root).is_dir():
            continue
        for path in Path(root).rglob("*"):
            parts = {p.lower() for p in path.parts}
            log = path.name.lower().endswith(("-wal", ".wal"))
            if (log or path.suffix.lower() in DATA_SUFFIXES) and not parts & {"logs", "backup", "reports"} and path.is_file():
                st = path.stat()
                if log and not st.st_size:
                    continue
                out[str(path)] = f"{st.st_size}:{st.st_mtime_ns}"
    return out


# --- results and summary ---------------------------------------------------------------------------------------------------
# A number a word like cash or bought introduces (cash 9500.25, "qty": 120, bought 1200 RELIANCE), or that shares follows; not a date.
_NUMBER = r"-?\d[\d,]*(?:\.\d+)?(?![\d-])"
_AMOUNT = re.compile(rf"(?i)((?:cash|nav|equity|capital|amount|value|price|cost|charges|p&l|pnl|tax|qty|quantity|quantities|shares|units|bought|sold|buy|sell)"
                     rf"\w*[\"']?\s*(?:[:=]|of|is|was)?\s*){_NUMBER}")
_SHARES = re.compile(rf"(?i)(?<![\w-]){_NUMBER}(?=\s+(?:shares?|units?)\b)")


class Scrubber:
    """Keeps secrets and account figures out of everything the campaign writes: the secret values the PC holds, rupee amounts, numbers
    written with commas, numbers next to a money or quantity word, and long digit runs (order ids, account numbers) become <hidden>."""

    def __init__(self, env: Mapping[str, str]):
        self.secrets = [v for k in SECRET_VARS if len(v := env.get(k, "")) >= 4]

    def __call__(self, text: object) -> str:
        text = str(text)
        for s in self.secrets:
            if len(s) >= 8:
                text = text.replace(s, "<secret>")
            else:  # a short one (the MPIN, the client code) is also a year or a price: hidden only after a label
                text = re.sub(rf"(?i)(mpin|pin|password|totp|client.?code)([^A-Za-z0-9]{{0,4}}){re.escape(s)}(?![A-Za-z0-9])",
                              r"\1\2<secret>", text)
        text = re.sub(r"(?:₹|Rs\.?|INR)\s*-?[\d,]+(?:\.\d+)?", "<hidden>", text)
        text = re.sub(r"(?<![\d,.-])-?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?(?![\d,])", "<hidden>", text)
        text = _SHARES.sub("<hidden>", _AMOUNT.sub(r"\1<hidden>", text))
        return re.sub(r"(?<![\d-])\d{5,}(?:\.\d+)?(?![\d-])", "<hidden>", text)


class Results:
    """One JSON line per finished case in <suite>/results.jsonl: a re-run with --continue skips what is there."""

    def __init__(self, folder: Path):
        self.path = folder / "results.jsonl"
        folder.mkdir(parents=True, exist_ok=True)

    def done(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        out = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:  # a line the PC cut short when it went off
                continue
            out[row["id"]] = row
        return out

    def add(self, row: dict) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
            f.flush()
            os.fsync(f.fileno())


def run_case(c: Case, home: Path, sandbox: Path, env_real: dict[str, str], scrub: Scrubber) -> dict:
    ctx = Context(c, home, sandbox, env_real)
    before = fingerprint_homes(env_real)
    start = time.monotonic()
    row = {"id": c.id, "area": c.area, "angle": c.angle, "title": c.title, "expected": c.expected, "severity": c.severity,
           "writes": c.writes, "at": now_ist().isoformat(timespec="seconds")}
    try:
        missing = [n for n in c.needs if n in HOMES and not env_real.get(n)]
        if "broker" in c.needs and not env_real.get("ANGEL_API_KEY") and not (REPO / "marketdata" / "credentials.env").exists():
            missing.append("the Angel One secrets")
        if missing:
            raise Skip("not set on this PC: " + ", ".join(missing))
        c.fn(ctx)
        row["status"] = "pass"
    except Skip as s:
        row.update(status="skip", seen=scrub(s))
    except CaseBug as b:
        row.update(status="case-error", seen=scrub(b), fix="fix the case (review step)")
    except Defect as d:
        row.update(status="defect", seen=scrub(d.seen)[:1500], fix=scrub(d.fix), severity=d.severity or c.severity)
    except Exception as e:  # the case or the module raised where the tester expected an answer
        row.update(status="defect", seen=scrub("".join(traceback.format_exception(e))[-1500:]),
                   fix="the case raised: a defect in the system, or in the case (review says which)", severity="high")
    after = fingerprint_homes(env_real)
    changed = sorted(set(before.items()) ^ set(after.items()))
    if changed:
        row.update(status="defect", severity="high", fix="no command a read case runs may change a real home's data",
                   seen=scrub(f"real data changed during the case: {sorted({p for p, _ in changed})[:10]}") + " " + row.get("seen", ""))
    row["seconds"] = round(time.monotonic() - start, 2)
    shutil.rmtree(ctx.scratch, ignore_errors=True)
    return row


def summary(suite: int, rows: list[dict], started: str, finished: str, total: int) -> str:
    def by(key: str) -> list[str]:
        return sorted({r[key] for r in rows})

    def count(rs: list[dict], s: str) -> int:
        return sum(1 for r in rs if r["status"] == s)

    defects = sorted((r for r in rows if r["status"] == "defect"), key=lambda r: (SEVERITIES.index(r["severity"]), r["id"]))
    lines = [f"# Review campaign: suite {suite} summary", "",
             f"Run on {os.environ.get('COMPUTERNAME', 'this PC')} from {started} to {finished} IST. {len(rows)} of {total} cases ran: "
             f"{count(rows, 'pass')} passed, {len(defects)} defect(s), {count(rows, 'skip')} skipped, {count(rows, 'case-error')} case error(s).", "",
             "Secrets, amounts and quantities are hidden by pattern: read it once before you share it.", "",
             "## By angle", "", "| Angle | Cases | Passed | Defects | Skipped | Case errors |", "|---|---|---|---|---|---|"]
    for a in by("angle"):
        rs = [r for r in rows if r["angle"] == a]
        lines.append(f"| {a} | {len(rs)} | {count(rs, 'pass')} | {count(rs, 'defect')} | {count(rs, 'skip')} | {count(rs, 'case-error')} |")
    lines += ["", "## By area", "", "| Area | Cases | Passed | Defects | Skipped | Case errors |", "|---|---|---|---|---|---|"]
    for a in by("area"):
        rs = [r for r in rows if r["area"] == a]
        lines.append(f"| {a} | {len(rs)} | {count(rs, 'pass')} | {count(rs, 'defect')} | {count(rs, 'skip')} | {count(rs, 'case-error')} |")
    lines += ["", "## Defects", ""]
    if not defects:
        lines += ["None.", ""]
    for r in defects:
        cell = r["seen"].strip().replace("\n", "\n    ")
        lines += [f"### {r['id']} ({r['severity']}, {r['angle']}): {r['title']}", "", f"- **Expected:** {r['expected']}",
                  f"- **Seen:**\n    {cell}", f"- **Fix needed:** {r.get('fix') or 'make it do what was expected, or say why not'}", ""]
    bugs = [r for r in rows if r["status"] == "case-error"]
    if bugs:
        lines += ["## Case errors (faults in the cases, not the system)", ""] + [f"- {r['id']}: {r['seen']}" for r in bugs] + [""]
    skips = [r for r in rows if r["status"] == "skip"]
    if skips:
        lines += ["## Skipped", ""] + [f"- {r['id']}: {r['seen']}" for r in skips] + [""]
    return "\n".join(lines)
