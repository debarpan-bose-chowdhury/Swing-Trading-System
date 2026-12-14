"""Angel One SmartAPI, read-only market data: daily candles per stock and index, and the scrip master's instruments.

A port of app.analyst.broker (routes, the client headers, the in-code TOTP, the session error codes) without the official SDK,
which looks up the public IP at import and writes request headers to its log. Four endpoints exist here and no other: login
(loginByPassword), logout, getCandleData and the scrip master file. Nothing here can trade or read the account.

Secrets come from ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_MPIN and ANGEL_TOTP_SECRET in the env mapping, read when a call needs them.
They, the session token and the TOTP never reach a log, an exception, a call record or a repr: the API key and the bearer token travel
in headers HttpClient redacts (X-PrivateKey, Authorization), and SmartAPI's error answers give only their code and message.

A refused login is never repeated: it latches the instance (every later call raises Paused, which the router neither retries nor
asks again this run), so a wrong MPIN can't lock the account. The one exception, as app.analyst.broker: an invalid TOTP (AB1050) waits
for the next 30 s step and tries once more. A session error (AG8001, AG8002, AB8051) logs in again once per instance; another one
after that latches too. A malformed ANGEL_TOTP_SECRET latches without any login.

Candle dates are the IST date of each candle's timestamp; prices are raw. Requests go in chunks of at most 400 days. The scrip master
gives tick sizes in paise; Instrument.tick_size is in rupees.
"""

import base64
import hmac
import json
import os
import struct
import time
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from marketdata.core.models import BAR_COLS, Instrument, SourceLimits
from marketdata.errors import BodyError, Paused, SourceError
from marketdata.providers.http import HttpClient

NAME = "smartapi"
ROOT = "https://apiconnect.angelone.in"
LOGIN = ROOT + "/rest/auth/angelbroking/user/v1/loginByPassword"
LOGOUT = ROOT + "/rest/secure/angelbroking/user/v1/logout"
CANDLES = ROOT + "/rest/secure/angelbroking/historical/v1/getCandleData"
SCRIP_MASTER = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
ENDPOINTS = (LOGIN, LOGOUT, CANDLES, SCRIP_MASTER)

CREDENTIALS = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_MPIN", "ANGEL_TOTP_SECRET")
# Client headers as app/config/analyst.json's broker block sets them; SmartAPI wants them present, not true.
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-UserType": "USER", "X-SourceID": "WEB",
           "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1", "X-MACAddress": "00:00:00:00:00:00"}
SESSION_ERRORS = {"AG8001", "AG8002", "AB8051"}  # invalid or expired token: log in again once
INVALID_TOTP = {"AB1050"}  # wait for the next TOTP step and try once more
TOTP_STEP = 30
SERIES = ("EQ", "BE", "BZ")  # scrip master symbols carry the series as a suffix, e.g. SBIN-EQ
CHUNK_DAYS = 400
IST = timezone(timedelta(hours=5, minutes=30))


def totp(secret: str, now: float, digits: int = 6, step: int = TOTP_STEP) -> str:
    """RFC 6238 time-based one-time password (HMAC-SHA1) from a base32 secret, as app.analyst.broker.totp. Whitespace and hyphens
    are dropped and case ignored, as authenticator apps show secrets; a secret that still isn't base32 raises ValueError."""
    clean = "".join(secret.split()).replace("-", "").upper()
    key = base64.b32decode(clean + "=" * (-len(clean) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(now // step)), "sha1").digest()  # NOSONAR: RFC 6238 and authenticator apps use SHA-1
    offset = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 10**digits).zfill(digits)


def body_error(data) -> str | None:
    """HttpClient's body_error hook: "<code>: <message>" for a SmartAPI answer whose status isn't true ({"status": false, "errorcode"}
    or the gateway's {"success": false, "errorCode"}), else None."""
    if not isinstance(data, dict) or data.get("status") is True:
        return None
    return f"{data.get('errorcode') or data.get('errorCode') or 'no code'}: {str(data.get('message') or '')[:200]}"


def client(bucket, breaker, on_call=None, session=None, timeout: float = 30) -> HttpClient:
    """The HttpClient for SmartAPI: its body_error hook set and no secret header (those go per call)."""
    return HttpClient(NAME, bucket, breaker, on_call, {}, timeout, session, body_error=body_error)


def _unset(value: str | None) -> bool:
    return value is None or not value.strip() or value.strip().startswith("<")


def _empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=object if c in ("symbol", "date") else float) for c in BAR_COLS})


def _norm(name: str) -> str:
    return " ".join(name.split()).upper()


def _code(error: SourceError) -> str:
    return error.reason.split(":", 1)[0].strip()


def _ist_date(stamp) -> str:
    """The IST date of a candle timestamp; one without an offset is IST already."""
    when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    return (when if when.tzinfo else when.replace(tzinfo=IST)).astimezone(IST).date().isoformat()


class SmartApi:
    """DailyBars (per stock), IndexBars and Instruments from SmartAPI. Logs in once, at the first call that needs it; close() (or
    leaving a with block) logs out."""

    name = NAME
    credentials = CREDENTIALS
    whole_market = False

    def __init__(self, http, env: Mapping[str, str] = os.environ, clock=None, *, sleep=None, limits: SourceLimits | None = None):
        self.http, self.env, self._clock, self._sleep = http, env, clock, sleep
        self.limits = limits or SourceLimits(calls_per_second=3.0, min_gap_seconds=0.4, symbols_per_call=1)
        self._jwt: str | None = None
        self._refused: str | None = None  # why the instance is latched: no login, no call, for the rest of the run
        self._relogged = False
        self._scrips: list[dict] | None = None
        self._tokens: dict[str, str] | None = None  # scrip master symbol -> token, NSE rows

    def __repr__(self) -> str:
        return f"SmartApi(logged_in={self._jwt is not None})"

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- DailyBars ------------------------------------------------------------------------------------------------
    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        """BAR_COLS for one session, one candle request per symbol. A per-stock source: symbols must be given."""
        if symbols is None:
            raise SourceError(NAME, "bars need a symbol list: SmartAPI answers one stock a call")
        frames = [self.history(symbol, day, day) for symbol in symbols]
        return pd.concat([f for f in frames if not f.empty], ignore_index=True) if any(not f.empty for f in frames) else _empty()

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """BAR_COLS for one stock (EQ, else BE, else BZ series); an empty frame for a symbol the scrip master doesn't list."""
        found = self._equity_token(symbol)
        return _empty() if found is None else self._candles(symbol, *found, start, end)

    # --- IndexBars ------------------------------------------------------------------------------------------------
    def index_bars(self, name: str, start: str, end: str) -> pd.DataFrame:
        """BAR_COLS for an index named as the scrip master's AMXIDX rows name it (case and spacing ignored), e.g. NIFTY 50, SENSEX."""
        want = _norm(name)
        for row in self._scrip_rows():
            if row.get("instrumenttype") == "AMXIDX" and _norm(str(row.get("symbol", ""))) == want:
                return self._candles(name, row.get("exch_seg", "NSE"), str(row["token"]), start, end)
        return _empty()

    # --- Instruments ----------------------------------------------------------------------------------------------
    def instruments(self, as_of: str) -> list[Instrument]:
        """NSE stocks in series EQ, BE and BZ (one per symbol, EQ first). The scrip master lists today's instruments, with no dates."""
        best: dict[str, tuple[int, Instrument]] = {}
        for row in self._scrip_rows():
            if row.get("exch_seg") != "NSE" or "-" not in str(row.get("symbol", "")):
                continue
            symbol, series = str(row["symbol"]).rsplit("-", 1)
            if series not in SERIES or (symbol in best and best[symbol][0] <= SERIES.index(series)):
                continue
            inst = Instrument(symbol=symbol, kind="equity", segment="CM", series=series, lot_size=_int(row.get("lotsize")),
                              tick_size=_paise(row.get("tick_size")))
            best[symbol] = (SERIES.index(series), inst)
        return [inst for _, inst in best.values()]

    # --- session --------------------------------------------------------------------------------------------------
    def close(self) -> None:
        """Log out, best effort: a failed logout only means the session ends at midnight."""
        if self._jwt is None:
            return
        try:
            self._send(LOGOUT, {"clientcode": self._secret("ANGEL_CLIENT_CODE")})
        except SourceError:
            pass
        finally:
            self._jwt = None

    def _secrets(self) -> dict[str, str]:
        missing = [n for n in CREDENTIALS if _unset(self.env.get(n))]
        if missing:
            raise SourceError(NAME, f"credentials not set: {', '.join(missing)}")
        return {n: self.env[n].strip() for n in CREDENTIALS}

    def _secret(self, name: str) -> str:
        return self._secrets()[name]

    def _headers(self) -> dict:
        headers = {**HEADERS, "X-PrivateKey": self._secret("ANGEL_API_KEY")}
        if self._jwt is not None:
            headers["Authorization"] = f"Bearer {self._jwt}"
        return headers

    def _check(self) -> None:
        if self._refused is not None:
            raise Paused(NAME, self._refused)

    def _latch(self, reason: str) -> Paused:
        self._refused, self._jwt = reason, None
        return Paused(NAME, reason)

    def _login(self) -> None:
        """loginByPassword. A refusal (an error answer that isn't a rate limit, or no token) latches; an invalid TOTP first waits for
        the next step and tries once more. Rate limits and transport errors are raised as they are, for the router to retry."""
        self._check()
        secrets, clock = self._secrets(), self._clock or time.time
        now = clock()
        for attempt in range(2):
            try:
                code = totp(secrets["ANGEL_TOTP_SECRET"], now)
            except ValueError:
                code = None
            if code is None:  # raised outside the except, so the decoder's error is not chained
                self._latch("ANGEL_TOTP_SECRET is not valid base32")
                raise SourceError(NAME, self._refused) from None
            self._jwt = None
            try:
                data = self._send(LOGIN, {"clientcode": secrets["ANGEL_CLIENT_CODE"], "password": secrets["ANGEL_MPIN"], "totp": code})
            except BodyError as exc:  # rate limits are RateLimited, not BodyError: raised as they are
                refused = _code(exc)
            else:
                token = data.get("jwtToken") if isinstance(data, dict) else None
                if token:
                    self._jwt = token  # memory only
                    return
                refused = "no session token"
            if attempt or refused not in INVALID_TOTP:
                break
            step = (int(now // TOTP_STEP) + 1) * TOTP_STEP
            (self._sleep or time.sleep)(step - now)
            now = max(clock(), step)
        raise self._latch(f"login refused: {refused}")

    def _post(self, url: str, body: dict):
        """POST with the session. A session error logs in again and repeats the call, once per instance; another one latches."""
        self._check()
        while True:
            if self._jwt is None:
                self._login()
            try:
                return self._send(url, body)
            except BodyError as exc:
                code = _code(exc)
                if code not in SESSION_ERRORS:
                    raise
            if self._relogged:
                raise self._latch(f"session refused after a re-login: {code}")
            self._relogged, self._jwt = True, None

    def _send(self, url: str, body: dict):
        """One POST: the answer's data. body_error is checked here too, in case the HttpClient was built without the hook."""
        answer = self.http.post_json(url, body, self._headers())
        error = body_error(answer)
        if error:
            raise BodyError(NAME, error)
        return answer.get("data") if isinstance(answer, dict) else None

    # --- candles and scrips ---------------------------------------------------------------------------------------
    def _candles(self, symbol: str, exchange: str, token: str, start: str, end: str) -> pd.DataFrame:
        rows: list[list] = []
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        while first <= last:
            stop = min(first + timedelta(days=CHUNK_DAYS - 1), last)
            body = {"exchange": exchange, "symboltoken": token, "interval": "ONE_DAY",
                    "fromdate": f"{first.isoformat()} 00:00", "todate": f"{stop.isoformat()} 23:59"}
            rows.extend(self._post(CANDLES, body) or [])
            first = stop + timedelta(days=1)
        if not rows:
            return _empty()
        try:
            df = pd.DataFrame([r[:6] for r in rows], columns=["stamp", "open", "high", "low", "close", "volume"])
            df.insert(0, "date", [_ist_date(s) for s in df.stamp])
        except (TypeError, ValueError) as exc:
            raise SourceError(NAME, f"candles unreadable for {symbol}: {type(exc).__name__}") from None
        df = df[(df.date >= start) & (df.date <= end)].drop_duplicates("date", keep="last").sort_values("date", ignore_index=True)
        out = pd.DataFrame({"symbol": symbol, "date": df.date})
        for col in ("open", "high", "low", "close", "volume"):
            out[col] = pd.to_numeric(df[col], errors="coerce")
        for col in ("prev_close", "value", "open_interest"):
            out[col] = float("nan")
        return out[list(BAR_COLS)]

    def _scrip_rows(self) -> list[dict]:
        self._check()
        if self._scrips is None:
            try:
                data = json.loads(self.http.get(SCRIP_MASTER))
            except ValueError:
                data = None
            if not isinstance(data, list):
                raise SourceError(NAME, "scrip master is not a list")
            self._scrips = [r for r in data if isinstance(r, dict)]
        return self._scrips

    def _equity_token(self, symbol: str) -> tuple[str, str] | None:
        """("NSE", token) for the stock's EQ row, else BE, else BZ."""
        if self._tokens is None:
            rows = (r for r in self._scrip_rows() if r.get("exch_seg") == "NSE" and "token" in r)
            self._tokens = {}
            for row in rows:
                self._tokens.setdefault(str(row.get("symbol", "")), str(row["token"]))
        for series in SERIES:
            if f"{symbol}-{series}" in self._tokens:
                return "NSE", self._tokens[f"{symbol}-{series}"]
        return None


def _int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _paise(value) -> float | None:
    try:
        return round(float(value) / 100, 4) if float(value) > 0 else None
    except (TypeError, ValueError):
        return None
