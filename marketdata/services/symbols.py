"""The symbolChanges step: renames the day files can't link, stored as exact symbol links (ADR 0003).

Before about 2011 NSE's day files carry no ISIN, so the ISIN chain (steps.store_instruments) can't see a rename there: the old symbol
would look like a delisting and the new one like a new listing, and the stock's history would restart. The old backtest linked those
renames from NSE's symbol-change file and a manual table (backtest/links.py); this step does the same inside the store. The file comes
from the symbolChanges order (nse_files serves it), the manual map from config symbolMap (a CSV of old,new,date), and
core.links.new_links picks the rows the store lacks; Writer.add_links stores them as exact links (not inferred), so they are judged
like any other: a link between two securities whose ISINs are both known and differ is refused (merge_refused) and never used, and
two instruments it joins are merged. A link whose new symbol another company held before it (both symbols on one day file before
the link's date, or both instruments with bars on one day before it) is refused too (link_conflict).

The update asks for the file once a week (run mark symbolChanges: the day of the last fetch), the backfill on every run; the manual map
is read on every run (a local file). Both run before the stock bars, so a day pass that meets an old symbol already knows its rename.
Running twice adds nothing the second time.
"""

import csv
import io
from datetime import date
from pathlib import Path

import pandas as pd

from marketdata.config import symbol_map
from marketdata.core.links import new_links
from marketdata.services.run import Run, StepFailed

EVERY_DAYS = 7  # the update fetches the symbol-change file when its last fetch is this many days old
MAP_COLS = ("old", "new", "date")


def read_symbol_map(path: Path) -> pd.DataFrame:
    """old, new, date (ISO) from a CSV whose header names old, new and date (any case; other columns, such as a note, are ignored).
    ValueError names the file and the row (its line in the file) that lacks one of them, names one symbol twice or has a date that
    isn't ISO."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:  # Excel's plain "CSV (Comma delimited)" writes the Windows code page
        raise ValueError(f"{path}: not UTF-8 text; in Excel use Save As > CSV UTF-8 (Comma delimited)") from None
    reader = csv.DictReader(io.StringIO(text))
    names = {(c or "").strip().lower(): c for c in reader.fieldnames or []}
    missing = [c for c in MAP_COLS if c not in names]
    if missing:
        raise ValueError(f"{path}: header: lacks {', '.join(missing)} (a symbol map needs old,new,date)")
    rows = []
    for row in reader:
        line = reader.line_num  # it skips empty lines, so counting rows would name another line
        old, new, day = ((row.get(names[c]) or "").strip() for c in MAP_COLS)
        if not (old or new or day):
            continue
        try:
            iso = date.fromisoformat(day).isoformat()
        except ValueError:
            raise ValueError(f"{path}: row {line}: date must be YYYY-MM-DD") from None
        if not old or not new or old == new:
            raise ValueError(f"{path}: row {line}: needs an old and a different new symbol")
        rows.append((old, new, iso))
    return pd.DataFrame(rows, columns=list(MAP_COLS), dtype=object)


def _due(run: Run) -> bool:
    last = run.store.mark("symbolChanges")
    return last is None or (date.fromisoformat(run.today()) - date.fromisoformat(last)).days >= EVERY_DAYS


def symbol_changes_step(run: Run, *, backfill: bool = False) -> None:
    """Store the renames of NSE's symbol-change file (when due: backfill, or a week since the last fetch) and of the manual map as
    exact links dated config historyStart .. the run's newest session. A fetch no source answers fails the step (the next run asks
    again); a fetch answered from a saved copy (the download failed) is a note. The mark moves only on a fetch as of the newest final
    session, so a backfill --to a past day leaves the next update to fetch the later renames."""
    path = symbol_map(run.cfg)
    try:
        manual = read_symbol_map(path) if path is not None else pd.DataFrame(columns=list(MAP_COLS))
    except OSError as e:
        raise StepFailed(f"config symbolMap {path}: can't be read ({type(e).__name__})") from None
    nse, got = pd.DataFrame(columns=list(MAP_COLS)), None
    if run.order.get("symbolChanges") and (backfill or _due(run)):
        got = run.router.fetch("symbolChanges", run.newest)
        if got.data is None:
            if got.source is None and not got.rejections:
                got = None  # no source in the order serves the data set (a test's fake): nothing to fetch
            else:
                with run.write(None, data=False) as w:
                    run.log_rejections(w, got.rejections)
                raise StepFailed("no source gave the symbol-change file")
        else:
            nse = got.data
            run.notes += [n for n in getattr(run.sources.registry[got.source], "notes", []) if n.startswith("symbolChanges")]
    if got is None and manual.empty:
        return
    rows = new_links(run.store.links(), manual, nse, run.cfg["historyStart"], run.newest)
    if got is None and rows.empty:
        return  # the map's links are all stored: no write
    final = run.calendar.last_final_session(run.now, run.cfg["session"]["finalAfterIST"]).isoformat()
    with run.write(None, data=not rows.empty) as w:
        if got is not None:
            run.log_rejections(w, got.rejections)
            if run.newest == final:
                w.set_mark("symbolChanges", run.today())
        if not rows.empty:
            w.add_links(rows)
    if not rows.empty:
        by = rows.source.value_counts().to_dict()
        run.caught.setdefault("symbolChanges", []).append(", ".join(f"{n} {s}" for s, n in sorted(by.items())))
