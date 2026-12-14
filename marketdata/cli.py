"""python -m marketdata: the commands (spec 6.8-6.10).

  update [--scheduled]          bring the store up to the newest final session (the scheduled task adds --scheduled)
  backfill [--from D] [--to D]  fill history (default from config historyStart); resumable
  check                         one line, and the exit code: is the store fresh and was the last run ok?
  status [--json]               what is stored, why it is behind, the sources and their (provisional) order
  clear-refusal <source>        let the next run try a source whose login was refused (fix its credentials first)
  import-tri <csv> [--name N]   store a total return index from a niftyindices.com CSV
  verify                        the source test (Task 15)
  schedule --install|--show|--remove [--at HH:MM]   the Windows Task Scheduler task

Exit codes: 0 ok, 1 failed (or a usage error), 2 busy (another writer holds the store), 3 behind or missing (the newest final session
is not stored, the history needs a backfill, or there is no store yet). update --scheduled turns 2 and 3 into 0 (services.schedule).

update and backfill append to <home>/logs/marketdata.log (rotated, a few files of 1 MB), since Task Scheduler keeps no output of a
scheduled run: the start, the progress the run logs, its summary, the real exit code (and the 0 Task Scheduler was told instead) and
the traceback of anything uncaught. check, status and a refused command write no log and create no home. clear-refusal and import-tri
are maintenance writes: they never count as the last run, and on a home with no store they create none (exit 3: backfill first).

The environment is config.load_env(): the process environment, with the SmartAPI and SMTP secrets it leaves unset read from the
git-ignored marketdata/credentials.env (or the file MARKETDATA_CREDENTIALS names). Secret values are never printed or logged: status
says only whether they are set. check and status read the store only and load no source.
"""

import argparse
import json
import logging
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from marketdata import config
from marketdata.core.calendar import IST
from marketdata.credentials import CREDENTIALS, unset
from marketdata.errors import Busy
from marketdata.read.report import EXIT, Health, describe, health, status_lines, verdict
from marketdata.services import schedule
from marketdata.storage.duckdb_store import DB_NAME

log = logging.getLogger("marketdata.cli")
LOGGED = ("update", "backfill")  # the commands that write the run log
LOG_FILE, LOG_BYTES, LOG_BACKUPS = "marketdata.log", 1_000_000, 5
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class UsageError(Exception):
    """A bad command line: exit 1, never argparse's 2 (2 means busy here)."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(f"{self.prog}: {message}")


def run_update(cfg: dict, now: datetime, *, env: Mapping[str, str]):
    """services.update.run_update, imported on use so check and status load no provider."""
    from marketdata.services.update import run_update as update

    return update(cfg, now, env=env)


def run_backfill(cfg: dict, start: str, end: str | None, *, now: datetime, env: Mapping[str, str]):
    from marketdata.services.backfill import run_backfill as backfill

    return backfill(cfg, start, end, now=now, env=env)


def parser() -> Parser:
    p = Parser(prog="python -m marketdata", description="The market data store: update, backfill, check, status.", epilog=__doc__.split("\n\n")[2])
    p.add_argument("-v", "--verbose", action="store_true", help="log progress to stderr")
    sub = p.add_subparsers(dest="command", required=True, parser_class=Parser)
    up = sub.add_parser("update", help="bring the store up to the newest final session")
    up.add_argument("--scheduled", action="store_true", help="for the scheduled task: exit 0 when behind or busy (the next trigger catches up)")
    back = sub.add_parser("backfill", help="fill history from --from (default config historyStart) to --to (default the newest final session)")
    back.add_argument("--from", dest="start", type=_day, help="first day, YYYY-MM-DD")
    back.add_argument("--to", dest="end", type=_day, help="last day, YYYY-MM-DD")
    sub.add_parser("check", help="exit 0 when fresh and the last run was ok or partial, 3 when behind, 1 when the last run failed")
    st = sub.add_parser("status", help="what is stored, why it is behind, the sources and their order")
    st.add_argument("--json", action="store_true", help="machine-readable")
    clear = sub.add_parser("clear-refusal", help="let the next run try a source whose login was refused (fix its credentials first)")
    clear.add_argument("source", help="e.g. smartapi")
    tri = sub.add_parser("import-tri", help="store a total return index from a niftyindices.com CSV")
    tri.add_argument("csv", type=Path)
    tri.add_argument("--name", default="NIFTY 50", help="the index (default NIFTY 50)")
    sub.add_parser("verify", help="the source test: compare the sources on real data (Task 15)")
    sched = sub.add_parser("schedule", help="the Windows Task Scheduler task that runs the update daily, at start-up and at log-on")
    what = sched.add_mutually_exclusive_group(required=True)
    what.add_argument("--install", action="store_true")
    what.add_argument("--show", action="store_true")
    what.add_argument("--remove", action="store_true")
    sched.add_argument("--at", default="20:30", help="daily time, HH:MM IST (default 20:30)")
    return p


def _day(text: str) -> str:
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a day (YYYY-MM-DD): {text!r}") from None


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None, now: datetime | None = None) -> int:
    """Run one command; returns its exit code. env (default os.environ, before the credentials file) and now (aware) are for tests."""
    try:
        args = parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except UsageError as e:
        print(e, file=sys.stderr)
        return EXIT["failed"]
    except SystemExit as e:  # --help
        return int(e.code or 0)
    level = logging.INFO if args.verbose else logging.WARNING
    stderr = logging.StreamHandler()
    stderr.setLevel(level)  # the run log's INFO records reach stderr only with -v
    logging.basicConfig(level=level, format=LOG_FORMAT, handlers=[stderr])
    env = config.load_env(env)
    now = now or datetime.now(IST)
    try:
        cfg = config.load_config(env=env)
        with run_log(args, config.home(cfg, env)):
            return _command(args, cfg, env, now)
    except (ValueError, OSError) as e:  # the config, or the log folder
        print(f"error: {e}", file=sys.stderr)
        return EXIT["failed"]


def _command(args, cfg, env, now) -> int:
    try:
        return COMMANDS[args.command](args, cfg, env, now)
    except Busy as e:
        print(f"busy: {e}", file=sys.stderr)
        log.info("exit 2 (busy): %s", e)
        return EXIT["busy"]
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        log.info("exit 1 (error): %s", e)
        return EXIT["failed"]


@contextmanager
def run_log(args, home: Path) -> Iterator[None]:
    """For update and backfill: append the marketdata loggers' INFO records to <home>/logs/marketdata.log while the command runs, and
    the traceback of an exception it lets out (re-raised). Not for a home inside the repository (the store refuses it)."""
    if args.command not in LOGGED or ((config.REPO / ".git").exists() and home.resolve().is_relative_to(config.REPO.resolve())):
        yield
        return
    (home / "logs").mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(home / "logs" / LOG_FILE, maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.setLevel(logging.INFO)
    top = logging.getLogger("marketdata")
    level = top.level
    top.addHandler(handler)
    top.setLevel(logging.INFO)
    try:
        log.info("%s: started (store in %s)", _invocation(args), home)
        yield
    except Exception:
        # to the file only: the interpreter prints the traceback to stderr itself
        handler.handle(log.makeRecord(log.name, logging.ERROR, __file__, 0, "uncaught exception: exit 1", None, sys.exc_info()))
        raise
    finally:
        top.removeHandler(handler)
        top.setLevel(level)
        handler.close()


def _invocation(args) -> str:
    words = [args.command]
    if getattr(args, "scheduled", False):
        words.append("--scheduled")
    words += [f"{flag} {value}" for flag, value in (("--from", getattr(args, "start", None)), ("--to", getattr(args, "end", None))) if value]
    return " ".join(words)


def _finish(result, scheduled: bool = False) -> int:
    """Print and log the run's summary; log its exit code. Scheduled, behind and busy are reported as 0: not a failure a restart can
    fix, the next trigger catches up (services.schedule)."""
    print(result.summary)
    code = result.exit_code
    told = EXIT["ok"] if scheduled and code in (EXIT["busy"], EXIT["behind"]) else code
    log.info("%s", result.summary)
    log.info("exit %d (%s)%s", code, result.status, f", reported to Task Scheduler as {told}" if told != code else "")
    return told


def _update(args, cfg, env, now) -> int:
    return _finish(run_update(cfg, now, env=env), args.scheduled)


def _backfill(args, cfg, env, now) -> int:
    return _finish(run_backfill(cfg, args.start or cfg["historyStart"], args.end, now=now, env=env))


def _no_store(cfg: dict, env: Mapping[str, str]) -> bool:
    """A maintenance command on a home with no store: say a backfill comes first (the Missing line) and create none."""
    found = Health(config.home(cfg, env), cfg, None)
    if (found.home / DB_NAME).exists():
        return False
    print("\n".join(verdict(found)[1]), file=sys.stderr)
    return True


def _check(args, cfg, env, now) -> int:
    found = health(cfg, env, now)
    code, lines = verdict(found)
    print("\n".join(lines))
    return code


def _status(args, cfg, env, now) -> int:
    found = health(cfg, env, now)
    code, lines = verdict(found)
    creds = [n for n in CREDENTIALS if unset(env.get(n))]
    if args.json:
        print(json.dumps(describe(found, code, creds), indent=2, default=str))
    else:
        print("\n".join(_status_text(found, lines, creds)))
    return code


def _status_text(found, verdict_lines: list[str], missing_creds: list[str]) -> list[str]:
    creds = "set" if not missing_creds else f"not all set ({', '.join(missing_creds)}): fill {config.CREDENTIALS_FILE} or set MARKETDATA_CREDENTIALS"
    return status_lines(found, verdict_lines, f"SmartAPI credentials: {creds}")


def _clear_refusal(args, cfg, env, now) -> int:
    if args.source not in config.SOURCE_NAMES:
        print(f"unknown source {args.source!r} (one of {', '.join(config.SOURCE_NAMES)})", file=sys.stderr)
        return EXIT["failed"]
    if _no_store(cfg, env):
        return EXIT["behind"]
    from marketdata.services.update import clear_refusal, open_store

    store = open_store(cfg, env)
    try:
        cleared = clear_refusal(store, args.source)
    finally:
        store.close()
    if cleared:
        print(f"{args.source}: login refusal cleared; the next run tries it again")
    else:
        print(f"{args.source}: no login refusal stands; nothing to clear")
    return EXIT["ok"]


def _import_tri(args, cfg, env, now) -> int:
    from marketdata.providers.niftyindices import import_tri_csv
    from marketdata.services.run import next_run_id
    from marketdata.services.update import open_store

    if _no_store(cfg, env):
        return EXIT["behind"]
    df = import_tri_csv(args.csv, args.name)
    store = open_store(cfg, env)
    try:
        with store.hold(), store.write(None, next_run_id(store), kind="maintenance") as w:
            w.upsert_tri(df, source="niftyindices_csv")
    finally:
        store.close()
    print(f"{args.name}: stored {len(df)} value(s), {df.date.min()} .. {df.date.max()}, from {args.csv}")
    return EXIT["ok"]


def _verify(args, cfg, env, now) -> int:
    """The hook Task 15 fills with the source test."""
    print("verify is not built yet (Task 15): it will compare the sources on real data so you can choose their order.", file=sys.stderr)
    return EXIT["failed"]


def _schedule(args, cfg, env, now) -> int:
    xml = schedule.task_xml(schedule.python_cmd(config.REPO), config.REPO, args.at, user=_user(env))
    if args.install:
        return schedule.install(xml)
    if args.show:
        return schedule.show(xml=xml)
    return schedule.remove()


def _user(env: Mapping[str, str]) -> str | None:
    name, domain = env.get("USERNAME"), env.get("USERDOMAIN")
    return f"{domain}\\{name}" if name and domain else name or None


COMMANDS = {
    "update": _update,
    "backfill": _backfill,
    "check": _check,
    "status": _status,
    "clear-refusal": _clear_refusal,
    "import-tri": _import_tri,
    "verify": _verify,
    "schedule": _schedule,
}
