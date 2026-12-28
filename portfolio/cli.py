"""python -m portfolio: the record's commands. Exit codes are the repo's (portfolio.errors, a copy of app.cli; CLAUDE.md): 0 done (a partial sync too: its
lines say what is missing), 1 failed or refused (a broken record included), 2 busy (another writer holds the lock), 3 gate.
sync --scheduled (the task's own) exits 0 for busy, gate and a time before syncAfter: the task's next trigger runs it again, and
only a real failure (1) asks Task Scheduler for a restart. A sync that ran mails its lines to the mail block of mailFile (as the
app's digests), and a failure only when it is not the same as the one before.

    sync [--force] [--scheduled]   the daily sync with Angel One (read-only broker client) and the market data store
    schedule --install|--show|--remove [--at HH:MM]   the Windows Task Scheduler task that runs the sync at least once a day
    status [--json]   the last sync, the holdings of each part, cash, and whether the record verifies
    verify            walk the hash chain and replay every portfolio against its snapshots (exit 1 naming the first bad seq)
    export            rewrite the Excel copies in <home>/exports from the record
    check             config, home, seed and cash-flow files read as a sync will read them: no network, no writes
    probe             log in to Angel One and list each read endpoint's field names and types (never values); writes nothing
--check (before a command, or alone) is check.
"""

import argparse
import json
import logging
import os
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from portfolio import config
from portfolio.errors import FAILED, OK, Busy, Gate, Refused, exit_code, parser
from portfolio.files import located, read_json, write_text_atomic

IST = timezone(timedelta(hours=5, minutes=30))
LOGGED = ("sync", "export")  # the commands that write: each keeps <home>/logs/portfolio_<command>_<IST date>.log
log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    p = parser("portfolio", description="The portfolio record: sync, status, verify, export, check, probe.")
    p.add_argument("--check", action="store_true", help="check config and inputs only: no network, no writes")
    sub = p.add_subparsers(dest="command")
    s = sub.add_parser("sync", help="the daily sync with the broker and the market data store")
    s.add_argument("--force", action="store_true", help="sync again a day already synced (adds nothing twice)")
    s.add_argument("--scheduled", action="store_true", help="for the scheduled task: exit 0 when busy, not ready or before syncAfter")
    sc = sub.add_parser("schedule", help="the Windows Task Scheduler task that runs the sync daily, at start-up and at log-on")
    what = sc.add_mutually_exclusive_group(required=True)
    for action in ("install", "show", "remove"):
        what.add_argument(f"--{action}", action="store_const", const=action, dest="action")
    sc.add_argument("--at", default="16:30", help="the daily start, HH:MM IST (default 16:30, after the close)")
    st = sub.add_parser("status", help="the last sync, holdings, cash and whether the record verifies")
    st.add_argument("--json", action="store_true", help="one JSON object instead of lines")
    sub.add_parser("verify", help="check the record's hash chain and snapshots")
    sub.add_parser("export", help="rewrite the Excel copies from the record")
    sub.add_parser("check", help="config and inputs only: no network, no writes")
    sub.add_parser("probe", help="log in to Angel One and list each read endpoint's field names and types (never values); writes nothing")
    h = sub.add_parser("health", help="this layer's health for python -m health (portfolio.health): no network, no writes")
    h.add_argument("--json", action="store_true", help="the health contract's JSON report")
    h.add_argument("--ci", action="store_true", help="CI mode: no home or record, the config only")
    h.add_argument("--dry-run", action="store_true", help="also book the fixed sample's fills on an in-memory ledger")
    return p


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None, now: datetime | None = None) -> int:
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as e:  # --help is 0; a usage error printed its usage and is 1
        return OK if e.code in (None, 0) else FAILED
    command = "check" if args.check else args.command
    if command == "health":
        from portfolio import health

        doc = health.report(os.environ if env is None else env, args.ci, args.dry_run, now)
        print(json.dumps(doc) if args.json else "\n".join(health.lines(doc)))
        return health.exit_code(doc)
    if command is None:
        build_parser().print_usage(sys.stderr)
        return FAILED
    now = now or datetime.now(IST)
    root = logging.getLogger("portfolio")
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root.addHandler(console)
    root.setLevel(logging.INFO)
    handler, cfg = None, None
    try:
        cfg = config.load_config(env=env)
        if command in LOGGED:
            handler = _log_file(Path(cfg["home"]), command, now)
        return COMMANDS[command](args, cfg, env, now)
    except (Busy, Gate) as e:
        print(f"{'busy' if isinstance(e, Busy) else 'not ready'}: {e}", file=sys.stderr)
        code = OK if getattr(args, "scheduled", False) else exit_code(e)  # the scheduled task's next trigger tries again
        log.info("exit %d: %s", code, e)
        return code
    except Exception as e:  # one line on stderr; the traceback goes to the command's log (or after the line when it keeps none)
        said = _damaged(e, cfg)
        plain = said is not None or isinstance(e, (ValueError, OSError, Refused))
        print(f"error: {said or e}" if plain else f"error: {type(e).__name__}: {e}", file=sys.stderr)
        log.error("exit 1: %s", said or e, exc_info=not plain)
        if handler is None and not plain:
            import traceback

            traceback.print_exception(e, file=sys.stderr)
        return exit_code(e)
    finally:
        root.removeHandler(console)
        if handler is not None:
            root.removeHandler(handler)
            handler.close()


def _damaged(e: BaseException, cfg: dict | None) -> str | None:
    """What to say of a record file SQLite can't read (cut short, or not a database): the file, and where the backups are. None for any
    other error, a locked file included."""
    from portfolio.store.sqlite import FILE

    damage = isinstance(e, sqlite3.DatabaseError) and (getattr(e, "sqlite_errorcode", 0) & 0xFF) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
    if not damage or cfg is None:
        return None
    home = Path(cfg["home"])
    return (f"{home / FILE} is damaged ({e}). Put back the newest good file from {home / 'backups'} "
            "(doc/portfolio/guide.md, `verify` fails)")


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


def _probe(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.adapters.angelone import AngelOne, LoginFailed
    from portfolio.credentials import broker_secrets
    from portfolio.services.probe import probe

    try:
        broker = AngelOne(cfg, broker_secrets(env), log)
        broker.login()
    except LoginFailed as e:
        raise ValueError(f"probe: login failed: {e}") from None
    try:
        problems = probe(broker)
    finally:
        broker.logout()
    print("probe: ok" if not problems else f"probe: {problems} problem(s); fix the field mapping before scheduling the sync")
    return FAILED if problems else OK


def _check(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.api import check_inputs

    for note in check_inputs(now.date().isoformat(), env):
        print(f"portfolio: note: {note}")
    print("portfolio: check ok")
    return OK


def _sync(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.api import run_sync
    from portfolio.services.sync import SyncReport

    ist = now.astimezone(IST)
    if args.scheduled and ist.strftime("%H:%M") < cfg["syncAfter"]:
        print(f"portfolio sync: before {cfg['syncAfter']} IST the day's tradebook is not final; the evening's trigger syncs it")
        return OK
    report = SyncReport()
    try:
        run_sync(now, log, report, force=args.force, env=env)
    except (Busy, Gate):
        raise
    except Exception as e:  # the digest names it, then main reports it as every command does
        report.error = _damaged(e, cfg) or str(e) or repr(e)
        _mail(cfg, env, report, ist)
        raise
    finally:
        for line in report.lines:
            print(line)
    if report.quiet:
        print("portfolio sync: nothing to do (not a trading day, or the day is already synced; --force syncs again)")
    else:
        _mail(cfg, env, report, ist)
    print(f"portfolio sync: {report.status()}" + (f": {report.error}" if report.error else ""))
    return FAILED if report.error else OK


MAIL_STATE = "last_mail.json"  # in the home: a digest of the last mail that was sent


def _mail(cfg: dict, env, report, now: datetime) -> None:
    """The sync's lines to the mail block of cfg's mailFile, best effort (a failure here is logged, never the sync's result). A
    mail with the same status and lines as the last one sent is not sent again: the task retries every 30 minutes, and a partial
    or failed day would otherwise mail each time (market data's digest does the same)."""
    import hashlib

    from portfolio.services.mailer import send as send_mail

    state = Path(cfg["home"]) / MAIL_STATE
    lines = [*report.lines, *([f"FATAL: {report.error}"] if report.error else [])]
    digest = hashlib.sha256(json.dumps([now.date().isoformat(), report.status(), lines]).encode()).hexdigest()
    try:
        if state.is_file() and (read_json(located(state)) or {}).get("digest") == digest:
            log.info("the same status and lines as the last mail; not mailed again")
            return
        mail = (read_json(located(cfg["mailFile"])) or {}).get("mail")
        sent = send_mail(mail, f"[Portfolio] sync {report.status().upper()} {now.date().isoformat()}",
                         "\n".join([f"Run date: {now.date().isoformat()}", *lines]), os.environ if env is None else env)
        if sent:  # an unsent mail (not set, or SMTP down) leaves the state, so the next run tries again
            state.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(state, json.dumps({"digest": digest, "status": report.status(), "day": now.date().isoformat()}))
    except (OSError, ValueError) as e:  # a mailFile that does not read, or a state file that can't be written
        log.warning("the sync's mail was not sent: %r", e)


def _schedule(args, cfg: dict, env, now: datetime) -> int:
    from portfolio.services import schedule

    env = os.environ if env is None else env
    name, domain = env.get("USERNAME"), env.get("USERDOMAIN")
    python = schedule.python_cmd(config.REPO)
    xml = schedule.task_xml(python, config.REPO, args.at, user=f"{domain}\\{name}" if name and domain else name or None)
    if args.action == "install":
        if schedule.windows() and not Path(python[0]).is_file():  # a task whose Python is missing never starts, and nothing says so
            print(f"{python[0]} does not exist: run `uv sync --frozen --project portfolio` first, then install the task again",
                  file=sys.stderr)
            return FAILED
        return schedule.install(xml)
    return schedule.show(xml=xml) if args.action == "show" else schedule.remove()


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
               "estimatedSales": sorted(k for k in book.estimated if k not in book.corrected),
               "liveStrategy": None if (live := book.live_strategy()) is None else {"strategy": live[1], "version": live[2], "since": live[0]}}
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        ls = out["lastSync"]
        print(f"record {out['home']}: {out['verify']}")
        print("last sync: " + ("none yet" if ls is None else f"{ls['day']} {ls['status']} (finished {ls['finished']})"))
        ls_ = out["liveStrategy"]
        print("live strategy: " + ("none recorded yet" if ls_ is None else
                                   f"{ls_['strategy']}{' ' + ls_['version'] if ls_['version'] else ''} since {ls_['since']}"))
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
    from portfolio.services.sync import last_known_prices
    from portfolio.store.sqlite import writer_lock

    today = now.date().isoformat()
    with writer_lock(Path(cfg["home"])), reading(), open_portfolio("live", Path(cfg["home"]), readonly=True) as p, open_market() as md:
        writeoffs = frozenset(e.key for e in p.events() if e.kind == "WriteOff")
        market = StoreActions(md)
        prices = last_known_prices(Path(cfg["home"]) / "snapshots", market.symbols())  # what the store does not hold: Angel One's price
        paths = exports.refresh(Path(cfg["home"]), p.book(), market, today, writeoffs, prices)
    print("written: " + ", ".join(str(x) for x in paths))
    return OK


COMMANDS = {"check": _check, "sync": _sync, "status": _status, "verify": _verify, "export": _export, "schedule": _schedule,
            "probe": _probe}
