"""The store's status for the read API: how fresh each data set is, and why it is behind, telling stale data (final sessions not stored
yet: the daily update fixes it) from history that can't be trusted (no backfill has covered the configured start, or holes in it: only
a backfill fixes it). Both reuse the update's own rules (Calendar.last_final_session, services.history.history_problems).

A view's status is cut at its day: data dates, runs and source refusals as known then. Three things are read as they stand now: the
backfillFrom mark (history lines), the calendar through the end of the view's year (newest_stored["calendar"] may be after the
view's day: NSE publishes a year's holidays ahead) and the run still writing (running)."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

import pandas as pd

from marketdata.core.calendar import IST, Calendar
from marketdata.services.history import BENCHMARK, history_problems, standing_refusals
from marketdata.services.owner import wrong_entries
from marketdata.storage.duckdb_store import Store

DATASETS = ("bars", "caps", "surveillance", "tri", "calendar")
RECENT_GAP_DAYS = 30  # gaps (day-only lists not recovered) reported: those dated this many calendar days before the newest final session


@dataclass
class Status:
    """newest_stored: data set ("bars" = the stock market, "caps", "surveillance", "tri", "calendar", "index <name>") -> its newest
    stored date; newest_final: the newest final session; behind: why not ok, one line each (stale lines start "stale:", history lines
    "history:"); gaps: "<dataset> <day>" for each recent day-only list that could not be recovered; sources: data set -> {order, chosen,
    skipped: source -> why}; chosen: every source order chosen (not the provisional one); last_run: the newest update or backfill
    run's row ({} if none; a maintenance write is not one). stale: the final sessions whose stock bars or benchmark bar are not
    stored (the update fixes them); history: why the stored history can't be trusted (a backfill fixes it). running: the update or
    backfill still writing ({} if none): run_id, started and last_write (UTC); its steps commit one by one, so a reader that needs a
    whole day waits for it. Told by the store, not a PID (a container sees it too); a mark whose last write is older than
    lock.staleAfterHours was left by a run that died and is not shown. It is not a reason the store is behind.
    wrong_entries: the owner's stored actions that can't be right (services.owner), as they stand now, one line each."""

    newest_stored: dict[str, str]
    newest_final: str
    behind: list[str]
    gaps: list[str]
    sources: dict[str, dict]
    chosen: bool
    last_run: dict
    stale: list[str] = field(default_factory=list)
    history: list[str] = field(default_factory=list)
    running: dict = field(default_factory=dict)
    wrong_entries: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.behind


def year_end(day: str) -> str:
    """The last day of day's year: a view keeps calendar entries through it (NSE publishes a year's holidays ahead)."""
    return f"{day[:4]}-12-31"


def newest_final(calendar: Calendar, cfg: dict, now: datetime, cut: str | None) -> str:
    """The newest final session as of now, and on or before cut (a view's day counts as final)."""
    final = calendar.last_final_session(now, cfg["session"]["finalAfterIST"]).isoformat()
    if cut is not None:
        final = min(final, calendar.last_final_session(datetime.combine(date.fromisoformat(cut), time(23, 59), IST)).isoformat())
    return final


def build_status(store: Store, cfg: dict, calendar: Calendar, now: datetime, cut: str | None, index_last: dict[str, str | None]) -> Status:
    """The Status of store as of now, cut at cut (None: the whole store). index_last: index name -> its newest bar on or before cut."""
    final = newest_final(calendar, cfg, now, cut)
    stored = {ds: store.last_session(ds, as_of=year_end(cut) if cut and ds == "calendar" else cut) for ds in DATASETS}
    stored.update({f"index {name}": last for name, last in index_last.items()})
    stale, behind = set(), []
    for what, last in (("stock bars", stored["bars"]), (f"index {BENCHMARK}", index_last.get(BENCHMARK, ""))):
        if last and last < final:
            missing = calendar.sessions_between(last, final)
            stale.update(missing)
            behind.append(f"stale: {what} stored through {last}, the newest final session is {final} ({len(missing)} session(s) missing)")
    history = history_problems(cfg, store, calendar, through=cut)
    if BENCHMARK in index_last and not index_last[BENCHMARK]:
        history.append(f"history: index {BENCHMARK} has no bars; run python -m marketdata backfill")
    refused = standing_refusals(store, through=cut)
    sources = {}
    for dataset, block in cfg["sources"].items():
        entry = {"order": list(block["order"]), "chosen": bool(block.get("chosen"))}
        skipped = {s: refused[s] for s in entry["order"] if s in refused}
        if skipped:
            entry["skipped"] = skipped
        sources[dataset] = entry
    return Status(
        newest_stored={k: v for k, v in stored.items() if v},
        newest_final=final,
        behind=behind + history,
        gaps=_gaps(store, final),
        sources=sources,
        chosen=all(e["chosen"] for e in sources.values()),
        last_run=_last_run(store, cut),
        stale=sorted(stale),
        history=history,
        running=_running(store, cfg, now),
        wrong_entries=[e.text for e in wrong_entries(store)],
    )


def _gaps(store: Store, final: str) -> list[str]:
    since = (date.fromisoformat(final) - timedelta(days=RECENT_GAP_DAYS)).isoformat()
    rows = store.issues(since, kinds=["gap"])
    rows = rows[rows.date <= final]
    return [f"{detail.split(':', 1)[0]} {day}" for detail, day in zip(rows.detail, rows.date, strict=True)]


def _running(store: Store, cfg: dict, now: datetime) -> dict:
    """The run still writing as of now, {} when none or when its last write is older than lock.staleAfterHours (it died)."""
    run = store.running()
    if not run:
        return {}
    last = datetime.fromisoformat(run["last_write"]).replace(tzinfo=UTC)
    return run if now - last <= timedelta(hours=float(cfg["lock"]["staleAfterHours"])) else {}


def _last_run(store: Store, cut: str | None) -> dict:
    runs = store.runs(1 if cut is None else 100_000, kind="run")  # an update or backfill: a maintenance write is never "the last run"
    if cut is not None and len(runs):
        # DuckDB writes a whole-second time without its fraction: ISO8601 reads both shapes in one column
        started = pd.to_datetime(runs.started, format="ISO8601").dt.tz_localize("UTC").dt.tz_convert(IST).dt.strftime("%Y-%m-%d")
        runs = runs[started <= cut]
    if runs.empty:
        return {}
    row = runs.iloc[0].to_dict()
    return {k: (None if pd.isna(v) else v.item() if hasattr(v, "item") else v) for k, v in row.items()}
