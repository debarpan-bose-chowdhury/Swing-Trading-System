"""Splits seen only in the prices, demergers, crashes, one event dated twice, special sessions and funds (defects D19 to D23 and D28 of
PR 39's second test round). The news is faked: `says` sets what it answers."""

import dataclasses

import pandas as pd
import pytest

import news.api
from marketdata.api import MarketData
from marketdata.config import load_config
from marketdata.core.calendar import SPECIAL_SESSIONS, Calendar
from marketdata.core.models import Action, Instrument
from marketdata.core.universe import FUND_ISIN
from marketdata.providers.nse_site import parse_subject
from marketdata.providers.yahoo import Yahoo
from marketdata.read.report import health, verdict
from marketdata.services.actions import measured, twins
from marketdata.services.recheck import add_action, plan, run_recheck
from marketdata.services.run import next_run_id
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from news.api import Verdict
from tests.marketdata.fakes import FIRST, HOLIDAY, INDICES, SPECIAL, Market, isin, ist, seed, sources
from tests.marketdata.test_yahoo import Download, frame, grouped

DAY, BEFORE, NOW = "2026-12-09", "2026-12-08", ist("2026-12-14")


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    return c


@pytest.fixture
def says(monkeypatch):
    asked = []

    def set_answer(kind=None, confidence=0.0):
        monkeypatch.setattr(news.api, "verify", lambda claim: (asked.append(claim), Verdict(kind, confidence))[1])
        return asked

    set_answer()
    return set_answer


def market_with_fall(k: float, symbol: str = "S05") -> Market:
    """The fake market with symbol's prices divided by k from DAY on, and traded enough to be asked about."""
    m = Market(NOW)
    b = m.bars
    on = (b.symbol == symbol) & (b.date >= DAY)
    b.loc[on, ["open", "high", "low", "close"]] = (b.loc[on, ["open", "high", "low", "close"]] / k).round(2)
    b.loc[on & (b.date > DAY), "prev_close"] = (b.loc[on & (b.date > DAY), "prev_close"] / k).round(2)
    b.loc[b.symbol == symbol, ["volume", "value"]] *= 1000
    return m


def updated(tmp_path, cfg, market, listed=(), tape=()):
    """A store seeded to 2026-12-07 and updated to NOW; listed: the NSE site's actions, tape: NSE files' guesses."""
    store = Store.open(tmp_path / "home", read_only=False)
    seed(store, market, "2026-12-07", backfilled=True)
    src = sources(market)
    src["nse_site"].actions = lambda start, end, symbols: list(listed)
    src["nse_files"].actions = lambda start, end, symbols: list(tape)
    return store, run_update(cfg, NOW, src, store, env={}, sleep=lambda s: None)


def of(store, symbol="S05"):
    return [(a.ex_date, a.kind, a.ratio, a.source) for a in store.actions(None, "2026-12-01", "2026-12-31") if a.symbol == symbol]


def test_a_crash_is_not_booked_as_a_split(tmp_path, cfg, says):
    """D19: ZEEL's 33% fall of 2024-01-23 was stored as a 1.5 split, which hid the loss from every stop and return. A split only the
    prices show is now stored when a source or the news confirms it, not on the price alone."""
    asked = says("crash", 0.97)
    store, r = updated(tmp_path, cfg, market_with_fall(1.5), tape=[Action("S05", DAY, "split", 1.5, None, "tape")])
    assert of(store) == [] and any(c.symbol == "S05" and c.day == DAY for c in asked)
    assert "S05 2026-12-09 split 1.5 seen in the prices only, left out: news: crash (0.97)" in r.summary
    assert (store.issues().kind == "split_checked").any()


@pytest.mark.parametrize(
    ("ratio", "kind", "confidence", "kept"), [(1.5, "split", 0.75, True), (1.5, None, 0.0, False), (5.0, None, 0.0, True), (5.0, "crash", 0.9, False)]
)
def test_a_price_only_split_needs_the_news_or_a_size_no_day_trades(tmp_path, cfg, says, ratio, kind, confidence, kept):
    says(kind, confidence)
    store, _ = updated(tmp_path, cfg, Market(NOW), tape=[Action("S05", DAY, "split", ratio, None, "tape")])
    assert of(store) == ([(DAY, "split", ratio, "tape")] if kept else [])


def test_a_large_price_only_split_that_one_paper_calls_a_crash_is_left_out(tmp_path, cfg, says):
    """A split of 2.5 or more is stored on its size only when nobody calls the move a crash (ADR marketdata-0007), but a 67% fall that
    one paper called a crash was stored as a 1:3 split: only two papers (a confirmed crash) left it out, so the loss was hidden."""
    says("crash", 0.5)
    store, r = updated(tmp_path, cfg, market_with_fall(3.0), tape=[Action("S05", DAY, "split", 3.0, None, "tape")])
    assert of(store) == [] and "split 3 seen in the prices only, left out: news: crash (0.50)" in r.summary
    says("rally", 0.5)  # a consolidation the same way round
    store, _ = updated(tmp_path / "up", cfg, Market(NOW), tape=[Action("S05", DAY, "split", 0.2, None, "tape")])
    assert of(store) == []


def test_a_price_only_split_beside_a_listed_action_is_that_action(tmp_path, cfg, says):
    says("split", 1.0)
    listed, guess = Action("S05", DAY, "bonus", 2.0, None, "nse_site"), Action("S05", "2026-12-10", "split", 2.0, None, "tape")
    store, _ = updated(tmp_path, cfg, Market(NOW), [listed], [guess])
    assert of(store) == [(DAY, "bonus", 2.0, "nse_site")]


@pytest.mark.parametrize("listed", [True, False])
def test_a_demerger_adjusts_prices_and_not_volume(tmp_path, cfg, says, listed):
    """D20: VEDL opened at 289.5 after 773.6 on its demerger and the store held nothing, so the fall read as a loss and fired the stop.
    A demerger NSE lists, or the news confirms on the day, is stored with the ratio its own open shows."""
    says(*(() if listed else ("demerger", 0.88)))
    store, r = updated(tmp_path, cfg, market_with_fall(2.5), [Action("S05", DAY, "demerger", None, None, "nse_site")] if listed else [])
    ((day, kind, ratio, source),) = of(store)
    assert (day, kind, source) == (DAY, "demerger", "nse_site" if listed else "news") and ratio == pytest.approx(2.5, rel=0.01)
    raw = store.bars(None, BEFORE, DAY).query("symbol == 'S05'")
    store.close()
    with MarketData.open(tmp_path / "home", cfg) as md:
        got = md.bars(["S05"], BEFORE, DAY, adjust="splits")
    assert got.close.iloc[1] / got.close.iloc[0] == pytest.approx(1.0, abs=0.02)
    assert list(got.volume) == list(raw.volume)  # no share was added
    assert listed or "large move: S05" in r.summary


def test_a_listed_demerger_that_moved_no_price_is_an_issue_not_an_action(tmp_path, cfg, says):
    store, _ = updated(tmp_path, cfg, Market(NOW), [Action("S05", DAY, "demerger", None, None, "nse_site")])
    assert of(store) == [] and (store.issues().kind == "demerger_unmeasured").any()


def test_measured_uses_the_close_when_the_fall_came_after_the_open(tmp_path):
    """ADANIENT 2015-06-03 opened at 573 and closed at 109.75 (637 before): the open alone gave 1.1."""
    m = market_with_fall(5.0)
    on = (m.bars.symbol == "S05") & (m.bars.date == DAY)
    m.bars.loc[on, ["open", "high"]] = m.bars.loc[on, ["open", "high"]].to_numpy() * 4.5
    store = Store.open(tmp_path / "home", read_only=False)
    seed(store, m, "2026-12-14")
    iid = int(store.instruments("equity").set_index("symbol").instrument_id["S05"])
    assert measured(store, iid, DAY) == pytest.approx(5.0, rel=0.01)
    assert measured(store, iid, "2026-12-11") is None and measured(store, iid, "2026-12-12") is None  # no fall; no bar


def test_parse_subject_reads_a_demerger():
    assert parse_subject("Demerger", 10.0) == [("demerger", None)]
    assert parse_subject("Scheme Of Arrangement", 1.0) == [("demerger", None)]


@pytest.mark.parametrize(("subject", "want"), [
    ("Fv Split Rs.10/- To Re.1/-", [("split", 10.0)]), (" Fv Splt Frm Rs 10 To Rs 2", [("split", 5.0)]), ("Face Value Split Rs 10 To Re 1", [("split", 10.0)]),
    ("Fv Spl-Rs10tors2/Bon-1:1", [("split", 5.0), ("bonus", 2.0)]), ("Agm/Div-Rs.2/Fv Rs10tors5 Purpose Revised", [("split", 2.0)]),
    ("Div-Rs.5.50 Pr Sh/Bon 5:1purpose Revised", [("bonus", 6.0)]), ("Agm/Spl/Bon-1:1/Div-100%", [("bonus", 2.0)]),
    ("Agm/Div Fin-50% + Spl-20%", []), ("Div-Fin Rs.5+Spl Rs.2", []), ("Right-1 Bond:5eqsh@Rs.100", []), ("Bon 1 Dvr : 20 Eq Shares", []),
    ("Sch Of Agmt- Bonus Deb1:1", []), ("Fv Split Rs.10/-", []),
])  # fmt: skip
def test_parse_subject_reads_the_wordings_of_before_2018(subject, want):
    """SBI's split of 2014, Asian Paints' of 2013, Bharti Airtel's of 2009 and 164 more were in NSE's list and not read, so the store knew
    them only as guesses from prices. The subjects are NSE's own."""
    assert [x for x in parse_subject(subject, None) if x[0] != "dividend"] == want


def test_one_event_under_two_dates_is_one(tmp_path, cfg, says):
    """D22: a dividend NSE and Yahoo date a day apart, and a split dated in a trading halt and again on the next traded day, were both
    stored and adjusted the prices twice."""
    store = Store.open(tmp_path / "home", read_only=False)
    seed(store, Market(NOW), "2026-12-14")
    iid = 1
    sizes = {(iid, "2026-12-08", "dividend"): 5.0, (iid, "2026-12-09", "dividend"): 5.0, (iid, "2026-12-11", "dividend"): 7.0}
    assert twins(store, sizes, {(iid, "2026-12-08", "dividend"): 1, (iid, "2026-12-09", "dividend"): 0, (iid, "2026-12-11", "dividend"): 0}) == [
        ((iid, "2026-12-08", "dividend"), (iid, "2026-12-09", "dividend"))]
    traded = {(iid, "2026-12-01", "shares"): 2.0, (iid, "2026-12-10", "shares"): 2.0}
    assert twins(store, traded, dict.fromkeys(traded, 0)) == []  # it traded in between: two events
    near = {(iid, "2026-12-09", "shares"): 10.0, (iid, "2026-12-10", "shares"): 10.0}  # TEXINFRA 2009: Yahoo dated it a day early
    assert twins(store, near, dict(zip(near, (1, 0), strict=True))) == [tuple(near)]
    apart = {(iid, "2026-12-01", "dividend"): 5.0, (iid, "2026-12-10", "dividend"): 5.0}  # one if two sources gave them
    assert twins(store, apart, dict(zip(apart, (1, 0), strict=True))) == [tuple(apart)] and twins(store, apart, dict.fromkeys(apart, 0)) == []
    halted = {(iid, "2026-12-12", "shares"): 2.0, (iid, "2026-12-13", "shares"): 2.0}  # a weekend: no bar between
    assert len(twins(store, halted, dict.fromkeys(halted, 0))) == 1


def test_yahoos_split_factors_near_one_are_no_split():
    """D28: Yahoo gives demergers and rights issues as splits of 0.98 or 1.02, which scaled every earlier price."""
    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    src = Yahoo(download=Download(lambda tickers, kwargs: grouped({t: frame(days, splits={days[1]: 1.02, days[2]: 5.0}) for t in tickers})))
    assert [(a.ex_date, a.ratio) for a in src.actions(days[0], days[2], ["AAA"])] == [(days[2], 5.0)]


def test_the_special_sessions_are_trading_days_once_in_the_calendar():
    """D23: Budget and Muhurat sessions on weekends (NSE lists only the current year's) were no trading days, so their bars were
    never asked for."""
    assert len(SPECIAL_SESSIONS) == len(set(SPECIAL_SESSIONS)) == 16
    cal = Calendar(dict.fromkeys(SPECIAL_SESSIONS, "special"))
    assert all(cal.is_trading_day(pd.Timestamp(d).date()) for d in SPECIAL_SESSIONS)


def test_a_fund_is_not_in_the_point_in_time_universe(tmp_path, cfg):
    """D21: GOLDBEES, NIFTYBEES and LIQUIDBEES trade enough to enter the point-in-time large-cap bucket; they are funds, not stocks."""
    m = Market(NOW)
    real = m.instruments
    m.instruments = lambda day: [dataclasses.replace(i, isin=FUND_ISIN + "200K01001") if i.symbol == "S39" else i for i in real(day)]
    store = Store.open(tmp_path / "home", read_only=False)
    seed(store, m, "2026-12-14", backfilled=True)
    store.close()
    with MarketData.open(tmp_path / "home", cfg) as md:
        got = md.universe("pit", {"sizes": {"Large": 5}, "rankWindow": 20, "rankMinObs": 10, "excludePattern": None})
    assert got == {"Large": ["S34", "S35", "S36", "S37", "S38"]}  # S39 trades the most


def stored(tmp_path, market, actions):
    store = Store.open(tmp_path / "home", read_only=False)
    seed(store, market, "2026-12-14", backfilled=True)
    with store.write(None, next_run_id(store)) as w:
        w.upsert_actions(actions, DAY)
    return store


def test_recheck_drops_the_crash_keeps_the_split_and_finds_the_demerger(tmp_path, cfg):
    acts = [Action("S05", DAY, "split", 2.5, None, "tape"), Action("S06", DAY, "split", 1.5, None, "tape"), Action("S07", DAY, "split", 10.0, None, "tape"),
            Action("S08", DAY, "split", 1.02, None, "yahoo"), Action("S09", DAY, "dividend", None, 5.0, "nse_site"),
            Action("S09", BEFORE, "dividend", None, 5.0, "yahoo")]
    store = stored(tmp_path, market_with_fall(2.5), acts)
    found = plan(store, [Action("S05", DAY, "demerger", None, None, "nse_site")], ["nse_site", "nse_files", "yahoo"], lambda c: Verdict(None, 0.0))
    symbol = store.instruments("equity").set_index("instrument_id").symbol
    assert {(symbol[i], d, k) for i, d, k in found.drops} == {("S05", DAY, "split"), ("S06", DAY, "split"), ("S08", DAY, "split"), ("S09", BEFORE, "dividend")}
    assert [(a.symbol, a.kind, a.source) for a in found.adds] == [("S05", "demerger", "nse_site")]
    asked = plan(store, [], [], lambda c: Verdict("demerger", 0.9))  # nothing listed: the news tells it
    assert [(a.symbol, a.source) for a in asked.adds] == [("S05", "news")]


def test_recheck_keeps_a_guess_the_news_could_not_be_asked_about(tmp_path, cfg):
    """A recheck run while Google refused the address dropped 50 stored splits on no answer at all; a real 1:2 split dropped so reads as
    a 50% fall in every backtest. A guess the news could not be asked about now stays as it is and is listed as unchecked."""
    market = market_with_fall(2.0)
    stored(tmp_path, market, [Action("S05", DAY, "split", 2.0, None, "tape")]).close()
    src = sources(market)
    src["nse_site"].actions = lambda start, end, symbols: []
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    found = run_recheck(cfg, env, NOW, apply=True, sources=src, ask=lambda c: Verdict(None, 0.0, (), ("nse", "google")))
    assert (found.drops, found.adds) == ([], [])
    assert found.unchecked == ["keep  S05 2026-12-09 split 2 (tape): news: nothing found; not asked: nse, google"]
    assert [a[1] for a in of(Store.open(tmp_path / "home", read_only=True))] == ["split"]


def test_recheck_puts_nses_split_in_place_of_a_guess_and_leaves_the_owners(tmp_path):
    guess, own = Action("S05", DAY, "split", 2.5, None, "tape"), Action("S06", DAY, "split", 3.0, None, "owner")
    store = stored(tmp_path, market_with_fall(2.5), [guess, own])
    listed = [Action("S05", DAY, "split", 2.5, None, "nse_site"), Action("S06", DAY, "bonus", 2.0, None, "nse_site"),
              Action("GONE", DAY, "split", 2.0, None, "nse_site")]
    found = plan(store, listed, ["nse_site", "nse_files", "yahoo"], lambda c: Verdict("crash", 1.0))
    assert [k for _, _, k in found.drops] == ["split"] and [(a.symbol, a.kind, a.source) for a in found.adds] == [("S05", "split", "nse_site")]


def test_recheck_writes_only_with_apply_and_a_second_pass_finds_nothing(tmp_path, cfg):
    market = market_with_fall(2.5)
    stored(tmp_path, market, [Action("S05", DAY, "split", 2.5, None, "tape")]).close()
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    src = sources(market)
    src["nse_site"].actions = lambda start, end, symbols: [Action("S05", DAY, "demerger", None, None, "nse_site")] if start <= DAY <= end else []
    go = lambda apply: run_recheck(cfg, env, NOW, apply=apply, sources=src, ask=lambda c: Verdict(None, 0.0))
    now = lambda: [a[1] for a in of(Store.open(tmp_path / "home", read_only=True))]
    assert len(go(False).drops) == 1 and now() == ["split"]
    go(True)
    assert now() == ["demerger"]
    assert go(True).lines == []


def test_add_action_stores_the_owners_word_which_no_source_replaces(tmp_path, cfg):
    stored(tmp_path, market_with_fall(2.5), [Action("S05", DAY, "split", 2.5, None, "tape")]).close()
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    assert add_action(cfg, env, "S05", DAY, "demerger", None).ratio == pytest.approx(2.5, rel=0.01)
    store = Store.open(tmp_path / "home", read_only=True)
    assert [(a[1], a[3]) for a in of(store)] == [("demerger", "owner")]
    store.close()
    add_action(cfg, env, "S06", DAY, "dividend", 3.0)
    for bad in (("NOPE", DAY, "split", 2.0), ("S06", DAY, "demerger", None), ("S06", DAY, "split", None)):
        with pytest.raises(ValueError, match=r"NOPE|no fall|needs its size"):
            add_action(cfg, env, *bad)


REFUSED = [
    (DAY, "split", float("nan"), "finite number"), (DAY, "dividend", float("inf"), "finite number"), (DAY, "demerger", float("nan"), "finite number"),
    (DAY, "bonus", float("nan"), "finite number"), (DAY, "split", float("inf"), "finite number"), (DAY, "dividend", float("nan"), "finite number"),
    (DAY, "demerger", float("inf"), "finite number"), ("2026-12-12", "split", 2.0, "not a trading session \\(Saturday\\)"),
    (DAY, "split", 1e9, "beyond any real one"), (DAY, "split", 1e-9, "beyond any real one"), (DAY, "bonus", 101.0, "beyond any real one"),
    (DAY, "demerger", 1e9, "beyond any real one"),
    (DAY, "split", 1.0, "changes nothing"), (DAY, "bonus", 1.00001, "changes nothing"), (DAY, "bonus", 0.5, "a bonus adds shares"),
    ("2026-12-06", "split", 2.0, "not a trading session \\(Sunday\\)"), (HOLIDAY, "split", 2.0, "not a trading session \\(Tuesday\\)"),
    ("2031-01-01", "split", 2.0, "after the last stored session"), ("1999-01-01", "split", 2.0, "no price of S06 before that day"),
    (FIRST, "split", 2.0, "no price of S06 before that day"), (DAY, "dividend", 1_000_000.0, "not below the last close before it"),
]  # fmt: skip


def test_add_action_refuses_what_can_not_be_right_and_writes_nothing(tmp_path, cfg):
    """N01: add-action stored a split of nan, of 1e9 or of 1, a split on a Sunday, in 2031 or in 1999, and a dividend of Rs 1,000,000,
    all with exit 0. The owner's entry outranks every source, so each slip rewrote the price history until it was replaced."""
    store = stored(tmp_path, Market(NOW), [])
    before = store.action_frame(None, None, None), len(store.runs())
    store.close()
    for day, kind, size, why in REFUSED:
        with pytest.raises(ValueError, match=why):
            add_action(cfg, {"MARKETDATA_HOME": str(tmp_path / "home")}, "S06", day, kind, size)
    store = Store.open(tmp_path / "home", read_only=True)
    assert store.action_frame(None, None, None).equals(before[0]) and len(store.runs()) == before[1]
    store.close()


def test_add_action_refuses_a_dividend_of_the_whole_price_and_takes_one_just_below_it(tmp_path, cfg):
    """AURUM (Majesco) paid Rs 974 on 2020-12-23 against a close of 985.65: 99% of the price is a real dividend, all of it is not."""
    store = stored(tmp_path, Market(NOW), [])
    close = float(store.bars(None, BEFORE, BEFORE).set_index("symbol").close["S06"])
    store.close()
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    with pytest.raises(ValueError, match=f"Rs {close:g} on {BEFORE}"):
        add_action(cfg, env, "S06", DAY, "dividend", close)
    assert add_action(cfg, env, "S06", DAY, "dividend", round(close * 0.99, 2)).amount == pytest.approx(close * 0.99, abs=0.01)


def test_add_action_takes_the_widest_real_actions_and_a_special_session(tmp_path, cfg):
    stored(tmp_path, Market(NOW), []).close()
    for day, kind, size in [(DAY, "split", 0.1), (DAY, "split", 100.0), (DAY, "split", 0.001), (DAY, "bonus", 23.0), (DAY, "bonus", 1.0008),
                            (DAY, "demerger", 20.0), (SPECIAL, "split", 2.0)]:  # fmt: skip
        assert add_action(cfg, {"MARKETDATA_HOME": str(tmp_path / "home")}, "S06", day, kind, size, confirmed=True).ratio == size


def test_add_action_takes_a_day_the_share_was_suspended_and_a_session_the_calendar_lacks(tmp_path, cfg):
    """A share is often suspended over its consolidation, so it has no bar on the ex-date; and a special session is one when bars show
    it, whether or not the calendar has it."""
    market = Market(NOW)
    sunday = market.day(DAY).assign(date="2026-12-06")
    market.bars = pd.concat([market.bars[~((market.bars.symbol == "S06") & (market.bars.date == DAY))], sunday[sunday.symbol != "S06"]], ignore_index=True)
    stored(tmp_path, market, []).close()
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    assert add_action(cfg, env, "S06", DAY, "split", 0.1, confirmed=True).ratio == 0.1
    assert add_action(cfg, env, "S06", "2026-12-06", "split", 0.5, confirmed=True).ratio == 0.5


def test_a_wrong_owner_entry_is_named_by_check_and_dropped_by_the_right_one(tmp_path, cfg, caplog):
    """N01: a stored `split nan` stopped the daily run ("a split needs ratio > 0") while check said ok; one on a wrong day must go too when
    the right one is stored, as nothing else can remove it."""
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    store = stored(tmp_path, Market(NOW), [Action("S06", "2026-12-06", "split", 2.0, None, "owner"), Action("S06", BEFORE, "dividend", None, 1.0, "owner"),
                                           Action("S07", DAY, "split", 1.0, None, "owner"), Action("S06", DAY, "split", 5.0, None, "owner")])
    with store._writing() as con:  # as the old add-action stored it
        con.execute("UPDATE actions SET ratio = 'nan' WHERE ratio = 5.0")
    store.finish_run(99, "ok")
    store.close()
    code, lines = verdict(health(cfg, env, NOW))
    assert code == 1 and [line.split(": ")[1] for line in lines] == ["S06 2026-12-06 split 2", "S06 2026-12-09 split nan", "S07 2026-12-09 split 1"]
    add_action(cfg, env, "S06", DAY, "split", 2.0, confirmed=True)
    assert "dropped the owner's earlier entry S06 2026-12-06 split 2: " in caplog.text
    store = Store.open(tmp_path / "home", read_only=True)
    assert of(store, "S06") == [(BEFORE, "dividend", None, "owner"), (DAY, "split", 2.0, "owner")]
    store.close()
    add_action(cfg, env, "S07", DAY, "split", 2.0, confirmed=True)
    code, lines = verdict(health(cfg, env, NOW))
    assert code == 0 and lines[0].startswith("ok")


def test_add_action_finds_the_instrument_a_shared_symbol_had_on_the_day(tmp_path, cfg):
    """GOLDBEES' 1:100 split came with a new ISIN, so two instruments share the symbol: add-action looked at the newer one only, whose
    bars start after the split. Where the writer would put it on another one than the bars show, nothing is stored."""
    stored(tmp_path, Market(NOW), []).close()
    store = Store.open(tmp_path / "home", read_only=False)
    old = store.bars(None, None, None).query("symbol == 'S06'")
    with store.write("2026-12-11", next_run_id(store)) as w:
        w.upsert_instruments([Instrument("S06", kind="equity", isin="INE999X01019", series="EQ")])
        w.upsert_bars(old[old.date >= "2026-12-11"].drop(columns=["instrument_id"]))
    store.close()
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    with pytest.raises(ValueError, match="can't tell which of the stocks named S06"):  # seed() leaves the older one first seen today
        add_action(cfg, env, "S06", DAY, "split", 100.0, confirmed=True)
    store = Store.open(tmp_path / "home", read_only=False)
    assert store.actions(None, DAY, DAY) == []
    with store.write(None, next_run_id(store), kind="maintenance") as w:
        w.upsert_instruments([Instrument("S06", kind="equity", isin=isin(6), series="EQ", listed=FIRST)])
    store.close()
    add_action(cfg, env, "S06", DAY, "split", 100.0, confirmed=True)
    store = Store.open(tmp_path / "home", read_only=True)
    assert store.action_frame([int(old.instrument_id.iloc[0])], DAY, DAY).ratio.tolist() == [100.0]
    store.close()


def test_yahoo_drops_a_size_that_is_no_number():
    """N01: Action now refuses a non-finite size, so a source must drop it: one such row would otherwise fail the whole answer."""
    days = ["2026-12-07", BEFORE, DAY]
    raw = frame(days, dividends={BEFORE: float("inf"), DAY: 2.0}, splits={days[0]: float("inf"), DAY: float("nan")})
    got = Yahoo(download=Download(lambda tickers, kw: grouped({"S05.NS": raw}))).actions(days[0], DAY, ["S05"])
    assert [(a.ex_date, a.kind, a.amount) for a in got] == [(DAY, "dividend", 2.0)]
    assert parse_subject("Dividend 50%", float("inf")) == []


def test_add_action_refuses_a_ratio_typed_too_large_for_a_split_that_did_happen(tmp_path, cfg):
    """N01, the gap left: 100 for a real 10-for-1 split (JSWSTEEL 2017-01-04) went in, as half the way to 100 in logarithms is 10."""
    market = market_with_fall(2.0)
    b = market.bars
    for symbol, true in (("S06", 10.0), ("S07", 5.0)):
        after = (b.symbol == symbol) & (b.date >= DAY)
        b.loc[after, ["open", "high", "low", "close"]] /= true
        b.loc[after, "low"] *= 0.97  # the day's range reached past the ratio
    stored(tmp_path, market, []).close()
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    for symbol, size in (("S06", 100.0), ("S06", 20.0), ("S06", 5.0), ("S07", 50.0), ("S07", 10.0), ("S07", 2.5)):
        with pytest.raises(ValueError, match=f"^{symbol} {DAY}: the stored prices don't show a split of {size:g}: .*add --confirm"):
            add_action(cfg, env, symbol, DAY, "split", size)
    for symbol, size in (("S06", 10.0), ("S07", 5.0)):
        assert add_action(cfg, env, symbol, DAY, "split", size).ratio == size


def test_add_action_refuses_a_split_the_prices_do_not_show_unless_confirmed(tmp_path, cfg):
    """N01: `add-action RELIANCE 2026-12-24 split 2`, which never happened, was stored; the evening's run then read the earlier prices
    halved and lost a due stop sale. The true size, a gap over a suspension and a consolidation go in unasked."""
    market = market_with_fall(2.0)
    market.bars = market.bars[~((market.bars.symbol == "S05") & (market.bars.date == DAY))]  # suspended on the day: its next one tells
    b = market.bars
    up = (b.symbol == "S07") & (b.date >= DAY)
    b.loc[up, ["open", "high", "low", "close"]] *= 10
    gone = (b.symbol == "S08") & (b.date >= DAY)
    market.bars = b[~gone]
    stored(tmp_path, market, []).close()
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    for symbol, kind, size in (("S06", "split", 2.0), ("S06", "split", 10.0), ("S06", "demerger", 3.0), ("S06", "bonus", 1.5), ("S06", "split", 0.1),
                               ("S05", "split", 10.0), ("S07", "split", 10.0), ("S08", "split", 2.0)):  # fmt: skip
        with pytest.raises(ValueError, match=f"^{symbol} {DAY}: the stored prices don't show a {kind} of {size:g}: .*add --confirm"):
            add_action(cfg, env, symbol, DAY, kind, size)
    store = Store.open(tmp_path / "home", read_only=True)
    assert store.actions(None, DAY, DAY) == []
    store.close()
    for symbol, kind, size in (("S05", "split", 2.0), ("S05", "bonus", 2.0), ("S07", "split", 0.1)):
        assert add_action(cfg, env, symbol, DAY, kind, size).ratio == size
    assert add_action(cfg, env, "S06", DAY, "split", 2.0, confirmed=True).ratio == 2.0
