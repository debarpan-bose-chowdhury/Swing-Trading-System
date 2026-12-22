"""NSE surveillance lists as app.risk.surveillance.load gives them: counts for the live stage's report, and live_rules' warnings on a
held name. Entry blocks and forced exits are the risk manager's (account.json surveillance)."""


def counts(s: dict) -> dict:
    return {"asm": len(s["asm"]["LT"]) + len(s["asm"]["ST"]), "gsm": len(s["gsm"]), "t2t": len(s["t2t"]), "bands": len(s["bandPct"])}


def band(s: dict | None, t: str) -> float | None:
    return s["bandPct"].get(t) if s else None


def warn_flags(s: dict | None, t: str) -> list[str]:
    """Warnings for a held name: ASM stage 1 or more."""
    if not s:
        return []
    return [f"ASM:{t}"] if any(s["asm"][term].get(t, 0) >= 1 for term in ("LT", "ST")) else []
