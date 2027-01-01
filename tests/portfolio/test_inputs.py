"""Deba's input files: strict parsing, each row once, imported rows append-only."""

from pathlib import Path

import pytest

from portfolio.core.book import Book
from portfolio.core.events import Event
from portfolio.services import inputs

TODAY = "2026-09-21"


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_cash_flows_each_row_once_and_dividend_refused(tmp_path):
    p = write(tmp_path, "f.csv", "date,type,amount_inr,note\n2026-09-01,OPENING,300000,start\n\n2026-09-10,WITHDRAWAL,1000,out\n")
    first = inputs.read_cash_flows(p, {}, TODAY)
    assert [(e.get("type"), e.get("amount")) for e in first] == [("OPENING", 300000.0), ("WITHDRAWAL", 1000.0)]
    assert inputs.read_cash_flows(p, {e.key: e for e in first}, TODAY) == []
    p.write_text("date,type,amount_inr,note\n2026-09-01,OPENING,300000,start\n2026-09-02,DIVIDEND,5,x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="row 3: DIVIDEND is no longer a cash flow"):
        inputs.read_cash_flows(p, {}, TODAY)


@pytest.mark.parametrize(("text", "match"), [
    ("date,type,amount_inr,note,extra\n2026-09-01,OPENING,1,x,y\n", "unknown column"),
    ("date,type,amount\n2026-09-01,OPENING,1\n", "missing column"),
    ("date,type,amount_inr,note\n2026-09-01,OPENING,abc,x\n", "row 2: amount_inr 'abc' is not a number"),
    ("date,type,amount_inr,note\n2026-31-01,OPENING,1,x\n", "row 2: date"),
    ("date,type,amount_inr,note\n20260602,OPENING,1,x\n", "row 2: date '20260602' is not a date \\(YYYY-MM-DD\\)"),
    ("date,type,amount_inr,note\n2026-W23-2,OPENING,1,x\n", "row 2: date '2026-W23-2' is not a date"),
    ("date,type,amount_inr,note\n2099-01-01,OPENING,1,x\n", "in the future"),
    ("date,type,amount_inr,note\n2026-09-01,DEPOSIT,1,x\n", "exactly one OPENING"),
    ("date,type,amount_inr,note\n2026-09-01,OPENING,1,x\n2026-09-01,OPENING,1,x\n", "repeats an earlier row"),
])
def test_cash_flow_file_refused_by_name(tmp_path, text, match):
    p = write(tmp_path, "flows.csv", text)
    with pytest.raises(ValueError, match=match) as err:
        inputs.read_cash_flows(p, {}, TODAY)
    assert str(p) in str(err.value)


def test_a_flow_from_before_the_record_began_is_refused_unless_already_booked(tmp_path):
    """N07: the opening cash is what was there on its day, so an earlier deposit was counted twice. A row booked before this rule can't be
    taken out of the file (rows are append-only), so it never stops a sync, and a check without the record can't tell and says nothing."""
    p = write(tmp_path, "f.csv", "date,type,amount_inr,note\n2026-08-31,DEPOSIT,5000,x\n2026-09-01,OPENING,300000,start\n2026-09-01,DEPOSIT,1,y\n")
    with pytest.raises(ValueError, match="row 2: DEPOSIT of 2026-08-31 is before the OPENING row's 2026-09-01"):
        inputs.read_cash_flows(p, {}, TODAY)
    unchecked = inputs.read_cash_flows(p, None, TODAY)
    assert len(unchecked) == 3 and inputs.read_cash_flows(p, {e.key: e for e in unchecked}, TODAY) == []


def bought(day: str, qty: int, source: str = "FILL") -> Event:
    return Event("live", "own", day, "Buy", f"B-{day}", {"ticker": "AAA", "qty": qty, "price": 10.0, "charges": 0.0, "cashDelta": 0.0}, source)


def test_a_move_dated_before_the_shares_were_bought_is_refused(tmp_path):
    """N07: the row's day only values the shares, so a wrong year was taken and valued at that year's price."""
    book = Book("live")
    for e in (bought("2026-09-07", 5), bought("2026-09-09", 5)):
        book.apply(e)
        book.close_session()

    def read(rows: str):
        return inputs.read_moves(write(tmp_path, "m.csv", "date,ticker,qty,to\n" + rows), book, lambda t, d: 10.0, {}, TODAY)

    with pytest.raises(ValueError, match="row 2: 2025-09-08 is before the own part bought these AAA shares \\(2026-09-07\\)"):
        read("2025-09-08,AAA,5,strategy\n")
    assert len(read("2026-09-08,AAA,5,strategy\n2026-09-09,AAA,5,strategy\n")) == 2  # the oldest shares go first
    with pytest.raises(ValueError, match="row 3: 2026-09-08 is before .*2026-09-09"):
        read("2026-09-08,AAA,5,strategy\n2026-09-08,AAA,1,strategy\n")


def test_a_move_dated_before_the_day_a_purchase_was_found_is_taken(tmp_path):
    """The PC was off on the day of the purchase: the reconciliation books it a day later, and the move is dated the real day."""
    book = Book("live")
    book.apply(bought("2026-09-09", 5, "BROKER_AVG"))
    book.close_session()
    p = write(tmp_path, "m.csv", "date,ticker,qty,to\n2026-09-08,AAA,5,strategy\n")
    assert len(inputs.read_moves(p, book, lambda t, d: 10.0, {}, TODAY)) == 1


def test_changed_cash_flow_row_refused(tmp_path):
    p = write(tmp_path, "f.csv", "date,type,amount_inr,note\n2026-09-01,OPENING,300000,start\n")
    imported = {e.key: e for e in inputs.read_cash_flows(p, {}, TODAY)}
    p.write_text("date,type,amount_inr,note\n2026-09-01,OPENING,350000,start\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed or removed.*2026-09-01 OPENING 300000.0"):
        inputs.read_cash_flows(p, imported, TODAY)


def test_excel_bom_is_read(tmp_path):
    p = tmp_path / "f.csv"
    p.write_bytes("\ufeffdate,type,amount_inr,note\r\n2026-09-01,OPENING,1,x\r\n".encode())
    assert len(inputs.read_cash_flows(p, {}, TODAY)) == 1


def test_seed_part_column(tmp_path):
    p = write(tmp_path, "s.csv", "ticker,qty,entry_date,entry_price,part\nAAA,10,2026-08-01,100,\nBBB,2,2025-01-02,80,own\n")
    events = inputs.read_seed(p)
    assert [(e.part, e.key, e.source, e.get("cashDelta")) for e in events] == [("strategy", "SEED-strategy-AAA", "SEED", 0.0),
                                                                              ("own", "SEED-own-BBB", "SEED", 0.0)]
    write(tmp_path, "bad.csv", "ticker,qty,entry_date,entry_price,part\nAAA,10,2026-08-01,100,mine\n")
    with pytest.raises(ValueError, match="part 'mine'"):
        inputs.read_seed(tmp_path / "bad.csv")
    assert inputs.read_seed(tmp_path / "missing.csv") == []


def test_move_of_more_shares_than_held_refused(tmp_path):
    p = write(tmp_path, "m.csv", "date,ticker,qty,to\n2026-09-21,AAA,5,own\n")
    with pytest.raises(ValueError, match="the strategy part holds 0 AAA"):
        inputs.read_moves(p, Book("live"), lambda t, d: None, {}, TODAY)


def test_correction_of_a_sale_that_is_not_estimated_refused(tmp_path):
    p = write(tmp_path, "c.csv", "trade_id,exit_price,exit_date\nFILL-1,100,2026-09-21\n")
    with pytest.raises(ValueError, match="not an ESTIMATED sale"):
        inputs.read_corrections(p, Book("live"), {})


def test_notes_by_trade_id(tmp_path):
    p = write(tmp_path, "n.csv", "trade_id,notes,reason,tags\nS-1#1,why,stop,a;b\n")
    assert inputs.read_notes(p) == {"S-1#1": {"notes": "why", "reason": "stop", "tags": "a;b"}}


@pytest.mark.parametrize(("text", "match"), [
    ("ticker,qty,entry_date,entry_price,part\nAAA,10,2026-08-01,100,\nAAA,5,2026-08-02,90,\n", "row 3: AAA is seeded twice in the strategy part"),
    ("ticker,qty,entry_date,entry_price,part\nAAA,10,2026-08-01,100,,extra\n", "row 2: more values than columns"),
    ("ticker,qty,entry_date,entry_price,part\nAAA,10,2026-08-01,nan,\n", "row 2: entry_price must be a finite number"),
    ("ticker,qty,entry_date,entry_price,part\nAAA,10,2026-08-01,0,\n", "row 2: entry_price must be above 0"),
])
def test_seed_rows_refused_by_row(tmp_path, text, match):
    with pytest.raises(ValueError, match=match):
        inputs.read_seed(write(tmp_path, "seed.csv", text))


def test_a_file_open_elsewhere_or_in_the_windows_code_page_is_named(tmp_path, monkeypatch):
    latin = tmp_path / "latin.csv"
    latin.write_bytes("date,type,amount_inr,note\n2026-09-01,OPENING,1,caf\xe9\n".encode("cp1252"))
    with pytest.raises(ValueError, match="not UTF-8 text; in Excel use Save As > CSV UTF-8"):
        inputs.read_cash_flows(latin, {}, TODAY)
    held = write(tmp_path, "held.csv", "date,type,amount_inr,note\n")
    real = Path.read_text

    def denied(self, *a, **k):
        if Path(self) == held:
            raise PermissionError(13, "in use")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", denied)
    with pytest.raises(ValueError, match=r"held.csv: can't be read .*is it open in Excel\?"):
        inputs.read_cash_flows(held, {}, TODAY)


def test_a_move_names_its_part_and_needs_a_close(tmp_path):
    bad = write(tmp_path, "m.csv", "date,ticker,qty,to\n2026-09-21,AAA,5,mine\n")
    with pytest.raises(ValueError, match="row 2: to 'mine' must be one of"):
        inputs.read_moves(bad, Book("live"), lambda t, d: None, {}, TODAY)


def test_the_same_move_twice_is_refused_even_when_booked(tmp_path):
    p = write(tmp_path, "m.csv", "date,ticker,qty,to\n2026-09-21,AAA,4,own\n2026-09-21,AAA,4,own\n")
    key = inputs._key("MOVE", {"date": "2026-09-21", "ticker": "AAA", "qty": "4", "to": "own"}, inputs.MOVE_COLS)
    booked = {key: Event(inputs.PORTFOLIO, "strategy", TODAY, "Move", key, {"ticker": "AAA", "qty": 4, "to": "own"}, "MANUAL")}
    with pytest.raises(ValueError, match="row 3: the same row twice"):
        inputs.read_moves(p, Book("live"), lambda t, d: 100.0, booked, TODAY)


def test_a_column_given_twice_is_refused(tmp_path):
    p = write(tmp_path, "s.csv", "ticker,qty,qty,entry_date,entry_price\nAAA,10,99,2025-06-02,100\n")
    with pytest.raises(ValueError, match=r"column\(s\) \['qty'\] given twice"):
        inputs.read_seed(p)


def test_a_correction_row_once_per_sale(tmp_path):
    p = write(tmp_path, "c.csv", "trade_id,exit_price,exit_date\nS-1#1,100,2026-09-21\n")
    earlier = Event(inputs.PORTFOLIO, "strategy", "2026-09-20", "Correct", "COR-earlier", {"target": "S-1"}, "MANUAL")
    imported = {earlier.key: earlier}
    with pytest.raises(ValueError, match="row 2: S-1 is already corrected"):
        inputs.read_corrections(p, Book("live"), imported)


def test_a_row_after_an_empty_line_is_named_by_its_own_line(tmp_path):
    f = tmp_path / "rows.csv"
    f.write_text("a,b\n1,2\n\n3,4\n", encoding="utf-8")
    assert [n for n, _ in inputs._rows(f, ("a", "b"))] == [2, 4]
