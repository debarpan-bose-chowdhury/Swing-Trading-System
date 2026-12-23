"""The NSE probe: a refused home page is noted and the sources are still checked; a failing source fails the probe."""

import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from app.live import probe

CSV = b"SYMBOL,STAGE\nAAA,1\n"


class FakeClient:
    def __init__(self, failing=()):
        self.failing = set(failing)

    def get(self, url):
        if url == probe.NSE_HOME or url in self.failing:
            raise OSError("HTTP 403")
        return CSV


class ProbeTests(unittest.TestCase):
    def run_probe(self, client) -> tuple[int, str]:
        out = StringIO()
        with patch.object(probe, "NseClient", lambda _cfg: client), \
                patch.object(probe, "load_config", lambda _stage: {"surveillance": {"maxRetries": 0, "backoffSeconds": 0}}), \
                redirect_stdout(out):
            code = probe.run(["--check-nse"])
        return code, out.getvalue()

    def test_a_refused_home_page_still_checks_every_source(self):
        code, out = self.run_probe(FakeClient())
        self.assertEqual(code, 0)
        self.assertIn("checking the sources anyway", out)
        for name in probe.CANDIDATES:
            self.assertIn(f"{name}: CSV columns: SYMBOL, STAGE", out)

    def test_a_failing_source_fails_the_probe(self):
        code, out = self.run_probe(FakeClient(failing={probe.CANDIDATES["gsm"]}))
        self.assertEqual(code, 1)
        self.assertIn("gsm: failed", out)
