"""niftyindices.com: Nifty 50 TRI through the HttpClient, and the hand-downloaded CSV import (same reading as the old prep stage's
read_benchmark, deleted at cleanup: its output on these files was frozen in fixtures/frozen/old_tri_csv.json)."""

import json
from pathlib import Path

import pandas as pd
import pytest

from marketdata.core.models import TRI_COLS
from marketdata.errors import SourceError
from marketdata.providers.http import HttpClient
from marketdata.providers.niftyindices import TRI_URLS, NiftyIndices, body_error, import_tri_csv
from marketdata.services.ratelimit import Breaker
from tests.marketdata import contract
from tests.marketdata.nse_fakes import NoBucket, Response

FIXTURES = Path(__file__).parent / "fixtures" / "niftyindices"
CSV = FIXTURES / "NIFTY50_TRI_2023-12-20_2024-01-12.csv"
OLD = json.loads((Path(__file__).parent / "fixtures" / "frozen" / "old_tri_csv.json").read_text(encoding="utf-8"))


class JsonSession:
    def __init__(self, answer: bytes | int):
        self.answer = answer
        self.calls: list[tuple[str, str, dict | None]] = []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((method, url, json))
        return Response(self.answer, b"") if isinstance(self.answer, int) else Response(200, self.answer)


def source(answer=None):
    session = JsonSession((FIXTURES / "tri_answer.json").read_bytes() if answer is None else answer)
    return NiftyIndices(HttpClient("niftyindices", NoBucket(), Breaker(), None, {}, session=session)), session


def test_contract_and_values():
    src, session = source()
    df = contract.check_tri(src, "NIFTY 50", "2023-12-20", "2024-01-12")
    assert len(df) == 17 and df.date.is_monotonic_increasing and set(df["index"]) == {"NIFTY 50"}
    old = OLD["fixture.csv"]  # the CSV and the API answer hold the same values
    assert list(df.date) == old["date"] and list(df.value) == old["close"]
    method, url, body = session.calls[0]
    assert (method, url) == ("POST", TRI_URLS[0])
    assert json.loads(body["cinfo"].replace("'", '"')) == {"name": "NIFTY 50", "startDate": "20-Dec-2023", "endDate": "12-Jan-2024", "indexName": "NIFTY 50"}
    assert src.credentials == () and src.limits.calls_per_second == 1


def test_range_is_asked_a_year_at_a_time_and_cut_to_the_range():
    src, session = source()
    df = src.tri("NIFTY 50", "2022-12-01", "2024-01-05")
    spans = [json.loads(b["cinfo"].replace("'", '"')) for _, _, b in session.calls]
    assert [(s["startDate"], s["endDate"]) for s in spans] == [("01-Dec-2022", "30-Nov-2023"), ("01-Dec-2023", "05-Jan-2024")]
    assert df.date.max() == "2024-01-05" and df.date.is_unique


def test_a_plain_list_answer_reads_as_the_wrapped_one():
    """On Beast (22 Dec 2026) the site answered with the rows as a plain JSON list, newest first, labelled text/html, with an extra
    NTR_Value per row: the same frame as the {"d": ...} answer."""
    rows = json.loads(json.loads((FIXTURES / "tri_answer.json").read_bytes())["d"])
    plain = json.dumps([{**r, "NTR_Value": "1.0"} for r in rows]).encode()
    wrapped, _ = source()
    src, session = source(plain)
    df = src.tri("NIFTY 50", "2023-12-20", "2024-01-12")
    pd.testing.assert_frame_equal(df, wrapped.tri("NIFTY 50", "2023-12-20", "2024-01-12"))
    assert len(df) == 17 and [u for _, u, _ in session.calls] == [TRI_URLS[0]]


def test_bad_answers():
    src, _ = source(json.dumps({"d": "[]"}).encode())
    assert src.tri("NIFTY 50", "2024-01-01", "2024-01-05").empty
    src, _ = source(b"[]")
    assert src.tri("NIFTY 50", "2024-01-01", "2024-01-05").empty
    src, _ = source(b'{"unexpected": 1}')
    with pytest.raises(SourceError, match="no rows"):
        src.tri("NIFTY 50", "2024-01-01", "2024-01-05")
    src, _ = source(500)
    with pytest.raises(SourceError):
        src.tri("NIFTY 50", "2024-01-01", "2024-01-05")


def test_tri_csv_import_matches_old(tmp_path):
    variants = {"fixture.csv": CSV.read_text(encoding="utf-8")}
    days = ["2020-01-01", "2020-01-02", "2020-01-03"]
    variants["dashes.csv"] = " date ,TotalReturnsIndex\n" + "\n".join(f"{pd.Timestamp(d):%d-%b-%Y},{1000 + i}" for i, d in enumerate(days)) + "\n"
    variants["close.csv"] = "Date,CLOSE\n" + "\n".join(f"{d},{2000 + i}.5" for i, d in enumerate(days)) + "\n"
    variants["both.csv"] = "Date,Close,Total Returns Index\n" + "\n".join(f"{pd.Timestamp(d):%d %b %Y},{500 + i},{3000 + i}" for i, d in enumerate(days)) + "\n"
    variants["dupes.csv"] = "Date,Close\n01 Jan 2020,1\n01 Jan 2020,1\n02 Jan 2020,2\n"
    for name, text in variants.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        new = import_tri_csv(path)
        assert tuple(new.columns) == TRI_COLS, name
        assert list(new.date) == OLD[name]["date"], name
        assert new.value.tolist() == OLD[name]["close"], name
        assert new.value.dtype == "float64" and set(new["index"]) == {"NIFTY 50"}, name  # always float (the old frame was int64 for whole numbers)
    assert sorted(OLD) == sorted(variants)
    assert set(import_tri_csv(tmp_path / "close.csv", name="NIFTY BANK")["index"]) == {"NIFTY BANK"}  # the file names no index
    with pytest.raises(ValueError, match="holds the index NIFTY 50, not NIFTY BANK"):  # N09: a file that does is held to it
        import_tri_csv(CSV, name="NIFTY BANK")


@pytest.mark.parametrize(
    "text, message",
    [
        ("When,Price\n01 Jan 2020,1\n", "needs a Date column"),
        ("Date,Close\n01 Jan 2020,1\n01 Jan 2020,2\n", "two different closes on 2020-01-01"),
        ("Date,Close\n01 Jan 2020,0\n", "no usable close on 2020-01-01"),
        ("Date,Close\n2020/01/01,1\n", "unreadable date"),
        ("Date,Close\n", "no rows"),
    ],
)
def test_tri_csv_refusals_match_old(tmp_path, text, message):
    """The old reader refused each of these with the same message (checked before it was deleted)."""
    path = tmp_path / "bad.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        import_tri_csv(path)


@pytest.mark.parametrize(
    "text, error, message",
    [
        (None, FileNotFoundError, "no such file"),
        ("", ValueError, "empty"),
        ("Date,Close\n2020/01/01,1\n", ValueError, "unreadable date"),
    ],
)
def test_tri_csv_refusals_are_one_line_naming_the_file(tmp_path, text, error, message):
    """Merge-report intent 10 (D-10): a missing or empty benchmark file, or a bad date, is a one-line refusal naming the file. A
    missing file raised pandas' "[Errno 2] ..." and an empty one "No columns to parse from file", neither naming it as
    `<file>: <problem>`; a bad date named no file."""
    path = tmp_path / "tri.csv"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(error) as raised:
        import_tri_csv(path)
    assert str(raised.value).startswith(f"{path}: ") and message in str(raised.value) and "\n" not in str(raised.value)


class MovedSession(JsonSession):
    """The current address answers with a web page; the other with the JSON answer."""

    def __init__(self, answers: dict):
        super().__init__(b"")
        self.answers = answers

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((method, url, json))
        return Response(200, self.answers[url])


def test_an_address_that_answers_with_a_page_is_passed_over_and_the_one_that_answers_kept():
    """On Beast the old Backpage.aspx address answered with a page, not JSON, and the TRI step failed; the addresses are tried in
    turn and the one that answered is asked first from then on."""
    good = (FIXTURES / "tri_answer.json").read_bytes()
    session = MovedSession({TRI_URLS[0]: b"<html>moved</html>", TRI_URLS[1]: good})
    src = NiftyIndices(HttpClient("niftyindices", NoBucket(), Breaker(), None, {}, session=session))
    assert len(src.tri("NIFTY 50", "2022-12-01", "2024-01-05")) > 0
    assert [u for _, u, _ in session.calls] == [TRI_URLS[0], TRI_URLS[1], TRI_URLS[1]]  # the second year asks the one that answered
    session = MovedSession(dict.fromkeys(TRI_URLS, b"<html>moved</html>"))
    src = NiftyIndices(HttpClient("niftyindices", NoBucket(), Breaker(), None, {}, session=session))
    with pytest.raises(SourceError) as raised:  # each address's failure named, once
        src.tri("NIFTY 50", "2024-01-01", "2024-01-05")
    assert raised.value.reason == f"POST {TRI_URLS[0]}: answer is not JSON; POST {TRI_URLS[1]}: answer is not JSON"


def test_an_answer_without_d_is_passed_over_recorded_as_an_error_and_its_message_named(caplog):
    """On Beast the new address answered JSON without "d" (an ASP.NET error answer): the call is recorded as an error, the next
    address is asked and kept first, and the log and the error say on one line what each answered."""
    good = (FIXTURES / "tri_answer.json").read_bytes()
    error = json.dumps({"Message": "There was an error\r\nprocessing the request.", "StackTrace": "", "ExceptionType": ""}).encode()
    session, calls = MovedSession({TRI_URLS[0]: error, TRI_URLS[1]: good}), []
    src = NiftyIndices(HttpClient("niftyindices", NoBucket(), Breaker(), calls.append, {}, session=session, body_error=body_error))
    with caplog.at_level("INFO", logger="marketdata.providers.niftyindices"):
        assert len(src.tri("NIFTY 50", "2022-12-01", "2024-01-05")) > 0
    assert [u for _, u, _ in session.calls] == [TRI_URLS[0], TRI_URLS[1], TRI_URLS[1]]
    assert [c.outcome for c in calls] == ["error", "ok", "ok"]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warnings == [f"TRI address failed: POST {TRI_URLS[0]}: TRI answer has no rows (keys ExceptionType, Message, "
                        "StackTrace; Message: There was an error processing the request.)"]
    assert any(r.levelname == "INFO" and r.getMessage().startswith(f"TRI address {TRI_URLS[1]} answered") for r in caplog.records)
    session = MovedSession(dict.fromkeys(TRI_URLS, b'"moved"'))  # no hook: the provider's own check still passes the address over
    src = NiftyIndices(HttpClient("niftyindices", NoBucket(), Breaker(), None, {}, session=session))
    with pytest.raises(SourceError, match=r"Backpage/get.*has no rows \(a str\); .*Backpage\.aspx/get.*has no rows \(a str\)$"):
        src.tri("NIFTY 50", "2024-01-01", "2024-01-05")
    session = MovedSession({TRI_URLS[0]: b"[1, 2]", TRI_URLS[1]: good})  # a list of non-objects isn't rows: the next address is asked
    src = NiftyIndices(HttpClient("niftyindices", NoBucket(), Breaker(), None, {}, session=session))
    assert len(src.tri("NIFTY 50", "2023-12-20", "2024-01-12")) == 17 and src.urls[0] == TRI_URLS[1]
    assert body_error([1, "x"]) == "TRI answer has no rows (a list of int, str)"
