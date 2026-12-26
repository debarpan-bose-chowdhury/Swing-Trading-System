"""What `check` and `status` print, from the read API's Status: one verdict and its exit code, telling stale data (final sessions not
stored yet: run the update) from history not backfilled (only a backfill fixes it), each with the command that fixes it; and the
status page (what is stored, the last run, a run still writing, gaps, the source order still marked unchosen, sources skipped after a refused login and
how to clear them). Reads the store only: no source is loaded or called."""

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from marketdata import config
from marketdata.api import MarketData
from marketdata.errors import FAILED, GATE, OK
from marketdata.read.status import Status

STATES = {OK: "ok", FAILED: "failed", GATE: "behind"}
LABELS = {"bars": "stock bars", "caps": "market caps", "surveillance": "surveillance lists", "tri": "total return", "calendar": "calendar"}
CLEAR = "fix its credentials (ANGEL_* for smartapi), then clear the refusal: python -m marketdata clear-refusal {source}"  # = services.run.CLEAR_HINT


@dataclass
class Health:
    """home: the database folder; status: the store's Status (None: no store there yet, missing says why)."""

    home: Path
    cfg: dict
    status: Status | None
    missing: str = ""


def health(cfg: dict, env: Mapping[str, str], now: datetime) -> Health:
    """The store's Status as of now; no store yet is not an error here. Busy (a writer held it past lock.readerWaitSeconds) is raised."""
    home = config.home(cfg, env)
    try:
        md = MarketData.open(home, cfg, env=env)
    except FileNotFoundError as e:
        return Health(home, cfg, None, str(e))
    with md:
        return Health(home, cfg, md.status(now))


def verdict(h: Health) -> tuple[int, list[str]]:
    """(exit code, lines): 3 with no store, stale data or history not backfilled, or when the last run ended behind; 1 when the last run
    failed or a stored owner entry can't be right (whatever else holds); else 0."""
    st = h.status
    if st is None:
        return GATE, [f"Missing: no market data store in {h.home}: run python -m marketdata backfill --from {h.cfg.get('historyStart')}"]
    lines = []
    for line in st.behind:
        what, _, rest = line.partition(": ")
        if what == "stale":
            lines.append(f"Stale data: {rest}; run python -m marketdata update")
        else:
            lines.append(f"History not backfilled: {rest}")
    run, status = st.last_run.get("run_id"), st.last_run.get("status")
    code = GATE if lines else OK
    if status == "failed":
        error = st.last_run.get("error")
        lines.append(f"Failed: the last run (run {run}) failed{f': {error}' if error else ''}; python -m marketdata update tries again")
        code = FAILED
    elif status == "behind":
        lines.append(f"Behind: the last run (run {run}) ended behind; python -m marketdata update says why")
        code = GATE
    for entry in st.wrong_entries:
        lines.append(f"Wrong entry: {entry}; store the right one with python -m marketdata add-action, which drops it")
        code = FAILED
    if code == OK:
        lines.append(f"ok: stock bars stored through {st.newest_stored.get('bars')}, the newest final session is {st.newest_final}; last run {_run(st)}")
    return code, lines


def _run(st: Status) -> str:
    r = st.last_run
    if not r:
        return "none recorded"
    return f"run {r.get('run_id')} {r.get('status')}, finished {r.get('finished')} UTC"


def _sources(h: Health) -> dict[str, dict]:
    if h.status is not None:
        return h.status.sources
    return {ds: {"order": list(b["order"]), "chosen": bool(b.get("chosen"))} for ds, b in h.cfg["sources"].items()}


def describe(h: Health, code: int, missing_creds: list[str]) -> dict:
    """status --json: the Status (when there is a store) plus home, state (ok, behind, failed, missing), exit_code and which SmartAPI
    credentials are unset (names only, never values)."""
    sources = _sources(h)
    out = {"home": str(h.home), "state": "missing" if h.status is None else STATES[code], "exit_code": code}
    if h.status is None:
        out.update(missing=h.missing, sources=sources, chosen=all(e["chosen"] for e in sources.values()))
    else:
        out.update(dataclasses.asdict(h.status))
    out["credentials"] = {"smartapi": "set" if not missing_creds else "not all set", "unset": missing_creds}
    return out


def status_lines(h: Health, verdict_lines: list[str], creds_line: str) -> list[str]:
    """The status page as text."""
    st, sources = h.status, _sources(h)
    out = [f"Market data store: {h.home}" + ("" if st else " (none yet)"), "", *verdict_lines, ""]
    if st is not None:
        out.append(f"Newest final session: {st.newest_final}")
        out.append("Stored through:")
        names = sorted(st.newest_stored, key=lambda k: (k not in LABELS, list(LABELS).index(k) if k in LABELS else 0, k))
        out += [f"  {LABELS.get(k, k):<22}{st.newest_stored[k]}" for k in names]
        out.append(f"Last run: {_run(st)}")
        if st.running:
            r = st.running
            out.append(f"An update or backfill is writing: run {r['run_id']}, started {r['started']} UTC, last write {r['last_write']} UTC"
                       " (its steps store one by one)")  # fmt: skip
        if st.gaps:
            out.append("Gaps (lists NSE serves for the day only; the last known list stays in use): " + ", ".join(st.gaps))
        out.append("")
    unchosen = not all(e["chosen"] for e in sources.values())
    out.append("Sources, in the order each data set asks them" + (
        " (an order not yet chosen is a placeholder until python -m marketdata verify has measured it):" if unchosen else ":"))  # fmt: skip
    skipped: dict[str, str] = {}
    for dataset, entry in sources.items():
        skips = entry.get("skipped") or {}
        skipped.update(skips)
        note = f"  [skipped: {', '.join(skips)}]" if skips else ""
        out.append(f"  {dataset}: {', '.join(entry['order'])}  (chosen: {str(entry['chosen']).lower()}){note}")
    for source, detail in skipped.items():
        out.append(f"{source} skipped by every run: {detail}; {CLEAR.format(source=source)}")
    out.append(creds_line)
    return out
