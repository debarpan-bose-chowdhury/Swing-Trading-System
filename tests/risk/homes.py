"""A risk home for the store and command tests: the schema example as account.json, with its two values files, in a folder
outside the repository."""

import json
from pathlib import Path

from tests.risk.factory import EXAMPLE

VALUES = {"values/live_rules.json": {"stopAtrMult": 2.0}, "values/simple.json": {"lookbackDays": 252}}


def make_home(root: Path, account: dict | None = None, bom: bool = False) -> Path:
    """root/home holding account.json (the example unless given) and the example's values files; bom writes a UTF-8 BOM first,
    as Windows Notepad may."""
    home = root / "home"
    (home / "values").mkdir(parents=True, exist_ok=True)
    text = json.dumps(EXAMPLE if account is None else account, indent=2)
    (home / "account.json").write_text(("\ufeff" if bom else "") + text, encoding="utf-8")
    for rel, doc in VALUES.items():
        (home / rel).write_text(json.dumps(doc), encoding="utf-8")
    return home


def make_strategies(root: Path, names: tuple[str, ...] = ("live_rules", "simple")) -> Path:
    """root/strategies, a STRATEGY_HOME with a folder per named strategy (risk accept only fingerprints the files)."""
    home = root / "strategies"
    for name in names:
        (home / name).mkdir(parents=True, exist_ok=True)
        (home / name / "strategy.py").write_text(f"# {name}\n", encoding="utf-8")
    return home


def edit_account(home: Path, **changes: object) -> None:
    """Rewrites home's account.json with top-level keys replaced."""
    doc = json.loads((home / "account.json").read_text(encoding="utf-8-sig"))
    doc.update(changes)
    (home / "account.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
