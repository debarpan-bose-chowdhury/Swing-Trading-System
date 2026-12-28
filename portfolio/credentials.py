"""The Angel One secrets the sync logs in with: the environment first, then a credentials file. The portfolio reads market
data only through marketdata.api (ADR 0011), so it keeps this loader of its own; the file it reads is the one the owner keeps
for both modules, so the secrets live in one place: MARKETDATA_CREDENTIALS names it, else marketdata/credentials.env
(git-ignored). The portfolio has no variable of its own for it: a second one could point at a second file.

Lines are NAME=value; only the broker secrets are read, a value that still reads <placeholder> (starts with < and ends with >)
counts as unset, and a set environment variable wins. Values are never logged or shown: an error names the variables only."""

import logging
import os
from collections.abc import Mapping
from pathlib import Path

from portfolio.adapters.angelone import BROKER_SECRETS

log = logging.getLogger("portfolio.credentials")
REPO = Path(__file__).resolve().parents[1]
DEFAULT_FILE = REPO / "marketdata" / "credentials.env"


def unset(value: str | None) -> bool:
    """None, blank, or still a <placeholder>: starts with < and ends with > (a real secret may start with <)."""
    text = (value or "").strip()
    return not text or (text.startswith("<") and text.endswith(">"))


def load_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """env (default os.environ) with the broker secrets it leaves unset filled in from the credentials file."""
    out = dict(os.environ if env is None else env)
    chosen = Path(out.get("MARKETDATA_CREDENTIALS") or DEFAULT_FILE)
    if not chosen.is_file():
        return out
    for number, line in enumerate(chosen.read_text(encoding="utf-8-sig").splitlines(), 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        name, sep, value = (part.strip() for part in text.partition("="))
        if not sep:
            log.warning("credentials file %s line %d skipped: not a NAME=value line", chosen.name, number)
            continue
        if name not in BROKER_SECRETS:
            continue  # the file also holds secrets of other modules
        value = value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"" else value
        if unset(out.get(name)) and not unset(value):
            out[name] = value
    return out


def broker_secrets(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """{name: value} of BROKER_SECRETS; ValueError naming each one missing or still a <placeholder> (values never shown)."""
    found = load_env(env)
    missing = [n for n in BROKER_SECRETS if unset(found.get(n))]
    if missing:
        raise ValueError(f"missing or placeholder secrets: {', '.join(missing)} (set them in the environment or the credentials file "
                         "MARKETDATA_CREDENTIALS names, else marketdata/credentials.env)")
    return {n: found[n].strip() for n in BROKER_SECRETS}
