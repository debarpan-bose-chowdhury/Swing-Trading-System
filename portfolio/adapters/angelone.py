"""Read-only Angel One SmartAPI client: login, holdings, positions, tradebook, funds. No order or GTT call exists here. And the
pure readers of its replies: the day's fills of every instrument (`tradebook_rows`), the delivery shares held on NSE and BSE
(`observed_positions`), the open contracts (`observed_contracts`), Angel One's last prices (`last_prices`) and its cash
(`available_cash`).

A thin client over `requests` instead of the official SDK, which looks up the public IP over the network at import time,
creates a `logs/` folder in the working directory and writes request headers (API key, bearer token) to its log on errors.
Endpoints and field names come from the SDK source and SmartAPI documentation excerpts; `python -m portfolio probe`
confirms them against the real account. Secrets, tokens and TOTP codes are never logged; only routes and error codes are.
"""

import base64
import hashlib
import hmac
import json
import logging
import math
import random
import re
import struct
import time
from collections.abc import Container

import requests

from portfolio.core import instruments

ROOT = "https://apiconnect.angelone.in"
ROUTES = {
    "login": ("POST", "/rest/auth/angelbroking/user/v1/loginByPassword"),
    "logout": ("POST", "/rest/secure/angelbroking/user/v1/logout"),
    "holdings": ("GET", "/rest/secure/angelbroking/portfolio/v1/getHolding"),
    "positions": ("GET", "/rest/secure/angelbroking/order/v1/getPosition"),
    "tradebook": ("GET", "/rest/secure/angelbroking/order/v1/getTradeBook"),
    "funds": ("GET", "/rest/secure/angelbroking/user/v1/getRMS"),
}
# Fields the portfolio sync relies on (SmartAPI documentation excerpts; UNVERIFIED until the probe has been run).
EXPECTED = {
    "holdings": ["tradingsymbol", "quantity", "t1quantity", "averageprice", "ltp", "product"],
    "positions": ["tradingsymbol", "producttype", "netqty"],
    "tradebook": ["tradingsymbol", "producttype", "exchange", "transactiontype", "fillprice", "fillsize", "fillid", "filltime", "orderid"],
    "funds": ["availablecash"],
}
BROKER_SECRETS = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_MPIN", "ANGEL_TOTP_SECRET")
INVALID_TOTP = {"AB1050"}
TOKEN_ERRORS = {"AG8001", "AG8002", "AB8051"}
RETRYABLE = {"AB1004", "AB1021"}
RATE_TEXT = "exceeding access rate"


class BrokerError(Exception):
    def __init__(self, code: str, route: str):
        super().__init__(f"{route}: {code}")  # never the response body or headers
        self.code, self.route = code, route


class LoginFailed(Exception):
    pass


def totp(secret: str, now: float | None = None, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 time-based one-time password (HMAC-SHA1), from a base32 secret."""
    key = base64.b32decode(secret.replace(" ", "").upper() + "=" * (-len(secret.replace(" ", "")) % 8))
    digest = hmac.new(
        key, struct.pack(">Q", int((time.time() if now is None else now) // step)), "sha1"
    ).digest()  # NOSONAR: HMAC-SHA1 is what RFC 6238 and authenticator apps require
    offset = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 10**digits).zfill(digits)


class AngelOne:
    def __init__(self, cfg: dict, secrets: dict, log: logging.Logger, session=None, sleep=time.sleep, clock=time.monotonic):
        self.c, self.secrets, self.log = cfg["broker"], secrets, log
        self.session, self.sleep, self.clock = session or requests.Session(), sleep, clock
        self.jwt: str | None = None
        self.last_call: float | None = None
        self.relogged = False

    # --- transport -----------------------------------------------------------------------------------------
    def _headers(self) -> dict:
        h = {
            "Content-Type": "application/json", "Accept": "application/json", "X-UserType": "USER", "X-SourceID": "WEB",
            "X-ClientLocalIP": self.c["clientLocalIp"], "X-ClientPublicIP": self.c["clientPublicIp"],
            "X-MACAddress": self.c["clientMacAddress"], "X-PrivateKey": self.secrets["ANGEL_API_KEY"],
        }
        if self.jwt:
            h["Authorization"] = f"Bearer {self.jwt}"
        return h

    def _once(self, route: str, body: dict | None):
        if self.last_call is not None:
            self.sleep(max(0.0, self.c["minCallGapSeconds"] - (self.clock() - self.last_call)))
        method, path = ROUTES[route]
        try:
            r = self.session.request(method, ROOT + path, headers=self._headers(), timeout=self.c["timeoutSeconds"],
                                     data=json.dumps(body) if body is not None else None)
        finally:
            self.last_call = self.clock()
        try:
            data = r.json()
        except ValueError:
            raise BrokerError("RATE_LIMITED" if RATE_TEXT in r.text.lower() else f"HTTP_{r.status_code}", route) from None
        if not isinstance(data, dict):  # JSON but not an object (a list, a text, a number): not a SmartAPI reply
            raise BrokerError("NOT_AN_OBJECT", route)
        if data.get("status") is not True:  # the text "false" is no success
            raise BrokerError(str(data.get("errorcode") or f"HTTP_{r.status_code}"), route)
        return data.get("data")

    def _call(self, route: str, body: dict | None = None):
        """One request with retries (timeouts, rate limits, AB1004/AB1021) and a single re-login on token errors."""
        attempt = 0
        while True:
            try:
                return self._once(route, body)
            except BrokerError as e:
                if e.code in TOKEN_ERRORS and not self.relogged and route != "login":
                    self.relogged = True
                    self.log.warning("%s: %r; logging in again once", route, e.code)
                    self.login()
                    continue
                if e.code not in RETRYABLE | {"RATE_LIMITED"} or attempt >= self.c["maxRetries"]:
                    raise
                self.log.warning("%s: %r; retry %d", route, e.code, attempt + 1)
            except requests.RequestException as e:
                if attempt >= self.c["maxRetries"]:
                    raise BrokerError(type(e).__name__, route) from None
                self.log.warning("%s: %s; retry %d", route, type(e).__name__, attempt + 1)
            backoff = self.c["backoffSeconds"]
            self.sleep(backoff[min(attempt, len(backoff) - 1)] + random.SystemRandom().random())
            attempt += 1

    # --- session ---------------------------------------------------------------------------------------------
    def login(self) -> None:
        """loginByPassword with client code, MPIN and a fresh TOTP; an invalid TOTP is retried after a pause."""
        for attempt in range(self.c["loginAttempts"]):
            body = {"clientcode": self.secrets["ANGEL_CLIENT_CODE"], "password": self.secrets["ANGEL_MPIN"],
                    "totp": totp(self.secrets["ANGEL_TOTP_SECRET"])}
            try:
                data = self._call("login", body)
            except BrokerError as e:
                if e.code in INVALID_TOTP and attempt + 1 < self.c["loginAttempts"]:
                    self.log.warning("login: invalid TOTP; waiting %ds for a fresh code", self.c["loginRetryGapSeconds"])
                    self.sleep(self.c["loginRetryGapSeconds"])
                    continue
                raise LoginFailed(f"broker login failed: {e.code}") from None
            if not isinstance(data, dict) or not data.get("jwtToken"):
                raise LoginFailed("broker login returned no token")
            self.jwt = data["jwtToken"]  # kept in memory only
            return
        raise LoginFailed("broker login failed: invalid TOTP")

    def logout(self) -> None:
        if not self.jwt:
            return
        try:
            self._once("logout", {"clientcode": self.secrets["ANGEL_CLIENT_CODE"]})
        except Exception:  # best effort; the session ends at midnight anyway
            self.log.info("logout skipped")

    # --- read endpoints --------------------------------------------------------------------------------------
    def _rows(self, route: str) -> list[dict]:
        """The reply's rows: a list of objects, or a getAllHolding-style object with its list under "holdings"; no data is no rows.
        Anything else is BrokerError NOT_A_LIST, so the sync counts that endpoint as failed and still fetches the others."""
        data = self._call(route)
        if isinstance(data, dict) and isinstance(data.get("holdings"), list):  # getAllHolding-style wrapper
            data = data["holdings"]
        elif isinstance(data, dict) and "holdings" in data and data["holdings"] is None and data.get("totalholding") is None:
            data = None  # the wrapper of an empty demat: no list and no totals
        if data is None or data == "":
            return []
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise BrokerError("NOT_A_LIST", route)
        return data

    def holdings(self) -> list[dict]:
        return self._rows("holdings")

    def positions(self) -> list[dict]:
        return self._rows("positions")

    def tradebook(self) -> list[dict]:
        return self._rows("tradebook")

    def funds(self) -> dict:
        return self._call("funds") or {}


# --- reading the replies ---------------------------------------------------------------------------------------
SERIES_SUFFIX = re.compile(r"-[A-Z]{2}$")  # Angel One trading symbols carry the series, e.g. TATASTEEL-EQ


TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d:[0-5]\d")
LARGEST = 1e12  # no quantity or price comes near it; a bigger number would overflow an average or a value


def number(row: dict, field: str, what: str, *, whole: bool = False, above_zero: bool = True, zero: bool = False) -> float:
    """row[field] as a finite number: ValueError naming what (the row) and the field for one that is missing, not a number,
    infinite or NaN, below 0 (or at 0 unless zero), or, when whole, not a whole number. above_zero False allows any sign (a net
    quantity)."""
    v = row.get(field)
    try:
        if isinstance(v, bool) or v is None or v == "":
            raise TypeError
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what}: {field} is {v!r}, not a number") from None
    if not math.isfinite(x) or abs(x) > LARGEST:
        raise ValueError(f"{what}: {field} is {v!r}, not a finite number of a sensible size")
    if above_zero and (x < 0 or (x == 0 and not zero)):
        raise ValueError(f"{what}: {field} is {v!r}, not a number above 0")
    if whole and x != int(x):
        raise ValueError(f"{what}: {field} is {v!r}, not a whole number")
    return x


def text(row: dict, field: str, what: str) -> str:
    """row[field] as non-empty text: ValueError naming what and the field otherwise."""
    v = row.get(field)
    if v is None or isinstance(v, (bool, dict, list)) or not str(v).strip():
        raise ValueError(f"{what}: {field} is {v!r}, not a name")
    return str(v).strip()


def _fields_on_every_row(kind: str, rows: list[dict]) -> None:
    """ValueError naming the first row of kind (holdings, positions) that lacks a field the readers rely on (EXPECTED)."""
    for i, r in enumerate(rows, 1):
        if missing := [f for f in EXPECTED[kind] if f not in r]:
            raise ValueError(f"{kind} row {i}: field(s) not found: {', '.join(missing)}; run the probe and fix the mapping")


def nse_symbol(tradingsymbol: str, known: Container[str]) -> str:
    """The NSE symbol of a broker trading symbol: itself when known (a hyphenated symbol such as BAJAJ-AUTO), else with its
    series suffix stripped (TATASTEEL-EQ -> TATASTEEL). known: the market data store's symbols."""
    return tradingsymbol if tradingsymbol in known else SERIES_SUFFIX.sub("", tradingsymbol)


def ticker_of(row: dict, known: Container[str]) -> tuple[str, str, bool]:
    """(record ticker, exchange, delivery) of a tradebook or positions row (portfolio.core.instruments): a delivery share on NSE or
    BSE is its NSE symbol, an intraday trade INTRADAY:<symbol>, a contract <exchange>:<tradingsymbol>."""
    exchange, symbol = str(row.get("exchange") or "NSE").upper(), str(row["tradingsymbol"])
    if exchange in instruments.DERIVATIVE_EXCHANGES:
        return instruments.contract(exchange, symbol), exchange, False
    share = nse_symbol(symbol, known)
    delivery = str(row.get("producttype") or "DELIVERY").upper() not in instruments.INTRADAY_PRODUCTS
    return (share if delivery else instruments.intraday(share)), exchange, delivery


def tradebook_rows(rows: list[dict], day: str, known: Container[str]) -> list[dict]:
    """The day's tradebook rows, every instrument, as plain fills: key, day, ticker, broker_symbol, side, qty, price, fill_time,
    order_id, exchange, segment (the charges segment) and, for a contract, expiry. ValueError naming the fields a reply lacks (run
    `python -m portfolio check` and the probe). The key is the broker's fill id (`FILL-<day>-<fillid>`), or the first 16 hex of a
    hash of the order id, time, quantity and price when it has none, so a rerun finds the same fill. Two fills with no id and the
    same order, time, quantity and price get one key and the second is skipped; reconcile then books the shares. A row of an
    exchange this reader does not know is left out (named by the sync's digest through `unknown_exchanges`)."""
    fills = []
    for i, r in enumerate(rows, 1):
        if missing := [f for f in EXPECTED["tradebook"] if f not in r]:  # every row: a later one can lack a field too
            raise ValueError(f"tradebook row {i}: field(s) not found: {', '.join(missing)}; run the probe and fix the mapping")
        exchange = str(r["exchange"]).upper()
        if exchange not in (*instruments.EQUITY_EXCHANGES, *instruments.DERIVATIVE_EXCHANGES):
            continue
        what = f"tradebook row {i} (fill {r['fillid'] or '-'}, order {r['orderid'] or '-'})"
        text(r, "tradingsymbol", what)
        side = str(r["transactiontype"] or "").upper()
        if side not in ("BUY", "SELL"):
            raise ValueError(f"{what}: transactiontype is {r['transactiontype']!r}, not BUY or SELL")
        ticker, exchange, delivery = ticker_of(r, known)
        price_zero = instruments.is_derivative(ticker)  # an option can trade at 0
        qty = int(number(r, "fillsize", what, whole=True))
        price, when = number(r, "fillprice", what, zero=price_zero), str(r["filltime"] or "")
        fid = str(r["fillid"] or "") or hashlib.sha256(f"{r['orderid']}|{when}|{qty}|{price}".encode()).hexdigest()[:16]
        symbol = str(r["tradingsymbol"])
        fill = {"key": f"FILL-{day}-{fid}", "day": day, "ticker": ticker, "broker_symbol": symbol, "side": side,
                "qty": qty, "price": price, "fill_time": f"{day}T{when}+05:30" if TIME.fullmatch(when) else "", "order_id": str(r["orderid"] or ""),
                "exchange": exchange, "segment": instruments.segment(exchange, str(r.get("instrumenttype") or ""), symbol, delivery)}
        if instruments.is_derivative(ticker):
            fill["expiry"] = instruments.expiry(r.get("expirydate"), symbol)
        fills.append(fill)
    return fills


def unknown_exchanges(rows: list[dict]) -> list[str]:
    """The exchanges of tradebook rows tradebook_rows leaves out."""
    known = (*instruments.EQUITY_EXCHANGES, *instruments.DERIVATIVE_EXCHANGES)
    return sorted({str(r.get("exchange")).upper() for r in rows if str(r.get("exchange")).upper() not in known})


def observed_positions(holdings: list[dict], positions: list[dict], qty_fields: list[str],
                       known: Container[str]) -> dict[str, tuple[int, float]]:
    """ticker -> (quantity, average price) of the delivery shares the broker reports, NSE and BSE together (the same shares in the
    demat; both parts are recorded). Holdings first; shares bought today that holdings do not show yet come from the DELIVERY
    position's net quantity, NSE and BSE added. qty_fields: the holdings fields that count (`quantity`, and `t1quantity` once
    the T+1 rule is confirmed on the account)."""
    out: dict[str, tuple[int, float]] = {}
    for i, h in enumerate(holdings, 1):
        if missing := [f for f in ["tradingsymbol", "averageprice", *qty_fields] if f not in h]:  # every row, as the tradebook
            raise ValueError(f"holdings row {i}: field(s) not found: {', '.join(missing)}; run the probe and fix the mapping")
        if str(h.get("exchange") or "NSE").upper() not in instruments.EQUITY_EXCHANGES:
            continue
        what = f"holdings row {i} ({h.get('tradingsymbol')!r})"
        t = nse_symbol(text(h, "tradingsymbol", what), known)
        # the first field (quantity) must be a number; a later one (t1quantity) may be empty, which counts as 0
        qty = int(sum(number(h, f, what, whole=True, zero=True) for n, f in enumerate(qty_fields) if n == 0 or h.get(f) not in (None, "")))
        if qty > 0:
            q0, a0 = out.get(t, (0, 0.0))
            out[t] = (q0 + qty, (q0 * a0 + qty * number(h, "averageprice", what, zero=True)) / (q0 + qty))
    _fields_on_every_row("positions", positions)
    net: dict[str, int] = {}
    bought: dict[str, tuple[int, float]] = {}
    for p in positions:
        if str(p.get("exchange") or "NSE").upper() not in instruments.EQUITY_EXCHANGES:
            continue
        if str(p["producttype"]).upper() not in instruments.DELIVERY_PRODUCTS:
            continue
        what = f"positions row {p.get('tradingsymbol')!r}"
        t = nse_symbol(text(p, "tradingsymbol", what), known)
        if t in out:
            continue
        qty = int(number(p, "netqty", what, whole=True, above_zero=False))
        net[t] = net.get(t, 0) + qty  # bought on NSE and sold on BSE today nets to what is left, signs and all
        if qty > 0:
            q0, a0 = bought.get(t, (0, 0.0))
            # a buy and a partial sale at a profit the same day can make the net price negative: the first above 0 counts
            prices = [number(p, f, what, above_zero=False) for f in ("avgnetprice", "averageprice") if p.get(f) not in (None, "")]
            price = next((x for x in prices if x > 0), 0.0)
            bought[t] = (q0 + qty, (q0 * a0 + qty * price) / (q0 + qty))
    return {**out, **{t: (q, bought[t][1]) for t, q in net.items() if q > 0 and t in bought}}


def observed_contracts(positions: list[dict]) -> dict[str, tuple[int, str]]:
    """<exchange>:<tradingsymbol> -> (net quantity, expiry) of every derivative position the broker reports, short ones below 0.
    A contract squared off today is in the reply at 0."""
    _fields_on_every_row("positions", positions)
    out: dict[str, tuple[int, str]] = {}
    for p in positions:
        exchange = str(p.get("exchange") or "").upper()
        if exchange not in instruments.DERIVATIVE_EXCHANGES:
            continue
        what = f"positions row {p.get('tradingsymbol')!r}"
        symbol = text(p, "tradingsymbol", what)
        t = instruments.contract(exchange, symbol)
        qty = int(number(p, "netqty", what, whole=True, above_zero=False))
        q0, _ = out.get(t, (0, ""))
        out[t] = (q0 + qty, instruments.expiry(p.get("expirydate"), symbol))
    return out


def available_cash(funds: object) -> float:
    """The account's cash in a funds (getRMS) reply: `availablecash`, which Angel One's staff call the available fund balance
    (UNVERIFIED against the account until a sync has read it). ValueError when the reply is not an object or lacks a number there."""
    if not isinstance(funds, dict):
        raise ValueError("no funds reply that reads")
    return number(funds, "availablecash", "funds", above_zero=False)


def last_prices(replies: list[list[dict]], known: Container[str]) -> dict[str, float]:
    """ticker -> Angel One's last price from holdings and positions replies (newest first: the first price of a ticker wins):
    a share by its NSE symbol, a contract by <exchange>:<tradingsymbol>. A price of 0 counts for a contract (an option worth
    nothing) and is skipped for a share (no price)."""
    out: dict[str, float] = {}
    for rows in replies:
        for row in rows:
            if not row.get("tradingsymbol") or row.get("ltp") in (None, "") or isinstance(row["ltp"], bool):
                continue
            try:
                price = float(row["ltp"])
            except (TypeError, ValueError):
                continue
            exchange = str(row.get("exchange") or "NSE").upper()
            if not 0 <= price <= LARGEST or (price == 0 and exchange not in instruments.DERIVATIVE_EXCHANGES):
                continue
            name = (instruments.contract(exchange, str(row["tradingsymbol"])) if exchange in instruments.DERIVATIVE_EXCHANGES
                    else nse_symbol(str(row["tradingsymbol"]), known))
            out.setdefault(name, price)
    return out
