"""The broker probe against a fake HTTP session: field names and types listed, never values; missing fields and failures named."""

import contextlib
import io
import unittest
from unittest.mock import patch

from app.analyst import probe
from portfolio.adapters import angelone as broker
from tests.portfolio.test_angelone import LOGIN, err, make, ok


class ProbeTests(unittest.TestCase):
    def run_probe(self, script):
        b, _, _ = make([LOGIN, *script])
        b.login()
        lines = []
        problems = probe.probe(b, out=lines.append)
        return problems, lines

    def good(self):
        h = dict.fromkeys(broker.EXPECTED["holdings"], "1")
        p = dict.fromkeys(broker.EXPECTED["positions"], "1")
        t = dict.fromkeys(broker.EXPECTED["tradebook"], "1")
        return [ok([h]), ok([p]), ok([t]), ok({"net": "1.0", **dict.fromkeys(broker.EXPECTED["funds"], "1.0")})]  # the cash check reads availablecash

    def test_lists_field_names_and_types_but_never_values(self):
        problems, lines = self.run_probe(self.good())
        text = "\n".join(lines)
        self.assertEqual(problems, 0)
        self.assertIn("holdings: 1 row(s)", text)
        self.assertIn("  t1quantity: str", text)
        self.assertIn("  net: str", text)

    def test_reports_missing_fields_failures_and_empty_endpoints(self):
        h = {f: "1" for f in broker.EXPECTED["holdings"] if f != "t1quantity"}
        problems, lines = self.run_probe([ok([h]), err("AB9999"), ok([]), ok({})])
        text = "\n".join(lines)
        self.assertEqual(problems, 2)
        self.assertIn("MISSING expected fields: t1quantity", text)
        self.assertIn("positions: FAILED AB9999", text)
        self.assertIn("cannot be confirmed now", text)

    def test_main_requires_the_flag_and_reports_missing_secrets(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            probe.main([])
        with patch.dict("os.environ", {}, clear=True), contextlib.redirect_stderr(io.StringIO()) as err_out:
            self.assertEqual(probe.main(["--check-broker"]), 1)
        self.assertIn("ANGEL_API_KEY", err_out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(probe.main(["--check"]), 0)
        self.assertIn("probe: check ok", out.getvalue())


if __name__ == "__main__":
    unittest.main()
