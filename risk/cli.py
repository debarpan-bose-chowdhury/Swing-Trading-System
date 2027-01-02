"""python -m risk: the owner's commands for account.json. Exit codes are the repo's (risk.errors, a copy of app.cli; CLAUDE.md):
0 done or nothing to do, 1 failed, refused or not accepted.

    accept            validate account.json and its values files, take each named strategy's code fingerprint from the Strategy
                      SDK (STRATEGY_HOME), show the change against the last accepted version, ask for a typed yes at the console
                      and record the files and fingerprints as the next version (there is no flag that skips the question)
    status [--json]   the accepted version in force (live and paper strategies, trading state) and whether the files still match it
    verify            walk the record's hash chains; exit 1 also when the files differ from the last accepted version
    check             RISK_HOME, imports and the files read as a run reads them: no network, no writes
    show-limits [--portfolio NAME]   the accepted account's static limits for live (default) or a paper entry
--check (before a command, or alone) is check. Nothing here writes account.json or a values file; only accept writes, to
<RISK_HOME>/risk.sqlite.
"""

import argparse
import difflib
import json
import os
import sys
import traceback
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from risk.core.account import Account, AccountError, StrategyRef, parse_account, parse_values
from risk.errors import FAILED, OK, Refused, parser
from risk.home import (
    ACCOUNT,
    CODE,
    Accepted,
    NotAccepted,
    accepted_from,
    changed_files,
    code_entries,
    current_files,
    files_hash,
    files_match,
    last_accepted,
    require_code,
    resolve_home,
    split_entries,
)
from risk.store.sqlite import FILE, REPO, AcceptedVersion, RiskStore

PROMPT = "Type yes to accept: "
IST = timezone(timedelta(hours=5, minutes=30))
LIVE = "live"


def build_parser() -> argparse.ArgumentParser:
    p = parser("risk", description="The risk manager's account.json: accept, status, verify, check, show-limits.")
    p.add_argument("--check", action="store_true", help="check the home and the files only: no network, no writes")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("accept", help="show the change to account.json and its values files and record it after a typed yes")
    st = sub.add_parser("status", help="the accepted version in force and whether the files still match it")
    st.add_argument("--json", action="store_true", help="one JSON object instead of lines")
    sub.add_parser("verify", help="check the record's hash chains and that the files are the last accepted version")
    sub.add_parser("check", help="the home and the files only: no network, no writes")
    h = sub.add_parser("health", help="this layer's health for python -m health (risk.health): no network, no writes")
    h.add_argument("--json", action="store_true", help="the health contract's JSON report")
    h.add_argument("--ci", action="store_true", help="CI mode: no RISK_HOME, the sample account only")
    h.add_argument("--dry-run", action="store_true", help="also review the fixed sample's orders in memory")
    sl = sub.add_parser("show-limits", help="the accepted account's limits for one portfolio")
    sl.add_argument("--portfolio", default=LIVE, metavar="NAME", help="live (default) or a paper entry's label (strategy.settings, as status lists it)")
    return p


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None, now: datetime | None = None) -> int:
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as e:  # --help is 0; a usage error printed its usage and is 1
        return OK if e.code in (None, 0) else FAILED
    command = "check" if args.check else args.command
    if command is None:
        build_parser().print_usage(sys.stderr)
        return FAILED
    if command == "health":
        from risk import health

        doc = health.report(os.environ if env is None else env, args.ci, args.dry_run)
        print(json.dumps(doc) if args.json else "\n".join(health.lines(doc)))
        return health.exit_code(doc)
    try:
        args.env = os.environ if env is None else env  # accept reads STRATEGY_HOME through the Strategy SDK
        home = resolve_home(args.env, REPO)
        return COMMANDS[command](args, home, now or datetime.now(IST))
    except (AccountError, Refused) as e:
        print(e, file=sys.stderr)
        return FAILED
    except Exception as e:  # one line first, then the traceback (the commands keep no log file)
        print(f"risk {command} failed: {type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc()
        return FAILED


# --- accept ----------------------------------------------------------------------------------------------------------------------


def cmd_accept(args: argparse.Namespace, home: Path, now: datetime) -> int:
    text, values = current_files(home)  # AccountError or Refused: nothing recorded
    account = parse_account(text)
    values = {**values, **code_entries(_fingerprints(account.strategies, args.env))}
    if refused := _entry_problems(account, values, args.env):  # what the daily run would refuse: refused before the question
        raise Refused("\n".join(["account.json refused: the daily run would not run these entries; nothing recorded", *(f"  {p}" for p in refused)]))
    for ref in (account.live, *account.paper):
        if ref.since is not None and ref.since > now.date().isoformat():
            print(f"note: {ref.label} since {ref.since} is after today: the daily run stops on each day before it until then")
    problems = _problems(home)
    if problems:  # refused before the question: a write would be refused after it
        raise Refused(f"{home / 'risk.sqlite'} does not verify ({problems[0]}): run python -m risk verify; nothing recorded")
    last = _accepted(home)
    if last is not None and last.sha256 == files_hash(text, values):
        print(f"nothing to accept: the files are accepted version {last.version_no} ({last.accepted_at})")
        return OK
    if warning := _never_full_line(account):
        print(warning)
    old_text, old_values = (last.account_text, last.values) if last else ("", {})
    label = f"accepted version {last.version_no}" if last else "nothing accepted"
    for name in changed_files(old_text, old_values, text, values):
        old, new = (old_text, text) if name == ACCOUNT else (old_values.get(name, ""), values.get(name, ""))
        shown = f"{name} (strategy code fingerprint)" if name.startswith(CODE) else name
        sys.stdout.writelines(_diff(old, new, shown, label))
    print(PROMPT, end="", flush=True)
    answer = sys.stdin.readline()  # one line, from the console or a pipe; end of input is no
    if answer.strip() != "yes":
        print("not accepted: nothing recorded", file=sys.stderr)
        return FAILED
    with RiskStore.open(home, readonly=False) as store:
        version = store.accept(text, values, now, expected_version=last.version_no if last else None)  # the diff shown
        copy = store.backup(now.date().isoformat())
    print(f"accepted version {version.version_no} (sha256 {version.sha256[:12]}): the next run uses it; backup {copy.name}")
    return OK


def _restore_hint(home: Path) -> list[str]:
    """How to restore the record from its newest backup, when there is one."""
    copy = RiskStore.newest_backup(home)
    if copy is None:
        return []
    return [f"to restore the newest backup ({copy.name}), with no run going: move {FILE}-journal away when it is there, copy {copy} over {home / FILE},"
            " then run python -m risk verify (reviews recorded after that copy are lost; the signal files keep them)"]


def _diff(old: str, new: str, name: str, label: str) -> list[str]:
    lines = list(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), f"{name} ({label})", f"{name} (current)"))
    return [line if line.endswith("\n") else line + "\n" for line in lines]


# --- status, verify, check -----------------------------------------------------------------------------------------------------


def cmd_status(args: argparse.Namespace, home: Path, now: datetime) -> int:
    try:
        last, problems = last_accepted(home), _problems(home)
    except Refused as e:  # a record that does not open: status still says so
        last, problems = None, [str(e)]
    account = last.account if last else None
    try:
        match = last is not None and _matches(home, last)
    except (AccountError, Refused):
        match = False
    code = _code_drift(last, args.env) if last else None
    doc = {"home": str(home), "acceptedVersion": last.version_no if last else None, "acceptedAt": last.accepted_at if last else None,
           "verified": not problems, "filesMatch": match,
           "codeMatch": code[0] if code else None, "code": code[1] if code else None,
           "live": _ref(account.live) if account else None,
           "paper": [_ref(p) for p in account.paper] if account else [], "tradingState": account.trading_state if account else None}
    if args.json:
        print(json.dumps(doc, indent=2))
        return OK
    print(f"home: {home}")
    if last is None:
        print(f"record: {problems[0]}" if problems else "accepted: nothing accepted yet (run python -m risk accept)")
        return OK
    print(f"accepted version {last.version_no} at {last.accepted_at}; files {'match it' if match else 'changed or broken: run python -m risk accept'}")
    print(f"record: {'verifies' if not problems else problems[0]}")
    print(f"strategy code: {code[1]}")
    live = account.live
    print(f"live: {live.strategy} {live.pin} since {live.since}")
    for p in account.paper:
        print(f"paper: {p.label} ({p.strategy} {p.pin}, settings {p.values}) start capital Rs {p.start_capital_inr:,.0f}")
    print(f"trading state: {account.trading_state}")
    return OK


def cmd_verify(args: argparse.Namespace, home: Path, now: datetime) -> int:
    if not RiskStore.exists(home):
        hint = _restore_hint(home)
        raise Refused("\n".join([f"no risk record in {home}" + ("" if hint else ": nothing accepted yet, run python -m risk accept"), *hint]))
    try:
        problems, last = _problems(home), _accepted(home)
    except Refused as e:  # the file does not open: the copy to put back is what helps
        raise Refused("\n".join([str(e), *_restore_hint(home)])) from None
    if last is None:
        problems.append("nothing accepted yet: run python -m risk accept")
    else:
        try:
            text, values = current_files(home)
            changed = changed_files(last.account_text, split_entries(last.values)[0], text, values)
            if changed:
                problems.append(f"{', '.join(changed)} changed since accepted version {last.version_no}: run python -m risk accept")
        except (AccountError, Refused) as exc:
            problems.append(f"the files do not read, so they are not accepted version {last.version_no}:\n{exc}")
    if problems:
        print("\n".join(problems + _restore_hint(home)), file=sys.stderr)
        return FAILED
    print(f"verify ok: the record's chains hold and the files are accepted version {last.version_no}")
    print(f"strategy code: {_code_drift(accepted_from(last), args.env)[1]} (verify checks the record and the files; a run also checks the code)")
    return OK


def cmd_check(args: argparse.Namespace, home: Path, now: datetime) -> int:
    text, values = current_files(home)
    last = _accepted(home)
    problems = _problems(home)
    if problems:
        raise Refused(f"{home / 'risk.sqlite'} does not verify ({problems[0]}): run python -m risk verify")
    print(f"check ok: {home}: {ACCOUNT} and {len(values)} values file{'' if len(values) == 1 else 's'} read")
    if last is None:
        print("not accepted yet: run python -m risk accept before a run")
    elif not files_match(last, text, values):
        print(f"{', '.join(changed_files(last.account_text, split_entries(last.values)[0], text, values))} changed since accepted version"
              f" {last.version_no}: run python -m risk accept before a run")
    else:
        print(f"accepted version {last.version_no}: a run uses it")
        print(f"strategy code: {_code_drift(accepted_from(last), args.env)[1]}")
    account = parse_account(text)
    if warning := _never_full_line(account):
        print(warning)
    print(_do_not_trade_line(account.do_not_trade))
    return OK


def _never_full_line(account: Account) -> str | None:
    """A warning when the cushion's cap is under 100% even at a new high (multiplier x maxDrawdownPct, to a whole percent)."""
    d = account.drawdown
    if d.kind != "cushion" or round(most := d.multiplier * d.max_drawdown_pct, 2) >= 1:
        return None
    return (f"warning: drawdown.multiplier {d.multiplier:g} x maxDrawdownPct {d.max_drawdown_pct:g} never invests more than {most:.0%} of NAV, "
            f"even at a new high; {1 / d.max_drawdown_pct:.2f} or more allows 100%")


def _do_not_trade_line(symbols: Sequence[str]) -> str:
    """One line on doNotTrade: the symbols the market data store has never listed (a misspelt one blocks nothing)."""
    if not symbols:
        return "doNotTrade: empty"
    from risk.adapters.marketdata import unknown_symbols

    try:
        unknown = unknown_symbols(symbols)
    except Refused as e:
        return f"doNotTrade: {e}"
    if unknown:
        return f"warning: doNotTrade names {', '.join(unknown)}, which the market data store has never listed: check the spelling"
    return f"doNotTrade: {len(symbols)} symbol{'' if len(symbols) == 1 else 's'}, each known to the market data store"


# --- show-limits ---------------------------------------------------------------------------------------------------------------


def cmd_show_limits(args: argparse.Namespace, home: Path, now: datetime) -> int:
    last = last_accepted(home)
    if last is None:
        raise NotAccepted("\n".join(["no risk record here", *hint]) if (hint := _restore_hint(home)) else "nothing accepted yet: run python -m risk accept")
    a = last.account
    names = [LIVE, *(p.label for p in a.paper)]
    if args.portfolio not in names:
        raise Refused(f"show-limits: no portfolio {args.portfolio!r} in accepted version {last.version_no}: one of {', '.join(names)}")
    ref = a.live if args.portfolio == LIVE else next(p for p in a.paper if p.label == args.portfolio)
    print("\n".join(limit_lines(a, ref, args.portfolio, last)))
    return OK


def limit_lines(a: Account, ref: StrategyRef, name: str, last: Accepted) -> list[str]:
    """The account's static limits for one portfolio, one per line (percentages of NAV and rupee figures as accepted)."""
    lines = [f"accepted version {last.version_no} ({last.accepted_at})"]
    if name == LIVE:
        lines.append(f"portfolio: live ({ref.strategy} {ref.pin}) since {ref.since}")
    else:
        lines += [f"portfolio: {name} (paper, {ref.strategy} {ref.pin})", f"start capital: {_inr(ref.start_capital_inr)}"]
    d, m = a.drawdown, a.min_order
    if d.kind == "cushion":
        rule = f"cushion, max drawdown {_pct(d.max_drawdown_pct)}, multiplier {d.multiplier:g}"
    else:
        steps = ", ".join(f"{_pct(dd)} -> {_pct(inv)}" for dd, inv in d.levels)
        rule = f"steps ({steps}), re-risk after {d.re_risk_after_weeks} weeks, {d.rungs_per_week} rung(s) a week"
    lines += [
        f"trading state: {a.trading_state}",
        f"capital cap: {_inr(a.capital_cap_inr) if a.capital_cap_inr is not None else 'none (NAV)'}",
        f"drawdown: {rule}; restart from {d.restart_from or 'none'}",
        f"volatility cap: {_pct(a.vol_target_pct) + f' over {a.vol_window_days} days' if a.vol_target_pct is not None else 'off'}",
        f"max invested: {_pct(a.max_invested_pct)} of NAV",
        f"heat cap: {_pct(a.heat_cap_pct)} of NAV",
        f"cash buffer: {_pct(a.cash_buffer_pct)} of NAV",
        f"minimum new order: lower of {_inr(m['newInr'])} and {_pct(m['newPctOfNav'])} of NAV",
        f"minimum top-up: lower of {_inr(m['adjustInr'])} and {_pct(m['adjustPctOfNav'])} of NAV",
        f"max order: {_inr(a.max_order_inr) if a.max_order_inr is not None else 'none'}",
        f"max orders a day: {a.max_orders_per_day if a.max_orders_per_day is not None else 'none'}",
        f"name cap: {_buckets(a.name_cap_pct)}",
        f"liquidity: at most {_buckets(a.liquidity_max_participation_pct)} of the {a.liquidity_adv_days}-day average daily value",
        f"surveillance: no entry at a price band of {a.surveillance_block_entry_band_pct:g}% or less; exit on"
        f" {', '.join(a.surveillance_exit_on) or 'none'}; lists at most {a.surveillance_max_list_age_days} days old",
        f"do not trade: {', '.join(a.do_not_trade) or 'none'}",
        "NAV-based rupee figures (each cap in rupees today) need the portfolio record and the market data store: not shown yet",
    ]
    return lines


def _pct(x: float) -> str:
    return f"{x * 100:.4g}%"


def _inr(x: float) -> str:
    return f"Rs {x:,.0f}"  # not the rupee sign: Windows prints to a file or pipe in cp1252, which has none


def _buckets(caps: Mapping[str, float]) -> str:
    return ", ".join(f"{bucket} {_pct(share)}" for bucket, share in caps.items())


def _ref(ref: StrategyRef) -> dict[str, object]:
    doc: dict[str, object] = {"label": ref.label, "strategy": ref.strategy, "pin": ref.pin, "values": ref.values}
    if ref.since is not None:
        doc["since"] = ref.since
    if ref.start_capital_inr is not None:
        doc["startCapitalInr"] = ref.start_capital_inr
    return doc


def _fingerprints(names: Sequence[str], env: Mapping[str, str]) -> dict[str, str]:
    """Each strategy's code fingerprint from the Strategy SDK (imported here only: the other commands need no more than the
    standard library)."""
    from risk.adapters.strategies import fingerprints

    return fingerprints(names, env)


def _entry_problems(account: Account, values: Mapping[str, str], env: Mapping[str, str]) -> list[str]:
    """Each entry the daily run would refuse (risk.adapters.strategies.entry_problems), with the values files' documents."""
    from risk.adapters.strategies import entry_problems

    docs = {rel: parse_values(text, rel) for rel, text in values.items() if not rel.startswith(CODE)}
    return entry_problems(account, docs, env)


def _code_drift(last: Accepted, env: Mapping[str, str]) -> tuple[bool | None, str]:
    """(matches, one line) for the strategy code against the fingerprints the accepted version recorded: matches is None when
    the code could not be checked."""
    try:
        require_code(last, _fingerprints(last.account.strategies, env))
    except Refused as exc:  # NotAccepted is a Refused; so is an unavailable STRATEGY_HOME
        if isinstance(exc, NotAccepted):
            return False, str(exc)
        return None, f"not checked ({exc})"
    return True, f"each strategy's code is the one accepted at version {last.version_no}"


def _matches(home: Path, last: Accepted) -> bool:
    version = _accepted(home)
    return version is not None and version.version_no == last.version_no and files_match(version, *current_files(home))


def _accepted(home: Path) -> AcceptedVersion | None:
    if not RiskStore.exists(home):
        return None
    with RiskStore.open(home) as store:
        return store.accepted()


def _problems(home: Path) -> list[str]:
    if not RiskStore.exists(home):
        return []
    with RiskStore.open(home) as store:
        return store.verify()


COMMANDS: dict[str, Callable[[argparse.Namespace, Path, datetime], int]] = {
    "accept": cmd_accept, "status": cmd_status, "verify": cmd_verify, "check": cmd_check, "show-limits": cmd_show_limits,
}
