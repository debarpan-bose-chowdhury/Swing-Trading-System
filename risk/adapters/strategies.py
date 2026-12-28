"""What risk accept asks of the Strategy SDK (strategy_sdk.api; design S11): the fingerprint of every strategy account.json names
(the code check compares them before a run), and whether each entry loads as the daily run will load it. The fingerprint only
hashes the folder in STRATEGY_HOME. The entry check runs strategy code: it loads each strategy with its settings in the accept
process itself (the SDK imports the strategy's module and runs its __init__), with RISK_HOME set. The daily run, by contrast, runs
strategy code only in a separate process without RISK_HOME (app/adapters/session.py, ADR 0014)."""

from collections.abc import Iterable, Mapping

from risk.core.account import Account, StrategyRef, pin_matches
from risk.errors import Refused
from strategy_sdk import api as sdk
from strategy_sdk.core.errors import SettingsInvalid, StrategyInvalid


def fingerprints(names: Iterable[str], env: Mapping[str, str]) -> dict[str, str]:
    """Each named strategy's fingerprint (sha256 hex) in env's STRATEGY_HOME; Refused naming the strategy or the home problem."""
    try:
        home = sdk.home(env)
    except sdk.HomeRefused as e:
        raise Refused(f"{e}: risk accept records each strategy's code fingerprint from there") from None
    out = {}
    for name in dict.fromkeys(names):
        try:
            out[name] = sdk.fingerprint(name, home)
        except (StrategyInvalid, OSError, ValueError) as e:
            raise Refused(f"{name}: no fingerprint ({e})") from None
    return out


def entry_problems(account: Account, values: Mapping[str, Mapping], env: Mapping[str, str]) -> list[str]:
    """What the daily run would refuse in each entry (live, then each paper entry), one line each: a strategy that does not load or
    whose own setup fails, a values file that is another strategy's or does not fit its settings, a pin its version does not match.
    values: each values file's document."""
    try:
        home = sdk.home(env)
    except sdk.HomeRefused as e:
        raise Refused(f"{e}: risk accept loads each strategy from there") from None
    entries: list[tuple[str, StrategyRef]] = [("live", account.live), *((f"paper[{i}]", r) for i, r in enumerate(account.paper))]
    problems = []
    for where, ref in entries:
        try:
            loaded = sdk.load_document(ref.strategy, home, values[ref.values], f"{ref.values} ({where})")
        except (StrategyInvalid, SettingsInvalid) as e:
            problems.append(f"{where}: {e}")
            continue
        if not pin_matches(ref.pin, loaded.strategy.version):
            problems.append(f"{where}.pin {ref.pin} does not match {ref.strategy} version {loaded.strategy.version}")
    return problems
