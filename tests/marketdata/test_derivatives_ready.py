"""Adding derivatives (architecture.md §9): a fake futures and options source is added without changing any existing port, table key or consumer.
The source and its config live only here: the test config names it in sources.contractMaster (the list, port ContractMaster) and
sources.contractBars (the day bars, port DailyBars); the update stores both, the underlying "NIFTY" as the stored "NIFTY 50"
(underlyingAliases), and md.instruments / md.bars(kind=...) read them back. No socket opens and nothing sleeps."""

import socket

import pandas as pd
import pytest

from marketdata.api import MarketData
from marketdata.config import load_config
from marketdata.core.models import BAR_COLS, Instrument, SourceLimits
from marketdata.core.ports import ContractMaster, DailyBars
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import FIRST, INDICES, Market, ist, seed, sources

NOW, THROUGH = ist("2026-12-14"), "2026-12-07"
WEEK = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
UNDERLYING, EXPIRY = "NIFTY", "2026-12-29"  # NSE's F&O name for the Nifty 50; December's monthly expiry
STORED = "NIFTY 50"  # the store's name for that index (fakes.INDICES)
FUT, OPT = "NIFTY26DECFUT", "NIFTY26DEC26000CE"


class FakeFno:
    """A fake F&O archive: one NIFTY future and one call option, a whole-market day file of their bars with open interest."""

    name, credentials, whole_market = "nse_fno", (), True

    def __init__(self, market: Market):
        self.market = market
        self.limits = SourceLimits(calls_per_second=1.0)
        self.calls: list[tuple] = []

    def contracts(self, as_of: str) -> list[Instrument]:
        self.calls.append(("contracts", as_of))
        terms = {"segment": "FO", "underlying": UNDERLYING, "expiry": EXPIRY, "lot_size": 75, "tick_size": 0.05}
        return [Instrument(symbol=FUT, kind="future", **terms), Instrument(symbol=OPT, kind="option", strike=26000.0, option_type="CE", **terms)]

    @staticmethod
    def oi(symbol: str, day: str) -> int:
        return (1_000_000 if symbol == FUT else 250_000) + 1_000 * WEEK.index(day)

    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        self.calls.append(("bars", day))
        rows = []
        for symbol, base in ((FUT, 26100.0), (OPT, 180.0)):
            c = base + WEEK.index(day)
            rows.append((symbol, day, c - 1, c + 2, c - 2, c, c - 1, 1000, c * 1000, self.oi(symbol, day)))
        df = pd.DataFrame(rows, columns=list(BAR_COLS))
        return df if symbols is None else df[df.symbol.isin(symbols)].reset_index(drop=True)

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        frames = [self.bars(d, [symbol]) for d in WEEK if start <= d <= end]
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=list(BAR_COLS))


@pytest.fixture(autouse=True)
def no_socket(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def test_fake_futures_and_option_need_no_core_change(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("MARKETDATA_HOME", str(home))
    cfg = load_config(env={})
    cfg["quality"]["minStocksPerDay"] = 10
    cfg["sampleCheck"]["stocks"] = 5
    cfg["indices"] = list(INDICES)
    cfg["historyStart"] = FIRST
    cfg["sources"]["contractMaster"] = {"order": ["nse_fno"], "chosen": False}  # the test config names the new source
    cfg["sources"]["contractBars"] = {"order": ["nse_fno"], "chosen": False}

    market = Market(NOW)
    fno = FakeFno(market)
    assert isinstance(fno, ContractMaster) and isinstance(fno, DailyBars)
    store = Store.open(home, read_only=False)
    seed(store, market, THROUGH)

    result = run_update(cfg, NOW, {**sources(market), fno.name: fno}, store, env={})
    store.close()
    assert (result.status, result.sessions) == ("ok", WEEK)
    assert [c for c in fno.calls if c[0] == "contracts"] == [("contracts", d) for d in WEEK]

    with MarketData.open(None, cfg, env={"MARKETDATA_HOME": str(home)}) as md:
        options = md.instruments(kind="option", underlying=UNDERLYING, expiry=EXPIRY)
        assert options[["symbol", "segment", "underlying", "expiry", "strike", "option_type", "lot_size"]].to_dict("records") == [
            {"symbol": OPT, "segment": "FO", "underlying": STORED, "expiry": EXPIRY, "strike": 26000.0, "option_type": "CE", "lot_size": 75}
        ]
        futures = md.instruments(kind="future", underlying=STORED, expiry=EXPIRY)
        assert futures.symbol.tolist() == [FUT]
        assert md.instruments("index").symbol.tolist() == sorted(INDICES)  # no second Nifty: "NIFTY" is the stored "NIFTY 50"
        for symbol, kind in ((OPT, "option"), (FUT, "future")):
            bars = md.bars([symbol], kind=kind)
            assert bars.date.tolist() == WEEK
            assert "open_interest" in bars.columns
            assert bars.open_interest.tolist() == [FakeFno.oi(symbol, d) for d in WEEK]
        assert len(md.bars(None, WEEK[0], WEEK[-1])) == 5 * 40  # the stocks are untouched: no contract among them
