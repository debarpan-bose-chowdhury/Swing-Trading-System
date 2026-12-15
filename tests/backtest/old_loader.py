"""The backtest's loader before the market data store (backtest.pit.PitData.load and read_series up to Task 17): Yahoo's adjusted
price files under app/data/market and today's bucket files under app/data/storage. Kept only to prove parity with backtest.data
(test_marketdata_parity); Task 19 freezes its output as a fixture and deletes it with app/market."""

from pathlib import Path

import pandas as pd

from app.market.store import Store
from app.shared.files import newest_dated, read_symbols
from app.shared.market import COLS
from backtest.pit import INDEX_KEY, PitData


def read_series(store: Store, key: str) -> pd.DataFrame:
    """Both storage tiers of one key, fresh winning a duplicate date, ascending by date. Empty frame when the key has no data. An
    empty tier is left out of the concat (as written it made every column object when one tier was empty, which the real app data,
    with both tiers filled, never was)."""
    parts = [df for df in (store.read_archive(key), store.read_fresh(key)) if len(df)]
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLS)
    df = df.dropna(subset=["Close"]).drop_duplicates("Date", keep="last").sort_values("Date")
    return df[COLS].reset_index(drop=True)


def read_universe(storage: Path, buckets: list[str]) -> dict[str, list[str]]:
    """bucket -> symbols of its newest storage file (today's membership)."""
    found = {b: newest_dated(storage, b) for b in buckets}
    return {b: read_symbols(f[1]) if f else [] for b, f in found.items()}


def load(app_data: str | Path, bucket_names: list[str]) -> PitData:
    """PitData.load as it was: every bucket name's stored series and the ^NSEI index."""
    market = Path(app_data) / "market"
    buckets = read_universe(Path(app_data) / "storage", bucket_names)
    eq, idx = Store(market, cutoff=""), Store(market / "indices", cutoff="")
    series = {s: df for b in buckets.values() for s in b if not (df := read_series(eq, s)).empty}
    return PitData(series, read_series(idx, INDEX_KEY), buckets)


def write(app_data: str | Path, frames: dict[str, pd.DataFrame], buckets: dict[str, list[str]], day: str) -> None:
    """The old tree: each ticker's adjusted frame in the price store (^NSEI in the index store), all in the Parquet archive tier (the
    CSV tier's float parsing can move a price by one ulp, which this parity is not about), and one bucket file per bucket."""
    market, storage = Path(app_data) / "market", Path(app_data) / "storage"
    storage.mkdir(parents=True, exist_ok=True)
    eq, idx = Store(market, cutoff="9999-12-31"), Store(market / "indices", cutoff="9999-12-31")
    for t, df in frames.items():
        (idx if t.startswith("^") else eq).rebuild(t.lstrip("^"), df[COLS])
    for b, symbols in buckets.items():
        pd.DataFrame({"Symbol": symbols}).to_csv(storage / f"{b}_{day}.csv", index=False)
