"""python -m tests.portfolio_e2e [--home FOLDER] [--fresh | --continue]

End-to-end test suites for the portfolio manager, played as a person would on the trading PC: the real `python -m portfolio`
commands, the real Angel One account (read-only: the client has no order route) for every holding, fill and price it reports,
and the market data store. Everything is kept in a test folder of its own (default C:\\PortfolioE2E; never the live record,
never inside the repository or OneDrive):

- live-test: a record on the real store, its seed written slightly off from the account's real holdings so an unseeded holding,
  a missed buy and a missed sale show (scenarios 1 to 14: the command line, the go-live sync, reruns, a correction, a move and
  notes, cash flows, the scheduled mode, two writers, a hand-edited record and its restore, settings a person gets wrong, a
  missing secret, what a strategy reads, the logs).
- corp-test: a record on a small copy of the store (corp-market), where a holiday, a dividend, a split and a bonus are added
  (none of them real, so Angel One never credits them) and the store is made busy and missing (scenarios 15 to 21).
- Later days (`--continue`, on each later trading day): the live-test record's daily sync and the daily task (23, 24), and how
  the corporate actions settle: credits that wait and turn overdue, a split inferred from Angel One and replaced when the store
  learns it (22). Run it on the next two or three trading days.

Run it on a trading day when no market data fill or update is running, from the repository folder, with the root environment:

    .venv\\Scripts\\python.exe -m tests.portfolio_e2e
    .venv\\Scripts\\python.exe -m tests.portfolio_e2e --continue

It needs the broker secrets as the sync does (the environment or marketdata/credentials.env) and MARKETDATA_HOME. Each run writes
<home>\\e2e-report\\portfolio_e2e_<date>_<time>.md, each defect numbered with its steps, what was expected, what was seen and the
fix it needs. Exit 0 when every check passed, 1 when it found a defect, 2 when it could not start. --fresh empties a test folder
this runner made before (one with its marker file) and starts day 1 again."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from pathlib import Path

from tests.portfolio_e2e import corporate, later
from tests.portfolio_e2e import scenarios as sc
from tests.portfolio_e2e.bench import MARKER, REPO, Bench, Notebook, default_home, load_state, now_ist, save_state


def _refuse(why: str) -> int:
    print(f"portfolio e2e: not started: {why}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m tests.portfolio_e2e", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=default_home(), help="the test folder (default C:\\PortfolioE2E)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--fresh", action="store_true", help="empty a test folder this runner made before and start day 1 again")
    mode.add_argument("--continue", dest="later", action="store_true", help="a later trading day: carry on with the records day 1 made")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    root = args.home.expanduser().resolve()
    live = os.environ.get("PORTFOLIO_HOME")
    if live and Path(live).expanduser().resolve() in (root, root / "live-test", root / "corp-test"):
        return _refuse(f"{root} holds the live record's home (PORTFOLIO_HOME); give the test its own folder with --home")
    if root in (Path("C:/Portfolio").resolve(), (Path.home() / ".portfolio").resolve()):
        return _refuse(f"{root} is the live record's default home; give the test its own folder with --home")
    state = load_state(root)
    if args.later:
        if not state.get("day1"):
            return _refuse(f"{root} has no day-1 run to continue; run without --continue first")
    elif root.exists() and any(root.iterdir()):
        if not (root / MARKER).exists():
            return _refuse(f"{root} is not empty and this runner did not make it")
        if not args.fresh and state.get("day1"):  # a start that failed before day 1 ran leaves nothing worth keeping
            return _refuse(f"{root} holds an earlier test run; add --continue for a later day, or --fresh to start again")
        shutil.rmtree(root)
        state = {}
    root.mkdir(parents=True, exist_ok=True)
    (root / MARKER).write_text("made by python -m tests.portfolio_e2e\n", encoding="utf-8")
    started = now_ist()
    today = started.date().isoformat()
    if args.later and state.get("live_last") == today:
        return _refuse(f"today ({today}) was already run; --continue plays the next trading day")
    nb = Notebook()
    bench = Bench(root / "live-test", nb)
    print(f"portfolio e2e: test folder {root}, repository {REPO}, {'a later day' if args.later else 'day 1'}")
    try:
        acct, secrets = sc.read_account(bench)
    except Exception as e:  # nothing to test without the account and the store
        return _refuse(f"could not read the account or the market data store: {type(e).__name__}: {str(e)[:300]}")
    nb.secrets = secrets
    if not acct.holdings:
        return _refuse("the account holds nothing, so there is nothing to reconcile; run it on an account with holdings")
    if not acct.trading_day:
        return _refuse(f"{today} is not a trading day in the market data store: the sync would do nothing; run it on a trading day")
    if args.later:
        steps = [lambda: later.next_day(bench, nb, acct, state), lambda: corporate.later_day(root, nb, acct, state)]
    else:
        plan = sc.Plan(acct)
        state.update({"day1": today})
        print(f"portfolio e2e: {len(acct.holdings)} holdings; left out of the seed: {plan.unseeded}; seeded short: {plan.short}; "
              f"seeded over: {plan.over}")
        if acct.bought_today:
            nb.note("traded today (seeded as before today's fills, kept out of the corporate-action roles): " + ", ".join(sorted(acct.bought_today)))
        steps = [lambda: sc.cli_basics(bench, nb), lambda: sc.go_live(bench, nb, acct, plan), lambda: sc.reruns(bench, nb),
                 lambda: sc.correction(bench, nb, plan, acct), lambda: sc.moves_and_notes(bench, nb, plan),
                 lambda: sc.cash(bench, nb, today), lambda: sc.scheduled(bench, nb), lambda: sc.busy(bench, nb),
                 lambda: sc.broken_record(bench, nb), lambda: sc.bad_settings(bench, nb), lambda: sc.secrets_missing(bench, nb),
                 lambda: sc.strategy_view(bench, nb, acct), lambda: sc.logs_and_secrets(bench, nb, acct), lambda: sc.finish(bench, nb),
                 lambda: corporate.day_one(root, nb, acct, state)]
    for step in steps:
        try:
            step()
        except Exception as e:  # one scenario's crash is a defect; the others still run
            nb.crash(e)
    state["live_last"] = today
    state["broker"] = {t: q for t, (q, _) in acct.holdings.items()}
    save_state(root, state)
    report = root / "e2e-report" / f"portfolio_e2e_{started:%Y-%m-%d_%H%M}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(nb.report(started, "later day" if args.later else "day 1"), encoding="utf-8")
    found = nb.findings()
    print(f"\nportfolio e2e: {len(nb.checks)} checks, {len(found)} defect(s). Report: {report}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
