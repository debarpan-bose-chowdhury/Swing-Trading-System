"""What another layer may ask the Engine (the other layers' api.py rule): where its folder is (home) and how its last runs ended
(status: risk_status.json, one block per stage). Read-only; nothing here starts a run."""

import json
from collections.abc import Mapping
from pathlib import Path

from app.core.home import resolve_home

STATUS_FILE = "risk_status.json"

__all__ = ["STATUS_FILE", "home", "status"]


def home(env: Mapping[str, str] | None = None) -> Path:
    """ENGINE_HOME, resolved and checked (app.core.home.resolve_home): ValueError naming what to fix."""
    return resolve_home(env)


def status(env: Mapping[str, str] | None = None) -> dict:
    """The status file's stages ({} before the first run): each stage's status (ok, partial, failed), runDate, finishedAt and what it
    reported (asOf, ...). ValueError when ENGINE_HOME is not usable or the file does not read as one JSON object."""
    path = home(env) / STATUS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: cannot be read ({exc})") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path}: must be one JSON object")
    return data
