"""Backtest data preparation. Run from the repo root.

  python -m backtest.prep --check   the market data store is there and today's buckets (no network, no writes)
  python -m backtest.prep --scan    offline: calendar check and anomaly scan over the store's data -> backtest/data/

The prices, dividends and the Nifty 50 TRI the backtest reads come from the market data store (backtest.data):
--dividends and --benchmark are gone (python -m marketdata backfill / update fetch the corporate actions;
python -m marketdata import-tri FILE stores the TRI) and say so. Reads the store and app/config only; every output goes to
backtest/data/. Exit codes: 0 ok, 1 failed, 3 input missing (run the upstream stage).
"""

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from app.shared.files import atomic, write_csv
from backtest import checks, config
from backtest import data as bt_data
from backtest.data import MissingInput

log = logging.getLogger("backtest.prep")

DATE_FORMATS = ("%d %b %Y", "%d-%b-%Y", "%Y-%m-%d")
CLOSE_NAMES = ("totalreturnsindex", "close")  # in order of preference: the total-return index first, when both exist
BENCHMARK_MAX_GAP = 5  # trading sessions a TRI may miss at either end of a run's span (backtest.run) and the clock's longest index gap
REMOVED = {
    "--dividends": "--dividends was removed: dividends and splits come from the market data store (python -m marketdata backfill, "
                   "then the daily python -m marketdata update)",
    "--benchmark": "--benchmark was removed: the Nifty 50 TRI lives in the market data store; import the niftyindices.com CSV with "
                   "python -m marketdata import-tri FILE",
}


class BadInput(Exception):
    """An input file is unusable as it is (exit 1, nothing written)."""


def out_dir(cfg: dict) -> Path:
    return Path(cfg["paths"]["data"])


def run_scan(cfg: dict, md=None) -> dict:
    """The calendar check and the anomaly scan over the store's series of cfg's universe, written to backtest/data/."""
    md = md or bt_data.open_market()
    data = bt_data.load_pit(md, cfg, None)
    divs = bt_data.load_dividends(md, sorted(data.series), None)
    rows = sorted((t, d, a) for d, held in divs.by_date.items() for t, a in held)
    frame = pd.DataFrame(rows, columns=bt_data.DIVIDEND_COLS) if divs.found else None
    cal = checks.calendar_check(md.calendar(), list(data.index.Date))
    anomalies = checks.scan(data.series, frame, cfg["prep"])
    write_csv(anomalies, out_dir(cfg) / "anomalies.csv")
    report = {
        "universe": {b: len(s) for b, s in data.buckets.items()}, "withHistory": len(data.series), "noHistory": data.missing(),
        "firstDate": {t: df.Date.iloc[0] for t, df in data.series.items()}, "dividendsLoaded": divs.found,
        "calendar": cal, "anomalies": anomalies.Kind.value_counts().to_dict(), "dataHash": data.data_hash()}
    atomic(out_dir(cfg) / "data_report.json", lambda tmp: tmp.write_text(json.dumps(report, indent=2), encoding="utf-8"))
    log.info("scan: %d tickers, %d anomalies %s; calendar: %d index days the calendar calls closed, %d trading days without an index row",
             len(data.series), len(anomalies), report["anomalies"], len(cal["notTrading"]), len(cal["noIndexRow"]))
    if not divs.found:
        log.warning("the market data store holds no dividends for these names: dividend checks skipped")
    return report


# read_benchmark: the old TRI CSV reader, no longer a stage (python -m marketdata import-tri stores the TRI). Kept as the reference
# tests/marketdata/test_niftyindices.py compares marketdata's reader with until Task 19 freezes it and deletes this module.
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
    raw = pd.read_csv(path, dtype=str, skipinitialspace=True)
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


def check() -> int:
    try:
        cfg = config.load()
        names = config.bucket_names(cfg)
        try:
            md = bt_data.open_market()
        except MissingInput as e:
            print(f"prep: check ok (no market data store yet: {e}; run python -m marketdata backfill before --scan)")
            return 0
        live = md.universe("live", bt_data.live_rules(cfg["paths"]["appConfig"]))
        print(f"prep: check ok (universe {({b: len(live.get(b, [])) for b in names})})")
        return 0
    except Exception as e:
        print(f"prep: check FAILED: {e!r}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    given = sys.argv[1:] if argv is None else argv
    removed = [hint for flag, hint in REMOVED.items() if any(a == flag or a.startswith(flag + "=") for a in given)]
    if removed:
        print(f"prep: {'; '.join(removed)}", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(prog="backtest.prep")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--scan", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        return check()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        run_scan(config.load())
    except MissingInput as e:
        log.error("%s", e)
        return 3
    except Exception:
        log.exception("prep failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
