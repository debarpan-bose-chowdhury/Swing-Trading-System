"""The study report: the summary line always carries the lifetime try count next to the best value; the HTML page is one
self-contained file (inline CSS and SVG, no scripts, no web addresses) with every outside text escaped; the JSON holds plain
types only and reads back equal; progress and scatter use feasible search tries only; minimised goals show in their own
units; the holdout command shows only on a pass."""

import json
import math
from dataclasses import replace

import numpy as np

from evaluator.api import CHECK_LABELS, GateResult
from hpo.core import report
from hpo.core.ports import HoldoutGuard
from hpo.core.runner import Outcome, run_study
from hpo.core.store import TrialStore
from hpo.core.study import StudySpec
from hpo.core.tries import TryLedger
from tests.hpo.fakes import OVERFITTING, START, FakeGuard, FakeTunable, fake_factory

SPEC = StudySpec(
    name="fake_study",
    strategy="live_rules",
    overlays=("backtest/config/compare/pit_0.json",),
    params={"a": {}, "b": {"low": 0.2, "high": 0.8}},
    goal="windows.medianExcess",
    caps={"postTax.maxDrawdown": {"min": -0.35}},
    sampler="tpe",
    tries=6,
    seed=1,
    workers=2,
)
DEFAULTS = {"a": 6, "b": 0.5, "untuned": 3}
COMMAND = "uv run --project backtest python -m backtest.run --overlay hpo/data/fake_study/candidate.json --strategy live_rules --open-holdout"


def _record(number, status, value=None, params=None, plateau=False, batch=0, error=None):
    finished = status != "asked"
    return {
        "number": number,
        "batch": batch,
        "params": params if params is not None else {"a": number, "b": 0.5},
        "plateau": plateau,
        "status": status,
        "value": value,
        "metrics": {"windows.medianExcess": value, "postTax.maxDrawdown": -0.2} if status == "ok" else None,
        "trades": 10 if finished and status != "failed" else None,
        "tryKey": f"key{number}" if finished and status != "failed" else None,
        "lookbackSessions": 21 if finished and status != "failed" else None,
        "manifest": {"engine": "1.0"} if finished and status != "failed" else None,
        "error": error,
        "at": f"2026-12-13T10:00:{number:02d}+00:00",
        "want": None if plateau else 2,
        "size": 2,
    }


RECORDS = [
    _record(0, "ok", 0.010, {"a": 4, "b": 0.3}),
    _record(1, "failed", None, {"a": 9, "b": 0.7}, error="ValueError: rejected"),
    _record(2, "ok", 0.031, {"a": 7, "b": 0.5}, batch=1),
    _record(3, "infeasible", None, {"a": 2, "b": 0.2}, batch=1),
    _record(4, "ok", 0.020, {"a": 5, "b": 0.6}, batch=2),
    _record(5, "ok", 0.005, {"a": 11, "b": 0.4}, batch=2),
    _record(6, "ok", 0.029, {"a": 8, "b": 0.5}, plateau=True, batch=3),
    _record(7, "ok", 0.050, {"a": 6, "b": 0.5}, plateau=True, batch=3),
]


def _checks(failing=()):
    limits = {"pbo": 0.2, "deflatedSharpe": 0.95, "retention": 0.6, "plateau": 0.8}
    values = {"pbo": 0.1, "deflatedSharpe": 0.97, "retention": 0.8, "plateau": 1.0}
    checks = {}
    for name, limit in limits.items():
        bad = name in failing
        rule = "at most" if name == "pbo" else "at least"
        checks[name] = {"value": values[name], "limit": limit, "rule": rule, "label": CHECK_LABELS[name], "passed": not bad,
                        "reason": f"{name} is off" if bad else None}
    return GateResult(checks, not failing)


def _outcome(gate=None, exit_code=0, message="Try 2 (windows.medianExcess score 0.031) passed all four checks (860 lifetime tries).", best=2):
    gate = _checks() if gate is None and exit_code == 0 else gate
    return Outcome(RECORDS[best] if best is not None else None, gate, 6, 860, exit_code, message)


def _build(records=RECORDS, outcome=None, lifetime=860, command=COMMAND, spec=SPEC, defaults=DEFAULTS):
    return report.build(spec, records, outcome or _outcome(), defaults, lifetime, command)


def test_summary_shows_lifetime(tmp_path):
    rep = _build()
    summary = rep["summary"]
    assert summary["lifetimeTries"] == 860
    assert summary["triesThisStudy"] == 6
    assert summary["bestValue"] == 0.031
    assert "best 0.031 after 6 tries in this study, 860 lifetime tries for live_rules" in summary["line"]
    assert summary["verdict"]["status"] == "passed"
    assert "all four checks passed" in summary["line"]
    page = report.write_html(rep, tmp_path / "report.html").read_text(encoding="utf-8")
    title = page.split("<h1", 1)[1].split("</h1>", 1)[0]
    assert "0.031" in title and "860 lifetime tries" in title


def test_summary_without_a_best_still_shows_lifetime():
    message = "no setting qualified: 1 of 6 tries finished within the caps (3 failed, 2 broke a cap); the gate needs at least 2."
    rep = _build(outcome=_outcome(exit_code=3, message=message, best=None))
    summary = rep["summary"]
    assert summary["bestValue"] is None
    assert "860 lifetime tries for live_rules" in summary["line"]
    assert summary["verdict"] == {"status": "no setting qualified", "text": message, "usedUp": False}
    assert message in summary["line"]


def test_html_self_contained(tmp_path):
    records = RECORDS[:1] + [replace_error(RECORDS[1], "ValueError: see https://example.com/x and http://bad.example")] + RECORDS[2:]
    rep = _build(records=records)
    page = report.write_html(rep, tmp_path / "report.html").read_text(encoding="utf-8")
    assert page.startswith("<!DOCTYPE html>")
    assert "<script" not in page.lower()
    assert "http://" not in page and "https://" not in page
    assert "<svg" in page and "<style>" in page
    assert "<link" not in page and "@import" not in page and "url(" not in page
    assert "https://example.com/x" in json.dumps(rep)


def replace_error(record, error):
    return record | {"error": error}


def test_escape(tmp_path):
    spec = replace(SPEC, name="x<b>study</b>", params={"<b>a</b>": {}, "b": {}})
    records = [
        _record(0, "ok", 0.01, {"<b>a</b>": 4, "b": "<b>choice</b>"}),
        _record(1, "failed", None, {"<b>a</b>": 5, "b": "<b>choice</b>"}, error="ValueError: <b>boom</b> & 'quote'"),
        _record(2, "ok", 0.02, {"<b>a</b>": 6, "b": "<i>other</i>"}),
    ]
    outcome = Outcome(records[2], _checks(), 3, 9, 0, "passed")
    rep = report.build(spec, records, outcome, {"<b>a</b>": 4, "b": "<b>choice</b>"}, 9, 'run --reopen-holdout "hpo study x<b>"')
    page = report.write_html(rep, tmp_path / "report.html").read_text(encoding="utf-8")
    assert "<b>" not in page and "<i>" not in page
    assert "&lt;b&gt;study&lt;/b&gt;" in page
    assert "&lt;b&gt;boom&lt;/b&gt; &amp; &#x27;quote&#x27;" in page
    assert "&lt;b&gt;a&lt;/b&gt;" in page
    assert "--reopen-holdout &quot;hpo study x&lt;b&gt;&quot;" in page


def test_json_round_trip(tmp_path):
    defaults = {"a": np.int64(6), "b": np.float64(0.5), "c": float("nan"), "d": (1, 2)}
    pbo = {"value": np.float64(0.1), "limit": 0.2, "rule": "at most", "passed": np.bool_(True), "reason": None}
    outcome = _outcome(gate=GateResult({**_checks().checks, "pbo": pbo}, True))
    rep = _build(defaults=defaults, outcome=outcome)
    path = report.write_json(rep, tmp_path / "out" / "report.json")
    text = path.read_text(encoding="utf-8")
    assert json.loads(text) == rep
    assert text == json.dumps(rep, indent=2, sort_keys=True, allow_nan=False) + "\n"
    assert rep["schemaVersion"] == 1
    assert rep["best"][0]["default"] == 6 and type(rep["best"][0]["default"]) is int
    assert rep["gate"]["checks"]["pbo"]["passed"] is True
    assert not list(path.parent.glob("*.tmp"))
    again = report.write_json(_build(defaults=defaults, outcome=outcome), tmp_path / "again.json")
    assert again.read_bytes() == path.read_bytes()


def test_each_check_shows_the_gate_s_rule(tmp_path):
    checks = _checks().checks | {"plateau": {"value": 1.0, "limit": 0.8, "rule": "at most", "passed": True, "reason": None}}
    rep = _build(outcome=_outcome(gate=GateResult(checks, True)))
    assert {name: check["rule"] for name, check in rep["gate"]["checks"].items()} == {
        "pbo": "at most", "deflatedSharpe": "at least", "retention": "at least", "plateau": "at most"}
    page = report.html_page(rep)
    assert "at most 0.8" in page and "at least 0.95" in page


def test_html_is_deterministic(tmp_path):
    first = report.write_html(_build(), tmp_path / "a.html").read_bytes()
    second = report.write_html(_build(), tmp_path / "b.html").read_bytes()
    assert first == second


def test_progress_and_scatter_use_feasible_search_tries():
    rep = _build()
    progress = rep["progress"]
    assert [row["try"] for row in progress] == [0, 1, 2, 3, 4, 5]
    assert [row["status"] for row in progress] == ["ok", "failed", "ok", "infeasible", "ok", "ok"]
    assert [row["value"] for row in progress] == [0.01, None, 0.031, None, 0.02, 0.005]
    assert [row["bestSoFar"] for row in progress] == [0.01, 0.01, 0.031, 0.031, 0.031, 0.031]
    assert rep["scatter"] == {"a": [[4, 0.01], [7, 0.031], [5, 0.02], [11, 0.005]], "b": [[0.3, 0.01], [0.5, 0.031], [0.6, 0.02], [0.4, 0.005]]}


def test_warnings_count_failed_infeasible_and_plateau():
    warnings = _build()["warnings"]
    assert warnings["failed"] == 1
    assert warnings["infeasible"] == 1
    assert warnings["infeasibleShare"] == 1 / 6
    assert warnings["plateauRuns"] == 2
    assert warnings["unfinished"] == 0
    assert any("1 try failed" in line for line in warnings["messages"])
    assert any("2 plateau runs" in line for line in warnings["messages"])


def test_trials_show_status_not_a_number_for_failed_and_infeasible():
    trials = _build()["trials"]
    assert len(trials) == len(RECORDS)
    assert trials[1]["status"] == "failed" and trials[1]["value"] is None and trials[1]["error"] == "ValueError: rejected"
    assert trials[3]["status"] == "infeasible" and trials[3]["value"] is None
    assert trials[6]["plateau"] is True and trials[6]["value"] == 0.029


def test_best_settings_against_defaults():
    rep = _build()
    assert rep["best"] == [
        {"setting": "a", "best": 7, "default": 6, "moved": True},
        {"setting": "b", "best": 0.5, "default": 0.5, "moved": False},
    ]


def test_minimised_goal_shows_its_own_units():
    spec = replace(SPEC, goal="postTax.ulcerIndex")
    records = [_record(0, "ok", -0.05), _record(1, "ok", -0.03), _record(2, "ok", -0.08)]
    outcome = Outcome(records[1], _checks(), 3, 40, 0, "passed")
    rep = report.build(spec, records, outcome, DEFAULTS, 40, None)
    assert rep["summary"]["bestValue"] == 0.03
    assert rep["summary"]["direction"] == "min"
    assert [row["bestSoFar"] for row in rep["progress"]] == [0.05, 0.03, 0.03]
    assert rep["scatter"]["a"] == [[0, 0.05], [1, 0.03], [2, 0.08]]
    assert "best 0.03 after 3 tries" in rep["summary"]["line"]


def test_holdout_command_only_on_a_pass(tmp_path):
    passed = _build()
    assert passed["holdoutCommand"] == COMMAND
    page = report.write_html(passed, tmp_path / "pass.html").read_text(encoding="utf-8")
    assert "--open-holdout" in page and "<pre" in page
    failed = _build(outcome=_outcome(gate=_checks(("pbo", "retention")), exit_code=3, message="Try 2 failed the gate on PBO, retention."))
    assert failed["holdoutCommand"] is None
    assert failed["summary"]["verdict"]["status"] == "gate not met"
    assert failed["summary"]["verdict"]["text"] == "gate not met: PBO and retention failed"
    page = report.write_html(failed, tmp_path / "fail.html").read_text(encoding="utf-8")
    assert "--open-holdout" not in page and "pbo is off" in page


def test_stopped_and_used_up_verdicts():
    stopped = _build(outcome=_outcome(exit_code=1, message="Stopped after 4 of 6 tries; resume the study to carry on.", best=None))
    assert stopped["summary"]["verdict"]["status"] == "stopped"
    assert stopped["summary"]["verdict"]["usedUp"] is False
    assert "Stopped after 4 of 6 tries" in stopped["summary"]["line"]
    message = "The search space ran out after 6 of 10 tries, and try 2 (windows.medianExcess 0.031) passed all four checks (860 lifetime tries)."
    used = _build(outcome=replace(_outcome(message=message), used_up=True))
    verdict = used["summary"]["verdict"]
    assert verdict["status"] == "passed" and verdict["usedUp"] is True
    assert verdict["text"] == "all four checks passed (the search space ran out first)"
    worded = _build(outcome=_outcome(message=message))["summary"]["verdict"]
    assert worded == {"status": "passed", "text": "all four checks passed", "usedUp": False}


def test_used_up_comes_from_the_runner(tmp_path):
    params = {"a": {"low": 4, "high": 6}, "b": {"low": 0.4, "high": 0.5}}
    spec = replace(SPEC, strategy="fake", overlays=(), params=params, caps={}, sampler="grid", tries=10, workers=1)
    ledger = TryLedger(tmp_path / "tries.json")
    outcome = run_study(spec, tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING,
                        start=START, folder=tmp_path / "s", ledger=ledger)
    rep = report.build(spec, TrialStore(tmp_path / "s").records(), outcome, FakeTunable().defaults("fake", []), ledger.count("fake"), "cmd")
    assert outcome.used_up is True
    assert rep["summary"]["verdict"]["usedUp"] is True
    assert rep["summary"]["triesThisStudy"] == 6


def test_holdout_openings_show_in_the_summary(tmp_path):
    guard = FakeGuard(opened=3)
    assert isinstance(guard, HoldoutGuard) and FakeGuard().openings("live_rules") == 0
    rep = report.build(SPEC, RECORDS, _outcome(), DEFAULTS, 860, COMMAND, openings=guard.openings(SPEC.strategy))
    assert rep["summary"]["holdoutOpenings"] == 3
    assert "860 lifetime tries for live_rules, holdout opened 3 times · all four checks passed" in rep["summary"]["line"]
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "holdout opened 3 times" in page.split("<h1", 1)[1].split("</h1>", 1)[0]
    once = report.build(SPEC, RECORDS, _outcome(), DEFAULTS, 860, COMMAND, openings=1)
    assert "holdout opened 1 time ·" in once["summary"]["line"]
    unknown = _build()
    assert unknown["summary"]["holdoutOpenings"] is None and "holdout opened" not in unknown["summary"]["line"]


def test_html_from_a_reloaded_report_is_byte_identical(tmp_path):
    spec = replace(SPEC, params={"z": {}, "a": {}})
    records = [_record(n, "ok", 0.01 * (n + 1), {"z": n + 1, "a": 10 - n}) for n in range(3)]
    rep = report.build(spec, records, Outcome(records[2], _checks(), 3, 9, 0, "passed"), {"z": 1, "a": 10}, 9, COMMAND)
    first = report.write_html(rep, tmp_path / "first.html").read_bytes()
    again = json.loads(report.write_json(rep, tmp_path / "r.json").read_text(encoding="utf-8"))
    assert list(again["trials"][0]["params"]) == ["a", "z"]
    assert report.write_html(again, tmp_path / "again.html").read_bytes() == first
    assert "z=1, a=10" in first.decode("utf-8")


def test_trials_table_lists_settings_outside_the_study_last_and_sorted(tmp_path):
    records = [_record(0, "ok", 0.01, {"y": 1, "b": 0.5, "x": 2, "a": 4}), _record(1, "ok", 0.02, {"a": 5, "b": 0.5})]
    rep = report.build(SPEC, records, Outcome(records[1], _checks(), 2, 9, 0, "passed"), DEFAULTS, 9, None)
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "a=4, b=0.5, x=2, y=1" in page


def test_addresses_in_names_keys_and_the_holdout_command_are_kept(tmp_path):
    name = "w https://s.example/p"
    spec = replace(SPEC, params={name: {}, "b": {}})
    manifest = {"https://k.example/key": "see https://v.example/value"}
    records = [_record(n, "ok", 0.01 * (n + 1), {name: n, "b": 0.5}) | {"manifest": manifest} for n in range(3)]
    command = "uv run --project backtest python -m backtest.run --overlay www.example/candidate.json --open-holdout"
    rep = report.build(spec, records, Outcome(records[2], _checks(), 3, 9, 0, "passed"), {name: 0, "b": 0.5}, 9, command)
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    assert f"<code>{command}</code>" in page
    assert "https://k.example/key" in page
    assert "https://v.example/value" not in page and "see (address left out)" in page
    panel = page.split(f"<figcaption>{name}</figcaption>", 1)[1].split("</svg>", 1)[0]
    assert panel.count("<circle") == 3
    assert f'<td class="t">{name}</td>' in page
    assert f"{name}=0, b=0.5" in page
    error = _build(records=RECORDS[:1] + [RECORDS[1] | {"error": "ValueError: see www.example.com"}] + RECORDS[2:])
    assert "see www.example.com" in report.html_page(error)


def test_categorical_scatter_draws_each_choice(tmp_path):
    spec = replace(SPEC, params={"a": {}, "mode": {}})
    modes = ["slow", "<x>", "fast", "slow", "fast"]
    records = [_record(n, "ok", 0.01 * (n + 1), {"a": n, "mode": mode}) for n, mode in enumerate(modes)]
    records.append(_record(5, "failed", None, {"a": 5, "mode": "fast"}, error="boom"))
    rep = report.build(spec, records, Outcome(records[4], _checks(), 6, 9, 0, "passed"), {"a": 0, "mode": "slow"}, 9, None)
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    panel = page.split("<figcaption>mode</figcaption>", 1)[1].split("</svg>", 1)[0]
    axis = [text for text in panel.split("</text>")[:-1] if 'text-anchor="middle"' in text]
    labels = [text.rsplit(">", 1)[1] for text in axis]
    assert labels == ["&lt;x&gt;", "fast", "slow"]
    assert panel.count("<circle") == 5
    assert panel.count('<circle class="s2"') == 1
    assert "<title>mode fast: 0.05</title>" in panel
    xs = {label: text.rsplit('<text x="', 1)[1].split('"', 1)[0] for label, text in zip(labels, axis, strict=True)}
    for title, label in (("mode slow: 0.01", "slow"), ("mode &lt;x&gt;: 0.02", "&lt;x&gt;"), ("mode fast: 0.03", "fast")):
        circle = panel.split(f"<title>{title}</title>", 1)[0].rsplit("<circle", 1)[1]
        assert f'cx="{xs[label]}"' in circle


def test_no_feasible_tries_and_no_gate(tmp_path):
    records = [_record(0, "failed", None, error="boom"), _record(1, "infeasible", None)]
    message = "no setting qualified: 0 of 2 tries finished within the caps (1 failed, 1 broke a cap); the gate needs at least 2."
    rep = report.build(SPEC, records, Outcome(None, None, 2, 5, 3, message), DEFAULTS, 5, COMMAND)
    assert rep["best"] == [] and rep["gate"] is None and rep["holdoutCommand"] is None
    assert [row["bestSoFar"] for row in rep["progress"]] == [None, None]
    assert rep["scatter"] == {"a": [], "b": []}
    assert rep["warnings"]["infeasibleShare"] == 0.5
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "no setting qualified" in page and "5 lifetime tries" in page
    assert json.loads(report.write_json(rep, tmp_path / "r.json").read_text(encoding="utf-8")) == rep


def test_empty_records(tmp_path):
    rep = report.build(SPEC, [], Outcome(None, None, 0, 0, 1, "Stopped after 0 of 6 tries; resume the study to carry on."), {}, 0, None)
    assert rep["progress"] == [] and rep["trials"] == [] and rep["scatter"] == {"a": [], "b": []}
    assert rep["warnings"]["infeasibleShare"] is None
    assert "0 lifetime tries" in rep["summary"]["line"] and "0 tries in this study" in rep["summary"]["line"]
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "<script" not in page and "Stopped after 0 of 6 tries" in page


def test_report_of_a_real_study(tmp_path):
    spec = replace(SPEC, strategy="fake", overlays=(), params={"a": {}, "b": {}}, caps={}, workers=1)
    ledger = TryLedger(tmp_path / "tries.json")
    outcome = run_study(spec, tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING,
                        start=START, folder=tmp_path / "s", ledger=ledger)
    records = TrialStore(tmp_path / "s").records()
    rep = report.build(spec, records, outcome, FakeTunable().defaults("fake", []), ledger.count("fake"), "cmd")
    assert len(rep["progress"]) == 6 and rep["warnings"]["plateauRuns"] == sum(r["plateau"] for r in records)
    assert rep["summary"]["lifetimeTries"] == outcome.lifetime
    assert all(math.isfinite(v) for _, v in rep["scatter"]["a"])
    assert json.loads(report.write_json(rep, tmp_path / "r.json").read_text(encoding="utf-8")) == rep
    assert "<svg" in report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    assert outcome.used_up is False and rep["summary"]["verdict"]["usedUp"] is False


def test_a_side_ledger_warns_and_shows_no_holdout_command(tmp_path):
    rep = report.build(SPEC, RECORDS, _outcome(), DEFAULTS, 860, COMMAND, ledger="tmp/side-tries.json")
    warning = rep["summary"]["ledgerWarning"]
    assert "tmp/side-tries.json" in warning and "not the lifetime ledger" in warning and "no candidate" in warning
    assert rep["holdoutCommand"] is None
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    head = page.split("</h1>", 1)[1].split("<h2", 1)[0]
    assert "not the lifetime ledger" in head and "--open-holdout" not in page
    assert _build()["summary"]["ledgerWarning"] is None


def test_a_very_long_error_is_cut_on_the_page_and_kept_in_the_json(tmp_path):
    long = {**RECORDS[0], "status": "failed", "error": "a" * 200_000 + " see https://example.org/x"}
    rep = report.build(SPEC, [*RECORDS[1:], long], _outcome(), DEFAULTS, 860, COMMAND)
    page = report.write_html(rep, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "a" * 500 + " ..." in page and "a" * 501 not in page
    assert long["error"] in report.write_json(rep, tmp_path / "r.json").read_text(encoding="utf-8")
