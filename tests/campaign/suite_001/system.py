"""Suite 1, the whole system: what holds across layers (the repository's hygiene, the layer rule, the exit-code table)."""

from __future__ import annotations

import shutil
import subprocess

from tests.campaign.bench import Context, Skip, case, check

MONEY_FILES = ("cash_flows.csv", "seed_positions.csv")  # portfolio/config.py IN_HOME: the seed and cash-flow files of PORTFOLIO_HOME
RECORDS = (".sqlite", ".duckdb")  # the portfolio, risk and market data records


def _tracked(ctx: Context) -> list[str]:
    """Every file git tracks (Skip when git is not on this PC's PATH: GitHub Desktop's own git often is not)."""
    if shutil.which("git") is None:
        raise Skip("git is not on PATH")
    r = subprocess.run(["git", "ls-files"], cwd=ctx.repo, capture_output=True, text=True, encoding="utf-8", check=False)
    if r.returncode != 0:
        raise Skip(f"git ls-files exited {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout.splitlines()


@case("S1-SYS-001", area="system", angle="security", severity="high", title="No secret or money file is tracked by git",
      expected="git tracks no .env, credentials.env, seed or cash-flow file and no SQLite or DuckDB record (CLAUDE.md: they stay out of "
               "the public repository)")
def no_secret_files(ctx: Context) -> None:
    bad = [f for f in _tracked(ctx) if f.endswith((".env", *RECORDS)) or f.rsplit("/", 1)[-1] in MONEY_FILES]
    check(not bad, f"tracked: {bad}", "git rm --cached them and keep them in .gitignore")
