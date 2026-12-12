"""Per-bucket stock selection for one rebalance date: liquidity, trend, momentum, and the BEAR composite ranking."""

from datetime import date

import pandas as pd

from app.market.common import newest_dated, read_symbols
from app.market.store import Store

BEAR_WINDOWS = {"shortDays": 20, "longDays": 63, "hitDays": 20, "volDays": 20, "ddDays": 63}  # selector.bearScore.windows defaults
BEAR_ROW_BUFFER = 7  # rows kept beyond the longest BEAR window (70 rows with the defaults)
BEAR_OPTIONS = ("windows", "confirmThreshold")  # bearScore keys that are not score weights
CRORE = 1e7


def bear_windows(bear: dict) -> dict:
    """The BEAR score windows in trading days; a missing key keeps its default."""
    return {**BEAR_WINDOWS, **bear.get("windows", {})}


def bear_rows(bear: dict) -> int:
    """Rows of history the BEAR composite needs per ticker: the longest window plus a buffer (70 by default)."""
    return max(bear_windows(bear).values()) + BEAR_ROW_BUFFER


def rows_needed(cfg: dict) -> int:
    """Rows of history to load per ticker: the longest window any strategy, the liquidity check or the BEAR score needs."""
    sel = cfg["selector"]
    strategies = [s for per_bucket in cfg["strategies"].values() for s in per_bucket.values()]
    need = max(max(s["stock_trend_ma"] + 5, s["lookback"] + sel["momentumSkipDays"] + 2) for s in strategies)
    return max(need, bear_rows(sel["bearScore"]), sel["liquidity"]["windowDays"], sel.get("volAdjustDays", 0) + 2) + 5


def split(picks: list[dict], strategy: dict) -> tuple[list[dict], list[dict]]:
    """(selected, reserve): the first top_n picks, and the ones ranked below them that select_bucket returned for selector.keepRank."""
    return picks[:strategy["top_n"]], picks[strategy["top_n"]:]


def bucket_universe(cfg: dict, bucket: str, rebalance: str) -> tuple[str, list[str]]:
    """Symbols of the newest bucket file dated on or before the rebalance date; fails when it is too old."""
    found = newest_dated(cfg["paths"]["upstreamStorage"], bucket, rebalance)
    if not found:
        raise ValueError(f"no {bucket} bucket file on or before {rebalance}")
    day, path = found
    if (date.fromisoformat(rebalance) - date.fromisoformat(day)).days > cfg["selector"]["maxBucketFileAgeDays"]:
        raise ValueError(f"{bucket} bucket file {day} is older than {cfg['selector']['maxBucketFileAgeDays']} days")
    return day, read_symbols(path)


def load_panel(store: Store, symbols: list[str], rebalance: str, rows: int) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """Date-by-ticker AdjClose and traded value (raw Close x Volume), rows up to the rebalance date, no fill.

    The archive tier is read only for tickers whose fresh file is too short. Returns (adj, value, tickers without data).
    """
    adj, value = {}, {}
    for sym in symbols:
        df = store.read_fresh(sym)
        df = df[df.Date <= rebalance]
        if len(df) < rows:
            old = store.read_archive(sym)
            df = pd.concat([old[old.Date <= rebalance], df]).drop_duplicates("Date", keep="last")
        df = df.sort_values("Date").tail(rows)
        if df.empty:
            continue
        idx = pd.DatetimeIndex(df.Date)
        adj[sym] = pd.Series(df.AdjClose.to_numpy(float), index=idx)
        value[sym] = pd.Series((df.Close * df.Volume).to_numpy(float), index=idx)
    return pd.DataFrame(adj).sort_index(), pd.DataFrame(value).sort_index(), len(symbols) - len(adj)


def _bear_order(hist: pd.DataFrame, bear: dict) -> tuple[pd.Series, int]:
    """Composite defensive score per ticker, best first (momentum-confirmed names ahead of the rest), plus the
    number of tickers without the full history (70 rows with the default windows)."""
    w, weights, rows = bear_windows(bear), {k: v for k, v in bear.items() if k not in BEAR_OPTIONS}, bear_rows(bear)
    p = hist.tail(rows)
    if len(p) < rows:
        return pd.Series(dtype=float), len(hist.columns)
    scorable = p.columns[p.notna().all()]
    p = p[scorable]
    last = p.iloc[-1]
    short, long = last / p.iloc[-1 - w["shortDays"]] - 1, last / p.iloc[-1 - w["longDays"]] - 1
    ret = p.pct_change()
    score = (
        weights["mom20"] * short + weights["mom63"] * long + weights["hit20"] * (ret.iloc[-w["hitDays"]:] > 0).mean()
        + weights["vol20"] * ret.iloc[-w["volDays"]:].std(ddof=0) + weights["dd63"] * (last / p.iloc[-1 - w["ddDays"]:].max() - 1)
    )
    confirm = bear.get("confirmThreshold", 0.0)
    frame = pd.DataFrame({"score": score, "tier": ((short > confirm) & (long > confirm)).map({True: 0, False: 1})})
    frame = frame.rename_axis("ticker").reset_index().sort_values(["tier", "score", "ticker"], ascending=[True, False, True])
    return frame.set_index("ticker").score, len(hist.columns) - len(scorable)


def select_bucket(adj: pd.DataFrame, value: pd.DataFrame, rebalance: str, strategy: dict, regime: str, sel: dict) -> tuple[list[dict], dict]:
    """Picks (best first) and exclusion counts for one bucket.

    A ticker needs a row on the rebalance date (no forward-fill), the full trend-MA and momentum history, and the
    liquidity minimum. Candidates have momentum > minMomentum (0) and a price above the trend MA x (1 + trendBuffer; no trend test when
    stock_trend_ma is 0). Momentum ranks them, divided by the daily volatility of the last selector.volAdjustDays sessions when that is
    above 0; in BEAR the composite score ranks them instead unless selector.bearRanking is false.
    Returns max(top_n, selector.keepRank) picks: the ones past top_n are the reserve a held name may keep its place in (selector.split).
    """
    counts = {"noRowOnRebalanceDate": 0, "insufficientHistory": 0, "illiquid": 0}
    top_n, lookback, ma, skip = strategy["top_n"], strategy["lookback"], strategy["stock_trend_ma"], sel["momentumSkipDays"]
    vol_days = sel.get("volAdjustDays", 0)
    if top_n == 0 or adj.empty:
        return [], counts
    day = pd.Timestamp(rebalance)
    has_row = adj.loc[day].notna() if day in adj.index else pd.Series(False, index=adj.columns)
    counts["noRowOnRebalanceDate"] = int((~has_row).sum())
    hist = adj.loc[:, has_row]
    if len(hist) < max(ma + 5, lookback + skip + 2, vol_days + 2):
        counts["insufficientHistory"] = hist.shape[1]
        return [], counts

    # NaN unless the whole window is present; with no trend test a zero that every price is above
    trend = hist.iloc[-ma:].mean(skipna=False) if ma else pd.Series(0.0, index=hist.columns)
    momentum = hist.iloc[-1 - skip] / hist.iloc[-1 - skip - lookback] - 1
    rank_by = momentum
    if vol_days:
        vol = hist.iloc[-1 - vol_days:].pct_change().iloc[1:].std(skipna=False)
        rank_by = momentum / vol.where(vol > 0)
    liq = sel["liquidity"]
    traded = value[hist.columns].tail(liq["windowDays"])
    adv = getattr(traded, liq["statistic"])() / CRORE
    complete = trend.notna() & rank_by.notna() & (traded.notna().sum() >= liq["windowDays"])
    liquid = adv >= liq["minAdvCr"]
    counts["insufficientHistory"] = int((~complete).sum())
    counts["illiquid"] = int((complete & ~liquid).sum())

    price = hist.iloc[-1]
    ok = complete & liquid & (momentum > sel.get("minMomentum", 0.0)) & (price > trend * (1 + sel.get("trendBuffer", 0.0)))
    frame = pd.DataFrame({"momentum": momentum, "price": price, "trendMa": trend, "rankBy": rank_by})[ok]
    if regime == "BEAR" and sel.get("bearRanking", True) and not frame.empty:
        order, unscored = _bear_order(hist[frame.index], sel["bearScore"])
        counts["insufficientHistory"] += unscored
        frame = frame.loc[order.index].assign(score=order)
    else:
        frame = frame.rename_axis("ticker").reset_index().sort_values(["rankBy", "ticker"], ascending=[False, True]).set_index("ticker")
    picks = []
    for rank, (ticker, row) in enumerate(frame.head(max(top_n, sel.get("keepRank", 0))).iterrows(), start=1):
        pick = {"ticker": ticker, "rank": rank, **{k: round(float(row[k]), 6) for k in ("momentum", "price", "trendMa")}}
        if vol_days:
            pick["score"] = round(float(row["rankBy"]), 6)
        if "score" in row:
            pick["score"] = round(float(row["score"]), 6)
        picks.append(pick)
    return picks, counts
