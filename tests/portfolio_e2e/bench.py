"""The test bench a tester drives on the trading PC: the real `python -m portfolio` commands as separate processes, the real Angel
One account (read-only: the client has no order route), the real market data store, and a test record in a folder of its own,
never the live record.

The tester's notebook (Notebook) records each step, what was expected, what was seen and, where they differ, the fix the tester
asks for, and writes the report. Secret values are read only to check that no output or log shows them; they are never printed.
"""

from __future__ import annotations

import json
import os
import re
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
LONG_SECRET = 8  # characters: shorter secret values are looked for only after a label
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
    severity: str = "medium"
    steps: tuple[str, ...] = ()


@dataclass
class Notebook:
    secrets: tuple[str, ...] = ()
    checks: list[Check] = field(default_factory=list)
    scenario: str = ""
    step_now: str = ""
    trail: list[str] = field(default_factory=list)

    def start(self, scenario: str) -> None:
        self.scenario, self.step_now, self.trail = scenario, "", []
        print(f"\n== {scenario}", flush=True)

    def step(self, what: str) -> None:
        self.step_now = what
        self.trail.append(what)
        print(f"  - {what}", flush=True)

    def _patterns(self) -> list[re.Pattern]:
        """A long secret (the API key, the TOTP seed) is looked for anywhere; a short one (the 4-digit MPIN, the client code)
        only after a label, since as a bare string it is also a year, a price or a quantity."""
        out = []
        for s in self.secrets:
            if not s:
                continue
            v = re.escape(s)
            out.append(re.compile(v) if len(s) >= LONG_SECRET else
                       re.compile(rf"(?i)(mpin|pin|password|passwd|totp|client.?code|clientcode)[^A-Za-z0-9]{{0,4}}{v}(?![A-Za-z0-9])"))
        return out

    def leaks(self, text: str) -> int:
        """How many secret values text shows."""
        return sum(1 for p in self._patterns() if p.search(text))

    def _clean(self, text: object) -> str:
        """text with every secret value masked: a report or a console line never shows one, even when the module leaked it."""
        text = str(text)
        for p in self._patterns():
            text = p.sub("<secret>", text)
        return text

    def expect(self, ok: bool, expected: str, seen: object = "", fix: str = "", severity: str = "medium") -> bool:
        """severity of the defect if it fails: high (wrong money, quantities or record, a secret shown, a crash), medium (a wrong
        exit code, status or file), low (wording, a missing hint)."""
        seen = self._clean(seen)
        self.checks.append(Check(self.scenario, self.step_now, expected, seen[:800], bool(ok), fix, severity=severity,
                                 steps=tuple(self.trail)))
        print(f"      {'ok  ' if ok else 'FAIL'} {expected}" + ("" if ok else f"\n           seen: {seen[:400]}"), flush=True)
        return bool(ok)

    def note(self, text: str) -> None:
        """Something the tester saw that is neither a pass nor a fail (a case the account cannot show, a skipped step)."""
        self.checks.append(Check(self.scenario, self.step_now, self._clean(text), "", True, info=True))
        print(f"      note {self._clean(text)}", flush=True)

    def crash(self, error: BaseException) -> None:
        text = self._clean("".join(traceback.format_exception(error))[-2500:])
        self.checks.append(Check(self.scenario, self.step_now, "the scenario runs to its end", text, False,
                                 "the runner or the module raised where the tester expected an answer: see the traceback",
                                 severity="high", steps=tuple(self.trail)))
        print(f"      FAIL the scenario stopped: {self._clean(f'{type(error).__name__}: {error}')}", flush=True)

    def findings(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]

    def report(self, started: datetime, title: str) -> str:
        found = self.findings()
        scenarios = list(dict.fromkeys(c.scenario for c in self.checks))
        real = [c for c in self.checks if not c.info]
        order = {"high": 0, "medium": 1, "low": 2}
        lines = [f"# Portfolio manager: end-to-end test report ({title})", "",
                 f"Run {started.strftime('%Y-%m-%d %H:%M')} IST on {os.environ.get('COMPUTERNAME', 'this PC')}: {len(scenarios)} scenarios, "
                 f"{len(real)} checks, {len(found)} defect(s).", "",
                 "Played as a person would: the real `python -m portfolio` commands, the real Angel One account (read-only), the "
                 "market data store (the real one, or a small copy of it where a corporate action or a holiday is added), and test "
                 "records of their own. Cases that need a gap with the broker come from a test seed file written slightly off from the "
                 "account's real holdings.", ""]
        lines += ["## Defects", ""]
        if not found:
            lines += ["None: every check passed.", ""]
        for n, c in enumerate(sorted(found, key=lambda c: order.get(c.severity, 1)), 1):
            lines += [f"### DEF-{n:02d} ({c.severity}): {c.expected}", "", f"- **Scenario:** {c.scenario}",
                      "- **Steps to repeat:** " + (" -> ".join(c.steps) if c.steps else c.step),
                      f"- **Expected:** {c.expected}", f"- **Actual:** {c.seen.strip() or '(nothing)'}",
                      f"- **Fix needed:** {c.fix or 'make the module do what was expected, or say why it should not'}", ""]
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

    def __init__(self, home: Path, notebook: Notebook, extra_env: dict[str, str] | None = None):
        self.home, self.nb, self.extra_env = Path(home), notebook, dict(extra_env or {})
        self.conf = self.home / "e2e-conf"
        self.conf.mkdir(parents=True, exist_ok=True)
        self.settings: dict = {"seedFile": str(self.conf / "seed_positions.csv"), "cashFlowsFile": str(self.conf / "cash_flows.csv"),
                               "mailFile": str(self.conf / "mail.json")}
        (self.conf / "mail.json").write_text(json.dumps({"mail": {"smtpHost": "<set at deployment>", "smtpPort": 587,
                                                                   "sender": "<set at deployment>", "recipients": []}}), encoding="utf-8")
        self.write_settings()

    @property
    def env(self) -> dict[str, str]:
        return {"PORTFOLIO_HOME": str(self.home), "PORTFOLIO_CONFIG": str(self.conf / "portfolio.json"), **self.extra_env}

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


# --- a small copy of the market data store, for corporate actions and holidays ---------------------------------------------
class ScratchMarket:
    """A market data store of its own (folder), filled from the real store with the held stocks' recent raw bars and the
    calendar, so a scenario can add a split, a bonus, a dividend or a holiday without touching the real store. Written through
    marketdata's own writer, read by the sync exactly as the real one is."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.overlay = self.folder / "marketdata-overlay.json"
        self.overlay.write_text(json.dumps({"lock": {"readerWaitSeconds": 3}}), encoding="utf-8")

    @property
    def env(self) -> dict[str, str]:
        return {"MARKETDATA_HOME": str(self.folder / "store"), "MARKETDATA_CONFIG": str(self.overlay)}

    def _store(self):  # noqa: ANN202 - marketdata.storage.duckdb_store.Store
        from marketdata.storage.duckdb_store import Store

        (self.folder / "store").mkdir(exist_ok=True)
        return Store.open(self.folder / "store", read_only=False)

    def _run_id(self) -> int:
        counter = self.folder / "runs.txt"
        n = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(n))
        return n

    def copy_from_real(self, symbols: list[str], since: str) -> int:
        """Copy the symbols' raw bars from since, and the calendar's holidays and special sessions, from the real store (MARKETDATA_HOME); the number of
        bars copied."""
        import numpy as np

        from marketdata.api import MarketData
        from marketdata.core.models import BAR_COLS, Instrument

        with MarketData.open() as md:
            cal = md.calendar()
            holidays = {**dict.fromkeys(getattr(cal, "open", ()), "trading"), **dict.fromkeys(getattr(cal, "holidays", ()), "holiday")}
            frame = md.bars(symbols, start=since, adjust="raw")
        frame = frame.sort_values(["symbol", "date"], kind="stable")
        rows = pd.DataFrame({"symbol": frame.symbol, "date": frame.date.astype(str), "open": frame.open.astype(float),
                             "high": frame.high.astype(float), "low": frame.low.astype(float), "close": frame.close.astype(float),
                             "prev_close": frame.close.astype(float).groupby(frame.symbol).shift(), "volume": frame.volume.astype("int64"),
                             "value": frame.value.astype(float), "open_interest": np.nan})[list(BAR_COLS)]
        store, run = self._store(), self._run_id()
        try:
            with store.hold(), store.write(None, run) as w:
                if holidays:
                    w.set_calendar(holidays)
                w.upsert_instruments([Instrument(symbol=s, kind="equity", listed="2000-01-01") for s in symbols])
                if len(rows):
                    w.upsert_bars(rows, "e2e-copy")
                    w.set_mark("backfillFrom", str(rows.date.min()))
            store.finish_run(run, "ok")
        finally:
            store.close()
        return len(rows)

    def add_action(self, symbol: str, ex_date: str, kind: str, ratio: float | None = None, amount: float | None = None,
                   seen: str | None = None) -> None:
        """A split, bonus (ratio: shares after per share before) or dividend (amount a share), first seen on seen (default ex_date)."""
        from marketdata.core.models import Action

        store, run = self._store(), self._run_id()
        try:
            with store.hold(), store.write(None, run) as w:
                w.upsert_actions([Action(symbol, ex_date, kind, ratio, amount, "e2e")], seen or ex_date)
            store.finish_run(run, "ok")
        finally:
            store.close()

    def set_day(self, day: str, status: str) -> None:
        """Mark day "holiday" or "trading" in the calendar."""
        store, run = self._store(), self._run_id()
        try:
            with store.hold(), store.write(None, run) as w:
                w.set_calendar({day: status})
            store.finish_run(run, "ok")
        finally:
            store.close()

    def held(self):  # noqa: ANN201 - a context manager holding the store open for writing, as a running update does
        from contextlib import contextmanager

        @contextmanager
        def holding():
            store, run = self._store(), self._run_id()
            try:
                with store.hold(), store.write(None, run) as w:  # a write under way holds the database, as an update writing a day does
                    w.set_mark("e2eHeld", now_ist().isoformat(timespec="seconds"))
                    yield
                store.finish_run(run, "ok")
            finally:
                store.close()

        return holding()


# --- what a run leaves for the next day's run ---------------------------------------------------------------------------
STATE = "e2e-state.json"


def load_state(home: Path) -> dict:
    path = Path(home) / STATE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_state(home: Path, state: dict) -> None:
    (Path(home) / STATE).write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
