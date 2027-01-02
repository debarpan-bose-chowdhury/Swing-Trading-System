"""The daily sync against a fake broker and a fake market data store, on a real SQLite record in a temporary home."""

import argparse
import json
import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from portfolio.adapters.angelone import BrokerError, LoginFailed
from portfolio.core.charges import Charges
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.errors import Busy
from portfolio.files import exclusive_lock
from portfolio.services import sync as sync_mod
from portfolio.services.sync import SyncReport, sync
from portfolio.store import replay
from portfolio.store.sqlite import LOCK, SqliteStore
from tests.portfolio.costs_fixture import COSTS

LOG = logging.getLogger("test.sync")
MON, TUE, WED = "2026-09-21", "2026-09-22", "2026-09-23"
IST = datetime.fromisoformat("2026-09-21T16:30:00+05:30").tzinfo


def at(day: str) -> datetime:
    return datetime.fromisoformat(f"{day}T16:30:00+05:30")


def tb(symbol: str, side: str, qty: int, price: float, fid: str) -> dict:
    return {"tradingsymbol": symbol, "producttype": "DELIVERY", "exchange": "NSE", "transactiontype": side, "fillprice": str(price),
            "fillsize": str(qty), "fillid": fid, "filltime": "10:15:00", "orderid": f"O-{fid}"}


def hold(symbol: str, qty: int, avg: float, ltp: float = 0.0) -> dict:
    return {"tradingsymbol": symbol, "exchange": "NSE", "quantity": str(qty), "t1quantity": "0", "averageprice": str(avg), "ltp": str(ltp or avg),
            "product": "DELIVERY"}


class FakeBroker:
    def __init__(self, tradebook=(), holdings=(), positions=(), fail=(), login_fails=False):
        self.data = {"tradebook": list(tradebook), "holdings": list(holdings), "positions": list(positions), "funds": {"availablecash": "300000"}}
        self.fail, self.login_fails, self.calls, self.logged_out = set(fail), login_fails, [], False

    def login(self):
        if self.login_fails:
            raise LoginFailed("broker login failed: AB1050")

    def logout(self):
        self.logged_out = True

    def __getattr__(self, name):
        if name not in ("tradebook", "holdings", "positions", "funds"):
            raise AttributeError(name)

        def fetch():
            self.calls.append(name)
            if name in self.fail:
                raise BrokerError("AB2000", name)
            return self.data[name]
        return fetch


class FakeMarket:
    def __init__(self, closes=None, actions=(), holidays=()):
        self.closes_by = closes or {}  # (ticker, day) -> close
        self.acts, self.holidays, self.special = list(actions), set(holidays), set()
        self.untraded = set()  # shares the store knows with no price of late

    def is_trading_day(self, day):
        return day in self.special or (date.fromisoformat(day).weekday() < 5 and day not in self.holidays)

    def is_special_day(self, day):
        return day in self.special

    def stored_through(self):
        return max((d for _, d in self.closes_by), default=None)

    def symbols(self):
        return frozenset({"AAA", "BBB", "CCC", "BAJAJ-AUTO"})

    def next_trading_day(self, day):
        d = date.fromisoformat(day) + timedelta(days=1)
        while d.weekday() >= 5 or self.is_special_day(d.isoformat()) or not self.is_trading_day(d.isoformat()):
            d += timedelta(days=1)
        return d.isoformat()

    def actions(self, tickers, after, upto):
        return [e for e in self.acts if e.get("ticker") in set(tickers) and after < e.day <= upto]

    def trades(self, ticker, day):
        return ticker not in self.untraded

    def price_range(self, ticker, start, end):
        found = [c for (t, d), c in self.closes_by.items() if t == ticker and start <= d <= end]
        return (min(found), max(found)) if found else None

    def closes(self, tickers, day):
        return {t: self.closes_by[(t, day)] for t in tickers if (t, day) in self.closes_by}

    def close_on(self, ticker, day):
        found = [(d, c) for (t, d), c in self.closes_by.items() if t == ticker and d <= day]
        return max(found)[1] if found else None

    def day_bar(self, ticker, day):
        c = self.closes_by.get((ticker, day))
        return (c * 0.95, c * 1.05, c) if c else None


class Env:
    def __init__(self, tmp: Path):
        self.home = tmp / "home"
        self.cfg = {"home": str(self.home), "seedFile": str(tmp / "seed.csv"), "cashFlowsFile": str(tmp / "flows.csv"), "ignoreSymbols": [],
                    "snapshotRetentionDays": 90, "backupRetentionDays": 30, "observedQtyFields": ["quantity"],
                    "actionGraceDays": 10}
        Path(self.cfg["cashFlowsFile"]).write_text("date,type,amount_inr,note\n2026-09-01,OPENING,300000,start\n", encoding="utf-8")
        self.market = FakeMarket()
        self.store = SqliteStore.open(self.home)

    def day(self, day: str, broker: FakeBroker, force: bool = False) -> SyncReport:
        report = SyncReport()
        sync(self.cfg, at(day), LOG, report, argparse.Namespace(force=force), broker, self.market, self.store, Charges(COSTS))
        return report

    def book(self):
        return replay.load(self.store, "live")

    def intent(self, ticker: str, side: str, qty: int, day: str = MON):
        e = Event("live", "strategy", day, "Intent", f"I-{ticker}-{side}-{day}", {"ticker": ticker, "side": side, "qty": qty, "reason": "rank",
                  "executionDate": day, "expires": WED}, "SIMULATED")
        self.store.append([e], RunRecord(f"risk-{ticker}-{side}-{day}", "risk", day, day, "ok", {}))

    def export(self, name: str) -> list[list[str]]:
        text = (self.home / "exports" / name).read_text(encoding="utf-8-sig")
        return [line.split(",") for line in text.splitlines()]


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.store.close()


def test_first_sync_seeds_records_fills_and_reconciles(env):
    Path(env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price,part\nAAA,10,2026-08-01,100\nBAJAJ-AUTO,2,2025-01-02,8000,own\n",
                                         encoding="utf-8")
    env.intent("BBB", "BUY", 5)
    broker = FakeBroker(tradebook=[tb("BBB-EQ", "BUY", 3, 50.0, "1"), tb("BBB-EQ", "BUY", 2, 51.0, "2")],
                        holdings=[hold("AAA-EQ", 10, 100.0), hold("BAJAJ-AUTO", 2, 8000.0), hold("BBB-EQ", 5, 50.4), hold("CCC-EQ", 7, 40.0)])
    r = env.day(MON, broker)
    b = env.book()
    assert (r.status(), broker.logged_out, broker.calls) == ("ok", True, ["tradebook", "positions", "holdings", "funds"])
    assert {t: p.qty for t, p in b.positions("strategy").items()} == {"AAA": 10, "BBB": 5}
    assert {t: (p.qty, p.entry_source) for t, p in b.positions("own").items()} == {"BAJAJ-AUTO": (2, "SEED"), "CCC": (7, "UNKNOWN")}
    charges = Charges(COSTS).total("BUY", 3 * 50.0) + Charges(COSTS).total("BUY", 2 * 51.0)
    assert b.cash == round(300000 - 252.0 - charges, 2)  # each order pays its own brokerage; seeds move no cash
    assert any(line.startswith("UNSEEDED CCC") for line in r.lines)
    assert (env.home / "snapshots" / f"holdings_{MON}.json").exists() and (env.home / "backups" / f"portfolio_{MON}.sqlite").exists()
    assert env.store.verify().ok


def test_sync_twice_same_day_adds_nothing(env):
    broker = FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 3, 50.0, "1")], holdings=[hold("AAA-EQ", 3, 50.0)])
    env.day(MON, broker)
    n = sum(1 for _ in env.store.events("live"))
    assert env.day(MON, broker).quiet
    r = env.day(MON, broker, force=True)
    assert (sum(1 for _ in env.store.events("live")), r.status()) == (n, "ok")


def test_non_trading_day_does_nothing(env):
    env.market.holidays.add(MON)
    assert env.day(MON, FakeBroker()).quiet
    assert env.store.runs() == []


def test_login_failure_fails_the_run_and_still_logs_out(env):
    broker = FakeBroker(login_fails=True)
    r = env.day(MON, broker)
    assert (r.status(), broker.logged_out) == ("failed", True)
    assert env.store.runs("sync")[-1].status == "failed"


def test_failed_holdings_records_fills_but_skips_reconciliation(env):
    env.intent("AAA", "BUY", 3)
    r = env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 3, 50.0, "1")], fail={"holdings"}))
    assert r.status() == "partial" and env.book().held("AAA") == 3
    assert any("reconciliation skipped" in line for line in r.lines)
    assert env.store.runs("sync")[-1].summary["reconciled"] is False


def test_unmapped_tradebook_field_fails_naming_it_and_keeps_the_raw_reply(env):
    row = tb("AAA-EQ", "BUY", 3, 50.0, "1")
    del row["fillsize"]
    r = env.day(MON, FakeBroker(tradebook=[row]))
    assert r.status() == "failed" and "fillsize" in r.error
    assert (env.home / "snapshots" / f"tradebook_{MON}.json").exists()


def test_store_dividend_applied_once(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.market.acts.append(Event("live", "strategy", TUE, "Dividend", f"ACT-AAA-{TUE}-dividend", {"ticker": "AAA", "perShare": 2.0}, "STORE_ACTION"))
    cash = env.book().cash
    env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]), force=True)
    assert env.book().cash == round(cash + 20.0, 2)


def test_a_dividend_of_shares_sold_since_the_ex_date_is_booked(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.intent("AAA", "SELL", 10)
    env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 10, 100.0, "2")]))
    assert env.book().held("AAA") == 0
    cash = env.book().cash
    env.market.acts.append(Event("live", "strategy", TUE, "Dividend", f"ACT-AAA-{TUE}-dividend", {"ticker": "AAA", "perShare": 2.0}, "STORE_ACTION"))
    env.day(WED, FakeBroker())
    assert env.book().cash == round(cash + 20.0, 2)


def test_a_dividend_after_all_shares_were_sold_is_not_booked(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.intent("AAA", "SELL", 10)
    env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 10, 100.0, "2")]))
    cash, key = env.book().cash, f"ACT-AAA-{WED}-dividend"
    env.market.acts.append(Event("live", "strategy", WED, "Dividend", key, {"ticker": "AAA", "perShare": 2.0}, "STORE_ACTION"))
    env.day(WED, FakeBroker())
    assert env.book().cash == cash and not env.book().income


def split(day: str, ratio: float = 2.0, kind: str = "Split") -> Event:
    return Event("live", "strategy", day, kind, f"ACT-AAA-{day}-{kind.lower()}", {"ticker": "AAA", "ratio": ratio}, "STORE_ACTION")


def test_a_split_on_the_go_live_day_is_booked_on_the_seed(env):
    """An action with the first sync's own day as its ex-date was skipped (the seed was taken as showing it), so a split the
    depository had not credited yet left the record a split behind (found by the end-to-end test)."""
    Path(env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price\nAAA,10,2026-08-01,100\n", encoding="utf-8")
    env.market.acts.append(split(MON))
    r = env.day(MON, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]))
    assert env.book().held("AAA") == 20 and any(line.startswith("AWAITING_CREDIT AAA") for line in r.lines)


def test_an_action_on_the_go_live_day_the_store_learns_later_is_still_booked(env):
    Path(env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price\nAAA,10,2026-08-01,100\n", encoding="utf-8")
    env.day(MON, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.market.acts.append(split(MON))  # the store learns of it after the first sync
    r = env.day(MON, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]), force=True)
    assert env.book().held("AAA") == 20 and any(line.startswith("AWAITING_CREDIT AAA") for line in r.lines)


def test_split_the_broker_credits_late_waits_without_a_trade(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.market.acts.append(split(TUE))
    r = env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]))  # the depository has not credited the new shares yet
    assert r.status() == "ok" and any(line.startswith("AWAITING_CREDIT AAA") for line in r.lines)
    assert env.book().held("AAA") == 20 and not env.book().pieces
    r = env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 20, 50.0)]))  # credited: nothing left to settle
    assert r.status() == "ok" and not any(line.startswith(("AWAITING", "MISSED")) for line in r.lines)


@pytest.mark.parametrize("kind", ["Split", "Bonus"])
def test_a_credit_still_missing_after_the_grace_is_overdue_and_never_inferred(env, kind):
    env.cfg["actionGraceDays"] = 1
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.market.acts.append(split(TUE, 2.0, kind))
    first = [env.day(d, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)])) for d in (TUE, WED)]
    assert all(r.status() == "ok" and any(line.startswith("AWAITING_CREDIT AAA") for line in r.lines) for r in first)
    for d in ("2026-09-24", "2026-09-25", "2026-09-28"):
        r = env.day(d, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]))
        assert r.status() == "partial" and any(line.startswith("CREDIT_OVERDUE AAA") for line in r.lines), d
        assert not any(line.startswith(("INFERRED", "AWAITING", "MISSED")) for line in r.lines), d
    assert env.book().held("AAA") == 20 and not env.book().pieces


def test_a_split_the_store_learns_a_day_late_settles_on_the_next_sync(env):
    """The store gets the ex-date's action after that day's sync; the next sync still asks for it (the action window) and it
    scales only the shares bought before the ex-date."""
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.intent("AAA", "BUY", 4, TUE)
    r = env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 4, 50.0, "2")], holdings=[hold("AAA-EQ", 24, 50.0)]))
    assert r.status() == "ok" and any(line.startswith("AWAITING_STORE AAA") for line in r.lines)
    env.market.acts.append(split(TUE))  # the store catches up
    r = env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 24, 50.0)]))
    assert r.status() == "ok" and not any(line.startswith(("AWAITING", "MISSED", "INFERRED")) for line in r.lines)
    assert [(lot.qty, lot.acquired) for lot in env.book().position("AAA").lots] == [(20, MON), (4, TUE)]


@pytest.mark.parametrize("sold", [4, 10])
def test_a_bonus_the_store_learns_after_a_sale_on_its_ex_date_is_booked_in_full(env, sold):
    """The sold shares' bonus was lost, and with everything sold the action was never booked (campaign suite 8)."""
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", sold, 50.0, "2")], holdings=[hold("AAA-EQ", 10 - sold, 100.0)] if sold < 10 else []))
    env.market.acts.append(split(TUE, 2.0, "Bonus"))
    r = env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 20 - sold, 50.0)]))
    assert r.status() == "ok" and not any(line.startswith(("AWAITING", "MISSED", "INFERRED")) for line in r.lines)
    assert env.book().held("AAA") == 20 - sold and env.store.verify().ok


def test_a_split_the_store_never_gets_is_inferred_then_replaced_by_the_stores_bonus(env):
    env.cfg["actionGraceDays"] = 1
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    assert any(line.startswith("AWAITING_STORE AAA") for line in env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 20, 50.0)])).lines)
    r = env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 20, 50.0)]))
    assert any(line.startswith("INFERRED_SPLIT AAA") for line in r.lines) and env.book().held("AAA") == 20
    env.market.acts.append(split(TUE, 2.0, "Bonus"))  # it was a 1:1 bonus, ex-date TUE
    r = env.day("2026-09-24", FakeBroker(holdings=[hold("AAA-EQ", 20, 50.0)]))
    assert any(line.startswith("STORE_ACTION AAA") for line in r.lines) and r.status() == "ok"
    lots = env.book().position("AAA").lots
    assert [(lot.qty, lot.price, lot.acquired) for lot in lots] == [(10, 100.0, MON), (10, 0.0, TUE)]  # the bonus lot costs nothing
    assert env.store.verify().ok


@pytest.mark.parametrize("kind", ["Split", "Bonus"])
def test_the_stores_late_action_after_an_inferred_split_and_a_sale_of_the_new_shares(env, kind):
    env.cfg["actionGraceDays"] = 1
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    for day in (TUE, WED):
        env.day(day, FakeBroker(holdings=[hold("AAA-EQ", 20, 50.0)]))
    env.day("2026-09-24", FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 15, 50.0, "2")], holdings=[hold("AAA-EQ", 5, 50.0)]))  # more than the old 10
    env.market.acts.append(split(TUE, 2.0, kind))
    for day in ("2026-09-25", "2026-09-28"):
        r = env.day(day, FakeBroker(holdings=[hold("AAA-EQ", 5, 50.0)]))
        assert r.status() == "ok" and not any(line.startswith(("AWAITING", "MISSED")) for line in r.lines)
    lot, = env.book().position("AAA").lots
    assert (lot.qty, lot.price) == ((5, 50.0) if kind == "Split" else (5, 0.0)) and env.store.verify().ok  # a bonus share costs nothing


@pytest.mark.parametrize("sold_since", [False, True])
def test_bonus_shares_credited_after_a_sale_and_before_the_store_knew_are_not_bought_twice(env, sold_since):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.intent("AAA", "SELL", 5, TUE)
    env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 5, 50.0, "2")], holdings=[hold("AAA-EQ", 15, 50.0)]))  # 1:1 bonus, ex-date TUE
    assert env.book().held("AAA", "own") == 10  # taken for a missed buy
    left = 15
    if sold_since:  # part of the guess is gone: it stays, and the count is still Angel One's
        left = 11
        env.day(WED, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 4, 50.0, "3")], holdings=[hold("AAA-EQ", left, 50.0)]))
    env.market.acts.append(split(TUE, 2.0, "Bonus"))
    for day in ("2026-09-24", "2026-09-25"):
        assert env.day(day, FakeBroker(holdings=[hold("AAA-EQ", left, 50.0)])).status() == "ok"
    b = env.book()
    assert b.held("AAA") + b.held("AAA", "own") == left and env.store.verify().ok
    assert sold_since or b.held("AAA") == 15


def test_changed_cash_flow_row_refused(env):
    env.day(MON, FakeBroker())
    Path(env.cfg["cashFlowsFile"]).write_text("date,type,amount_inr,note\n2026-09-01,OPENING,350000,start\n", encoding="utf-8")
    env.intent("AAA", "BUY", 3, TUE)
    r = env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 3, 50.0, "1")], holdings=[hold("AAA-EQ", 3, 50.0)]))
    assert r.status() == "partial" and any(line.startswith("INPUT NOT READ (flows.csv)") and "changed or removed" in line for line in r.lines)
    assert env.book().held("AAA") == 3  # the day's fills are still recorded
    assert [e.get("amount") for _, e in env.store.events("live") if e.kind == "CashFlow"] == [300000.0]


def test_first_sync_without_opening_cash_fails_and_stays_first(env):
    Path(env.cfg["cashFlowsFile"]).write_text("date,type,amount_inr,note\n", encoding="utf-8")
    with pytest.raises(ValueError, match="OPENING row"):
        env.day(MON, FakeBroker(holdings=[hold("CCC-EQ", 7, 40.0)]))
    assert env.store.runs("sync")[-1].status == "failed" and list(env.store.events("live")) == []


def test_malformed_seed_fails_the_first_sync(env):
    Path(env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price\nAAA,ten,2026-08-01,100\n", encoding="utf-8")
    with pytest.raises(ValueError, match="qty 'ten'"):
        env.day(MON, FakeBroker())
    assert env.store.runs("sync")[-1].status == "failed"


@pytest.mark.parametrize(("row", "why"), [
    ("TSC,10,2026-08-03,100", "row 3: the market data store has no share 'TSC'; write its NSE symbol as it is today"),
    ("Tata Consultancy,10,2026-08-03,100", "row 3: the market data store has no share 'Tata Consultancy'"),
    ("aaa,10,2026-08-03,100", "row 3: the market data store has no share 'aaa'; did you mean AAA?"),
    ("aaa,10,2026-08-03,100,own", "row 3: the market data store has no share 'aaa'; did you mean AAA?"),
    ("CCC,10,2026-08-03,100", "row 3: CCC has not traded in the last month: write the symbol the share trades under today"),
    ("AAA,10,2026-08-03,1000", "row 3: entry_price 1000 can't be right: AAA traded between 90 and 110 from 2026-08-03 on"),
    ("AAA-EQ,10,2026-08-03,10", "row 3: entry_price 10 can't be right"),
])
def test_a_seed_row_the_store_contradicts_fails_the_first_sync_with_nothing_booked(env, row, why):
    """N08: a misspelt ticker was booked, then its ESTIMATED sale, and the real shares went to the own part, so the strategy never
    managed them; a price ten times the market was taken too. The record can't take a seed back."""
    env.market.closes_by = {("AAA", "2026-08-03"): 90.0, ("AAA", "2026-09-01"): 110.0}
    env.market.untraded = {"CCC"}
    Path(env.cfg["seedFile"]).write_text(f"ticker,qty,entry_date,entry_price,part\nBBB,1,2026-08-03,50\n{row}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(f"seed.csv: {why}")):
        env.day(MON, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]))
    assert list(env.store.events("live")) == [] and env.store.runs("sync")[-1].status == "failed"


def test_seed_rows_that_only_look_odd_are_booked_and_named(env):
    """A share only BSE lists is no NSE symbol, and shares allotted or received off the market can be dated on a day with no session."""
    env.market.closes_by = {("AAA", "2026-08-02"): 60.0}
    Path(env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price,part\nAAA-EQ,10,2026-08-02,100\nBAJAJ-AUTO,1,2026-08-03,9,\n"
                                         "BSEONLY,3,2026-08-03,5,own\n", encoding="utf-8")
    r = env.day(MON, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0), hold("BAJAJ-AUTO-EQ", 1, 9.0), hold("BSEONLY", 3, 5.0)]))
    assert [line.split(" (")[0] for line in r.lines if line.startswith("SEED_")] == ["SEED_DATE AAA", "SEED_UNKNOWN BSEONLY"]
    assert any("2026-08-02 (Sunday) was no trading session" in line for line in r.lines)
    assert {t: p.qty for t, p in env.book().positions("strategy").items()} == {"AAA": 10, "BAJAJ-AUTO": 1}
    assert env.book().position("BSEONLY", "own").qty == 3 and not any("MISSED" in line for line in r.lines)


def test_first_sync_without_holdings_stays_first(env):
    env.day(MON, FakeBroker(fail={"holdings"}))
    r = env.day(TUE, FakeBroker(holdings=[hold("CCC-EQ", 7, 40.0)]))
    p = env.book().position("CCC", "own")
    assert (p.avg, p.entry_source, p.opened) == (40.0, "UNKNOWN", "UNKNOWN") and any(line.startswith("UNSEEDED CCC") for line in r.lines)


def test_failed_tradebook_is_partial_and_the_next_run_reconciles_by_difference(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    r = env.day(TUE, FakeBroker(fail={"tradebook"}, holdings=[hold("AAA-EQ", 10, 100.0)]))
    assert r.status() == "partial"
    env.market.closes_by[("AAA", WED)] = 108.0
    r = env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 14, 102.0)]))  # Tuesday's 4 shares were never fetched
    assert any(line.startswith("MISSED_BUY AAA") for line in r.lines) and (env.book().held("AAA"), env.book().held("AAA", "own")) == (10, 4)


def test_a_sale_and_a_missed_buy_of_one_ticker_on_one_day_replay_alike(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.market.closes_by[("AAA", TUE)] = 104.0
    env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 4, 104.0, "2")], holdings=[hold("AAA-EQ", 10, 104.0)]))
    # the 4 shares bought back are above the signal's 10 (all filled on Monday): Deba's part
    assert (env.book().held("AAA"), env.book().held("AAA", "own")) == (6, 4) and env.store.verify().ok


def test_missed_trading_days_are_listed(env):
    env.day(MON, FakeBroker())
    r = env.day("2026-09-24", FakeBroker())
    assert any(line.startswith("Trading days with no sync") and TUE in line and WED in line for line in r.lines)


def test_oversell_is_flagged_in_the_digest(env):
    env.day(MON, FakeBroker())
    env.intent("AAA", "SELL", 3, TUE)
    r = env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 3, 50.0, "1")]))
    assert any(line.startswith("FLAG OVERSELL:AAA") for line in r.lines)


def test_deposit_is_an_external_flow(env):
    env.day(MON, FakeBroker())
    with open(env.cfg["cashFlowsFile"], "a", encoding="utf-8") as f:
        f.write(f"{TUE},DEPOSIT,50000,top-up\n")
    env.day(TUE, FakeBroker())
    assert (env.book().cash, env.book().flows) == (350000.0, [(TUE, 50000.0)])


def add_flows(env, *rows: str) -> None:
    with open(env.cfg["cashFlowsFile"], "a", encoding="utf-8") as f:
        f.write("".join(f"{r}\n" for r in rows))


def test_a_withdrawal_of_more_than_the_cash_waits_until_the_cash_is_there(env):
    """N07: a WITHDRAWAL above all the cash was booked and the record stood at Rs -4,00,000. The day's other rows and fills still go in, and
    the row is booked once a deposit covers it."""
    env.day(MON, FakeBroker())
    add_flows(env, f"{TUE},WITHDRAWAL,700000,typo", f"{TUE},DEPOSIT,1000,top-up")
    r = env.day(TUE, FakeBroker())
    assert any("INPUT NOT READ (flows.csv): the WITHDRAWAL of 700000.00" in line and "cash, 301000.00" in line for line in r.lines), r.lines
    assert r.partial and env.book().cash == 301000.0
    add_flows(env, f"{WED},DEPOSIT,500000,missed")
    assert not env.day(WED, FakeBroker()).partial and env.book().cash == 101000.0


def test_a_withdrawal_the_days_sale_pays_for_is_booked_that_day(env):
    """Legal: everything is in shares, they are sold, and the money is taken out on the same row date."""
    env.intent("AAA", "BUY", 2900)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 2900, 100.0, "1")], holdings=[hold("AAA-EQ", 2900, 100.0)]))
    left = env.book().cash
    env.intent("AAA", "SELL", 2900, TUE)
    add_flows(env, f"{TUE},WITHDRAWAL,200000,out")
    r = env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 2900, 100.0, "2")]))
    assert left < 200000 and not any("NOT READ" in line for line in r.lines) and 0 < env.book().cash < left + 90000


def test_a_first_sync_with_a_withdrawal_above_the_opening_cash_fails(env):
    add_flows(env, f"{MON},WITHDRAWAL,700000,typo")
    with pytest.raises(ValueError, match="flows.csv: the WITHDRAWAL of 700000.00"):
        env.day(MON, FakeBroker())
    assert list(env.store.events("live")) == []


def test_move_row_creates_move_event_once(env):
    env.day(MON, FakeBroker(holdings=[hold("CCC-EQ", 7, 40.0)]))  # CCC: own part, unknown
    (env.home / "inputs").mkdir(exist_ok=True)
    (env.home / "inputs" / "moves.csv").write_text(f"date,ticker,qty,to\n{TUE},CCC,7,strategy\n", encoding="utf-8")
    env.market.closes_by[("CCC", TUE)] = 42.0
    env.day(TUE, FakeBroker(holdings=[hold("CCC-EQ", 7, 40.0)]))
    env.day(WED, FakeBroker(holdings=[hold("CCC-EQ", 7, 40.0)]))
    moves = [e for _, e in env.store.events("live") if e.kind == "Move"]
    assert [(e.part, e.get("to"), e.get("closeValue")) for e in moves] == [("own", "strategy", 294.0)]
    assert env.book().held("CCC", "strategy") == 7


def test_missed_sell_then_correction_shows_in_the_journal(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0, ltp=104.0)]))
    r = env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 4, 100.0, ltp=104.0)]))  # the broker's LTP today prices the estimate
    key = f"ADJ-{TUE}-AAA-ESTIMATED-strategy-4"
    assert any(line.startswith("MISSED_SELL AAA") for line in r.lines) and any(key in line for line in r.lines)
    rows = env.export("journal.csv")
    assert rows[1][rows[0].index("source")] == "ESTIMATED" and rows[1][rows[0].index("exit_price")] == "104.0000"
    cash = env.book().cash
    (env.home / "inputs").mkdir(exist_ok=True)
    (env.home / "inputs" / "corrections.csv").write_text(f"trade_id,exit_price,exit_date\n{key},106,{MON}\n", encoding="utf-8")  # sold the day before
    (env.home / "inputs" / "notes.csv").write_text(f"trade_id,notes,reason,tags\n{key}#1,sold by hand,stop,manual\n", encoding="utf-8")
    env.day(WED, FakeBroker(holdings=[hold("AAA-EQ", 4, 100.0)]))
    rows = env.export("journal.csv")
    row = dict(zip(rows[0], rows[1], strict=True))
    assert (row["source"], row["exit_price"], row["notes"], row["tags"]) == ("CORRECTED", "106.0000", "sold by hand", "manual")
    assert env.book().cash == round(cash + 6 * 2.0, 2)
    for day in (MON, TUE):  # the correction (dated its sync day) never meets a book that lacks the sale it fixes (final review)
        assert replay.load_upto(env.store, "live", day).cash < cash + 1


def test_exports_written_atomically_and_open_in_excel_dialect(env):
    env.intent("AAA", "BUY", 10)
    env.market.closes_by[("AAA", MON)] = 101.0
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    out = env.home / "exports"
    assert sorted(p.name for p in out.iterdir()) == ["cash.csv", "holdings.csv", "journal.csv", "lots.csv", "nav.csv"]
    raw = (out / "holdings.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw
    rows = env.export("holdings.csv")
    row = dict(zip(rows[0], rows[1], strict=True))
    assert (row["part"], row["ticker"], row["qty"], row["close"], row["value"]) == ("strategy", "AAA", "10", "101.00", "1010.00")
    assert env.export("lots.csv")[1][:4] == ["strategy", "AAA", "FILL-2026-09-21-1", "10"]


def test_snapshots_retention_keeps_newest(env):
    snaps = env.home / "snapshots"
    snaps.mkdir(parents=True)
    for day in ("2026-01-02", "2026-03-02"):
        (snaps / f"holdings_{day}.json").write_text("{}", encoding="utf-8")
    (snaps / "funds_2026-01-02.json").write_text("{}", encoding="utf-8")
    sync_mod.housekeeping(env.home, date(2026, 9, 21), env.cfg)
    assert sorted(p.name for p in snaps.iterdir()) == ["funds_2026-01-02.json", "holdings_2026-03-02.json"]  # the newest of each kind stays
    (snaps / "holdings_2026-09-20.json").write_text("{}", encoding="utf-8")
    sync_mod.housekeeping(env.home, date(2026, 9, 21), env.cfg)
    assert sorted(p.name for p in snaps.iterdir()) == ["funds_2026-01-02.json", "holdings_2026-09-20.json"]


def test_a_second_writer_is_busy(env):
    with exclusive_lock(env.home / LOCK), pytest.raises(Busy):
        env.day(MON, FakeBroker())


def test_sell_without_signal_is_named(env):
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    r = env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "SELL", 4, 110.0, "2")], holdings=[hold("AAA-EQ", 6, 100.0)]))
    assert any(line.startswith("SELL_WITHOUT_SIGNAL AAA") for line in r.lines)
    assert env.book().held("AAA") == 6 and json.loads((env.home / "snapshots" / f"tradebook_{TUE}.json").read_text())["rows"]


def test_a_failed_tradebook_skips_reconciliation_so_a_retry_books_the_days_fills_once(env):
    env.intent("AAA", "BUY", 14)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    r = env.day(TUE, FakeBroker(fail={"tradebook"}, holdings=[hold("AAA-EQ", 14, 100.6)]))
    assert r.status() == "partial" and env.book().held("AAA") == 10 and not any(line.startswith("MISSED") for line in r.lines)
    r = env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 4, 102.0, "2")], holdings=[hold("AAA-EQ", 14, 100.6)]))  # the retry
    assert r.status() == "ok" and env.book().held("AAA") == 14 and not any(line.startswith("MISSED") for line in r.lines)


def test_a_go_live_day_split_of_an_unseeded_holding_is_inferred_not_left_owed(env):
    env.cfg["actionGraceDays"] = 2
    """A holding the seed left out is first booked on the go-live day itself, so a split with that ex-date scales nothing; it
    must not make reconcile wait for a credit it cannot explain (the review found it owed and held back for ever)."""
    Path(env.cfg["seedFile"]).write_text("ticker,qty,entry_date,entry_price\nBBB,5,2026-08-01,100\n", encoding="utf-8")
    env.market.acts.append(split(MON))
    env.day(MON, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0), hold("BBB-EQ", 5, 100.0)]))
    env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0), hold("BBB-EQ", 5, 100.0)]))
    lines = []
    for day in (WED, "2026-09-24", "2026-09-25", "2026-09-28"):
        lines += env.day(day, FakeBroker(holdings=[hold("AAA-EQ", 20, 50.0), hold("BBB-EQ", 5, 100.0)])).lines
    assert env.book().held("AAA", "own") == 20 and not any(line.startswith("CREDIT_OVERDUE") for line in lines)


def test_a_buy_above_the_signal_is_split_and_a_rerun_books_it_once(env):
    env.intent("AAA", "BUY", 6)
    broker = FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)])
    env.day(MON, broker)
    b = env.book()
    assert (b.held("AAA"), b.held("AAA", "own")) == (6, 4)
    total = Charges(COSTS).group("BUY", [{"qty": 10, "price": 100.0}])[0]
    assert round(sum(float(e.get("charges")) for _, e in env.store.events("live") if e.kind == "Buy"), 2) == round(total, 2)
    env.day(MON, broker, force=True)
    assert (env.book().held("AAA"), env.book().held("AAA", "own")) == (6, 4)


def test_a_later_day_with_a_fill_still_books_a_new_tickers_gap_as_a_missed_buy(env):
    """The review found the first-sync flag overwritten by a fill's charge, so a later gap read as UNSEEDED at no start date."""
    env.day(MON, FakeBroker())
    env.market.closes_by[("BBB", TUE)] = 50.0
    r = env.day(TUE, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 3, 100.0, "1")], holdings=[hold("AAA-EQ", 3, 100.0), hold("BBB-EQ", 4, 50.0)]))
    assert any(line.startswith("MISSED_BUY BBB") for line in r.lines) and not any(line.startswith("UNSEEDED") for line in r.lines)


def test_a_rerun_refuses_a_fill_the_broker_now_reports_differently(env):
    env.intent("AAA", "BUY", 6)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    with pytest.raises(ValueError, match="already recorded with other values"):
        env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 101.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]), force=True)


def valued(env, day: str) -> None:
    """The Engine's evening: the day's value."""
    data = {"closes": {}, "positionsValue": 0.0, "nav": 1.0, "flow": 0.0, "twrIndex": 1.0, "cash": 1.0, "benchClose": 1.0, "activeRegime": "BULL", "rung": 0}
    env.store.append([Event("live", "strategy", day, "Valued", f"VAL-{day}", data, "SIMULATED")], RunRecord(f"risk-{day}", "risk", day, day, "ok", {}))


@pytest.mark.parametrize("evenings, named", [((MON,), True), ((MON, TUE), False), ((), False)])
def test_a_purchase_after_an_evening_the_record_does_not_hold_names_the_evening(env, evenings, named):
    """S11-AGN-029: the record put back from a backup made before the Engine ran has lost the evening's orders."""
    env.day(MON, FakeBroker())
    for day in evenings:
        valued(env, day)
    env.day(TUE, FakeBroker())
    r = env.day(WED, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 3, 100.0, "1")], holdings=[hold("AAA-EQ", 3, 100.0)]))
    assert env.book().held("AAA", "own") == 3
    assert [line.split(":")[0] for line in r.lines if "NO_ENGINE_RUN" in line and "AAA" in line] == ([f"NO_ENGINE_RUN {TUE}"] if named else [])


@pytest.mark.parametrize("credited", [True, False])
def test_a_missed_buy_that_held_the_bonus_shares_too_is_taken_back_after_the_grace(env, credited):
    """S11-FUL: 3 bought and 10 of a bonus arrived on a day whose tradebook lacked them; the store learnt of the bonus later."""
    env.cfg["actionGraceDays"] = 3
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 23, 50.0)]))
    assert env.book().held("AAA") + env.book().held("AAA", "own") == 23
    env.market.acts.append(split(TUE, 2.0, "Bonus"))
    left = 23 if credited else 22  # one share off: the gap is not the bonus, so nothing is taken back
    lines = [env.day(day, FakeBroker(holdings=[hold("AAA-EQ", left, 50.0)])).lines for day in (WED, "2026-09-25", "2026-09-28", "2026-09-29")]
    b = env.book()
    assert not any(line.startswith("COUNTED_TWICE") for line in lines[0] + lines[1])  # Angel One may still be late
    assert any(line.startswith("COUNTED_TWICE AAA:") for line in lines[2]) is credited
    assert not any(line.startswith("COUNTED_TWICE") for line in lines[3]) and env.store.verify().ok
    if credited:
        assert b.held("AAA") + b.held("AAA", "own") == 23 and not any(line.startswith("CREDIT") for line in lines[3])


def test_shares_sold_unseen_before_a_split_leave_the_brokers_count_after_the_grace(env):
    """S12-MIS-007: 10 held, 4 sold unseen and the rest split 1:5; the 30 seen looked like 20 bought, and the split counted them again."""
    env.cfg["actionGraceDays"] = 3
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 30, 20.0)]))
    env.market.acts.append(split(TUE, 5.0))
    lines = [env.day(day, FakeBroker(holdings=[hold("AAA-EQ", 30, 20.0)])).lines for day in (WED, "2026-09-25", "2026-09-28", "2026-09-29")]
    b = env.book()
    assert b.held("AAA") + b.held("AAA", "own") == 30 and env.store.verify().ok
    assert [x.split(":")[0] for x in lines[2] if "AAA" in x][:2] == ["COUNTED_TWICE AAA", "MISSED_SELL AAA"]
    assert not any("CREDIT" in x or "COUNTED" in x for x in lines[3])


def test_a_purchase_nobody_saw_is_kept_while_the_new_shares_are_really_missing(env):
    env.cfg["actionGraceDays"] = 3
    env.intent("AAA", "BUY", 10)
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.day(TUE, FakeBroker(holdings=[hold("AAA-EQ", 13, 88.5)]))  # 3 more at 50, the split's 10 not credited
    env.market.acts.append(split(TUE))
    for day in (WED, "2026-09-25", "2026-09-28"):
        lines = env.day(day, FakeBroker(holdings=[hold("AAA-EQ", 13, 88.5)])).lines
    assert any(x.startswith("CREDIT_OVERDUE AAA: book 23, broker 13") for x in lines)


def test_an_old_split_learned_late_takes_back_the_buy_guessed_from_its_shares_at_once(env):
    """S12-MIS-073: 2 more bought and a 1:5 split in a month away; the first sync back guessed 50 bought, the store told of the split later."""
    env.intent("AAA", "BUY", 10)
    env.market.closes_by[("AAA", MON)] = 100.0
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    env.day("2026-10-26", FakeBroker(holdings=[hold("AAA-EQ", 60, 20.0)]))
    env.market.acts.append(split("2026-10-01", 5.0))
    env.market.closes_by[("AAA", "2026-10-26")] = 20.0
    lines = env.day("2026-10-27", FakeBroker(holdings=[hold("AAA-EQ", 60, 20.0)])).lines
    b = env.book()
    assert [x.split(":")[0] for x in lines if "AAA" in x][:2] == ["COUNTED_TWICE AAA", "MISSED_BUY AAA"] and env.store.verify().ok
    assert sorted(lot.qty for part in b.parts if (p := b.position("AAA", part)) for lot in p.lots) == [10, 50]


@pytest.mark.parametrize("kind", ["Dividend", "Bonus"])
def test_the_store_catching_up_after_the_first_sync_back_still_brings_an_old_action(env, kind):
    """S12-MIS-080, 081: away for a month; the sync ran first, and the next one looked back only the grace."""
    day, first, second = "2026-10-01", "2026-10-26", "2026-10-27"
    env.intent("AAA", "BUY", 10)
    env.market.closes_by[("AAA", MON)] = 100.0
    env.day(MON, FakeBroker(tradebook=[tb("AAA-EQ", "BUY", 10, 100.0, "1")], holdings=[hold("AAA-EQ", 10, 100.0)]))
    now = hold("AAA-EQ", 10, 100.0) if kind == "Dividend" else hold("AAA-EQ", 20, 50.0)
    env.day(first, FakeBroker(holdings=[now]))
    facts = {"perShare": 2.0} if kind == "Dividend" else {"ratio": 2.0}
    act = Event("live", "strategy", day, kind, f"ACT-AAA-{day}-{kind.lower()}", {"ticker": "AAA", **facts}, "STORE_ACTION")
    env.market.acts.append(act)
    env.market.closes_by[("AAA", first)] = 100.0
    env.day(second, FakeBroker(holdings=[now]))
    b = env.book()
    assert act.key in {e.key for _, e in env.store.events("live")} and b.held("AAA") == (10 if kind == "Dividend" else 20)
    assert [e for _, e in env.store.events("live") if e.source == "BROKER_AVG"] == []
