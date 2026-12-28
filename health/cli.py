"""python -m health: ask every layer for its own health and print one verdict (decisions 1 to 11 in the design doc). Run by hand;
it saves nothing and mails nothing.

    python -m health                  ready, fresh, intact and machine checks of every layer, on this machine
    python -m health --dry-run        also each layer's works check: one small job on its fixed sample (slower)
    python -m health --ci             CI: no homes or data, so only ready (and, with --dry-run, works) checks; no machine checks
    python -m health --json           the whole report as JSON instead of the summary
    python -m health check            this layer's config only (also --check): no layer asked, no writes
    python -m health serve            the HTTPS health server (GET /health), for the service image

Exit codes (CLAUDE.md): 0 ok or degraded (degraded is named in the summary), 1 failed or a usage error, 3 could not tell (a layer
timed out, is busy writing, has no environment or no health command yet)."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from health import config
from health.adapters.disk import LocalDisk
from health.adapters.process import CURRENT, OWN, ProcessProbe
from health.core import verdict
from health.errors import FAILED, OK, Refused, parser

REPO = Path(__file__).resolve().parents[1]


def build_parser() -> argparse.ArgumentParser:
    p = parser("health", description="Ask every layer for its own health and print one verdict.")
    p.add_argument("--dry-run", action="store_true", help="also run each layer's small job on its fixed sample (slower)")
    p.add_argument("--ci", action="store_true", help="CI mode: no homes, data or scheduled tasks; only ready and works checks")
    p.add_argument("--json", action="store_true", help="the whole report as JSON instead of the summary")
    p.add_argument("--only", action="append", metavar="LAYER", help="ask only this layer (repeatable); the machine check still runs")
    p.add_argument("--interpreter", choices=(OWN, CURRENT), default=OWN,
                   help="own: each layer's own .venv (default); current: this python for every layer (a one-environment image)")
    p.add_argument("--config", type=Path, default=config.DEFAULT, help="the config file (default health/config.json)")
    p.add_argument("--check", action="store_true", help="the same as check: read the config only")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("check", help="read the config only: no layer asked, no writes")
    sub.add_parser("serve", help="the HTTPS health server (GET /health); needs TLS_CERTFILE and TLS_KEYFILE")
    return p


def main(argv: Sequence[str] | None = None, *, probe=None, disk=None, repo: Path = REPO) -> int:  # noqa: ANN001 - test seams: LayerProbe, DiskProbe
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as e:  # --help is 0; a usage error printed its usage and is 1
        return OK if e.code in (None, 0) else FAILED
    if args.command == "serve":
        from health.serve import serve

        serve()
        return OK
    try:
        cfg = config.load(args.config)
        specs = _pick(cfg.layers, args.only)
    except Refused as e:
        print(f"health: {e}", file=sys.stderr)
        return FAILED
    if args.check or args.command == "check":
        print(f"check ok: {len(cfg.layers)} layers ({', '.join(s.name for s in cfg.layers)}); disk degraded under "
              f"{cfg.disk.degraded_gb:g} GB, failed under {cfg.disk.failed_gb:g} GB")
        return OK
    mode = "ci" if args.ci else "beast"
    report = verdict.run(specs, probe or ProcessProbe(repo, args.interpreter), disk or LocalDisk(), cfg.disk, mode, args.dry_run, str(repo))
    print(json.dumps(report.to_dict(), indent=2) if args.json else "\n".join(report.lines()))
    return report.exit_code


def _pick(layers: Sequence, only: Sequence[str] | None) -> tuple:
    if not only:
        return tuple(layers)
    names = {s.name for s in layers}
    if unknown := [n for n in only if n not in names]:
        raise Refused(f"--only: unknown layer {unknown[0]!r} (one of {', '.join(sorted(names))})")
    return tuple(s for s in layers if s.name in set(only))
