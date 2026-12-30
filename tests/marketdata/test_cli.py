"""python -m marketdata: the commands, their exit codes (0 ok, 1 failed, 2 busy, 3 behind or missing), check and status telling stale
data (the update fixes it) from history not backfilled (a backfill fixes it), the unchosen source order, clear-refusal, import-tri,
the credentials file (never printed) and the bhavcopy cache of the backtest as a local source. No source is called."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from marketdata import cli
from marketdata.api import MarketData
from marketdata.config import REPO, build_sources, load_config
from marketdata.core.calendar import Calendar
from marketdata.errors import Busy
from marketdata.services.run import CLEAR_HINT, RunResult
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import FIRST, INDICES, LAST, Market, ist, seed

PLANTED_MARKER = "fake-mpin-0000"  # a fake value the tests plant, then check no log or output carries


def env_for(home: Path, tmp_path: Path, credentials: str | None = None, sources: dict | None = None) -> dict[str, str]:
    """The environment a test runs the CLI with: its own home and credentials file (never the real one), and its own config
    (sources: source order blocks laid over the packaged ones)."""
    cfg = tmp_path / "config.json"
    overlay = {"historyStart": FIRST, "indices": list(INDICES), "quality": {"minStocksPerDay": 10}, **({"sources": sources} if sources else {})}
    cfg.write_text(json.dumps(overlay), encoding="utf-8")
    creds = tmp_path / "credentials.env"
    if credentials is not None:
        creds.write_text(credentials, encoding="utf-8")
    return {"MARKETDATA_HOME": str(home), "MARKETDATA_CONFIG": str(cfg), "MARKETDATA_CREDENTIALS": str(creds)}


def build(home: Path, through: str, *, backfilled: bool = True) -> None:
    market = Market(ist(LAST))
    store = Store.open(home, read_only=False, now=lambda: ist(LAST))
    seed(store, market, through, backfilled=backfilled)
    store.finish_run(1, "ok")
    store.close()


def run(argv, env, capsys, now=LAST) -> tuple[int, str]:
    code = cli.main(argv, env=env, now=ist(now))
    got = capsys.readouterr()
    return code, got.out + got.err


def test_a_refused_backfill_range_makes_no_home(tmp_path, capsys):
    home = tmp_path / "home"
    for argv in (["--from", "2026-12-02", "--to", "2026-12-01"], ["--from", "2027-06-01"]):
        code, out = run(["backfill", *argv], env_for(home, tmp_path), capsys)
        assert code == 1 and out.startswith(f"error: start {argv[1]} is after") and not home.exists()


@pytest.mark.parametrize("change, words", [
    ({"lock": {"readerWaitSeconds": "x"}}, "config lock.readerWaitSeconds must be a number, got 'x'"),
    ({"mail": 3}, "config mail must be a block, got 3"),
    ({"session": {"finalAfterIST": "25:99"}}, "session.finalAfterIST: must be a time HH:MM, got '25:99'"),
    ({"historyStart": "yesterday"}, "historyStart: must be an ISO date YYYY-MM-DD, got 'yesterday'"),
])
def test_an_overlay_value_of_the_wrong_type_names_the_file_and_the_key(tmp_path, change, words):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(change), encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(f"{p}: {words}")):
        load_config(p, env={})


def test_check_exit_codes(tmp_path, capsys):
    home = tmp_path / "home"
    env = env_for(home, tmp_path)
    code, out = run(["check"], env, capsys)
    assert code == 3 and "no market data store" in out and f"python -m marketdata backfill --from {FIRST}" in out

    build(home, LAST)
    code, out = run(["check"], env, capsys)
    assert code == 0 and out.startswith("ok") and LAST in out

    code, out = run(["check"], env, capsys, now="2026-12-15")  # a session later: the data is stale, the history is fine
    assert code == 3 and "Stale data" in out and "python -m marketdata update" in out and "History not backfilled" not in out

    store = Store.open(home, read_only=False)
    store.finish_run(9, "failed", "dailyBars: every source failed")
    store.close()
    code, out = run(["check"], env, capsys)
    assert code == 1 and "failed" in out and "run 9" in out

    store = Store.open(home, read_only=False)
    store.finish_run(10, "behind")
    store.close()
    code, out = run(["check"], env, capsys)
    assert code == 3 and "run 10" in out and "behind" in out


def test_check_tells_history_not_backfilled_from_stale(tmp_path, capsys):
    home = tmp_path / "home"
    build(home, "2026-12-07", backfilled=False)
    code, out = run(["check"], env_for(home, tmp_path), capsys)
    assert code == 3
    assert "Stale data" in out and "python -m marketdata update" in out  # the week since 12-07
    assert "History not backfilled" in out and f"python -m marketdata backfill --from {FIRST}" in out


def test_check_and_status_say_busy_with_exit_2(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    build(home, LAST)

    def held(*a, **kw):
        raise Busy("the update holds the store")

    monkeypatch.setattr(MarketData, "open", held)
    for command in (["check"], ["status"], ["status", "--json"]):
        code, out = run(command, env_for(home, tmp_path), capsys)
        assert code == 2 and "busy" in out.lower()


def unchosen() -> dict:
    """Every source order block marked unchosen, dailyBars as nse_files, smartapi, yahoo: the test's own orders, not the packaged ones."""
    blocks = {name: {"order": block["order"], "chosen": False} for name, block in load_config(env={})["sources"].items()}
    blocks["dailyBars"]["order"] = ["nse_files", "smartapi", "yahoo"]
    return blocks


def test_status_marks_unchosen_order(tmp_path, capsys):
    home = tmp_path / "home"
    env = env_for(home, tmp_path, sources=unchosen())
    code, out = run(["status"], env, capsys)  # no store yet: still shows where it would be and the placeholder order
    assert code == 3 and str(home) in out and "no market data store" in out
    assert "dailyBars: nse_files, smartapi, yahoo" in out and "chosen: false" in out and "verify" in out

    build(home, LAST)
    store = Store.open(home, read_only=False)
    with store.write(None, 2) as w:
        w.log_issue("source_refused", "login refused (AB1050); skipped until cleared", date=LAST, source="smartapi")
    store.close()
    code, out = run(["status"], env, capsys)
    assert code == 0
    assert out.count("chosen: false") == len(load_config(env={})["sources"]) and "placeholder" in out.lower()
    assert "smartapi skipped" in out and "login refused (AB1050)" in out and "python -m marketdata clear-refusal smartapi" in out
    assert out.count("clear-refusal") == 1 and "dailyBars: nse_files, smartapi, yahoo  (chosen: false)  [skipped: smartapi]" in out
    assert "stock bars" in out and LAST in out

    code, text = run(["status", "--json"], env, capsys)
    doc = json.loads(text)
    assert code == 0 and doc["exit_code"] == 0 and doc["state"] == "ok" and doc["home"] == str(home)
    assert doc["chosen"] is False and doc["sources"]["dailyBars"] == {
        "order": ["nse_files", "smartapi", "yahoo"],
        "chosen": False,
        "skipped": {"smartapi": "login refused (AB1050); skipped until cleared (on 2026-12-14)"},
    }
    assert doc["newest_stored"]["bars"] == LAST and doc["stale"] == [] and doc["history"] == []

    code, text = run(["status", "--json"], env_for(tmp_path / "empty", tmp_path, sources=unchosen()), capsys)
    doc = json.loads(text)
    assert code == 3 and doc["state"] == "missing" and doc["sources"]["dailyBars"]["chosen"] is False


def test_status_shows_stale_and_history_apart(tmp_path, capsys):
    home = tmp_path / "home"
    build(home, "2026-12-07", backfilled=False)
    code, text = run(["status", "--json"], env_for(home, tmp_path), capsys)
    doc = json.loads(text)
    assert code == 3 and doc["state"] == "behind"
    assert doc["stale"] == ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
    assert doc["history"] and all(h.startswith("history:") for h in doc["history"])
    code, out = run(["status"], env_for(home, tmp_path), capsys)
    assert "Stale data:" in out and "History not backfilled:" in out


def test_clear_refusal_command_matches_the_run_summary(tmp_path, capsys):
    home = tmp_path / "home"
    env = env_for(home, tmp_path)
    build(home, LAST)
    store = Store.open(home, read_only=False)
    with store.write(None, 2) as w:
        w.log_issue("source_refused", "login refused (AB1050); skipped until cleared", date=LAST, source="smartapi")
    store.close()
    command = CLEAR_HINT.format(source="smartapi").split("python -m marketdata ", 1)[1].split()
    assert command == ["clear-refusal", "smartapi"]
    code, out = run(command, env, capsys)
    assert code == 0 and "cleared" in out
    code, out = run(["status"], env, capsys)
    assert "smartapi skipped" not in out
    code, out = run(command, env, capsys)
    assert code == 0 and "no login refusal" in out
    code, out = run(["clear-refusal", "nobody"], env, capsys)
    assert code == 1


def result(status: str, code: int) -> RunResult:
    return RunResult(status, [], [], code, summary=f"Market data update {status.upper()}")


@pytest.mark.parametrize(("status", "code", "scheduled"), [("ok", 0, 0), ("behind", 3, 0), ("busy", 2, 0), ("failed", 1, 1), ("partial", 1, 1)])
def test_update_exit_codes_and_scheduled_mode(tmp_path, capsys, monkeypatch, status, code, scheduled):
    """A scheduled run reports behind (NSE not out yet, a backfill still to run) and busy (another run is on it) as 0, so Task
    Scheduler never restarts the task for them; the next trigger catches up. A failure stays 1."""
    seen = []
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: seen.append((cfg, now, env)) or result(status, code))
    env = env_for(tmp_path / "home", tmp_path)
    assert run(["update"], env, capsys)[0] == code
    got, out = run(["update", "--scheduled"], env, capsys)
    assert got == scheduled and status.upper() in out
    assert seen[0][1] == ist(LAST) and seen[0][0]["historyStart"] == FIRST  # the user's config overlay


def test_a_scheduled_repeat_after_a_clean_update_runs_nothing_and_one_by_hand_still_does(tmp_path, capsys, monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: ran.append(1) or result("ok", 0))
    monkeypatch.setattr("marketdata.services.update.up_to_date", lambda cfg, env, now: LAST)
    env = env_for(tmp_path / "home", tmp_path)
    code, out = run(["update", "--scheduled"], env, capsys)
    assert (code, ran) == (0, []) and "nothing to do" in out
    assert run(["update"], env, capsys)[0] == 0 and ran == [1]


def test_update_reads_the_credentials_file_and_never_prints_it(tmp_path, capsys, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: seen.update(env) or result("ok", 0))
    env = env_for(tmp_path / "home", tmp_path, credentials=f"ANGEL_MPIN={PLANTED_MARKER}\nANGEL_API_KEY=<placeholder>\n")
    code, out = run(["update"], env, capsys)
    assert code == 0 and seen["ANGEL_MPIN"] == PLANTED_MARKER and "ANGEL_API_KEY" not in seen
    code, out = run(["status"], env, capsys)
    assert PLANTED_MARKER not in out and "SmartAPI credentials: not all set" in out and "ANGEL_API_KEY" in out
    assert f"fill {env['MARKETDATA_CREDENTIALS']}" in out  # the file it read, not the packaged default


def test_backfill_command(tmp_path, capsys, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "run_backfill", lambda cfg, start, end, *, now, env: seen.append((start, end)) or result("ok", 0))
    env = env_for(tmp_path / "home", tmp_path)
    assert run(["backfill"], env, capsys)[0] == 0
    assert run(["backfill", "--from", "2026-06-01", "--to", "2026-07-01"], env, capsys)[0] == 0
    assert seen == [(FIRST, None), ("2026-06-01", "2026-07-01")]  # default: config historyStart
    monkeypatch.setattr(cli, "run_backfill", lambda *a, **kw: (_ for _ in ()).throw(ValueError("start 2026-07-01 is after end 2026-06-01")))
    code, out = run(["backfill", "--from", "2026-07-01", "--to", "2026-06-01"], env, capsys)
    assert code == 1 and "after end" in out


def test_import_tri(tmp_path, capsys):
    home = tmp_path / "home"
    build(home, LAST)
    with Store.open(home) as store:
        first, second = (round(v * 1.002, 2) for v in store.tri("NIFTY 50", "2026-12-11", "2026-12-14").value)  # a dividend more
    csv = tmp_path / "tri.csv"
    csv.write_text(f'Date,Total Returns Index\n11 Dec 2026,"{first:,}"\n14 Dec 2026,{second}\n', encoding="utf-8")
    code, out = run(["import-tri", str(csv)], env_for(home, tmp_path), capsys)
    assert code == 0 and "2 value(s)" in out and "NIFTY 50" in out
    store = Store.open(home)
    got = store.tri("NIFTY 50", "2026-12-11", None)
    store.close()
    assert list(got.date) == ["2026-12-11", "2026-12-14"] and list(got.value) == [first, second]
    code, out = run(["import-tri", str(tmp_path / "absent.csv")], env_for(home, tmp_path), capsys)
    assert code == 1 and "absent.csv" in out


def history(store: Store):  # noqa: ANN201 - a frame
    return store.tri("NIFTY 50", None, None)


@pytest.mark.parametrize(
    "text, reason",
    [
        ("Index Name,Date,Open,High,Low,Close\nNIFTY 50,14 Dec 2026,26000,26100,25900,26050\n", "this is the price index (Open, High, Low, Close)"),
        ("Index Name,Date,Total Returns Index\nNIFTY BANK,14 Dec 2026,40000\n", "holds the index NIFTY BANK, not NIFTY 50"),
        ("Date,Total Returns Index\n04 Jan 2030,40000\n", "2030-01-04 is in the future"),
        ("Date,Total Returns Index\n14 Dec 2026,400\n", "NIFTY 50 of 400 on 2026-12-14 can't be its total return index: the price index closed at"),
        ("PRICES", "these are the values of the price index NIFTY 50"),
        ("JUMP", "one of them can't be right"),
    ],
)
def test_import_tri_refuses_a_file_that_is_not_the_total_return_index(tmp_path, capsys, text, reason):
    """N09: each was stored with exit 0 as the NIFTY 50 benchmark every backtest is judged against."""
    home = tmp_path / "home"
    build(home, LAST)
    with Store.open(home) as store:
        before = history(store)
        ids = store.instruments("index")
        price = store.bars(ids.instrument_id[ids.symbol == "NIFTY 50"].tolist(), None, None).tail(8)
    if text == "PRICES":  # no Open, High and Low to give it away
        text = "Date,Close\n" + "".join(f"{d},{c}\n" for d, c in zip(price.date, price.close, strict=True))
    if text == "JUMP":  # within what the price index allows, but twice the days around it
        text = f"Date,Total Returns Index\n{price.date.iloc[-3]},{price.close.iloc[-3] * 3}\n"
    csv = tmp_path / "tri.csv"
    csv.write_text(text, encoding="utf-8")
    code, out = run(["import-tri", str(csv)], env_for(home, tmp_path), capsys)
    assert code == 1 and "tri.csv: " in out and reason in out, out
    with Store.open(home) as store:
        assert history(store).equals(before)


def test_import_tri_refuses_values_that_do_not_move_with_the_price_index(tmp_path, capsys):
    """N09, the gaps left: each file was stored with exit 0, its level and its jumps being possible. In the store the values go on."""
    home = tmp_path / "home"
    build(home, LAST)
    with Store.open(home, read_only=False) as store:
        ids = store.instruments("index")
        bars = store.bars(ids.instrument_id[ids.symbol == "NIFTY 50"].tolist(), None, None).tail(20)
        moves = [1 + 0.01 * ((k * 7) % 5 - 2) for k in range(len(bars))]  # the fake index's own moves are too even
        close = 25000 * pd.Series(moves, index=bars.index).cumprod()
        tri = pd.DataFrame({"index": "NIFTY 50", "date": bars.date, "value": close * [1.5 * 1.002 ** (k // 9) for k in range(len(bars))]})
        with store.write(LAST, 1) as w:
            w.upsert_bars(bars.assign(open=close, high=close, low=close, close=close), kind="index")
            w.upsert_tri(tri, "test")
        before = history(store)
    csv = tmp_path / "tri.csv"

    def load(values: pd.Series) -> tuple[int, str]:
        csv.write_text("Date,Total Returns Index\n" + "".join(f"{d},{v:.2f}\n" for d, v in values.items()), encoding="utf-8")
        return run(["import-tri", str(csv)], env_for(home, tmp_path), capsys)

    true = tri.set_index("date").value.tail(10)
    one = true.copy()
    one.iloc[4] *= 1.1
    wrong = {"one value": one, "hundreds": (true / 100).round() * 100, "another index": true * 0.94, "net total return": true * 0.97,
             "above": true * 1.01, "a session late": true.shift(1).dropna(), "a session early": true.shift(-1).dropna()}  # fmt: skip
    for what, values in wrong.items():
        code, out = load(values)
        assert code == 1 and "a total return index gains only the dividends on it" in out, (what, out)
    with Store.open(home) as store:
        assert history(store).equals(before)
    assert load(true)[0] == 0 and load(true.iloc[[3]])[0] == 0  # a dividend's rise of 0.2% is in them


def test_verify_refuses_a_bad_number(tmp_path, capsys):
    code, out = run(["verify", "--years", "0"], env_for(tmp_path / "home", tmp_path), capsys)
    assert code == 1 and "--years" in out  # the command itself is tested in test_compare


def test_usage_errors_exit_1_not_the_busy_code(tmp_path, capsys):
    env = env_for(tmp_path / "home", tmp_path)
    assert run(["nonsense"], env, capsys)[0] == 1
    assert run(["schedule"], env, capsys)[0] == 1  # one of --install, --show, --remove
    assert run(["backfill", "--from", "2026-13-01"], env, capsys)[0] == 1
    code, out = run(["--help"], env, capsys)
    assert code == 0 and all(c in out for c in ("update", "backfill", "check", "status", "verify", "import-tri", "schedule", "clear-refusal"))


def test_schedule_command_off_windows_prints_the_xml_and_returns_1(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli.schedule, "windows", lambda: False)
    code, out = run(["schedule", "--install"], env_for(tmp_path / "home", tmp_path), capsys)
    assert code == 1 and "Windows only" in out and "<Task " in out and "update --scheduled" in out


def test_schedule_command_on_windows_runs_schtasks(tmp_path, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(cli.schedule, "windows", lambda: True)
    monkeypatch.setattr(cli.schedule, "run_schtasks", lambda argv: calls.append(argv) or subprocess.CompletedProcess(argv, 0, "SUCCESS", ""))
    env = env_for(tmp_path / "home", tmp_path) | {"USERDOMAIN": "BEAST", "USERNAME": "deba"}
    assert run(["schedule", "--show"], env, capsys)[0] == 0
    assert run(["schedule", "--remove"], env, capsys)[0] == 0
    assert calls == [["schtasks", "/Query", "/TN", "MarketData Update", "/V", "/FO", "LIST"], ["schtasks", "/Delete", "/TN", "MarketData Update", "/F"]]


def test_local_dirs_default_to_the_old_bhavcopy_cache(tmp_path):
    """The backtest's raw bhavcopy cache (backtest/data/bhav/raw/<ISO day>.csv and .missing, the layout NseFiles reads) is
    the default local source; a relative localDirs entry resolves against the repository root, an absolute one stays."""
    cfg = load_config(env={})
    assert cfg["nseFiles"]["localDirs"] == ["backtest/data/bhav/raw"]
    cfg["nseFiles"]["localDirs"] = ["backtest/data/bhav/raw", str(tmp_path / "mine")]
    built = build_sources(cfg, {"MARKETDATA_HOME": str(tmp_path / "home")}, calendar=Calendar({}), session=object(), download=lambda *a, **k: None)
    assert built.registry["nse_files"].local_dirs == [REPO / "backtest" / "data" / "bhav" / "raw", tmp_path / "mine"]


def test_exit_codes_are_one_table_of_named_constants():
    """CONVENTIONS §1: 0 done, 1 failed or a usage error, 2 busy, 3 gate not met, defined once (marketdata.errors). read.report kept
    a second table (EXIT) that a test had to keep equal to services.run's."""
    from marketdata import errors
    from marketdata.read import report
    from marketdata.services.run import EXIT_CODES

    assert (errors.OK, errors.FAILED, errors.BUSY, errors.GATE) == (0, 1, 2, 3)
    assert EXIT_CODES == {"ok": errors.OK, "partial": errors.FAILED, "failed": errors.FAILED, "busy": errors.BUSY, "behind": errors.GATE}
    assert not hasattr(report, "EXIT") and report.CLEAR == CLEAR_HINT


def test_python_dash_m_marketdata_help_runs():
    out = subprocess.run([sys.executable, "-m", "marketdata", "--help"], capture_output=True, text=True, cwd=REPO, check=False)
    assert out.returncode == 0 and "status" in out.stdout


def test_status_never_loads_a_provider(tmp_path):
    """status and check read the store only: no provider (so no HTTP client) is even imported."""
    home = tmp_path / "home"
    build(home, LAST)
    env = env_for(home, tmp_path)
    code = (
        "import sys; from marketdata import cli; cli.main(['status'], env=" + repr(env) + "); cli.main(['check'], env=" + repr(env) + ");"
        " print('LOADED', sorted(m for m in sys.modules if m.startswith('marketdata.providers') or m.split('.')[0] in ('requests', 'yfinance')))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO, check=True)
    assert "LOADED []" in out.stdout


def test_status_text_shows_a_run_still_writing(tmp_path, capsys):
    """Final review M-5: only status --json carried the run in progress."""
    home = tmp_path / "home"
    build(home, LAST)
    store = Store.open(home, read_only=False, now=lambda: ist(LAST))
    store.start_run(2)
    store.close()
    code, out = run(["status"], env_for(home, tmp_path), capsys)
    running = json.loads(run(["status", "--json"], env_for(home, tmp_path), capsys)[1])["running"]
    assert running["run_id"] == 2
    assert f"An update or backfill is writing: run 2, started {running['started']} UTC, last write {running['last_write']} UTC" in out
    store = Store.open(home, read_only=False, now=lambda: ist(LAST))
    store.finish_run(2, "ok")
    store.close()
    assert "is writing" not in run(["status"], env_for(home, tmp_path), capsys)[1]
