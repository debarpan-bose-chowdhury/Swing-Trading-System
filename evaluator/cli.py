"""python -m evaluator: check (the settings, printed) and health (this layer's health for python -m health). Exit 0 when the
command did what it says, 1 when it refused (the message names the problem). Nothing here writes a file."""

import argparse
import functools
import json
import os
import sys
from collections.abc import Mapping, Sequence

OK, FAILED = 0, 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evaluator", description="The Evaluator: figures, tax estimate and verdict")
    exact = functools.partial(argparse.ArgumentParser, allow_abbrev=False)  # a cut or misspelt option is refused, never guessed
    sub = p.add_subparsers(dest="command", required=True, parser_class=exact)
    sub.add_parser("check", help="load and check the settings (evaluator/config.json and EVALUATOR_CONFIG) and print them")
    h = sub.add_parser("health", help="this layer's health for python -m health (evaluator.health): no network, no writes")
    h.add_argument("--json", action="store_true", help="the health contract's JSON report")
    h.add_argument("--ci", action="store_true", help="CI mode (the same checks: the Evaluator has no home)")
    h.add_argument("--dry-run", action="store_true", help="also work out the fixed sample's tax and CAGR")
    return p


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:  # --help is 0; a usage error printed its usage and is 1 (the repo's 2 means busy)
        return OK if e.code in (None, 0) else FAILED
    env = os.environ if env is None else env
    if args.command == "health":
        from evaluator import health

        doc = health.report(env, args.ci, args.dry_run)
        print(json.dumps(doc) if args.json else "\n".join(health.lines(doc)))
        return health.exit_code(doc)
    from evaluator import api

    try:
        print(json.dumps(api.settings(env), indent=2))
    except (ValueError, OSError) as e:
        print(e, file=sys.stderr)
        return FAILED
    return OK
