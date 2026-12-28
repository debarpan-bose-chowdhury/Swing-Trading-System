"""The risk manager's one entry point, for the live run and the backtest:

    accepted = api.accepted()                                   # RISK_HOME's account.json as last accepted, else NotAccepted
    facts = api.facts_for("live", asof, stops, account=accepted.account, candidates=buy_list,
                          bucket_rules=filter_block, charges_cfg=portfolio_cfg)
    result = api.review(accepted.account, proposal, facts)     # every order approved, trimmed or refused, plus risk sells
    api.record_review("live", asof, run_id, result)             # appended to RISK_HOME/risk.sqlite (or home=...)

caps, review and limits are risk.core.manager's; facts_for reads the portfolio record and the market data store through the adapters.
The caller passes what risk does not own: the cap bucket rules (the metadata config's filter block) and the portfolio config that
names the cost rates, so risk never reads app config."""

import json
import logging
import os
import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import nullcontext
from dataclasses import fields, is_dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from risk.adapters import marketdata as market
from risk.adapters.portfolio import Charges, Record
from risk.core.account import Account, StrategyRef, pin_matches
from risk.core.checks import FALLBACK_BUCKET
from risk.core.figures import risk_figures
from risk.core.manager import LimitsView, Review, Verdict, caps, limits, review
from risk.core.ports import Facts, Holding, ProposedOrder, Surveillance
from risk.errors import Refused
from risk.home import Accepted, NotAccepted, require_accepted, require_code, resolve_home
from risk.store.sqlite import REPO, RiskStore

__all__ = ["Accepted", "Account", "Facts", "FALLBACK_BUCKET", "Holding", "LimitsView", "NotAccepted", "ProposedOrder", "Refused",
           "Review", "StrategyRef", "Surveillance", "Verdict", "accepted", "caps", "code_check", "facts_for", "limits",
           "pin_matches", "record_review", "review", "review_json", "risk_figures"]


def accepted(home: Path | None = None) -> Accepted:
    """The accepted version in force at home (default: RISK_HOME, checked): NotAccepted when account.json or a values file is not
    exactly the last version accepted with `python -m risk accept`; Refused when RISK_HOME is unset or not allowed."""
    return require_accepted(_home(home))


def code_check(accepted: Accepted, fingerprints: Mapping[str, str]) -> None:
    """NotAccepted naming each strategy the account runs whose code fingerprint is not the one recorded at accept: the live, paper
    and shadow runs call it before a session with each loaded strategy's Loaded.fingerprint (the code that will run, from the
    Strategy SDK: strategy -> sha256), and stop with exit 1 on it."""
    require_code(accepted, fingerprints)


def facts_for(portfolio: str, asof: str, holdings_stops: Mapping[str, float | None], *, account: Account, candidates: Iterable[str] = (),
              bucket_rules: Mapping, charges_cfg: Mapping, home_record: Path | None = None, md=None) -> Facts:  # noqa: ANN001 - a marketdata.api.MarketData
    """One portfolio's facts on the session asof (the record as of the end of asof: a rerun of an earlier day sees nothing
    recorded for later days, as the live run's own book). The strategy part only: NAV and cash without the
    own part, whose tickers go in own; holdings at the session's raw close (None when the store has no row: then not in closes)
    with the stop holdings_stops gives (None when absent); closes, ADV (median close x volume over account.liquidity_adv_days rows)
    and buckets (bucket_rules) for every held ticker and every candidate (what the strategy may buy); the surveillance lists and the
    weekly rebalance dates; charges from charges_cfg (the portfolio config naming costsFile and segmentCosts). md: an open
    MarketData (default: opened read-only here and closed after); home_record: the record's home (default: the configured one)."""
    with Record(portfolio, home_record, upto=asof) as record, (nullcontext(md) if md is not None else market.open_market()) as store:
        held = record.tickers()
        tickers = held | frozenset(candidates)
        view = store.as_of(asof)
        with store.reading():
            px = market.prices(view, tickers, asof, account.liquidity_adv_days)
            bucket = market.buckets(view, bucket_rules, tickers)
            surveillance = market.surveillance(view, asof)
        part = record.strategy_part(asof, px.closes, px.last)
        rebalance = market.rebalance_days(view, part.twr[0][0], asof)
    holdings = tuple(Holding(t, q, px.closes.get(t), holdings_stops.get(t)) for t, q in sorted(part.qty.items()))
    return Facts(asof, part.nav, part.cash, holdings, part.own, part.twr, rebalance, px.closes, px.adv_value, bucket, surveillance,
                 Charges(charges_cfg))


IST = ZoneInfo("Asia/Kolkata")  # the day a backup is named for


def review_json(result: Review) -> str:
    """The review as canonical JSON (keys sorted, camelCase field names, sets as sorted lists, no NaN): what record_review stores."""
    return json.dumps(_plain(result), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def record_review(portfolio: str, asof: str, run_id: str, result: Review, *, home: Path | None = None) -> None:
    """Appends the review of portfolio on asof in run run_id to the record at home (default: RISK_HOME, checked). The same review
    again adds nothing; another one for the same portfolio, session and run is Refused."""
    with RiskStore.open(_home(home), readonly=False) as store:
        store.record_review(portfolio, asof, run_id, review_json(result))
        try:  # a failed copy never stops the run: the review is recorded; verify names the newest copy there is
            store.backup(datetime.now(IST).date().isoformat())  # named for the day it is taken: a rerun of an older session is newest
        except (OSError, sqlite3.Error) as exc:
            logging.getLogger("risk").warning("risk.sqlite backup failed: %r", exc)


def _home(home: Path | None) -> Path:
    return resolve_home(os.environ, REPO) if home is None else Path(home)


def _plain(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return {_camel(f.name): _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, set | frozenset):
        return sorted(_plain(v) for v in value)
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part.title() for part in rest)
