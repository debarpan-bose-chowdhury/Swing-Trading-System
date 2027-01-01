"""Renames from NSE's symbol-change file and the manual map (final review I-3): the file's format as the old backtest read it, the
provider's download, cache and saved copy, the rows the store lacks, and the store across a rename from before the day files carried
ISINs (one instrument, one continuous series), a cross-issuer link refused, a re-run that adds nothing, a seen ISIN rename replacing
the file's link, a retired symbol taken by a new company, a new symbol another company held before the rename (the link refused),
and the manual map."""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from marketdata.api import MarketData
from marketdata.config import load_config
from marketdata.core.calendar import IST, Calendar
from marketdata.core.links import MANUAL_SOURCE, NSE_SOURCE, new_links
from marketdata.core.models import BAR_COLS, Instrument, SourceLimits
from marketdata.errors import SourceError
from marketdata.providers import nse_bhav
from marketdata.providers.nse_files import NseFiles
from marketdata.services.backfill import run_backfill
from marketdata.services.symbols import read_symbol_map
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata import fakes
from tests.marketdata.nse_fakes import UrlSession, at_ist, fixture, http, zipped

URL = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
PARSED = [
    ["BIRLA3M", "3MINDIA", "2004-06-15"],
    ["ACMEOLD", "ACMENEW", "2010-02-02"],
    ["QOLD", "QNEW", "2009-07-21"],
    ["LATEOLD", "LATENEW", "2027-01-05"],
]


# ---------------------------------------------------------------------------------------------------- the file


def test_the_file_is_read_from_the_end_of_each_line_as_the_old_backtest_read_it():
    got = nse_bhav.parse_symbol_changes(fixture("symbolchange.csv"))
    assert list(got.columns) == ["old", "new", "date"]
    # a header line, a name holding commas, quoted fields, a broken line, a self link, a bad symbol and a repeated line
    assert got.values.tolist() == PARSED


def test_a_file_none_of_whose_lines_reads_is_refused():
    for text in (b"", b"SM_NAME,SM_KEY_SYMBOL,SM_NEW_SYMBOL,SM_APPLICABLE_FROM\nAcme,OLD,NEW,2010/02/02\n"):
        with pytest.raises(ValueError, match="no line of the symbol-change file"):
            nse_bhav.parse_symbol_changes(text)


def provider(tmp_path, urls, copies=()):
    session = UrlSession(urls)
    src = NseFiles(http(session), tmp_path / "cache", now=at_ist("2026-12-14 21:00"), calendar=Calendar({}), symbol_change_copies=copies)
    return src, session


def test_the_download_is_cut_at_as_of_and_cached(tmp_path):
    src, session = provider(tmp_path, {URL: zipped("symbolchange.csv", fixture("symbolchange.csv"))})  # zipped or plain, as unzip reads
    got = src.symbol_changes("2026-12-14")
    assert got.values.tolist() == PARSED[:3] and session.calls == [URL] and src.notes == []
    assert (tmp_path / "cache" / "symbolchange.csv").read_bytes() == fixture("symbolchange.csv")
    assert src.symbol_changes("2009-12-31").values.tolist() == [PARSED[0], PARSED[2]]
    assert len(session.calls) == 2  # downloaded on every call: the file grows


def test_a_failed_download_reads_the_cached_copy_then_the_saved_copy(tmp_path):
    saved = tmp_path / "samples" / "symbolchange.csv"
    saved.parent.mkdir()
    saved.write_bytes(b"Acme Ltd,ACMEOLD,ACMENEW,02-FEB-2010\n")
    src, _ = provider(tmp_path, {URL: 503}, copies=[saved])
    assert src.symbol_changes("2026-12-14").values.tolist() == [["ACMEOLD", "ACMENEW", "2010-02-02"]]
    assert len(src.notes) == 1 and str(saved) in src.notes[0] and "the download failed" in src.notes[0]
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "symbolchange.csv").write_bytes(fixture("symbolchange.csv"))
    assert src.symbol_changes("2026-12-14").values.tolist() == PARSED[:3]  # the cached download first
    bad, _ = provider(tmp_path / "other", {URL: b"<html>not the file</html>"})  # a download that doesn't parse, and no copy
    with pytest.raises(SourceError, match="unreadable"):
        bad.symbol_changes("2026-12-14")
    none, _ = provider(tmp_path / "none", {URL: 503})
    with pytest.raises(SourceError):
        none.symbol_changes("2026-12-14")


# ---------------------------------------------------------------------------------------------------- the rows to add


def links(*rows):
    return pd.DataFrame(list(rows), columns=["old", "new", "date", "source", "refused", "inferred"])


def frame(*rows):
    return pd.DataFrame(list(rows), columns=["old", "new", "date"])


def test_new_links_keep_the_maps_rows_first_and_leave_out_what_the_store_has():
    stored = links(
        ("SEEN", "SEENNEW", "2012-03-01", "ISIN", False, False),  # exact: never duplicated
        ("GUESS", "GUESSNEW", "2015-01-05", "ISIN", False, True),  # inferred: the file's exact day is added
        ("NO", "NONEW", "2009-01-01", NSE_SOURCE, True, False),  # refused: never added again
    )
    manual = frame(("MAPPED", "MAPNEW", "2009-05-04"))
    nse = frame(
        ("SEEN", "SEENNEW", "2012-03-02"),
        ("GUESS", "GUESSNEW", "2014-11-03"),
        ("NO", "NONEW", "2009-02-02"),
        ("MAPPED", "OTHER", "2009-05-04"),  # the map names MAPPED: its row wins
        ("TWICE", "TWICENEW", "2009-01-05"),
        ("TWICE", "TWICENEW", "2009-01-07"),  # a pair once, at its latest date
        ("EARLY", "EARLYNEW", "2004-06-15"),  # before the history
        ("LATE", "LATENEW", "2027-01-05"),  # after the newest session
    )
    got = new_links(stored, manual, nse, "2007-09-17", "2026-12-14")
    assert got.values.tolist() == [
        ["MAPPED", "MAPNEW", "2009-05-04", MANUAL_SOURCE],
        ["GUESS", "GUESSNEW", "2014-11-03", NSE_SOURCE],
        ["TWICE", "TWICENEW", "2009-01-07", NSE_SOURCE],
    ]
    again = links(*stored.values.tolist(), *[(*r, False, False) for r in got.values.tolist()])
    assert new_links(again, manual, nse, "2007-09-17", "2026-12-14").empty  # a re-run adds nothing


def test_the_symbol_map_reads_old_new_date_and_names_a_bad_line(tmp_path):
    good = tmp_path / "map.csv"
    good.write_text("Old,New,Date,Note\nABC,XYZ,2009-07-01,renamed\n\n", encoding="utf-8")
    assert read_symbol_map(good).values.tolist() == [["ABC", "XYZ", "2009-07-01"]]
    for text, why in (("Old,New\nA,B\n", "lacks date"), ("old,new,date\nA,B,01-07-2009\n", "row 2: date"), ("old,new,date\nA,A,2009-07-01\n", "row 2: needs")):
        good.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            read_symbol_map(good)
    good.write_bytes("old,new,date,note\nA,B,2009-07-01,caf\xe9\n".encode("cp1252"))  # Excel's plain CSV
    with pytest.raises(ValueError, match="map.csv: not UTF-8 text; in Excel use Save As"):
        read_symbol_map(good)


# ---------------------------------------------------------------------------------------------------- the store, end to end


FIRST, LAST = "2009-06-01", "2009-07-31"
RENAMED = "2009-07-01"  # S03 trades as NEWCO from this day
REUSED = "2009-07-15"  # Early(reuse=True): another company lists as S03 from this day
OTHER_UNTIL = "2009-06-15"  # Early(other=True): another company trades as NEWCO until this day, at OTHER_CLOSE
OTHER_CLOSE = 999.0


def weekdays(start: str, end: str) -> list[str]:
    d, out = date.fromisoformat(start), []
    while d.isoformat() <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(1)
    return out


class Early:
    """A market of 2009, as NSE's day files then were: 12 stocks, no ISIN (or, isins=True, one each), S03 renamed NEWCO on RENAMED,
    with reuse=True a new company listing as S03 on REUSED, and with other=True another company trading as NEWCO until OTHER_UNTIL
    (the new symbol of a rename held before it by someone else). changes: what symbol_changes serves (old, new, date)."""

    name, credentials, whole_market = "nse_files", (), True

    def __init__(self, *, isins: bool = False, reuse: bool = False, other: bool = False):
        self.limits = SourceLimits(calls_per_second=1.0, history_start=FIRST)
        self.isins, self.reuse, self.other = isins, reuse, other
        self.sessions = weekdays(FIRST, LAST)
        self.changes = frame()
        self.calls: list[str] = []

    def symbols(self, day: str) -> list[str]:
        out = [("NEWCO" if n == 3 and day >= RENAMED else f"S{n:02d}") for n in range(12)]
        return out + (["S03"] if self.reuse and day >= REUSED else []) + (["NEWCO"] if self.other and day <= OTHER_UNTIL else [])

    def isin(self, symbol: str) -> str | None:
        n = 3 if symbol == "NEWCO" else int(symbol[1:])
        return f"INE{n:03d}X01019" if self.isins else None

    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        self.calls.append(f"bars {day}")
        i = self.sessions.index(day)
        rows = []
        for s in self.symbols(day):
            n = 50 if s == "S03" and day >= RENAMED else 3 if s == "NEWCO" else int(s[1:])
            c = OTHER_CLOSE if s == "NEWCO" and day < RENAMED else round((100 + 5 * n) * (1 + 0.001 * i), 2)
            prev = None if i == 0 or (s == "S03" and day == REUSED) else round((100 + 5 * n) * (1 + 0.001 * (i - 1)), 2)
            prev = OTHER_CLOSE if s == "NEWCO" and day < RENAMED and i else prev
            rows.append((s, day, c, c * 1.01, c * 0.99, c, prev, 1000 + n, c * (1000 + n), None))
        df = pd.DataFrame(rows, columns=list(BAR_COLS))
        return df if symbols is None else df[df.symbol.isin(symbols)].reset_index(drop=True)

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        return pd.DataFrame(columns=list(BAR_COLS))

    def instruments(self, as_of: str) -> list[Instrument]:
        day = max(d for d in self.sessions if d <= as_of)
        return [Instrument(symbol=s, kind="equity", segment="CM", isin=self.isin(s), series="EQ") for s in self.symbols(day)]

    def symbol_changes(self, as_of: str) -> pd.DataFrame:
        self.calls.append(f"symbol_changes {as_of}")
        return self.changes[self.changes.date <= as_of].reset_index(drop=True)


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["historyStart"], c["indices"], c["tri"] = FIRST, [], []
    return c


def now(day: str = LAST) -> datetime:
    return datetime.fromisoformat(f"{day}T21:00").replace(tzinfo=IST)


def no_sleep(seconds: float) -> None:
    pass


def backfill(cfg, store, src):
    r = run_backfill(cfg, FIRST, LAST, {"nse_files": src}, store, now=now(), env={}, sleep=no_sleep)
    assert r.failed == [] and r.status in ("ok", "behind"), r.summary
    return r


def held(store) -> dict[str, int]:
    """symbol -> how many bars its instrument holds."""
    equity = store.instruments("equity")
    bars = store.bars(None, None, None)
    return {s: int((bars.instrument_id == i).sum()) for s, i in zip(equity.symbol, equity.instrument_id, strict=True)}


def test_without_the_file_a_rename_before_isins_restarts_the_history(tmp_path, cfg):
    store, src = Store.open(tmp_path / "home", read_only=False), Early()
    backfill(cfg, store, src)
    counts = held(store)
    assert counts["S03"] == len([d for d in src.sessions if d < RENAMED]) and counts["NEWCO"] == len([d for d in src.sessions if d >= RENAMED])


def test_a_rename_before_isins_keeps_one_instrument_with_one_series(tmp_path, cfg):
    """The defect (final review I-3): the store linked renames only by ISIN, and the day files before about 2011 carry none, so a
    stock renamed then looked like a delisting plus a new listing and its history restarted at the rename."""
    store, src = Store.open(tmp_path / "home", read_only=False), Early()
    src.changes = frame(("S03", "NEWCO", RENAMED), ("GONE", "GONENEW", "2008-01-01"))  # a rename of a stock the store never held
    backfill(cfg, store, src)
    counts = held(store)
    assert "S03" not in counts and counts["NEWCO"] == len(src.sessions) and len(counts) == 12
    stored = store.links()
    row = stored[(stored.old == "S03") & (stored.new == "NEWCO")].iloc[0]
    assert (row.date, row.source, bool(row.inferred), bool(row.refused)) == (RENAMED, NSE_SOURCE, False, False)
    store.close()
    with MarketData.open(tmp_path / "home", cfg, env={}) as md:  # the read API: one series under the name held now, no break
        b = md.bars(["NEWCO", "S03"], adjust="raw")
    assert set(b.symbol) == {"NEWCO"} and b.date.tolist() == src.sessions
    assert b.close.is_monotonic_increasing and b.close.iloc[0] == 115.0


def test_links_stored_after_the_instruments_merge_them(tmp_path, cfg):
    store, src = Store.open(tmp_path / "home", read_only=False), Early()
    backfill(cfg, store, src)  # the file says nothing yet: two instruments
    src.changes = frame(("S03", "NEWCO", RENAMED))
    backfill(cfg, store, src)  # a backfill fetches the file on every run
    counts = held(store)
    assert "S03" not in counts and counts["NEWCO"] == len(src.sessions)
    assert "merge" in set(store.issues().kind)


def test_a_link_between_two_issuers_is_refused_and_merges_nothing(tmp_path, cfg):
    store, src = Store.open(tmp_path / "home", read_only=False), Early(isins=True)
    src.changes = frame(("S05", "S06", RENAMED))  # a wrong row: two companies with ISINs of their own
    backfill(cfg, store, src)
    counts = held(store)
    assert counts["S05"] == counts["S06"] == len(src.sessions)
    stored = store.links()
    assert bool(stored[(stored.old == "S05") & (stored.new == "S06")].refused.iloc[0])
    assert "merge_refused" in set(store.issues().kind)
    backfill(cfg, store, src)  # a re-run neither adds the row again nor logs another refusal
    assert len(store.links()) == len(stored) and (store.issues().kind == "merge_refused").sum() == 1


def test_a_rerun_adds_nothing_and_the_update_fetches_once_a_week(tmp_path, cfg):
    store, src = Store.open(tmp_path / "home", read_only=False), Early()
    src.changes = frame(("S03", "NEWCO", RENAMED))
    backfill(cfg, store, src)
    before, issues = store.links(), len(store.issues())
    backfill(cfg, store, src)
    pd.testing.assert_frame_equal(store.links(), before)
    assert len(store.issues()) == issues and store.mark("symbolChanges") == LAST
    src.calls.clear()
    run_update(cfg, now(), {"nse_files": src}, store, env={}, sleep=no_sleep)
    assert not [c for c in src.calls if c.startswith("symbol_changes")]  # fetched today by the backfill
    later = (date.fromisoformat(LAST) + timedelta(7)).isoformat()
    src.sessions = weekdays(FIRST, later)
    run_update(cfg, now(later), {"nse_files": src}, store, env={}, sleep=no_sleep)
    assert [c for c in src.calls if c.startswith("symbol_changes")] == [f"symbol_changes {later}"]
    pd.testing.assert_frame_equal(store.links(), before)


def test_a_failed_fetch_fails_the_step_and_the_next_run_asks_again(tmp_path, cfg):
    store, src = Store.open(tmp_path / "home", read_only=False), Early()

    def broken(as_of):
        raise SourceError("nse_files", "503 from the archive", 503)

    src.symbol_changes = broken
    r = run_backfill(cfg, FIRST, LAST, {"nse_files": src}, store, now=now(), env={}, sleep=no_sleep)
    assert [f for f in r.failed if f.startswith("symbolChanges")] and store.mark("symbolChanges") is None
    assert "source_failed" in set(store.issues().kind)


def test_a_retired_symbol_taken_by_a_new_company_gets_its_own_instrument(tmp_path, cfg):
    store, src = Store.open(tmp_path / "home", read_only=False), Early(reuse=True)
    src.changes = frame(("S03", "NEWCO", RENAMED))
    backfill(cfg, store, src)
    counts = held(store)
    assert counts["NEWCO"] == len(src.sessions)  # the renamed company keeps its whole history
    assert counts["S03"] == len([d for d in src.sessions if d >= REUSED])  # the newcomer only its own days


def newco(store) -> tuple[list[str], list[float]]:
    """The dates and closes of the instrument held under NEWCO."""
    ids = store.instruments("equity").set_index("symbol").instrument_id
    b = store.bars([int(ids["NEWCO"])], None, None)
    return b.date.astype(str).tolist(), b.close.tolist()


def the_conflict_is_refused(store, src, s03_before: int) -> None:
    """S03 -> NEWCO is refused (link_conflict), merges nothing, and each company keeps its own rows."""
    stored = store.links()
    row = stored[(stored.old == "S03") & (stored.new == "NEWCO")]
    assert len(row) == 1 and bool(row.refused.iloc[0])
    kinds = list(store.issues().kind)
    assert kinds.count("link_conflict") == 1 and "merge" not in kinds and "merge_conflict" not in kinds
    assert held(store)["S03"] == s03_before == len([d for d in src.sessions if d < RENAMED])
    dates, closes = newco(store)
    other = [d for d in src.sessions if d <= OTHER_UNTIL]
    assert dates == other + [d for d in src.sessions if d >= RENAMED]  # the other company's days, then the renamed one's (no link)
    assert closes[: len(other)] == [OTHER_CLOSE] * len(other) and OTHER_CLOSE not in closes[len(other) :]


def test_a_rename_into_a_symbol_another_company_held_before_is_refused_on_a_fresh_backfill(tmp_path, cfg):
    """Final review 2, I-B: before ISINs nothing tells the earlier holder of the new symbol from the renamed company. With the link
    stored first, S03's rows resolved to the other company's NEWCO and the first day both traded failed ("bars repeat a key"), so
    no day was stored. A day before the link that carries both symbols refuses the link in its own write."""
    store, src = Store.open(tmp_path / "home", read_only=False), Early(other=True)
    src.changes = frame(("S03", "NEWCO", RENAMED))
    backfill(cfg, store, src)
    the_conflict_is_refused(store, src, held(store)["S03"])
    detail = store.issues()[store.issues().kind == "link_conflict"].iloc[0]
    assert "S03 -> NEWCO" in detail.detail and str(detail.date)[:10] == FIRST
    links, issues = store.links(), store.issues()
    backfill(cfg, store, src)  # a re-run adds nothing
    pd.testing.assert_frame_equal(store.links(), links)
    assert len(store.issues()) == len(issues)


def test_a_rename_into_a_symbol_another_company_held_before_merges_nothing_in_an_existing_store(tmp_path, cfg):
    """On a store filled before the file was read, the link used to merge the two companies (merge_conflict kept the other
    company's rows on the shared days). A link whose two instruments have bars on one day before it is refused instead."""
    store, src = Store.open(tmp_path / "home", read_only=False), Early(other=True)
    backfill(cfg, store, src)
    before = held(store)
    src.changes = frame(("S03", "NEWCO", RENAMED))
    backfill(cfg, store, src)
    assert held(store) == before
    the_conflict_is_refused(store, src, before["S03"])
    links, issues = store.links(), store.issues()
    backfill(cfg, store, src)
    pd.testing.assert_frame_equal(store.links(), links)
    assert len(store.issues()) == len(issues)


@pytest.mark.parametrize("lag", [-2, 2])
def test_a_files_date_a_few_sessions_off_the_day_files_is_no_conflict(tmp_path, cfg, lag):
    """The day files never carry the old and the new symbol of a real rename on one day, so a file dated two sessions before or
    after the day files' rename still links one series (final review 2, probe B')."""
    store, src = Store.open(tmp_path / "home", read_only=False), Early()
    src.changes = frame(("S03", "NEWCO", src.sessions[src.sessions.index(RENAMED) + lag]))
    backfill(cfg, store, src)
    assert held(store)["NEWCO"] == len(src.sessions) and "S03" not in held(store)
    assert "link_conflict" not in set(store.issues().kind)


def test_a_seen_isin_rename_replaces_the_files_link_of_the_pair(tmp_path):
    c = load_config(env={})
    c["quality"]["minStocksPerDay"], c["historyStart"], c["indices"] = 10, "2026-08-24", list(fakes.INDICES)
    market = fakes.Market(fakes.ist("2026-09-11"), stocks=12)
    src = fakes.sources(market)

    class Files(fakes.FakeFiles):
        def symbol_changes(self, as_of):
            return frame((fakes.OLD, fakes.NEW, "2026-09-02"))  # a day after the day files show it

    src["nse_files"] = Files(market)
    store = Store.open(tmp_path / "home", read_only=False)
    r = run_backfill(c, "2026-08-24", "2026-09-11", src, store, now=fakes.ist("2026-09-11"), env={})
    assert r.failed == [], r.summary
    assert store.links()[["old", "new", "date", "source"]].values.tolist() == [[fakes.OLD, fakes.NEW, fakes.RENAMED, "ISIN"]]
    r = run_backfill(c, "2026-08-24", "2026-09-11", src, store, now=fakes.ist("2026-09-11"), env={})
    assert len(store.links()) == 1  # the pair is held exact: the file's row is not added again


def test_the_manual_map_links_a_rename_the_file_lacks(tmp_path, cfg):
    store, src = Store.open(tmp_path / "home", read_only=False), Early()
    path = tmp_path / "symbol_map.csv"
    path.write_text(f"old,new,date,note\nS03,NEWCO,{RENAMED},renamed in 2009\n", encoding="utf-8")
    cfg["symbolMap"] = str(path)
    backfill(cfg, store, src)
    assert held(store)["NEWCO"] == len(src.sessions)
    assert store.links()[["old", "new", "source"]].values.tolist() == [["S03", "NEWCO", MANUAL_SOURCE]]
    path.write_text("old,new,date\nS03,NEWCO,1 July\n", encoding="utf-8")
    r = run_backfill(cfg, FIRST, LAST, {"nse_files": src}, store, now=now(), env={}, sleep=no_sleep)
    assert any(f.startswith("symbolChanges") and "row 2: date" in f for f in r.failed)


def test_config_takes_a_path_or_null_for_the_map_and_the_saved_copy(tmp_path):
    over = tmp_path / "over.json"
    over.write_text('{"symbolMap": "maps/renames.csv", "nseFiles": {"symbolChangeCopy": null}}', encoding="utf-8")
    c = load_config(over, env={})
    assert (c["symbolMap"], c["nseFiles"]["symbolChangeCopy"]) == ("maps/renames.csv", None)
    for text, key in (('{"symbolMap": 5}', "symbolMap"), ('{"nseFiles": {"symbolChangeCopy": ""}}', "nseFiles.symbolChangeCopy")):
        over.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=f"over.json: {key}: must be null or a file path"):
            load_config(over, env={})
