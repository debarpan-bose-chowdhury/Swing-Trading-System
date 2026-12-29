"""The portfolio's public API: what the Engine (the daily run: its live, shadow and paper portfolios) and the risk manager use (a strategy reads its holdings,
cash and NAV through the Strategy SDK's context, not this API). A portfolio is a named event log in a
store; its book is rebuilt from the newest snapshot plus the events after it, and its view is the read-only PortfolioView.

    with open_portfolio("live") as p:          # read-only by default
        view = p.view("2026-09-21", closes)
    with open_portfolio("shadow", readonly=False) as p:
        p.record(events, run)                  # under the writer lock, one transaction, with a snapshot
        p.record_with(build, run)              # build(p) reads the record and returns the events, inside the same lock

Callers use this module (and the adapters) only; Event and RunRecord are re-exported here so they need not reach into the
store or the core.
"""

from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from portfolio import config
from portfolio.core.book import Book, fold
from portfolio.core.charges import Charges, check_costs  # noqa: F401 - public: the cost model the Engine prices orders with
from portfolio.core.events import Event
from portfolio.core.lots import anniversary, holding_is_long  # noqa: F401 - public: the holding-period rule (the Engine's tax report)
from portfolio.core.money import Rounding
from portfolio.core.ports import EventStore, RunRecord
from portfolio.core.valuation import flow_between, nav_row  # noqa: F401 - public: the NAV row the Engine records
from portfolio.core.view import PortfolioView, view_of
from portfolio.errors import Busy, Gate, Refused  # noqa: F401 - public: what the API raises (exit 2, 3, 1)
from portfolio.services.simulate import Pending, open_with_cash, opening, seed, simulate, start_day_of  # noqa: F401 - public: simulated portfolios
from portfolio.sim import fifo_pieces  # noqa: F401 - public: realised FIFO pieces of a fill list (the Evaluator's tax and trades)
from portfolio.store import replay

__all__ = ["Book", "Busy", "Charges", "Event", "Gate", "Pending", "Portfolio", "PortfolioView", "Refused", "Rounding", "RunRecord",
           "anniversary", "charges", "check_cash_flows", "check_costs", "check_inputs", "cost_model", "exists", "fifo_pieces", "flow_between",
           "holding_is_long", "nav_row", "open_portfolio", "open_with_cash", "opening", "run_sync", "seed", "simulate",
           "start_day_of", "store_actions", "view_of"]


class Portfolio:
    def __init__(self, name: str, store: EventStore, home: Path, readonly: bool, rounding: Rounding = Rounding.PER_FILL):
        self.name, self.store, self.home, self.readonly, self.rounding = name, store, home, readonly, rounding

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "Portfolio":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def book(self, upto: str | None = None) -> Book:
        """The book now (newest snapshot plus the events after it); with upto, as of the end of that day (a full replay of the
        events dated on or before it), so a rerun of an earlier day does not see what was recorded for later days."""
        if upto is not None:
            return replay.load_upto(self.store, self.name, upto, rounding=self.rounding)
        return replay.load(self.store, self.name, rounding=self.rounding)

    def preview(self, events: Sequence[Event]) -> Book:
        """The book as it would be after events (nothing is recorded)."""
        book = replay.load(self.store, self.name, rounding=self.rounding, then=events)
        return fold(book, events)

    def events(self) -> list[Event]:
        """Every event of this portfolio, in the order recorded (reversed ones included: book().voided names them)."""
        return [e for _, e in self.store.events(self.name)]

    def runs(self, command: str | None = None) -> list[RunRecord]:
        """The run rows (all portfolios share them), oldest first; command filters by the command that wrote them."""
        return self.store.runs(command)

    def view(self, asof: str, closes: Mapping[str, float], last: Mapping[str, float] | None = None) -> PortfolioView:
        """The read-only view on asof at closes (ticker -> close); a holding without one is valued at last, else at cost."""
        book = self.book()
        valuations = [{"twr_index": float(e.get("twrIndex"))} for day, e in sorted(book.valuations.items()) if day <= asof]
        return view_of(book, asof, closes, valuations, last)

    def record(self, events: Sequence[Event], run: RunRecord) -> list[Event]:
        """Append events (keys already recorded are skipped) with the run's row and a snapshot of the book after them, in one
        transaction, under the home's writer lock. Returns the events added."""
        return self.record_with(lambda _: events, run)

    def record_with(self, build: Callable[["Portfolio"], Sequence[Event]], run: RunRecord) -> list[Event]:
        """record(build(self), run), with build run inside the writer lock: what it reads of the record cannot change before its
        events are appended."""
        if self.readonly:
            raise PermissionError(f"portfolio {self.name!r} is open read-only: open it with readonly=False to record")
        from portfolio.store.sqlite import writer_lock

        with writer_lock(self.home):
            events = list(build(self))
            if any(e.portfolio != self.name for e in events):
                raise ValueError(f"every event must belong to portfolio {self.name!r}")
            known = {e.key for _, e in self.store.events(self.name)}
            events = [e if e.run_id else replace(e, run_id=run.id) for e in events]  # as the store stamps them
            new = [e for e in events if e.key not in known and not known.add(e.key)]  # each key once, as the store keeps it
            book = self.preview(new)
            day = max((e.day for e in new), default=None)
            snapshot = {"day": day, "state": book.snapshot()} if day else None
            return self.store.append(events, run, snapshot)

    def go_live(self, strategy: str, version: str | None, day: str, run: RunRecord) -> bool:
        """Record that strategy (at version) runs this portfolio's strategy part from day on, when it is not the one recorded
        already (ADR 0013). The caller reads it from account.json as accepted; the record keeps each change with its date, so
        every result can be told apart by the strategy that made it. Returns whether a change was recorded."""
        def build(p: "Portfolio") -> list[Event]:
            now = p.book().live_strategy()
            if now is not None and (now[1], now[2]) == (strategy, version):
                return []
            return [Event(self.name, "strategy", day, "GoLive", f"GOLIVE-{day}-{strategy}-{version or 'any'}",
                          {"strategy": strategy, "version": version}, "MANUAL")]

        return bool(self.record_with(build, run))

    def live_strategy(self) -> dict | None:
        """{strategy, version, since} of the strategy that runs the strategy part now, or None before the first go-live."""
        now = self.book().live_strategy()
        return None if now is None else {"strategy": now[1], "version": now[2], "since": now[0]}

    def last_sync(self) -> RunRecord | None:
        """The newest sync run row (ok, partial or failed), or None: the risk gate's input."""
        runs = self.store.runs("sync")
        return runs[-1] if runs else None

    def journal_rows(self, book: Book | None = None) -> list[dict]:
        """The realised journal (one row per lot piece sold) of book (default: the book now), as `python -m portfolio export`
        writes it, without notes."""
        from portfolio.services import exports

        book = book if book is not None else self.book()
        writeoffs = frozenset(e.key for e in self.events() if e.kind == "WriteOff")
        return exports.journal_rows(book, {}, writeoffs)

    def last_good_sync_day(self) -> str | None:
        """The day of the newest ok or partial sync, or None."""
        good = [r.summary.get("day") for r in self.store.runs("sync") if r.status in ("ok", "partial") and r.summary.get("day")]
        return max(good) if good else None


def cost_model(cfg: Mapping | None = None) -> dict:
    """The NSE delivery cost model (the configured costsFile's costs block, portfolio/config/costs.json: brokerage, taxes and the
    slippage a simulated fill adds), checked (core.charges.check_costs); ValueError naming the file when it has no costs block. The one
    cost model the sync, the Engine's review and simulated fills and the backtest use."""
    from portfolio.core.charges import check_costs
    from portfolio.files import located, read_json

    cfg = cfg if cfg is not None else config.load_config()
    costs = read_json(located(cfg["costsFile"]))
    if not isinstance(costs, dict) or not isinstance(costs.get("costs"), dict):
        raise ValueError(f"{cfg['costsFile']}: no costs block")
    check_costs(costs["costs"], f"{cfg['costsFile']}: costs")
    return costs["costs"]


def charges(cfg: Mapping | None = None):  # noqa: ANN201 - core.charges.Charges, imported lazily (the API loads no cost model until asked)
    """The cost model the sync charges fills with: NSE delivery from the configured costsFile (cost_model), every other segment from
    the config's segmentCosts."""
    from portfolio.core.charges import Charges

    cfg = cfg if cfg is not None else config.load_config()
    return Charges(cost_model(cfg), cfg["segmentCosts"])


def check_inputs(today: str, env: Mapping[str, str] | None = None) -> list[str]:
    """What a sync will read, read now with no network and no writes: the config, the home, the seed and cash-flow files and the
    cost model. A problem is a ValueError naming it; the returned notes name what only a sync needs (the broker secrets, by name)."""
    from portfolio.credentials import broker_secrets
    from portfolio.services import inputs
    from portfolio.store.sqlite import check_home

    cfg = config.load_config(env=env)
    check_home(Path(cfg["home"]))
    inputs.read_seed(Path(cfg["seedFile"]), today=today)
    flows = Path(cfg["cashFlowsFile"])
    if not inputs.read_cash_flows(flows, None, today) and not exists(Path(cfg["home"])):
        raise ValueError(f"{flows}: the OPENING row (the cash at the start of the record) is needed before the first sync")
    charges(cfg).total("BUY", 1.0)
    try:
        broker_secrets(env)
    except ValueError as e:  # names the variables, never a value
        return [f"{e}; sync will fail until they are set"]
    return []


def run_sync(now, log, report, force: bool = False, env: Mapping[str, str] | None = None, broker=None, md=None) -> None:  # noqa: ANN001 - datetime, Logger and the adapters' duck types
    """One daily sync of the live record (python -m portfolio sync). report: anything with lines,
    block, partial, error and quiet (services.sync.SyncReport, or an app stage's Report). broker: the read-only Angel One client
    (default: built from the secrets); md: an open market data store (default: opened read-only here and closed after)."""
    from argparse import Namespace

    from portfolio.adapters.angelone import AngelOne
    from portfolio.adapters.marketdata import StoreActions, open_market, reading
    from portfolio.credentials import broker_secrets
    from portfolio.services.sync import sync
    from portfolio.store.sqlite import SqliteStore

    cfg = config.load_config(env=env)
    model = charges(cfg)
    broker = broker or _Lazy(lambda: AngelOne(cfg, broker_secrets(env), log))  # secrets read only when the sync logs in
    with reading(), (nullcontext(md) if md is not None else open_market()) as market, SqliteStore.open(Path(cfg["home"])) as store:
        sync(cfg, now, log, report, Namespace(force=force), broker, StoreActions(market), store, model)


class _Lazy:
    """An object built on its first use (an attribute read): the broker, so a day with nothing to sync needs no secrets."""

    def __init__(self, make: Callable[[], object]):
        self._make, self._obj = make, None

    def __getattr__(self, name: str):  # noqa: ANN204 - whatever the built object's attribute is
        if self._obj is None:
            self._obj = self._make()
        return getattr(self._obj, name)


def action_grace_days(env: Mapping[str, str] | None = None) -> int:
    """The configured actionGraceDays: how long a split or bonus may take to reach the broker or the store (ADR 0009)."""
    return int(config.load_config(env=env)["actionGraceDays"])


def check_cash_flows(today: str) -> None:
    """Read the configured cash-flow file as the sync reads it (no record needed); ValueError naming what is wrong."""
    from portfolio.services import inputs

    inputs.read_cash_flows(Path(config.load_config()["cashFlowsFile"]), None, today)


def exists(home: Path | None = None) -> bool:
    """Whether the record at home (default: the configured home) has been created."""
    from portfolio.store.sqlite import FILE

    home = Path(home) if home is not None else Path(config.load_config()["home"])
    return (home / FILE).exists()


def open_portfolio(name: str = "live", home: Path | None = None, readonly: bool = True, rounding: Rounding = Rounding.PER_FILL) -> Portfolio:
    """The portfolio name in the record at home (default: the configured home); rounding applies to a portfolio with no snapshot
    yet (a snapshot keeps its own)."""
    from portfolio.store.sqlite import SqliteStore  # here, so importing the API (the backtest does) loads no SQLite

    home = Path(home) if home is not None else Path(config.load_config()["home"])
    return Portfolio(name, SqliteStore.open(home, readonly=readonly), home, readonly, rounding)


def store_actions(md, name: str):  # noqa: ANN001, ANN201 - marketdata.api.MarketData; adapters.marketdata.StoreActions, imported lazily
    """What simulate reads of the market data store for the portfolio called name: its corporate actions and each day's open (the
    store's market port, portfolio.adapters.marketdata.StoreActions)."""
    from portfolio.adapters.marketdata import StoreActions

    return StoreActions(md, name)
