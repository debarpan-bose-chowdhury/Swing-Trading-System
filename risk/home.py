"""RISK_HOME and the owner's files in it: account.json and the values files it names, read as they are now (current_files), and
the gate every run passes (require_accepted): the files must be the last version accepted with `python -m risk accept`, and what
it hands back (Accepted) is parsed from the accepted texts in the record, so a caller never reads the files again after the check.
Nothing here writes account.json or a values file."""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from risk.core.account import Account, AccountError, parse_account, parse_values
from risk.errors import Refused
from risk.store.sqlite import FILE, VARIABLE, AcceptedVersion, RiskStore, check_home, files_hash

ACCOUNT = "account.json"
ENCODING = "utf-8-sig"  # the owner edits on Windows: Notepad may save a byte order mark

__all__ = ["ACCOUNT", "Accepted", "NotAccepted", "accepted_from", "changed_files", "current_files", "files_hash", "last_accepted",
           "require_accepted", "resolve_home"]


@dataclass(frozen=True)
class Accepted:
    """The accepted version in force, parsed from its texts in the record: the Account, its number (from 1), the sha256 of its
    files (files_hash), when it was accepted (ISO 8601) and each values file as its JSON object, by its path in account.json
    (read-only mapping)."""

    account: Account
    version_no: int
    sha256: str
    accepted_at: str
    values: Mapping[str, dict]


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
    return text, {rel: _values_text(Path(home), rel) for rel in parse_account(text).values_files}


def changed_files(accepted_text: str, accepted_values: Mapping[str, str], text: str, values: Mapping[str, str]) -> list[str]:
    """The files that differ between an accepted version and the current files: account.json first, then values paths sorted."""
    changed = [ACCOUNT] if text != accepted_text else []
    return changed + [p for p in sorted(set(values) | set(accepted_values)) if values.get(p) != accepted_values.get(p)]


def accepted_from(version: AcceptedVersion) -> Accepted:
    """An accepted version's texts parsed: AccountError or ValueError (naming the file) when one no longer parses."""
    values = {path: parse_values(text, path) for path, text in version.values.items()}
    return Accepted(parse_account(version.account_text), version.version_no, version.sha256, version.accepted_at, MappingProxyType(values))


def last_accepted(home: Path) -> Accepted | None:
    """The last accepted version in the record, whatever the files hold now (status and show-limits show what is in force), or
    None when nothing is accepted. Refused when the record cannot be opened."""
    if not RiskStore.exists(home):
        return None
    with RiskStore.open(home) as store:
        last = store.accepted()
    return None if last is None else accepted_from(last)


def require_accepted(home: Path) -> Accepted:
    """The accepted version, parsed from the record's texts, when account.json and its values files are exactly the last
    accepted version; NotAccepted otherwise (nothing accepted yet, a file changed, missing or broken, a record that cannot be
    opened or does not verify), naming what to do. Callers use what this returns and never read the files again."""
    try:
        text, values = current_files(home)
    except (AccountError, Refused) as exc:
        raise NotAccepted(f"{exc}\nfix the file, then run python -m risk accept") from None
    if not RiskStore.exists(home):
        raise NotAccepted("nothing accepted yet: run python -m risk accept")
    try:
        with RiskStore.open(home) as store:
            problems, last = store.verified_accepted()
    except Refused as exc:
        raise NotAccepted(str(exc)) from None
    except sqlite3.Error as exc:  # locked past the busy timeout, or a page that does not read
        raise NotAccepted(f"{Path(home) / FILE}: sqlite cannot read it ({exc}); nothing used: run python -m risk verify") from None
    if problems:
        raise NotAccepted(f"{Path(home) / FILE} does not verify ({problems[0]}): run python -m risk verify")
    if last is None:
        raise NotAccepted("nothing accepted yet: run python -m risk accept")
    if last.sha256 != files_hash(text, values):
        names = ", ".join(changed_files(last.account_text, last.values, text, values))
        raise NotAccepted(f"{names} changed since accepted version {last.version_no}: review it, then run python -m risk accept")
    try:
        return accepted_from(last)
    except ValueError as exc:  # AccountError is one: the accepted texts no longer parse under this code
        raise NotAccepted(f"accepted version {last.version_no} no longer reads ({exc}): fix the file, then run python -m risk accept") from None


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
        parse_values(text, rel)
    except ValueError as exc:
        raise Refused(str(exc)) from None
    return text
