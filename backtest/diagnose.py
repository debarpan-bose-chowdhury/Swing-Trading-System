"""Where a run made and lost money: every closed lot with its entry and exit reason, the costs it paid, and what the price did after a
stop; plus the NAV split by regime and ladder rung. Reads a finished replay.Result; changes nothing.

trades(): one row per FIFO (buy lot, sell) piece, the same matching as backtest.tax.lots, with:
  gross = (sell price - buy price) x qty, at the fill prices (slippage already inside them)
  slip  = the slippage part of those prices (what a fill at the plain Open would have saved)
  charges = brokerage, STT, stamp, exchange, SEBI, GST and DP, allocated per share
  net = gross - charges; after21 / after63 = the stock's adjusted return over the 21 / 63 sessions after the sale
Positions still open on the last day are marked at that day's close with exit reason OPEN.
"""

from collections import defaultdict, deque

import numpy as np
import pandas as pd

from app.analyst import costs

HOLD_BANDS = [(0, 5, "<1w"), (5, 21, "1w-1m"), (21, 63, "1-3m"), (63, 252, "3-12m"), (252, 10**6, ">1y")]


def _slip_part(c: dict, bucket: str, side: str, price: float) -> float:
    bps = costs.slippage(c, bucket, 1.0)
    return price - price / (1 + bps) if side == "BUY" else price / (1 - bps) - price


def trades(result, data, c: dict) -> pd.DataFrame:
    """Closed and open lot pieces of a run (see the module text)."""
    f = result.fills.copy()
    if f.empty:
        return pd.DataFrame()
    f["reason"] = result.reasons if len(result.reasons) == len(f) else ""
    nav = result.nav.set_index("date")
    days = list(data.index.Date)
    pos = {d: i for i, d in enumerate(days)}
    regime_at = nav.active_regime.to_dict()
    queues: dict[str, deque] = defaultdict(deque)
    out = []

    def piece(t, lot, qty, sell_date, sell_price, sell_cps, sell_slip, reason, bucket):
        buy_price, buy_date, buy_cps, buy_slip, buy_reason = lot[1], lot[2], lot[3], lot[4], lot[5]
        gross = (sell_price - buy_price) * qty
        charges = (buy_cps + sell_cps) * qty
        held = pos.get(sell_date, len(days)) - pos.get(buy_date, 0)
        row = {"ticker": t, "bucket": bucket, "buyDate": buy_date, "buyReason": buy_reason, "entryRegime": regime_at.get(buy_date, ""),
               "sellDate": sell_date, "exitReason": reason, "qty": qty, "buyPrice": buy_price, "sellPrice": sell_price,
               "costBasis": buy_price * qty, "gross": gross, "slip": (buy_slip + sell_slip) * qty, "charges": charges, "net": gross - charges,
               "ret": sell_price / buy_price - 1, "sessions": held, "after21": np.nan, "after63": np.nan}
        if reason not in ("OPEN", "VANISH") and t in data.series:
            adj = data.series[t].set_index("Date").AdjClose
            if sell_date in adj.index:
                i = adj.index.get_loc(sell_date)
                for n in (21, 63):
                    if i + n < len(adj):
                        row[f"after{n}"] = adj.iloc[i + n] / adj.iloc[i] - 1
        out.append(row)

    for r in f.itertuples():
        cps = r.charges / r.qty
        slip = _slip_part(c, r.bucket, r.side, r.price) if r.reason != "VANISH" else 0.0
        if r.side == "BUY":
            queues[r.ticker].append([r.qty, r.price, r.trade_date, cps, slip, r.reason, r.bucket])
            continue
        left, q = r.qty, queues[r.ticker]
        while left > 0 and q:
            lot = q[0]
            take = min(left, lot[0])
            piece(r.ticker, lot, take, r.trade_date, r.price, cps, slip, r.reason, r.bucket)
            lot[0] -= take
            left -= take
            if lot[0] == 0:
                q.popleft()
    end = result.nav.date.iloc[-1]
    for t, q in queues.items():
        for lot in q:
            if lot[0] > 0:
                i = data.cut(t, end)
                close = float(data.series[t].Close.iloc[i - 1]) if i else lot[1]
                piece(t, lot, lot[0], end, close, 0.0, 0.0, "OPEN", lot[6])
    df = pd.DataFrame(out)
    df["holdBand"] = pd.cut(df.sessions, [b[0] for b in HOLD_BANDS] + [HOLD_BANDS[-1][1]], labels=[b[2] for b in HOLD_BANDS], right=False)
    df["sellYear"] = df.sellDate.str[:4]
    return df


def table(df: pd.DataFrame, by: str) -> pd.DataFrame:
    """Count, win rate, rupees (gross, slippage, charges, net), average return and the after-stop move, per value of `by`."""
    g = df.groupby(by, observed=True)
    t = pd.DataFrame({"pieces": g.size(), "winRate": g.apply(lambda x: (x.net > 0).mean(), include_groups=False),
                      "gross": g.gross.sum(), "slip": g.slip.sum(), "charges": g.charges.sum(), "net": g.net.sum(),
                      "avgRet": g.ret.mean(), "medSessions": g.sessions.median(), "after21": g.after21.mean(), "after63": g.after63.mean()})
    return t.round(4)


def by_state(result, data) -> pd.DataFrame:
    """Days, average invested share, and the strategy's and the index's compounded return, per active regime and per ladder rung."""
    nav = result.nav.copy()
    nav["ret"] = nav.nav.pct_change().fillna(0.0)  # flows are none in a backtest, so the NAV change is the return
    nav["bench"] = nav.bench_close.astype(float).pct_change().fillna(0.0)
    nav["invested"] = nav.positions_value / nav.nav
    rows = []
    for col in ("active_regime", "rung"):
        for v, x in nav.groupby(col):
            rows.append({"state": f"{col}={v}", "days": len(x), "invested": round(x.invested.mean(), 3),
                         "strategy": round(float((1 + x.ret).prod() - 1), 4), "index": round(float((1 + x.bench).prod() - 1), 4)})
    return pd.DataFrame(rows)


def reconcile(result, df: pd.DataFrame, capital: float) -> dict:
    """Final NAV less capital against the sum of lot P&L and dividends: the gap is what the accounting cannot explain."""
    dividends = sum(d.get("amountInr", d.get("amount", 0.0)) for d in result.dividends)
    explained = float(df.net.sum()) + dividends
    change = float(result.nav.nav.iloc[-1]) - capital
    return {"navChange": round(change, 2), "lotsNet": round(float(df.net.sum()), 2), "dividends": round(dividends, 2),
            "unexplained": round(change - explained, 2)}


def report(result, data, c: dict, capital: float) -> tuple[pd.DataFrame, str]:
    """The lot table and a plain-text summary of it."""
    df = trades(result, data, c)
    if df.empty:
        return df, "no trades"
    closed = df[df.exitReason != "OPEN"]
    parts = [f"reconcile: {reconcile(result, df, capital)}",
             f"closed pieces {len(closed)}: gross {closed.gross.sum():,.0f}  slippage inside gross {closed.slip.sum():,.0f}  "
             f"charges {closed.charges.sum():,.0f}  net {closed.net.sum():,.0f}  win rate {(closed.net > 0).mean():.1%}  "
             f"avg win {closed[closed.net > 0].ret.mean():.2%}  avg loss {closed[closed.net <= 0].ret.mean():.2%}"]
    for by in ("exitReason", "buyReason", "bucket", "entryRegime", "holdBand", "sellYear"):
        parts.append(f"\nby {by}\n{table(df, by).to_string()}")
    parts.append(f"\nby regime and ladder rung\n{by_state(result, data).to_string(index=False)}")
    return df, "\n".join(parts)
