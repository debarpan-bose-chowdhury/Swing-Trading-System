"""verify (services.compare): the source test, ported from the build's study script onto the module's ports, with fake providers.

The study's 22 offline tests, each moved to the function that now does its job (named after it in a comment), plus the actions
agreement, the Sensex row, the stress steps, the depth probe and the suggested order. No socket is opened and nothing sleeps.
"""

import itertools
import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from marketdata import cli
from marketdata.config import build_sources, load_config
from marketdata.core.calendar import Calendar
from marketdata.core.models import BAR_COLS, Action, Instrument, SourceLimits
from marketdata.errors import NoData, Paused, RateLimited, SourceError
from marketdata.providers.http import CallRecord
from marketdata.providers.yahoo import recorded_download
from marketdata.services import compare as cmp
from marketdata.services.compare import (
    BACKOFF_SECONDS,
    Meter,
    Recorder,
    Verify,
    agreement,
    coverage,
    depth_probe,
    quality,
    run_compare,
    sample_of,
    speed,
    split_check,
    stock_list,
    stress_source,
    summary_md,
    verify_config,
    window,
)
from tests.marketdata.fakes import (
    DIVIDEND,
    LAST,
    NETWORK,
    SPLIT,
    UNSERVED,
    FakeFiles,
    FakeSite,
    FakeStock,
    FakeYahoo,
    Market,
    ist,
    log_failed_download,
)

SECRETS = {
    "ANGEL_API_KEY": "fake-apikey-7f3a",
    "ANGEL_CLIENT_CODE": "FAKECLIENT42",
    "ANGEL_MPIN": "fake-mpin-9911",
    "ANGEL_TOTP_SECRET": "GEZDGNBVGY3TQOJQFAKESECRET",
    "SMTP_PASSWORD": "fake-smtp-pass",
}
HIDDEN = "2026-10-01"  # a session the fake SmartAPI lacks
DRIFT = ("S05", 1.02)  # the fake Yahoo's prices of S05 are 2% off


# ---------- fakes ----------------------------------------------------------------------------------------------------------------
class Emits:
    """A fake that reports each call to verify's recorder as HttpClient would."""

    on_call = None
    leak: str | None = None  # a URL text to report raw (the recorder must scrub secret values from it)

    def _call(self, method, *args):
        if self.on_call is not None:
            path = "/".join([method, *(a.replace(" ", "_") for a in args if isinstance(a, str))])
            self.on_call(CallRecord(self.name, self.leak or f"https://fake.test/{path}", 200, 100, 0.01, "ok"))
        super()._call(method, *args)


def _no_bars() -> pd.DataFrame:
    return pd.DataFrame(columns=list(BAR_COLS))


class Files(Emits, FakeFiles):
    """NSE's files: no Sensex (a BSE index)."""

    def index_bars(self, name, start, end):
        return _no_bars() if name == "SENSEX" else super().index_bars(name, start, end)


class Site(Emits, FakeSite):
    pass


class Stock(Emits, FakeStock):
    """SmartAPI: per stock, and every index (Sensex included); its index volumes differ from NSE's."""

    def index_bars(self, name, start, end):
        self._call("index_bars", name, start, end)
        idx = self.market.index(name, start, end)
        return idx.assign(volume=idx.volume * 3)


class Yahoo(Emits, FakeYahoo):
    """Yahoo: 50 stocks a call, every index, the split and the dividend."""

    def index_bars(self, name, start, end):
        self._call("index_bars", name, start, end)
        return self.market.index(name, start, end)

    def actions(self, start, end, symbols):
        got = super().actions(start, end, symbols)
        sym, ex, ratio = SPLIT
        return got + ([Action(sym, ex, "split", ratio, None, self.name)] if sym in (symbols or []) and start <= ex <= end else [])


def fakes(market: Market) -> dict:
    stock = Stock(market, "smartapi")
    stock.hide = {HIDDEN}
    yahoo = Yahoo(market, symbols_per_call=50)
    yahoo.scale = {DRIFT[0]: DRIFT[1]}
    return {"nse_files": Files(market), "nse_site": Site(market), "smartapi": stock, "yahoo": yahoo}


def go(out, reg, names=("nse_files", "smartapi", "yahoo", "nse_site"), *, cfg=None, env=None, **kw):
    def build(cfg_, env_, calendar, on_call):
        for source in reg.values():
            source.on_call = on_call
        return reg

    env = {**(dict(SECRETS) if env is None else env), "MARKETDATA_HOME": str(out.parent / "home")}
    path = run_compare(cfg or load_config(env={}), None if names is None else list(names), years=1, out=out, env=env, now=ist(LAST),
                       build=build, sleep=lambda s: None, **kw)  # fmt: skip
    return path, json.loads((path / "results.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    """One whole run (holidays and stock list from the fake site, stress on), shared by the tests that only read its outputs."""
    market = Market(ist(LAST), stocks=6)
    reg = fakes(market)
    cfg = load_config(env={})
    before = json.dumps(cfg, sort_keys=True)
    out, res = go(tmp_path_factory.mktemp("verify") / "out", reg, cfg=cfg, stress=True)
    return SimpleNamespace(out=out, res=res, reg=reg, market=market, cfg=cfg, cfg_before=before, summary=(out / "summary.md").read_text(encoding="utf-8"))


def frame(rows) -> pd.DataFrame:
    """rows: (symbol, date, open, high, low, close, volume)."""
    df = pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume"])
    return df.assign(prev_close=float("nan"), value=float("nan"), open_interest=float("nan"))[list(BAR_COLS)]


class Clock:
    """A clock that only moves when slept on (or by hand)."""

    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def raises(error):
    def call():
        raise error

    return call


# ---------- calendar and stock list (study: test_calendar, test_stock_list_uses_newest_file) -------------------------------------
def test_window_follows_the_calendar():
    cal = Calendar({"2026-12-25": "holiday", "2026-11-08": "special"})
    start, end, sessions = window(cal, ist("2026-12-14", "10:00"), 1)
    assert end == "2026-12-11"  # before 20:00 IST the Monday isn't final: the Friday is
    assert start == sessions[0] == "2025-12-11" and sessions[-1] == end
    assert "2026-11-08" in sessions and "2026-12-12" not in sessions  # a special Sunday in, a Saturday out
    assert window(cal, ist("2026-12-14", "20:30"), 1)[1] == "2026-12-14"
    assert window(cal, datetime(2026, 12, 14, 15, 0, tzinfo=UTC), 1)[1] == "2026-12-14"  # a UTC clock: 20:30 IST
    assert window(cal, ist("2026-12-26", "21:00"), 2)[1] == "2026-12-24"  # Christmas a holiday, the 26th a Saturday


def test_stock_list_and_sample():
    found = [
        Instrument("TCS", "equity", series="EQ"),
        Instrument("ABC", "equity", series="BE"),
        Instrument("XYZ", "equity", series="N1"),  # not a kept series
        Instrument("NIFTY 50", "index"),
        Instrument("TCS", "equity", series="EQ"),
        Instrument("INFY", "equity", series="BZ"),
    ]
    assert stock_list(found) == ["ABC", "INFY", "TCS"]
    assert stock_list(found, 1) == ["ABC"]
    assert sample_of(list("ABCDEFGHIJ"), 3) == ["A", "D", "G"]  # spread over the list, not its head
    assert sample_of(["A", "B"], 5) == ["A", "B"]


# ---------- the sources verify builds (study: test_nse_urls) ---------------------------------------------------------------------
def test_verify_config_reads_the_network_and_caches_for_the_run(tmp_path):
    cfg = load_config(env={})
    got = verify_config(cfg, tmp_path / "cache")
    assert got["nseFiles"]["localDirs"] == [] and got["nseFiles"]["cacheDir"] == str(tmp_path / "cache")
    assert cfg["nseFiles"]["localDirs"] == ["backtest/data/bhav/raw"]  # the caller's config is not changed
    built = build_sources(got, {}, calendar=Calendar({}), session=object())  # built lazily: no call is made
    assert built.registry["nse_files"].local_dirs == [] and built.registry["nse_files"].cache_dir == tmp_path / "cache"
    assert "smartapi" not in built.registry  # no credentials in this env


# ---------- the phases (study: test_parse_udiff_filters_series_and_symbols, test_parse_legacy, test_parse_index) -----------------
def test_daily_phase_asks_a_whole_market_source_once_and_per_stock_sources_in_chunks(full):
    universe = full.res["run"]["universe"]
    assert universe == stock_list(full.market.instruments(full.market.newest()))
    assert full.reg["nse_files"].asked("bars").count((LAST,)) == 2  # the daily phase, and the backfill's last session
    daily = full.res["speed"]
    assert daily["nse_files"]["daily"]["asks"] == 1
    assert daily["smartapi"]["daily"]["asks"] == len(universe)  # one stock a call
    assert daily["yahoo"]["daily"]["asks"] == 1  # 50 stocks a call
    assert full.reg["yahoo"].asked("bars") == [(LAST, tuple(universe))]
    assert "daily" not in daily.get("nse_site", {})  # no DailyBars port


def test_backfill_phase_reads_each_session_and_a_sample_of_histories(tmp_path):
    market = Market(ist(LAST), stocks=6)
    reg = fakes(market)
    _, res = go(tmp_path / "out", reg, ("nse_files", "smartapi"), sample=3, calendar=market.calendar)
    start, end = res["run"]["start"], res["run"]["end"]
    sample = sample_of(res["run"]["universe"], 3)
    assert res["run"]["sample"] == sample
    assert [a for a in reg["smartapi"].asked("history") if a[1:] == (start, end)] == [(s, start, end) for s in sample]
    days = [a[0] for a in reg["nse_files"].asked("bars")]
    assert set(res["run"]["sessions"]) <= set(days)
    assert res["speed"]["nse_files"]["backfill"]["asks"] == len(res["run"]["sessions"])
    assert res["speed"]["smartapi"]["backfill"]["asks"] == 3
    assert res["quality"]["nse_files"]["stocks_asked"] == len(res["run"]["universe"]) and res["quality"]["smartapi"]["stocks_asked"] == 3


def test_index_phase_compares_prices_not_volumes(full):
    idx = full.res["index"]
    served = [d for d in full.res["run"]["sessions"] if full.market.published(d) and d >= full.market.sessions[0]]
    assert idx["bars"]["NIFTY 50"]["nse_files"]["rows"] == len(served)
    assert idx["bars"]["NIFTY 50"]["nse_files"]["missing_sessions"] == len(full.res["run"]["sessions"]) - len(served)
    pair = idx["agreement"]["NIFTY 50"]["nse_files vs smartapi"]
    assert pair["matched"] == len(served) and pair["share"] == 1.0  # SmartAPI's index volumes are 3x NSE's: not compared


# ---------- asking a source (study: test_nse_day_404_and_rate_limit, test_totp_rfc6238_vector, test_yahoo_fetch_ok) ---------------
def test_no_data_and_rate_limits_are_counted():
    v = Verify(Recorder(str), sleep=lambda s: None)
    v.recorder.phase = "daily"
    assert v.ask("nse_files", "bars 2026-12-25", raises(NoData("nse_files", "404", 404))) is None
    m = v.meter("nse_files")
    assert (m.asks, m.no_data, m.errors) == (1, 1, 0)
    tries = []

    def limited():
        tries.append(1)
        raise RateLimited("yahoo", "rate limited (HTTP 429)", 429)

    assert v.ask("yahoo", "bars", limited) is None
    m = v.meter("yahoo")
    assert len(tries) == 3 and (m.limit_hits, m.retries, m.errors) == (3, 2, 1)  # retried as the router retries
    assert any("yahoo daily bars: RateLimited" in e for e in v.errors)


def test_retries_are_counted_and_a_paused_source_is_not_asked_again():
    v = Verify(Recorder(str), sleep=lambda s: None)
    v.recorder.phase = "backfill"
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] == 1:
            raise SourceError("smartapi", "HTTP 502", 502)
        return frame([("TCS", "2026-12-07", 1, 2, 0.5, 1.5, 10), ("TCS", "2026-12-08", 1, 2, 0.5, 1.5, 10)])

    assert len(v.ask("smartapi", "history TCS", flaky)) == 2
    m = v.meter("smartapi")
    assert (m.retries, m.rows, m.errors) == (1, 2, 0)
    assert v.ask("smartapi", "history INFY", raises(Paused("smartapi", "login refused: AB7001"))) is None
    asked = []
    assert v.ask("smartapi", "history ITC", lambda: asked.append(1)) is None
    assert not asked and m.skipped == 1 and v.paused == {"smartapi": "login refused: AB7001"}


def test_failures_in_a_row_stop_asking_a_source_for_the_phase():
    v = Verify(Recorder(str), sleep=lambda s: None, max_in_row=3)
    v.recorder.phase = "backfill"
    calls = []

    def down():
        calls.append(1)
        raise SourceError("nse_files", "ConnectionError")

    for _ in range(5):
        v.ask("nse_files", "bars", down)
    m = v.meter("nse_files")
    assert len(calls) == 9 and m.errors == 3 and m.skipped == 2  # 3 asks of 3 tries, then 2 not asked
    assert any("stopped after 3 failures in a row" in e for e in v.errors)
    v.recorder.phase = "index"  # a new phase asks again
    assert v.ask("nse_files", "index", _no_bars) is not None


# ---------- ports a source lacks (study: test_scrip_tokens) ----------------------------------------------------------------------
def test_ports_a_source_lacks_are_skipped(full):
    assert set(full.res["speed"]) == {"nse_files", "smartapi", "yahoo", "nse_site"}
    assert "nse_site" not in full.res["quality"]  # no DailyBars
    assert "smartapi" not in full.res["actions"]["sources"] and "nse_site" in full.res["actions"]["sources"]  # SmartAPI has no actions
    assert set(full.res["index"]["bars"]["SENSEX"]) == {"nse_files", "smartapi", "yahoo"}  # IndexBars only
    assert not full.reg["nse_site"].asked("bars")


# ---------- the request log (study: test_candles_chunks_and_parses, test_candles_rate_limit_codes) --------------------------------
def test_requests_csv_tags_each_request_with_its_phase(full):
    rows = pd.read_csv(full.out / "requests.csv", dtype=str, keep_default_na=False)
    assert list(rows.columns) == list(cmp.REQUEST_COLS)
    phases = set(rows[rows.source == "nse_files"].phase)
    assert {"daily", "backfill", "index", "actions", "depth", "stress"} <= phases
    assert "setup" in set(rows[rows.source == "nse_site"].phase)  # the holidays and the stock list
    assert (rows.url.str.startswith("https://fake.test/")).all()
    daily = rows[(rows.source == "smartapi") & (rows.phase == "daily")]
    assert len(daily) == full.res["speed"]["smartapi"]["daily"]["requests"] == len(full.res["run"]["universe"])


def test_a_rate_limited_source_is_counted_through_the_run(tmp_path):
    market = Market(ist(LAST), stocks=6)
    reg = fakes(market)
    left = {"n": 1}

    def once(method, *args):
        if method == "bars" and left["n"]:
            left["n"] -= 1
            raise RateLimited("yahoo", "download of 6 ticker(s): rate limited")

    reg["yahoo"].fail = once
    _, res = go(tmp_path / "out", reg, ("nse_files", "yahoo"), calendar=market.calendar)
    sp = res["speed"]["yahoo"]["daily"]
    assert (sp["asks"], sp["limit_hits"], sp["retries"], sp["errors"]) == (1, 1, 1, 0)
    assert res["suggested"]["dailyBars"]["rows"]["yahoo"]["limit_hits"] == 1


# ---------- secrets (study: test_secrets_never_in_call_log, test_no_token) -------------------------------------------------------
def test_no_secret_value_in_any_output(tmp_path, caplog):
    market = Market(ist(LAST), stocks=4)
    reg = fakes(market)
    reg["nse_site"].leak = f"https://fake.test/x?apikey={SECRETS['ANGEL_API_KEY']}"  # a raw secret in a URL: scrubbed

    def refuse(method, *args):
        if method == "history" and args[0] == "S00":
            raise SourceError("smartapi", f"refused {SECRETS['ANGEL_MPIN']} {SECRETS['ANGEL_CLIENT_CODE']}")

    reg["smartapi"].fail = refuse
    with caplog.at_level(logging.DEBUG):
        out, res = go(tmp_path / "out", reg)
    assert any("smartapi backfill history S00: SourceError: smartapi: refused redacted redacted" in e for e in res["errors"])
    files = sorted(p for p in out.rglob("*") if p.is_file())
    assert {p.name for p in files} == {"summary.md", "results.json", "requests.csv", "mismatches.csv"}
    for text in [p.read_text(encoding="utf-8") for p in files] + [caplog.text]:
        for value in SECRETS.values():
            assert value not in text


def test_a_source_without_credentials_is_left_out_by_name(tmp_path):
    market = Market(ist(LAST), stocks=4)
    reg = fakes(market)
    del reg["smartapi"]  # build_sources leaves it out when ANGEL_* are not all set
    _, res = go(tmp_path / "out", reg, ("nse_files", "smartapi"), env={"ANGEL_API_KEY": "<your key>"}, calendar=market.calendar)
    assert res["run"]["sources"] == ["nse_files"]
    note = next(e for e in res["errors"] if e.startswith("smartapi left out"))
    assert "ANGEL_API_KEY" in note and "ANGEL_MPIN" in note and "<your key>" not in note
    assert res["quality"]["nse_files"]["rows"] > 0


def test_unknown_source_and_bad_numbers_are_refused_before_anything_runs(tmp_path):
    for names, kw in ((["nse_files", "bloomberg"], {}), (["nse_files"], {"years": 0}), (["nse_files"], {"limit": 0}), ([], {})):
        with pytest.raises(ValueError):
            run_compare(load_config(env={}), names, out=tmp_path / "out", env={}, **kw)
    assert not (tmp_path / "out").exists()


# ---------- Yahoo's downloads (study: test_tidy_yahoo, test_yahoo_block_detected_from_log) ---------------------------------------
def test_yahoo_downloads_are_recorded():
    seen = []
    clock = Clock()

    def download(tickers, **kw):
        clock.t += 1.5
        return pd.DataFrame({"Close": [1.0]})

    got = recorded_download(seen.append, download, clock)(["TCS.NS", "INFY.NS"], interval="1d", start="2026-12-01")
    assert len(got) == 1
    assert seen == [CallRecord("yahoo", "yfinance download 2 ticker(s) start=2026-12-01", None, 0, 1.5, "ok")]


def test_yahoo_blocks_are_recorded_as_rate_limited():
    seen = []

    def logs_block(tickers, **kw):
        logging.getLogger("yfinance").error("Too Many Requests. Rate limited.")
        return pd.DataFrame()

    def raises_block(tickers, **kw):
        raise RuntimeError("YFRateLimitError: Too Many Requests")

    def raises_other(tickers, **kw):
        raise KeyError("x")

    recorded_download(seen.append, logs_block)(["TCS.NS"])
    for fn in (raises_block, raises_other):
        with pytest.raises((RuntimeError, KeyError)):
            recorded_download(seen.append, fn)(["TCS.NS"])
    assert [r.outcome for r in seen] == ["rate_limited", "rate_limited", "error"]
    assert not [h for h in logging.getLogger("yfinance").handlers if type(h).__name__ == "_Listen"]


# ---------- measures (study: test_quality, test_agree_and_mismatch, test_split_check, test_speed_and_summary) ----------------------
def test_quality_counts_rule_rejections_and_missing_days():
    cal = Calendar({})
    df = frame(
        [
            ("TCS", "2026-12-07", 1, 2, 0.5, 1.5, 10),
            ("TCS", "2026-12-08", 1, 2, 0.5, 1.5, 10),
            ("TCS", "2026-12-08", 1, 2, 0.5, 1.5, 10),  # repeated: both rows rejected
            ("TCS", "2026-12-09", 1, 0.9, 0.5, 1.5, 10),  # high below open
            ("TCS", "2026-12-10", 3, 3.2, 2.9, 3.0, 10),  # doubled with no action: a warning, kept
            ("TCS", "2026-12-12", 1, 2, 0.5, 1.5, 0),  # a Saturday with no volume
        ]
    )
    sessions = [d.isoformat() for d in cal.days(*(datetime.fromisoformat(d).date() for d in ("2026-12-07", "2026-12-11")))]
    q = quality(df, ["TCS", "INFY"], sessions, load_config(env={})["quality"], cal)
    assert q["stocks_asked"] == 2 and q["stocks_returned"] == 1 and q["rows"] == 6 and q["kept"] == 2
    assert q["rejected"] == {"DUP_IN_BATCH": 2, "NON_TRADING_DAY": 1, "OHLC": 1} and q["rejected_rows"] == 4 and q["jump_warnings"] == 1
    assert q["missing_stock_days"] == 3 and q["worst_missing"] == {"TCS": 3}  # the 8th, 9th and 11th
    assert q["latest"] == "2026-12-10"
    kept = df.iloc[[0, 4]]
    assert coverage(kept, ["TCS", "INFY"], sessions) == 0.2  # 2 of 2 stocks x 5 sessions


def test_agreement_and_mismatches():
    a = frame([("TCS", "2026-12-07", 1, 2, 0.5, 1.5, 100), ("TCS", "2026-12-08", 1, 2, 0.5, 1.5, 100)])
    b = frame([("TCS", "2026-12-07", 1, 2, 0.5, 1.5, 101), ("TCS", "2026-12-08", 1, 2, 0.5, 3.0, 100)])
    res, mism = agreement({"nse_files": a, "yahoo": b, "smartapi": None}, 0.005, 0.05)
    pair = res["nse_files vs yahoo"]
    assert pair["matched"] == 2 and pair["agreeing"] == 1 and pair["share"] == 0.5
    assert pair["columns"]["close"] == 0.5 and pair["columns"]["volume"] == 1.0 and pair["mismatch_stocks"] == 1
    assert list(mism.columns) == list(cmp.MISMATCH_COLS) and list(mism.pair) == ["nse_files vs yahoo"] and list(mism.column) == ["close"]
    assert set(res) == {"nse_files vs yahoo"}  # a source with no frame is in no pair


def test_split_check_tells_raw_from_adjusted_prices():
    split = Action("TCS", "2026-12-08", "split", 2.0, None, "yahoo")
    raw = frame([("TCS", "2026-12-07", 100, 100, 100, 100, 1), ("TCS", "2026-12-08", 50, 50, 50, 50, 1)])
    smooth = frame([("TCS", "2026-12-07", 50, 50, 50, 50, 1), ("TCS", "2026-12-08", 50, 50, 50, 50, 1)])
    [row] = split_check([split, split], {"nse_files": raw, "smartapi": smooth, "yahoo": raw.iloc[:1]})
    assert row["symbol"] == "TCS" and row["ratio"] == 2.0 and row["found_by"] == ["yahoo"]
    assert "unadjusted" in row["nse_files"] and "adjusted" in row["smartapi"] and "unadjusted" not in row["smartapi"]
    assert row["yahoo"] == "no data"


def test_split_check_tells_a_small_bonus_from_adjusted_prices():
    bonus = Action("TCS", "2026-12-08", "bonus", 1.2, None, "yahoo")  # 1:5
    raw = frame([("TCS", "2026-12-07", 120, 120, 120, 120, 1), ("TCS", "2026-12-08", 101, 101, 101, 101, 1)])
    smooth = frame([("TCS", "2026-12-07", 100, 100, 100, 100, 1), ("TCS", "2026-12-08", 101, 101, 101, 101, 1)])
    [row] = split_check([bonus], {"nse_files": raw, "yahoo": smooth})
    assert "unadjusted" in row["nse_files"] and "unadjusted" not in row["yahoo"]


def test_split_check_combines_a_same_day_split_and_bonus_per_source():
    """split_check kept one ratio per stock and ex-date (the last action's), so NSE's AHCL split 5 and bonus 2 on 24 Apr 2026 were
    checked against 2 alone and its raw x10 jump read "adjusted". Each source's same-day splits and bonuses now multiply into one
    ratio, a source's repeated action counts once, and the row keeps every source's combined ratio."""
    site = [Action("AHCL", "2026-04-24", "split", 5.0, None, "nse_site"), Action("AHCL", "2026-04-24", "bonus", 2.0, None, "nse_site")]
    files = Action("AHCL", "2026-04-24", "split", 10.0, None, "nse_files prev_close")
    raw = frame([("AHCL", "2026-04-23", 899, 899, 899, 899, 1), ("AHCL", "2026-04-24", 100, 100, 100, 100, 1)])  # x8.99
    [row] = split_check([*site, site[1], files], {"nse_files": raw})
    assert row["ratio"] == 10.0 and row["ratios"] == {"nse_site": 10.0, "nse_files prev_close": 10.0}
    assert "unadjusted" in row["nse_files"]
    differ = [Action("X", "2026-04-24", "split", 5.0, None, "yahoo"), Action("X", "2026-04-24", "split", 10.0, None, "nse_files prev_close")]
    [row] = split_check(differ, {"nse_files": raw.assign(symbol="X")})
    assert row["ratios"] == {"yahoo": 5.0, "nse_files prev_close": 10.0}
    assert "unadjusted" in row["nse_files"], "a jump matching any source's ratio is raw"
    md = summary_md({"splits": [row]})
    assert "ratios yahoo 5, nse_files prev_close 10" in md and "ratios {" not in md


def test_verify_keeps_a_sources_first_action_of_a_kind_on_a_stock_day_as_the_store_does(tmp_path):
    """Verify multiplied every distinct (kind, ratio) of a source's stock-day, while the store keeps the first of each kind, so a
    source giving split 2 and split 5 for one day read 10 in verify and 2 in the store. Verify now keeps the first of each kind, then
    multiplies the split and the bonus, and notes the conflict."""
    two = [Action("X", "2026-04-24", "split", 2.0, None, "yahoo"), Action("X", "2026-04-24", "split", 5.0, None, "yahoo"),
           Action("X", "2026-04-24", "bonus", 1.5, None, "yahoo")]  # fmt: skip
    raw = frame([("X", "2026-04-23", 300, 300, 300, 300, 1), ("X", "2026-04-24", 100, 100, 100, 100, 1)])
    [row] = split_check(two, {"nse_files": raw})
    assert row["ratios"] == {"yahoo": 3.0}
    sample = {"X"}
    got = cmp.actions_agreement({"yahoo": two}, {"yahoo": sample}, [], sample, sample)
    assert got["sources"]["yahoo"]["splits"] == 1
    divs = [Action("X", "2026-04-24", "dividend", None, 2.0, "yahoo"), Action("X", "2026-04-24", "dividend", None, 3.0, "yahoo"),
            Action("Y", "2026-04-24", "dividend", None, 1.0, "yahoo")]  # fmt: skip
    pair = cmp.actions_agreement({"yahoo": divs, "nse_site": [Action("X", "2026-04-24", "dividend", None, 2.0, "nse_site")]},
                                 {"yahoo": {"X", "Y"}, "nse_site": {"X", "Y"}}, [], {"X", "Y"}, {"X", "Y"})  # fmt: skip
    assert pair["pairs"]["nse_site vs yahoo"]["dividend_amount_differs"] == 0  # yahoo's first dividend, 2, as the store keeps
    tagged = [Action("Z", "2026-04-24", "split", 2.0, None, "tape"), Action("Z", "2026-04-24", "split", 2.0, None, "nse_prev_close")]
    assert cmp._splits(tagged, {"Z"}) == {("Z", "2026-04-24"): 2.0}  # one source's split, whatever name it carries, counts once

    market = Market(ist(LAST), stocks=4)
    reg = fakes(market)
    sym, ex, _ = SPLIT
    plain = reg["nse_site"].actions
    reg["nse_site"].actions = lambda start, end, symbols: plain(start, end, symbols) + [
        Action(sym, ex, "split", 2.0, None, "nse_site"), Action(sym, ex, "split", 5.0, None, "nse_site")]  # fmt: skip
    _, res = go(tmp_path / "out", reg, ("nse_files", "nse_site"), calendar=market.calendar)
    assert any(e == f"nse_site actions: {sym} {ex} split 2 kept, split 5 also given" for e in res["errors"])


def test_actions_agreement_compares_a_combined_split_and_bonus():
    """_splits kept one of a same-day split and bonus, so nse_files' split 10 (from prev_close) against the NSE site's split 5 and
    bonus 2 counted as a ratio that differs. Each source's same-day splits and bonuses now multiply before sources are compared."""
    sample = {"AHCL"}
    found = {
        "nse_files": [Action("AHCL", "2026-04-24", "split", 10.0, None, "nse_files")],
        "nse_site": [Action("AHCL", "2026-04-24", "split", 5.0, None, "nse_site"), Action("AHCL", "2026-04-24", "bonus", 2.0, None, "nse_site")],
    }
    implied = [Action("AHCL", "2026-04-24", "split", 10.0, None, "nse_prev_close")]
    got = cmp.actions_agreement(found, dict.fromkeys(found, sample), implied, sample, sample, own_prev_close={"nse_files"})
    pair = got["pairs"]["nse_files vs nse_site"]
    assert (pair["splits_a"], pair["splits_b"], pair["splits_both"], pair["split_ratio_differs"]) == (1, 1, 1, 0)
    site = got["sources"]["nse_site"]
    assert (site["splits"], site["confirmed"], site["differs"]) == (1, 1, 0)
    assert got["prev_close"]["nse_site"] == {"splits": 1, "shown": 1, "own": False}


def test_speed_and_summary():
    m = Meter(asks=2, rows=100, retries=1, limit_hits=1)
    sp = speed(m, [{"seconds": 0.2, "outcome": "ok", "bytes": 1000}, {"seconds": 0.4, "outcome": "rate_limited", "bytes": 0}], 2.0)
    assert sp["requests"] == 2 and sp["rate_limited_requests"] == 1 and sp["failed_requests"] == 1 and sp["latency_p95"] == 0.4
    assert sp["rows_per_second"] == 50.0 and sp["megabytes"] == 0.0
    res = {"run": {"finished": "t", "sources": ["nse_files"], "universe": ["TCS"], "sample": ["TCS"], "start": "a", "end": "b", "sessions": []},
           "speed": {"nse_files": {"daily": sp}}, "errors": ["e"]}  # fmt: skip
    md = summary_md(res)
    assert "| nse_files | 2.0 | 2 | 2 | 1 | 100 | 0 | 50.0 | 1 | 1 | 0 | 0 | 0 |" in md  # failed requests, empty and skipped columns
    assert "## Errors" in md and md.rstrip().splitlines()[0].startswith("# Source test")
    assert "## Suggested source order" in md


# ---------- the command (study: test_check_mode) ---------------------------------------------------------------------------------
def test_cli_verify_runs_run_compare(tmp_path, monkeypatch, capsys):
    seen = []

    def fake(cfg, sources, years, limit, stress, *, env, now):
        seen.append((sources, years, limit, stress, env.get("MARKETDATA_HOME")))
        return tmp_path / "v"

    monkeypatch.setattr(cli, "run_compare", fake)
    env = {"MARKETDATA_HOME": str(tmp_path / "home"), "MARKETDATA_CREDENTIALS": str(tmp_path / "none.env")}
    code = cli.main(["verify", "--sources", "nse_files, yahoo", "--years", "1", "--limit", "5", "--stress"], env=env, now=ist(LAST))
    out = capsys.readouterr().out
    assert code == 0 and seen == [(["nse_files", "yahoo"], 1, 5, True, str(tmp_path / "home"))] and str(tmp_path / "v" / "summary.md") in out
    assert cli.main(["verify"], env=env, now=ist(LAST)) == 0 and seen[-1][:4] == (None, 2, None, False)  # run_compare's default sources
    monkeypatch.undo()
    code = cli.main(["verify", "--sources", "nse_files,bloomberg"], env=env, now=ist(LAST))
    assert code == 1 and "bloomberg" in capsys.readouterr().err


# ---------- end to end, every source faked (study: test_main_end_to_end) ---------------------------------------------------------
def test_run_compare_end_to_end(full):
    res, out = full.res, full.out
    assert res["run"]["sources"] == ["nse_files", "smartapi", "yahoo", "nse_site"]
    assert res["run"]["calendar"] == "holidays from nse_site"
    assert res["run"]["end"] == LAST and res["run"]["years"] == 1
    assert res["agreement"]["nse_files vs smartapi"]["share"] == 1.0
    drift = res["agreement"]["nse_files vs yahoo"]
    assert drift["mismatch_stocks"] == 1 and drift["share"] < 1
    mism = pd.read_csv(out / "mismatches.csv")
    assert set(mism[mism.pair == "nse_files vs yahoo"].symbol) == {DRIFT[0]}
    assert res["quality"]["nse_files"]["rejected_rows"] == 0
    assert res["quality"]["smartapi"]["missing_stock_days"] == len(res["run"]["universe"])  # HIDDEN, for every stock
    assert set(res["stress"]) == {"nse_files", "smartapi", "yahoo"}
    assert not (out / ".cache").exists()
    assert full.summary.startswith("# Source test")
    assert json.dumps(full.cfg, sort_keys=True) == full.cfg_before  # config is never changed
    assert load_config(env={})["sources"]["dailyBars"]["chosen"] is True  # the packaged choice, untouched by verify


# ---------- added for the module: actions, Sensex, depth, stress, the suggested order -------------------------------------------
def test_actions_agreement(full):
    acts = full.res["actions"]
    assert acts["sources"]["nse_files"]["splits"] == 1 and acts["sources"]["yahoo"]["splits"] == 1
    assert acts["sources"]["yahoo"]["dividends"] == 1 and acts["sources"]["nse_site"]["dividends"] == 1
    assert acts["prev_close"]["yahoo"] == {"splits": 1, "shown": 1, "own": False}  # NSE's prev_close shows the split Yahoo reports
    assert acts["prev_close"]["nse_files"] == {"splits": 1, "shown": 1, "own": True}  # nse_files' splits are built from it
    assert acts["sources"]["yahoo"]["confirmed"] == 2 and acts["sources"]["nse_files"]["confirmed"] == 1  # by Yahoo, not by itself
    assert acts["pairs"]["nse_files vs yahoo"]["splits_both"] == 1
    assert acts["pairs"]["nse_site vs yahoo"]["dividends_both"] == 1 and acts["pairs"]["nse_site vs yahoo"]["dividend_amount_differs"] == 0
    [split] = full.res["splits"]
    assert (split["symbol"], split["date"]) == SPLIT[:2] and "unadjusted" in split["nse_files"] and "unadjusted" in split["smartapi"]
    assert "## Corporate actions" in full.summary and DIVIDEND[0] not in [s["symbol"] for s in full.res["splits"]]


def test_sensex_row(full):
    sensex = full.res["sensex"]
    assert sensex["nse_files"]["rows"] == 0
    rows = full.res["index"]["bars"]["NIFTY 50"]["nse_files"]["rows"]
    assert sensex["smartapi"]["rows"] == sensex["yahoo"]["rows"] == rows > 0
    lines = full.summary.splitlines()
    head = lines.index("## Sensex")
    table = lines[head : head + 8]
    assert any(line.startswith("| nse_files | 0 | not served") for line in table)
    assert any(line.startswith(f"| smartapi | {rows} | {sensex['smartapi']['first']} | {LAST} |") for line in table)
    assert any(line.startswith(f"| yahoo | {rows} |") for line in table)


def test_depth_probe_finds_the_earliest_session_served():
    class Deep:
        name, whole_market, limits = "smartapi", False, SourceLimits(calls_per_second=1.0)

        def __init__(self):
            self.asked = []

        def history(self, symbol, start, end):
            self.asked.append(start)
            return frame([(symbol, start, 1, 2, 0.5, 1.5, 10)]) if start >= "2005-01-01" else _no_bars()

    v = Verify(Recorder(str), sleep=lambda s: None)
    deep = Deep()
    got = depth_probe(v, "smartapi", deep)
    assert got["earliest"] == "2005-01-03" and got["declared_start"] == "2007-09-17"
    assert got["probes"] == {"2000-01-03": "no data", "2005-01-03": "1 row(s) from 2005-01-03"}
    assert deep.asked == ["2000-01-03", "2005-01-03"]  # stops at the first probe served


def test_stress_steps_up_to_the_declared_limit_and_stops_at_the_first_refusal():
    clock = Clock()
    starts = []

    def call():
        starts.append(clock.t)
        clock.t += 0.05
        if len(starts) == 30:
            raise RateLimited("nse_files", "HTTP 429", 429)
        return _no_bars()

    v = Verify(Recorder(str), clock=clock, sleep=clock.sleep)
    source = SimpleNamespace(limits=SourceLimits(calls_per_second=2.0))  # declared: one call every 0.5 s
    got = stress_source(v, "nse_files", source, ((f"call {i}", call) for i in itertools.count()))
    shares = [level["share"] for level in got["levels"]]
    assert shares == [0.25, 0.5] and max(cmp.STRESS_SHARES) == 1.0  # never above the declared rate
    assert all(b - a >= 0.5 for a, b in itertools.pairwise(starts))  # never closer than the declared gap
    assert got["first_limited_share"] == 0.5 and got["highest_clean_share"] == 0.25
    assert got["levels"][-1]["rate_limited"] == 1 and len(starts) == 30  # stopped at the first refusal
    assert clock.sleeps[-1] == BACKOFF_SECONDS and got["backed_off_seconds"] == BACKOFF_SECONDS
    smartapi = stress_source(v, "smartapi", SimpleNamespace(limits=SourceLimits(calls_per_second=3.0, min_gap_seconds=0.4)), iter([]))
    assert smartapi["declared_gap_seconds"] == 0.4 and smartapi["levels"][0]["calls"] == 0


def test_stress_skips_a_paused_source_and_counts_errors(tmp_path):
    clock = Clock()
    v = Verify(Recorder(str), clock=clock, sleep=clock.sleep)
    v.paused["smartapi"] = "login refused: AB7001"
    assert stress_source(v, "smartapi", SimpleNamespace(limits=SourceLimits(calls_per_second=3.0)), iter([("x", _no_bars)])) == {
        "skipped": "login refused: AB7001"
    }
    got = stress_source(v, "yahoo", SimpleNamespace(limits=SourceLimits(calls_per_second=1.0)), iter([("x", raises(SourceError("yahoo", "boom")))]))
    assert got["levels"][0]["errors"] == 1 and got["first_limited_share"] is None


def test_suggested_order_from_the_numbers(full):
    sug = full.res["suggested"]
    assert sug["dailyBars"]["order"] == ["nse_files", "yahoo", "smartapi"]  # SmartAPI lacks a day; Yahoo drifts on one stock
    rows = sug["dailyBars"]["rows"]
    assert rows["nse_files"]["coverage"] == rows["yahoo"]["coverage"] > rows["smartapi"]["coverage"]
    assert rows["nse_files"]["agreement"] > rows["yahoo"]["agreement"]
    assert sug["indexBars"]["order"][-1] == "nse_files"  # no Sensex
    assert sug["corporateActions"]["order"][0] in ("yahoo", "nse_site")
    md = full.summary
    tail = md[md.index("## Suggested source order") :]
    assert "### dailyBars: nse_files, yahoo, smartapi" in tail and '"chosen": true' in tail
    assert "not measured" in tail and "holidays" in tail  # data sets verify doesn't measure keep their order
    assert md.rstrip().endswith("```")  # the summary ends with the block to paste


# ---------- fix round 1 (review 1) ---------------------------------------------------------------------------------------------
def _outputs(out) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(out.rglob("*")) if p.is_file()}


def test_a_short_secret_is_never_scrubbed_out_of_dates(tmp_path, caplog):
    """C1: a 4-digit MPIN equal to a date fragment (LAST's MMDD) must not be replaced inside URLs and labels: that would give it away."""
    mmdd = LAST[5:7] + LAST[8:10]
    scrub = cmp.scrubber({**SECRETS, "ANGEL_MPIN": mmdd, "ANGEL_CLIENT_CODE": LAST[:4]})
    assert scrub(f"BhavCopy_{LAST.replace('-', '')}_F bars {LAST}") == f"BhavCopy_{LAST.replace('-', '')}_F bars {LAST}"
    assert scrub(f"x?k={SECRETS['ANGEL_API_KEY']}&t={SECRETS['ANGEL_TOTP_SECRET']}") == "x?k=redacted&t=redacted"  # 8+ characters: scrubbed
    market = Market(ist(LAST), stocks=4)
    reg = fakes(market)

    def down(method, *args):
        if method == "bars":
            raise SourceError("yahoo", "HTTP 502", 502)

    reg["yahoo"].fail = down
    env = {**SECRETS, "ANGEL_MPIN": mmdd}
    with caplog.at_level(logging.DEBUG):
        out, res = go(tmp_path / "out", reg, ("nse_files", "smartapi", "yahoo"), env=env, calendar=market.calendar)
    texts = _outputs(out)
    assert set(texts) == {"summary.md", "results.json", "requests.csv", "mismatches.csv"}
    rows = pd.read_csv(out / "requests.csv", dtype=str, keep_default_na=False)
    assert f"https://fake.test/bars/{LAST}" in set(rows[rows.source == "nse_files"].url)  # the URL keeps its date
    assert any(f"yahoo daily bars {LAST} 4 stock(s): SourceError" in e for e in res["errors"])  # the label keeps its date
    for name, text in [*texts.items(), ("log", caplog.text)]:
        assert "redacted" not in text, name
        for key in ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_TOTP_SECRET", "SMTP_PASSWORD"):
            assert SECRETS[key] not in text, (name, key)


def test_a_paused_or_stopped_source_is_reported_and_not_ranked(tmp_path):
    """I1: SmartAPI paused in the daily phase and Yahoo stopped in the index phase show as such, in results.json, the speed tables
    (a skipped column) and the suggested order (not measured, with the reason), and their data sets are not marked chosen."""
    market = Market(ist(LAST), stocks=6)
    reg = fakes(market)
    asked = {"n": 0}

    def burst(method, *args):
        if method == "bars":
            asked["n"] += 1
            if asked["n"] == 3:
                raise Paused("smartapi", "paused: too many rate-limit refusals this run")

    def index_down(method, *args):
        if method == "index_bars":
            raise SourceError("yahoo", "HTTP 502", 502)

    reg["smartapi"].fail, reg["yahoo"].fail = burst, index_down
    cfg = load_config(env={})
    cfg["quality"]["maxFailuresInRow"] = 1
    out, res = go(tmp_path / "out", reg, cfg=cfg, calendar=market.calendar)
    states = res["states"]
    assert states["smartapi"]["daily"]["state"] == "paused" and "too many rate-limit refusals" in states["smartapi"]["daily"]["reason"]
    assert states["smartapi"]["backfill"]["state"] == states["smartapi"]["index"]["state"] == "skipped"
    assert states["nse_files"]["daily"]["state"] == states["nse_files"]["backfill"]["state"] == "measured"
    assert states["yahoo"]["index"]["state"] == "stopped" and states["yahoo"]["daily"]["state"] == "measured"
    assert res["paused"] == {"smartapi": {"phase": "daily", "reason": "paused: too many rate-limit refusals this run"}}
    assert res["speed"]["smartapi"]["daily"]["skipped"] == len(res["run"]["universe"]) - 3
    daily = res["suggested"]["dailyBars"]
    assert daily["order"][-1] == "smartapi" and "smartapi" not in daily["ranked"]
    assert daily["not_measured"]["smartapi"].startswith("paused in daily")
    index = res["suggested"]["indexBars"]
    assert "yahoo" not in index["ranked"] and index["not_measured"]["yahoo"].startswith("stopped in index")
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "## Sources not fully measured" in md and "- smartapi: paused in daily" in md and "- yahoo: stopped in index" in md
    head = next(line for line in md.splitlines() if line.startswith("| source | seconds | asks"))
    assert "skipped" in head and "empty" in head
    tail = json.loads(md[md.rindex("```json") + 7 : md.rindex("```")])["sources"]
    assert tail["dailyBars"]["chosen"] is False and "smartapi" in tail["dailyBars"]["_comment"]
    assert tail["indexBars"]["chosen"] is False and tail["corporateActions"]["chosen"] is True


def test_default_sources_cover_every_measured_data_set_and_chosen_needs_them_all(tmp_path):
    """I2: the default sources are every source of dailyBars, indexBars and corporateActions (nse_site included); a data set is
    marked chosen only when every source config names for it was measured, and the block to paste loads as a config file."""
    cfg = load_config(env={})
    assert cmp.default_sources(cfg) == ["nse_files", "nse_site", "smartapi", "yahoo"]
    market = Market(ist(LAST), stocks=4)
    out, res = go(tmp_path / "all", fakes(market), None, calendar=market.calendar)
    assert res["run"]["asked"] == ["nse_files", "nse_site", "smartapi", "yahoo"]
    assert all(res["suggested"][d]["not_measured"] == {} for d in cmp.MEASURED)
    out, res = go(tmp_path / "some", fakes(market), ("nse_files", "smartapi", "yahoo"), calendar=market.calendar)
    acts = res["suggested"]["corporateActions"]
    assert acts["not_measured"] == {"nse_site": "not in --sources"} and acts["order"][-1] == "nse_site"
    md = (out / "summary.md").read_text(encoding="utf-8")
    block = md[md.rindex("```json") + 7 : md.rindex("```")]
    pasted = json.loads(block)["sources"]
    assert pasted["corporateActions"]["chosen"] is False and "nse_site" in pasted["corporateActions"]["_comment"]
    assert pasted["dailyBars"] == {"order": res["suggested"]["dailyBars"]["order"], "chosen": True}
    (tmp_path / "pasted.json").write_text(block, encoding="utf-8")
    loaded = load_config(env={"MARKETDATA_CONFIG": str(tmp_path / "pasted.json")})
    assert loaded["sources"]["corporateActions"]["chosen"] is False and loaded["sources"]["dailyBars"]["chosen"] is True


def test_yahoo_quiet_failures_are_errors_and_empty_answers_are_counted(tmp_path):
    """I3: yfinance logs a failed download and returns an empty frame: verify records an error, not a clean empty answer. A ticker
    that is simply not served (possibly delisted) is no data. An empty answer is counted apart from rows."""
    seen = []

    def offline(tickers, **kw):
        log_failed_download({NETWORK: ["TCS.NS"]})
        return pd.DataFrame()

    def delisted(tickers, **kw):
        log_failed_download({UNSERVED: ["OLD.NS"]})
        return pd.DataFrame()

    def partly(tickers, **kw):
        log_failed_download({NETWORK: ["INFY.NS"]})
        return pd.DataFrame({"Close": [1.0]})

    assert len(recorded_download(seen.append, offline)(["TCS.NS"])) == 0  # recorded as an error; the provider raises (below)
    assert len(recorded_download(seen.append, delisted)(["OLD.NS"])) == 0
    assert len(recorded_download(seen.append, partly)(["TCS.NS", "INFY.NS"])) == 1
    assert [r.outcome for r in seen] == ["error", "no_data", "error"]
    from marketdata.providers.yahoo import Yahoo  # the real provider: the failure is a SourceError, so verify counts an error

    v = Verify(Recorder(str), sleep=lambda s: None)
    v.recorder.phase = "backfill"
    yahoo = Yahoo(recorded_download(v.recorder, offline))
    assert v.ask("yahoo", "history TCS", lambda: yahoo.history("TCS", "2026-12-01", "2026-12-11")) is None
    m = v.meter("yahoo")
    assert (m.asks, m.errors, m.rows, m.empty) == (1, 1, 0, 0) and v.recorder.rows[-1]["outcome"] == "error"
    assert any("yahoo backfill history TCS: SourceError" in e for e in v.errors)
    gone = Yahoo(recorded_download(v.recorder, delisted))
    assert len(v.ask("yahoo", "history OLD", lambda: gone.history("OLD", "2026-12-01", "2026-12-11"))) == 0
    assert (m.asks, m.errors, m.empty) == (2, 1, 1)
    sp = speed(m, v.recorder.of("yahoo", "backfill"), 1.0)
    assert sp["empty"] == 1 and sp["failed_requests"] == 3 and m.retries == 2  # the offline ask's three tries; the delisted one is no data
    assert "| source | seconds | asks | requests | failed requests | rows | empty | rows/s |" in summary_md(
        {"run": {}, "speed": {"yahoo": {"backfill": sp}}, "errors": []}
    )
    market = Market(ist(LAST), stocks=4)
    reg = fakes(market)
    reg["yahoo"].hide = set(market.sessions)  # every Yahoo answer is empty
    _, res = go(tmp_path / "out", reg, ("nse_files", "yahoo"), calendar=market.calendar)
    assert res["speed"]["yahoo"]["backfill"]["empty"] == res["speed"]["yahoo"]["backfill"]["asks"] > 0
    assert any(e.startswith("yahoo backfill: every answer was empty") for e in res["errors"])
    row = res["suggested"]["dailyBars"]["rows"]["yahoo"]
    assert row["empty_answers"] > 0 and res["suggested"]["dailyBars"]["order"][0] == "nse_files"


def test_verify_holds_the_writer_lock(tmp_path, capsys):
    """I4: verify holds the store's writer lock for the whole run; a held lock is busy (exit 2) and nothing is built or written."""
    from marketdata.errors import Busy
    from marketdata.storage.lock import LOCK_NAME, WriterLock

    home = tmp_path / "home"
    market = Market(ist(LAST), stocks=4)
    reg = fakes(market)
    held = []
    reg["nse_files"].fail = lambda method, *args: held.append((home / LOCK_NAME).exists())
    go(tmp_path / "out", reg, ("nse_files",), calendar=market.calendar)
    assert held and all(held) and not (home / LOCK_NAME).exists()  # held while sources are asked, released after
    built = []
    with WriterLock(home, 6):
        with pytest.raises(Busy, match="update or backfill"):
            run_compare(load_config(env={}), ["nse_files"], out=tmp_path / "busy", env={"MARKETDATA_HOME": str(home)}, now=ist(LAST),
                        build=lambda *a: built.append(1))  # fmt: skip
        env = {"MARKETDATA_HOME": str(home), "MARKETDATA_CREDENTIALS": str(tmp_path / "none.env")}
        code = cli.main(["verify", "--sources", "nse_files"], env=env, now=ist(LAST))
    assert code == 2 and "busy" in capsys.readouterr().err
    assert not built and not (tmp_path / "busy").exists() and not (home / "verify").exists()


def test_actions_are_ranked_on_agreement_not_count():
    """m1: a source that reports more actions nobody confirms ranks below one whose actions the others confirm; nse_files' splits
    come from NSE's prev_close, so prev_close doesn't confirm them."""
    sample = {"A", "B", "C"}
    found = {
        "nse_files": [Action("A", "2026-08-03", "split", 2.0, None, "nse_files")],
        "nse_site": [Action("B", "2026-07-01", "dividend", None, 5.0, "nse_site")],
        "yahoo": [
            Action("A", "2026-08-03", "split", 2.0, None, "yahoo"),
            Action("B", "2026-07-01", "dividend", None, 5.0, "yahoo"),
        ],
        "noisy": [Action("C", f"2026-0{m}-01", "dividend", None, 1.0, "noisy") for m in range(1, 7)]
        + [Action("A", "2026-08-03", "split", 5.0, None, "noisy")],  # a wrong ratio
    }
    covered = dict.fromkeys(found, sample)
    implied = [Action("A", "2026-08-03", "split", 2.0, None, "nse_prev_close")]
    got = cmp.actions_agreement(found, covered, implied, sample, sample, own_prev_close={"nse_files"})
    src = got["sources"]
    assert (src["yahoo"]["confirmed"], src["yahoo"]["differs"]) == (2, 0)
    assert (src["noisy"]["confirmed"], src["noisy"]["differs"], src["noisy"]["found_on_sample"]) == (0, 1, 7)
    assert src["nse_files"]["confirmed"] == 1  # by Yahoo's split, not by its own prev_close
    only_self = cmp.actions_agreement({"nse_files": found["nse_files"]}, covered, implied, sample, sample, own_prev_close={"nse_files"})
    assert only_self["sources"]["nse_files"]["confirmed"] == 0
    run = {"universe": sorted(sample), "sample": sorted(sample), "sessions": [], "asked": list(found)}
    states = {n: {"actions": {"state": "measured", "reason": ""}} for n in found}
    res = {"run": run, "quality": {}, "index": {}, "actions": got, "speed": {}, "depth": {}, "agreement": {}, "coverage": {}, "states": states}
    cfg = load_config(env={})
    order = cmp.suggest(res, cfg, {})["corporateActions"]["order"]
    assert order.index("yahoo") < order.index("noisy") and order.index("nse_files") < order.index("noisy")
    assert cmp._shows(got, "nse_files").endswith("(its own prev_close)")


def test_daily_bars_table_shows_rows_first_and_rejections_per_1000(full):
    """m2: the dailyBars suggestion table starts with the rows the ranking reads first, and rejected rows are per 1,000 rows served."""
    md = full.summary
    tail = md[md.index("### dailyBars") :]
    head = next(line for line in tail.splitlines() if line.startswith("| source |"))
    assert head.startswith("| source | rows | coverage |") and "rejected per 1000" in head
    assert "rejected per 1000" in md[md.index("## Data quality") :].splitlines()[2]
    assert full.res["suggested"]["dailyBars"]["rows"]["nse_files"]["rejected_per_1000"] == 0.0


def test_run_compare_through_the_real_build_path(tmp_path):
    """m5: run_compare with its own builder: config.build_sources with the real NseFiles over a fake HTTP session serving a recorded
    bhavcopy, and the real Yahoo provider over recorded_download and a fake yfinance download. No socket opens."""
    from tests.marketdata.nse_fakes import UrlSession, fixture, zipped

    day = "2024-07-08"
    bhav = "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv"
    session = UrlSession(
        {
            f"https://nsearchives.nseindia.com/content/cm/{bhav}.zip": zipped(bhav, fixture(bhav)),
            "https://nsearchives.nseindia.com/content/indices/ind_close_all_08072024.csv": fixture("ind_close_all_08072024.csv"),
        }
    )
    prices = {"AAA": (100.5, 104.0, 99.0, 103.2, 12000), "BBB": (50.0, 51.0, 49.5, 50.5, 3000), "CCC": (7.1, 7.3, 7.0, 7.2, 900)}
    downloads = []

    def download(tickers, **kw):
        downloads.append((tuple(tickers), kw.get("start")))
        frames = {}
        for t in tickers:
            if t.endswith(".NS") and t[:-3] in prices and kw.get("start", day) <= day:
                o, h, low, c, vol = prices[t[:-3]]
                row = {"Open": o, "High": h, "Low": low, "Close": c, "Adj Close": c, "Volume": vol, "Dividends": 0.0, "Stock Splits": 0.0}
                frames[t] = pd.DataFrame([row], index=pd.DatetimeIndex([day]))
        return pd.concat(frames, axis=1) if frames else pd.DataFrame()

    cfg, clock = load_config(env={}), Clock()  # the buckets' clock moves only when they sleep: no real wait
    env = {"MARKETDATA_HOME": str(tmp_path / "home")}
    out = run_compare(cfg, ["nse_files", "yahoo"], years=1, out=tmp_path / "out", env=env, now=ist(day), session=session, download=download,
                      calendar=Calendar({}), symbols=["AAA", "BBB", "CCC"], sleep=clock.sleep, clock=clock)  # fmt: skip
    res = json.loads((out / "results.json").read_text(encoding="utf-8"))
    rows = pd.read_csv(out / "requests.csv", dtype=str, keep_default_na=False)
    assert any(u.endswith(f"{bhav}.zip") for u in rows[rows.source == "nse_files"].url)
    assert rows[rows.source == "yahoo"].url.str.startswith("yfinance download").all() and len(rows[rows.source == "yahoo"]) == len(downloads)
    assert res["speed"]["nse_files"]["daily"]["rows"] == 4 and res["speed"]["yahoo"]["daily"]["rows"] == 3  # the file's kept-series rows
    assert res["agreement"]["nse_files vs yahoo"]["matched"] == 3 and res["agreement"]["nse_files vs yahoo"]["share"] == 1.0
    assert res["index"]["bars"]["NIFTY 50"]["nse_files"]["rows"] == 1
    assert session.calls and all(c.startswith("https://nsearchives.nseindia.com/") for c in session.calls)
    assert not (out / ".cache").exists()
