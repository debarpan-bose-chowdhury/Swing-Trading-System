"""The HPO command line, run from the repo root with `uv run --project hpo python -m hpo.run ...`:

  --check STUDY   build everything a run needs (the study, its engine's setup: for the swing engine its narrowed space, the
                  overlay checks, the in-sample span and the TRI's cover) and print the span, the holdout start, the
                  strategy's lifetime tries and the study's tries; reads configs and the index, writes nothing
  run STUDY       start a study (refused when its store already holds tries), then gate it
  resume STUDY    carry a stopped or crashed study on, or extend it to more tries, then gate it
  gate STUDY      judge the study again without searching (only plateau runs it doesn't hold yet are run)
  report STUDY    rebuild the report from the store, running nothing
  seed-ledger     add the designs already run by hand, with every registered engine, to the lifetime ledger (idempotent;
                  reads configs only)

STUDY is a study file's path or the name of one in hpo/studies/. The study file's "engine" names the backtest engine that
runs it (default swing, the engine of backtest/run.py); hpo/engines.py lists the engines and imports only the one a study
names. A study keeps its store, report and candidate in <data-dir>/<study name>/ (default hpo/data); --ledger is the
lifetime try ledger (default hpo/tries.json; a study counted in any other ledger yields no candidate). Exit codes: 0 ok,
1 failed, refused or stopped, 2 busy (another run holds the study's lock or the ledger's), 3 gate not met. A refusal is
one line on stderr. A busy study is reported as busy before anything else about its store is judged.

A study's store records what its tries were scored under (the in-sample span, the caps, the study file's strategy, overlays,
params with their narrowing, goal, sampler, seed and engine, the ledger's resolved path, and the engine's fingerprint of
the configs, data and code it runs on: for the swing engine backtest.json with the overlays' contents and the app's risk
and analyst configs with the overlays applied, without paths and notes, and the in-sample data, dividends and TRI, the
engine's version and the strategy's version); resume, gate and report refuse a store whose study changed, naming what
changed. Only tries and workers may change on resume. A resume with another worker count is accepted but is
not bit-identical to a straight run: each batch asks the sampler for `workers` points from the tries finished before it,
so other workers move the batch boundaries and the sampler sees another history.

run, resume, gate and report write report.json and report.html and, when the gate passes, candidate.json (an overlay
holding what the best try's settings change, stacked after the study's overlays) and print the engine's command that opens
the holdout with it (none for an engine without a holdout); any other result removes an old candidate.json, so the file is
there only while the last gate passed. They write these while they still hold the study's lock. The HPO engine never opens
or pins the holdout: the printed command is for Deba to run. A study file, overlay, data dir or ledger path holding a
double quote or % is refused, since the printed commands could not quote it (cmd expands %VAR% inside quotes).

Ctrl-C: the first sets the runner's stop event, so the study stops once the running tries are recorded (a stop during the
last search batch still gates what finished); a second stops now: a try running in this process is dropped, a worker pool
still lets its running tries finish, and the dropped tries run again with the same settings on resume. A Ctrl-C outside
the search (while the setup is built or the report written) stops at once with one line and the resume command.

The study lock (hpo.core.store.exclusive_lock) takes over a lock whose process is gone. Two runs of one study started at
the same moment after a crash can both read the same dead process id: each removes the stale lock and creates its own, and
the later removal can delete the earlier run's new lock, so both go on. They then append to the same trials.jsonl: a try
can be asked twice under one number (the later event wins its record) and both write the same returns files. The ledger
counts distinct keys, so a try run twice still counts once; if the same race hits the ledger's lock, a key one run added
can be lost from the file, and that run stops at its next ledger read ("tries ledger shrank"). Stop one of the runs and
start the study again under a new name; the race needs two starts within the same few milliseconds."""

import argparse
import contextlib
import json
import signal
import sys
import threading
from collections.abc import Iterator
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

from hpo.core import report
from hpo.core.files import write_text_atomic
from hpo.core.runner import Outcome, StudyNotStarted, StudyStarted, gate_study, run_study
from hpo.core.store import Busy, TrialStore
from hpo.core.study import StudyError, StudySpec, load_study
from hpo.core.tries import TryLedger, read_counts
from hpo.engines import DEFAULT, ENGINES, Engine, Setup, load_engine, shell_arg

DATA_DIR = "hpo/data"
LEDGER = "hpo/tries.json"
STUDIES = Path("hpo/studies")
COMMANDS = ("run", "resume", "gate", "report", "seed-ledger")
ME = "uv run --project hpo python -m hpo.run"


def _day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


class _Refused(Exception):
    """A command refused as asked (exit 1, the message alone)."""


class _Done(Exception):
    """The parser finished the command itself (--help): exit with this code."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _Refused(f"{message} (see --help)")

    def exit(self, status=0, message=None):
        if message:
            print(message, file=sys.stderr, end="")
        raise _Done(status)


def _parser() -> argparse.ArgumentParser:
    p = _Parser(prog="python -m hpo.run", description="\n\n".join(__doc__.split("\n\n")[:2]), formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", metavar="STUDY", help="dry run: build everything a run needs and print the span; writes nothing")
    p.add_argument("command", nargs="?", choices=COMMANDS)
    p.add_argument("study", nargs="?", metavar="STUDY", help="a study file's path, or the name of one in hpo/studies/")
    p.add_argument("--data-dir", default=DATA_DIR, help=f"where each study keeps its store, report and candidate (default {DATA_DIR})")
    p.add_argument("--ledger", default=LEDGER, help=f"the lifetime try ledger (default {LEDGER})")
    return p


@dataclass
class _Context:
    args: argparse.Namespace
    spec: StudySpec
    engine: Engine
    setup: Setup
    folder: Path

    def again(self, command: str) -> str:
        return _again(self.args, command)

    def ledger(self) -> TryLedger:
        return TryLedger(Path(self.args.ledger))

    def side_ledger(self) -> str | None:
        """The ledger's path when it is not the lifetime ledger (hpo/tries.json): its tries don't count for the strategy's
        lifetime, so the study yields no candidate and no holdout command. None for the lifetime ledger."""
        return None if Path(self.args.ledger).resolve() == Path(LEDGER).resolve() else Path(self.args.ledger).as_posix()

    def warn_side_ledger(self, out=None) -> None:
        """On a side ledger, one warning line on out (default stderr)."""
        if self.side_ledger() is not None:
            print(f"warning: {self.side_ledger()} is not the lifetime ledger {LEDGER}, so its tries aren't the strategy's lifetime "
                  "count and the study yields no candidate", file=out or sys.stderr)

    def ports(self) -> dict:
        return {"tunable": self.setup.tunable, "guard": self.setup.guard, "make_evaluator": self.setup.factory, "start": self.setup.start,
                "folder": self.folder, "ledger": self.ledger(), "fingerprint": self.setup.fingerprint}


def _again(args: argparse.Namespace, command: str) -> str:
    """The command line that runs `command` on the study with the same options."""
    options = "".join(f" --{name.replace('_', '-')} {shell_arg(value)}" for name, value, default in
                      (("data_dir", args.data_dir, DATA_DIR), ("ledger", args.ledger, LEDGER)) if value != default)
    return f"{ME} {command} {shell_arg(args.study)}{options}"


def _study_path(study: str) -> Path:
    path = Path(study)
    return path if path.suffix == ".json" or len(path.parts) > 1 else STUDIES / f"{study}.json"


def _study(args: argparse.Namespace) -> tuple[StudySpec, Engine]:
    """The study (its engine named, the default when the file names none) and its engine, loaded now."""
    for what, path in (("study file", args.study), ("ledger", args.ledger)):
        if '"' in str(path) or "%" in str(path):
            raise _Refused(f"the {what} {path} holds a double quote or %, which the printed commands can't quote in cmd; rename it")
    spec = load_study(_study_path(args.study))
    spec = replace(spec, engine=spec.engine or DEFAULT)
    for what, path in [*(("overlay", overlay) for overlay in spec.overlays), ("data dir", args.data_dir)]:
        if '"' in path or "%" in path:
            raise _Refused(f"the {what} {path} holds a double quote or %, which the printed holdout command can't quote in cmd; rename it")
    return spec, load_engine(spec.engine)


@contextlib.contextmanager
def _refusing(errors: tuple[type[Exception], ...]) -> Iterator[None]:
    """An engine's own refusals as the CLI's (exit 1, the message alone); a busy lock stays busy."""
    try:
        yield
    except Busy:
        raise
    except errors as error:
        raise _Refused(_line(error)) from None


def _check(ctx: _Context) -> int:
    spec, locked = ctx.spec, ctx.setup.guard.first_locked_day()
    finished = sum(r["status"] != "asked" for r in TrialStore(ctx.folder).records() if not r["plateau"])
    print(f"study {spec.name}: engine {spec.engine}, strategy {spec.strategy}, {len(spec.params)} settings ({', '.join(spec.params)}), goal {spec.goal}, "
          f"sampler {spec.sampler}, seed {spec.seed}, {spec.workers} workers")
    print(f"overlays: {', '.join(spec.overlays) or 'none'}")
    print(f"caps: {json.dumps(spec.caps, sort_keys=True)}")
    print(f"in-sample: {ctx.setup.start} to {_day_before(locked)} (holdout starts {locked}; opened "
          f"{ctx.setup.guard.openings(spec.strategy)} times for {spec.strategy})")
    print(f"lifetime tries for {spec.strategy}: {read_counts(Path(ctx.args.ledger)).get(spec.strategy, 0)}")
    print(f"tries: {spec.tries} ({finished} finished in {ctx.folder.as_posix()})")
    ctx.warn_side_ledger(out=sys.stdout)
    print("check ok: nothing written")
    return 0


@contextlib.contextmanager
def _ctrl_c(stop: threading.Event) -> Iterator[None]:
    """While the block runs, the first Ctrl-C sets stop and a second raises KeyboardInterrupt; the old handler comes back."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum, frame):
        if stop.is_set():
            raise KeyboardInterrupt
        stop.set()
        print("stopping once the running tries are recorded (Ctrl-C again to stop now)", file=sys.stderr, flush=True)

    old = signal.signal(signal.SIGINT, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, old)


@contextlib.contextmanager
def _study_lock(folder: Path) -> Iterator[None]:
    """A Busy for the study's own lock as the one line the CLI prints; the ledger's Busy is left as it is."""
    try:
        yield
    except Busy as error:
        if str(folder / ".lock") in str(error):
            raise Busy(f"busy: another run holds {(folder / '.lock').as_posix()}") from None
        raise


@contextlib.contextmanager
def _wrong_store(ctx: _Context) -> Iterator[None]:
    """The runner's refusal of a started store for run, or an empty one for the rest, with the command to use instead."""
    try:
        yield
    except StudyStarted as error:
        raise _Refused(f"{error}; resume with: {ctx.again('resume')}") from None
    except StudyNotStarted as error:
        raise _Refused(f"{error}; start it with: {ctx.again('run')}") from None


def _search(ctx: _Context, first: bool) -> int:
    stop = threading.Event()
    with _ctrl_c(stop), _study_lock(ctx.folder), _wrong_store(ctx):
        outcome = run_study(ctx.spec, **ctx.ports(), stop=stop, fresh=first, finish=lambda done: _write(ctx, done))
    return _finish(ctx, outcome)


def _gate(ctx: _Context) -> int:
    def warn(unfinished: int) -> None:
        tries = "1 try was" if unfinished == 1 else f"{unfinished} tries were"
        print(f"warning: {tries} asked but never finished; the gate judges the finished ones (run them with: {ctx.again('resume')})",
              file=sys.stderr)

    stop = threading.Event()
    with _ctrl_c(stop), _study_lock(ctx.folder), _wrong_store(ctx):
        outcome = gate_study(ctx.spec, **ctx.ports(), stop=stop, fresh=False, warn_unfinished=warn, finish=lambda done: _write(ctx, done))
    return _finish(ctx, outcome)


def _report(ctx: _Context) -> int:
    def reported(outcome: Outcome) -> Outcome:
        if outcome.exit_code != 1:
            return outcome
        return replace(outcome, message=f"The gate isn't finished (plateau runs are missing); finish it with: {ctx.again('gate')}")

    with _study_lock(ctx.folder), _wrong_store(ctx):  # a set stop: no plateau run is started
        outcome = gate_study(ctx.spec, **ctx.ports(), stop=_set(), fresh=False, finish=lambda done: _write(ctx, reported(done)))
    _show(ctx, reported(outcome))
    return 0


def _set() -> threading.Event:
    event = threading.Event()
    event.set()
    return event


def _passed(outcome: Outcome) -> bool:
    return outcome.gate is not None and bool(outcome.gate.passed)


def _holdout_command(ctx: _Context, outcome: Outcome) -> str | None:
    """The engine's holdout command when the gate passed under the lifetime ledger, else None (and None for an engine without
    a holdout)."""
    if not _passed(outcome) or ctx.side_ledger() is not None:
        return None
    return ctx.engine.holdout_command(ctx.spec, ctx.folder / "candidate.json", ctx.setup.guard.openings(ctx.spec.strategy))


def _write_report(ctx: _Context, outcome: Outcome, command: str | None) -> None:
    """Write report.json and report.html."""
    spec, openings = ctx.spec, ctx.setup.guard.openings(ctx.spec.strategy)
    rep = report.build(spec, TrialStore(ctx.folder).records(), outcome, ctx.setup.tunable.defaults(spec.strategy, list(spec.overlays)),
                       outcome.lifetime, command, openings=openings, ledger=ctx.side_ledger())
    report.write_json(rep, ctx.folder / "report.json")
    report.write_html(rep, ctx.folder / "report.html")


def _yields_candidate(ctx: _Context, outcome: Outcome) -> bool:
    return _passed(outcome) and ctx.side_ledger() is None


def _write(ctx: _Context, outcome: Outcome) -> None:
    """Under the study's lock: the candidate overlay when the gate passed under the lifetime ledger, else no candidate.json
    (the file is there only while the last gate passed); then the report, so a report naming the candidate never stands
    without it."""
    command, candidate = _holdout_command(ctx, outcome), ctx.folder / "candidate.json"
    if _yields_candidate(ctx, outcome):
        best = outcome.best
        where = "the holdout command is in report.json" if command is not None else f"the {ctx.spec.engine} engine has no holdout command"
        note = (f"Candidate of hpo study {ctx.spec.name} (strategy {ctx.spec.strategy}): try {best['number']}'s settings, which passed "
                f"the four checks. Stack it after the study's overlays ({', '.join(ctx.spec.overlays) or 'none'}); {where}.")
        write_text_atomic(candidate, json.dumps({"_note": note, "overrides": ctx.setup.candidate(best["params"])}, indent=2) + "\n")
    else:
        candidate.unlink(missing_ok=True)
    _write_report(ctx, outcome, command)


def _show(ctx: _Context, outcome: Outcome) -> None:
    """The result's lines: a side ledger's warning, the message, the report, and the candidate and holdout command when it
    yields one."""
    ctx.warn_side_ledger()
    print(outcome.message)
    print(f"report: {(ctx.folder / 'report.html').as_posix()}")
    if _yields_candidate(ctx, outcome):
        print(f"candidate: {(ctx.folder / 'candidate.json').as_posix()}")
    command = _holdout_command(ctx, outcome)
    if command is not None:
        print("open the holdout with:")
        print(command)


def _finish(ctx: _Context, outcome: Outcome) -> int:
    """After run, resume or gate wrote their outputs: the result's lines, the resume command when stopped, the exit code."""
    _show(ctx, outcome)
    if outcome.exit_code == 1:
        print(f"stopped; resume with: {ctx.again('resume')}", file=sys.stderr)
    return outcome.exit_code


def _seed_ledger(args: argparse.Namespace) -> int:
    ledger, strategies = TryLedger(Path(args.ledger)), set()
    for name in ENGINES:
        engine = load_engine(name)
        with _refusing(engine.errors):
            for strategy, label, key in engine.seeds():
                print(f"{strategy} {label}: {key[:12]}")
                ledger.add(strategy, [key])
                strategies.add(strategy)
    counts = {strategy: ledger.count(strategy) for strategy in sorted(strategies)}
    print(f"{args.ledger}: " + ", ".join(f"{strategy} {count} distinct tries" for strategy, count in counts.items()))
    return 0


def _dispatch(args: argparse.Namespace) -> int:
    if args.check is not None:
        if args.command is not None:
            raise _Refused("--check takes a study and no command")
        args.study = args.check
    elif args.command is None:
        raise _Refused(f"name a command ({', '.join(COMMANDS)}) or --check STUDY (see --help)")
    elif args.command == "seed-ledger":
        if args.study is not None:
            raise _Refused("seed-ledger takes no study")
        return _seed_ledger(args)
    elif args.study is None:
        raise _Refused(f"{args.command} needs a study")
    spec, engine = _study(args)
    with _refusing(engine.errors):
        ctx = _Context(args, spec, engine, engine.build_setup(spec), Path(args.data_dir) / spec.name)
        if args.check is not None:
            return _check(ctx)
        if args.command in ("run", "resume"):
            return _search(ctx, first=args.command == "run")
        return _gate(ctx) if args.command == "gate" else _report(ctx)


def _line(error: BaseException) -> str:
    return " ".join(str(error).split()) or type(error).__name__


def _interrupted(args: argparse.Namespace | None) -> str:
    """The line for a Ctrl-C that stopped a command at once, with the resume command for a study command."""
    if args is None or args.command not in ("run", "resume", "gate", "report") or args.study is None:
        return "interrupted"
    return f"interrupted; resume with: {_again(args, 'resume')}"


def main(argv: list[str] | None = None) -> int:
    args = None
    try:
        args = _parser().parse_args(argv)
        return _dispatch(args)
    except _Done as done:
        return done.code
    except Busy as error:
        print(_line(error), file=sys.stderr)
        return 2
    except KeyboardInterrupt:  # a second Ctrl-C during a search, or one outside it (setup, writing the report)
        print(_interrupted(args), file=sys.stderr)
        return 1
    except (_Refused, StudyError, ValueError, OSError, RuntimeError, BrokenProcessPool) as error:
        print(f"error: {_line(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
