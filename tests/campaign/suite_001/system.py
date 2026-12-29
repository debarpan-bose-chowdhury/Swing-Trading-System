"""Suite 1, the whole system: what holds across layers (the repository's hygiene, the layer rule, the exit-code table)."""

from __future__ import annotations

import subprocess

from tests.campaign.bench import Context, case, check


def _tracked(ctx: Context) -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=ctx.repo, capture_output=True, text=True, check=True).stdout.split()


@case("S1-SYS-001", area="system", angle="security", severity="high", title="No secret or money file is tracked by git",
      expected="git tracks no .env, credentials.env, seed or cash-flow file (CLAUDE.md: they stay out of the public repository)")
def no_secret_files(ctx: Context) -> None:
    bad = [f for f in _tracked(ctx) if f.endswith((".env", "credentials.env")) or f.rsplit("/", 1)[-1] in ("cash_flows.csv", "seed.csv")]
    check(not bad, f"tracked: {bad}", "git rm --cached them and keep them in .gitignore")
