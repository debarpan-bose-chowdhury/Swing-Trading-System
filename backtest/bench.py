"""Offline speed benchmark: the default strategy through the new engine on a synthetic world of Beast's size.

The world: the weekdays from 2007-09-17 less the fixed-date national holidays (calendar()), a regime-switching index, ~800 tickers listed and delisted at
staggered dates, a point-in-time membership reconstituted every quarter (top 100 LargeCap, next 150 MidCap, next 250 SmallCap
by a size score), halted days, back-adjusted dividends with cash credits. The engine is wired as backtest/run.py simulate wires
it for backtest.json (point-in-time, compat off, paise ledger, 5-session delisting grace, the live configs unchanged).

  python -m backtest.bench                       the full run; prints ms/session and a digest of the result
  python -m backtest.bench --sessions 600        only the first 600 sessions
  python -m backtest.bench --profile 20          cProfile top 20 by cumulative and by own time
  python -m backtest.bench --start-at 2016-01-01 --sessions 300   a slice later in the run (warm-up sessions still run first)
  python -m backtest.bench --overlay backtest/config/vol_adjusted_monthly.json  momentum_rotation's monthly settings (about 30 names held for months)

Writes nothing outside a temporary directory. The digest is a hash of the NAV, fills, reasons, warnings, dividends and
write-offs: a speed change with identical output leaves it unchanged.
"""

import argparse
import bisect
import cProfile
import hashlib
import io
import json
import pstats
import sys
import time
from datetime import date

import numpy as np
import pandas as pd

from app import cli
from app.shared.market import COLS
from backtest import config, pit, surv_proxy
from backtest.dividends import Dividends
from backtest.engine import clock, loop, risk_facts
from backtest.engine.broker import Broker
from backtest.engine.feed import Feed
from marketdata.core.calendar import Calendar
from portfolio.sim import SimLedger

FIRST = "2007-09-17"
LAST = "2026-12-11"
HOLIDAYS = ("01-26", "08-15", "10-02", "12-25")  # the fixed-date national holidays; the movable ones are left out of the synthetic world
SIZES = {"LargeCap": 100, "MidCap": 150, "SmallCap": 250}


class Quarterly:
    """Point-in-time membership (PitData.add_pit's interface): the newest reconstitution on or before the date."""

    def __init__(self, names: list[str], dates: list[str], sets: list[dict[str, set]]):
        self.names, self._dates, self._sets = names, dates, sets

    def at(self, asof: str) -> dict[str, set]:
        i = bisect.bisect_right(self._dates, asof)
        return self._sets[max(i - 1, 0)]

    def hash_bytes(self) -> bytes:
        return json.dumps([self._dates, [{b: sorted(s) for b, s in m.items()} for m in self._sets]]).encode()


def _frame(t: str, days: list[str], close: np.ndarray, adj: np.ndarray, vol: np.ndarray, rng) -> pd.DataFrame:
    c = np.round(close, 2)
    o = np.round(c * np.exp(rng.normal(0, 0.004, len(c))), 2)
    hi = np.round(np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.005, len(c)))), 2)
    lo = np.round(np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.005, len(c)))), 2)
    return pd.DataFrame({"Ticker": t, "Date": days, "Open": o, "High": hi, "Low": lo, "Close": c, "AdjClose": np.round(adj, 4),
                         "Volume": vol.astype("int64")})[COLS]


def build(n_tickers: int, seed: int, cal: Calendar) -> tuple[pit.PitData, Dividends, list[str]]:
    rng = np.random.default_rng(seed)
    days = [d.isoformat() for d in cal.days(date.fromisoformat(FIRST), date.fromisoformat(LAST))]
    n = len(days)
    # index: bull, sideways and bear legs, bull-biased (about 5,000 to 26,000 over the span, with crashes)
    legs, drift = [], []
    while sum(legs) < n:
        legs.append(int(rng.integers(120, 500)))
        drift.append(rng.choice([0.0010, 0.0005, -0.0012], p=[0.45, 0.3, 0.25]))
    mu = np.concatenate([np.full(k, m) for k, m in zip(legs, drift, strict=True)])[:n]
    market = np.cumsum(mu + rng.normal(0, 0.009, n))
    index = _frame("^NSEI", days, 5000 * np.exp(market), 5000 * np.exp(market), np.full(n, 1e8), rng)
    series, divs = {}, []
    sizes = {}
    for k in range(n_tickers):
        t = f"T{k:04d}"
        first = 0 if k < n_tickers // 2 else int(rng.integers(0, n - 300))
        last = n if rng.random() > 0.18 else int(rng.integers(first + 250, n))
        m = last - first
        beta, vol = rng.uniform(0.6, 1.3), rng.uniform(0.006, 0.014)
        # the stock's own trend: phases of 150 to 900 sessions, each with its own drift (winners trend for years)
        own, at = np.empty(m), 0
        while at < m:
            k_len = int(rng.integers(150, 900))
            own[at:at + k_len] = rng.normal(0.0003, 0.0009)
            at += k_len
        r = beta * np.diff(market[first:last], prepend=market[first]) + own + rng.normal(0, vol, m)
        close = rng.uniform(30, 3000) * np.exp(np.cumsum(r))
        factor = np.ones(m)
        if rng.random() < 0.4:  # a dividend payer: yearly ex-dates, the history before each scaled back
            for ex in range(int(rng.integers(30, 250)), m, 250):
                amount = round(float(close[ex - 1]) * rng.uniform(0.005, 0.02), 2)
                factor[:ex] *= 1 - amount / close[ex - 1]
                divs.append((t, days[first + ex], amount))
        sizes[t] = rng.lognormal(0, 1.0)
        value = sizes[t] * 2e8 * rng.lognormal(0, 0.4, m)  # traded value: median about 20 crore a day, more for the bigger names
        df = _frame(t, days[first:last], close, close * factor, np.maximum(1, value / close), rng)
        if rng.random() < 0.1 and m > 50:  # halted days
            df = df.drop(df.index[rng.choice(m, 3, replace=False)]).reset_index(drop=True)
        series[t] = df
    # quarterly reconstitution by size score = shares x the last close on the date
    closes = {t: (df.Date.to_numpy(), df.Close.to_numpy(float)) for t, df in series.items()}
    q_dates = [d for i, d in enumerate(days) if i == 0 or days[i - 1][:7] != d[:7] and int(d[5:7]) in (1, 4, 7, 10)]
    sets = []
    for d in q_dates:
        score = []
        for t, (ds, cs) in closes.items():
            i = int(np.searchsorted(ds, d, side="right"))
            if i and ds[-1] > d:  # listed on the date and not already gone
                score.append((cs[i - 1] * sizes[t], t))
        ranked = [t for _, t in sorted(score, reverse=True)]
        out, at = {}, 0
        for b, size in SIZES.items():
            out[b] = set(ranked[at:at + size])
            at += size
        sets.append(out)
    data = pit.PitData({}, index, {b: [] for b in SIZES})
    data.add_pit(series, Quarterly(list(SIZES), q_dates, sets))
    table = pd.DataFrame(divs, columns=["Ticker", "ExDate", "Amount"])
    return data, Dividends(table), days


def calendar() -> Calendar:
    """The synthetic world's calendar: weekends and the fixed-date national holidays closed, FIRST's year to LAST's."""
    years = range(int(FIRST[:4]), int(LAST[:4]) + 1)
    return Calendar(dict.fromkeys((f"{y}-{md}" for y in years for md in HOLIDAYS if date.fromisoformat(f"{y}-{md}").weekday() < 5), "holiday"))


def setup(overlays: list[str] = ()) -> tuple[dict, config.RunSetup]:
    from backtest import run as runner  # noqa: PLC0415 - the runner's own wiring helpers

    cfg = runner.load_config(overlays)
    return cfg, config.setup(cfg)


def digest(r: loop.Result) -> str:
    h = hashlib.sha256()
    h.update(pd.util.hash_pandas_object(r.nav, index=False).to_numpy().tobytes())
    h.update(pd.util.hash_pandas_object(r.fills, index=False).to_numpy().tobytes())
    h.update(json.dumps([r.reasons, sorted(r.warnings.items()), r.dividends, r.delisted, r.restarts], default=str).encode())
    return h.hexdigest()[:16]


def holding(r: loop.Result, sessions: list[str]) -> str:
    """Holding statistics from the fills: sessions per closed position (median, p90, max) and names held per session (mean)."""
    f = r.fills
    sells = f[(f.side == "SELL") & (f.book_entry_date != "")].groupby(["ticker", "book_entry_date"]).trade_date.max().reset_index()
    if sells.empty:
        return "no closed positions"
    pos = np.searchsorted(sessions, sells.trade_date.to_numpy()) - np.searchsorted(sessions, sells.book_entry_date.to_numpy())
    return (f"positions closed {len(pos)}, held sessions median {int(np.median(pos))} p90 {int(np.percentile(pos, 90))} max {int(pos.max())}, "
            f"names held per session ~{pos.sum() / len(sessions):.1f}")


def main(argv: list[str] | None = None) -> int:
    p = cli.parser("python -m backtest.bench")
    p.add_argument("--tickers", type=int, default=800)
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--overlay", action="append", default=[], help="a backtest config overlay, as run --overlay (repeatable)")
    p.add_argument("--sessions", type=int, default=None, help="simulate only this many sessions (from --start-at, or the first)")
    p.add_argument("--start-at", default=None, help="time and profile from this date; the sessions before it run first, untimed")
    p.add_argument("--profile", type=int, default=0, help="print the cProfile top N")
    p.add_argument("--dump", default=None, help="also write the cProfile stats to this file (pstats format)")
    a = p.parse_args(argv)
    try:
        return _bench(a)
    except Exception as e:  # one line and exit 1, as backtest.run
        print(f"bench: FAILED: {e!r}", file=sys.stderr)
        return cli.FAILED


def _bench(a: argparse.Namespace) -> int:
    from backtest import run as runner  # noqa: PLC0415 - the runner's own wiring helpers

    if a.tickers < 1 or (a.sessions is not None and a.sessions < 1):
        raise ValueError("--tickers and --sessions must be at least 1")
    cfg, run = setup(a.overlay)
    cal = calendar()
    t0 = time.perf_counter()
    data, divs, _ = build(a.tickers, a.seed, cal)
    feed = Feed(data)
    strategy = runner.build_strategy(run)
    start = runner.run_start(cfg, None, data.index, strategy, cal)
    sessions = clock.sessions(cal, feed, start, None, compat=cfg["engine"]["compat"])
    print(f"world: {len(data.series)} tickers, {len(data.index)} index rows, {sum(map(len, divs.by_date.values()))} dividends, "
          f"built in {time.perf_counter() - t0:.1f}s; run {sessions[0]} .. {sessions[-1]} = {len(sessions)} sessions", flush=True)
    account, _ = config.load_account(cfg)
    broker = Broker(config.carry_over_days(cfg), runner.execution_models(cfg, run), account.liquidity_adv_days)
    ledger = SimLedger(cfg["capital"]["inr"], paise=cfg["ledger"]["paise"])
    kw = {"delist_grace": cfg["ledger"]["delistGraceSessions"], "haircut": cfg["ledger"]["writeOffShare"], "account": account,
          "charges": risk_facts.Charges(run.costs), "restart_after": config.restart_after(cfg)}
    warm, timed = [], sessions
    if a.start_at:
        k = bisect.bisect_left(sessions, a.start_at)
        warm, timed = sessions[:k], sessions[k:]
    if a.sessions:
        timed = timed[:a.sessions]
    if not timed:
        raise ValueError(f"no session on or after --start-at {a.start_at}: the last one is {sessions[-1]}")
    if warm:
        t0 = time.perf_counter()
        loop.run(feed, strategy, broker, ledger, warm, divs, surv_proxy.no_surveillance, cal, **kw)
        print(f"warm-up: {len(warm)} sessions in {time.perf_counter() - t0:.1f}s", flush=True)
    prof = cProfile.Profile() if a.profile or a.dump else None
    t0 = time.perf_counter()
    if prof:
        prof.enable()
    r = loop.run(feed, strategy, broker, ledger, timed, divs, surv_proxy.no_surveillance, cal, **kw)
    if prof:
        prof.disable()
    wall = time.perf_counter() - t0
    print(f"timed: {len(timed)} sessions {timed[0]} .. {timed[-1]} in {wall:.1f}s = {1000 * wall / len(timed):.1f} ms/session; "
          f"{len(r.fills)} fills, final NAV {r.nav.nav.iloc[-1]:.2f}; digest {digest(r)}", flush=True)
    print(holding(r, sessions), flush=True)
    if prof and a.dump:
        prof.dump_stats(a.dump)
    if prof and a.profile:
        for key in ("cumulative", "tottime"):
            out = io.StringIO()
            pstats.Stats(prof, stream=out).sort_stats(key).print_stats(a.profile)
            print(out.getvalue())
    return cli.OK


if __name__ == "__main__":
    raise SystemExit(main())
