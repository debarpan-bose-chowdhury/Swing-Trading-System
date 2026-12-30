"""Google News' RSS search: the papers' headlines."""

import xml.etree.ElementTree as ET
from datetime import timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode

from news.adapters import web
from news.core.judge import search_name, window
from news.core.models import Claim, Item

URL = "https://news.google.com/rss/search?"
PAUSE_SECONDS = 5.0  # at one a second it refused us (HTTP 503) within some 80 questions


def google(claim: Claim) -> list[Item]:
    """Headlines of the papers Google News lists for the company in the window."""
    start, end = window(claim)
    query = f'"{search_name(claim)}" share after:{start} before:{end + timedelta(days=1)}'
    reply = web.get(URL + urlencode({"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}), PAUSE_SECONDS)
    day = lambda i: parsedate_to_datetime(i.findtext("pubDate")).date().isoformat()
    item = lambda i: Item(day(i), i.findtext("title") or "", i.findtext("source") or "unnamed", i.findtext("link") or "")
    return web.readable(ET.fromstring(reply.content).iter("item"), item)
