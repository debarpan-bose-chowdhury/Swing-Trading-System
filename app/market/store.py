"""Two-tier per-ticker storage: fresh CSV and archive Parquet+zstd. Dates are ISO strings in memory."""

import shutil
from pathlib import Path

import pandas as pd

from app import fileio
from app.fileio import write_bytes_atomic
from app.market.common import COLS, write_csv

KEYS = ["Ticker", "Date"]


def clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df[COLS].drop_duplicates(KEYS, keep="last").sort_values("Date", ignore_index=True)
    return df.astype({"Ticker": str, "Date": str, "Volume": "int64"})


def write_parquet(df: pd.DataFrame, path: Path, compression: str) -> None:
    write_bytes_atomic(path, df.assign(Date=pd.to_datetime(df.Date).dt.date).to_parquet(compression=compression, index=False))


def partition_name(df: pd.DataFrame) -> str:
    return f"Compressed_{df.Date.min()}_{df.Date.max()}.parquet"


class Store:
    """root/fresh/{key}.csv and root/archive/{key}/Compressed_{first}_{last}.parquet; cutoff is an ISO date."""

    def __init__(self, root: str | Path, cutoff: str, compression: str = "zstd"):
        self.root, self.cutoff, self.compression = Path(root), cutoff, compression

    def fresh(self, key: str) -> Path:
        return self.root / "fresh" / f"{key}.csv"

    def archive(self, key: str) -> Path:
        return self.root / "archive" / key

    def read_fresh(self, key: str) -> pd.DataFrame:
        if not self.fresh(key).exists():
            return pd.DataFrame(columns=COLS)
        return pd.read_csv(self.fresh(key), dtype={"Ticker": str, "Date": str}, keep_default_na=False, na_values=[""])

    def read_archive(self, key: str) -> pd.DataFrame:
        files = sorted(self.archive(key).glob("*.parquet"))
        if not files:
            return pd.DataFrame(columns=COLS)
        df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
        return df.assign(Date=df.Date.astype(str))

    def last_date(self, key: str) -> str | None:
        """Newest stored date across both tiers, None if the ticker has no history."""
        df = self.read_fresh(key)
        if df.empty:
            df = self.read_archive(key)
        return None if df.empty else df.Date.max()

    def upsert(self, key: str, rows: pd.DataFrame) -> None:
        """Merge rows into the fresh CSV on (Ticker, Date); incoming rows win."""
        write_csv(clean(pd.concat([self.read_fresh(key), rows[COLS]], ignore_index=True)), self.fresh(key))

    def rebuild(self, key: str, rows: pd.DataFrame) -> None:
        """Replace a ticker's whole history: rows before the cutoff -> one Parquet partition, the rest -> CSV.

        Crash-safe (B-4): the new archive is built beside the old one as `<key>.new`; the old one is renamed to `<key>.old`, the
        new one into place, and only then is `<key>.old` deleted. A failed rename puts `<key>.old` back; what a crash leaves
        is put right by recover. The CSV is replaced last, atomically.
        """
        self.recover(key)
        df = clean(rows)
        old, new = df[df.Date < self.cutoff], df[df.Date >= self.cutoff]
        arch, built, aside = self.archive(key), self._built(key), self._aside(key)
        if not old.empty:
            write_parquet(old, built / partition_name(old), self.compression)
        if arch.exists():
            fileio.replace(arch, aside)
        try:
            if built.exists():
                fileio.replace(built, arch)
        except BaseException:
            if aside.exists() and not arch.exists():
                fileio.replace(aside, arch)
            raise
        write_csv(new, self.fresh(key))
        shutil.rmtree(aside, ignore_errors=True)

    def _built(self, key: str) -> Path:
        return self.root / "archive" / f"{key}.new"

    def _aside(self, key: str) -> Path:
        return self.root / "archive" / f"{key}.old"

    def recover(self, key: str | None = None) -> list[str]:
        """Put right a rebuild that a crash interrupted, for key or for every key; returns the keys it touched.

        A leftover `<key>.old` goes back in place when the archive is missing (the swap had not happened) and is deleted when
        it is not (it had); a leftover `<key>.new` is deleted. Only a run holding the market lock may call it: the market
        stages do at start (app.market.common.prepare), and rebuild does for its key.
        """
        top = self.root / "archive"
        keys = [key] if key else sorted({p.name.rsplit(".", 1)[0] for p in (*top.glob("*.old"), *top.glob("*.new"))})
        touched = []
        for k in keys:
            arch, built, aside = self.archive(k), self._built(k), self._aside(k)
            if not (aside.exists() or built.exists()):
                continue
            if aside.exists():
                if arch.exists():
                    shutil.rmtree(aside)
                else:
                    fileio.replace(aside, arch)
            shutil.rmtree(built, ignore_errors=True)
            touched.append(k)
        return touched

    def archive_aged(self, key: str) -> int:
        """Move fresh rows older than the cutoff to Parquet: write temp, verify, rename, then trim the CSV."""
        fresh = self.read_fresh(key)
        aged = fresh[fresh.Date < self.cutoff]
        if aged.empty:
            return 0
        new = aged[~aged.Date.isin(self.read_archive(key).Date)]  # crash recovery: already archived rows are dropped
        if not new.empty:
            final = self.archive(key) / partition_name(new)
            if final.exists():
                raise FileExistsError(f"archive partition already exists: {final}")
            write_parquet(new, final.with_name(final.name + ".pending"), self.compression)
            pending = final.with_name(final.name + ".pending")
            back = pd.read_parquet(pending).assign(Date=lambda d: d.Date.astype(str))
            if len(back) != len(new) or set(zip(back.Ticker, back.Date, strict=True)) != set(zip(new.Ticker, new.Date, strict=True)):
                pending.unlink()
                raise ValueError(f"archive verification failed for {key}")
            pending.replace(final)
        write_csv(fresh[fresh.Date >= self.cutoff], self.fresh(key))
        return len(aged)
