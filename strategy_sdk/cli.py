"""python -m strategy_sdk: list, check, fingerprint and new, against STRATEGY_HOME. Exit 0 when the command did what it says, 1
when it refused (the message names the problem). Nothing here places an order or reads a broker."""

from __future__ import annotations

import argparse
import functools
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from strategy_sdk import api
from strategy_sdk.core.errors import SettingsInvalid, StrategyInvalid
from strategy_sdk.core.strategy import NAME
from strategy_sdk.files import write_text_atomic
from strategy_sdk.template import TEMPLATE

OK, FAILED = 0, 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m strategy_sdk", description="Strategies in STRATEGY_HOME")
    exact = functools.partial(argparse.ArgumentParser, allow_abbrev=False)  # a cut or misspelt option is refused, never guessed
    sub = p.add_subparsers(dest="command", required=True, parser_class=exact)
    sub.add_parser("list", help="every strategy folder: name, version, fingerprint, or why it does not load")
    check = sub.add_parser("check", help="load one strategy and check its sections and settings")
    check.add_argument("name")
    check.add_argument("--settings", help="a settings file to check against the strategy's declared settings")
    fp = sub.add_parser("fingerprint", help="the strategy's fingerprint (what risk accept records)")
    fp.add_argument("name")
    new = sub.add_parser("new", help="write a starting strategy folder that passes check")
    new.add_argument("name")
    h = sub.add_parser("health", help="this layer's health for python -m health (strategy_sdk.health)")
    h.add_argument("--json", action="store_true", help="the health contract's JSON report")
    h.add_argument("--ci", action="store_true", help="CI mode: no STRATEGY_HOME, the template only")
    h.add_argument("--dry-run", action="store_true", help="also run the template for one session on a fixed sample")
    return p


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:  # --help is 0; a usage error printed its usage and is 1 (the repo's 2 means busy)
        return OK if e.code in (None, 0) else FAILED
    if args.command == "health":
        import json
        import os

        from strategy_sdk import health

        doc = health.report(os.environ if env is None else env, args.ci, args.dry_run)
        print(json.dumps(doc) if args.json else "\n".join(health.lines(doc)))
        return health.exit_code(doc)
    try:
        home = api.home(env)
        return {"list": cmd_list, "check": cmd_check, "fingerprint": cmd_fingerprint, "new": cmd_new}[args.command](args, home)
    except (api.HomeRefused, StrategyInvalid, SettingsInvalid, FileExistsError, OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return FAILED


def cmd_list(args: argparse.Namespace, home: Path) -> int:
    found = api.discover(home)
    if not found:
        print(f"no strategies in {home}")
    for f in found:
        if f.problem:
            print(f"{f.name}  does not load: {f.problem}")
        else:
            print(f"{f.name}  {f.version}  {f.fingerprint[:12]}  settings: {', '.join(sorted(f.params)) or 'none'}")
    return FAILED if any(f.problem for f in found) else OK


def cmd_check(args: argparse.Namespace, home: Path) -> int:
    loaded = api.load(args.name, home, args.settings)
    print(f"{loaded.name} {loaded.version}: the ten sections are filled in; fingerprint {loaded.fingerprint}")
    for key, value in loaded.strategy.p.items():
        print(f"  {key} = {value!r}")
    return OK


def cmd_fingerprint(args: argparse.Namespace, home: Path) -> int:
    print(api.fingerprint(args.name, home))
    return OK


def cmd_new(args: argparse.Namespace, home: Path) -> int:
    if not NAME.fullmatch(args.name):
        raise StrategyInvalid(f"{args.name!r} is not a strategy name (lower case letters, digits and _, starting with a letter)")
    folder = home / args.name
    folder.mkdir()  # FileExistsError: never write over a strategy
    class_name = "".join(part.title() for part in args.name.split("_"))
    write_text_atomic(folder / "strategy.py", TEMPLATE.format(name=args.name, class_name=class_name))
    api.load(args.name, home)
    print(f"wrote {folder / 'strategy.py'}: it passes check; change it from there")
    return OK
