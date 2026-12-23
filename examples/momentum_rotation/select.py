"""Stock selection inside each size group on a rebalance day: the data and liquidity gates (the universe), the score (momentum, or
momentum per unit of volatility, or the defensive composite in a bear market) and the order and picks (the rank), with the reserve
that lets a held stock keep its place while it still ranks near the top."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

CRORE = 1e7
BEAR_ROW_BUFFER = 7  # rows kept beyond the longest bear-score window


@dataclass
class Gates:
    """One group's window and what passed: hist is the adjusted closes of the stocks with a row on the day, frame the momentum,
    price, trend average and ranking value of every stock with full history, liquid the ones trading enough."""

    hist: pd.DataFrame
    frame: pd.DataFrame
    has_row: pd.Series
    complete: pd.Series
    liquid: pd.Series
    short: bool  # the window is shorter than the strategy needs: nothing in the group is eligible


def window(ctx, tickers: list[str], rows: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The group's last `rows` sessions of adjusted closes (days on which none of them traded dropped) and traded value."""
    cols = sorted(tickers)
    adj = ctx.prices("adj_close", cols, days=rows).dropna(how="all")
    value = ctx.prices("value", cols, days=rows).loc[adj.index]
    return adj, value


def gates(adj: pd.DataFrame, value: pd.DataFrame, day: str, lookback: int, trend_ma: int, skip: int, vol_days: int,
          liq_days: int, statistic: str, min_adv_cr: float) -> Gates:
    """A stock needs a row on the day, the full trend and momentum history, and a median (or mean) traded value of at least
    min_adv_cr crore over the last liq_days sessions."""
    has_row = adj.loc[day].notna() if day in adj.index else pd.Series(False, index=adj.columns)
    hist = adj.loc[:, has_row]
    empty = pd.Series(False, index=hist.columns)
    if len(hist) < max(trend_ma + 5, lookback + skip + 2, vol_days + 2):
        return Gates(hist, pd.DataFrame(index=hist.columns[:0]), has_row, empty, empty, True)
    trend = hist.iloc[-trend_ma:].mean(skipna=False) if trend_ma else pd.Series(0.0, index=hist.columns)
    momentum = hist.iloc[-1 - skip] / hist.iloc[-1 - skip - lookback] - 1
    rank_by = momentum
    if vol_days:
        vol = hist.iloc[-1 - vol_days:].pct_change().iloc[1:].std(skipna=False)
        rank_by = momentum / vol.where(vol > 0)
    traded = value[hist.columns].tail(liq_days)
    adv = getattr(traded, statistic)() / CRORE
    complete = trend.notna() & np.isfinite(rank_by) & (traded.notna().sum() >= liq_days)  # a zero price is bad data, not a pick
    liquid = adv >= min_adv_cr
    frame = pd.DataFrame({"momentum": momentum, "price": hist.iloc[-1], "trendMa": trend, "rankBy": rank_by, "adv": adv})
    return Gates(hist, frame, has_row, complete, liquid, False)


def bear_rows(windows: dict) -> int:
    return max(windows.values()) + BEAR_ROW_BUFFER


def bear_scores(hist: pd.DataFrame, tickers: list[str], weights: dict, windows: dict, confirm: float) -> tuple[pd.Series, pd.Series]:
    """The defensive composite score and its tier (0: momentum-confirmed over both windows, 1: not) of each stock with the full
    history the windows need; a stock without it is left out."""
    rows = bear_rows(windows)
    p = hist[tickers].tail(rows)
    if len(p) < rows:
        return pd.Series(dtype=float), pd.Series(dtype=int)
    p = p[p.columns[p.notna().all()]]
    last = p.iloc[-1]
    short, long = last / p.iloc[-1 - windows["short"]] - 1, last / p.iloc[-1 - windows["long"]] - 1
    ret = p.pct_change()
    score = (weights["mom20"] * short + weights["mom63"] * long + weights["hit20"] * (ret.iloc[-windows["hit"]:] > 0).mean()
             + weights["vol20"] * ret.iloc[-windows["vol"]:].std(ddof=0) + weights["dd63"] * (last / p.iloc[-1 - windows["dd"]:].max() - 1))
    tier = ((short > confirm) & (long > confirm)).map({True: 0, False: 1})
    return score, tier


def order_momentum(frame: pd.DataFrame) -> list[str]:
    """Best first by the ranking value, ties by ticker."""
    return list(frame.rename_axis("ticker").reset_index().sort_values(["rankBy", "ticker"], ascending=[False, True]).ticker)


def order_bear(score: pd.Series, tier: pd.Series) -> list[str]:
    """Momentum-confirmed stocks first, then by score, ties by ticker."""
    order = pd.DataFrame({"score": score, "tier": tier}).rename_axis("ticker").reset_index()
    return list(order.sort_values(["tier", "score", "ticker"], ascending=[True, False, True]).ticker)


def keep_held(picks: dict[str, list[str]], top_n: dict[str, int], held: set[str]) -> dict[str, list[str]]:
    """picks: each group's ranked picks, best first (its top_n, then the reserve). With a reserve in any group, a held stock keeps
    its place while it ranks among the picks and the free places go to the best stocks not held, up to top_n; without one, the
    first top_n of each group. Returns each group's chosen stocks in rank order."""
    if not any(len(p) > top_n[g] for g, p in picks.items()):
        return {g: p[:top_n[g]] for g, p in picks.items()}
    out = {}
    for g, ranked in picks.items():
        kept = [t for t in ranked if t in held]
        new = [t for t in ranked if t not in held][:max(0, top_n[g] - len(kept))]
        chosen = set(kept + new)
        out[g] = [t for t in ranked if t in chosen]
    return out
