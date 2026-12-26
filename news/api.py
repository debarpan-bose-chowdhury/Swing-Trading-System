"""The one import for callers: verify(Claim(symbol, name, day, k)) asks every source what a price move was and judges the answers."""

import logging
from collections.abc import Mapping

from news.adapters.google import google
from news.adapters.nse import nse
from news.core.judge import judge
from news.core.models import CONFIRMED, Claim, Item, Verdict
from news.core.ports import Source

__all__ = ["CONFIRMED", "SOURCES", "Claim", "Item", "Verdict", "verify"]

log = logging.getLogger(__name__)
SOURCES: Mapping[str, Source] = {"nse": nse, "google": google}


def verify(claim: Claim, sources: Mapping[str, Source] | None = None) -> Verdict:
    """Ask every source about claim and judge what they say. Never raises for a source: one that fails, or answers in a shape it
    never had, is named in the verdict's failed."""
    items, failed = [], []
    for name, ask in (SOURCES if sources is None else sources).items():
        try:
            items += ask(claim)
        except Exception as e:  # noqa: BLE001 - a source's failure of any kind must not stop the caller's run
            log.warning("%s not asked about %s %s: %s: %s", name, claim.symbol, claim.day, type(e).__name__, e)
            failed.append(name)
    return judge(claim, items, failed)
