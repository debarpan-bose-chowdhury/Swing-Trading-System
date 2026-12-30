"""The adapters and facts_for against a temp portfolio record and a small market data store built from the marketdata suite's fake
market (tests/marketdata/fakes.py): the strategy part only (the own part out of NAV, its tickers in own), the session's raw closes,
a suspended holding (no row today, or none for months), ADV, buckets, surveillance lists and their age, the rebalance dates, the
cost model and the default store (opened at MARKETDATA_HOME)."""

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from marketdata.api import MarketData
from marketdata.storage.duckdb_store import Store
from portfolio.api import Event, RunRecord, charges, open_portfolio
from risk import api
from risk.adapters import marketdata as market
from tests.marketdata.fakes import LAST, Market, ist
from tests.marketdata.test_api import build, config
from tests.risk.factory import account

REPO = Path(__file__).resolve().parents[2]
EARLIER = "2026-12-10"  # a day with older lists than LAST's
RULES = {"minInceptionDays": 30, "capBuckets": [{"name": "LargeCap", "minMarketCap": 1.6e9, "topN": 5},
                                                {"name": "MidCap", "minMarketCap": 1.0e9, "topN": 5}]}
CHARGES_CFG = {"costsFile": str(REPO / "portfolio" / "config" / "costs.json"),
               "segmentCosts": json.loads((REPO / "portfolio" / "config.json").read_text(encoding="utf-8"))["segmentCosts"]}
STOPS = {"S00": 90.0}
LONG_HALT = "2026-08-16"  # S10 has no bars from here: suspended 120 days before LAST, far outside the ADV window read


@pytest.fixture(scope="module")
def fake():
    return Market(ist(LAST), stocks=12, halted={"S09": LAST, "S10": LONG_HALT})  # suspended (no rows from then), still listed


@pytest.fixture(scope="module")
def md_home(tmp_path_factory, fake):
    home = tmp_path_factory.mktemp("store")
    build(home, LAST, market=fake)
    store = Store.open(home, read_only=False, now=lambda: ist(LAST))
    with store.write(None, 2) as w:
        w.upsert_surveillance(pd.DataFrame({"date": [LAST] * 6, "list": ["GSM", "T2T", "BAND", "BAND", "ASM", "ASM"],
                                            "symbol": ["S05", "S06", "S07", "S08", "S10", "S11"],
                                            "stage": ["1", "BE", "5", "20", "1", "0"]}), "nse_site")  # ASM as the provider stores it
        w.upsert_surveillance(pd.DataFrame({"date": [EARLIER], "list": ["ASM"], "symbol": ["S11"], "stage": ["1"]}), "nse_site")
    store.finish_run(2, "ok")
    store.close()
    return home


@pytest.fixture(scope="module")
def md(md_home):
    m = MarketData.open(md_home, config() | {"liveBuckets": RULES})
    yield m
    m.close()


def close(fake: Market, symbol: str, day: str) -> float:
    b = fake.bars
    return float(b[(b.symbol == symbol) & (b.date == day)].close.iloc[0])


def run(n: int) -> RunRecord:
    return RunRecord(f"r{n}", "sync", "t", "t", "ok", {})


def buy(t: str, qty: int, price: float, part: str = "strategy") -> Event:
    return Event("live", part, "2026-12-01", "Buy", f"B-{t}-{part}", {"ticker": t, "qty": qty, "price": price, "charges": 0.0,
                                                                       "cashDelta": -qty * price}, "FILL")


def valued(day: str, nav: float, twr: float, key: str) -> Event:
    return Event("live", "strategy", day, "Valued", key, {"closes": {}, "positionsValue": 0.0, "nav": nav, "flow": 0.0, "twrIndex": twr}, "MANUAL")


@pytest.fixture
def record(tmp_path, fake):
    """live: 100,000 opened on 12-01; strategy buys 10 S00 and 5 S09, own buys 3 S04; Valued rows on 12-01 and 12-11, a deposit of
    5,000 on LAST and an earlier run's Valued row on LAST (ignored: the review computes LAST's point itself)."""
    home = tmp_path / "record"
    events = [Event("live", "strategy", "2026-12-01", "CashFlow", "OPEN", {"type": "OPENING", "amount": 100_000.0}, "MANUAL"),
              buy("S00", 10, 100.0), buy("S09", 5, 150.0), buy("S04", 3, 120.0, part="own"),
              valued("2026-12-01", 100_000.0, 1.0, "V1"), valued("2026-12-11", 102_000.0, 1.02, "V2"),
              Event("live", "strategy", LAST, "CashFlow", "DEP", {"type": "DEPOSIT", "amount": 5_000.0}, "MANUAL"),
              valued(LAST, 1.0, 9.9, "V3")]
    with open_portfolio("live", home, readonly=False) as p:
        p.record(events, run(1))
    return home


def facts(record, md, **kw):
    kw = {"account": account(), "candidates": ("S01", "S02", "NOPE"), "charges_cfg": CHARGES_CFG, **kw}
    return api.facts_for("live", LAST, STOPS, home_record=record, md=md, **kw)


def test_facts_are_the_strategy_part_at_the_sessions_raw_closes(record, md, fake):
    f = facts(record, md)
    s00, s09_last = close(fake, "S00", LAST), close(fake, "S09", "2026-12-11")
    cash = 100_000.0 - 10 * 100.0 - 5 * 150.0 + 5_000.0
    assert (f.asof, f.cash) == (LAST, cash)
    assert f.nav == pytest.approx(cash + 10 * s00 + 5 * s09_last)  # S09 has no row today: valued at its last close; S04 is the own part's
    assert f.own == frozenset({"S04"})
    assert [(h.ticker, h.qty, h.close, h.stop) for h in f.holdings] == [("S00", 10, s00, 90.0), ("S09", 5, None, None)]
    assert [h.mark for h in f.holdings] == pytest.approx([s00, s09_last])  # the price NAV values each at
    assert dict(f.closes) == {"S00": s00, "S01": close(fake, "S01", LAST), "S02": close(fake, "S02", LAST)}  # no S09 (no row), no NOPE


def test_twr_is_the_records_index_then_the_sessions_point(record, md):
    f = facts(record, md)
    assert f.twr[:2] == (("2026-12-01", 1.0), ("2026-12-11", 1.02))
    assert f.twr[2][0] == LAST and f.twr[2][1] == pytest.approx(1.02 * (f.nav - 5_000.0) / 102_000.0)  # the deposit is no gain
    assert f.rebalance_days == frozenset({"2026-12-04", "2026-12-11"})  # 12-18, the week's own, is after the session


def test_a_record_with_no_index_yet_starts_at_one(tmp_path, md):
    home = tmp_path / "fresh"
    with open_portfolio("live", home, readonly=False) as p:
        p.record([Event("live", "strategy", LAST, "CashFlow", "OPEN", {"type": "OPENING", "amount": 50_000.0}, "MANUAL")], run(1))
    f = facts(home, md, candidates=())
    assert (f.nav, f.cash, f.holdings, f.own, f.twr, dict(f.closes)) == (50_000.0, 50_000.0, (), frozenset(), ((LAST, 1.0),), {})
    assert f.rebalance_days == frozenset()


def test_adv_is_the_median_traded_value_of_the_last_rows(record, md, fake):
    f = facts(record, md, account=account(liquidity={"advDays": 5, "maxParticipationPct": {"LargeCap": 0.01, "MidCap": 0.01, "SmallCap": 0.005}}))
    b = fake.bars
    for t in ("S00", "S01", "S09"):
        rows = b[(b.symbol == t) & (b.date <= LAST)].tail(5)
        assert f.adv_value[t] == pytest.approx(float((rows.close * rows.volume).median())), t
    assert "NOPE" not in f.adv_value


def test_buckets_come_from_the_stores_live_caps(record, md):
    f = facts(record, md)
    live = md.as_of(LAST).universe("live", RULES)
    expected = {t: b for b, names in live.items() for t in names if t in {"S00", "S09", "S01", "S02"}}
    assert dict(f.bucket) == expected and set(f.bucket.values()) <= {"LargeCap", "MidCap"}


def test_surveillance_lists_by_name_with_bands_and_age(record, md):
    s = facts(record, md).surveillance
    assert (s.asof, s.age_days) == (LAST, 0)
    assert dict(s.exit_lists) == {"ASM": frozenset({"S10", "S11"}), "GSM": frozenset({"S05"}), "T2T": frozenset({"S06"})}
    # every ASM name blocks entry, S11 too (stage 0: NSE's stage was unreadable), the backtest's rule too (Surveillance.of)
    assert s.entry_blocked == frozenset({"S05", "S06", "S10", "S11"}) and dict(s.band_pct) == {"S07": 5.0, "S08": 20.0}
    older = market.surveillance(md.as_of("2026-12-11"), "2026-12-11")
    assert (older.asof, older.age_days, dict(older.exit_lists)) == (EARLIER, 1, {"ASM": frozenset({"S11"})})


def test_no_lists_stored_is_undated(md):
    assert market.surveillance(md.as_of("2026-06-01"), "2026-06-01") == market.NO_LISTS


def test_charges_wrap_the_records_cost_model(record, md):
    model, f = charges(CHARGES_CFG), facts(record, md)
    assert f.charges.buy(100_000.0) == model.total("BUY", 100_000.0) > 0
    assert f.charges.sell(100_000.0) == model.total("SELL", 100_000.0) > f.charges.buy(100_000.0)  # STT on the sale


def test_facts_feed_a_review(record, md):
    """A suspended holding: no forced sell priced on a missing close, the holding kept and NO_ROW named (Review Focus 4)."""
    result = api.review(account(), [], facts(record, md))
    assert "NO_ROW:S09" in result.warnings and all(v.ticker != "S09" for v in result.verdicts)


def test_facts_for_leaves_a_given_store_open(record, md):
    facts(record, md)
    assert md.date == LAST


def test_a_holding_suspended_for_months_is_valued_at_its_last_close(tmp_path, md, fake):
    """S10 last traded 120 days ago, outside the ADV window: its NAV is its last traded close, never its average cost, and it has no close today."""
    home = tmp_path / "halted"
    with open_portfolio("live", home, readonly=False) as p:
        p.record([Event("live", "strategy", "2026-05-04", "CashFlow", "OPEN", {"type": "OPENING", "amount": 50_000.0}, "MANUAL"),
                  Event("live", "strategy", "2026-05-04", "Buy", "B-S10", {"ticker": "S10", "qty": 4, "price": 1.0, "charges": 0.0,
                                                                          "cashDelta": -4.0}, "FILL")], run(1))
    b = fake.bars
    rows = b[(b.symbol == "S10") & (b.date < LONG_HALT)]
    last_day, last_close = str(rows.date.iloc[-1]), float(rows.close.iloc[-1])
    assert (pd.Timestamp(LAST) - pd.Timestamp(last_day)).days >= 120 and last_close != 1.0
    f = facts(home, md, candidates=())
    assert f.nav == pytest.approx(49_996.0 + 4 * last_close)
    assert [(h.ticker, h.close) for h in f.holdings] == [("S10", None)] and "S10" not in f.closes
    assert f.adv_value["S10"] > 0  # its last traded days, however old, as the backtest counts them


def test_facts_for_opens_the_store_at_marketdata_home_by_default(record, md, md_home, monkeypatch):
    monkeypatch.setenv("MARKETDATA_HOME", str(md_home))
    kw = {"account": account(), "candidates": ("S01",), "charges_cfg": CHARGES_CFG}
    own = api.facts_for("live", LAST, STOPS, home_record=record, **kw)
    given = api.facts_for("live", LAST, STOPS, home_record=record, md=md, **kw)
    assert (own.nav, own.holdings, dict(own.closes), dict(own.adv_value), dict(own.bucket), own.surveillance) == (
        given.nav, given.holdings, dict(given.closes), dict(given.adv_value), dict(given.bucket), given.surveillance)


def test_facts_for_replays_the_book_once(record, md, monkeypatch):
    from portfolio.api import Portfolio

    calls, book = [], Portfolio.book
    monkeypatch.setattr(Portfolio, "book", lambda self, upto=None: calls.append(upto) or book(self, upto))
    facts(record, md)
    assert calls == [LAST]  # once, as of the end of the session


def test_facts_for_leaves_out_what_the_record_holds_for_a_later_day(record, md):
    """A rerun of an earlier day (the live run's rule): a deposit and a buy dated after the session are not in its facts."""
    before = facts(record, md)
    later = (date.fromisoformat(LAST) + timedelta(days=3)).isoformat()
    with open_portfolio("live", record, readonly=False) as p:
        p.record([Event("live", "strategy", later, "CashFlow", "DEP2", {"type": "DEPOSIT", "amount": 7_000.0}, "MANUAL"),
                  Event("live", "strategy", later, "Buy", "LATE", {"ticker": "S01", "qty": 2, "price": 10.0, "charges": 0.0,
                                                                "cashDelta": -20.0}, "FILL")], run(7))
    after = facts(record, md)
    assert (after.nav, after.cash, after.holdings) == (before.nav, before.cash, before.holdings)


def test_an_asm_name_is_blocked_whatever_its_stage_reads():
    from risk.core.ports import Surveillance
    surv = Surveillance.of("2026-12-22", {"ASM": {"AAA": "II", "BBB": "2", "CCC": "1.0", "DDD": 1.0, "EEE": "1.5", "FFF": "0"}, "GSM": {}}, 0)
    assert surv.entry_blocked == {"AAA", "BBB", "CCC", "DDD", "EEE", "FFF"}


def test_unknown_symbols_are_those_the_store_never_listed(md_home, monkeypatch):
    monkeypatch.setattr(market, "open_market", lambda: MarketData.open(md_home, config() | {"liveBuckets": RULES}))
    assert market.unknown_symbols(["S01", "S99", "NOPE"]) == ["NOPE", "S99"]
    monkeypatch.setattr(market, "open_market", lambda: (_ for _ in ()).throw(FileNotFoundError("no store")))
    with pytest.raises(market.Refused, match=r"the market data store does not open \(FileNotFoundError\): the symbols were not checked"):
        market.unknown_symbols(["S01"])


def test_adv_looks_back_as_far_as_it_needs_like_the_backtest():
    """Suite 4: a stock back after eight months without a trade had its ADV over its few new days alone."""
    rows = [("AAA", f"2026-04-{d:02d}", 100.0, 10) for d in range(1, 21)] + [("AAA", "2026-12-29", 100.0, 90)]
    bars = pd.DataFrame(rows, columns=["symbol", "date", "close", "volume"])
    view = type("View", (), {"bars": lambda self, names, start, end, adjust: bars[(bars.date >= (start or "")) & (bars.date <= end)]})()
    got = market.prices(view, ["AAA"], "2026-12-29", 20)
    assert (got.adv_value["AAA"], got.closes["AAA"], got.last["AAA"]) == (1000.0, 100.0, 100.0)
