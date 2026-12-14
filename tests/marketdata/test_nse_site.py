"""NSE site: listings, market caps, holidays, surveillance lists and corporate actions, from fixture answers."""

import io
import json
import zipfile

import pytest

from marketdata.core.calendar import Calendar
from marketdata.core.models import SURV_COLS
from marketdata.errors import NotPublished, SourceError
from marketdata.providers.nse_site import NseSite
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


def test_market_caps_for_another_day():
    src, _ = site(now=at_ist("2024-07-09 21:00"))
    with pytest.raises(NotPublished):
        src.caps("2024-07-09")  # the reports still point at 8 July's file
    src, _ = site(now=at_ist("2024-07-09 22:30"))
    with pytest.raises(SourceError, match="2024-07-08") as err:
        src.caps("2024-07-09")
    assert not isinstance(err.value, NotPublished)
    no_pr = json.dumps({"CurrentDay": [{"displayName": "Other", "filePath": "x", "fileActlName": "y"}]}).encode()
    src, _ = site(urls={REPORTS: no_pr})
    with pytest.raises(SourceError, match="Bhavcopy \\(PR\\)"):
        src.caps("2024-07-08")
    src, _ = site(urls={PR_ZIP: zipped("Pd080724.csv", b"x")})
    with pytest.raises(SourceError, match="mcap"):
        src.caps("2024-07-08")


def test_holidays_special_session():
    src, _ = site()
    assert src.holidays(2020) == {"2020-02-21": "holiday", "2020-11-14": "special", "2020-11-16": "holiday"}, (
        "CM only; a description ending in * is a special (Muhurat) session; a row of another year is left out"
    )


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
    assert src.failed == []


def test_surveillance_partial_and_total_failure():
    src, _ = site(urls={GSM: 500})
    df = src.lists("2024-07-08")
    assert set(df.list) == {"ASM", "T2T", "BAND"} and src.failed == ["GSM"]
    src, _ = site(urls={ASM: 500, GSM: 500, T2T: 404, BANDS: 500})
    with pytest.raises(SourceError, match="every surveillance list failed"):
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
    src, _ = site(urls={ACTIONS: b"<html>blocked</html>"})
    with pytest.raises(SourceError, match="not JSON"):
        src.actions("2024-07-08", "2024-07-31", None)
