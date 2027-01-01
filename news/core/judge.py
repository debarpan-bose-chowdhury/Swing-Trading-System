"""The rules: headlines and exchange notices about one move in, a verdict with a confidence out.

Each item that names the company and is dated near the move is read for one event kind by its words. A split or bonus whose own ratio
doesn't match the move doesn't count for it. Confidence is 1 - 0.5 ** publishers, the exchange counting as one, so one voice alone
(0.5) confirms nothing (a company can crash in the week it files a notice about a coming demerger) and two (0.75) do. A confirmed
split, bonus or demerger beats "crash": papers call a stock that goes ex-demerger a slump too; so does an unconfirmed one that ties
with it, as market data leaves a large price-only split out when a crash is the verdict.
"""

import re
from collections.abc import Iterable
from datetime import date, timedelta

from news.core.models import CONFIRMED, Claim, Item, Verdict

DAYS_BEFORE, DAYS_AFTER = 7, 4  # calendar days round the move an item may be dated on
RATIO_TOLERANCE = 0.15  # the move holds the day's own change too
FACTS = ("demerger", "bonus", "split")  # what changes the share itself, in the order a tie is settled
WORDS = {
    "demerger": r"\bde-?merge|\bspin-?off|\bspun off|\bhiv(?:e|es|ed|ing) off",
    "bonus": r"\bbonus (?:issue|share|equity)|\bex-?bonus|\b\d+ ?: ?\d+ bonus|\bbonus (?:of|in the ratio)",
    "split": r"\b(?:stock|share)s?[- ]split|\bsub-?division|\bex-?split|\bsplit of (?:equity )?shares|\b(?:reverse split|share consolidation)",
    "crash": r"\bcrash|\bplung|\bplummet|\btank(?:s|ed|ing)?\b|\bslump|\btumbl|\bnosediv|\bdives?\b|\bdived\b|\blower circuit|\bfall|\bfell\b|\bdrops?\b"
             r"|\bdropped\b|\bsinks?\b|\bsank\b|\blos(?:e|es|t)\b|\bdown \d",
    "rally": r"\bsurg|\bsoar|\bjump|\brall(?:y|ies|ied)|\bzoom|\bspik|\bupper circuit|\bris(?:e|es|en|ing)\b|\brose\b|\bgain|\bup \d",
}
READ = {kind: re.compile(words, re.I) for kind, words in WORDS.items()}
# Words too common to tell a company by when they are its first.
COMMON = {"the", "india", "indian", "bank", "state", "national", "new", "great", "united", "general", "first", "global", "bharat", "hindustan", "shree",
          "shri", "sri", "tata", "reliance", "adani", "bajaj", "aditya", "jsw", "godrej", "mahindra", "motilal", "life", "power", "punjab", "union", "central",
          "gujarat", "kerala", "karnataka", "tamil", "south", "oil", "steel", "infra", "max", "star", "sun", "asian", "apollo"}  # fmt: skip
RATIO = re.compile(r"\b(\d{1,3}) ?(?::|-?for-?) ?(\d{1,3})\b")
# A time of day: "10:30 am", "3:30 IST", "09:15".
CLOCK = re.compile(r"\b\d{1,2}:\d{2} ?(?:[ap]\.?m\b\.?|ist\b|hrs\b|hours\b|o'clock\b)|\b0\d:\d{2}\b|\b\d{1,2}:0\d\b", re.I)
SUFFIX = re.compile(r"\b(?:limited|ltd|corporation|corp|company|co|inc|the)\b\.?", re.I)


def window(claim: Claim) -> tuple[date, date]:
    """The first and last day an item about claim may be dated on."""
    day = date.fromisoformat(claim.day)
    return day - timedelta(days=DAYS_BEFORE), day + timedelta(days=DAYS_AFTER)


def search_name(claim: Claim) -> str:
    """The first two words of the company's name, with an "&" between them (its symbol when it has none): what papers call it."""
    words = SUFFIX.sub(" ", claim.name or "").replace("&", " & ").split()
    return " ".join(words[: 3 if words[1:2] == ["&"] else 2]).strip("& ") or claim.symbol


def _pattern(name: str) -> str:
    """name as papers may write it: "&" or "and", with or without the point of "Dr.", either apostrophe."""
    words = [re.escape(w.rstrip(".")) + r"\.?" if w.endswith(".") else re.escape(w) for w in name.split()]
    return r"\s+".join(words).replace("'", "['\u2019]").replace(r"\s+\&\s+", r"(?:\s*&\s*|\s+and\s+)")


def names_company(text: str, claim: Claim) -> bool:
    """Whether text names the company: its symbol, or its name's first two words (the first alone when it is no common word)."""
    name = search_name(claim)
    first = name.split()[0].rstrip(".")
    wanted = [re.escape(claim.symbol), _pattern(name)] + ([re.escape(first)] if len(first) > 2 and first.lower() not in COMMON else [])
    return any(re.search(rf"(?<!\w){w}(?!\w)", text, re.I) for w in wanted)


def ratio_in(text: str, kind: str) -> float | None:
    """The share-count change a text states: 1:5 or 5-for-1 (a bonus a:b gives (a + b) / b), or a face value from Rs 10 to Rs 2."""
    if kind == "split" and (m := re.search(r"from (?:rs\.?|re\.?|₹|inr)? ?(\d+)\S* .{0,40}?to (?:rs\.?|re\.?|₹|inr)? ?(\d+)", text, re.I)):
        a, b = float(m.group(1)), float(m.group(2))
        return a / b if a and b else None
    if not (m := RATIO.search(CLOCK.sub(" ", text))):
        return None
    a, b = float(m.group(1)), float(m.group(2))
    if not a or not b:
        return None
    return (a + b) / b if kind == "bonus" else max(a, b) / min(a, b)


def _both(text: str, move: float) -> bool:
    """Whether text tells a bonus and a split of one day whose ratios together make the move."""
    told = [(m.start(), float(m[1]), float(m[2])) for m in RATIO.finditer(CLOCK.sub(" ", text)) if int(m[1]) and int(m[2])]
    if len(told) != 2:
        return False
    first, second = (told if READ["bonus"].search(text).start() < READ["split"].search(text).start() else told[::-1])
    return abs((first[1] + first[2]) / first[2] * max(second[1:]) / min(second[1:]) / move - 1) <= RATIO_TOLERANCE


def reads_as(item: Item, claim: Claim) -> str | None:
    """The kind of event item says the move was, or None."""
    for kind in FACTS:
        if not READ[kind].search(item.text):
            continue
        said = ratio_in(item.text, kind) if kind != "demerger" else None
        if kind == "bonus" and said and READ["split"].search(item.text) and _both(item.text, claim.k):
            return kind
        move = claim.k if claim.k > 1 or kind == "bonus" else 1 / claim.k  # a consolidation is told the same way round
        return kind if said is None or abs(said / move - 1) <= RATIO_TOLERANCE else None
    kind = "crash" if claim.k > 1 else "rally"
    return kind if READ[kind].search(item.text) else None


def judge(claim: Claim, items: Iterable[Item], failed: Iterable[str] = ()) -> Verdict:
    """The verdict on claim from items (see the module docstring)."""
    (start, end), by = window(claim), {}
    for item in items:
        if start <= date.fromisoformat(item.day) <= end and names_company(item.text, claim) and (kind := reads_as(item, claim)):
            by.setdefault(kind, {}).setdefault(item.publisher, item)
    failed = tuple(failed)
    if not by:
        return Verdict(None, 0.0, (), failed)
    sure = {kind: 1 - 0.5 ** len(said) for kind, said in by.items()}
    facts = [k for k in FACTS if sure.get(k, 0) >= CONFIRMED]
    kind = max(facts or sorted(sure, key=[*FACTS, *sure].index), key=lambda k: (sure[k], k in FACTS))  # of equals, a fact; then FACTS' order
    return Verdict(kind, round(sure[kind], 4), tuple(by[kind].values()), failed)
