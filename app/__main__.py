"""The Engine's command line: `python -m app <command>`. The stages run the day (run, surveillance, evaluate: each takes --check
and --force, app.services.stage); check runs every stage's --check; status shows how the last runs ended; schedule installs, shows
or removes the Engine's Windows tasks (app.adapters.schedule); serve is the optional HTTPS health server (app.server). Each command
imports only what it runs, so serve needs nothing but the standard library."""

import json
import runpy
import sys
from pathlib import Path

from app.cli import FAILED, OK, parser

STAGES = {"run": "app.services.run", "surveillance": "app.services.surveillance", "evaluate": "app.report.evaluate"}
COMMANDS = (*STAGES, "check", "status", "schedule", "serve")
REPO = Path(__file__).resolve().parents[1]


def _stage(module: str, name: str, argv: list[str]) -> int:
    saved = sys.argv
    sys.argv = [f"python -m app {name}", *argv]
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=False)
        return OK
    except SystemExit as done:
        return OK if done.code is None else done.code if isinstance(done.code, int) else FAILED
    finally:
        sys.argv = saved


def _status(argv: list[str]) -> int:
    from app import api

    p = parser("python -m app status", description="How the Engine's last runs ended (ENGINE_HOME/risk_status.json).")
    p.add_argument("--json", action="store_true", help="print the status file as JSON")
    args = p.parse_args(argv)
    try:
        data = api.status()
    except ValueError as exc:
        print(f"status: {exc}", file=sys.stderr)
        return FAILED
    if args.json:
        print(json.dumps(data, indent=2))
    elif not data:
        print("no run has finished yet")
    for stage, block in ({} if args.json else data).items():
        rest = ", ".join(f"{k} {v}" for k, v in block.items() if k not in ("status", "runDate") and not isinstance(v, (dict, list)))
        print(f"{stage}: {block.get('status')} on {block.get('runDate')}" + (f" ({rest})" if rest else ""))
    return OK


def _schedule(argv: list[str]) -> int:
    from app.adapters import schedule

    p = parser("python -m app schedule", description="The Engine's Windows Task Scheduler tasks (Run, Surveillance, Evaluate).")
    what = p.add_mutually_exclusive_group(required=True)
    for flag, words in (("--install", "create or replace the three tasks"), ("--show", "show them"), ("--remove", "delete them")):
        what.add_argument(flag, action="store_true", help=words)
    args = p.parse_args(argv)
    if args.install:
        return schedule.install(REPO)
    return schedule.show(REPO) if args.show else schedule.remove()


def _serve(argv: list[str]) -> int:
    parser("python -m app serve", description="The optional HTTPS health server: GET /health (TLS_CERTFILE, TLS_KEYFILE, PORT).").parse_args(argv)
    from app import server

    server.main()
    return OK


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = parser("python -m app", description="The Engine: runs the day for the account's live and paper strategies under the risk manager.")
    p.add_argument("command", choices=COMMANDS, help="run, surveillance, evaluate, check, status, schedule or serve")
    p.add_argument("args", nargs="...", help="the command's own arguments (python -m app <command> --help)")
    if not argv or argv[0].startswith("-"):
        p.parse_args(argv)  # --help exits 0; anything else is a usage error (exit 1)
    args = p.parse_args(argv[:1])
    rest = argv[1:]
    if args.command in STAGES:
        return _stage(STAGES[args.command], args.command, rest)
    if args.command == "check":
        parser("python -m app check", description="Every stage's --check: config and imports, no network, lock, log file or writes.").parse_args(rest)
        return max(_stage(module, name, ["--check"]) for name, module in STAGES.items())
    return {"status": _status, "schedule": _schedule, "serve": _serve}[args.command](rest)


if __name__ == "__main__":
    sys.exit(main())
