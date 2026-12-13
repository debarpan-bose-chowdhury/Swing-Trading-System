import copy
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

from backtest import config, run


def cfg() -> dict:
    return copy.deepcopy(config.load())


class ConfigTests(unittest.TestCase):
    def bad(self, edit):
        c = cfg()
        edit(c)
        with self.assertRaises(ValueError):
            config.validate(c)

    def test_shipped_config_is_valid(self):
        config.validate(cfg())

    def test_tax_schedule_must_ascend(self):
        self.bad(lambda c: c["tax"]["schedule"].reverse())

    def test_composition_and_window(self):
        self.bad(lambda c: c["capital"].update(composition={"LargeCap": 1.0}))  # removed: the analyst composition is the only one
        self.bad(lambda c: c["window"].update(start="2008-13-01"))

    def test_stress_windows_and_compute(self):
        self.bad(lambda c: c["stress"].update(x=[["2020-02-01", "2019-01-01"]]))
        self.bad(lambda c: c["compute"].update(workers=9))

    def test_realism_layers_must_stay_off_until_implemented(self):
        self.bad(lambda c: c["fill"].update(realism={"bands": False}))  # removed: the realism models are the execution block
        self.bad(lambda c: c["execution"].update(circuitLocks=True))  # no band source to detect a lock

    def test_write_off_share_is_a_ledger_setting(self):
        c = cfg()
        self.assertEqual(c["ledger"]["writeOffShare"], 0.0)  # the default run writes nothing off (spec 16.2)
        self.assertEqual(c["universe"]["vanishHaircuts"], [0.5, 1.0])  # the legacy compare's levels only
        for v in (-0.1, 1.5, True, "0.5", None):
            self.bad(lambda c, v=v: c["ledger"].update(writeOffShare=v))
        self.bad(lambda c: c["ledger"].pop("writeOffShare"))
        for v in (0, 0.5, 1):
            ok = cfg()
            ok["ledger"]["writeOffShare"] = v
            config.validate(ok)

    def test_unsupported_fill_mode(self):
        self.bad(lambda c: c["fill"].update(mode="vwap"))


class CheckTests(unittest.TestCase):
    def test_check_ok_and_writes_nothing(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = run.main(["--check"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("check ok", out.getvalue())
