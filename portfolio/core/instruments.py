"""What a record ticker is (ADR 0012). A share bought for delivery, on NSE or BSE, is its NSE symbol: the same shares in the
demat, whichever exchange filled them (a stock listed only on BSE keeps its BSE symbol). Anything else carries a prefix, so its
lots never mix with delivery shares:

- `INTRADAY:<symbol>`: an equity intraday trade (taxed as speculative business income; Angel One squares it off the same day);
- `<exchange>:<tradingsymbol>`: a derivative contract (NFO and BFO futures and options, CDS and BCD currency, MCX, NCDEX and NCO
  commodities), one ticker per contract, e.g. `NFO:NIFTY30DEC2623000CE`.

Only delivery shares can be the strategy's; the others always go to the own part. Those two may be sold short: a sale with nothing
held opens a short position, and later buys close it oldest first. Pure: the standard library only.
"""

import re
from datetime import date, datetime

DERIVATIVE_EXCHANGES = ("NFO", "BFO", "CDS", "BCD", "MCX", "NCDEX", "NCO")
EQUITY_EXCHANGES = ("NSE", "BSE")
INTRADAY = "INTRADAY"
DELIVERY_PRODUCTS = ("DELIVERY", "CNC", "MARGIN")  # MARGIN: shares bought with Angel One's margin funding are still delivery shares
INTRADAY_PRODUCTS = ("INTRADAY", "MIS", "BO", "CO")
CURRENCY, COMMODITY = ("CDS", "BCD"), ("MCX", "NCDEX", "NCO")
_EXPIRY_IN_SYMBOL = re.compile(r"(?=(\d{2}[A-Z]{3}\d{2}))")
# exchanges that trade after the equity close (IST): their tradebook is final only then, and on its expiry day a contract still trades
SESSION_CLOSE = {"CDS": "17:00", "BCD": "17:00", "NCDEX": "21:00", "MCX": "23:55", "NCO": "23:55"}


def exchange_of(ticker: str) -> str | None:
    """The derivative exchange of a contract ticker, else None."""
    head, sep, _ = ticker.partition(":")
    return head if sep and head in DERIVATIVE_EXCHANGES else None


def is_derivative(ticker: str) -> bool:
    return exchange_of(ticker) is not None


def is_intraday(ticker: str) -> bool:
    return ticker.startswith(f"{INTRADAY}:")


def is_delivery(ticker: str) -> bool:
    """A delivery share: the only kind a strategy can hold, reconcile with the holdings, or get a corporate action for."""
    return not (is_derivative(ticker) or is_intraday(ticker))


def can_short(ticker: str) -> bool:
    return not is_delivery(ticker)


def intraday(symbol: str) -> str:
    return f"{INTRADAY}:{symbol}"


def underlying(ticker: str) -> str:
    """The share an intraday ticker trades (a delivery ticker is itself; a contract keeps its whole name)."""
    return ticker.removeprefix(f"{INTRADAY}:")


def contract(exchange: str, tradingsymbol: str) -> str:
    return f"{exchange.upper()}:{tradingsymbol}"


def segment(exchange: str, instrument_type: str, tradingsymbol: str, delivery: bool) -> str:
    """The charges segment of a fill: DELIVERY or INTRADAY for shares; FUT or OPT for equity derivatives; CUR_FUT, CUR_OPT,
    COM_FUT or COM_OPT for currency and commodities. instrument_type: Angel One's (FUTIDX, OPTSTK, ...); when the reply has none,
    a symbol ending in CE or PE is an option."""
    ex = exchange.upper()
    if ex in EQUITY_EXCHANGES:
        return "DELIVERY" if delivery else "INTRADAY"
    kind = instrument_type.upper()[:3] if instrument_type else ("OPT" if tradingsymbol.upper().endswith(("CE", "PE")) else "FUT")
    kind = "OPT" if kind == "OPT" else "FUT"
    return f"CUR_{kind}" if ex in CURRENCY else f"COM_{kind}" if ex in COMMODITY else kind


def expiry(raw: object, tradingsymbol: str) -> str:
    """A contract's expiry as an ISO date, from the reply's expirydate (26DEC2026, 2026-12-26 or 26-Dec-2026), else from the
    date in its trading symbol (NIFTY26DEC2623000CE); "" when neither reads."""
    text = str(raw or "").strip()
    for fmt in ("%d%b%Y", "%Y-%m-%d", "%d-%b-%Y", "%d%b%y"):
        try:
            return datetime.strptime(text.title() if "%b" in fmt else text, fmt).date().isoformat()
        except ValueError:
            continue
    for found in _EXPIRY_IN_SYMBOL.finditer(tradingsymbol.upper()):  # 360ONE26DEC26FUT: the first candidate, 60ONE26, is no date
        try:
            return datetime.strptime(found.group(1).title(), "%d%b%y").date().isoformat()
        except ValueError:
            continue
    return ""


def expired(expiry_day: str, day: str, ticker: str = "") -> bool:
    """Whether a contract with that expiry has expired by the sync on day. The sync runs after the equity close, so an NFO or BFO
    contract's own expiry day counts; one on an exchange that trades into the evening (SESSION_CLOSE) still trades that day, so
    it expires the day after. A contract with no known expiry never expires here: reconcile closes it when Angel One stops
    showing it."""
    if not expiry_day:
        return False
    late = exchange_of(ticker) in SESSION_CLOSE
    return date.fromisoformat(expiry_day) < date.fromisoformat(day) if late else date.fromisoformat(expiry_day) <= date.fromisoformat(day)


def is_option(ticker: str) -> bool:
    """A contract whose symbol ends in CE or PE (it can expire worthless; a future settles at its price)."""
    return is_derivative(ticker) and ticker.upper().endswith(("CE", "PE"))
