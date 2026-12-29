"""What risk accept asks of the Strategy SDK (strategy_sdk.api; design S11): the fingerprint of every strategy account.json names
(the code check compares them before a run), and whether each entry loads as the daily run will load it. The fingerprint only
hashes the folder in STRATEGY_HOME. The entry check runs strategy code (the SDK imports the strategy's module and runs its
__init__), so, like the daily run (app/adapters/session.py, ADR 0014), it does so in a process of its own whose environment
holds no secret and no home (strategy_sdk.api.PROCESS_ENV)."""

import json
import os
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

from risk.core.account import Account, StrategyRef, pin_matches
from risk.errors import Refused
from strategy_sdk import api as sdk
from strategy_sdk.core.errors import SettingsInvalid, StrategyInvalid

ROOT = Path(__file__).resolve().parents[2]
COMMAND = (sys.executable, "-c", "from risk.adapters import strategies; strategies.main()")
LOAD_LIMIT_S = 300  # as the daily run's process: only a hang gets here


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
    asked = {"home": str(home), "entries": [[where, ref.strategy, ref.pin, ref.values, dict(values[ref.values])] for where, ref in entries]}
    clean = {k: v for k, v in os.environ.items() if k.upper() in sdk.PROCESS_ENV}
    clean["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT), clean.get("PYTHONPATH")) if p)
    try:
        done = subprocess.run(COMMAND, input=json.dumps(asked), env=clean, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=LOAD_LIMIT_S, check=False)
        return list(json.loads(done.stdout))
    except subprocess.TimeoutExpired:
        raise Refused(f"the strategies did not load within {LOAD_LIMIT_S} s; nothing recorded") from None
    except ValueError:  # the process ended without an answer: a strategy ended it
        raise Refused(f"the strategies' process ended (exit {done.returncode}) without an answer: {done.stderr.strip()[-300:]}; nothing recorded") from None


def load_problems(home: Path, entries: Iterable[Iterable]) -> list[str]:
    """entry_problems' lines for (where, strategy, pin, values file, its document) entries. Runs strategy code: only main calls it."""
    problems = []
    for where, strategy, pin, rel, doc in entries:
        try:
            loaded = sdk.load_document(strategy, home, doc, f"{rel} ({where})")
        except (StrategyInvalid, SettingsInvalid) as e:
            problems.append(f"{where}: {e}")
            continue
        if not pin_matches(pin, loaded.strategy.version):
            problems.append(f"{where}.pin {pin} does not match {strategy} version {loaded.strategy.version}")
    return problems


def main() -> None:
    """The entry check's own process: the entries on stdin, the problems on stdout (what a strategy prints goes to stderr)."""
    asked, answer = json.load(sys.stdin), sys.stdout
    sys.stdout = sys.stderr
    json.dump(load_problems(Path(asked["home"]), asked["entries"]), answer)
