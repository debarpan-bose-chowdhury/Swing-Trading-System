"""The holdout lock file (backtest/holdout.json): the start pinned once, every opening recorded, a reopening needs a reason."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from backtest.engine.holdout import Holdout, HoldoutError
from tests.backtest.helpers import REPO

SEEDED = ["momentum_rotation.regime_weekly", "momentum_rotation.vol_adjusted_monthly", "momentum_rotation.vol_adjusted_monthly_keep30",
          "momentum_rotation.vol_adjusted_monthly_no_small"]  # live_rules, simple and its two variants, under their new labels


class HoldoutFile(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "holdout.json"

    def test_holdout_start_is_fixed_after_creation(self):
        h = Holdout(self.path)
        self.assertEqual(h.start("2026-12-11"), "2024-12-11")  # 730 calendar days earlier
        self.assertTrue(self.path.exists())
        self.assertEqual(h.start("2027-06-30"), "2024-12-11")
        self.assertEqual(Holdout(self.path).start("2030-01-01"), "2024-12-11")
        self.assertEqual(json.loads(self.path.read_text())["start"], "2024-12-11")

    def test_null_start_is_set_once(self):
        self.path.write_text(json.dumps({"start": None, "strategies": {"simple": [{"date": "2026-12-12"}]}}))
        self.assertEqual(Holdout(self.path).start("2026-01-01"), "2024-01-02")  # 2024 is a leap year
        self.assertEqual(Holdout(self.path).openings("simple"), 1)  # existing openings kept

    def test_a_start_that_is_no_iso_day_is_refused(self):
        for start in ("11-12-2024", "", "20241211", 20241211):
            self.path.write_text(json.dumps({"start": start, "strategies": {}}))
            with self.assertRaisesRegex(ValueError, "holdout.json: start must be a YYYY-MM-DD date"):
                Holdout(self.path).peek_start("2026-12-10")

    def test_a_key_named_twice_is_refused(self):
        """The holdout file was read with json.loads, which keeps the last of two "start" keys without a word and names no file
        on a parse error; it is read with app.fileio.read_json, which refuses both naming the file."""
        self.path.write_text('{"start": "2024-12-11", "start": null, "strategies": {}}')
        with self.assertRaisesRegex(ValueError, "holdout.json: start: named twice in one object"):
            Holdout(self.path).peek_start("2026-12-11")
        self.path.write_text('{"start": ')
        with self.assertRaisesRegex(ValueError, "holdout.json: invalid JSON"):
            Holdout(self.path).openings("simple")

    def test_second_opening_needs_a_reason(self):
        h = Holdout(self.path)
        self.assertEqual(h.check_open("momentum", None), 1)
        self.assertEqual(h.record("momentum", "1.0", "abc", {"excess": 0.01}, today=date(2027, 1, 5)), 1)
        for reason in (None, "", "   "):
            with self.assertRaises(HoldoutError) as e:
                h.check_open("momentum", reason)
            self.assertIn("momentum", str(e.exception))
            self.assertIn("1 time", str(e.exception))
        with self.assertRaises(HoldoutError):
            h.record("momentum", "1.1", "def", {})  # record refuses too
        self.assertEqual(h.check_open("momentum", "fixed a data bug"), 2)
        self.assertEqual(h.check_open("other", None), 1)  # per strategy name

    def test_check_open_writes_nothing(self):
        h = Holdout(self.path)
        h.check_open("momentum", None)
        self.assertFalse(self.path.exists())
        h.record("momentum", "1.0", "abc", {}, today=date(2027, 1, 5))
        before = self.path.read_bytes()
        h.check_open("momentum", "again")
        self.assertEqual(self.path.read_bytes(), before)

    def test_record_round_trip(self):
        h = Holdout(self.path)
        h.start("2026-12-11")
        h.record("zeta", "2", "h1", {"excess": 0.02, "verdict": "passed"}, today=date(2027, 1, 5))
        h.record("alpha", "1", "h0", None, today=date(2027, 1, 6))
        h.record("zeta", "3", "h2", {"excess": -0.01}, reason="new costs model", today=date(2027, 2, 1))
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("}\n"))
        data = json.loads(text)
        self.assertEqual(list(data), ["start", "strategies"])
        self.assertEqual(data["start"], "2024-12-11")
        self.assertEqual(list(data["strategies"]), ["alpha", "zeta"])
        z = data["strategies"]["zeta"]
        self.assertEqual([list(o) for o in z], [["date", "version", "configHash", "reason", "result"]] * 2)
        self.assertEqual(z[0], {"date": "2027-01-05", "version": "2", "configHash": "h1", "reason": None,
                                "result": {"excess": 0.02, "verdict": "passed"}})
        self.assertEqual(z[1]["reason"], "new costs model")
        self.assertEqual(Holdout(self.path).openings("zeta"), 2)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["holdout.json"])  # no temp file left behind
        self.assertEqual(self.path.stat().st_mode & 0o644, 0o644)  # readable by all, not the temp file's owner-only mode
        # Rewriting unchanged data gives the same bytes (stable order).
        Holdout(self.path)._save(Holdout(self.path)._load())
        self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_seeded_repo_file(self):
        path = REPO / "backtest/holdout.json"
        before = path.read_bytes()
        data = json.loads(before)
        self.assertEqual(data["start"], "2024-12-11")  # pinned on the trading PC, committed so every checkout locks the same days
        self.assertEqual(sorted(data["strategies"]), SEEDED)
        h = Holdout(path)
        for name in SEEDED:
            self.assertEqual(data["strategies"][name], [{"date": "2026-12-12", "version": None, "configHash": None,
                                                         "reason": "run through 2026 before the lock", "result": None}])
            self.assertEqual(h.openings(name), 1)
            with self.assertRaises(HoldoutError):
                h.check_open(name, None)
            self.assertEqual(h.check_open(name, "a reason"), 2)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(before.endswith(b"\n"))



if __name__ == "__main__":
    unittest.main()
