"""NSE site: listings, market caps, holidays, surveillance lists and corporate actions, from fixture answers."""

import io
import json
import re
import time
import zipfile
from datetime import UTC, datetime

import pytest

from marketdata.core.calendar import Calendar
from marketdata.core.models import SURV_COLS
from marketdata.errors import NotPublished, SourceError
from marketdata.providers.nse_common import number
from marketdata.providers.nse_site import NseSite, parse_subject
from tests.marketdata import contract
from tests.marketdata.nse_fakes import UrlSession, at_ist, fixture, http, zipped

EQUITY_L = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
REPORTS = "https://www.nseindia.com/api/daily-reports?key=CM"
PR_ZIP = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR080724.zip"
HOLIDAYS_2020 = "https://www.nseindia.com/api/holiday-master?type=trading&year=2020"
ASM = "https://www.nseindia.com/api/reportASM?csv=true"
GSM = "https://www.nseindia.com/api/reportGSM?csv=true"
T2T = "https://nsearchives.nseindia.com/content/equities/series_change.csv"
BANDS = "https://nsearchives.nseindia.com/content/equities/sec_list.csv"
ACTIONS = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=08-07-2024&to_date=31-07-2024"


def pr_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Pd080724.csv", "ignored")
        z.writestr("MCAP08072024.csv", fixture("MCAP08072024.csv"))
    return buf.getvalue()


URLS = {
    EQUITY_L: fixture("EQUITY_L.csv"),
    REPORTS: fixture("daily_reports.json"),
    PR_ZIP: pr_zip(),
    HOLIDAYS_2020: fixture("holiday_master_2020.json"),
    ASM: fixture("reportASM.csv"),
    GSM: fixture("reportGSM.csv"),
    T2T: fixture("series_change.csv"),
    BANDS: fixture("sec_list.csv"),
    ACTIONS: fixture("corporate_actions.json"),
}


EVENING = at_ist("2024-07-08 20:30")


def site(urls=None, now=EVENING, **kw):
    session = UrlSession({**URLS, **(urls or {})})
    return NseSite(http(session, source="nse_site"), now=now, calendar=Calendar({}), **kw), session


def test_contract_for_every_port():
    src, _ = site()
    contract.check_instruments(src, "2026-12-14")
    contract.check_caps(src, "2024-07-08")
    contract.check_holidays(src, 2020)
    contract.check_surveillance(src, "2024-07-08")
    contract.check_actions(src, "2024-07-08", "2024-07-31")
    contract.check_actions(src, "2024-07-08", "2024-07-31", ["AAA"])
    assert (src.name, src.credentials, src.limits.calls_per_second) == ("nse_site", (), 1.0)


def test_instruments_from_equity_list():
    src, _ = site()
    got = {i.symbol: i for i in src.instruments("2024-07-08")}
    assert sorted(got) == ["AAA", "BBB", "CCC"], "NEWCO lists after the date asked"
    a = got["AAA"]
    assert (a.kind, a.name, a.series, a.listed, a.isin) == ("equity", "AAA Limited", "EQ", "2000-01-01", "INE000A01011")
    assert (got["BBB"].series, got["BBB"].listed) == ("BE", "2010-03-15")
    assert "NEWCO" in {i.symbol for i in src.instruments("2026-12-14")}


def test_market_caps_from_the_pr_zip():
    src, session = site()
    caps = src.caps("2024-07-08")
    assert caps.to_dict("records") == [
        {"symbol": "AAA", "date": "2024-07-08", "market_cap": 103_200_000_000.0},
        {"symbol": "BBB", "date": "2024-07-08", "market_cap": 2_020_000_000.0},
    ], "series outside EQ/BE/BZ and unreadable caps are dropped"
    assert session.calls == [REPORTS, PR_ZIP]


def test_market_caps_come_from_the_archive_host():
    """On Beast (22 Dec 2026) the reports named the nsearchives.nseindia.in host for the PR zip, where every download timed out:
    another nsearchives host, or one named without encryption, is replaced by the archive host every other NSE file comes from; an address
    that is not NSE's own, over https, is refused."""
    src, _ = site()
    entry = {"displayName": "Bhavcopy (PR)(zip)", "fileActlName": "PR080724.zip", "tradingDate": "08-Jul-2024"}
    for path, url in [("https://nsearchives.nseindia.in/archives/equities/bhavcopy/pr/", PR_ZIP), (PR_ZIP.rsplit("/", 1)[0], PR_ZIP),
                      ("http://nsearchives.nseindia.com/pr/", "https://nsearchives.nseindia.com/pr/PR080724.zip")]:
        assert src._pr_url([{**entry, "filePath": path}], "2024-07-08") == url
    assert src._pr_url({"PreviousDay": [{**entry, "filePath": "https://x.nseindia.com/a/"}]}, "2024-07-09") == "https://x.nseindia.com/a/PR080724.zip"
    for path in ("https://example.com/pr/", "http://x.nseindia.com/a/", "https://nsearchives.nseindia.com@example.com/", "https://evilnseindia.com/"):
        with pytest.raises(SourceError, match="not on NSE's site over https"):
            src._pr_url([{**entry, "filePath": path}], "2024-07-08")


def test_market_caps_take_the_entry_for_the_day_asked():
    """On Beast (22 Dec 2026) the reports listed PreviousDay's PR zip ahead of CurrentDay's: the entry whose tradingDate is the day
    asked is taken, wherever it is listed."""
    previous = PR_ZIP.replace("PR080724", "PR050724")
    member = pr_zip().replace(b"MCAP08072024", b"MCAP05072024")
    src, session = site(urls={previous: member}, now=at_ist("2024-07-08 21:00"))
    assert set(src.caps("2024-07-05").date) == {"2024-07-05"} and session.calls == [REPORTS, previous]
    src, session = site()
    assert set(src.caps("2024-07-08").date) == {"2024-07-08"} and session.calls == [REPORTS, PR_ZIP]


def test_market_caps_for_another_day():
    src, session = site(now=at_ist("2024-07-09 21:00"))
    with pytest.raises(NotPublished, match="PR zip is for 2024-07-08, not 2024-07-09"):
        src.caps("2024-07-09")  # the reports still point at 8 July's file
    assert session.calls == [REPORTS], "the zip named for another day isn't downloaded"
    src, _ = site(now=at_ist("2024-07-09 22:30"))
    with pytest.raises(SourceError, match="2024-07-08") as err:
        src.caps("2024-07-09")
    assert not isinstance(err.value, NotPublished)
    unnamed = json.loads(fixture("daily_reports.json"))
    for item in (i for v in unnamed.values() if isinstance(v, list) for i in v):
        if "(PR)" in str(item.get("displayName")):
            item["fileActlName"] = "pr.zip"
    unnamed_zip = PR_ZIP.rsplit("/", 1)[0] + "/pr.zip"
    src, session = site(urls={REPORTS: json.dumps(unnamed).encode(), unnamed_zip: pr_zip()})  # no date in the zip's name: downloaded
    assert len(src.caps("2024-07-08")) == 2 and session.calls == [REPORTS, unnamed_zip]
    src, _ = site(urls={PR_ZIP: pr_zip().replace(b"MCAP08072024", b"MCAP07072024")})  # the zip's name and its mcap file disagree
    with pytest.raises(NotPublished, match="mcap file is for 2024-07-07"):
        src.caps("2024-07-08")
    no_pr = json.dumps({"CurrentDay": [{"displayName": "Other", "filePath": "x", "fileActlName": "y"}]}).encode()
    src, _ = site(urls={REPORTS: no_pr})
    with pytest.raises(SourceError, match="Bhavcopy \\(PR\\)"):
        src.caps("2024-07-08")
    src, _ = site(urls={PR_ZIP: zipped("Pd080724.csv", b"x")})
    with pytest.raises(SourceError, match="mcap"):
        src.caps("2024-07-08")
    src, _ = site(urls={PR_ZIP: zipped("mcap.csv", fixture("MCAP08072024.csv"))})
    with pytest.raises(SourceError, match="no date"):
        src.caps("2024-07-08")


def test_market_caps_bad_pr_zip():
    whole = pr_zip()
    src, _ = site(urls={PR_ZIP: whole[: len(whole) // 2]})
    with pytest.raises(SourceError, match="2024-07-08"):
        src.caps("2024-07-08")
    src, _ = site(urls={PR_ZIP: 404})
    with pytest.raises(NotPublished):
        src.caps("2024-07-08")
    src, _ = site(urls={PR_ZIP: 404}, now=at_ist("2024-07-08 22:30"))
    with pytest.raises(SourceError) as err:
        src.caps("2024-07-08")
    assert not isinstance(err.value, NotPublished) and err.value.status == 404


def test_holidays_special_session():
    src, _ = site()
    assert src.holidays(2020) == {"2020-02-21": "holiday", "2020-11-14": "special", "2020-11-16": "holiday"}, (
        "CM only; a description ending in * is a special (Muhurat) session; a row of another year is left out"
    )
    src, _ = site(urls={HOLIDAYS_2020: b'{"FO": []}'})
    with pytest.raises(SourceError, match="CM"):
        src.holidays(2020)


def test_calendar_is_required():
    with pytest.raises(TypeError):
        NseSite(http(UrlSession({}), source="nse_site"))


def test_surveillance_columns():
    src, _ = site()
    df = src.lists("2024-07-08")
    assert tuple(df.columns) == SURV_COLS
    got = sorted(map(tuple, df[["list", "symbol", "stage"]].values.tolist()))
    assert got == [
        ("ASM", "AAA", "2"),
        ("ASM", "BBB", "4"),  # listed twice: the higher stage
        ("BAND", "AAA", "5"),
        ("BAND", "BBB", "20"),  # "No Band" has no number and is left out
        ("GSM", "CCC", "3"),
        ("T2T", "CCC", "BZ"),
        ("T2T", "DDD", "BE"),  # a move to EQ is not trade-for-trade
    ]
    assert set(df.date) == {"2024-07-08"}


def test_surveillance_any_list_failing_fails_all():
    src, _ = site(urls={GSM: 500})
    with pytest.raises(SourceError, match="GSM") as err:
        src.lists("2024-07-08")
    assert "ASM" not in str(err.value)
    src, _ = site(urls={ASM: 500, GSM: 500, T2T: 404, BANDS: 500})
    with pytest.raises(SourceError, match="ASM, GSM, T2T, BAND"):
        src.lists("2024-07-08")


def test_surveillance_page_without_the_columns_fails():
    src, _ = site(urls={ASM: b"<html><body>Access denied</body></html>"})
    with pytest.raises(SourceError, match="ASM"):
        src.lists("2024-07-08")
    src, _ = site(urls={T2T: b"Symbol,Security Name,From Series\nCCC,CCC LIMITED,BE\n"})
    with pytest.raises(SourceError, match="T2T"):
        src.lists("2024-07-08")
    src, _ = site(urls={BANDS: b"Symbol,Series\nAAA,EQ\n"})
    with pytest.raises(SourceError, match="BAND"):
        src.lists("2024-07-08")


def test_surveillance_gsm_row_without_a_stage_is_kept():
    gsm = fixture("reportGSM.csv") + b"EEE,EEE LIMITED,INE000E01015,\nFFF,FFF LIMITED,INE000F01016,0\nGGG,GGG LIMITED,INE000G01017,n/a\n"
    src, _ = site(urls={GSM: gsm})
    df = src.lists("2024-07-08")
    got = dict(df[df.list == "GSM"][["symbol", "stage"]].values.tolist())
    assert got == {"CCC": "3", "EEE": "0", "FFF": "0", "GGG": "0"}, "any GSM row is membership, as the old loader had it"


def test_surveillance_only_for_the_newest_session():
    src, _ = site()
    with pytest.raises(SourceError, match="2024-07-08"):
        src.lists("2024-07-05")
    src, _ = site(now=at_ist("2024-07-08 10:00"))  # 8 July is not final yet: the newest session is 5 July
    assert not src.lists("2024-07-05").empty
    with pytest.raises(SourceError):
        src.lists("2024-07-08")


def test_corporate_actions():
    src, _ = site()
    got = sorted((a.symbol, a.ex_date, a.kind, a.ratio, a.amount, a.source) for a in src.actions("2024-07-08", "2024-07-31", None))
    assert got == [
        ("AAA", "2024-07-10", "dividend", None, 2.5, "nse_site"),
        ("AAA", "2024-07-12", "split", 5.0, None, "nse_site"),
        ("BBB", "2024-07-15", "bonus", 2.0, None, "nse_site"),
        ("CCC", "2024-07-16", "dividend", None, 2.0, "nse_site"),  # final 1.50 and special 0.50 on one ex-date
        ("DDD", "2024-07-17", "split", 0.1, None, "nse_site"),  # a consolidation is a reverse split
    ], "rights, debt series and ex-dates outside the range are left out"
    assert [a.kind for a in src.actions("2024-07-08", "2024-07-31", ["BBB"])] == ["bonus"]
    items = json.loads(fixture("corporate_actions.json"))
    dup = [*items, {**items[1], "subject": "  face value SPLIT (sub-division) -  From Rs 10/- Per Share To Rs 2/- Per Share "}, items[3]]
    src, _ = site(urls={ACTIONS: json.dumps(dup).encode()})
    got = {(a.symbol, a.kind): (a.ratio, a.amount) for a in src.actions("2024-07-08", "2024-07-31", None)}
    assert (got["AAA", "split"], got["CCC", "dividend"]) == ((5.0, None), (None, 2.0)), "a row listed twice counts once"
    src, _ = site(urls={ACTIONS: b"<html>blocked</html>"})
    with pytest.raises(SourceError, match="not JSON"):
        src.actions("2024-07-08", "2024-07-31", None)


def test_corporate_actions_from_real_rows_with_preference_bonuses_and_same_day_pairs():
    """NSE rows fetched on Beast (Dec 2026). A bonus of NCRPS (non-convertible redeemable preference shares) was read as an equity
    bonus, so TVSMOTOR got 5, TVSHLTD 47 and SIYSIL 20 (two same-day rows multiplied), though the bhavcopy showed no jump on those
    ex-dates. They give nothing now. A same-day equity bonus and split stay two actions, which the adjustment multiplies (AHCL 2 x 5 = 10,
    the bhavcopy's jump of about 9.99)."""
    rows = [
        ("TVSMOTOR", "25-Aug-2025", "1", "Scheme Of Arrangement - Bonus Ncrps 4:1"),
        ("TVSHLTD", "08-Sep-2026", "5", "Scheme Of Arrangement - Bonus Ncrps 46:1"),
        ("SIYSIL", "21-Aug-2026", "2", "Scheme Of Arrangement - Bonus Ncrps 4:1"),
        ("SIYSIL", "21-Aug-2026", "2", "Scheme Of Arrangement - Bonus Ncrps 3:1"),
        ("AHCL", "24-Apr-2026", "2", "Bonus 1:1"),
        ("AHCL", "24-Apr-2026", "2", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"),
        ("BESTAGRO", "16-Jan-2026", "1", "Bonus 1:2"),
        ("BESTAGRO", "16-Jan-2026", "1", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share"),
        ("FCL", "31-Oct-2025", "1", "Bonus 4:1"),
        ("FCL", "31-Oct-2025", "1", "Face Value Split (Sub-Division) - From Rs 2/- Per Share To Re 1/- Per Share"),
        ("DELPHIFX", "13-Feb-2026", "2", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"),
        ("DELPHIFX", "13-Feb-2026", "2", "Bonus 2:1"),
        ("DELPHIFX", "14-Oct-2025", "10", "Rights 23:49 @ Premium Rs 181/-"),
    ]
    items = [{"symbol": s, "series": "EQ", "exDate": ex, "faceVal": fv, "subject": sub} for s, ex, fv, sub in rows]
    url = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=01-08-2025&to_date=30-09-2026"
    src, _ = site(urls={url: json.dumps(items).encode()})
    got = sorted((a.symbol, a.ex_date, a.kind, a.ratio) for a in src.actions("2025-08-01", "2026-09-30", None))
    assert got == [
        ("AHCL", "2026-04-24", "bonus", 2.0),
        ("AHCL", "2026-04-24", "split", 5.0),
        ("BESTAGRO", "2026-01-16", "bonus", 1.5),
        ("BESTAGRO", "2026-01-16", "split", 10.0),
        ("DELPHIFX", "2026-02-13", "bonus", 3.0),
        ("DELPHIFX", "2026-02-13", "split", 5.0),
        ("FCL", "2025-10-31", "bonus", 5.0),
        ("FCL", "2025-10-31", "split", 2.0),
    ]


@pytest.mark.parametrize(
    ("subject", "face_value", "want"),
    [
        ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", 10.0, [("split", 5.0)]),
        ("Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share", 1.0, [("split", 0.1)]),
        ("Final Dividend - Rs - 1.5000 Per Share / Special Dividend - Re 0.50 Per Share", 1.0, [("dividend", 1.5), ("dividend", 0.5)]),
        ("Interim Dividend - Rs 2.50 Per Share", 1.0, [("dividend", 2.5)]),
        ("Bonus 1:1", 1.0, [("bonus", 2.0)]),
        ("Bonus 1:2", 10.0, [("bonus", 1.5)]),  # BESTAGRO 16-Jan-2026: a plain bonus stays an equity bonus
        # A bonus of non-convertible redeemable preference shares (NCRPS) adds no ordinary shares: the bhavcopy showed no jump on
        # these real ex-dates (TVSMOTOR 25-Aug-2025, TVSHLTD 08-Sep-2026, SIYSIL 21-Aug-2026 twice), so they give no bonus.
        ("Scheme Of Arrangement - Bonus Ncrps 4:1", 1.0, []),
        ("Scheme Of Arrangement - Bonus Ncrps 46:1", 5.0, []),
        ("Scheme Of Arrangement - Bonus Ncrps 3:1", 2.0, []),
        ("Bonus Issue Of Crps 1:1", 1.0, []),
        ("Bonus Preference Shares 1:10", 1.0, []),
        ("Bonus Of Pref Shares 1:4", 1.0, []),
        ("Bonus Redeemable Shares 2:1", 1.0, []),
        ("Bonus Debentures 1:1", 1.0, []),
        ("Bonus Ncd 1:1", 1.0, []),
        ("Bonus NCDs 1:1 / Interim Dividend - Rs 2 Per Share", 1.0, [("dividend", 2.0)]),  # the dividend part still counts
        ("Bonus 1:1 / Bonus Ncrps 4:1", 1.0, [("bonus", 2.0)]),  # an equity bonus beside a preference one is kept
        # The non-equity words are judged per bonus (its own words up to its ratio, then up to the next "/", "&", "and", "," or bonus),
        # so an equity bonus beside a preference one in the same part, or before a redemption of preference shares, is kept.
        ("Bonus 1:1 & Bonus Ncrps 4:1", 1.0, [("bonus", 2.0)]),
        ("Bonus Equity 1:1 & Bonus Ncrps 4:1", 1.0, [("bonus", 2.0)]),
        ("Bonus 1:1 And Redemption Of Preference Shares", 1.0, [("bonus", 2.0)]),
        ("Bonus Ncrps 4:1 & Bonus 1:1", 1.0, [("bonus", 2.0)]),
        ("Bonus 1:1 Bonus Ncrps 4:1", 1.0, [("bonus", 2.0)]),
        ("Bonus 1:1 Preference Shares", 1.0, []),  # the words after its ratio name what the bonus is
        ("Bonus 1:1, Bonus Debentures 2:1", 1.0, [("bonus", 2.0)]),
        ("Bonus 1:1 / Dividend Rs 2", 1.0, [("bonus", 2.0), ("dividend", 2.0)]),
        # Words before "bonus" in its clause count too (the clause starts after the previous separator or bonus).
        ("Ncrps Bonus 4:1", 1.0, []),
        ("Scheme Of Arrangement - Ncrps Bonus 4:1", 1.0, []),
        ("Issue Of Ncrps As Bonus 4:1", 1.0, []),
        ("Redeemable Preference Shares - Bonus 1:1", 1.0, []),
        ("Dividend Rs 2 / Preference Bonus 1:1 & Bonus 1:1", 1.0, [("bonus", 2.0), ("dividend", 2.0)]),
        ("Bonus 1:1/Dividend - Rs 2", 1.0, [("bonus", 2.0), ("dividend", 2.0)]),
        ("Rights 23:49 @ Premium Rs 181/-", 2.0, []),  # DELPHIFX 14-Oct-2025
        ("Rights 1:5 @ Premium Rs 90/-", 1.0, []),
        ("SPLIT FROM INR.10 TO RE.5", 10.0, [("split", 2.0)]),  # any case, a dot after the currency
        ("split from 10 auto 4 to 2", 10.0, [("split", 5.0)]),  # "auto" is no word "to": the next one is
        ("split from 10 to x / from 5 to 1", 10.0, [("split", 10.0)]),  # the first from, and the first to after it with an amount
        ("split from 10\nto 2", 10.0, []),  # the to must be on the from's line
        ("split from 10 to2", 10.0, [("split", 5.0)]),
        ("Dividend - 25 %", 2.0, [("dividend", 0.5)]),  # % of face value, spaces before the %
        ("Dividend 1.2.5% of face value", 10.0, [("dividend", 0.25)]),  # the first number right before the % is 2.5
        ("Dividend 12.% of face value", 10.0, []),
        ("Dividend - 25%", None, []),  # no face value to take the % of
    ],
)
def test_parse_subject(subject, face_value, want):
    assert parse_subject(subject, face_value) == want


def test_parse_subject_is_linear_on_long_subjects():
    """The split and % patterns backtracked super-linearly: "from 1 " repeated with no "to", a long run of digits with no %, or a
    "from" followed by many spaces took seconds at these sizes. Each subject must now parse in well under a second."""
    for subject in ("split " + "from 1 " * 20_000, "dividend " + "1" * 50_000, "split from" + " " * 50_000 + "x", "dividend" + " 1" * 30_000,
                    "dividend 1" + " " * 50_000 + "x", "(" + "dividend " * 10_000):
        start = time.process_time()  # not the clock: a busy machine is no slow pattern
        assert parse_subject(subject, 10.0) == []
        assert time.process_time() - start < 1.0, subject[:20]


@pytest.mark.parametrize(("subject", "want"), [
    ("Dividend - Rs 1,100 Per Share", [1100.0]),
    ("Dividend Rs 1,00,000.50", [100000.5]),
    ("Final Dividend - Rs 5 Per Share And Special Dividend - Rs 10 Per Share", [5.0, 10.0]),
    ("Final Dividend Rs.5/- Special Dividend Rs.10/-", [5.0, 10.0]),
    ("Dividend Rs 15 (Interim Dividend Rs 5 And Special Dividend Rs 10)", [15.0]),  # the parts of the 15, not two more
    ("Interim And Special Dividend - Rs 5", [5.0]),
    ("Interim Dividend - Rs 10 Per Share Special Dividend - Rs 66 Per Share", [10.0, 66.0]),  # TCS 17-Jan-2025, as the rest here from NSE
    ("Final Dividend Rs.4.50 Per Share And Special Centenary Dividend Rs.5.50 Per Share", [4.5, 5.5]),
    ("Dividend - Final Rs.5 Per Share And Special - Rs. 2.50 Per Share", [5.0, 2.5]),
    ("Annual General Meeting/Dividend - Final Rs 25 + Special Rs 25 Per Share", [25.0, 25.0]),
    ("Annual General Meeting And Dividend Rs.50/- Per Share (Special Dividend Rs.25/- Per Share And Final Dividend Rs.25/- Per Share)", [50.0]),
    (" Dividend-Rs.8.50 Per Share (Including Special Dividend Of Rs.2/- Per Share).", [8.5]),
    ("Dividend - Rs 35 Per Share & Special Dividend Of Rs 100 Per Share/ Special Dividend Of Rs 30", [35.0, 100.0, 30.0]),
    ("Rs 5 Dividend", [5.0]),
])
def test_every_dividend_of_a_subject_is_read_whole(subject, want):
    """Suite 4: "Rs 1,100" was read as Rs 1, and the second dividend of a line was lost."""
    assert parse_subject(subject, 10.0) == [("dividend", x) for x in want]


def test_a_spin_off_written_apart_is_a_demerger():
    assert parse_subject("Spin Off", 10.0) == [("demerger", None)]


@pytest.mark.parametrize(("url", "answer", "ask"), [
    *[(EQUITY_L, a, lambda s: s.instruments("2024-07-08"))
      for a in (b"<html>Access Denied</html>", b"", b"SYMBOL,SECURITY SERIES\nAAA,EQ\n", b"SYMBOL,SERIES\n")],
    *[(ACTIONS, json.dumps(a).encode(), lambda s: s.actions("2024-07-08", "2024-07-31", None))
      for a in ({}, "none", {"data": None}, ["AAA"], [{"symbol": "AAA", "series": "EQ", "subject": "Bonus 1:1", "exDate": "2024-07-09"}])],
    *[(REPORTS, json.dumps(a).encode(), lambda s: s.caps("2024-07-08"))
      for a in (None, [{"displayName": "Bhavcopy (PR)(zip)", "filePath": 5, "fileActlName": "PR080724.zip"}])],
    (HOLIDAYS_2020, b'{"CM": ["25-Dec-2020"]}', lambda s: s.holidays(2020)),
])
def test_an_answer_of_another_shape_is_refused_not_read_as_nothing(url, answer, ask):
    """Suite 4: a page, a renamed column or an answer without its data read as "no stocks" or "no actions", or crashed."""
    with pytest.raises(SourceError):
        ask(site({url: answer})[0])


def test_no_actions_are_no_error_and_an_action_without_a_name_is_left_out():
    bonus = {"symbol": "AAA", "series": "EQ", "subject": "Bonus 1:1", "exDate": "09-Jul-2024"}
    for answer, want in (([], []), ({"data": []}, []), ([bonus, {**bonus, "symbol": None}], ["AAA"])):
        assert [a.symbol for a in site({ACTIONS: json.dumps(answer).encode()})[0].actions("2024-07-08", "2024-07-31", None)] == want


def test_number_reads_no_nan_and_no_infinity():
    assert [number(x) for x in ("1,234.5", "5%", "nan", "inf", "-", "")] == [1234.5, 5.0, None, None, None, None]


@pytest.mark.parametrize(("subject", "face_value", "want"), [
    ("Agm/Div-Rs.4.50 Per Share", 10.0, [("dividend", 4.5)]),
    ("2nd Int Div-Rs.4/- Per Shpurpose Revised", 2.0, [("dividend", 4.0)]),
    ("Dividend - Rs12 Per Share", 2.0, [("dividend", 12.0)]),
    ("Interim Dividend 3 Per Share", 1.0, [("dividend", 3.0)]),
    ("Annual General Meeting/Dividend - Rs 15 Per Share Special Dividend 15 Per Share", 5.0, [("dividend", 15.0)] * 2),
    ("Interim Divided - Rs 1.50/- Per Share", 10.0, [("dividend", 1.5)]),
    ("Agm/Div-145%+Spl Div-400%", 5.0, [("dividend", 7.25), ("dividend", 20.0)]),
    ("Agm/Div-Fin Rs.7+Spl Rs.5", 10.0, [("dividend", 7.0), ("dividend", 5.0)]),
    ("Div-Fin Rs.12.5+Int Rs.9 Purpose Revised", 1.0, [("dividend", 12.5), ("dividend", 9.0)]),
    ("Agm/Div-Fin 1.40+Spl 0.40", 2.0, [("dividend", 1.4), ("dividend", 0.4)]),
    ("Finaldiv.-10%+Spl.Div.-5%", 10.0, [("dividend", 1.0), ("dividend", 0.5)]),
    ("Agm/Div Fin-20% + Spl-10%", 10.0, [("dividend", 2.0), ("dividend", 1.0)]),
    ("Fv Spl-Rs10tore1/Div-1.50", 1.0, [("split", 10.0), ("dividend", 1.5)]),
    ("Bonus 1:1 / Face Value Split From 10/- To Face Value 2/-", 2.0, [("split", 5.0), ("bonus", 2.0)]),
    ("Demerger Of Cement Division Rs 10", 10.0, [("demerger", None)]),  # a division is no dividend
    ("Interim Dividend", 10.0, []),
    ("2nd Interim Dividend", 10.0, []),  # the 2 is no amount
])
def test_the_short_wordings_are_read(subject, face_value, want):
    """Suite 5: 1,536 of NSE's rows since 2007 were read as nothing or in part, mostly in the short forms used until 2012."""
    assert parse_subject(subject, face_value) == want


def test_a_percent_dividend_is_of_the_face_value_on_its_day():
    """NSE lists today's face value with every old row: LUPIN's 100% of 2008, on Rs 10, was read as Rs 2."""
    rows = [
        {"symbol": "LUPIN", "series": "EQ", "faceVal": "2", "exDate": "11-Jul-2008", "subject": "Agm/Div-50% + Spl Div-50%"},
        {"symbol": "BATA", "series": "EQ", "faceVal": "5", "exDate": "11-Jul-2008", "subject": "Dividend-20%"},
        {"symbol": "LUPIN", "series": "EQ", "faceVal": "2", "exDate": "30-Aug-2010", "subject": "Face Value Split From Rs 10 To Rs 2"},
    ]
    asked = []

    class Http:
        def get(self, url):
            asked.append(url)
            days = [datetime.strptime(d, "%d-%m-%Y") for d in re.findall(r"_date=([\d-]+)", url)]
            return json.dumps([r for r in rows if days[0] <= datetime.strptime(r["exDate"], "%d-%b-%Y") <= days[1]]).encode()

    site = NseSite(Http(), calendar=Calendar({}), now=lambda: datetime(2010, 12, 31, tzinfo=UTC))
    got = {a.symbol: a.amount for a in site.actions("2008-01-01", "2008-12-31", None)}
    assert got == {"LUPIN": 10.0, "BATA": 1.0}
    assert len(asked) == 4  # the year itself, then 2008 to 2010 once for both
