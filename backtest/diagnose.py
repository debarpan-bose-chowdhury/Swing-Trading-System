"""Where a run made and lost money: every closed lot with its entry and exit reason, the costs it paid, and what the price did after a
stop; plus the NAV split by regime and ladder rung. Reads a finished run (backtest.engine.loop.Result);
changes nothing.

trades(): one row per FIFO (buy lot, sell) piece, the pieces the portfolio cuts (portfolio.api.fifo_pieces, so the loss report and the tax agree), with:
  gross = (sell price - buy price) x qty, at the fill prices (slippage already inside them)
  slip  = the slippage part of those prices (what a fill at the plain Open would have saved, at the bucket's fixed bps)
  charges = brokerage, STT, stamp, exchange, SEBI, GST and DP, allocated per share
  net = gross - charges (= the lot's tax P&L); after21 / after63 = the stock's adjusted return over the 21 / 63 sessions after the sale
A closed piece's bucket is the sell's; reasons come from the run's reasons, row-aligned with its fills.
Positions still open on the last day are marked at that day's close with exit reason OPEN.
"""

import numpy as np
import pandas as pd

from portfolio.api import fifo_pieces
from portfolio.core import charges as charge_model

HOLD_BANDS = [(0, 5, "<1w"), (5, 21, "1w-1m"), (21, 63, "1-3m"), (63, 252, "3-12m"), (252, 10**6, ">1y")]


def _slip_part(c: dict, bucket: str, side: str, price: float) -> float:
    bps = charge_model.slippage(c, bucket, 1.0)
    return price - price / (1 + bps) if side == "BUY" else price / (1 - bps) - price


def trades(result, data, c: dict) -> pd.DataFrame:
    """Closed and open lot pieces of a run (see the module text)."""
    f = result.fills
    if f.empty:
        return pd.DataFrame()
    why = list(result.reasons)
    if len(why) != len(f):
        raise ValueError(f"{len(why)} reasons for {len(f)} fills: the run's reasons must be row-aligned with its fills")
    bucket, side = list(f.bucket), list(f.side)
    slip = [0.0 if w == "VANISH" else _slip_part(c, b, s, p) for w, b, s, p in zip(why, bucket, side, f.price, strict=True)]
    regime_at = dict(zip(result.nav.date, result.nav.active_regime, strict=True))
    pos = {d: i for i, d in enumerate(data.index.Date)}
    pieces = fifo_pieces(f)
    end = result.nav.date.iloc[-1]
    left = f.qty.where(f.side == "BUY", 0).astype(int).to_numpy()  # what is still open of each buy
    np.subtract.at(left, pieces.buy_row.to_numpy(int), pieces.qty.to_numpy(int))
    rows = [dict(ticker=p.ticker, buy_row=p.buy_row, sell_row=p.sell_row, sell_date=p.sell_date, qty=p.qty, buy_price=p.buy_price,
                 sell_price=p.sell_price, charges=(p.buy_cps + p.sell_cps) * p.qty, sell_slip=slip[p.sell_row], reason=why[p.sell_row],
                 bucket=bucket[p.sell_row]) for p in pieces.itertuples()]
    for i in np.flatnonzero(left):
        t = f.ticker.iloc[i]
        n = data.cut(t, end)
        if not n:
            raise ValueError(f"{t} is still held on {end} but has no price row on or before it")
        close = float(data.series[t].Close.iloc[n - 1])
        rows.append(dict(ticker=t, buy_row=i, sell_row=None, sell_date=end, qty=int(left[i]), buy_price=float(f.price.iloc[i]),
                         sell_price=close, charges=float(f.charges.iloc[i] / f.qty.iloc[i]) * int(left[i]), sell_slip=0.0, reason="OPEN",
                         bucket=bucket[i]))
    out = []
    for r in rows:
        b, t = r["buy_row"], r["ticker"]
        buy_date, gross = f.trade_date.iloc[b], (r["sell_price"] - r["buy_price"]) * r["qty"]
        row = {"ticker": t, "bucket": r["bucket"], "buyDate": buy_date, "buyReason": why[b], "entryRegime": regime_at.get(buy_date, ""),
               "sellDate": r["sell_date"], "exitReason": r["reason"], "qty": r["qty"], "buyPrice": r["buy_price"], "sellPrice": r["sell_price"],
               "costBasis": r["buy_price"] * r["qty"], "gross": gross, "slip": (slip[b] + r["sell_slip"]) * r["qty"], "charges": r["charges"],
               "net": gross - r["charges"], "ret": r["sell_price"] / r["buy_price"] - 1,
               "sessions": pos[r["sell_date"]] - pos[buy_date], "after21": np.nan, "after63": np.nan}
        if r["reason"] not in ("OPEN", "VANISH"):
            adj = data.series[t].set_index("Date").AdjClose
            i = adj.index.get_loc(r["sell_date"])
            for n in (21, 63):
                if i + n < len(adj):
                    row[f"after{n}"] = adj.iloc[i + n] / adj.iloc[i] - 1
        out.append(row)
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


def by_state(result) -> pd.DataFrame:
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
    dividends = sum(d["amountInr"] for d in result.dividends)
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
    parts.append(f"\nby regime and ladder rung\n{by_state(result).to_string(index=False)}")
    return df, "\n".join(parts)
