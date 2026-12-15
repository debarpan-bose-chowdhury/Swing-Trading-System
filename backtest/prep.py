"""Backtest data preparation. Run from the repo root.

  python -m backtest.prep --check        config and app data paths (no network, no writes)
  python -m backtest.prep --dividends    fetch dividends and splits from Yahoo (the only network stage) -> backtest/data/
  python -m backtest.prep --scan         offline: calendar check and anomaly scan over app/data -> backtest/data/
  python -m backtest.prep --benchmark F  offline: import the Nifty 50 TRI CSV F from niftyindices.com -> backtest/data/benchmark/

Reads app/data and app/config only; every output goes to backtest/data/. Exit codes: 0 ok, 1 failed, 3 input missing (run the upstream stage).
"""

import json
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from app import cli
from app.fileio import write_bytes_atomic, write_text_atomic
from app.market import common as market_common
from app.market.fetcher import Fetcher
from app.market.tradingcal import Calendar
from backtest import checks, config, pit

log = logging.getLogger("backtest.prep")


class MissingInput(cli.Gate):
    """Upstream data the stage needs is not there yet (exit 3). A cli.Gate, so `python -m backtest.prep` also catches the one
    pituniverse raises: that is backtest.prep's class, not the class of the __main__ module."""


class BadInput(Exception):
    """An input file is unusable as it is (exit 1, nothing written)."""


BENCHMARK_FILE = Path("benchmark") / "nifty50_tri.parquet"
BENCHMARK_MAX_GAP = 5  # trading sessions missing between two consecutive rows before the import refuses
DATE_FORMATS = ("%d %b %Y", "%d-%b-%Y", "%Y-%m-%d")
CLOSE_NAMES = ("totalreturnsindex", "close")  # in order of preference: the total-return index first, when both exist
CLOSE_LABELS = {"totalreturnsindex": "Total Returns Index", "close": "Close"}


def out_dir(cfg: dict) -> Path:
    return Path(cfg["paths"]["data"])


def load_pit(cfg: dict) -> pit.PitData:
    app_data = Path(cfg["paths"]["appData"])
    names = config.bucket_names(cfg)
    data = pit.PitData.load(app_data, names)
    if not data.series or data.index.empty:
        raise MissingInput(f"no stored prices or no {pit.INDEX_KEY} index under {app_data}/market; run the Ticker Data stages first")
    if cfg["universe"]["mode"] == "pit":
        from backtest import pituniverse
        require_pit(cfg)
        pituniverse.attach(data, cfg)
    return data


def require_pit(cfg: dict) -> None:
    """In universe.mode "pit", refuse (MissingInput) a run whose adjustment is not validated or whose point-in-time universe is not
    built. Reads no data: backtest.run's validate calls it before anything is written."""
    if cfg["universe"]["mode"] != "pit":
        return
    from backtest import pituniverse
    if not cfg["universe"]["adjustValidated"]:
        raise MissingInput("universe.mode is 'pit' but universe.adjustValidated is false: run `python -m backtest.universe --validate-adjust`, "
                           "and set it to true once the derived prices agree with Yahoo")
    pituniverse.require(cfg)


def fetch_dividends(cfg: dict, symbols: list[str], today: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(dividends [Ticker, ExDate, Amount], splits [Ticker, ExDate, Ratio]) for the symbols from Yahoo, or raises when a batch fails."""
    mkt = market_common.load_config()
    fx, frames, failed = Fetcher(mkt, log), [], []
    end = (datetime.fromisoformat(today) + timedelta(days=1)).date().isoformat()
    for chunk, frame in fx.batches([f"{s}.NS" for s in symbols], mkt["fetch"]["batchSize"], start=cfg["prep"]["dividendsFrom"], end=end):
        if frame is None:
            failed += chunk
        else:
            frames.append(frame)
    if failed:
        raise RuntimeError(f"Yahoo fetch failed for {len(failed)} symbols (first: {failed[:3]}); nothing written, re-run later")
    all_ = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["Ticker", "Date", "Dividends", "Splits"])
    all_["Ticker"] = all_.Ticker.str.removesuffix(".NS")
    div = all_[all_.Dividends > 0].rename(columns={"Date": "ExDate", "Dividends": "Amount"})[["Ticker", "ExDate", "Amount"]]
    spl = all_[all_.Splits > 0].rename(columns={"Date": "ExDate", "Splits": "Ratio"})[["Ticker", "ExDate", "Ratio"]]
    return div.sort_values(["Ticker", "ExDate"], ignore_index=True), spl.sort_values(["Ticker", "ExDate"], ignore_index=True)


def run_dividends(cfg: dict, today: str) -> None:
    data = load_pit(cfg)
    div, spl = fetch_dividends(cfg, sorted(data.series), today)
    market_common.write_csv(div, out_dir(cfg) / "dividends.csv")
    market_common.write_csv(spl, out_dir(cfg) / "splits.csv")
    log.info("dividends: %d rows for %d tickers; splits: %d rows", len(div), div.Ticker.nunique(), len(spl))


def run_scan(cfg: dict) -> dict:
    data = load_pit(cfg)
    path = out_dir(cfg) / "dividends.csv"
    divs = pd.read_csv(path, dtype={"Ticker": str, "ExDate": str}) if path.exists() else None
    cal = checks.calendar_check(Calendar(Path(cfg["paths"]["appConfig"]) / "nse_calendar.json"), list(data.index.Date))
    anomalies = checks.scan(data.series, divs, cfg["prep"])
    market_common.write_csv(anomalies, out_dir(cfg) / "anomalies.csv")
    report = {
        "universe": {b: len(s) for b, s in data.buckets.items()}, "withHistory": len(data.series), "noHistory": data.missing(),
        "firstDate": {t: df.Date.iloc[0] for t, df in data.series.items()}, "dividendsLoaded": divs is not None,
        "calendar": cal, "anomalies": anomalies.Kind.value_counts().to_dict(), "dataHash": data.data_hash()}
    write_text_atomic(out_dir(cfg) / "data_report.json", json.dumps(report, indent=2))
    log.info("scan: %d tickers, %d anomalies %s; calendar: %d index days the calendar calls closed, %d trading days without an index row",
             len(data.series), len(anomalies), report["anomalies"], len(cal["notTrading"]), len(cal["noIndexRow"]))
    if divs is None:
        log.warning("dividends.csv not found: dividend checks skipped (run --dividends)")
    return report


def _key(name: str) -> str:
    return "".join(str(name).split()).lower()


def _date(text: str) -> str:
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), f).date().isoformat()
        except ValueError:
            continue
    raise BadInput(f"unreadable date {text!r} (expected e.g. 01 Jan 2020, 01-Jan-2020 or 2020-01-01)")


def read_benchmark(path: Path) -> tuple[pd.DataFrame, str]:
    """([Date (ISO, ascending, unique), Close (float)], the source column's header) from a niftyindices.com CSV: a Date column
    and a Total Returns Index or Close column (header case and spaces ignored). When both exist, the total-return column is used."""
    try:
        raw = pd.read_csv(path, dtype=str, skipinitialspace=True)
    except OSError as e:  # missing, a folder, no permission
        raise BadInput(f"{path}: can't be read ({e.strerror})") from None
    except pd.errors.EmptyDataError:
        raise BadInput(f"{path}: empty file") from None
    cols = {_key(c): c for c in raw.columns}
    close = next((cols[k] for k in CLOSE_NAMES if k in cols), None)
    if "date" not in cols or close is None:
        raise BadInput(f"{path}: needs a Date column and one of Close, Total Returns Index (found {list(raw.columns)})")
    raw = raw[[cols["date"], close]].dropna(how="all")
    df = pd.DataFrame({"Date": [_date(d) for d in raw[cols["date"]].astype(str)],
                       "Close": pd.to_numeric(raw[close].astype(str).str.replace(",", "").str.strip(), errors="coerce")})
    bad = df[~(df.Close > 0)]
    if len(bad):
        raise BadInput(f"{path}: no usable close on {bad.Date.iloc[0]} ({len(bad)} row(s))")
    df = df.drop_duplicates().sort_values("Date", ignore_index=True)
    dup = df.Date[df.Date.duplicated()]
    if len(dup):
        raise BadInput(f"{path}: two different closes on {dup.iloc[0]}")
    if df.empty:
        raise BadInput(f"{path}: no rows")
    return df, str(close).strip()


def benchmark_gaps(dates: list[str], cal: Calendar) -> tuple[list[tuple[str, str, int]], bool]:
    """([(previous date, date, trading sessions missing between them)] above BENCHMARK_MAX_GAP, whether the calendar was used).

    Sessions come from the trading calendar when it has holidays for every year of the span; otherwise from weekdays."""
    years = {h[:4] for h in cal.holidays}
    use_cal = all(str(y) in years for y in range(int(dates[0][:4]), int(dates[-1][:4]) + 1))
    is_session = cal.is_trading_day if use_cal else (lambda d: d.weekday() < 5)
    out = []
    for a, b in zip(dates, dates[1:], strict=False):
        d0, d1 = datetime.fromisoformat(a).date(), datetime.fromisoformat(b).date()
        missing = sum(is_session(d0 + timedelta(n)) for n in range(1, (d1 - d0).days))
        if missing > BENCHMARK_MAX_GAP:
            out.append((a, b, missing))
    return out, use_cal


def run_benchmark(cfg: dict, path: Path) -> Path:
    """Import the TRI CSV into backtest/data/benchmark/nifty50_tri.parquet; refuses (BadInput, nothing written) a gap over
    BENCHMARK_MAX_GAP trading sessions."""
    df, column = read_benchmark(path)
    gaps, use_cal = benchmark_gaps(list(df.Date), Calendar(Path(cfg["paths"]["appConfig"]) / "nse_calendar.json"))
    if gaps:
        a, b, n = gaps[0]
        basis = "trading calendar" if use_cal else "weekdays (the trading calendar has no holidays for part of the span)"
        raise BadInput(f"{path}: {n} sessions missing between {a} and {b} (more than {BENCHMARK_MAX_GAP}, by {basis}); "
                       f"{len(gaps)} such gap(s); nothing written")
    if not use_cal:
        log.warning("benchmark: the trading calendar has no holidays for part of %s..%s; gaps checked against weekdays",
                    df.Date.iloc[0], df.Date.iloc[-1])
    target = out_dir(cfg) / BENCHMARK_FILE
    write_bytes_atomic(target, df.to_parquet(index=False))
    first, last = (datetime.fromisoformat(d).date() for d in (df.Date.iloc[0], df.Date.iloc[-1]))
    name = next(CLOSE_LABELS[k] for k in CLOSE_NAMES if k == _key(column))  # the known name, not the file's text, goes in the log
    log.info("benchmark: %d rows %s..%s from column %r -> %s", len(df), first, last, name, target)
    return target


def check() -> int:
    try:
        cfg = config.load()
        names = config.bucket_names(cfg)
        app_data = Path(cfg["paths"]["appData"])
        if not (app_data / "market").exists():
            print(f"prep: check ok (no {app_data}/market yet: run the Ticker Data stages before --scan)")
            return 0
        found = {b: len(s) for b, s in pit.read_universe(app_data / "storage", names).items()}
        print(f"prep: check ok (universe {found})")
        return 0
    except Exception as e:
        print(f"prep: check FAILED: {e!r}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = cli.parser("backtest.prep")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--dividends", action="store_true")
    group.add_argument("--scan", action="store_true")
    group.add_argument("--benchmark", metavar="FILE", type=Path, help="Nifty 50 TRI CSV downloaded from niftyindices.com")
    args = parser.parse_args(argv)
    if args.check:
        return check()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = config.load()
        if args.dividends:
            run_dividends(cfg, datetime.now(market_common.IST).date().isoformat())
        elif args.benchmark:
            run_benchmark(cfg, args.benchmark)
        else:
            run_scan(cfg)
    except cli.Gate as e:
        log.error("%s", e)
        return cli.GATE
    except BadInput as e:
        log.error("%s", e)
        return 1
    except Exception:
        log.exception("prep failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
