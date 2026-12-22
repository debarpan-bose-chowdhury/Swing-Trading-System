"""RISK_HOME and the owner's files in it: account.json and the values files it names, read as they are now (current_files), and
the gate every run passes (require_accepted): the files must be the last version accepted with `python -m risk accept`. Nothing
here writes account.json or a values file."""

import json
from collections.abc import Mapping
from pathlib import Path

from risk.core.account import Account, AccountError, parse_account
from risk.errors import Refused
from risk.store.sqlite import VARIABLE, RiskStore, check_home, files_hash

ACCOUNT = "account.json"
ENCODING = "utf-8-sig"  # the owner edits on Windows: Notepad may save a byte order mark

__all__ = ["ACCOUNT", "NotAccepted", "changed_files", "current_files", "files_hash", "require_accepted", "resolve_home"]


class NotAccepted(Refused):
    """The files are not the last accepted version (changed, broken, or nothing accepted yet): the run stops (exit 1) and the
    live run mails the message."""


def resolve_home(env: Mapping[str, str], repo: Path) -> Path:
    """RISK_HOME from env, resolved; Refused naming the variable and the path when unset or empty, relative, under OneDrive or
    inside the repository."""
    value = env.get(VARIABLE, "")
    if not value.strip():
        raise Refused(f"{VARIABLE} is not set: point it at a folder outside the repository and outside OneDrive")
    return check_home(value, repo, env)


def current_files(home: Path) -> tuple[str, dict[str, str]]:
    """account.json's text and the text of every values file it names (live and paper), by its path in account.json. Raises
    AccountError when account.json does not parse, Refused naming the file when one is missing or unreadable, or a values file
    is not one JSON object."""
    text = _read(Path(home) / ACCOUNT, ACCOUNT)
    account = parse_account(text)
    values = {}
    for ref in (account.live, *account.paper):
        if ref.values not in values:
            values[ref.values] = _values_text(Path(home), ref.values)
    return text, values


def changed_files(accepted_text: str, accepted_values: Mapping[str, str], text: str, values: Mapping[str, str]) -> list[str]:
    """The files that differ between an accepted version and the current files: account.json first, then values paths sorted."""
    changed = [ACCOUNT] if text != accepted_text else []
    return changed + [p for p in sorted(set(values) | set(accepted_values)) if values.get(p) != accepted_values.get(p)]


def require_accepted(home: Path) -> Account:
    """The accepted Account when account.json and its values files are exactly the last accepted version; NotAccepted otherwise
    (nothing accepted yet, a file changed, missing or broken, or a record that does not verify), naming what to do."""
    try:
        text, values = current_files(home)
    except (AccountError, Refused) as exc:
        raise NotAccepted(f"{exc}\nfix the file, then run python -m risk accept") from None
    if not RiskStore.exists(home):
        raise NotAccepted("nothing accepted yet: run python -m risk accept")
    with RiskStore.open(home) as store:
        problems = store.verify()
        if problems:
            raise NotAccepted(f"{store.path} does not verify ({problems[0]}): run python -m risk verify")
        last = store.accepted()
    if last is None:
        raise NotAccepted("nothing accepted yet: run python -m risk accept")
    if last.sha256 != files_hash(text, values):
        names = ", ".join(changed_files(last.account_text, last.values, text, values))
        raise NotAccepted(f"{names} changed since accepted version {last.version_no}: review it, then run python -m risk accept")
    return parse_account(last.account_text)


def _read(path: Path, name: str) -> str:
    try:
        return path.read_text(encoding=ENCODING)
    except FileNotFoundError:
        raise Refused(f"{name}: not found at {path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise Refused(f"{name}: cannot be read ({exc})") from None


def _values_text(home: Path, rel: str) -> str:
    text = _read(home / rel, rel)
    try:
        doc = json.loads(text, object_pairs_hook=_unique, parse_constant=_no_constant)
    except ValueError as exc:
        raise Refused(f"{rel}: not valid JSON ({exc})") from None
    if not isinstance(doc, dict):
        raise Refused(f"{rel}: must be one JSON object")
    return text


def _unique(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    duplicated = sorted({k for k in keys if keys.count(k) > 1})
    if duplicated:
        raise ValueError(f"duplicate key {duplicated[0]!r}")
    return dict(pairs)


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not a number JSON allows")
