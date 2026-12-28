"""`python -m risk health`: the risk manager's own health, in the health contract (health/core/model.py, schema health/1).

ready: RISK_HOME is allowed; account.json and its values files are exactly the last accepted version (else the daily run stops);
each strategy's code is the one accepted; the trading state (halted is degraded: no buys). intact: risk.sqlite's hash chains
verify. In ci mode there is no home, so ready is the sample account parsing. works (--dry-run): two buys of the fixed sample in
risk/sample/health.json reviewed against its account (one approved, one trimmed by the name cap), in memory, nothing recorded.
The risk manager runs inside the Engine's run, so its freshness is the Engine's."""

import json
from collections.abc import Mapping
from pathlib import Path

from risk.core.account import parse_account
from risk.core.manager import review
from risk.core.ports import Facts, ProposedOrder, Surveillance
from risk.errors import Refused
from risk.home import NotAccepted, require_accepted, require_code, resolve_home
from risk.store.sqlite import REPO, RiskStore

SAMPLE = Path(__file__).with_name("sample") / "health.json"
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")


def checks(env: Mapping[str, str], ci: bool, dry_run: bool) -> tuple[list[dict], list[str]]:
    """The risk manager's checks and the folders it names for the machine check."""
    out, paths = [], []
    if ci:
        try:
            parse_account(json.dumps(_sample()["account"]))
            out.append(_check("sample account", "ready", "ok", f"{SAMPLE.name}'s account parses"))
        except Exception as e:  # noqa: BLE001 - any failure is the check's verdict
            out.append(_check("sample account", "ready", "failed", f"{SAMPLE.name}: {type(e).__name__}: {e}"))
    else:
        try:
            home = resolve_home(env, REPO)
        except Refused as e:
            out.append(_check("risk home", "ready", "failed", str(e)))
        else:
            paths.append(str(home))
            out.append(_check("risk home", "ready", "ok", f"RISK_HOME is {home}"))
            out += _accepted(home, env)
            out.append(_record(home))
    if dry_run:
        out.append(_works())
    return out, paths


def _accepted(home: Path, env: Mapping[str, str]) -> list[dict]:
    try:
        accepted = require_accepted(home)
    except NotAccepted as e:
        return [_check("accepted account", "ready", "failed", f"the daily run stops: {e}")]
    out = [_check("accepted account", "ready", "ok", f"account.json and its values files are accepted version {accepted.version_no}",
                  {"version": accepted.version_no})]
    state = accepted.account.trading_state
    out.append(_check("trading state", "ready", "degraded" if state == "halted" else "ok", f"tradingState {state}"))
    try:
        from risk.adapters.strategies import fingerprints  # the Strategy SDK, only when the account is in force

        require_code(accepted, fingerprints(accepted.account.strategies, env))
    except NotAccepted as e:
        out.append(_check("strategy code", "ready", "failed", f"the daily run stops: {e}"))
    except Refused as e:
        out.append(_check("strategy code", "ready", "unknown", f"not checked: {e}"))
    else:
        out.append(_check("strategy code", "ready", "ok", f"each strategy's code is the one accepted at version {accepted.version_no}"))
    return out


def _record(home: Path) -> dict:
    if not RiskStore.exists(home):
        return _check("record verifies", "intact", "degraded", f"no risk.sqlite in {home} yet: run python -m risk accept")
    try:
        with RiskStore.open(home) as store:
            problems = store.verify()
    except Exception as e:  # noqa: BLE001 - a record that cannot be opened (locked, broken) is could not tell
        return _check("record verifies", "intact", "unknown", f"risk.sqlite not read: {type(e).__name__}: {e}")
    if problems:
        return _check("record verifies", "intact", "failed", f"risk.sqlite does not verify: {problems[0]}; run python -m risk verify")
    return _check("record verifies", "intact", "ok", "risk.sqlite's hash chains hold")


def _sample() -> dict:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def _works() -> dict:
    try:
        doc = _sample()
        account = parse_account(json.dumps(doc["account"]))
        closes, day = doc["closes"], doc["account"]["live"]["since"]
        facts = Facts(day, doc["nav"], doc["nav"], (), frozenset(), (), frozenset(), closes, dict.fromkeys(closes, 1e12),
                      dict.fromkeys(closes, "LargeCap"), Surveillance(day, {}, frozenset(), {}, 0), _NoCharges())
        result = review(account, [ProposedOrder(**o) for o in doc["proposal"]], facts)
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample review", "works", "failed", f"{SAMPLE.name}: {type(e).__name__}: {e}")
    got = [{"ticker": v.ticker, "status": v.status, "qtyOut": v.qty_out} for v in result.verdicts]
    ok = got == doc["expect"]
    return _check("sample review", "works", "ok" if ok else "failed",
                  "; ".join(f"{g['ticker']} {g['status']} {g['qtyOut']}" for g in got) + ("" if ok else f" (expected {doc['expect']})"))


class _NoCharges:
    def buy(self, notional: float) -> float:
        return 0.0

    def sell(self, notional: float) -> float:
        return 0.0


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": " ".join(detail.split())[:300], "data": data or {}}


def report(env: Mapping[str, str], ci: bool, dry_run: bool) -> dict:
    """The whole report."""
    found, paths = checks(env, ci, dry_run)
    return {"schema": "health/1", "layer": "risk", "mode": "ci" if ci else "beast", "checks": found, "paths": paths}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"risk health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]
