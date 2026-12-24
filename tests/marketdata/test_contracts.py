"""The derivatives seam (architecture.md §9): the ContractMaster port and the contractBars data set in the router, the update's contracts step
(its empty default order, the underlying aliases, the index-style check, failover and failures), and kind= with open_interest in the
read API. A fake F&O source over the fake market; no socket opens and nothing sleeps."""

import json
import socket

import pandas as pd
import pytest

from marketdata import api
from marketdata.api import LONG_COLS, MarketData
from marketdata.config import load_config, underlying_aliases
from marketdata.core import models
from marketdata.core.models import BAR_COLS, Instrument, SourceLimits
from marketdata.core.ports import ContractMaster, DailyBars
from marketdata.errors import NotPublished, SourceError
from marketdata.services import contracts as contract_step
from marketdata.services import update as update_module
from marketdata.services.routing import Router
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import FIRST, INDICES, Market, ist, seed, sources

NOW = ist("2026-12-14")
WEEK = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
EXPIRY = "2026-12-29"
FUT, OPT = "NIFTY26DECFUT", "NIFTY26DEC26000CE"


class Fno:
    """A fake F&O day file: a NIFTY future and a call option, named as NSE's F&O files name the Nifty 50 ("NIFTY"). fail(method, day)
    may raise; bad: (symbol, day) served with high below low; jump: (symbol, day) whose close jumps 80% (an option does)."""

    credentials, whole_market = (), True

    def __init__(self, name: str = "fno", *, underlying: str = "NIFTY", fail=None, bad=(), jump=()):
        self.name, self.underlying, self.fail, self.bad, self.jump = name, underlying, fail, set(bad), set(jump)
        self.limits = SourceLimits(calls_per_second=1.0)
        self.calls: list[tuple] = []

    def _call(self, method: str, day: str) -> None:
        self.calls.append((method, day))
        if self.fail is not None:
            self.fail(method, day)

    def contracts(self, as_of: str) -> list[Instrument]:
        self._call("contracts", as_of)
        terms = {"segment": "FO", "underlying": self.underlying, "expiry": EXPIRY, "lot_size": 75, "tick_size": 0.05}
        return [Instrument(symbol=FUT, kind="future", **terms), Instrument(symbol=OPT, kind="option", strike=26000.0, option_type="CE", **terms)]

    @staticmethod
    def oi(symbol: str, day: str) -> int:
        return (1_000_000 if symbol == FUT else 250_000) + 1_000 * WEEK.index(day)

    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        self._call("bars", day)
        rows = []
        for symbol, base in ((FUT, 26100.0), (OPT, 180.0)):
            c = (base + WEEK.index(day)) * (1.8 if (symbol, day) in self.jump else 1)
            high, low = (c - 3, c + 3) if (symbol, day) in self.bad else (c + 2, c - 2)
            rows.append((symbol, day, c - 1, high, low, c, None, 1000, c * 1000, self.oi(symbol, day)))
        df = pd.DataFrame(rows, columns=list(BAR_COLS))
        return df if symbols is None else df[df.symbol.isin(symbols)].reset_index(drop=True)

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        frames = [self.bars(d, [symbol]) for d in WEEK if start <= d <= end]
        return pd.concat(frames, ignore_index=True)

    def asked(self, method: str) -> list[str]:
        return [day for m, day in self.calls if m == method]


def raising(exc, method):
    def fail(m, day):
        if m == method:
            raise exc

    return fail


@pytest.fixture(autouse=True)
def no_socket(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKETDATA_HOME", str(tmp_path / "home"))
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    return c


def with_fno(cfg: dict, *names: str) -> dict:
    cfg["sources"]["contractMaster"] = {"order": list(names), "chosen": False}
    cfg["sources"]["contractBars"] = {"order": list(names), "chosen": False}
    return cfg


def update(home, cfg, *fno, now=NOW, seeded=True):
    store = Store.open(home, read_only=False)
    market = Market(now)
    if seeded:
        seed(store, market, "2026-12-07")
    try:
        return run_update(cfg, now, {**sources(market), **{f.name: f for f in fno}}, store, env={}), store
    finally:
        store.close()


def reopen(home) -> Store:
    return Store.open(home, read_only=True)


# ---------------------------------------------------------------------------------------------------- config and routing


def test_config_fetches_no_contracts_unless_an_overlay_names_their_sources(tmp_path):
    cfg = load_config(env={})
    assert "contractMaster" not in cfg["sources"] and "contractBars" not in cfg["sources"]  # no order: nothing fetched
    extra = tmp_path / "mine.json"
    block = {"order": ["fno"], "chosen": False}
    extra.write_text(json.dumps({"sources": {"contractMaster": block, "contractBars": block}}), encoding="utf-8")
    mine = load_config(extra, env={})
    assert mine["sources"]["contractMaster"] == block and mine["sources"]["contractBars"] == block
    assert mine["sources"]["dailyBars"] == cfg["sources"]["dailyBars"]
    for bad in ({"contractMaster": {"chosen": False}}, {"contractMaster": {"order": [], "chose": False}}, {"contractSettle": block}):
        extra.write_text(json.dumps({"sources": bad}), encoding="utf-8")
        with pytest.raises(ValueError, match="sources.contract"):
            load_config(extra, env={})
    assert cfg["underlyingAliases"] is None
    assert underlying_aliases(cfg) == {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}
    assert underlying_aliases({**cfg, "underlyingAliases": {"FINNIFTY": "NIFTY FIN SERVICE"}}) == {"FINNIFTY": "NIFTY FIN SERVICE"}


def test_config_refuses_underlying_aliases_that_do_not_map_names_to_names(tmp_path):
    extra = tmp_path / "mine.json"
    for good in (None, {}, {"FINNIFTY": "NIFTY FIN SERVICE"}):
        extra.write_text(json.dumps({"underlyingAliases": good}), encoding="utf-8")
        assert load_config(extra, env={})["underlyingAliases"] == good
    for bad in (["NIFTY", "NIFTY 50"], "NIFTY 50", {"NIFTY": 50}, {"NIFTY": None}, {"NIFTY": ""}, {"": "NIFTY 50"}):
        extra.write_text(json.dumps({"underlyingAliases": bad}), encoding="utf-8")
        with pytest.raises(ValueError, match="^config underlyingAliases must"):
            load_config(extra, env={})


def test_contract_kinds_are_defined_once_in_the_core_models():
    assert models.CONTRACT_KINDS == ("future", "option")
    assert api.CONTRACT_KINDS is models.CONTRACT_KINDS and contract_step.CONTRACT_KINDS is models.CONTRACT_KINDS


def test_router_fails_over_for_the_contract_list_and_tags_contract_bars():
    broken, good = Fno("a", fail=raising(SourceError("a", "down"), "contracts")), Fno("b")
    assert isinstance(good, ContractMaster) and isinstance(good, DailyBars)
    router = Router({"a": broken, "b": good}, {"contractMaster": ["a", "b"], "contractBars": ["a", "b"]}, quality={})
    got = router.fetch("contractMaster", WEEK[0])
    assert got.source == "b" and [i.symbol for i in got.data] == [FUT, OPT]
    assert [r.rule for r in got.rejections] == ["source_failed"]
    bars = router.fetch("contractBars", WEEK[0], [OPT])
    assert bars.source == "a" and bars.data.symbol.tolist() == [OPT] and set(bars.data.source) == {"a"}


def test_router_takes_the_next_source_after_an_empty_contract_list():
    class Empty(Fno):
        def contracts(self, as_of):
            self._call("contracts", as_of)
            return []

    router = Router({"a": Empty("a"), "b": Fno("b")}, {"contractMaster": ["a", "b"]}, quality={})
    got = router.fetch("contractMaster", WEEK[0])
    assert got.source == "b" and [r.rule for r in got.rejections] == ["source_empty"]


# ---------------------------------------------------------------------------------------------------- the update's step


def test_empty_contract_order_adds_no_call_and_no_row(tmp_path, cfg):
    fno = Fno()
    with_fno_result, _ = update(tmp_path / "with", cfg, fno)
    plain_result, _ = update(tmp_path / "plain", cfg)
    assert fno.calls == []
    assert (with_fno_result.status, with_fno_result.sessions, with_fno_result.failed) == (plain_result.status, plain_result.sessions, [])
    a, b = reopen(tmp_path / "with"), reopen(tmp_path / "plain")
    try:
        assert a.instruments().drop(columns="instrument_id").equals(b.instruments().drop(columns="instrument_id"))
        assert len(a.bars(None, None, None)) == len(b.bars(None, None, None))
        assert a.issues().kind.tolist() == b.issues().kind.tolist()
        assert a.mark("contracts") is None and a.instruments("future").empty and a.instruments("option").empty
    finally:
        a.close()
        b.close()
    assert "contract" not in with_fno_result.summary.lower()


@pytest.mark.parametrize("only", ["contractMaster", "contractBars"])
def test_one_contract_order_alone_asks_nothing_and_marks_nothing(tmp_path, cfg, only):
    fno = Fno()
    cfg["sources"][only] = {"order": ["fno"], "chosen": False}
    result, _ = update(tmp_path / "home", cfg, fno)
    assert (result.status, result.failed, fno.calls) == ("ok", [], [])
    store = reopen(tmp_path / "home")
    try:
        assert store.mark("contracts") is None and store.instruments("future").empty and store.instruments("option").empty
    finally:
        store.close()

    again, _ = update(tmp_path / "home", with_fno(cfg, "fno"), fno, seeded=False)  # both orders now: the bars come with every list
    assert again.status == "ok" and fno.asked("contracts") == fno.asked("bars") == [WEEK[-1]]


def test_switching_fno_on_when_the_stocks_are_current_collects_the_newest_session(tmp_path, cfg):
    plain, _ = update(tmp_path / "home", cfg)
    assert plain.status == "ok"
    fno = Fno()
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), fno, seeded=False)
    assert (result.status, result.failed) == ("ok", [])
    assert fno.asked("contracts") == [WEEK[-1]] and fno.asked("bars") == [WEEK[-1]]
    store = reopen(tmp_path / "home")
    try:
        assert store.mark("contracts") == WEEK[-1]
        assert store.bars(store.instruments("option").instrument_id.tolist(), None, None).date.tolist() == [WEEK[-1]]
    finally:
        store.close()


def test_bars_that_match_none_of_the_listed_contracts_fail_the_step_and_keep_the_session(tmp_path, cfg):
    class Renamed(Fno):
        renamed = True

        def bars(self, day, symbols):
            df = super().bars(day, None)
            return df.assign(symbol=df.symbol + "-X") if self.renamed else df[df.symbol.isin(symbols)].reset_index(drop=True)

    fno = Renamed()
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), fno)
    assert result.status == "partial" and result.sessions == WEEK
    assert len(result.failed) == 1 and result.failed[0].startswith(f"contractMaster: StepFailed: no bars for the listed contracts on {WEEK[0]} from fno")
    store = reopen(tmp_path / "home")
    try:
        assert store.mark("contracts") == "2026-12-07" and store.instruments("option").empty  # the session stays to fetch
    finally:
        store.close()

    fno.renamed = False  # a later good run catches every session up
    again, _ = update(tmp_path / "home", cfg, fno, seeded=False)
    assert (again.status, again.failed) == ("ok", [])
    store = reopen(tmp_path / "home")
    try:
        assert store.mark("contracts") == WEEK[-1]
        assert store.bars(store.instruments("option").instrument_id.tolist(), None, None).date.tolist() == WEEK
    finally:
        store.close()


def test_the_contracts_step_runs_after_the_total_return_step(tmp_path, cfg, monkeypatch):
    seen = []
    for module, name in ((update_module.actions, "actions_step"), (update_module.reference, "tri_step"), (update_module.contracts, "contracts_step")):
        original = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, _fn=original, _name=name: (seen.append(_name), _fn(*a))[1])
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), Fno())
    assert result.status == "ok" and seen == ["actions_step", "tri_step", "contracts_step"]


def test_update_stores_the_contracts_and_their_bars_under_the_aliased_underlying(tmp_path, cfg):
    fno = Fno()
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), fno)
    assert (result.status, result.sessions, result.failed) == ("ok", WEEK, [])
    assert fno.asked("contracts") == WEEK and fno.asked("bars") == WEEK  # the sessions this run caught up, oldest first
    store = reopen(tmp_path / "home")
    try:
        nifty = store.instruments("index").set_index("symbol").instrument_id["NIFTY 50"]
        contracts = pd.concat([store.instruments("future"), store.instruments("option")])
        assert contracts.symbol.tolist() == [FUT, OPT] and set(contracts.underlying_id) == {nifty} and set(contracts.underlying) == {"NIFTY 50"}
        assert "NIFTY" not in set(store.instruments().symbol)  # no second Nifty
        bars = store.bars(contracts.instrument_id.tolist(), None, None)
        assert len(bars) == 10 and bars.open_interest.tolist() == [Fno.oi(s, d) for s in (FUT, OPT) for d in WEEK]
        assert set(bars.source) == {"fno"} and store.mark("contracts") == WEEK[-1]
    finally:
        store.close()
    assert f"contractMaster: {WEEK[0]} .. {WEEK[-1]}" in result.summary

    again, _ = update(tmp_path / "home", cfg, fno, seeded=False)
    assert again.status == "ok" and fno.asked("contracts") == WEEK  # nothing asked twice


def test_unknown_underlying_is_refused_with_an_issue_and_the_others_stored(tmp_path, cfg):
    class Mixed(Fno):
        def contracts(self, as_of):
            return [*super().contracts(as_of), Instrument(symbol="XYZ26DECFUT", kind="future", segment="FO", underlying="XYZ", expiry=EXPIRY)]

    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), Mixed())
    assert result.status == "ok"
    store = reopen(tmp_path / "home")
    try:
        assert store.instruments("future").symbol.tolist() == [FUT]
        refused = store.issues(kinds=["instrument_refused"])
        assert set(refused.symbol) == {"XYZ26DECFUT"} and len(refused) == len(WEEK)
    finally:
        store.close()


def test_a_session_whose_contracts_are_all_refused_fails_the_step_and_keeps_the_session(tmp_path, cfg):
    """Final review M-6: when the store refuses every listed contract (an underlying no alias maps), nothing was stored and the
    session was still marked done, so it was never asked again."""
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), Fno(underlying="XYZ"))
    assert result.status == "partial" and len(result.failed) == 1
    assert result.failed[0].startswith(f"contractMaster: StepFailed: the store took none of the 2 listed contracts on {WEEK[0]}")
    store = reopen(tmp_path / "home")
    try:
        assert store.mark("contracts") == "2026-12-07" and store.instruments("future").empty and store.instruments("option").empty
        assert set(store.issues(kinds=["instrument_refused"]).symbol) == {FUT, OPT}  # the reason stays on record
    finally:
        store.close()


def test_contract_bars_get_an_index_style_check_not_the_stock_jump_rule(tmp_path, cfg):
    fno = Fno(bad={(FUT, WEEK[2])}, jump={(OPT, WEEK[3])})
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), fno)
    assert result.status == "ok"
    store = reopen(tmp_path / "home")
    try:
        ids = dict(zip(*[pd.concat([store.instruments("future"), store.instruments("option")])[c] for c in ("symbol", "instrument_id")], strict=True))
        bars = store.bars(list(ids.values()), None, None)
        assert bars[bars.symbol == FUT].date.tolist() == [d for d in WEEK if d != WEEK[2]]
        assert bars[bars.symbol == OPT].date.tolist() == WEEK  # an 80% jump is kept: no stock rule for a contract
        bad = store.issues(kinds=["CONTRACT_BAR"])
        assert (bad.symbol.tolist(), bad.date.tolist(), bad.source.tolist()) == ([FUT], [WEEK[2]], ["fno"])
    finally:
        store.close()


def test_a_failing_contract_source_fails_over_to_the_next(tmp_path, cfg):
    down = Fno("down", fail=raising(SourceError("down", "503"), "contracts"))
    result, _ = update(tmp_path / "home", with_fno(cfg, "down", "fno"), down, Fno())
    assert (result.status, result.failed) == ("ok", [])
    store = reopen(tmp_path / "home")
    try:
        assert len(store.instruments("option")) == 1 and store.mark("contracts") == WEEK[-1]
        assert set(store.issues(kinds=["source_failed"]).source) == {"down"}
    finally:
        store.close()


def test_no_contract_source_fails_only_its_step_not_the_stocks_or_indices(tmp_path, cfg):
    fno = Fno(fail=raising(SourceError("fno", "503"), "contracts"))
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), fno)
    assert result.status == "partial" and result.sessions == WEEK
    assert len(result.failed) == 1 and result.failed[0].startswith("contractMaster: StepFailed")
    store = reopen(tmp_path / "home")
    try:
        assert store.last_session("bars") == WEEK[-1] and store.newest_bar(store.instruments("index").instrument_id.iloc[0]) == WEEK[-1]
        assert store.instruments("future").empty and store.mark("contracts") == "2026-12-07"  # where collecting starts: kept for the next run
    finally:
        store.close()

    fno.fail = None  # the next run catches the contracts up from where they stopped
    again, _ = update(tmp_path / "home", cfg, fno, seeded=False)
    assert again.status == "ok" and fno.asked("bars") == WEEK


def test_contract_bars_not_published_wait_for_the_next_run(tmp_path, cfg):
    def late(method, day):
        if method == "bars" and day == WEEK[-1]:
            raise NotPublished("fno", "not out")

    fno = Fno(fail=late)
    result, _ = update(tmp_path / "home", with_fno(cfg, "fno"), fno)
    assert (result.status, result.failed) == ("ok", [])
    assert f"contractMaster: {WEEK[-1]} not published yet" in result.summary
    store = reopen(tmp_path / "home")
    try:
        assert store.mark("contracts") == WEEK[-2] and len(store.bars(store.instruments("option").instrument_id.tolist(), None, None)) == 4
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------------- the read API


@pytest.fixture
def md(tmp_path, cfg):
    update(tmp_path / "home", with_fno(cfg, "fno"), Fno())
    with MarketData.open(tmp_path / "home", cfg) as m:
        yield m


def test_bars_and_panel_read_contracts_by_kind_with_open_interest(md):
    opt = md.bars([OPT], kind="option")
    assert opt.columns.tolist() == [*LONG_COLS, "open_interest"] and opt.date.tolist() == WEEK
    assert opt.open_interest.tolist() == [Fno.oi(OPT, d) for d in WEEK]
    assert md.bars([FUT], kind="future").open_interest.tolist() == [Fno.oi(FUT, d) for d in WEEK]
    assert md.bars(None, WEEK[0], WEEK[-1], kind="option").symbol.unique().tolist() == [OPT]
    assert md.bars([OPT]).empty and md.bars([OPT]).columns.tolist() == LONG_COLS  # the default stays the stock market
    assert md.bars(["S05"]).columns.tolist() == LONG_COLS
    assert md.bars(["NIFTY 50"], kind="index").columns.tolist() == LONG_COLS
    close = md.panel("close", [OPT], kind="option")
    assert close.index.tolist() == WEEK and close[OPT].tolist() == opt.close.tolist()
    assert md.panel("open_interest", [FUT], kind="future")[FUT].tolist() == [Fno.oi(FUT, d) for d in WEEK]
    assert md.panel("close", [OPT]).columns.tolist() == []
    with pytest.raises(ValueError, match="kind"):
        md.bars([OPT], kind="opt")
    with pytest.raises(ValueError, match="kind"):
        md.panel("close", [OPT], kind="opt")
    with pytest.raises(ValueError, match="open_interest"):
        md.panel("open_interest", ["S05"])


def test_instruments_finds_contracts_by_the_alias_or_the_stored_name(md):
    by_alias = md.instruments(kind="option", underlying="NIFTY", expiry=EXPIRY)
    assert by_alias.symbol.tolist() == [OPT] and by_alias.underlying.tolist() == ["NIFTY 50"]
    assert md.instruments(kind="future", underlying="NIFTY 50").symbol.tolist() == [FUT]
    assert "NIFTY" not in set(md.instruments("index").symbol)
