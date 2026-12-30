"""Suite 2, the commands: every one CLAUDE.md names exists, and a mistyped option ends with the documented exit code."""

from __future__ import annotations

from tests.campaign.bench import HOMES, SECRET_VARS, Context, case, check

# layer -> (module, the commands CLAUDE.md names)
COMMANDS = {
    "engine": ("app", ("run", "surveillance", "evaluate", "check", "status", "schedule", "health")),
    "marketdata": ("marketdata", ("update", "backfill", "check", "status", "verify", "import-tri", "recheck-actions", "add-action", "schedule",
                                  "clear-refusal")),
    "news": ("news", ("verify", "check")),
    "portfolio": ("portfolio", ("sync", "schedule", "status", "verify", "export", "check", "probe")),
    "risk": ("risk", ("accept", "status", "verify", "check", "show-limits")),
    "sdk": ("strategy_sdk", ("list", "check", "fingerprint", "new")),
    "evaluator": ("evaluator", ("check", "health")),
    "hpo": ("hpo.run", ("--check", "run", "resume", "gate", "report", "seed-ledger")),
    "health": ("health", ("--dry-run", "--ci", "--json", "--only", "check", "serve")),
}
MISTYPED = {"news": "news", "sdk": "strategy_sdk", "evaluator": "evaluator", "health": "health"}  # suite 1 asked the others


def _empty_homes(ctx: Context) -> dict[str, str]:
    """Every home an empty folder of the case, and no secret: a usage question touches none of them."""
    homes = {}
    for var in HOMES:
        (ctx.scratch / var).mkdir()
        homes[var] = str(ctx.scratch / var)
    return ctx.env(**homes, **dict.fromkeys(SECRET_VARS))


for n, (area, (module, names)) in enumerate(COMMANDS.items(), 1):
    def named(ctx: Context, module: str = module, names: tuple[str, ...] = names) -> None:
        r = ctx.run(module, "--help", env=_empty_homes(ctx), timeout=120)
        gone = [x for x in names if x not in r.out]
        check(r.code == 0 and not gone, f"exit {r.code}; not in --help: {gone}; stderr {r.err[-300:]}", "the help lists every documented command")

    case(f"S2-CMD-{n:03d}", area=area, angle="support", title=f"Every {module} command CLAUDE.md names is in its --help",
         expected=f"exit 0 and {', '.join(names)}")(named)

for n, (area, module) in enumerate(MISTYPED.items(), len(COMMANDS) + 1):
    def mistyped(ctx: Context, module: str = module) -> None:
        r = ctx.run(module, "list" if module == "strategy_sdk" else "check", "--chekc", env=_empty_homes(ctx), timeout=120)
        check(r.code == 1 and "--chekc" in r.err and "Traceback" not in r.text, f"exit {r.code}: {r.text[-300:]}",
              "exit 1 (the exit-code table's usage error), naming the option")

    case(f"S2-CMD-{n:03d}", area=area, angle="support", title=f"{module} with a mistyped option exits 1 and names it",
         expected="exit 1, the option named on stderr, no traceback")(mistyped)
