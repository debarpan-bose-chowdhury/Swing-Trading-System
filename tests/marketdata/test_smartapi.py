"""SmartAPI: login with an in-code TOTP, candles in chunks, scrip master lookups, errors, and no secret anywhere. No socket opens."""

import base64
import json
import logging
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from marketdata.errors import RateLimited, SourceError
from marketdata.providers import smartapi
from marketdata.providers.smartapi import CANDLES, LOGIN, LOGOUT, SCRIP_MASTER, SmartApi, totp
from marketdata.services.ratelimit import Breaker
from tests.marketdata import contract
from tests.marketdata.nse_fakes import NoBucket, Response

FIXTURES = Path(__file__).parent / "fixtures" / "smartapi"
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()  # the RFC 6238 SHA-1 seed, base32 as authenticator apps hold it
ENV = {
    "ANGEL_API_KEY": "FAKE-API-KEY-7f3a",
    "ANGEL_CLIENT_CODE": "FAKECLIENT99",
    "ANGEL_MPIN": "FAKEMPIN4242",
    "ANGEL_TOTP_SECRET": RFC_SECRET,
}
SECRETS = [*ENV.values(), "FAKE-JWT-TOKEN-0001", "FAKE-REFRESH-0001", "FAKE-FEED-0001"]
OK = {"status": True, "message": "SUCCESS", "errorcode": ""}


def ok_json(data=None) -> bytes:
    return json.dumps({**OK, "data": data}).encode()


def weekday_candles(start: str, end: str) -> list:
    out, day = [], date.fromisoformat(start)
    while day <= date.fromisoformat(end):
        if day.weekday() < 5:
            out.append([f"{day.isoformat()}T00:00:00+05:30", 100.0, 101.0, 99.0, 100.5, 1000])
        day += timedelta(days=1)
    return out


class SmartSession:
    """Answers login, logout, candles (from `candles`: a list of bytes/ints served in turn, else weekday candles for the range asked)
    and the scrip master. Every call lands in calls as (url, json body, headers)."""

    def __init__(self, candles=None, logins=None):
        self.candles = list(candles or [])
        self.logins = list(logins or [])
        self.calls: list[tuple[str, dict | None, dict]] = []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((url, json, dict(headers or {})))
        if url == SCRIP_MASTER:
            return Response(200, (FIXTURES / "OpenAPIScripMaster.json").read_bytes())
        if url == LOGIN:
            got = self.logins.pop(0) if self.logins else (FIXTURES / "login.json").read_bytes()
        elif url == LOGOUT:
            got = ok_json("")
        elif url == CANDLES:
            got = self.candles.pop(0) if self.candles else ok_json(weekday_candles(json["fromdate"][:10], json["todate"][:10]))
        else:
            got = 404
        if isinstance(got, tuple):
            return Response(*got)
        return Response(got, b"") if isinstance(got, int) else Response(200, got)

    def urls(self, url: str) -> list:
        return [c for c in self.calls if c[0] == url]


def make(session=None, env=ENV, records=None, clock=lambda: 59.0):
    session = session or SmartSession()
    http = smartapi.client(NoBucket(), Breaker(), records.append if records is not None else None, session=session)
    return SmartApi(http, env=env, clock=clock), session


def error(code: str, message: str = "Something went wrong") -> bytes:
    return json.dumps({"status": False, "message": message, "errorcode": code, "data": None}).encode()


def test_totp_rfc6238_vector():
    assert totp(RFC_SECRET, 59) == "287082"  # RFC 6238 appendix B, SHA-1, T = 59: 94287082
    assert totp(RFC_SECRET, 1111111109) == "081804"  # T = 1111111109: 07081804
    assert totp(RFC_SECRET.lower(), 59) == "287082"  # case and padding as apps show the secret


def test_contract_for_every_port():
    src, _ = make()
    contract.check_daily_bars(src, "2024-01-02", ["SBIN"])
    contract.check_history(src, "SBIN", "2024-01-01", "2024-01-31")
    contract.check_index_bars(src, "NIFTY 50", "2024-01-01", "2024-01-31")
    contract.check_instruments(src, "2026-12-14")
    assert src.whole_market is False
    assert src.limits.symbols_per_call == 1
    assert src.limits.calls_per_second == 3 and src.limits.min_gap_seconds == 0.4
    assert src.credentials == ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_MPIN", "ANGEL_TOTP_SECRET")


def test_login_body_headers_and_lazy_single_login():
    src, session = make()
    src.history("SBIN", "2024-01-01", "2024-01-05")
    src.history("RELIANCE", "2024-01-01", "2024-01-05")
    (url, body, headers), = session.urls(LOGIN)
    assert body == {"clientcode": "FAKECLIENT99", "password": "FAKEMPIN4242", "totp": "287082"}
    assert headers["X-PrivateKey"] == "FAKE-API-KEY-7f3a" and "Authorization" not in headers
    candle_calls = session.urls(CANDLES)
    assert len(candle_calls) == 2
    _, body, headers = candle_calls[0]
    assert headers["Authorization"] == "Bearer FAKE-JWT-TOKEN-0001" and headers["X-PrivateKey"] == "FAKE-API-KEY-7f3a"
    assert body["exchange"] == "NSE" and body["symboltoken"] == "3045" and body["interval"] == "ONE_DAY"
    assert len(session.urls(SCRIP_MASTER)) == 1  # read once per instance


def test_candles_chunked_400_days():
    src, session = make()
    df = src.history("SBIN", "2020-01-01", "2022-03-31")
    spans = [(date.fromisoformat(b["fromdate"][:10]), date.fromisoformat(b["todate"][:10])) for _, b, _ in session.urls(CANDLES)]
    assert spans[0][0] == date(2020, 1, 1) and spans[-1][1] == date(2022, 3, 31)
    assert all((end - start).days + 1 <= 400 for start, end in spans)
    assert all(nxt[0] == prev[1] + timedelta(days=1) for prev, nxt in zip(spans, spans[1:], strict=False))
    assert len(spans) == 3  # 821 days: 400 + 400 + 21
    assert df.date.min() == "2020-01-01" and df.date.max() == "2022-03-31" and df.date.is_unique
    assert df.prev_close.isna().all() and df.value.isna().all()


def test_candle_dates_are_ist_dates_and_prices_raw():
    src, _ = make(SmartSession(candles=[(FIXTURES / "candles_sbin_2024-01.json").read_bytes()]))
    df = src.history("SBIN", "2024-01-01", "2024-01-31")
    assert list(df.date) == ["2024-01-01", "2024-01-02", "2024-01-03"]  # 18:30 UTC on the 2nd is the 3rd in IST
    assert list(df.close) == [643.25, 633.9, 640.05]
    assert list(df.volume) == [8123456, 12345678, 9988776]
    assert set(df.symbol) == {"SBIN"}


def test_series_tokens_and_unknown_symbol():
    src, session = make()
    assert not src.history("ZEEL", "2024-01-01", "2024-01-03").empty  # BE series
    assert not src.history("TINYCO", "2024-01-01", "2024-01-03").empty  # BZ series
    assert [b["symboltoken"] for _, b, _ in session.urls(CANDLES)] == ["17388", "21001"]
    for missing in ("NOSUCH", "BONDX"):  # not listed, or listed only in a series the module doesn't keep
        df = src.history(missing, "2024-01-01", "2024-01-03")
        assert df.empty and tuple(df.columns) == contract.BAR_COLS
    assert src.bars("2024-01-02", ["NOSUCH"]).empty
    assert len(session.urls(CANDLES)) == 2


def test_index_tokens_from_the_scrip_master():
    src, session = make()
    for name in ("NIFTY 50", "Nifty Bank", "SENSEX"):
        df = src.index_bars(name, "2024-01-01", "2024-01-03")
        assert set(df.symbol) == {name}
    assert [(b["exchange"], b["symboltoken"]) for _, b, _ in session.urls(CANDLES)] == [("NSE", "99926000"), ("NSE", "99926009"), ("BSE", "99919000")]
    assert src.index_bars("NO SUCH INDEX", "2024-01-01", "2024-01-03").empty


def test_instruments_from_the_scrip_master():
    src, _ = make()
    got = {i.symbol: i for i in src.instruments("2026-12-14")}
    assert set(got) == {"RELIANCE", "SBIN", "ZEEL", "TINYCO"}  # NSE EQ / BE / BZ only
    assert got["SBIN"].series == "EQ" and got["ZEEL"].series == "BE" and got["TINYCO"].series == "BZ"
    assert got["SBIN"].kind == "equity" and got["SBIN"].segment == "CM"
    assert got["SBIN"].lot_size == 1 and got["SBIN"].tick_size == 0.05  # the scrip master gives tick size in paise
    assert got["RELIANCE"].tick_size == 0.10


def test_missing_credentials_names_vars_only():
    src, session = make(env={"ANGEL_API_KEY": "FAKE-API-KEY-7f3a", "ANGEL_MPIN": "<your mpin>"})
    with pytest.raises(SourceError) as err:
        src.history("SBIN", "2024-01-01", "2024-01-05")
    assert str(err.value) == "smartapi: credentials not set: ANGEL_CLIENT_CODE, ANGEL_MPIN, ANGEL_TOTP_SECRET"
    assert "FAKE-API-KEY-7f3a" not in str(err.value)
    assert not session.urls(LOGIN) and not session.urls(CANDLES)


def test_env_is_read_at_call_time():
    env: dict[str, str] = {}
    src, _ = make(env=env)
    with pytest.raises(SourceError):
        src.history("SBIN", "2024-01-01", "2024-01-05")
    env.update(ENV)
    assert not src.history("SBIN", "2024-01-01", "2024-01-05").empty


@pytest.mark.parametrize(
    "answer",
    [
        error("AB1021", "Too many requests"),
        error("AB1004", "Something Went Wrong, Please Try After Sometime"),
        (200, b"Access denied because of exceeding access rate"),
        (403, b"Access denied because of exceeding access rate"),
    ],
)
def test_rate_limit_codes(answer):
    src, _ = make(SmartSession(candles=[answer]))
    with pytest.raises(RateLimited):
        src.history("SBIN", "2024-01-01", "2024-01-05")


def test_body_error_gives_code_and_message_only():
    assert smartapi.body_error({"status": False, "errorcode": "AB1010", "message": "Invalid Session", "data": {"x": "y"}}) == "AB1010: Invalid Session"
    assert smartapi.body_error({"status": True, "data": []}) is None
    src, _ = make(SmartSession(candles=[error("AB2001", "Internal Error")]))
    with pytest.raises(SourceError, match="AB2001: Internal Error"):
        src.history("SBIN", "2024-01-01", "2024-01-05")


def test_unreadable_answers_are_source_errors():
    src, _ = make(SmartSession(candles=[ok_json([["not a time", 1, 2, 3, 4, 5]])]))
    with pytest.raises(SourceError, match="candles unreadable for SBIN"):
        src.history("SBIN", "2024-01-01", "2024-01-05")
    session = SmartSession()
    session.request = lambda *a, **k: Response(200, b"<html>maintenance</html>")
    with pytest.raises(SourceError, match="scrip master is not a list"):
        make(session)[0].history("SBIN", "2024-01-01", "2024-01-05")


def test_expired_session_logs_in_again_once():
    src, session = make(SmartSession(candles=[error("AG8001", "Invalid Token")]))
    assert not src.history("SBIN", "2024-01-01", "2024-01-05").empty
    assert len(session.urls(LOGIN)) == 2 and len(session.urls(CANDLES)) == 2

    src, session = make(SmartSession(candles=[error("AG8001", "Invalid Token"), error("AG8002", "Token Expired")]))
    with pytest.raises(SourceError, match="AG8002"):
        src.history("SBIN", "2024-01-01", "2024-01-05")
    assert len(session.urls(LOGIN)) == 2 and len(session.urls(CANDLES)) == 2


def test_failed_login_is_a_source_error():
    src, _ = make(SmartSession(logins=[error("AB1050", "Invalid totp")]))
    with pytest.raises(SourceError, match="AB1050"):
        src.history("SBIN", "2024-01-01", "2024-01-05")
    src, _ = make(SmartSession(logins=[ok_json({})]))
    with pytest.raises(SourceError, match="no session token"):
        src.history("SBIN", "2024-01-01", "2024-01-05")


def test_close_logs_out_and_context_manager():
    with make()[0] as src:
        pass
    src, session = make()
    src.close()  # never logged in: nothing to end
    assert not session.urls(LOGOUT)
    with SmartApi(smartapi.client(NoBucket(), Breaker(), None, session=session), env=ENV, clock=lambda: 59.0) as src:
        src.history("SBIN", "2024-01-01", "2024-01-05")
    (url, body, headers), = session.urls(LOGOUT)
    assert body == {"clientcode": "FAKECLIENT99"} and headers["Authorization"] == "Bearer FAKE-JWT-TOKEN-0001"
    src.history("SBIN", "2024-01-01", "2024-01-05")  # logged out: the next call logs in again
    assert len(session.urls(LOGIN)) == 2


def test_secrets_never_leak(caplog):
    caplog.set_level(logging.DEBUG)
    records = []
    src, _ = make(SmartSession(candles=[error("AG8001", "Invalid Token"), ok_json(weekday_candles("2024-01-01", "2024-01-05")),
                                        error("AB1021", "Too many requests")]), records=records)
    texts = [repr(src), str(vars(src).keys())]
    src.history("SBIN", "2024-01-01", "2024-01-05")
    with pytest.raises(RateLimited) as err:
        src.history("SBIN", "2024-01-01", "2024-01-05")
    texts.append(str(err.value))
    src.close()
    texts.append(repr(src))
    with pytest.raises(SourceError) as err:
        make(env={})[0].history("SBIN", "2024-01-01", "2024-01-05")
    texts.append(str(err.value))
    texts += [caplog.text, *(repr(r) for r in records)]
    assert records  # the recorder did see the calls
    leaked = [s for s in SECRETS if any(s in t for t in texts)]
    assert not leaked


def test_no_order_endpoints():
    source = Path(smartapi.__file__).read_text(encoding="utf-8")
    assert not re.search(r"order|gtt|portfolio|holding", source, re.I)
    names = [*dir(SmartApi), *dir(smartapi)]
    assert not [n for n in names if re.search(r"order|gtt|portfolio|holding", n, re.I)]
    assert set(smartapi.ENDPOINTS) == {LOGIN, LOGOUT, CANDLES, SCRIP_MASTER}
