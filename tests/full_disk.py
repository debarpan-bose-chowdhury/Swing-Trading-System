"""A disk that is full for a backup's copy, for the stores' tests."""

import sqlite3
from types import SimpleNamespace


def full_disk(monkeypatch, module) -> None:
    """Every database module connects to from now on takes one page, so a backup into it fails as on a full disk."""
    def connect(*a, **kw):
        con = sqlite3.connect(*a, **kw)
        con.execute("PRAGMA max_page_count=1")
        return con

    monkeypatch.setattr(module, "sqlite3", SimpleNamespace(**{**vars(sqlite3), "connect": connect}))
