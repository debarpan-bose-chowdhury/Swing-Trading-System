"""The per-stock trail (design S12, 6.13): for every stock a session touched, why it was in or out of the universe, its score, rank,
kept or new, target, order and stop. The SDK fills it; the caller adds the risk manager's verdict and the Engine's daily report renders it.

An entry is plain JSON (text, numbers, booleans), so the signal file can hold it as it is."""

from __future__ import annotations

import math
from collections.abc import Mapping

FIELDS = ("ticker", "group", "universe", "held_qty", "price", "score", "rank", "status", "rank_reason", "exit", "exit_qty",
          "exit_detail", "target_weight", "target_shares", "target_reason", "target_detail", "order_side", "order_qty",
          "order_reason", "skipped", "note", "stop")


class Trail:
    """Collects facts per ticker as the session runs; rows() gives one entry per ticker, sorted, in FIELDS order."""

    def __init__(self) -> None:
        self._rows: dict[str, dict[str, object]] = {}

    def note(self, ticker: str, **facts: object) -> None:
        """Set facts on the ticker's entry (later notes overwrite earlier ones of the same name)."""
        unknown = sorted(set(facts) - set(FIELDS))
        if unknown:
            raise KeyError(f"trail: unknown fields {', '.join(unknown)}")
        row = self._rows.setdefault(ticker, {"ticker": ticker})
        row.update({k: _plain(v) for k, v in facts.items()})

    def group(self, ticker: str) -> str:
        """The group noted for the ticker ('' when none)."""
        return str(self._rows.get(ticker, {}).get("group") or "")

    def __contains__(self, ticker: str) -> bool:
        return ticker in self._rows

    def rows(self) -> tuple[dict, ...]:
        """One plain dict per stock, sorted by ticker: the trail as the signal file and the report keep it (and it pickles)."""
        return tuple({f: r[f] for f in FIELDS if f in r} for _, r in sorted(self._rows.items()))


def _plain(v: object) -> object:
    """Numbers as Python numbers (NaN as None, so the file stays JSON), everything else as given."""
    if v is None or isinstance(v, (str, bool)):
        return v
    if isinstance(v, Mapping):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(v)
    if not math.isfinite(f):
        return None
    return int(f) if isinstance(v, int) or (hasattr(v, "dtype") and v.dtype.kind in "iu") else round(f, 6)
