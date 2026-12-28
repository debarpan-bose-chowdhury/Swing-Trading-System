"""ENGINE_HOME: the Engine's own folder, outside the repository and outside OneDrive (the other layers' *_HOME rule). It holds what
app/data/risk held (signals, the strategies' memory, the shadow and paper portfolios, reports, backups, risk_status.json and the run
lock) and the logs (ENGINE_HOME/logs). There is no default: an unset ENGINE_HOME stops the run naming what to do."""

import os
import re
from collections.abc import Mapping
from pathlib import Path

VARIABLE = "ENGINE_HOME"
LOGS = "logs"
_ONEDRIVE = re.compile(r"onedrive( - .*)?", re.I)
REPO = Path(__file__).resolve().parents[2]


def resolve_home(env: Mapping[str, str] | None = None, repo: Path | None = None) -> Path:
    """ENGINE_HOME from env, resolved; ValueError naming the variable and the path when unset or empty, relative, under OneDrive (a
    path part named OneDrive or "OneDrive - <org>", or under a folder an OneDrive* variable names: a sync client can lock or roll back
    a file mid-write) or inside repo (it is public; default: this repository)."""
    env = os.environ if env is None else env
    text = env.get(VARIABLE, "")
    if not text.strip():
        raise ValueError(f"{VARIABLE} is not set: point it at a folder outside the repository and outside OneDrive, like "
                         f"setx {VARIABLE} C:\\Engine")
    onedrive = f"{VARIABLE} must be outside OneDrive (a sync client can lock or roll back a file mid-write): {text}"
    if any(_ONEDRIVE.fullmatch(part.strip()) for part in re.split(r"[\\/]", text)):
        raise ValueError(onedrive)
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{VARIABLE} must be an absolute path: {text}")
    path = path.resolve()
    synced = [Path(v).expanduser().resolve() for k, v in env.items() if k.lower().startswith("onedrive") and v.strip()]
    if any(path.is_relative_to(s) for s in synced):
        raise ValueError(onedrive)
    repo = REPO if repo is None else Path(repo)
    if path.is_relative_to(repo.resolve()):
        raise ValueError(f"{VARIABLE} must be outside the repository {repo} (it is public): {text}")
    return path
