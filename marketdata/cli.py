"""python -m marketdata: the commands (doc/marketdata/guide.md says how to run them).

  update [--scheduled]          bring the store up to the newest final session (the scheduled task adds --scheduled)
  backfill [--from D] [--to D]  fill history (default from config historyStart); resumable
  check                         one line, and the exit code: is the store fresh and was the last run ok?
  status [--json]               what is stored, why it is behind, the sources and their (provisional) order
  clear-refusal <source>        let the next run try a source whose login was refused (fix its credentials first)
  import-tri <csv> [--name N]   store a total return index from a niftyindices.com CSV
  recheck-actions [--apply]     check the stored splits against NSE's list and the news, find missed demergers and doubled actions;
                                changes nothing without --apply
  add-action SYMBOL DAY KIND [SIZE] [--confirm]   store a split, bonus, dividend or demerger no source gave (--confirm: one the stored
                                prices don't show)
  verify [--sources A,B] [--years N] [--limit N] [--stress]   the source test: writes <home>/verify/<time>/summary.md and data; holds
                                the writer lock (busy, exit 2, while an update or backfill runs)
  schedule --install|--show|--remove [--at HH:MM]   the Windows Task Scheduler task

Exit codes: 0 ok, 1 failed (or a usage error), 2 busy (another writer holds the store), 3 behind or missing (the newest final session
is not stored, the history needs a backfill, or there is no store yet). update --scheduled turns 2 and 3 into 0 (services.schedule).

update, backfill, verify, import-tri, clear-refusal, recheck-actions and add-action append to
<home>/logs/marketdata_<command>_<IST date>.log (marketdata.runlog), since Task Scheduler keeps no output of a scheduled run: the
start, the progress the run logs, its summary, the real exit code (and the 0 Task Scheduler was told instead), the traceback of
anything that failed and a config or credentials file that failed to load. The console gets one line per record and per error.
check, status, schedule and a refused command write no log and create no home; for them (and for a run whose log can't be opened)
the traceback of an unexpected error follows its one line on stderr, so it is never lost. clear-refusal, import-tri, recheck-actions
and add-action are maintenance writes: they never count as the last run, and on a home with no store they create none and log
nothing (exit 3: backfill first).

The environment is config.load_env(): the process environment, with the SmartAPI and SMTP secrets it leaves unset read from the
git-ignored marketdata/credentials.env (or the file MARKETDATA_CREDENTIALS names). Secret values are never printed or logged: status
says only whether they are set. check and status read the store only and load no source.
"""

import argparse
import json
import logging
import os
import sys
import traceback
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from marketdata import config
from marketdata.core.calendar import IST
from marketdata.credentials import CREDENTIALS, unset
from marketdata.errors import BUSY, FAILED, GATE, OK, Busy
from marketdata.read.report import Health, describe, health, status_lines, verdict
from marketdata.runlog import LOGGED, console, load_failed, run_log
from marketdata.services import schedule
from marketdata.storage.duckdb_store import DB_NAME

if TYPE_CHECKING:
    from marketdata.services.run import RunResult

log = logging.getLogger("marketdata.cli")
RUNS = ("update", "backfill")  # _finish logs their exit line, with the run's status


class UsageError(Exception):
    """A bad command line: exit 1, never argparse's 2 (2 means busy here)."""


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)  # a cut or misspelt option (--forc) is refused, never guessed

    def error(self, message: str) -> NoReturn:
        """A usage error: raised as UsageError (exit 1), never argparse's exit 2."""
        raise UsageError(f"{self.prog}: {message}")


def run_update(cfg: dict, now: datetime, *, env: Mapping[str, str]) -> "RunResult":
    """services.update.run_update, imported on use so check and status load no provider."""
    from marketdata.services.update import run_update as update

    return update(cfg, now, env=env)


def run_backfill(cfg: dict, start: str, end: str | None, *, now: datetime, env: Mapping[str, str]) -> "RunResult":
    """services.backfill.run_backfill, imported on use."""
    from marketdata.services.backfill import run_backfill as backfill

    return backfill(cfg, start, end, now=now, env=env)


def run_compare(cfg: dict, sources: list[str] | None, years: int, limit: int | None, stress: bool, *, env: Mapping[str, str],
                now: datetime) -> Path:
    """services.compare.run_compare (the source test), imported on use."""
    from marketdata.services.compare import run_compare as verify

    return verify(cfg, sources, years, limit, stress, env=env, now=now)


def parser() -> Parser:
    p = Parser(prog="python -m marketdata", description="The market data store: update, backfill, check, status.", epilog=__doc__.split("\n\n")[2])
    p.add_argument("-v", "--verbose", action="store_true", help="log progress to the console (stdout; stderr for check and status)")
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
    re = sub.add_parser("recheck-actions", help="check the stored splits against NSE's list and the news (a dry run without --apply)")
    re.add_argument("--apply", action="store_true", help="write the changes it lists")
    add = sub.add_parser("add-action", help="store a corporate action no source gave")
    add.add_argument("symbol")
    add.add_argument("day", type=_day, help="the ex-date, YYYY-MM-DD")
    add.add_argument("kind", choices=("split", "bonus", "dividend", "demerger"))
    add.add_argument("size", type=float, nargs="?", help="new shares for each old one, Rs a share, or a demerger's price ratio (left out: measured)")
    add.add_argument("--confirm", action="store_true", help="store a split, bonus or demerger that the stored prices don't show")
    ver = sub.add_parser("verify", help="the source test: compare the sources on real data and suggest their order (config is not changed)")
    ver.add_argument("--sources", help="comma-separated (default: every source config names for dailyBars, indexBars and corporateActions)")
    ver.add_argument("--years", type=_count, default=2, help="the window before the newest final session (default 2)")
    ver.add_argument("--limit", type=_count, help="only the first N stocks of the list")
    ver.add_argument("--stress", action="store_true", help="also step each source's call rate up to its declared limit")
    h = sub.add_parser("health", help="this layer's health for python -m health (marketdata.health): reads the store only, no source called")
    h.add_argument("--json", action="store_true", help="the health contract's JSON report")
    h.add_argument("--ci", action="store_true", help="CI mode: no home, the config only")
    h.add_argument("--dry-run", action="store_true", help="also take the fixed sample through a fresh store in a temporary folder")
    sched = sub.add_parser("schedule", help="the Windows Task Scheduler task that runs the update daily, at start-up and at log-on")
    what = sched.add_mutually_exclusive_group(required=True)
    what.add_argument("--install", action="store_true")
    what.add_argument("--show", action="store_true")
    what.add_argument("--remove", action="store_true")
    sched.add_argument("--at", default="20:30", help="daily time, HH:MM IST (default 20:30)")
    return p


def _count(text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"not a whole number >= 1: {text}")
    return int(text)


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
        return FAILED
    except SystemExit as e:  # --help
        return OK if e.code in (None, 0) else FAILED
    if args.command == "health":  # its own verdict for every failure, the config's included: never the usual error line alone
        return _health(args, os.environ if env is None else env, now or datetime.now(IST))
    with console(args.command, args.verbose):  # one line a record; the INFO records only with -v
        return _main(args, os.environ if env is None else env, now or datetime.now(IST))


def _health(args: argparse.Namespace, given: Mapping[str, str], now: datetime) -> int:
    from marketdata import health

    try:
        env = config.load_env(given)
        cfg = config.load_config(env=env)
    except Exception as e:  # noqa: BLE001 - a config that does not read is the report's failed check
        print(f"error: {_one_line(e)}", file=sys.stderr)
        env, cfg = given, None
    doc = health.report(cfg, env, args.ci, args.dry_run, now)
    print(json.dumps(doc) if args.json else "\n".join(health.lines(doc)))
    return health.exit_code(doc)


def _main(args: argparse.Namespace, given: Mapping[str, str], now: datetime) -> int:
    try:
        env = config.load_env(given)
        cfg = config.load_config(env=env)
    except Exception as e:  # logged where the store's home is when config doesn't move it (paths.home isn't known yet)
        load_failed(args, config.home({}, given), now, e)
        print(f"error: {_one_line(e)}", file=sys.stderr)
        return FAILED
    if args.command == "backfill":  # before the log: a refused range makes no home
        from marketdata.services.backfill import check_range

        try:
            check_range(args.start or cfg["historyStart"], args.end, now)
        except ValueError as e:
            print(f"error: {_one_line(e)}", file=sys.stderr)
            return FAILED
    with run_log(args, config.home(cfg, env), now) as handler:
        return _command(args, cfg, env, now, logged=handler is not None)


def _flat(e: BaseException) -> str:
    """An error's message on one line: DuckDB's, for one, span several."""
    return " ".join(str(e).split())


def _one_line(e: BaseException) -> str:
    """An error as the console's one line: its message, with the exception's name unless it is a ValueError or an OSError (whose
    messages name the file or value at fault)."""
    return _flat(e) if isinstance(e, (ValueError, OSError)) else f"{type(e).__name__}: {_flat(e)}"


def _command(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime, *, logged: bool) -> int:
    """The command's exit code; an error is one line on stderr. The traceback of an unexpected one goes to the command's log, or,
    when it has none (logged false: schedule, check, status, or a log that couldn't be opened), to stderr after that line."""
    try:
        code = COMMANDS[args.command](args, cfg, env, now)
    except Busy as e:
        print(f"busy: {_flat(e)}", file=sys.stderr)
        log.info("exit 2 (busy): %s", _flat(e))
        return BUSY
    except (ValueError, OSError) as e:
        print(f"error: {_one_line(e)}", file=sys.stderr)
        log.info("exit 1 (error): %s", _one_line(e))
        return FAILED
    except Exception as e:
        print(f"error: {_one_line(e)}", file=sys.stderr)
        log.info("exit 1 (uncaught %s): %s", type(e).__name__, _flat(e), exc_info=True)
        if not logged:
            traceback.print_exception(e, file=sys.stderr)
        return FAILED
    if args.command in LOGGED and args.command not in RUNS:
        log.info("exit %d", code)
    return code


def _finish(result: "RunResult", scheduled: bool = False) -> int:
    """Print the run's summary (and log it for a busy run: the services log every other summary themselves); log its exit code.
    Scheduled, behind and busy are reported as 0: not a failure a restart can fix, the next trigger catches up (services.schedule)."""
    print(result.summary)
    code = result.exit_code
    told = OK if scheduled and code in (BUSY, GATE) else code
    if result.status == "busy":
        log.info("%s", result.summary)
    log.info("exit %d (%s)%s", code, result.status, f", reported to Task Scheduler as {told}" if told != code else "")
    return told


def _update(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    from marketdata.services.update import up_to_date

    if args.scheduled and (day := up_to_date(cfg, env, now)):
        print(f"Market data: {day} was already updated without an error; nothing to do.")
        log.info("exit 0 (ok): %s was already updated without an error; nothing to do", day)
        return OK
    return _finish(run_update(cfg, now, env=env), args.scheduled)


def _backfill(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    return _finish(run_backfill(cfg, args.start or cfg["historyStart"], args.end, now=now, env=env))


def _no_store(cfg: dict, env: Mapping[str, str]) -> bool:
    """A maintenance command on a home with no store: say a backfill comes first (the Missing line) and create none."""
    found = Health(config.home(cfg, env), cfg, None)
    if (found.home / DB_NAME).exists():
        return False
    print("\n".join(verdict(found)[1]), file=sys.stderr)
    return True


def _check(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    found = health(cfg, env, now)
    code, lines = verdict(found)
    print("\n".join(lines))
    return code


def _status(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    found = health(cfg, env, now)
    code, lines = verdict(found)
    creds = [n for n in CREDENTIALS if unset(env.get(n))]
    if args.json:
        print(json.dumps(describe(found, code, creds), indent=2, default=str))
    else:
        print("\n".join(_status_text(found, lines, creds, Path(env.get("MARKETDATA_CREDENTIALS") or config.CREDENTIALS_FILE))))
    return code


def _status_text(found: Health, verdict_lines: list[str], missing_creds: list[str], creds_file: Path) -> list[str]:
    """creds_file: the credentials file load_env read (MARKETDATA_CREDENTIALS, else the packaged default)."""
    creds = "set" if not missing_creds else f"not all set ({', '.join(missing_creds)}): fill {creds_file}"
    return status_lines(found, verdict_lines, f"SmartAPI credentials: {creds}")


def _clear_refusal(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    if args.source not in config.SOURCE_NAMES:
        print(f"unknown source {args.source!r} (one of {', '.join(config.SOURCE_NAMES)})", file=sys.stderr)
        return FAILED
    if _no_store(cfg, env):
        return GATE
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
    return OK


def _import_tri(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    from marketdata.providers.niftyindices import import_tri_csv
    from marketdata.services.run import next_run_id
    from marketdata.services.tri_file import check_tri
    from marketdata.services.update import open_store

    if _no_store(cfg, env):
        return GATE
    df = import_tri_csv(args.csv, args.name)
    store = open_store(cfg, env)
    try:
        check_tri(store, df, args.csv, now.astimezone(IST).date().isoformat())
        with store.hold(), store.write(None, next_run_id(store), kind="maintenance") as w:
            w.upsert_tri(df, source="niftyindices_csv")
    finally:
        store.close()
    print(f"{args.name}: stored {len(df)} value(s), {df.date.min()} .. {df.date.max()}, from {args.csv}")
    return OK


def _recheck(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    from marketdata.services.recheck import run_recheck

    if _no_store(cfg, env):
        return GATE
    found = run_recheck(cfg, env, now, apply=args.apply)
    done = "written" if args.apply else "nothing written (add --apply)"
    later = f"; {len(found.unchecked)} kept unchecked (the news did not answer: run it again later)" if found.unchecked else ""
    print("\n".join([*found.lines, *found.unchecked, f"recheck-actions: {len(found.drops)} to drop, {len(found.adds)} to add; {done}{later}"]))
    return OK


def _add_action(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    from marketdata.services.recheck import add_action

    if _no_store(cfg, env):
        return GATE
    a = add_action(cfg, env, args.symbol.upper(), args.day, args.kind, args.size, confirmed=args.confirm)
    print(f"stored {a.symbol} {a.ex_date} {a.kind} {a.ratio if a.amount is None else a.amount:g}")
    return OK


def _verify(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
    """The source test; a bad source name or number is a ValueError, exit 1; another writer holding the store is Busy, exit 2."""
    sources = None if args.sources is None else [s.strip() for s in args.sources.split(",") if s.strip()]
    out = run_compare(cfg, sources, args.years, args.limit, args.stress, env=env, now=now)
    print(f"verify: wrote {out}; read {out / 'summary.md'} (its last section suggests a source order; config is not changed)")
    return OK


def _schedule(args: argparse.Namespace, cfg: dict, env: Mapping[str, str], now: datetime) -> int:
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
    "recheck-actions": _recheck,
    "add-action": _add_action,
    "verify": _verify,
    "schedule": _schedule,
}
