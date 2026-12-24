"""app.shared.http.NseClient: the probe's HTTP client. No network: the opener is replaced, so each test sees what a fetch returns,
how often it retries and how long it waits between tries."""

import unittest

from app.shared import http

NSE = {"maxRetries": 3, "backoffSeconds": [2, 4]}


class Response:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self.body


class Opener:
    """Fails `fails` times with OSError, then returns the body; records each URL and timeout it was asked for."""

    def __init__(self, fails: int, body: bytes = b"ok"):
        self.fails, self.body, self.calls = fails, body, []

    def open(self, url, timeout):
        self.calls.append((url, timeout))
        if len(self.calls) <= self.fails:
            raise OSError("connection reset")
        return Response(self.body)


def client(opener: Opener, waits: list) -> http.NseClient:
    c = http.NseClient(NSE, sleep=waits.append)
    c.opener = opener
    return c


class NseClientTests(unittest.TestCase):
    def test_a_browsers_headers_go_with_every_request(self):
        names = {k for k, _ in http.NseClient(NSE).opener.addheaders}
        self.assertTrue({"User-Agent", "Accept", "Accept-Language"} <= names)

    def test_a_fetch_that_works_first_time_waits_for_nothing(self):
        waits: list = []
        opener = Opener(0, b"page")
        self.assertEqual(client(opener, waits).get("https://example.invalid/a"), b"page")
        self.assertEqual((opener.calls, waits), ([("https://example.invalid/a", 30)], []))

    def test_retries_wait_longer_each_time_and_stop_at_the_last_wait(self):
        waits: list = []
        self.assertEqual(client(Opener(2), waits).get("u"), b"ok")
        self.assertEqual(waits, [2, 4])

    def test_the_last_failure_is_raised(self):
        waits: list = []
        with self.assertRaisesRegex(OSError, "connection reset"):
            client(Opener(3), waits).get("u")
        self.assertEqual(waits, [2, 4])

    def test_no_retries_configured_is_refused(self):
        c = client(Opener(0), [])
        c.retries = 0
        with self.assertRaisesRegex(RuntimeError, "maxRetries must be >= 1"):
            c.get("u")


if __name__ == "__main__":
    unittest.main()
