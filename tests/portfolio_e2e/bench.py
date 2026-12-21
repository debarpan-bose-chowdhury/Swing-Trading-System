"""The test bench a tester drives on the trading PC: the real `python -m portfolio` commands as separate processes, the real Angel
One account (read-only: the client has no order route), the real market data store, and a test record in a folder of its own,
never the live record.

The tester's notebook (Notebook) records each step, what was expected, what was seen and, where they differ, the fix the tester
asks for, and writes the report. Secret values are read only to check that no output or log shows them; they are never printed.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
REPO = Path(__file__).resolve().parents[2]
MARKER = ".portfolio-e2e"  # in a test home: the runner made it, so --fresh may empty it


def default_home() -> Path:
    return Path("C:/PortfolioE2E") if sys.platform == "win32" else Path.home() / ".portfolio-e2e"


# --- the tester's notebook ---------------------------------------------------------------------------------------------
@dataclass
class Check:
    scenario: str
    step: str
    expected: str
    seen: str
    ok: bool
    fix: str = ""
    info: bool = False


@dataclass
class Notebook:
    secrets: tuple[str, ...] = ()
    checks: list[Check] = field(default_factory=list)
    scenario: str = ""
    step_now: str = ""

    def start(self, scenario: str) -> None:
        self.scenario, self.step_now = scenario, ""
        print(f"\n== {scenario}", flush=True)

    def step(self, what: str) -> None:
        self.step_now = what
        print(f"  - {what}", flush=True)

    def _clean(self, text: object) -> str:
        """text with every secret value masked: a report or a console line never shows one, even when the module leaked it."""
        text = str(text)
        for s in self.secrets:
            if s and len(s) >= 4:
                text = text.replace(s, "<secret>")
        return text

    def expect(self, ok: bool, expected: str, seen: object = "", fix: str = "") -> bool:
        seen = self._clean(seen)
        self.checks.append(Check(self.scenario, self.step_now, expected, seen[:800], bool(ok), fix))
        print(f"      {'ok  ' if ok else 'FAIL'} {expected}" + ("" if ok else f"\n           seen: {seen[:400]}"), flush=True)
        return bool(ok)

    def note(self, text: str) -> None:
        """Something the tester saw that is neither a pass nor a fail (a case the account cannot show, a skipped step)."""
        self.checks.append(Check(self.scenario, self.step_now, self._clean(text), "", True, info=True))
        print(f"      note {self._clean(text)}", flush=True)

    def crash(self, error: BaseException) -> None:
        text = self._clean("".join(traceback.format_exception(error))[-2500:])
        self.checks.append(Check(self.scenario, self.step_now, "the scenario runs to its end", text, False,
                                 "the runner or the module raised where the tester expected an answer: see the traceback"))
        print(f"      FAIL the scenario stopped: {self._clean(f'{type(error).__name__}: {error}')}", flush=True)

    def findings(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]

    def report(self, started: datetime) -> str:
        found = self.findings()
        scenarios = list(dict.fromkeys(c.scenario for c in self.checks))
        real = [c for c in self.checks if not c.info]
        lines = ["# Portfolio manager: end-to-end test report", "",
                 f"Run {started.strftime('%Y-%m-%d %H:%M')} IST on {os.environ.get('COMPUTERNAME', 'this PC')}: {len(scenarios)} scenarios, "
                 f"{len(real)} checks, {len(found)} finding(s).", "",
                 "Played as a person would: the real `python -m portfolio` commands, the real Angel One account (read-only), the real "
                 "market data store, and a test record of its own. Cases that need a gap with the broker come from a test seed file "
                 "written slightly off from the account's real holdings.", ""]
        lines += ["## Fixes asked for", ""]
        if found:
            for n, c in enumerate(found, 1):
                lines += [f"{n}. **{c.scenario}: {c.step}**", f"   - Expected: {c.expected}", f"   - Seen: {c.seen.strip() or '(nothing)'}",
                          f"   - Fix asked for: {c.fix or 'make the module do what was expected, or say why it should not'}", ""]
        else:
            lines += ["None: every check passed.", ""]
        notes = [c for c in self.checks if c.info]
        if notes:
            lines += ["## Notes", ""] + [f"- {c.scenario}: {c.expected}" for c in notes] + [""]
        lines += ["## Every check", ""]
        for s in scenarios:
            lines += [f"### {s}", "", "| Step | Expected | Result |", "|---|---|---|"]
            for c in (c for c in self.checks if c.scenario == s and not c.info):
                cell = (lambda t: t.replace("|", "/").replace("\n", " "))
                lines.append(f"| {cell(c.step)} | {cell(c.expected)} | {'pass' if c.ok else 'FAIL'} |")
            lines.append("")
        return "\n".join(lines)


# --- the bench ---------------------------------------------------------------------------------------------------------
class Bench:
    """A test home with its own settings in <home>/e2e-conf: the overlay, the seed, the cash flows and the mail file. Commands
    run as processes with PORTFOLIO_HOME and PORTFOLIO_CONFIG pointing here; the broker secrets and the market data store come
    from this PC's own settings (the environment, marketdata/credentials.env, MARKETDATA_HOME)."""

    def __init__(self, home: Path, notebook: Notebook):
        self.home, self.nb = Path(home), notebook
        self.conf = self.home / "e2e-conf"
        self.conf.mkdir(parents=True, exist_ok=True)
        (self.home / MARKER).write_text("made by python -m tests.portfolio_e2e\n", encoding="utf-8")
        self.settings: dict = {"seedFile": str(self.conf / "seed_positions.csv"), "cashFlowsFile": str(self.conf / "cash_flows.csv"),
                               "mailFile": str(self.conf / "mail.json")}
        (self.conf / "mail.json").write_text(json.dumps({"mail": {"smtpHost": "<set at deployment>", "smtpPort": 587,
                                                                   "sender": "<set at deployment>", "recipients": []}}), encoding="utf-8")
        self.write_settings()

    @property
    def env(self) -> dict[str, str]:
        return {"PORTFOLIO_HOME": str(self.home), "PORTFOLIO_CONFIG": str(self.conf / "portfolio.json")}

    def write_settings(self) -> None:
        (self.conf / "portfolio.json").write_text(json.dumps(self.settings, indent=2), encoding="utf-8")

    def seed(self, rows: list[tuple]) -> None:
        """rows: (ticker, qty, entry_date, entry_price, part)."""
        text = "ticker,qty,entry_date,entry_price,part\n" + "".join(",".join(map(str, r)) + "\n" for r in rows)
        (self.conf / "seed_positions.csv").write_text(text, encoding="utf-8")

    def cash_flows(self, rows: list[tuple]) -> None:
        """rows: (date, type, amount, note)."""
        text = "date,type,amount_inr,note\n" + "".join(",".join(map(str, r)) + "\n" for r in rows)
        (self.conf / "cash_flows.csv").write_text(text, encoding="utf-8")

    def input_file(self, name: str, header: str, rows: list[tuple]) -> None:
        folder = self.home / "inputs"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(header + "\n" + "".join(",".join(map(str, r)) + "\n" for r in rows), encoding="utf-8")

    # --- commands, as processes ---
    def run(self, *argv: str, env: dict[str, str] | None = None, drop: tuple[str, ...] = (), timeout: int = 300) -> tuple[int, str, str]:
        """`python -m portfolio <argv>` from the repository folder with this bench's home (env overrides it; drop removes variables)."""
        full = {k: v for k, v in os.environ.items() if k not in drop}
        full.update(self.env)
        full.update(env or {})
        for k in drop:
            full.pop(k, None)
        r = subprocess.run([sys.executable, "-m", "portfolio", *argv], cwd=REPO, env=full, capture_output=True, text=True, check=False,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode, r.stdout, r.stderr

    def status(self) -> dict:
        code, out, err = self.run("status", "--json")
        try:
            return json.loads(out)
        except ValueError:
            return {"_unreadable": out + err, "_code": code}

    def export(self, name: str) -> list[dict]:
        path = self.home / "exports" / name
        if not path.exists():
            return []
        return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig").to_dict("records")

    def runs(self) -> list[dict]:
        with sqlite3.connect(f"file:{self.home / 'portfolio.sqlite'}?mode=ro", uri=True) as con:
            return [{"command": c, "status": s, "summary": json.loads(j)} for c, s, j in
                    con.execute("SELECT command, status, summary FROM runs ORDER BY started, id")]

    def events(self, kind: str | None = None) -> list[dict]:
        with sqlite3.connect(f"file:{self.home / 'portfolio.sqlite'}?mode=ro", uri=True) as con:
            rows = con.execute("SELECT portfolio, part, day, kind, key, payload, source FROM events ORDER BY seq").fetchall()
        out = [{"portfolio": p, "part": pa, "day": d, "kind": k, "key": key, "payload": json.loads(pl), "source": s}
               for p, pa, d, k, key, pl, s in rows]
        return [e for e in out if kind is None or e["kind"] == kind]

    def log_text(self) -> str:
        return "".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted((self.home / "logs").glob("*.log")))


def now_ist() -> datetime:
    return datetime.now(IST)
