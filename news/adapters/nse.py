"""NSE's corporate announcements: what the company itself filed."""

from datetime import datetime
from urllib.parse import urlencode

from news.adapters import web
from news.core.judge import window
from news.core.models import Claim, Item
from news.errors import Unavailable

HOME = "https://www.nseindia.com/"  # its cookies come first (web.get)
URL = HOME + "api/corporate-announcements?"
PAUSE_SECONDS = 1.0


def nse(claim: Claim) -> list[Item]:
    """The company's own announcements. They are its own, so its symbol is put before each text."""
    start, end = window(claim)
    query = {"index": "equities", "symbol": claim.symbol, "from_date": f"{start:%d-%m-%Y}", "to_date": f"{end:%d-%m-%Y}"}
    day = lambda r: datetime.strptime(str(r["an_dt"])[:11], "%d-%b-%Y").date().isoformat()
    text = lambda r: f"{claim.symbol}: {r.get('desc') or ''}. {r.get('attchmntText') or ''}"
    rows = web.get(URL + urlencode(query), PAUSE_SECONDS, HOME).json()
    if not isinstance(rows, list):
        raise Unavailable(f"NSE: no list of announcements in the answer (a {type(rows).__name__})")
    return web.readable(rows, lambda r: Item(day(r), text(r), "NSE", str(r.get("attchmntFile") or "")))
