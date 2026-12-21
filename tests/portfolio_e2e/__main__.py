"""python -m tests.portfolio_e2e [--home FOLDER] [--fresh]

An end-to-end test of the portfolio manager, played as a person would on the trading PC, on the real Angel One account
(read-only: the client has no order route) and the real market data store. It keeps a test record of its own (default
C:\\PortfolioE2E; never the live record, and never inside the repository or OneDrive), writes its own seed slightly off from the
account's real holdings to show the missed buy, missed sale and unseeded cases, and plays 14 scenarios: the command line, the
go-live sync, reruns, a correction, a move and notes, cash flows, the scheduled mode, two writers, a hand-edited record and its
restore, settings a person gets wrong, a missing secret, what a strategy reads, and the logs.

Run it on a trading day (after the close is best), from the repository folder, with the root environment:

    .venv\\Scripts\\python.exe -m tests.portfolio_e2e

It needs the broker secrets as the sync does (the environment or marketdata/credentials.env) and MARKETDATA_HOME. The report is
<home>\\e2e-report\\portfolio_e2e_<date>_<time>.md; exit 0 when every check passed, 1 when it asks for a fix, 2 when it could
not start. --fresh empties a test home this runner made before (one with its marker file)."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from pathlib import Path

from tests.portfolio_e2e import scenarios as sc
from tests.portfolio_e2e.bench import MARKER, REPO, Bench, Notebook, default_home, now_ist


def _refuse(why: str) -> int:
    print(f"portfolio e2e: not started: {why}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m tests.portfolio_e2e", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=default_home(), help="the test record's folder (default C:\\PortfolioE2E)")
    p.add_argument("--fresh", action="store_true", help="empty a test home this runner made before")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    home = args.home.expanduser().resolve()
    live = os.environ.get("PORTFOLIO_HOME")
    if live and Path(live).expanduser().resolve() == home:
        return _refuse(f"{home} is the live record's home (PORTFOLIO_HOME); give the test its own folder with --home")
    if home == Path("C:/Portfolio").resolve() or home == (Path.home() / ".portfolio").resolve():
        return _refuse(f"{home} is the live record's default home; give the test its own folder with --home")
    if home.exists() and any(home.iterdir()):
        if not (home / MARKER).exists():
            return _refuse(f"{home} is not empty and this runner did not make it")
        if not args.fresh:
            return _refuse(f"{home} holds an earlier test run; add --fresh to start again")
        shutil.rmtree(home)
    started = now_ist()
    nb = Notebook()
    bench = Bench(home, nb)
    print(f"portfolio e2e: test home {home}, repository {REPO}")
    try:
        acct, secrets = sc.read_account(bench)
    except Exception as e:  # nothing to test without the account and the store
        shutil.rmtree(home, ignore_errors=True)
        return _refuse(f"could not read the account or the market data store: {type(e).__name__}: {str(e)[:300]}")
    nb.secrets = secrets
    if not acct.holdings:
        return _refuse("the account holds nothing, so there is nothing to reconcile; run it on an account with holdings")
    if not acct.trading_day:
        return _refuse(f"{started.date()} is not a trading day in the market data store: the sync would do nothing; run it on a trading day")
    plan = sc.Plan(acct)
    print(f"portfolio e2e: {len(acct.holdings)} holdings; left out of the seed: {plan.unseeded}; seeded short: {plan.short}; "
          f"seeded over: {plan.over}")
    steps = [lambda: sc.cli_basics(bench, nb), lambda: sc.go_live(bench, nb, acct, plan), lambda: sc.reruns(bench, nb),
             lambda: sc.correction(bench, nb, plan, acct), lambda: sc.moves_and_notes(bench, nb, plan),
             lambda: sc.cash(bench, nb, started.date().isoformat()), lambda: sc.scheduled(bench, nb), lambda: sc.busy(bench, nb),
             lambda: sc.broken_record(bench, nb), lambda: sc.bad_settings(bench, nb), lambda: sc.secrets_missing(bench, nb),
             lambda: sc.strategy_view(bench, nb, acct), lambda: sc.logs_and_secrets(bench, nb, acct), lambda: sc.finish(bench, nb)]
    for step in steps:
        try:
            step()
        except Exception as e:  # one scenario's crash is a finding; the others still run
            nb.crash(e)
    report = home / "e2e-report" / f"portfolio_e2e_{started:%Y-%m-%d_%H%M}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(nb.report(started), encoding="utf-8")
    found = nb.findings()
    print(f"\nportfolio e2e: {len(nb.checks)} checks, {len(found)} finding(s). Report: {report}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
