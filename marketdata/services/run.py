"""One update or backfill run: its id, its writes, the issues it logs, its call log, the source refusals that outlast it, its result.

Each step writes on its own (Store.write: all of a write lands or none does), so a step that fails leaves the steps before it
committed; readers see the run marked running (Store.start_run) from its start until finish. A step that raises is recorded (an
issues row of kind "step_failed") and the run goes on with the next step; Busy (another writer took the lock over, or a reader held
the file past lock.readerWaitSeconds) and anything that isn't an Exception (Ctrl-C) end the run. A run that ends on an error outside
finish (Ctrl-C, Busy, or an error outside a step) is set failed on its way out (with Run as a context manager), best effort, so its
mark ends; but not on Busy once another writer has taken the lock (it was removed by hand): that writer's start_run has closed
the mark. After a crash or power cut the next run closes it and sets the run failed (readers drop it after lock.staleAfterHours).
"""

import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from types import TracebackType

import news.api
from marketdata.config import CalendarRef, SourceSet, orders
from marketdata.core.calendar import IST
from marketdata.core.models import Instrument
from marketdata.core.validate import DAY_SYMBOL, Rejection
from marketdata.errors import BUSY, FAILED, GATE, OK, Busy
from marketdata.providers.http import CallRecord
from marketdata.services import ratelimit
from marketdata.services.history import REFUSED, standing_refusals
from marketdata.services.routing import Router
from marketdata.storage.duckdb_store import Store, Writer

EXIT_CODES = {"ok": OK, "partial": FAILED, "failed": FAILED, "busy": BUSY, "behind": GATE}  # a run status's exit code
# Only a refused login is kept (skipped until clear_refusal): retrying it would cost a refused login every run. A session refused
# after a successful login is not: retrying costs no refused login, and the fault may be on the broker's side.
PERSISTED = ("login refused",)
CLEAR_HINT = "fix its credentials (ANGEL_* for smartapi), then clear the refusal: python -m marketdata clear-refusal {source}"

log = logging.getLogger("marketdata.run")
PROGRESS_SECONDS = 60.0  # a long pass logs where it is at most this often


class Progress:
    """Logs "<label>: <n> of <total> (<detail>)" at most every PROGRESS_SECONDS and when the last item starts, so a pass of hours
    shows in the log where it is. n counts the items started (tick comes before each item's work)."""

    def __init__(self, label: str, total: int, clock: Callable[[], float] = time.monotonic):
        self.label, self.total, self.clock = label, total, clock
        self.done, self.last = 0, clock()

    def tick(self, detail: str = "") -> None:
        self.done += 1
        now = self.clock()
        if self.done == self.total or now - self.last >= PROGRESS_SECONDS:
            self.last = now
            log.info("%s: %d of %d%s", self.label, self.done, self.total, f" ({detail})" if detail else "")


@dataclass
class RunResult:
    """What a run did. sessions: the stock-market sessions it stored; gaps: "<dataset> <day>" for each day-only list it could not
    recover; drift: one line per sampled stock the backup disagreed on; behind and failed: why the run is not ok."""

    status: str  # ok, partial, failed, busy, behind
    sessions: list[str]
    gaps: list[str]
    exit_code: int
    drift: list[str] = field(default_factory=list)
    behind: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    summary: str = ""
    news: bool = True  # worth a mail: it caught something up, or its status differs from the previous update or backfill's


class StepFailed(Exception):
    """A step could not do its work (every source failed); earlier steps stay committed."""


def busy(reason: str) -> RunResult:
    return RunResult("busy", [], [], EXIT_CODES["busy"], failed=[reason], summary=f"Market data: another writer holds the store ({reason}); nothing written.")


def iso(value: str | None) -> str | None:
    """value when it is an ISO date, else None (an issue's date must be one)."""
    try:
        return value if isinstance(value, str) and date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


class CallLog:
    """Adapter from HttpClient's recorder to the store's calls table: records are kept until the next write flushes them. Only the
    redacted URL and the outcome are stored, never a header or a secret."""

    def __init__(self):
        self.records: list[CallRecord] = []

    def __call__(self, record: CallRecord) -> None:
        self.records.append(record)

    def flush(self, writer: Writer) -> None:
        for r in self.records:
            ok = r.outcome == "ok"
            writer.log_call(r.source, r.url, ok, None, r.seconds, None if ok else r.outcome)
        self.records.clear()


def next_run_id(store: Store) -> int:
    runs = store.runs(1)
    return 1 if runs.empty else int(runs.run_id.iloc[0]) + 1


class Run:
    """The state of one run: the store, the sources and their order (refused sources left out), the router, and what to report."""

    def __init__(self, cfg: dict, store: Store, sources: SourceSet, calls: CallLog, calendar: CalendarRef, now: datetime, *,
                 sleep: Callable[[float], None] | None = None):
        self.cfg, self.store, self.sources, self.calls, self.calendar, self.now = cfg, store, sources, calls, calendar, now
        self.sleep = sleep
        self.news = news.api.verify  # what the press and the exchange say a move was (services.actions)
        self.run_id = next_run_id(store)
        self.newest: str | None = None  # the newest final session, set once the calendar is known
        self.caught: dict[str, list[str]] = {}
        self.gaps: list[str] = []
        self.drift: list[str] = []
        self.behind: list[str] = []
        self.failed: list[str] = []
        self.notes: list[str] = []
        self.counts: Counter = Counter()  # issues logged, by kind
        self.refused_before: set[Instrument] = set()  # the instruments the store refused at the last steps.store_instruments: tried apart next time
        self.stored = False  # a step committed data
        self.ended = False  # finish_run has set the run's status and ended its mark
        store.start_run(self.run_id)  # readers see the store is being written until finish()
        try:
            self.refused = standing_refusals(store)
            self.order = {ds: [n for n in names if n in sources.registry and n not in self.refused] for ds, names in orders(cfg).items()}
            self.router = self.router_for(self.order)
        except BaseException as exc:  # the with block doesn't cover the constructor
            self.abandon(exc)
            raise

    def __enter__(self) -> "Run":
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        if exc is not None:
            self.abandon(exc)

    def abandon(self, exc: BaseException) -> None:
        """Set a run that ends on exc before finish failed, best effort, so its running mark ends (else readers see it running for
        lock.staleAfterHours). Nothing when finish_run has run already, or on Busy once this run no longer holds the writer lock: the
        writer that took it closed the mark in its own start_run. Busy while this run still holds the lock (a reader kept the file
        past lock.readerWaitSeconds) ends the mark like any other error."""
        if self.ended or (isinstance(exc, Busy) and not self.store.holds_lock()):
            return
        reason = "; ".join([*self.failed, f"run ended: {type(exc).__name__}: {exc}"[:300]])[:500]
        try:
            self.store.finish_run(self.run_id, "failed", reason)
            self.ended = True
        except Exception:  # the error that ended the run is the one to report
            log.exception("could not end the running mark of run %s", self.run_id)

    def router_for(self, order: dict[str, list[str]], registry: dict | None = None) -> Router:
        """A Router over the run's sources (or registry) and breakers with this order."""
        return Router(
            registry if registry is not None else self.sources.registry,
            order,
            quality=self.cfg["quality"],
            breakers=self.sources.breakers,
            calendar=self.calendar,
            retry=ratelimit.retry,
            sleep=self.sleep,
        )

    def today(self) -> str:
        return self.now.astimezone(IST).date().isoformat()

    @contextmanager
    def write(self, day: str | None, *, data: bool = True) -> Iterator[Writer]:
        """One write of this run, with the calls made since the last one; data=False for a write of issues only. The store's write
        rolls back and lets go of the file however the block ends; only a write that commits counts as stored."""
        committed = False
        try:
            with self.store.write(day, self.run_id) as w:
                self.calls.flush(w)
                yield w
            committed = True
        finally:
            self.stored = self.stored or (committed and data)

    def issue(self, w: Writer, kind: str, detail: str, *, symbol: str | None = None, day: str | None = None, source: str | None = None) -> None:
        w.log_issue(kind, detail, symbol=symbol, date=iso(day), source=source)
        self.counts[kind] += 1

    def log_rejections(self, w: Writer, rejections: Iterable[Rejection], skip: Callable[[Rejection], bool] = lambda r: False) -> None:
        """An issues row for each rejection and source failure (kind = its rule), but those skip(r) says to leave out."""
        names = set(self.sources.registry)
        for r in rejections:
            if skip(r):
                continue
            head = r.detail.split(": ", 1)[0]
            self.issue(w, r.rule, r.detail, symbol=None if r.symbol == DAY_SYMBOL else r.symbol, day=r.date, source=head if head in names else None)

    def step(self, name: str, fn: Callable[[], None]) -> None:
        """Run one step; an Exception fails only this step (recorded, the run goes on). Busy and BaseException end the run."""
        log.info("step %s: started", name)
        began = time.monotonic()
        try:
            fn()
            log.info("step %s: done in %.0f s", name, time.monotonic() - began)
        except Busy:
            raise
        except Exception as exc:  # one step's failure must not stop the others
            reason = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("step %s failed after %.0f s: %s", name, time.monotonic() - began, reason)
            self.failed.append(f"{name}: {reason}")
            try:
                with self.write(None, data=False) as w:
                    self.issue(w, "step_failed", f"{name}: {reason}", day=self.newest or self.today())
            except Busy:
                raise
            except Exception:
                log.exception("could not record the failed step %s", name)

    def remember_refusals(self) -> None:
        """Store each credentialed source's login refusal of this run, so later runs skip it until clear_refusal (no secret: the
        provider's reason holds only a code)."""
        found = {}
        for name, source in self.sources.registry.items():
            reason = getattr(source, "refused", None)
            if getattr(source, "credentials", ()) and isinstance(reason, str) and reason.startswith(PERSISTED) and name not in self.refused:
                found[name] = reason
        if not found:
            return
        with self.write(None, data=False) as w:
            for name, reason in found.items():
                self.issue(w, REFUSED, f"{reason}; skipped until cleared", source=name, day=self.newest or self.today())
        for name, reason in found.items():
            self.notes.append(f"{name} refused the login ({reason}): later runs skip it until cleared; {CLEAR_HINT.format(source=name)}")

    def finish(self, title: str) -> RunResult:
        """Record the refusals and the calls not yet written, set the run's status, and build the result and its summary."""
        self.remember_refusals()
        if self.calls.records:
            with self.write(None, data=False):
                pass
        status = ("partial" if self.stored else "failed") if self.failed else "behind" if self.behind else "ok"
        self.store.finish_run(self.run_id, status, "; ".join(self.failed)[:500] or None)
        self.ended = True
        sessions = self.caught.get("dailyBars", [])
        result = RunResult(status, sessions, list(self.gaps), EXIT_CODES[status], list(self.drift), list(self.behind), list(self.failed))
        result.summary = self.summary(title, status)
        result.news = any(self.caught.values()) or self.previous_status() != status
        return result

    def previous_status(self) -> str | None:
        """The status of the update or backfill before this one (maintenance writes left out), None when there was none."""
        runs = self.store.runs(2, kind="run")
        earlier = runs[runs.run_id != self.run_id]
        return None if earlier.empty else earlier.status.iloc[0]

    def summary(self, title: str, status: str) -> str:
        lines = [f"Market data {title} {status.upper()}: newest final session {self.newest or 'unknown'} (run {self.run_id})"]
        for dataset, days in self.caught.items():
            if days:
                shown = ", ".join(days) if len(days) <= 10 else f"{days[0]} .. {days[-1]} ({len(days)} sessions)"
                lines.append(f"Caught up {dataset}: {shown}")
        if not any(self.caught.values()):
            lines.append("Nothing new to store.")
        for title_, items in (
            ("Gaps (lists NSE serves for the day only; the last known list stays)", self.gaps),
            ("Drift against the backup source", self.drift),
            ("Behind", self.behind),
            ("Failed steps (retried next run)", self.failed),
            ("Notes", self.notes),
        ):
            if items:
                lines.append(f"{title_}:\n  " + "\n  ".join(items))
        for source, detail in sorted(self.refused.items()):
            lines.append(f"{source} is skipped: its login was refused ({detail}); {CLEAR_HINT.format(source=source)}")
        if self.counts:
            lines.append("Issues logged: " + ", ".join(f"{k} {v}" for k, v in sorted(self.counts.items())))
        return "\n".join(lines)
