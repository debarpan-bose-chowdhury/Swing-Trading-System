"""python -m portfolio: the record's commands. Exit codes are the repo's (app.cli, CLAUDE.md): 0 done (a partial sync too: its
lines say what is missing), 1 failed or refused (a broken record included), 2 busy (another writer holds the lock), 3 gate.

    sync [--force]    the daily sync with Angel One (read-only broker client) and the market data store
    status [--json]   the last sync, the holdings of each part, cash, and whether the record verifies
    verify            walk the hash chain and replay every portfolio against its snapshots (exit 1 naming the first bad seq)
    export            rewrite the Excel copies in <home>/exports from the record
    check             config, home, seed and cash-flow files read as a sync will read them: no network, no writes
--check (before a command, or alone) is check.
"""

import argparse
import json
import logging
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.cli import FAILED, OK, Busy, Gate, Refused, exit_code, parser
from app.fileio import read_json
from portfolio import config
from portfolio.services import inputs

IST = timezone(timedelta(hours=5, minutes=30))
LOGGED = ("sync", "export")  # the commands that write: each keeps <home>/logs/portfolio_<command>_<IST date>.log
log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    p = parser("portfolio", description="The portfolio record: sync, status, verify, export, check.")
    p.add_argument("--check", action="store_true", help="check config and inputs only: no network, no writes")
    sub = p.add_subparsers(dest="command")
    s = sub.add_parser("sync", help="the daily sync with the broker and the market data store")
    s.add_argument("--force", action="store_true", help="sync again a day already synced (adds nothing twice)")
    st = sub.add_parser("status", help="the last sync, holdings, cash and whether the record verifies")
    st.add_argument("--json", action="store_true", help="one JSON object instead of lines")
    sub.add_parser("verify", help="check the record's hash chain and snapshots")
    sub.add_parser("export", help="rewrite the Excel copies from the record")
    sub.add_parser("check", help="config and inputs only: no network, no writes")
    return p


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None, now: datetime | None = None) -> int:
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as e:  # --help is 0; a usage error printed its usage and is 1
        return OK if e.code in (None, 0) else FAILED
    command = "check" if args.check else args.command
    if command is None:
        build_parser().print_usage(sys.stderr)
        return FAILED
    now = now or datetime.now(IST)
    root = logging.getLogger("portfolio")
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root.addHandler(console)
    root.setLevel(logging.INFO)
    handler = None
    try:
        cfg = config.load_config(env=env)
        if command in LOGGED:
            handler = _log_file(Path(cfg["home"]), command, now)
        return COMMANDS[command](args, cfg, env, now)
    except (Busy, Gate) as e:
        print(f"{'busy' if isinstance(e, Busy) else 'not ready'}: {e}", file=sys.stderr)
        log.info("exit %d: %s", exit_code(e), e)
        return exit_code(e)
    except Exception as e:  # one line on stderr; the traceback goes to the command's log (or after the line when it keeps none)
        plain = isinstance(e, (ValueError, OSError, Refused))
        print(f"error: {e}" if plain else f"error: {type(e).__name__}: {e}", file=sys.stderr)
        log.error("exit 1: %s", e, exc_info=not plain)
        if handler is None and not plain:
            import traceback

            traceback.print_exception(e, file=sys.stderr)
        return exit_code(e)
    finally:
        root.removeHandler(console)
        if handler is not None:
            root.removeHandler(handler)
            handler.close()


def _log_file(home: Path, command: str, now: datetime) -> logging.Handler | None:
    """A file handler for <home>/logs/portfolio_<command>_<IST date>.log, or None when the home is refused or can't be written."""
    from portfolio.store.sqlite import check_home

    try:
        folder = check_home(home) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(folder / f"portfolio_{command}_{now.astimezone(IST).date().isoformat()}.log", encoding="utf-8")
    except (ValueError, OSError):
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger("portfolio").addHandler(handler)
    return handler


def _check(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.store.sqlite import check_home

    today = now.date().isoformat()
    check_home(Path(cfg["home"]))
    inputs.read_seed(Path(cfg["seedFile"]), today=today)
    inputs.read_cash_flows(Path(cfg["cashFlowsFile"]), {}, today)
    from portfolio.adapters.marketdata import broker_secrets

    _charges(cfg).total("BUY", 1.0)
    try:
        broker_secrets(env)
    except ValueError as e:  # names the variables, never a value; check passes: only sync needs them
        print(f"portfolio: note: {e}; sync will fail until they are set")
    print("portfolio: check ok")
    return OK


def _charges(cfg: dict):  # noqa: ANN202 the adapter's AppCharges, imported here so check and sync share one validation
    from portfolio.adapters.app_costs import AppCharges

    costs = read_json(Path(cfg["costsFile"]))
    if not isinstance(costs, dict) or not isinstance(costs.get("costs"), dict):
        raise ValueError(f"{cfg['costsFile']}: no costs block")
    return AppCharges(costs["costs"])


def _sync(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.adapters.angelone import AngelOne
    from portfolio.adapters.marketdata import StoreActions, broker_secrets, open_market, reading
    from portfolio.services.sync import SyncReport, sync
    from portfolio.store.sqlite import SqliteStore

    charges = _charges(cfg)
    broker = AngelOne(cfg, broker_secrets(env), log)
    report = SyncReport()
    with reading(), open_market() as md, SqliteStore.open(Path(cfg["home"])) as store:
        try:
            sync(cfg, now, log, report, args, broker, StoreActions(md), store, charges)
        finally:
            for line in report.lines:
                print(line)
    if report.quiet:
        print("portfolio sync: nothing to do (not a trading day, or the day is already synced; --force syncs again)")
    print(f"portfolio sync: {report.status()}" + (f": {report.error}" if report.error else ""))
    return FAILED if report.error else OK


def _status(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.api import open_portfolio

    try:
        p = open_portfolio("live", Path(cfg["home"]), readonly=True)
    except ValueError as e:
        if "no portfolio record" not in str(e):
            raise
        print(json.dumps({"record": None}) if args.json else str(e))
        return OK
    with p:
        last = p.last_sync()
        book, checked = p.book(), p.store.verify()
        out = {"home": cfg["home"], "verified": checked.ok, "verify": str(checked),
               "lastSync": None if last is None else {"day": last.summary.get("day"), "status": last.status, "finished": last.finished,
                                                      "heldBack": last.summary.get("heldBack", [])},
               "cash": book.cash, "strategy": {t: q.qty for t, q in sorted(book.positions("strategy").items())},
               "own": {t: q.qty for t, q in sorted(book.positions("own").items())},
               "estimatedSales": sorted(k for k in book.estimated if k not in book.corrected)}
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        ls = out["lastSync"]
        print(f"record {out['home']}: {out['verify']}")
        print("last sync: " + ("none yet" if ls is None else f"{ls['day']} {ls['status']} (finished {ls['finished']})"))
        print(f"cash {out['cash']:.2f}; strategy {len(out['strategy'])} holding(s), own {len(out['own'])}")
        if out["estimatedSales"]:
            print("ESTIMATED sales awaiting correction: " + ", ".join(out["estimatedSales"]))
    return OK if checked.ok else FAILED


def _verify(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.store.sqlite import SqliteStore

    with SqliteStore.open(Path(cfg["home"]), readonly=True) as store:
        result = store.verify()
    print(result, file=sys.stdout if result.ok else sys.stderr)
    return OK if result.ok else FAILED


def _export(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.adapters.marketdata import StoreActions, open_market, reading
    from portfolio.api import open_portfolio
    from portfolio.services import exports
    from portfolio.store.sqlite import writer_lock

    today = now.date().isoformat()
    with writer_lock(Path(cfg["home"])), reading(), open_portfolio("live", Path(cfg["home"]), readonly=True) as p, open_market() as md:
        book, market = p.book(), StoreActions(md)
        tickers = {t for part in ("strategy", "own") for t in book.positions(part)}
        closes = market.closes(tickers, today)
        last = {t: c for t in tickers - set(closes) if (c := market.close_on(t, today))}
        writeoffs = frozenset(e.key for _, e in p.store.events("live") if e.kind == "WriteOff")
        paths = exports.write_all(Path(cfg["home"]), book, p.view(today, closes, last), inputs.read_notes(Path(cfg["home"]) / "inputs" / "notes.csv"),
                                  writeoffs)
    print("written: " + ", ".join(str(x) for x in paths))
    return OK


COMMANDS = {"check": _check, "sync": _sync, "status": _status, "verify": _verify, "export": _export}
