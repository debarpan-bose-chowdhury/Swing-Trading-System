"""The daily update on a fake market: catching up, the 20:00 IST cut, crashes and the lock, failed steps, the sample check, the mail,
and the config (login refusals: test_update_refusals.py). No socket opens and nothing sleeps."""

import json
import logging
import re
import smtplib
from datetime import UTC, datetime

import duckdb
import pytest

from marketdata.api import MarketData
from marketdata.config import CalendarRef, build_sources, home, load_config
from marketdata.errors import Busy, NotPublished, SourceError
from marketdata.providers.http import CallRecord
from marketdata.services.run import CallLog
from marketdata.services.update import run_update, up_to_date
from marketdata.storage.duckdb_store import Store
from marketdata.storage.lock import LOCK_NAME
from tests.marketdata.fakes import FIRST, INDICES, Market, ist, seed, sources
from tests.marketdata.test_smartapi import ENV

WEEK = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    return c


def setup(tmp_path, now, through="2026-12-07", **open_kw):
    store = Store.open(tmp_path / "home", read_only=False, **open_kw)
    market = Market(now)
    seed(store, market, through)
    return store, market, sources(market)


def raiser(exc, method, day=None):
    def fail(m, *args):
        if m == method and (day is None or args[0] == day):
            raise exc

    return fail


def bar_days(src) -> list[str]:
    return [args[0] for name in ("nse_files", "smartapi", "yahoo") for args in src[name].asked("bars")]


def test_update_twice_second_does_nothing(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    first = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (first.status, first.exit_code, first.sessions) == ("ok", 0, WEEK)
    for s in src.values():
        s.calls.clear()
    second = run_update(cfg, ist("2026-12-14", "22:30"), src, store, env={})
    assert (second.status, second.exit_code, second.sessions, second.gaps) == ("ok", 0, [], [])
    assert all(not s.calls for s in src.values())  # no bars, lists, index, actions or TRI asked again
    assert "Nothing new to store" in second.summary


def test_week_offline_caught_up_in_one_run(tmp_path, cfg):
    store, market, src = setup(tmp_path, ist("2026-12-14"))
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.exit_code, r.sessions) == ("ok", 0, WEEK)
    assert [g for g in r.gaps if g.startswith("surveillance")] == [f"surveillance {d}" for d in WEEK[:-1]]
    issues = store.issues()
    gaps = issues[issues.kind == "gap"]
    assert sorted(gaps.date[gaps.detail.str.startswith("surveillance")]) == WEEK[:-1]
    assert len(store.bars(None, WEEK[0], WEEK[-1]).query("symbol != 'NIFTY 50' and symbol != 'NIFTY BANK'")) == 5 * 40
    assert store.last_session("surveillance") == store.last_session("caps") == store.last_session("tri") == "2026-12-14"
    assert "Caught up dailyBars: " + ", ".join(WEEK) in r.summary and "surveillance 2026-12-08" in r.summary


@pytest.mark.parametrize("now", [ist("2026-12-14", "19:59"), datetime(2026, 12, 14, 14, 29, tzinfo=UTC)])
def test_before_cutoff_fetches_yesterday(tmp_path, cfg, now):
    store, _, src = setup(tmp_path, now, through="2026-12-10")
    r = run_update(cfg, now, src, store, env={})
    assert (r.status, r.sessions) == ("ok", ["2026-12-11"])
    assert "2026-12-14" not in bar_days(src)


@pytest.mark.parametrize("now", [ist("2026-12-15", "00:30"), datetime(2026, 12, 14, 19, 0, tzinfo=UTC)])
def test_after_midnight(tmp_path, cfg, now):
    store, _, src = setup(tmp_path, now, through="2026-12-11")
    r = run_update(cfg, now, src, store, env={})
    assert (r.status, r.sessions) == ("ok", ["2026-12-14"])
    assert "2026-12-15" not in bar_days(src)


def test_naive_now_refused(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    with pytest.raises(ValueError, match="aware"):
        run_update(cfg, datetime(2026, 12, 14, 21), src, store, env={})


def test_killed_mid_run_then_rerun(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    src["nse_files"].fail = raiser(KeyboardInterrupt(), "bars", "2026-12-10")
    with pytest.raises(KeyboardInterrupt):
        run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert store.running() == {}  # Ctrl-C ends the run failed, so its mark goes
    run = store.runs(1).iloc[0]
    assert (run.run_id, run.status) == (2, "failed") and "KeyboardInterrupt" in run.error
    assert store.last_session("bars") == "2026-12-09"
    assert store.bars(None, "2026-12-10", "2026-12-14").empty  # no part of the day it was on
    assert not (store.home / LOCK_NAME).exists()
    src["nse_files"].fail = None
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.sessions) == ("ok", WEEK[2:])


def test_dead_writers_lock_taken_over(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"), alive=lambda pid: False)
    (store.home / LOCK_NAME).write_text("424242", encoding="utf-8")
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.sessions) == ("ok", WEEK)
    assert not (store.home / LOCK_NAME).exists()


def test_busy_exit_2(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    other = Store.open(store.home, read_only=False)
    runs, issues = len(store.runs()), len(store.issues())
    with other.hold():
        r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.exit_code, r.sessions) == ("busy", 2, [])
    assert all(not s.calls for s in src.values())
    assert (store.last_session("bars"), len(store.runs()), len(store.issues())) == ("2026-12-07", runs, issues)


def test_failed_step_keeps_earlier_steps(tmp_path, cfg):
    cfg["sources"]["indexBars"]["order"] = ["nse_files"]
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    src["nse_files"].fail = raiser(SourceError("nse_files", "HTTP 500", 500), "index_bars")
    r = run_update(cfg, ist("2026-12-14"), src, store, env={}, sleep=lambda s: None)
    assert (r.status, r.exit_code, r.sessions) == ("partial", 1, WEEK)
    assert store.last_session("bars") == "2026-12-14" and store.last_session("tri") == "2026-12-14"  # before and after it
    assert r.failed and r.failed[0].startswith("indexBars")
    assert store.runs(1).status.iloc[0] == "partial"
    failed = store.issues().query("kind == 'step_failed'")
    assert len(failed) == 1 and failed.detail.iloc[0].startswith("indexBars")
    src["nse_files"].fail = None
    again = run_update(cfg, ist("2026-12-14", "23:00"), src, store, env={})  # the next run does the failed step
    assert again.status == "ok" and any("NIFTY BANK" in c for c in again.summary.splitlines())


def test_special_saturday_fetched(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-11-09"), through="2026-11-06")
    r = run_update(cfg, ist("2026-11-09"), src, store, env={})
    assert (r.status, r.sessions) == ("ok", ["2026-11-07", "2026-11-09"])
    assert len(store.bars(None, "2026-11-07", "2026-11-07")) == 40 + 2


def test_holiday_skipped(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-11-25"), through="2026-11-23")
    r = run_update(cfg, ist("2026-11-25"), src, store, env={})
    assert (r.status, r.sessions) == ("ok", ["2026-11-25"])
    assert "2026-11-24" not in bar_days(src) and r.gaps == []  # the holiday is no missed list


def test_drift_logged(tmp_path, cfg):
    cfg["sampleCheck"]["stocks"] = 40
    cfg["sources"]["dailyBars"]["order"] = ["nse_files", "yahoo", "smartapi"]  # this test's order: yahoo is the next source
    store, market, src = setup(tmp_path, ist("2026-12-14"), through="2026-12-11")
    src["yahoo"].scale = {"S05": 1.02}
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    drift = store.issues().query("kind == 'drift'")
    assert list(drift.symbol) == ["S05"] and list(drift.source) == ["yahoo"] and len(r.drift) == 1
    assert r.status == "ok"  # drift is reported, not a failure
    kept = store.bars(None, "2026-12-14", "2026-12-14").set_index("symbol")
    want = market.day("2026-12-14").set_index("symbol")
    assert kept.loc["S05", "close"] == want.loc["S05", "close"] and kept.loc["S05", "source"] == "nse_files"
    assert set(kept.source) == {"nse_files"}  # the backup's rows are never stored


def test_sample_none_back_is_its_own_issue(tmp_path, cfg):
    cfg["sources"]["dailyBars"]["order"] = ["nse_files", "yahoo", "smartapi"]  # this test's order: yahoo is the next source
    store, _, src = setup(tmp_path, ist("2026-12-14"), through="2026-12-11")
    src["yahoo"].hide = {"2026-12-14"}
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    kinds = set(store.issues().kind)
    assert "sample_unmatched" in kinds and "drift" not in kinds and r.drift == []


def test_empty_store_is_behind_but_other_lists_update(tmp_path, cfg):
    store = Store.open(tmp_path / "home", read_only=False)
    market = Market(ist("2026-12-14"))
    src = sources(market)
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.exit_code) == ("behind", 3)
    assert any("backfill" in b for b in r.behind) and "python -m marketdata backfill" in r.summary
    assert not src["nse_files"].asked("bars")
    assert store.last_session("caps") == store.last_session("surveillance") == "2026-12-14"
    assert len(store.instruments("equity")) == 40 and store.calendar()["2026-11-24"] == "holiday"


def test_newest_not_published_is_behind(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"), through="2026-12-10")
    src["nse_files"].fail = raiser(NotPublished("nse_files", "not out yet"), "bars", "2026-12-14")
    src["smartapi"].hide = src["yahoo"].hide = {"2026-12-14"}
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert (r.status, r.exit_code, r.sessions) == ("behind", 3, ["2026-12-11"])
    assert store.last_session("bars") == "2026-12-11" and any("2026-12-14" in b for b in r.behind)
    src["nse_files"].fail = None
    src["smartapi"].hide = src["yahoo"].hide = set()
    assert run_update(cfg, ist("2026-12-14", "23:00"), src, store, env={}).sessions == ["2026-12-14"]


def test_mail_sent_and_password_never_logged(tmp_path, cfg, caplog):
    cfg["mail"] = {"smtpHost": "smtp.example.test", "smtpPort": 587, "sender": "md@example.test", "recipients": ["me@example.test"]}
    env = {"SMTP_USER": "fake-user", "SMTP_PASSWORD": "FAKE-SMTP-PASSWORD-1"}
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context):
            sent.append(("starttls",))

        def login(self, user, password):
            sent.append(("login", user, password))
            if fail:
                raise smtplib.SMTPAuthenticationError(535, f"bad {password}".encode())

        def send_message(self, msg):
            sent.append(("send", msg["Subject"], msg["To"], msg.get_content()))

    fail = False
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    caplog.set_level(logging.DEBUG)
    r = run_update(cfg, ist("2026-12-14"), src, store, env=env, smtp=FakeSMTP)
    assert ("login", "fake-user", "FAKE-SMTP-PASSWORD-1") in sent and sent[1] == ("starttls",)
    subject, to, body = next(s[1:] for s in sent if s[0] == "send")
    assert subject == "[Market Data] update OK 2026-12-14" and to == "me@example.test" and body.strip() == r.summary
    fail = True
    store2, _, src2 = setup(tmp_path / "second", ist("2026-12-14"))  # a run with news, so it is mailed (test_mail.py: when)
    assert run_update(cfg, ist("2026-12-14", "23:00"), src2, store2, env=env, smtp=FakeSMTP).status == "ok"  # a failed mail fails nothing
    assert "FAKE-SMTP-PASSWORD-1" not in caplog.text and "SMTPAuthenticationError" in caplog.text


def test_config_packaged_and_refuses_unknown_keys(tmp_path):
    cfg = load_config(env={})
    assert set(cfg["sources"]) == {"dailyBars", "indexBars", "corporateActions", "instruments", "marketCaps", "holidays", "surveillance",
                                   "symbolChanges", "totalReturn"}  # fmt: skip
    assert cfg["sources"]["symbolChanges"]["order"] == ["nse_files"] and cfg["symbolMap"] is None
    chosen = {"dailyBars", "indexBars", "corporateActions"}  # the owner's choice from the source test; the rest stay placeholders
    assert all(block["chosen"] is (name in chosen) and block["order"] for name, block in cfg["sources"].items())
    assert cfg["sources"]["dailyBars"]["order"] == cfg["sources"]["indexBars"]["order"] == ["nse_files", "yahoo", "smartapi"]
    assert cfg["sources"]["corporateActions"]["order"] == ["nse_site", "nse_files", "yahoo"]
    assert (cfg["quality"]["maxFailuresInRow"], cfg["quality"]["rejectShareRollback"], cfg["sampleCheck"]["stocks"]) == (5, 0.20, 25)
    y, s = cfg["limits"]["yahoo"], cfg["limits"]["smartapi"]
    assert (y["minGapSeconds"], y["hourlyBudget"], y["symbolsPerCall"]) == (15, 2000, 50)
    assert (s["callsPerSecond"], s["minGapSeconds"], s["symbolsPerCall"]) == (1, 1.6, 1)  # Angel One refused after 40 candle calls at 1 s
    extra = tmp_path / "mine.json"
    extra.write_text(json.dumps({"_comment": "mine", "quality": {"minStocksPerDay": 5}}), encoding="utf-8")
    assert load_config(env={"MARKETDATA_CONFIG": str(extra)})["quality"]["minStocksPerDay"] == 5
    extra.write_text(json.dumps({"quality": {"minStockPerDay": 5}}), encoding="utf-8")
    with pytest.raises(ValueError, match="quality.minStockPerDay"):
        load_config(extra, env={})


def test_config_errors_name_the_file_and_a_key_named_twice_is_refused(tmp_path):
    """CONVENTIONS §5 (merge-report intent 3): the overlay was read with json.loads, so a key named twice kept its last value
    silently, and an unknown key or bad JSON named no file."""
    extra = tmp_path / "mine.json"
    extra.write_text('{"quality": {"minStocksPerDay": 5, "minStocksPerDay": 6}}', encoding="utf-8")
    with pytest.raises(ValueError, match=f"^{re.escape(str(extra))}: minStocksPerDay: named twice in one object$"):
        load_config(extra, env={})
    extra.write_text(json.dumps({"quality": {"minStockPerDay": 5}}), encoding="utf-8")
    with pytest.raises(ValueError, match=f"^{re.escape(str(extra))}: unknown config key 'quality.minStockPerDay'"):
        load_config(extra, env={})
    extra.write_text('{"quality": ', encoding="utf-8")
    with pytest.raises(ValueError, match=f"^{re.escape(str(extra))}: invalid JSON"):
        load_config(extra, env={})
    with pytest.raises(FileNotFoundError, match="nope.json: no such file"):
        load_config(tmp_path / "nope.json", env={})


def test_config_refuses_an_unknown_source_in_an_order_and_index_aliases_of_the_wrong_shape(tmp_path):
    """Final review M-4: a source name no provider has (a typo such as nse_file) was dropped from the order silently, and
    indexAliases had no shape check."""
    extra = tmp_path / "mine.json"
    known = "nse_files, nse_site, smartapi, yahoo, niftyindices"
    for dataset, real in (("dailyBars", "yahoo"), ("totalReturn", "niftyindices")):
        extra.write_text(json.dumps({"sources": {dataset: {"order": [real, "nse_file"]}}}), encoding="utf-8")
        with pytest.raises(ValueError, match=f"^{re.escape(str(extra))}: sources.{dataset}.order: unknown source 'nse_file' \\(known: {known}\\)$"):
            load_config(extra, env={})
    extra.write_text(json.dumps({"sources": {"contractMaster": {"order": ["nse_fno"], "chosen": False}}}), encoding="utf-8")
    assert load_config(extra, env={})["sources"]["contractMaster"]["order"] == ["nse_fno"]  # a source the caller registers
    for good in (None, {}, {"NIFTY 50": ["CNX NIFTY", "S&P CNX NIFTY"]}):
        extra.write_text(json.dumps({"indexAliases": good}), encoding="utf-8")
        assert load_config(extra, env={})["indexAliases"] == good
    for bad in (["NIFTY 50"], {"NIFTY 50": "CNX NIFTY"}, {"NIFTY 50": [""]}, {"NIFTY 50": [5]}, {"": ["CNX NIFTY"]}):
        extra.write_text(json.dumps({"indexAliases": bad}), encoding="utf-8")
        with pytest.raises(ValueError, match="^config indexAliases must"):
            load_config(extra, env={})


def test_home_rule(tmp_path):
    cfg = load_config(env={})
    assert home(cfg, {"MARKETDATA_HOME": str(tmp_path / "a")}) == tmp_path / "a"
    cfg["paths"]["home"] = str(tmp_path / "b")
    assert home(cfg, {}) == tmp_path / "b"
    assert home(cfg, {"MARKETDATA_HOME": str(tmp_path / "a")}) == tmp_path / "a"


def test_build_sources_leaves_out_smartapi_without_credentials(tmp_path, caplog):
    cfg = load_config(env={})
    cal = CalendarRef(Market(ist("2026-12-14")).calendar)
    caplog.set_level(logging.INFO)
    built = build_sources(cfg, {"MARKETDATA_HOME": str(tmp_path), "ANGEL_API_KEY": "FAKE-API-KEY-7f3a"}, calendar=cal)
    assert "smartapi" not in built.registry and {"nse_files", "nse_site", "yahoo", "niftyindices"} <= set(built.registry)
    assert "smartapi left out" in caplog.text and "FAKE-API-KEY-7f3a" not in caplog.text
    assert built.registry["nse_files"].cache_dir == tmp_path / "cache" / "nse_files"
    full = build_sources(cfg, {**ENV, "MARKETDATA_HOME": str(tmp_path)}, calendar=cal)
    assert full.registry["smartapi"].limits.min_gap_seconds == 1.6 and set(full.breakers) == set(full.buckets)


def test_build_sources_records_every_yahoo_download(tmp_path):
    """Final review I-1 (Task 12 m4): yfinance opens its own connections, so build_sources wraps Yahoo's download to report each one to
    on_call (the run's calls table), and a quietly failed download is a SourceError."""
    import pandas as pd

    from marketdata.errors import SourceError

    def offline(tickers, **kw):
        logging.getLogger("yfinance").error("\n1 Failed download:\n['TCS.NS']: ConnectionError('reset')")
        return pd.DataFrame()

    records = []
    built = build_sources(load_config(env={}), {"MARKETDATA_HOME": str(tmp_path)}, calendar=CalendarRef(Market(ist("2026-12-14")).calendar),
                          on_call=records.append, download=offline)  # fmt: skip
    with pytest.raises(SourceError):
        built.registry["yahoo"].history("TCS", "2026-12-01", "2026-12-11")
    assert [(r.source, r.outcome) for r in records] == [("yahoo", "error")]
    assert records[0].url == "yfinance download 1 ticker(s) start=2026-12-01"


def test_store_marks_land_with_their_write(tmp_path):
    store = Store.open(tmp_path / "home", read_only=False)
    assert store.mark("x") is None
    with store.write(None, 1) as w:
        w.set_mark("x", "2026-12-14")
    with pytest.raises(RuntimeError), store.write(None, 1) as w:
        w.set_mark("x", "2026-12-15")
        raise RuntimeError("boom")
    assert store.mark("x") == "2026-12-14"


def test_call_log_stores_the_redacted_url_and_outcome():
    got = []

    class W:
        def log_call(self, *args):
            got.append(args)

    log = CallLog()
    log(CallRecord("nse_site", "https://example.test/a?key=REDACTED", 200, 10, 0.5, "ok"))
    log(CallRecord("yahoo", "https://example.test/b", 429, 0, 0.1, "rate_limited"))
    log.flush(W())
    assert got == [
        ("nse_site", "https://example.test/a?key=REDACTED", True, None, 0.5, None),
        ("yahoo", "https://example.test/b", False, None, 0.1, "rate_limited"),
    ]
    assert log.records == []


def test_a_reader_between_steps_sees_the_run_in_progress(tmp_path, cfg):
    """Mid-update (bars stored, lists not yet) a reader's status shows the run still writing; once it ends, it doesn't (C1)."""
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    cfg["lock"]["readerWaitSeconds"] = 0  # the reader looks between writes: it never waits
    seen = []

    def look(method, *args):
        if method == "lists":
            with MarketData.open(store.home, cfg) as md:
                st = md.status(ist("2026-12-14"))
                seen.append((st.newest_stored["bars"], st.stale, st.running.get("run_id")))

    src["nse_site"].fail = look
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert r.status == "ok" and seen and seen[0] == ("2026-12-14", [], 2)  # the seed wrote run 1
    with MarketData.open(store.home, cfg) as md:
        assert md.status(ist("2026-12-14")).running == {}


def test_a_run_that_raises_outside_a_step_ends_its_running_mark(tmp_path, cfg, monkeypatch):
    """An error outside a step (here the history check) ends the run failed and clears its mark, so readers name no run still
    writing for the next staleAfterHours."""
    store, _, src = setup(tmp_path, ist("2026-12-14"))

    def broken(run):
        raise OSError("disk full")

    monkeypatch.setattr("marketdata.services.update.history_check", broken)
    with pytest.raises(OSError, match="disk full"):
        run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert store.running() == {}
    run = store.runs(1).iloc[0]
    assert (run.run_id, run.status) == (2, "failed") and "OSError: disk full" in run.error


def test_a_run_that_fails_while_starting_ends_its_running_mark(tmp_path, cfg, monkeypatch):
    """Run.__init__ marks the run running first; an error after that (reading the standing refusals) clears the mark (m-a)."""
    store, _, src = setup(tmp_path, ist("2026-12-14"))

    def broken(store):
        raise OSError("cannot read the issues")

    monkeypatch.setattr("marketdata.services.run.standing_refusals", broken)
    with pytest.raises(OSError):
        run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert store.running() == {}
    assert store.runs(1).iloc[0].status == "failed"


def test_a_run_that_finished_and_then_raised_keeps_its_status(tmp_path, cfg, monkeypatch):
    """finish_run already ended the mark with the run's own status: an error after it (building the summary) doesn't rewrite it."""
    store, _, src = setup(tmp_path, ist("2026-12-14"))

    def broken(self, title, status):
        raise ValueError("summary")

    monkeypatch.setattr("marketdata.services.run.Run.summary", broken)
    with pytest.raises(ValueError):
        run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert store.running() == {} and store.runs(1).iloc[0].status == "ok"


def take_over(store: Store) -> None:
    """Another run takes the lock file from store's hold() (it was removed by hand): its refresh() would raise Busy."""
    (store.home / LOCK_NAME).write_text("424242", encoding="utf-8")


def test_busy_outside_a_step_leaves_the_mark_to_the_run_that_took_over(tmp_path, cfg, monkeypatch):
    """Busy after another writer took the lock over: its own start_run closes this run's mark, so this run writes nothing more."""
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    ended = []

    def taken_over(run):
        take_over(store)
        raise Busy("another writer took the lock over")

    monkeypatch.setattr("marketdata.services.update.history_check", taken_over)
    monkeypatch.setattr(Store, "finish_run", lambda self, *a, **k: ended.append(a))
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert r.exit_code == 2 and ended == []


def test_busy_while_starting_leaves_the_mark_to_the_run_that_took_over(tmp_path, cfg, monkeypatch):
    """Busy in Run.__init__ after start_run: no finish_run either (the run that took over closes the mark)."""
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    ended = []

    def taken_over(store):
        take_over(store)
        raise Busy("another writer took the lock over")

    monkeypatch.setattr("marketdata.services.run.standing_refusals", taken_over)
    monkeypatch.setattr(Store, "finish_run", lambda self, *a, **k: ended.append(a))
    assert run_update(cfg, ist("2026-12-14"), src, store, env={}).exit_code == 2 and ended == []


def test_busy_from_a_reader_holding_the_file_ends_this_runs_own_mark(tmp_path, cfg):
    """Busy also comes from a reader holding the file past the wait while this run still holds the writer lock: nobody took over,
    so the run ends its own mark as failed, best effort."""
    held = [False]

    def connect(path, read_only):
        if held[0] and not read_only:
            held[0] = False  # the reader lets go once this run has given up
            raise duckdb.IOException(f'IO Error: Could not set lock on file "{path}": Conflicting lock is held in python (PID 1)')
        return duckdb.connect(path, read_only=read_only)

    store, _, src = setup(tmp_path, ist("2026-12-14"), wait_seconds=0, connect=connect, sleep=lambda s: pytest.fail("waited"))

    def reader_holds(method, *args):
        if method == "lists":
            held[0] = True

    src["nse_site"].fail = reader_holds
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert r.exit_code == 2
    assert store.running() == {}
    run = store.runs(1).iloc[0]
    assert (run.run_id, run.status) == (2, "failed") and "Busy" in run.error and "stayed locked" in run.error


def test_run_write_lets_go_and_counts_nothing_when_its_block_raises(tmp_path):
    from marketdata.core.models import Instrument
    from marketdata.services.run import Run

    store = Store.open(tmp_path, read_only=False)
    run = Run.__new__(Run)  # only what write() uses: no sources, no calendar
    run.store, run.run_id, run.calls, run.stored = store, 1, CallLog(), False
    run.calls(CallRecord("nse_files", "https://example.invalid/x", 200, 10, 0.1, "ok"))
    with pytest.raises(RuntimeError, match="boom"):
        with run.write(None) as w:
            w.upsert_instruments([Instrument("AAA", "equity")])
            raise RuntimeError("boom")
    assert run.stored is False and not run.calls.records
    assert not (tmp_path / LOCK_NAME).exists()  # the store's write let go of the lock
    with run.write(None) as w:  # and of the file: the next write works
        w.upsert_instruments([Instrument("BBB", "equity")])
    assert run.stored is True
    assert sorted(store.instruments().symbol) == ["BBB"]  # the raised write's rows rolled back
    store.close()


def test_a_repeat_has_nothing_to_do_only_after_an_update_that_ended_ok_for_the_newest_session(tmp_path, cfg):
    day, env = "2026-12-14", {"MARKETDATA_HOME": str(tmp_path / "home")}
    assert up_to_date(cfg, env, ist(day)) is None  # no store yet
    store, _, src = setup(tmp_path, ist(day))
    src["nse_site"].fail = raiser(SourceError("nse_site", "down"), "caps")
    assert run_update(cfg, ist(day), src, store, env={}).status == "partial"
    store.close()
    assert up_to_date(cfg, env, ist(day)) is None  # a step failed: the next repeat tries it again
    src["nse_site"].fail = None
    store = Store.open(tmp_path / "home", read_only=False)
    assert run_update(cfg, ist(day), src, store, env={}).status == "ok"
    store.close()
    assert up_to_date(cfg, env, ist(day)) == day
    assert up_to_date(cfg, env, ist("2026-12-15")) is None  # the next session is final: its first run works


def test_december_stores_next_years_holidays_and_notes_a_list_not_out_yet(tmp_path, cfg):
    store, _, src = setup(tmp_path, ist("2026-12-14"))
    r = run_update(cfg, ist("2026-12-14"), src, store, env={})
    assert r.status == "ok" and "no source lists 2027 yet" in r.summary
    given = src["nse_site"].holidays
    src["nse_site"].holidays = lambda year: {"2027-01-26": "holiday"} if year == 2027 else given(year)
    r = run_update(cfg, ist("2026-12-15"), src, store, env={})
    assert store.calendar()["2027-01-26"] == "holiday" and "2027" not in r.summary
