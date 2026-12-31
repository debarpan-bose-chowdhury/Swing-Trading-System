"""app.adapters.page: the daily run's HTML page from its signal files (design S12, 6.13)."""

import json

from app.adapters import page as daily

SIG = {
    "asOf": "2026-09-25", "portfolio": "live", "status": "ok", "executionDate": "2026-09-28", "executionAt": "open",
    "strategy": {"name": "tester", "version": "1.0.0", "label": "tester.daily", "settingsFile": "values/tester_daily.json"},
    "plan": {"runs": True, "rebalance": True, "ready": True, "reason": "daily schedule"},
    "strategyCheck": None, "cashReason": "", "nav": {"navInr": 700000.0, "cashInr": 700000.0, "investedPct": 0.0},
    "facts": {"regime": {"raw": "BULL", "active": "BULL"}},
    "actions": [{"ticker": "AAA", "side": "BUY", "kind": "ENTRY", "qty": 100, "refPriceInr": 250.0, "reason": "TARGET", "stop": 225.0}],
    "verdicts": [{"ticker": "AAA", "side": "BUY", "status": "TRIMMED", "rule": "NAME_CAP", "qtyIn": 120, "qtyOut": 100}],
    "trail": [{"ticker": "AAA", "group": "LargeCap", "universe": "in", "score": 0.12345678, "rank": 1, "status": "new",
               "order_side": "BUY", "order_qty": 120, "stop": 225.0},
              {"ticker": "<b>BBB</b>", "universe": "SHORT_HISTORY"}],
    "checks": [{"code": "EMPTY_UNIVERSE", "passed": True, "detail": "2 stocks"}],
    "warnings": ["NO_STOP: XYZ is held with no stop"], "durations": {"schedule": 0.001, "total": 0.5},
}


def test_the_page_shows_every_part_of_a_portfolios_day():
    page = daily.render("2026-09-25", [SIG], 4.2, 300)
    for text in ("Daily run 2026-09-25", "4.2s", "5-minute budget", "live: tester.daily 1.0.0", "values/tester_daily.json",
                 "daily schedule", "BUY TRIMMED (NAME_CAP) 120-&gt;100", "<td>0.1235</td>", "SHORT_HISTORY", "EMPTY_UNIVERSE",
                 "NO_STOP: XYZ is held with no stop", "<td>total</td>", "&quot;active&quot;: &quot;BULL&quot;"):
        assert text in page, text


def test_everything_from_a_file_is_escaped():
    page = daily.render("2026-09-25", [SIG])
    assert "<b>BBB</b>" not in page and "&lt;b&gt;BBB&lt;/b&gt;" in page


def test_a_failed_check_and_cash_with_a_reason_are_said_plainly():
    sig = SIG | {"status": "check_failed", "strategyCheck": {"check": "SHORT_HISTORY", "detail": "120 of 210"}, "cashReason": "BEAR: no allowance"}
    page = daily.render("2026-09-25", [sig])
    assert "Check failed: SHORT_HISTORY: 120 of 210" in page and "risk manager's own sells still go out" in page
    assert "Holding cash: BEAR: no allowance" in page


def test_a_run_over_the_budget_is_marked_and_a_day_without_signals_says_so():
    assert '<span class="bad">312.0s</span>' in daily.render("2026-09-25", [SIG], 312.0, 300)
    assert "No signal file was written for this day." in daily.render("2026-09-25", [])


def test_write_reads_the_files_that_exist_in_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "live.json").write_text(json.dumps(SIG), encoding="utf-8")
    (tmp_path / "paper.json").write_text(json.dumps(SIG | {"portfolio": "paper-tester.monthly"}), encoding="utf-8")
    path = daily.write(tmp_path / "reports", "2026-09-25", [tmp_path / "live.json", tmp_path / "missing.json", tmp_path / "paper.json"])
    page = path.read_text(encoding="utf-8")
    assert path.name == "report_2026-09-25.html"
    assert page.index("live: tester.daily") < page.index("paper-tester.monthly: tester.daily")


def test_a_value_of_another_type_is_shown_not_a_crash():
    page = daily.render("2026-09-25", [{**SIG, "cashReason": {"why": "<script>"}, "plan": {**SIG["plan"], "reason": 7}}], None, 300)
    assert "&lt;script&gt;" in page and "<script>" not in page


def test_a_missing_number_is_empty_and_a_tiny_loss_is_zero():
    assert [daily._cell(v) for v in (float("nan"), -0.00001, -0.5)] == ["", "0", "-0.5"]
