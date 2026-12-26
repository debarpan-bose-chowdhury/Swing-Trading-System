"""Ranking and weighting blocks (design S4: ranking belongs to the strategy, the SDK gives the blocks).

top_n ranks each group's scores (best first, ties by ticker) and picks what to hold: the best n, or, with a reserve (keep_rank), a
held stock keeps its place while it ranks within keep_rank and the free places go to the best stocks not held. equal_weight and
group_weights turn the picks into Targets."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

import pandas as pd

from strategy_sdk.core.types import Ranked, RankRow, Target, Targets, Universe


def top_n(scores: pd.Series, universe: Universe, n: int | Mapping[str, int], keep_rank: int | Mapping[str, int] | None = None,
          held: Iterable[str] = ()) -> Ranked:
    """Rank every scored stock within its universe group and mark it new, kept or out, with the reason.

    n: how many to hold per group (one number for every group, or per group; a group not named holds 0). keep_rank: the reserve
    a held stock may stay in (at least n; a group the mapping leaves out keeps only its top n); None keeps only the top n. Scores
    must be finite and every scored stock in the universe. A held stock that was not scored gets no row: the exits section decides
    what happens to it."""
    _check_scores(scores, universe)
    held = set(held)
    rows: list[RankRow] = []
    frame = pd.DataFrame({"ticker": scores.index.astype(str), "score": scores.to_numpy(dtype=float)})
    frame["group"] = frame.ticker.map(universe.members)
    for group, part in sorted(frame.groupby("group", sort=False), key=lambda kv: kv[0]):
        want = _per_group(n, group, "n")
        keep = None if keep_rank is None else _per_group(keep_rank, group, "keep_rank", default=want)
        if keep is not None and keep < want:
            raise ValueError(f"top_n: keep_rank {keep} is below n {want} in {group}")
        ordered = part.sort_values(["score", "ticker"], ascending=[False, True]).reset_index(drop=True)
        reach = keep if keep is not None else want
        kept = [t for i, t in enumerate(ordered.ticker) if t in held and i < reach]
        free = max(0, want - len(kept))
        new = [t for t in ordered.ticker if t not in held][:free]
        picked_new, picked_kept = set(new), set(kept)
        for i, (t, s) in enumerate(zip(ordered.ticker, ordered.score, strict=True), start=1):
            if t in picked_kept:
                status, reason = "kept", f"held, rank {i} within {reach}"
            elif t in picked_new:
                status, reason = "new", f"rank {i}, {want} to hold"
            elif t in held:
                status, reason = "out", f"held, rank {i} below {reach}"
            else:
                status, reason = "out", f"rank {i}, places full ({want} to hold)"
            rows.append(RankRow(t, group, float(s), i, status, reason))
    return Ranked(tuple(rows))


def equal_weight(ranked: Ranked, total: float = 1.0, priority: int = 9, stops: Mapping[str, float] | None = None) -> Targets:
    """The picked stocks, `total` shared equally; each target's reason is its rank status (new or kept). stops: the stop for a
    buy, by ticker (the pipeline refuses a buy without one; a held stock's stop also comes from the exits)."""
    picked = ranked.picked()
    _check_total(total)
    if not picked:
        return Targets(())
    w = total / len(picked)
    stops = stops or {}
    return Targets(tuple(Target(r.ticker, r.group, weight=w, reason=r.status, priority=priority, stop=stops.get(r.ticker))
                         for r in picked))


def group_weights(ranked: Ranked, shares: Mapping[str, float], total: float = 1.0, unused: str = "cash", priority: int = 9,
                  stops: Mapping[str, float] | None = None) -> Targets:
    """Each group's share of `total`, split equally among its picks. A group with no picks leaves its share in cash (unused='cash')
    or hands it to the groups that have picks, in proportion (unused='spread'). Shares must be 0 to 1 and add up to at most 1, and
    every group with a pick needs a share above 0 (a pick with nowhere to go is refused, not dropped). stops as in equal_weight."""
    _check_total(total)
    if unused not in ("cash", "spread"):
        raise ValueError(f"group_weights: unused must be cash or spread (got {unused!r})")
    bad = {g: s for g, s in shares.items() if not (isinstance(s, (int, float)) and 0 <= s <= 1)}
    if bad or sum(shares.values()) > 1 + 1e-9:
        raise ValueError(f"group_weights: shares must each be 0 to 1 and add up to at most 1 (got {dict(shares)})")
    by_group: dict[str, list[RankRow]] = {}
    for r in ranked.picked():
        by_group.setdefault(r.group, []).append(r)
    orphans = sorted(g for g in by_group if shares.get(g, 0.0) <= 0)
    if orphans:
        raise ValueError(f"group_weights: picks in groups with no share: {', '.join(orphans)}")
    live = {g: shares[g] for g in by_group}
    scale = 1.0
    if unused == "spread" and live:
        scale = sum(shares.values()) / sum(live.values())  # live shares are all above 0
    out = []
    for g, rows in sorted(by_group.items()):
        w = total * live.get(g, 0.0) * scale / len(rows)
        out += [Target(r.ticker, g, weight=w, reason=r.status, priority=priority, stop=(stops or {}).get(r.ticker)) for r in rows]
    return Targets(tuple(out))


def _check_scores(scores: pd.Series, universe: Universe) -> None:
    if not isinstance(scores, pd.Series):
        raise TypeError(f"scores must be a pandas Series by ticker (got {type(scores).__name__})")
    bad = [str(t) for t, s in scores.items() if not (isinstance(s, (int, float)) and math.isfinite(s))]
    if bad:
        raise ValueError(f"scores must be finite numbers: {', '.join(sorted(bad)[:10])}")
    outside = sorted(set(map(str, scores.index)) - set(universe.members))
    if outside:
        raise ValueError(f"scored stocks not in the universe: {', '.join(outside[:10])}")
    if scores.index.has_duplicates:
        raise ValueError("scores repeat a ticker")


def _per_group(value: int | Mapping[str, int], group: str, what: str, default: int = 0) -> int:
    got = value.get(group, default) if isinstance(value, Mapping) else value
    if not isinstance(got, int) or isinstance(got, bool) or got < 0:
        raise ValueError(f"top_n: {what} must be a whole number from 0 (got {got!r} for {group})")
    return got


def _check_total(total: float) -> None:
    if not (isinstance(total, (int, float)) and 0 <= total <= 1):
        raise ValueError(f"total must be 0 to 1 (got {total!r})")
