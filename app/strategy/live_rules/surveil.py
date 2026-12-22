"""NSE surveillance rules over the lists as app.risk.surveillance.load gives them (live_rules' rules): entry blocks, forced exits and warnings."""


def counts(s: dict) -> dict:
    return {"asm": len(s["asm"]["LT"]) + len(s["asm"]["ST"]), "gsm": len(s["gsm"]), "t2t": len(s["t2t"]), "bands": len(s["bandPct"])}


def band(s: dict | None, t: str) -> float | None:
    return s["bandPct"].get(t) if s else None


def entry_block(s: dict, t: str, cfg: dict) -> bool:
    """New buys are blocked on ASM stage 1+, GSM, trade-for-trade, or a price band at or below blockEntryBandPct."""
    b = band(s, t)
    return (any(s["asm"][term].get(t, 0) >= 1 for term in ("LT", "ST")) or t in s["gsm"] or t in s["t2t"]
            or (b is not None and b <= cfg["surveillance"]["blockEntryBandPct"]))


def exit_flag(s: dict | None, t: str, cfg: dict) -> str | None:
    """'GSM' or 'T2T' when a held name is on a list that forces an exit (per surveillance.exitOn)."""
    if not s:
        return None
    exit_on = cfg["surveillance"]["exitOn"]
    return "GSM" if "GSM" in exit_on and t in s["gsm"] else "T2T" if "T2T" in exit_on and t in s["t2t"] else None


def warn_flags(s: dict | None, t: str, cfg: dict) -> list[str]:
    """Warnings for a held name: ASM, or a price band at or below blockEntryBandPct."""
    if not s:
        return []
    b = band(s, t)
    return ([f"ASM:{t}"] if any(s["asm"][term].get(t, 0) >= 1 for term in ("LT", "ST")) else []) + (
        [f"TIGHT_BAND:{t}"] if b is not None and b <= cfg["surveillance"]["blockEntryBandPct"] else [])
