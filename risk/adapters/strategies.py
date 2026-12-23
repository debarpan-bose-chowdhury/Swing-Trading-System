"""Strategy fingerprints, asked of the Strategy SDK (strategy_sdk.api; design S11): risk accept records the fingerprint of every
strategy account.json names, and the code check compares them before a run. The risk manager never imports or runs a strategy:
the SDK hashes the strategy's folder in STRATEGY_HOME."""

from collections.abc import Iterable, Mapping

from risk.errors import Refused
from strategy_sdk import api as sdk
from strategy_sdk.core.errors import StrategyInvalid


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
