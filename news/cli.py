"""python -m news: ask by hand what a price move was. Exit codes are the repo's (news.errors, a copy of app.cli; CLAUDE.md):
0 confirmed (or the check passed), 1 failed or a usage error, 3 not confirmed.

    verify SYMBOL DAY K [--name NAME]   K is the close before divided by the day's price: 2 for a halving, 0.5 for a doubling
    check                               imports and sources: no network, no writes
    health [--json] [--ci] [--dry-run]  the layer's own health for python -m health (news.health); no network, no writes
--check (before a command, or alone) is check. Nothing here writes a file.
"""

import argparse
import json
import sys
from collections.abc import Sequence

from news import api
from news.errors import FAILED, GATE, OK, parser


def build_parser() -> argparse.ArgumentParser:
    p = parser("news", description="Was a price move a split, a bonus, a demerger, a crash or a rally?")
    p.add_argument("--check", action="store_true", help="imports and sources only: no network, no writes")
    sub = p.add_subparsers(dest="command")
    v = sub.add_parser("verify", help="ask the exchange and the papers about one move")
    v.add_argument("symbol", metavar="SYMBOL")
    v.add_argument("day", metavar="DAY", help="YYYY-MM-DD")
    v.add_argument("k", metavar="K", type=float, help="close before / price on the day (2 for a halving)")
    v.add_argument("--name", help="the company's name, as papers write it")
    sub.add_parser("check", help="imports and sources only: no network, no writes")
    h = sub.add_parser("health", help="this layer's health for python -m health: no network, no writes")
    h.add_argument("--json", action="store_true", help="the health contract's JSON report")
    h.add_argument("--ci", action="store_true", help="CI mode")
    h.add_argument("--dry-run", action="store_true", help="also judge the fixed sample")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as e:  # --help is 0; a usage error printed its usage and is 1
        return OK if e.code in (None, 0) else FAILED
    if args.check or args.command == "check":
        print(f"check ok: sources {', '.join(api.SOURCES)}")
        return OK
    if args.command == "health":
        from news import health

        doc = health.report(args.ci, args.dry_run)
        print(json.dumps(doc) if args.json else "\n".join(health.lines(doc)))
        return health.exit_code(doc)
    if args.command is None:
        build_parser().print_usage(sys.stderr)
        return FAILED
    try:
        claim = api.Claim(args.symbol.upper(), args.name, args.day, args.k)
    except ValueError as e:
        print(f"news verify: {e}", file=sys.stderr)
        return FAILED
    verdict = api.verify(claim)
    print(verdict.line())
    for item in verdict.evidence:
        print(f"  {item.day} {item.publisher}: {' '.join(item.text.split())[:160]} {item.url}")
    return OK if verdict.confirmed else GATE
