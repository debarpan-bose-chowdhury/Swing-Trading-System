"""One portfolio's strategy in a process of its own (app.adapters.strategy_process), seen from the daily run: started and loaded when the run
reads the account, asked for one session, then ended with every process it started.

The run's side holds the money's part (the account, the book, the review, the record) and never runs a line of the strategy. It answers
the strategy's reads from the day's one market port, and takes the decision as JSON, checked here field by field (decision_of) before the
review sees it: a strategy can only propose. A session that runs past its limit, ends its process or answers what is no decision is a
failed check (SESSION_ERROR), so the risk manager's sells still go out. The process sees only the environment Python and the system need
(ALLOWED: no secret, no record's folder), commits at most processes.MEMORY_LIMIT and, on Windows, runs at the low integrity level, so it
can read but not write the user's files (processes.no_writes; doc/app/architecture.md, the strategy's process)."""

import contextlib
import copyreg
import dataclasses
import io
import json
import logging
import math
import os
import pickle
import queue
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from time import perf_counter
from types import MappingProxyType

from app.adapters import processes
from app.adapters.strategy_process import MAX_MESSAGE, READS, Held, read_only, receive, send
from strategy_sdk import api as sdk
from strategy_sdk.api import Check, Decision, LookaheadRefused, Order, RunPlan, StateInvalid, StrategyCheckFailed, StrategyInvalid, StrategyState

ROOT = Path(__file__).resolve().parents[2]
COMMAND = (sys.executable, "-c", "from app.adapters import strategy_process; strategy_process.main()")
# all a strategy's process sees of the run's environment: what Python and the system need to start (no secret, no home of a record)
ALLOWED = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
                     "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
                     "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "VIRTUAL_ENV"})
LOAD_LIMIT_S = 300  # to start Python and load the strategy: 2 s, but 20 s and more on a throttled machine; only a hang gets here
TICK_S = 0.25  # the run waits in short steps, so it sees the operator's Ctrl-C at once (Windows included)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Day:
    """What a session is given: plain values and the calendar, copied into the strategy's process."""

    portfolio: str
    mode: str
    day: str
    calendar: object
    holdings: Sequence[Held]
    cash: float
    nav: float
    limits: object
    charges: Callable[[str, float], float]
    saved: sdk.Saved
    warnings: Sequence[str] = field(default_factory=list)


class StrategyProcess:
    """One strategy loaded with one settings document, in its own process. version() waits for the load; session() runs once."""

    def __init__(self, strategy: str, home: Path, settings: Mapping, where: str, fingerprint: str) -> None:
        self.name, self.fingerprint = strategy, fingerprint
        self._again = (strategy, home, settings, where, fingerprint)
        self._version: str | None = None
        self._closed = False
        env = {k: v for k, v in os.environ.items() if k.upper() in ALLOWED}
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT), env.get("PYTHONPATH")) if p)
        # its own process group: the operator's Ctrl-C reaches the run, which ends this one
        own = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        self._process = subprocess.Popen(COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, **own)
        self._job = processes.tie(self._process)  # before the strategy's code is named to it: what that code starts is in the job too
        self._inbox: queue.Queue = queue.Queue(maxsize=4)
        self._outbox: queue.Queue = queue.Queue()
        for work in (self._read, self._write):
            threading.Thread(target=work, name=f"{work.__name__}-{strategy}", daemon=True).start()
        self._tell(strategy=strategy, home=str(home), settings=dict(settings), where=where, fingerprint=fingerprint)

    def another(self) -> "StrategyProcess":
        """The same strategy, settings and code in a new process (the shadow's: nothing passes between the two)."""
        return StrategyProcess(*self._again)

    @property
    def version(self) -> str:
        """The strategy's version, once it is loaded; StrategyInvalid naming why it is not."""
        if self._version is None:
            try:
                got = self._next(LOAD_LIMIT_S, perf_counter() + LOAD_LIMIT_S, "loading")
            except StrategyCheckFailed as e:
                self.close()
                raise StrategyInvalid(f"{self.name}: {e.detail}") from None
            version = got.get("version")
            if got.get("kind") != "loaded" or not (isinstance(version, str) and version):
                self.close()
                raise StrategyInvalid(str(got.get("detail") or f"{self.name}: its process did not say what it loaded"))
            self._version = version
        return self._version

    def session(self, day: Day, market: object, limit_s: float) -> tuple[Decision, dict]:
        """(the decision, the memory after it) of one session, its reads answered from market; StrategyCheckFailed as the SDK raises it,
        and for a session that ran past the limit, ended its process or gave no valid decision. The process is ended either way."""
        try:
            _ = self.version
            deadline = perf_counter() + limit_s
            self._tell(**{f.name: getattr(day, f.name) for f in dataclasses.fields(day)})
            while (got := self._next(limit_s, deadline, "the session")).get("kind") == "ask":
                self._outbox.put(answer(market, got))
            decision, state = decision_of(got, day)
            return dataclasses.replace(decision, warnings=_with(day, decision.warnings)), state
        except StrategyCheckFailed as e:
            e.warnings = _with(day, e.warnings)
            raise
        finally:
            self.close()

    def close(self) -> None:
        """End the process and every process it started. Safe to call twice."""
        if self._closed:
            return
        self._closed = True
        if os.name != "nt":
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self._process.pid, signal.SIGKILL)
        processes.end(self._job)
        self._process.kill()
        self._process.wait()
        self._outbox.put(None)

    def _tell(self, **message: object) -> None:
        self._outbox.put(pickled(message))

    def _write(self) -> None:
        """In a thread: a strategy that asks and never reads the answer blocks this, not the run."""
        with self._process.stdin as stream:
            while (body := self._outbox.get()) is not None:
                try:
                    send(stream, body)
                except (OSError, ValueError):  # the process is gone: _next says so
                    return

    def _read(self) -> None:
        with self._process.stdout as stream:
            body: bytes | None = b""
            while body is not None and not self._closed:
                try:
                    body = receive(stream, MAX_MESSAGE)
                except (OSError, ValueError, OverflowError, MemoryError):  # a length that is none: the strategy wrote to the pipe itself
                    body = None
                while not self._closed:
                    try:
                        self._inbox.put(body, timeout=TICK_S)
                        break
                    except queue.Full:
                        continue

    def _next(self, limit_s: float, deadline: float, what: str) -> dict:
        while (left := deadline - perf_counter()) > 0:
            try:
                body = self._inbox.get(timeout=min(TICK_S, left))
            except queue.Empty:
                continue
            if body is None:
                with contextlib.suppress(subprocess.TimeoutExpired):  # its own exit code, not that of close()
                    self._process.wait(5)
                self.close()
                raise StrategyCheckFailed("SESSION_ERROR", f"{what} ended with its process (exit code {self._process.returncode}), most likely by "
                                                           "the strategy's code (os._exit or a crash)")
            try:
                got = json.loads(body)
            except (ValueError, RecursionError):
                got = None
            if not isinstance(got, dict):
                raise StrategyCheckFailed("SESSION_ERROR", f"{what} gave an answer that cannot be read")
            return got
        raise StrategyCheckFailed("SESSION_ERROR", f"{what} ran past its {limit_s:g}-second limit and was stopped")


def _with(day: Day, warnings: Sequence[str]) -> tuple[str, ...]:
    """The run's own warnings of the day, whatever the strategy did with them, then the session's."""
    return tuple(dict.fromkeys([*day.warnings, *warnings]))


def pickled(value: object) -> bytes:
    """value for the strategy's process, read-only mappings (the risk manager's room) included."""
    out = io.BytesIO()
    pickler = pickle.Pickler(out, pickle.HIGHEST_PROTOCOL)
    pickler.dispatch_table = copyreg.dispatch_table | {MappingProxyType: lambda m: (read_only, (dict(m),))}
    pickler.dump(value)
    return out.getvalue()


def answer(market: object, ask: Mapping) -> bytes:
    """The pickled answer to one read of the day's market data; what the port refuses is raised in the strategy's process."""
    try:
        name, args = ask.get("name"), ask.get("args")
        if name not in READS or not isinstance(args, list):
            raise ValueError(f"no market data read {name!r}")
        return pickled({"value": getattr(market, name)(*args)})
    except Exception as e:  # noqa: BLE001 - the strategy's question, so the strategy's error
        log.debug("a strategy's read failed", exc_info=True)
        same = type(e) in (LookaheadRefused, ValueError, TypeError, KeyError)
        return pickled({"error": type(e)(str(e)) if same else RuntimeError(f"{type(e).__name__}: {e}")})


# --- the decision, checked ---------------------------------------------------------------------------------------
def _need(ok: bool, what: str) -> None:
    if not ok:
        raise ValueError(what)


def _text(v: object, what: str) -> str:
    _need(isinstance(v, str), f"{what} is not text")
    return v


def _number(v: object, what: str, above: float = -math.inf) -> float:
    _need(isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) and v > above, f"{what} is not a number" + (
        f" above {above:g}" if above > -math.inf else ""))
    return float(v)


def _object(v: object, what: str) -> dict:
    _need(isinstance(v, dict), f"{what} is not an object")
    return v


def _list(v: object, what: str) -> list:
    _need(isinstance(v, list), f"{what} is not a list")
    return v


def _finite(v: object, what: str) -> object:
    """v, refused when it holds a number that is not finite (the signal file and the record hold none)."""
    try:
        json.dumps(v, allow_nan=False)
    except ValueError:
        raise ValueError(f"{what} holds a number that is not finite") from None
    return v


def _order(o: object) -> Order:
    o = _object(o, "an order")
    ticker = _text(o.get("ticker"), "an order's ticker")
    _need(bool(ticker.strip()), "an order's ticker is empty")
    priority, stop = o.get("priority"), o.get("stop")
    _need(isinstance(priority, int) and not isinstance(priority, bool), f"{ticker}'s priority is not a whole number")
    order = Order(ticker, _text(o.get("group"), f"{ticker}'s group"), o.get("side"), o.get("qty"), _text(o.get("reason"), f"{ticker}'s reason"),
                  priority, None if stop is None else _number(stop, f"{ticker}'s stop", 0))
    _need(order.side == "SELL" or order.stop is not None, f"{ticker} is bought without a stop")
    return order


def _report(d: Mapping) -> dict:
    """The parts a decision and a failed check share: what the session looked at, for the file and the mail."""
    checks = tuple(Check(_text(c.get("code"), "a check's code"), c.get("passed") is True, _text(c.get("detail"), "a check's detail"))
                   for c in (_object(c, "a check") for c in _list(d.get("checks"), "checks")))
    trail = tuple(_object(r, "a trail row") for r in _list(_finite(d.get("trail"), "the trail"), "the trail"))
    for r in trail:
        _text(r.get("ticker"), "a trail row's ticker")
    return {"checks": checks, "trail": trail,
            "durations": {k: _number(v, f"duration {k}") for k, v in _object(d.get("durations"), "durations").items()},
            "warnings": tuple(_text(w, "a warning") for w in _list(d.get("warnings"), "warnings")),
            "facts": _object(_finite(d.get("facts"), "facts"), "facts")}


def _plan(p: Mapping, day: Day) -> RunPlan:
    plan = RunPlan(p.get("runs"), p.get("rebalance"), p.get("execute_on"), p.get("execute_at"), _text(p.get("reason"), "the plan's reason"),
                   p.get("ready"))
    if plan.runs:
        on = date.fromisoformat(_text(plan.execute_on, "execute_on")).isoformat()
        _need(on == plan.execute_on and on > day.day and day.calendar.is_trading_day(on), f"execute_on {plan.execute_on} is no trading day "
              f"after {day.day}")
        _need(plan.execute_at == "open", "orders are planned at the close")
    return plan


def decision_of(got: Mapping, day: Day) -> tuple[Decision, dict]:
    """The Decision and memory in a done message, rebuilt from its plain values. A failed check in it is raised; a message that is not
    what the SDK gives (a strategy can write to the pipe itself) is a failed SESSION_ERROR. What the orders may do is the review's."""
    try:
        if got.get("failed") is not None:
            f = _object(got["failed"], "the failed check")
            failed = StrategyCheckFailed(_text(f.get("check"), "the failed check's code"), _text(f.get("detail"), "the failed check's detail"),
                                         **_report(f))
        else:
            failed = None
            d = _object(got.get("decision"), "the decision")
            plan = _plan(_object(d.get("plan"), "the plan"), day)
            orders = tuple(_order(o) for o in _list(d.get("orders"), "orders"))
            _need(plan.runs or not orders, "orders on a day the strategy does not run")
            stops = {t: _number(s, f"{t}'s stop", 0) for t, s in _object(d.get("stops"), "stops").items()}
            decision = Decision(plan, orders, stops, cash_reason=_text(d.get("cash_reason"), "cash_reason"), **_report(d))
            state = StrategyState(_object(got.get("state"), "the memory")).snapshot()
    except (ValueError, TypeError, AttributeError, StateInvalid, RecursionError) as e:
        raise StrategyCheckFailed("SESSION_ERROR", f"the session's process gave no valid decision: {e}") from None
    if failed is not None:
        raise failed
    return decision, state
