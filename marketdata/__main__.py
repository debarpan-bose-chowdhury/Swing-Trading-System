"""python -m marketdata: see marketdata.cli. A package missing from the environment (no uv sync after a change of
marketdata/uv.lock) is one line naming the cure, exit 1, not the interpreter's traceback."""

import sys

from marketdata.errors import FAILED

try:
    from marketdata.cli import main
except ModuleNotFoundError as missing:
    if (missing.name or "marketdata").split(".")[0] == "marketdata":
        raise  # one of the package's own modules: a bug, not the environment
    print(f"error: {missing.name} is not installed in this Python environment; run: uv sync --project marketdata", file=sys.stderr)
    sys.exit(FAILED)

if __name__ == "__main__":
    sys.exit(main())
