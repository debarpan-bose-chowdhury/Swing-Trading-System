"""Login refusals that outlast a run: a refused SmartAPI login is stored and skipped by later runs until clear_refusal, a session
refused after a re-login is not kept, and one refusal latches the SmartAPI instance every step of the run shares. No socket opens and
nothing sleeps."""

import json
import logging

import pytest

from marketdata.config import CalendarRef, build_sources, load_config
from marketdata.errors import SourceError
from marketdata.providers.smartapi import LOGIN
from marketdata.services.history import standing_refusals
from marketdata.services.update import clear_refusal, run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import FIRST, INDICES, Market, ist, seed, sources
from tests.marketdata.test_smartapi import ENV, FIXTURES, SECRETS, SmartSession, error


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    return c


def setup(tmp_path, now, through):
    store = Store.open(tmp_path / "home", read_only=False)
    market = Market(now)
    seed(store, market, through)
    return store, market, sources(market)


def bars_fail(name: str):
    def fail(method, *args):
        if method == "bars":
            raise SourceError(name, "HTTP 404", 404)

    return fail


def test_refused_login_skipped_until_cleared(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-11"), through="2026-12-10")
    src["smartapi"].credentials = ("ANGEL_API_KEY",)
    src["smartapi"].refused = "login refused: AB1050"
    r = run_update(cfg, ist("2026-12-11"), src, store, env={})
    refused = store.issues().query("kind == 'source_refused'")
    assert list(refused.source) == ["smartapi"] and refused.detail.iloc[0].startswith("login refused: AB1050")
    assert "clear-refusal smartapi" in r.summary
    assert standing_refusals(store) == {"smartapi": "login refused: AB1050; skipped until cleared (on 2026-12-11)"}

    later = sources(Market(ist("2026-12-14")))
    later["smartapi"].credentials = ("ANGEL_API_KEY",)
    later["nse_files"].fail = bars_fail("nse_files")
    r2 = run_update(cfg, ist("2026-12-14"), later, store, env={}, sleep=lambda s: None)
    assert r2.sessions == ["2026-12-14"] and not later["smartapi"].calls  # skipped: yahoo filled the day
    assert "smartapi is skipped: its login was refused" in r2.summary
    assert len(store.issues().query("kind == 'source_refused'")) == 1  # not stored again

    assert clear_refusal(store, "smartapi") and standing_refusals(store) == {}
    assert not clear_refusal(store, "smartapi")


def test_session_refused_after_a_relogin_is_not_kept(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-11"), through="2026-12-10")
    src["smartapi"].credentials = ("ANGEL_API_KEY",)
    src["smartapi"].refused = "session refused after a re-login: AG8001"  # it logged in: trying again costs no refused login
    r = run_update(cfg, ist("2026-12-11"), src, store, env={})
    assert standing_refusals(store) == {} and "clear-refusal" not in r.summary


def _scrips() -> bytes:
    rows = json.loads((FIXTURES / "OpenAPIScripMaster.json").read_bytes())
    rows += [{"token": str(9000 + n), "symbol": f"S{n:02d}-EQ", "name": f"S{n:02d}", "lotsize": "1", "instrumenttype": "", "exch_seg": "NSE",
              "tick_size": "5.000000"} for n in range(40)]  # fmt: skip
    return json.dumps(rows).encode()


def test_smartapi_refused_once_per_run_and_shared_by_steps(tmp_path, cfg, caplog):
    for dataset in ("dailyBars", "indexBars"):  # this test's order: smartapi is asked in both steps before yahoo
        cfg["sources"][dataset]["order"] = ["nse_files", "smartapi", "yahoo"]
    store, market, fakes = setup(tmp_path, ist("2026-12-14"), through="2026-12-11")
    session = SmartSession(logins=[error("AB7001", "Invalid MPIN")], scrips=_scrips())
    t, records = [0.0], []
    built = build_sources(cfg, ENV, calendar=CalendarRef(market.calendar), now=lambda: ist("2026-12-14"), on_call=records.append,
                          session=session, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))  # fmt: skip
    built.registry.update({k: v for k, v in fakes.items() if k != "smartapi"})
    fakes["nse_files"].fail = lambda m, *a: (_ for _ in ()).throw(SourceError("nse_files", "HTTP 500", 500)) if m in ("bars", "index_bars") else None
    caplog.set_level(logging.DEBUG)
    r = run_update(cfg, ist("2026-12-14"), built, store, env=ENV, sleep=lambda s: None)
    assert len(session.urls(LOGIN)) == 1  # the bars step's refusal latched the instance the index step used too
    assert r.sessions == ["2026-12-14"] and set(store.bars(None, "2026-12-14", "2026-12-14").source) <= {"yahoo", "nse_files"}
    refused = store.issues().query("kind == 'source_refused'")
    assert list(refused.source) == ["smartapi"] and "AB7001" in refused.detail.iloc[0]
    asked = store.issues().query("kind == 'source_failed' and source == 'smartapi'")
    assert len(asked) == 2 and set(asked.detail) == {"smartapi: login refused: AB7001"}  # once in the bars step, once in the index step
    text = " ".join([*store.issues().detail, r.summary, caplog.text, *(rec.url for rec in records)])
    assert not [s for s in SECRETS if s in text]
