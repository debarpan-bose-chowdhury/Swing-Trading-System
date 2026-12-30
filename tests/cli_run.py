"""Running a command in-process for the CLI contract tests (tests/<suite>/test_cli_contract.py): each module with a
__main__ block, run as `python -m` runs it, so the suite's network guard (tests/netguard.py) covers it."""

import contextlib
import io
import runpy
import sys
import warnings
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


def main_modules(package: str, skip: tuple[str, ...] = ()) -> list[str]:
    """The modules under the repo's folder package that run as a command (they have a __main__ block), except skip. Hidden folders
    such as the package's own .venv are not part of it."""
    names = [
        ".".join(path.relative_to(REPO).with_suffix("").parts)
        for path in sorted((REPO / package).rglob("*.py"))
        if not any(part.startswith(".") for part in path.relative_to(REPO).parts)
        and 'if __name__ == "__main__":' in path.read_text(encoding="utf-8")
    ]
    return [name for name in names if name not in skip]


def run(module: str, *argv: str) -> tuple[int, str, str]:
    """The exit code, stdout and stderr of `python -m module argv...`, run in this process."""
    out, err = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", [module, *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), warnings.catch_warnings():
        warnings.filterwarnings("ignore", "'.*' found in sys.modules", RuntimeWarning)  # the module was imported before: run it again
        try:
            runpy.run_module(module, run_name="__main__")
            code = 0
        except SystemExit as done:
            code = 0 if done.code is None else done.code
            if not isinstance(code, int):  # sys.exit("text"): Python prints the text and exits 1
                err.write(f"{code}\n")
                code = 1
    return code, out.getvalue(), err.getvalue()


def tree(root: Path) -> dict[str, bytes]:
    """Every file under root with its bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}
