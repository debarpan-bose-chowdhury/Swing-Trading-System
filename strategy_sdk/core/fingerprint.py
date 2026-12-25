"""A strategy's fingerprint (design S11): sha256 over every file in its folder, so an edited strategy is told apart from the one
risk accept recorded. Paths are relative and in / form, sorted, so the same files give the same fingerprint on Windows and Linux.

Left out: Python's cache folders (__pycache__) and a .git folder (version control's own records, which change on every fetch).
Every other file counts, dot-files and a stray .pyc included: code a strategy reads from any of them is under the lock. A link
or a Windows junction that leads out of the folder is refused: the fingerprint must cover all the code the strategy runs (the
SDK imports a strategy from its .py source only)."""

from __future__ import annotations

import hashlib
from pathlib import Path

SKIPPED_DIRS = frozenset({"__pycache__", ".git"})
CHUNK = 1 << 20


def files(folder: str | Path) -> list[Path]:
    """The files the fingerprint covers, sorted by their relative path."""
    root = Path(folder).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"no strategy folder at {root}")
    out = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if any(part in SKIPPED_DIRS for part in rel.parts):
            continue
        if (p.is_symlink() or _is_junction(p)) and not p.resolve().is_relative_to(root):
            raise ValueError(f"{rel.as_posix()} links outside the strategy folder ({p.resolve()})")
        if p.is_file():
            out.append(p)
    return sorted(out, key=lambda p: p.relative_to(root).as_posix())


def fingerprint(folder: str | Path) -> str:
    """sha256 (hex) over each covered file's relative path and bytes, in order."""
    root = Path(folder).resolve()
    h = hashlib.sha256()
    for p in files(root):
        rel = p.relative_to(root).as_posix().encode("utf-8")
        h.update(len(rel).to_bytes(4, "big") + rel)
        h.update(p.stat().st_size.to_bytes(8, "big"))
        with p.open("rb") as f:
            while chunk := f.read(CHUNK):
                h.update(chunk)
    return h.hexdigest()


def _is_junction(p: Path) -> bool:
    return bool(getattr(p, "is_junction", lambda: False)())
