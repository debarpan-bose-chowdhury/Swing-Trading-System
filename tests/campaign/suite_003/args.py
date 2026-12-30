"""Suite 3, command lines: a wrong word, number or date typed after each command. It must be refused (exit 1) in words that name it, without
a traceback and before anything is written. Every home is an empty folder of the case, so nothing real is near; no case installs or
removes a scheduled task or opens the holdout."""
# ruff: noqa: E501 - a row is one command line

from __future__ import annotations

from tests.campaign.bench import HOMES, SECRET_VARS, Context, case, check

CONFIGS = ("MARKETDATA_CONFIG", "PORTFOLIO_CONFIG", "EVALUATOR_CONFIG")


def refused(prefix: str, area: str, module: str, rows: list[tuple]) -> None:
    """Rows: (the arguments, what the message must name, why it is wrong[, severity])."""
    for n, (args, word, why, *more) in enumerate(rows, 1):
        def fn(ctx: Context, args: tuple = args, word: str = word) -> None:
            homes = {v: str(ctx.scratch / v.removesuffix("_HOME").lower()) for v in HOMES}
            for path in homes.values():
                (ctx.scratch / path).mkdir()
            env = ctx.env(**dict.fromkeys((*SECRET_VARS, *CONFIGS)), **homes, MARKETDATA_CREDENTIALS=str(ctx.scratch / "none.env"))
            got = ctx.run(module, *args, env=env, timeout=120)
            said = got.out + got.err
            check(got.code == 1, f"exit {got.code}: {said[-300:]}", "a wrong command line is exit 1 (2 is busy, 3 is not ready)")
            check("Traceback" not in said, said[-400:], "say what is wrong, no traceback")
            check(word in said, said[-300:], f"name {word}")
            made = [p.name for p in ctx.scratch.rglob("*") if p.is_file() and p.suffix != ".log"]
            check(not made, f"it wrote {made}", "refuse before anything is written")

        case(f"{prefix}-{n:03d}", area=area, angle="support", title=f"{module} {' '.join(args)}: {why}".replace(" :", ":"),
             expected=f"exit 1, naming {word}, nothing written", severity=(more or ["medium"])[0])(fn)


refused("S3-MDA", "marketdata", "marketdata", [
    ((), "command", "no command"),
    (("updat",), "updat", "a misspelt command"),
    (("backfill", "--from", "2026-02-30"), "2026-02-30", "a day that does not exist"),
    (("backfill", "--from", "01-01-2026"), "01-01-2026", "a date typed day first"),
    (("backfill", "--from", "2026-02-01", "--to", "2026-01-01"), "2026-02-01", "an end before the start"),
    (("backfill", "--from", "2099-01-01"), "2099-01-01", "a start in the future"),
    (("verify", "--years", "0"), "--years", "no year"),
    (("verify", "--limit", "2.5"), "--limit", "half a stock"),
    (("verify", "--sources", "nosuch"), "nosuch", "no such source"),
    (("add-action", "AAA", "2026-13-01", "split", "5"), "2026-13-01", "no such month"),
    (("add-action", "AAA", "2026-01-05", "rights", "5"), "rights", "a kind the store does not have"),
    (("add-action", "AAA", "2026-01-05", "split", "five"), "five", "a word for a number"),
    (("clear-refusal", "nosuch"), "nosuch", "no such source"),
    (("schedule",), "--show", "no action named"),
    (("schedule", "--show", "--at", "25:00"), "25:00", "no such time"),
])
refused("S3-PFA", "portfolio", "portfolio", [
    ((), "usage", "no command"),
    (("snyc",), "snyc", "a misspelt command"),
    (("sync", "--forec"), "--forec", "a misspelt option"),
    (("verify", "now"), "now", "a word too many"),
    (("schedule",), "--show", "no action named"),
    (("schedule", "--show", "--at", "4pm"), "4pm", "no 24-hour time"),
])
refused("S3-RKA", "risk", "risk", [
    ((), "usage", "no command"),
    (("acept",), "acept", "a misspelt command"),
    (("show-limits", "--portfolio"), "--portfolio", "an option without its value"),
    (("status", "--jsn"), "--jsn", "a misspelt option"),
    (("check", "all"), "all", "a word too many"),
])
refused("S3-NWA", "news", "news", [
    (("verify", "TCS", "2026-13-01", "2"), "2026-13-01", "no such month"),
    (("verify", "TCS", "05-01-2026", "2"), "05-01-2026", "a date typed day first"),
    (("verify", "TCS", "2026-01-05", "0"), "above 0", "no move"),
    (("verify", "TCS", "2026-01-05", "-2"), "-2", "a negative move"),
    (("verify", "TCS", "2026-01-05", "nan"), "nan", "no number"),
    (("verify", "TCS", "2026-01-05", "half"), "half", "a word for a number"),
    (("verify", "TCS"), "DAY", "no day"),
    (("verify", "", "2026-01-05", "2"), "symbol", "no share"),
])
refused("S3-HLA", "health", "health", [
    (("--only", "marketdat"), "marketdat", "a misspelt layer"),
    (("--interpreter", "other"), "other", "no such choice"),
    (("chek",), "chek", "a misspelt command"),
])
refused("S3-SKA", "strategy", "strategy_sdk", [
    (("check", "nosuch"), "nosuch", "no such strategy"),
    (("check", "../risk"), "../risk", "a path for a name", "high"),
    (("fingerprint", "NoSuch"), "NoSuch", "capitals in a name"),
    (("new", "../escape"), "../escape", "a path for a name", "high"),
    (("new", "1st"), "1st", "a name that starts with a number"),
    (("check",), "name", "no name"),
])
refused("S3-HPA", "hpo", "hpo.run", [
    (("tune", "x"), "tune", "no such command"),
    (("--check", "nosuch"), "nosuch", "no such study"),
    (("--check", "../../escape.json"), "escape.json", "a study outside the folder", "high"),
])
refused("S3-BTA", "backtest", "backtest.run", [
    (("--compare", "--workers", "0"), "--workers", "nobody works"),
    (("--check", "--set", "top_n=5"), "top_n=5", "a setting without its group"),
    (("--check", "--set", "costs.sttPc=0"), "sttPc", "a misspelt cost", "high"),
    (("--check", "--set", "evaluation.holdoutDays=1"), "evaluation.holdoutDays", "the holdout is not a setting", "high"),
    (("--check", "--overlay", "nosuch.json"), "nosuch.json", "no such overlay"),
    (("--check", "--overlay", "C:/Windows/win.ini"), "win.ini", "a file outside the allowed folders", "high"),
    (("--compare", "--losses"), "--losses", "an option of a single run"),
])
refused("S3-ENA", "engine", "app", [
    (("runn",), "runn", "a misspelt command"),
    (("run", "--forc"), "--forc", "a misspelt option", "high"),
    (("check", "all"), "all", "a word too many"),
])
