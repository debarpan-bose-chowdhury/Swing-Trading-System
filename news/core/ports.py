"""What the core needs from outside: a source of published lines."""

from typing import Protocol

from news.core.models import Claim, Item


class Source(Protocol):
    """Asks one place what was published about claim's company in the days judge() reads. Raises when it can't be asked or
    answers in a shape it never had; an empty list means it was asked and had nothing."""

    def __call__(self, claim: Claim) -> list[Item]: ...
