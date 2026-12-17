"""Per-bucket stock selection for one rebalance date: the universe, the price panel, the data/liquidity/trend gate, then the
regime's ranker (app.analyst.rankers) orders the eligible names."""

from datetime import date

import pandas as pd

from app.analyst import rankers
from app.shared import market
from app.shared.market import MarketData

CRORE = 1e7


def rows_needed(cfg: dict) -> int:
    """Rows of history to load per ticker: the longest window any strategy, the liquidity check or the BEAR score needs."""
    sel = cfg["selector"]
    strategies = [s for per_bucket in cfg["strategies"].values() for s in per_bucket.values()]
    need = max(max(s["stock_trend_ma"] + 5, s["lookback"] + sel["momentumSkipDays"] + 2) for s in strategies)
    return max(need, rankers.bear_rows(sel["bearScore"]), sel["liquidity"]["windowDays"], sel.get("volAdjustDays", 0) + 2) + 5


def bucket_universe(md: MarketData, cfg: dict, rules: dict, bucket: str, rebalance: str) -> tuple[str, list[str]]:
    """(the caps' day, symbols) of the bucket in the live cap buckets on the rebalance date (rules: the metadata config's filter block),
    from the newest market-cap snapshot on or before it; fails when the rules have no such bucket, or the snapshot is missing or too
    old."""
    if bucket not in {b["name"] for b in rules["capBuckets"]}:
        raise ValueError(f"no {bucket} bucket in the metadata config's filter.capBuckets")
    day = market.caps_date(md, rebalance)
    if day is None:
        raise ValueError(f"no market caps on or before {rebalance}")
    if (date.fromisoformat(rebalance) - date.fromisoformat(day)).days > cfg["selector"]["maxBucketFileAgeDays"]:
        raise ValueError(f"the market caps of {day} are older than {cfg['selector']['maxBucketFileAgeDays']} days")
    return day, market.bucket_symbols(md, rules, rebalance).get(bucket, [])


def load_panel(md: MarketData, symbols: list[str], rebalance: str, rows: int) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """Date-by-ticker AdjClose and traded value (Close x Volume), each ticker's last `rows` rows up to the rebalance date, no fill,
    adjusted as known on it. Returns (adj, value, tickers without data)."""
    view = md.as_of(rebalance)
    with md.reading():
        adj = view.panel("close", symbols, adjust="total")
        value = view.panel("close", symbols, adjust="raw") * view.panel("volume", symbols, adjust="raw")
    kept = adj.notna() & (adj.notna()[::-1].cumsum()[::-1] <= rows)  # each ticker's last `rows` rows
    adj, value = adj.where(kept), value.where(kept)
    with_data = adj.columns[kept.any()]
    days = kept.any(axis=1)
    adj, value = adj.loc[days, with_data], value.loc[days, with_data]
    adj.index = value.index = pd.DatetimeIndex(adj.index)
    adj.columns.name = value.columns.name = None
    return adj, value, len(symbols) - len(with_data)


def select_bucket(adj: pd.DataFrame, value: pd.DataFrame, rebalance: str, strategy: dict, regime: str, sel: dict) -> tuple[list[dict], dict]:
    """Picks (best first) and exclusion counts for one bucket.

    A ticker needs a row on the rebalance date (no forward-fill), the full trend-MA and momentum history, and the
    liquidity minimum. Candidates have momentum > minMomentum (0) and a price above the trend MA x (1 + trendBuffer; no trend test when
    stock_trend_ma is 0). Momentum ranks them, divided by the daily volatility of the last selector.volAdjustDays sessions when that is
    above 0; the regime's ranker (selector.rankers; bearComposite in BEAR by default) may order them otherwise.
    Returns max(top_n, selector.keepRank) picks: the ones past top_n are the reserve (see pick).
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
    frame, unscored = rankers.RANKERS[rankers.ranker_for(regime, sel)](frame, hist, sel)
    counts["insufficientHistory"] += unscored
    picks = []
    for rank, (ticker, row) in enumerate(frame.head(max(top_n, sel.get("keepRank", 0))).iterrows(), start=1):
        p = {"ticker": ticker, "rank": rank, **{k: round(float(row[k]), 6) for k in ("momentum", "price", "trendMa")}}
        if "score" in row:
            p["score"] = round(float(row["score"]), 6)
        picks.append(p)
    return picks, counts


def pick(adj: pd.DataFrame, value: pd.DataFrame, rebalance: str, strategy: dict, regime: str, sel: dict) -> tuple[list[dict], list[dict], dict]:
    """(selected, reserve, exclusion counts) for one bucket: the first top_n picks, and the ones ranked below them that
    selector.keepRank keeps as a reserve a held name may stay in."""
    ranked, counts = select_bucket(adj, value, rebalance, strategy, regime, sel)
    return ranked[:strategy["top_n"]], ranked[strategy["top_n"]:], counts
