"""NseClient: the cookie-carrying HTTP client the NSE probe pages are fetched with (NSE wants a browser's headers and the cookies its
home page sets)."""

import time
import urllib.request
from http.cookiejar import CookieJar

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/csv,text/html,application/zip,*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


class NseClient:
    """Cookie-carrying HTTP client with retry + exponential backoff."""

    def __init__(self, nse: dict, sleep=time.sleep) -> None:
        self.retries, self.backoff, self.sleep = nse["maxRetries"], nse["backoffSeconds"], sleep
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.opener.addheaders = list(HEADERS.items())

    def get(self, url: str) -> bytes:
        for attempt in range(self.retries):
            try:
                with self.opener.open(url, timeout=30) as resp:
                    return resp.read()
            except Exception:
                if attempt == self.retries - 1:
                    raise
                self.sleep(self.backoff[min(attempt, len(self.backoff) - 1)])
        raise RuntimeError("maxRetries must be >= 1")
