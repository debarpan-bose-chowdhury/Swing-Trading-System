"""Offline data checks: the trading calendar against the benchmark's dates, and the anomaly scan over the stored prices. Run from the
repo root:

  python -m backtest.checks --check   the market data store is there and today's buckets (no network, no writes)
  python -m backtest.checks --scan    offline: calendar check and anomaly scan over the store's data -> backtest/data/

The prices, dividends and the Nifty 50 TRI the backtest reads come from the market data store (backtest.data; python -m marketdata
backfill and update fetch them, python -m marketdata import-tri FILE stores the TRI). Reads the store and app/config only; every output
goes to backtest/data/. Exit codes: 0 ok, 1 failed, 3 input missing (run the upstream stage).
"""

import json
import logging
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app import cli
from app.fileio import write_text_atomic
from app.shared.files import write_csv
from backtest import config
from backtest import data as bt_data
from backtest.data import MissingInput
from marketdata.core.calendar import Calendar

log = logging.getLogger(__name__)

ANOMALY_COLS = ["Ticker", "Date", "Kind", "Value", "Detail"]


def calendar_check(cal: Calendar, index_dates: list[str]) -> dict:
    """Compare the trading calendar with the dates the benchmark index actually traded.

    notTrading: index rows on days the calendar calls closed (a missing holiday-file entry or a missing special session).
    noIndexRow: calendar trading days without an index row (a bad holiday entry, or a gap in the index data).
    yearsWithoutHolidays: years in range with no holiday at all (the app refuses to run for such a year).
    """
    have = set(index_dates)
    start, end = date.fromisoformat(min(have)), date.fromisoformat(max(have))
    holiday_years = {h[:4] for h in cal.holidays}
    return {"first": min(have), "last": max(have), "indexRows": len(have),
            "notTrading": sorted(d for d in have if not cal.is_trading_day(d)),
            "noIndexRow": sorted(d.isoformat() for d in cal.days(start, end) if d.isoformat() not in have),
            "yearsWithoutHolidays": [str(y) for y in range(start.year, end.year + 1) if str(y) not in holiday_years]}


def _rows(ticker: str, dates, kind: str, values, detail: str) -> list[dict]:
    return [{"Ticker": ticker, "Date": d, "Kind": kind, "Value": round(float(v), 6), "Detail": detail} for d, v in zip(dates, values, strict=True)]


def scan(series: dict[str, pd.DataFrame], dividends: pd.DataFrame | None, prep: dict) -> pd.DataFrame:
    """Anomaly rows (Ticker, Date, Kind, Value, Detail) for the bhavcopy cross-check and for review.

    BIG_MOVE: |close-to-close return| above prep.bigMovePct. ZERO_VOLUME: a price bar with no volume.
    BAD_BAR: high below low, or open/close outside the high-low range. DIV_STEP: AdjClose/Close rose by more than
    prep.dividendStepMin on a day, which is how Yahoo books a dividend; the implied amount is compared with the
    Yahoo dividend table: DIV_UNLISTED (step, no dividend that day), DIV_NO_STEP (dividend, no step),
    DIV_AMOUNT (both, amounts differ by more than prep.dividendTolerance).
    """
    divs = {} if dividends is None else {t: dict(zip(g.ExDate, g.Amount.astype(float), strict=True)) for t, g in dividends.groupby("Ticker")}
    out = []
    for t, df in series.items():
        d, close = df.Date.to_numpy(), df.Close.to_numpy(float)
        ret = np.r_[np.nan, close[1:] / close[:-1] - 1]
        for kind, mask in (
            ("BIG_MOVE", np.abs(ret) > prep["bigMovePct"]),
            ("ZERO_VOLUME", df.Volume.to_numpy() == 0),
            ("BAD_BAR", ((df.High < df.Low) | (df.Open > df.High) | (df.Open < df.Low) | (df.Close > df.High) | (df.Close < df.Low)).to_numpy()),
        ):
            out += _rows(t, d[mask], kind, ret[mask] if kind == "BIG_MOVE" else np.zeros(mask.sum()), "")
        f = df.AdjClose.to_numpy(float) / close
        rise = np.r_[np.nan, f[1:] / f[:-1] - 1]
        implied = np.r_[np.nan, close[:-1] * (1 - f[:-1] / f[1:])]  # Yahoo scales earlier AdjClose by 1 - D / previous close
        step = rise > prep["dividendStepMin"]
        listed = divs.get(t, {})
        out += _rows(t, d[step], "DIV_STEP", implied[step], "implied dividend per share")
        for day, val in zip(d[step], implied[step], strict=True):
            amount = listed.get(day)
            if amount is None:
                out += _rows(t, [day], "DIV_UNLISTED", [val], "step without a Yahoo dividend")
            elif abs(val - amount) > prep["dividendTolerance"] * amount:
                out += _rows(t, [day], "DIV_AMOUNT", [val], f"Yahoo dividend {amount}")
        have, stepped = set(d), set(d[step])
        for day, amount in listed.items():
            if day in have and day not in stepped:
                out += _rows(t, [day], "DIV_NO_STEP", [amount], "Yahoo dividend without an AdjClose step")
    return pd.DataFrame(out, columns=ANOMALY_COLS).sort_values(["Ticker", "Date", "Kind"], ignore_index=True)


def out_dir(cfg: dict) -> Path:
    return Path(cfg["paths"]["data"])


def run_scan(cfg: dict, md=None) -> dict:
    """The calendar check and the anomaly scan over the store's series of cfg's universe, written to backtest/data/."""
    md = md or bt_data.open_market()
    data = bt_data.load_pit(md, cfg, None)
    divs = bt_data.load_dividends(md, sorted(data.series), None)
    rows = sorted((t, d, a) for d, held in divs.by_date.items() for t, a in held)
    frame = pd.DataFrame(rows, columns=bt_data.DIVIDEND_COLS) if divs.found else None
    cal = calendar_check(md.calendar(), list(data.index.Date))
    anomalies = scan(data.series, frame, cfg["prep"])
    write_csv(anomalies, out_dir(cfg) / "anomalies.csv")
    report = {
        "universe": {b: len(s) for b, s in data.buckets.items()}, "withHistory": len(data.series), "noHistory": data.missing(),
        "firstDate": {t: df.Date.iloc[0] for t, df in data.series.items()}, "dividendsLoaded": divs.found,
        "calendar": cal, "anomalies": anomalies.Kind.value_counts().to_dict(), "dataHash": data.data_hash()}
    write_text_atomic(out_dir(cfg) / "data_report.json", json.dumps(report, indent=2))
    log.info("scan: %d tickers, %d anomalies %s; calendar: %d index days the calendar calls closed, %d trading days without an index row",
             len(data.series), len(anomalies), report["anomalies"], len(cal["notTrading"]), len(cal["noIndexRow"]))
    if not divs.found:
        log.warning("the market data store holds no dividends for these names: dividend checks skipped")
    return report


def check() -> int:
    try:
        cfg = config.load()
        names = config.bucket_names(cfg)
        try:
            md = bt_data.open_market()
        except MissingInput as e:
            print(f"checks: check ok (no market data store yet: {e}; run python -m marketdata backfill before --scan)")
            return cli.OK
        live = md.universe("live", bt_data.live_rules(cfg["paths"]["appConfig"]))
        print(f"checks: check ok (universe {({b: len(live.get(b, [])) for b in names})})")
        return cli.OK
    except Exception as e:
        print(f"checks: check FAILED: {e!r}", file=sys.stderr)
        return cli.FAILED


def main(argv: list[str] | None = None) -> int:
    parser = cli.parser("backtest.checks")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="the market data store is there and today's buckets: no network, no writes")
    group.add_argument("--scan", action="store_true", help="calendar check and anomaly scan over the store's data -> backtest/data/")
    args = parser.parse_args(argv)
    if args.check:
        return check()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        run_scan(config.load())
    except MissingInput as e:
        log.error("%s", e)
        return cli.exit_code(e)
    except Exception:
        log.exception("scan failed")
        return cli.FAILED
    return cli.OK


if __name__ == "__main__":
    sys.exit(main())
