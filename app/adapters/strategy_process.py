"""The strategy's side of a session (app.adapters.session): a process of its own that loads one strategy, runs its session and gives the
decision back as data. The strategy's code runs here and nowhere else in the daily run, so nothing it changes in memory reaches the
review, the signal files or the record, and ending this process (os._exit, a crash, a hang) is that strategy's failed day.

It talks to the run over its first stdin and stdout, one length-prefixed message at a time: what the run sends is pickled (the run is
trusted here), what this process sends is JSON (the run never unpickles anything from it). Messages of this process: loaded, refused (the
strategy or its settings are not valid), ask (one read of the day's market data, answered by the run) and done (the decision, or the
failed check). A strategy's print goes to stderr."""

import dataclasses
import json
import os
import pickle
import struct
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import BinaryIO

from app.adapters import processes
from strategy_sdk import api as sdk
from strategy_sdk.api import SettingsInvalid, StrategyCheckFailed, StrategyInvalid

READS = ("panel", "bars", "index_closes", "universe", "symbols", "first_day")  # strategy_sdk.core.context.MarketPort, whole
LENGTH = struct.Struct("<Q")
MAX_MESSAGE = 16 * 1024**2  # bytes: what this process sends is a read or a decision, a few kB; a longer one is no message of ours


@dataclass(frozen=True)
class Held:
    """One holding of the strategy part as the SDK reads it (strategy_sdk.core.context.HoldingLike)."""

    ticker: str
    qty: int
    avg_cost: float
    opened: str
    close: float | None
    value: float


def send(stream: BinaryIO, body: bytes) -> None:
    stream.write(LENGTH.pack(len(body)) + body)
    stream.flush()


def receive(stream: BinaryIO, limit: int | None = None) -> bytes | None:
    """The next message, None when the other side is gone (a message cut short too). limit: the most bytes a message may hold (the
    run reads this process's messages with MAX_MESSAGE); ValueError for a longer one, which is never read into memory."""
    head = stream.read(LENGTH.size)
    if len(head) < LENGTH.size:
        return None
    size = LENGTH.unpack(head)[0]
    if limit is not None and size > limit:
        raise ValueError(f"a message of {size} bytes, over the {limit}-byte limit")
    body = stream.read(size)
    return body if len(body) == size else None


def read_only(values: dict) -> Mapping:
    """A read-only mapping, as the run pickles one (pickle has no way of its own)."""
    return MappingProxyType(values)


def plain(value: object) -> object:
    """json's default: a read-only mapping as a dict, one of the SDK's result types as its fields."""
    if isinstance(value, Mapping):
        return dict(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    raise TypeError(f"{type(value).__name__} is not plain JSON")


class Pipe:
    """The run, seen from here; one question at a time, whichever thread of the strategy asks."""

    def __init__(self, source: BinaryIO, sink: BinaryIO) -> None:
        self.source, self.sink, self.lock = source, sink, threading.Lock()

    def take(self) -> dict:
        body = receive(self.source)
        if body is None:
            os._exit(1)  # the run is gone or has stopped this session
        return pickle.loads(body)

    def tell(self, **message: object) -> None:
        send(self.sink, json.dumps(message, default=plain).encode())

    def ask(self, name: str, args: Sequence[object]) -> object:
        body = json.dumps({"kind": "ask", "name": name, "args": args}, default=plain).encode()
        with self.lock:
            send(self.sink, body)
            got = self.take()
        if "error" in got:
            raise got["error"]
        return got["value"]


class RemoteMarket:
    """The SDK's MarketPort, answered by the run from the day's one LiveMarket (one data load and one snapshot for every portfolio)."""

    def __init__(self, pipe: Pipe) -> None:
        self._pipe = pipe

    def panel(self, field_name: str, tickers: Sequence[str] | None, start: str | None, end: str):  # noqa: ANN201 - a frame
        return self._pipe.ask("panel", [field_name, None if tickers is None else list(tickers), start, end])

    def bars(self, ticker: str, start: str | None, end: str):  # noqa: ANN201 - a frame
        return self._pipe.ask("bars", [ticker, start, end])

    def index_closes(self, name: str, start: str | None, end: str):  # noqa: ANN201 - a series
        return self._pipe.ask("index_closes", [name, start, end])

    def universe(self, kind: str, rules: Mapping, day: str) -> dict[str, list[str]]:
        return self._pipe.ask("universe", [kind, dict(rules or {}), day])

    def symbols(self) -> set[str]:
        return self._pipe.ask("symbols", [])

    def first_day(self) -> str | None:
        return self._pipe.ask("first_day", [])


def session(pipe: Pipe, strategy: sdk.Strategy, task: dict) -> None:
    """Run the session of task and tell the run what came of it."""
    runner = sdk.daily_runner(strategy, task["portfolio"], task["mode"], task["saved"])
    ctx = runner.context(task["day"], task["calendar"], RemoteMarket(pipe), task["holdings"], task["cash"], task["nav"], task["limits"],
                         task["charges"])
    for w in task["warnings"]:
        ctx.warn(w)
    try:
        try:
            decision = runner.session(ctx)
            pipe.tell(kind="done", decision=decision, state=runner.state.snapshot())
        except StrategyCheckFailed:
            raise
        except KeyboardInterrupt:
            raise StrategyCheckFailed("SESSION_ERROR", "KeyboardInterrupt raised by the strategy", warnings=tuple(ctx.warnings)) from None
        except BaseException as e:  # noqa: BLE001 - whatever a strategy's code raises or returns is its failed day
            raise StrategyCheckFailed("SESSION_ERROR", f"{type(e).__name__}: {e}", warnings=tuple(ctx.warnings)) from None
    except StrategyCheckFailed as e:
        pipe.tell(kind="done", failed={k: getattr(e, k) for k in ("check", "detail", "checks", "trail", "durations", "warnings", "facts")})


def main() -> None:
    processes.die_with_parent()
    try:
        processes.no_writes()  # before the strategy's code is loaded: it never runs with the right to write the run's files
    except OSError as e:
        sys.stderr.write(f"strategy process: {e}\n")
        os._exit(1)  # the run sees a load that ended with its process: that portfolio's failed day
    source, sink = os.fdopen(os.dup(0), "rb"), os.fdopen(os.dup(1), "wb")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.dup2(2, 1)  # a strategy's print is no message
    pipe = Pipe(source, sink)
    task = pipe.take()
    try:
        loaded = sdk.load_document(task["strategy"], Path(task["home"]), task["settings"], task["where"], task["fingerprint"])
    except (StrategyInvalid, SettingsInvalid) as e:
        pipe.tell(kind="refused", detail=str(e))
        return
    pipe.tell(kind="loaded", version=loaded.strategy.version)
    session(pipe, loaded.strategy, pipe.take())
    sys.stderr.flush()
    pipe.take()  # until the run ends this process
