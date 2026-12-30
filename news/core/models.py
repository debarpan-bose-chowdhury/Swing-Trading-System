"""What goes in and out of a judgement: the move to explain, a published line, and the verdict."""

from dataclasses import dataclass
from datetime import date

CONFIRMED = 0.75  # the confidence two separate publishers give (core.judge)


@dataclass(frozen=True)
class Claim:
    """A move to explain: symbol, company name (None: the symbol is all there is), the day, and k = close before / close (or open) on
    the day, so 2.0 is a halving and 0.5 a doubling."""

    symbol: str
    name: str | None
    day: str
    k: float

    def __post_init__(self):
        try:
            iso = date.fromisoformat(self.day).isoformat() == self.day
        except ValueError:
            iso = False
        if not self.symbol or not iso or not 0 < self.k < float("inf"):
            raise ValueError(f"a claim needs a symbol, an ISO day and a move above 0: {self}")


@dataclass(frozen=True)
class Item:
    """One published line: its day, its text, who published it, and where."""

    day: str
    text: str
    publisher: str
    url: str = ""


@dataclass(frozen=True)
class Verdict:
    """kind: demerger, bonus, split, crash, rally, or None when nothing readable was said; confidence 0 to 1; evidence: the items it
    rests on; failed: the sources that could not be asked, so "nothing found" is told from "not asked"."""

    kind: str | None
    confidence: float
    evidence: tuple[Item, ...] = ()
    failed: tuple[str, ...] = ()

    @property
    def confirmed(self) -> bool:
        return self.confidence >= CONFIRMED

    def line(self) -> str:
        """One line for a log or a mail."""
        out = f"news: {self.kind} ({self.confidence:.2f})" if self.kind else "news: nothing found"
        if self.evidence:
            out += f", {self.evidence[0].publisher} {self.evidence[0].day}: {' '.join(self.evidence[0].text.split())[:120]}"
        return out + (f"; not asked: {', '.join(self.failed)}" if self.failed else "")
