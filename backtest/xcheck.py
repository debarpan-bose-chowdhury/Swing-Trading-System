"""Independent checks of the judge, written without the strategy's or the risk manager's code (no Strategy SDK strategy, sizer,
stops or drawdown rule).

1. account(): rebuilds the NAV of a finished run from its fills alone (cash, then shares at each day's close) and recomputes every fill's
   charges with a separate implementation of the broker schedule. A gap means the engine's own accounting is wrong.
2. momentum(): a plain weekly momentum portfolio on the same point-in-time universe, prices and charges. No stops, no ladder, no
   regime-dependent parameters. It answers "is there anything to earn in this universe with this data?" and gives a yardstick for
   each layer the real system adds. Positions are held in adjusted shares (AdjClose, from the market data store), so
   dividends are reinvested.
   Its figures are backtest.engine.analyzer.metrics, the run report's own conventions (only the portfolio is independent).

CLI, from the repo root: python -m backtest.xcheck [--start D] [--end D] [--universe pit]
Like a locked run of backtest.run it reads nothing on or after the holdout start (evaluation.holdoutFile) and refuses a later
--start/--end; it has no way to open the holdout.
"""

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from app.report import evaluator
from backtest import config, run
from backtest import data as bt_data
from backtest import errors as cli
from backtest.engine import analyzer
from marketdata.core.calendar import rebalance_dates

# The yardstick's own regime and group shares, fixed here so it stays independent of the strategy under test
YARDSTICK_REGIME = {"persistenceWeeks": 4, "windows": (50, 200, 63)}
YARDSTICK_COMPOSITION = {"LargeCap": 0.5, "MidCap": 0.3, "SmallCap": 0.2}


def yardstick_regime(close: pd.Series) -> pd.DataFrame:
    """The yardstick's own market regime, kept here so it never moves with a strategy's code: each day BULL (above the slow and
    fast averages, positive momentum), TREND (above the slow one), WEAK (above the fast one) or BEAR, Unknown for the first
    max(slow, momentum) + 9 days; read on the weekly rebalance dates, where BEAR becomes active at once and any other regime on its
    persistenceWeeks-th week in a row. Rows: date, raw_regime, active_regime."""
    fast, slow, mom = YARDSTICK_REGIME["windows"]
    up = close.pct_change(mom) > 0.0
    above_slow, above_fast = close > close.rolling(slow).mean(), close > close.rolling(fast).mean()
    raw = pd.Series(np.select([above_slow & above_fast & up, above_slow, above_fast], ["BULL", "TREND", "WEAK"], "BEAR").astype(object),
                    index=close.index)
    raw.iloc[:max(slow, mom) + 9] = "Unknown"
    rows, active, prev, streak = [], "Unknown", None, 0
    for day, r in raw[rebalance_dates(close.index)].items():
        streak, prev = (streak + 1 if r == prev else 1), r
        if r == "BEAR" or streak >= YARDSTICK_REGIME["persistenceWeeks"]:
            active = r
        rows.append((day.date().isoformat(), r, active))
    return pd.DataFrame(rows, columns=["date", "raw_regime", "active_regime"])


def first_known(history: pd.DataFrame, index: pd.DataFrame) -> str:
    """The yardstick's first day: its first weekly row with a known regime. Refused when the index never gives one."""
    known = history[history.active_regime != "Unknown"]
    if known.empty:
        raise run.Refused(f"the index ({len(index)} rows to {index.Date.iloc[-1]}) never gives a known regime: nothing can be picked")
    return str(known.date.iloc[0])


def charges(c: dict, side: str, n: float) -> float:
    """Broker schedule written out again (not portfolio.core.charges): brokerage min(flat, pct) floored, exchange + SEBI + IPFT, GST on
    brokerage and exchange, STT both sides, stamp on buys, DP plus its GST on sells."""
    b = c["brokerage"]
    brokerage = min(b["flatInr"], b["pct"] * n)
    brokerage = max(brokerage, b["minInr"])
    turnover_fees = n * c["nseTxnPct"] + n * c["sebiPct"] + n * c["ipftPct"]
    tax = (brokerage + turnover_fees) * c["gstPct"]
    total = brokerage + turnover_fees + tax + n * c["sttPct"]
    if side == "BUY":
        return total + n * c["stampBuyPct"]
    return total + c["dpSellInr"] + c["dpSellInr"] * c["dpGstPct"]


def account(result, data, c: dict, capital: float) -> dict:
    """Largest daily gap between the run's NAV and one rebuilt from its fills, and the largest charge mismatch per fill."""
    f = result.fills
    by_day = dict(list(f.groupby("trade_date"))) if len(f) else {}
    divs: dict[str, float] = {}
    for d in result.dividends:
        divs[d["date"]] = divs.get(d["date"], 0.0) + d["amountInr"]
    cash, shares, gaps = capital, {}, []
    worst_charge = 0.0
    for row in result.nav.itertuples():
        cash += divs.get(row.date, 0.0)
        for r in (by_day[row.date].itertuples() if row.date in by_day else ()):
            n = r.qty * r.price
            mine = 0.0 if r.charges == 0 and r.side == "SELL" else charges(c, r.side, n)  # a vanish exit carries no charges
            worst_charge = max(worst_charge, abs(mine - r.charges))
            cash += n - r.charges if r.side == "SELL" else -(n + r.charges)
            shares[r.ticker] = shares.get(r.ticker, 0) + (r.qty if r.side == "BUY" else -r.qty)
        value = 0.0
        for t, q in shares.items():
            if q:
                i = data.cut(t, row.date)
                value += q * float(data.series[t].Close.iloc[i - 1])
        gaps.append(abs(cash + value - row.nav))
    return {"maxNavGapInr": round(max(gaps), 2) if gaps else 0.0, "maxChargeGapInr": round(worst_charge, 4), "days": len(gaps)}


@dataclass
class Spec:
    """One plain momentum variant. lookback/skip in sessions; keep = hold a name while it ranks within top_n x keep."""
    name: str
    top_n: int = 10
    lookback: int = 252
    skip: int = 21
    keep: float = 2.0
    trend_ma: int = 0  # 0 = no price-above-MA filter
    regimes: tuple = ()  # () = always invested; else only while the active regime is one of these
    min_adv_cr: float = 10.0
    every: int = 1  # rebalance every n-th weekly date (4 = about monthly)


def momentum(data, history: pd.DataFrame, comp: dict, c: dict, start: str, end: str, capital: float, s: Spec) -> pd.Series:
    """NAV per trading day of the plain momentum portfolio (see the module text). Picks on a weekly rebalance date's close, trades
    at the next session's Open with the bucket's slippage and the full charges."""
    adj, value = data.panels()
    opens = pd.DataFrame({k: pd.Series((df.Open * df.AdjClose / df.Close).to_numpy(float), index=pd.DatetimeIndex(df.Date))
                          for k, df in data.series.items()}).reindex(adj.index)
    last_day = {k: pd.Timestamp(df.Date.iloc[-1]) for k, df in data.series.items()}
    mom = adj.shift(s.skip) / adj.shift(s.skip + s.lookback) - 1
    adv = value.rolling(20, min_periods=20).median() / 1e7
    trend = adj.rolling(s.trend_ma, min_periods=s.trend_ma).mean() if s.trend_ma else None
    bps = c["slippageBpsPerSide"]
    days = adj.index[(adj.index >= start) & (adj.index <= end)]
    weekly = history[(history.date >= start) & (history.date <= end)].reset_index(drop=True)
    reb = {pd.Timestamp(d): r for i, (d, r) in enumerate(zip(weekly.date, weekly.active_regime, strict=True)) if i % s.every == 0}
    cash, held, bucket_of, pending, out = capital, {}, {}, None, {}
    for day in days:
        for t in [t for t in held if last_day[t] < day]:  # the name stopped trading: out at its last close
            cash += held.pop(t) * float(adj[t].loc[:last_day[t]].iloc[-1])
        if pending is not None:  # trade at today's Open
            px = opens.loc[day]
            close_prev = adj.loc[:day].iloc[-2] if len(adj.loc[:day]) > 1 else adj.loc[day]
            mark = {t: (px[t] if np.isfinite(px[t]) else close_prev[t]) for t in held}
            nav_open = cash + sum(q * mark[t] for t, q in held.items())
            for t in [t for t in held if t not in pending]:
                if not np.isfinite(px[t]):
                    continue
                p = px[t] * (1 - bps.get(bucket_of[t], 0) / 1e4)
                n = held.pop(t) * p
                cash += n - charges(c, "SELL", n)
            for t, (b, w) in pending.items():
                if t in held or not np.isfinite(px[t]):
                    continue
                p = px[t] * (1 + bps.get(b, 0) / 1e4)
                n = min(w * nav_open, cash / 1.002)
                if n < 2000:
                    continue
                cash -= n + charges(c, "BUY", n)
                held[t], bucket_of[t] = n / p, b
            pending = None
        if day in reb:
            want = {}
            if not s.regimes or reb[day] in s.regimes:
                for b, members in data.members(day.strftime("%Y-%m-%d")).items():
                    cols = [m for m in members if m in adj.columns]
                    if not cols or not comp.get(b):
                        continue
                    m = mom.loc[day, cols]
                    ok = m.notna() & (adv.loc[day, cols] >= s.min_adv_cr) & adj.loc[day, cols].notna() & (m > 0)
                    if trend is not None:
                        ok &= adj.loc[day, cols] > trend.loc[day, cols]
                    ranked = m[ok].sort_values(ascending=False)
                    keep = [t for t in ranked.index[:int(s.top_n * s.keep)] if t in held]
                    picks = (keep + [t for t in ranked.index if t not in keep])[:s.top_n]
                    for t in picks:
                        want[t] = (b, comp[b] / s.top_n)
            pending = want
        out[day] = cash + sum(q * float(adj.at[day, t]) if np.isfinite(adj.at[day, t]) else q * float(adj[t].loc[:day].dropna().iloc[-1])
                              for t, q in held.items())
    return pd.Series(out)


def stats(nav: pd.Series) -> dict:
    """The headline figures of a NAV series, from analyzer.metrics (the run report's conventions, live.json's evaluator; no
    benchmark, no trades)."""
    live = config.live_settings()
    m = analyzer.metrics(nav, None, live["evaluator"]["riskFreeRatePct"], None, days=evaluator.days_of(live))
    return {k: m[k] for k in ("cagr", "vol", "sharpe", "maxDrawdown")}


SPECS = [
    Spec("12-1 mom, top 10/bucket, hold while top 20"),
    Spec("12-1 mom, top 10, regime BULL/TREND only", regimes=("BULL", "TREND")),
    Spec("6m mom no skip, top 4, no keep band (like the live picks)", top_n=4, lookback=126, skip=0, keep=1.0, trend_ma=150),
    Spec("12-1 mom, top 10, monthly", every=4),
]


def main(argv: list[str] | None = None) -> int:
    p = cli.parser("backtest.xcheck")
    p.add_argument("--start", help="first day (default: the yardstick's first known regime)")
    p.add_argument("--end", help="last day (default: the day before the holdout start; a later end is refused)")
    p.add_argument("--universe", choices=["today", "pit"])
    a = p.parse_args(argv)
    try:
        return _check(a)
    except bt_data.MissingInput as e:  # exit codes as backtest.run's
        print(f"xcheck: {e}", file=sys.stderr)
        return cli.GATE
    except run.Refused as e:
        print(f"xcheck: {e}", file=sys.stderr)
        return cli.FAILED


def check_days(start: str | None, end: str | None) -> None:
    """Refused for a --start or --end that is no day, or a start after the end."""
    for flag, day in (("--start", start), ("--end", end)):
        try:
            ok = day is None or date.fromisoformat(day).isoformat() == day
        except ValueError:
            ok = False
        if not ok:
            raise run.Refused(f"{flag} {day} is not a day (YYYY-MM-DD)")
    if start is not None and end is not None and start > end:
        raise run.Refused(f"--start {start} is after --end {end}")


def _check(a: argparse.Namespace) -> int:
    check_days(a.start, a.end)
    cfg = config.load()
    if a.universe:
        cfg["universe"]["mode"] = a.universe
    md = bt_data.open_market()
    index = run.index_frame(md)
    if index.empty:
        raise bt_data.MissingInput(f"no {bt_data.INDEX_NAME} index in the market data store; run python -m marketdata backfill first")
    # The holdout stays locked here: the start is only peeked (never pinned or recorded) and the data is cut before it, as a locked
    # run of backtest.run is. Holdout results come only from run.py's recorded --open-holdout.
    hstart, _ = run.holdout_of(cfg).peek_start(index.Date.iloc[-1])
    for flag, day in (("--start", a.start), ("--end", a.end)):
        if day is not None and day >= hstart:
            print(f"xcheck: {flag} {day} is on or after the holdout start {hstart}: the holdout is locked (only backtest.run "
                  "--open-holdout opens it)", file=sys.stderr)
            return cli.FAILED
    data = bt_data.load_pit(md, cfg, hstart)  # adjusted as of the day before the holdout start, as a locked run's
    close = pd.Series(data.index.Close.to_numpy(float), index=pd.DatetimeIndex(data.index.Date))
    history = yardstick_regime(close)
    start = a.start or first_known(history, data.index)
    end = a.end or data.index.Date.iloc[-1]
    if len(close.loc[start:end]) < 2:
        raise run.Refused(f"fewer than 2 sessions from {start} to {end}: nothing to measure")
    c, cap = config.run_costs(cfg), cfg["capital"]["inr"]
    rows = {"Nifty 50 (price)": stats(close.loc[start:end])}
    for s in SPECS:
        rows[s.name] = stats(momentum(data, history, YARDSTICK_COMPOSITION, c, start, end, cap, s))
        print(f"{s.name}: {rows[s.name]}", flush=True)
    print(json.dumps(rows, indent=1))
    return cli.OK


if __name__ == "__main__":
    sys.exit(main())
