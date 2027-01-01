"""The study report: one dict (schemaVersion 1) built from the study file, the store's records, the run's Outcome, the
strategy's defaults and the lifetime try count, written as JSON and as one HTML page in the style of the backtest report.

Goal values show in the goal's own units (a minimised goal's stored score is negated back); a failed or infeasible try shows
its status, not a number. Progress and the per-setting scatter use the study's search tries only, "best so far" over its
feasible ones; plateau runs show in the try table and the warnings. The summary line always carries the lifetime try count
next to the best value, since the deflated Sharpe check is judged against it. The holdout command shows only on a pass
(and never for tries counted in a ledger other than the lifetime one, which the summary warns about).

JSON: plain types only (NaN and infinity as null), sorted keys, so json.loads of the file equals the dict. HTML: one
self-contained page (inline CSS and SVG; no scripts, no links: an address in a text is left out of the page and kept in the
JSON, but the holdout command, setting names and keys are shown as they are); every text that came from a study file, a
setting, an error or a metric is escaped. The page follows the study's setting order, so a report read back from its JSON
gives the same page. The summary shows how many times the holdout has been opened when the caller gives the guard's count.
Both files are written atomically (hpo.core.files), and the same inputs give the same bytes."""

import html
import json
import math
import numbers
import re
from dataclasses import asdict
from pathlib import Path

import numpy as np

from hpo.core.files import write_text_atomic
from hpo.core.objectives import GOALS, Goal
from hpo.core.ports import Judged
from hpo.core.runner import Outcome
from hpo.core.study import MAX_TRIES, StudySpec

SCHEMA_VERSION = 1


def build(
    spec: StudySpec,
    records: list[dict],
    outcome: Outcome,
    defaults: dict,
    lifetime: int,
    holdout_command: str | None,
    *,
    openings: int | None = None,
    ledger: str | None = None,
) -> dict:
    """The report of a study: its summary, best settings against the strategy's defaults, progress, scatter, gate, tries and
    warnings. outcome is the runner's Outcome; records are the store's records; lifetime is the strategy's lifetime tries;
    openings, when given, is how many times the holdout has been opened (the guard's count), shown in the summary; ledger,
    when given, is the ledger the tries were counted in because it is not the lifetime one: the summary then warns that the
    study yields no candidate, and no holdout command is shown."""
    goal = GOALS[spec.goal]
    search = [r for r in records if not r["plateau"] and r["status"] != "asked"]
    best = outcome.best
    best_value = _shown(goal, best) if best is not None else None
    verdict = _verdict(outcome)
    shows_command = outcome.gate is not None and bool(outcome.gate.passed) and ledger is None
    head = f"best {_num(best_value)}" if best_value is not None else "no best value"
    opened = "" if openings is None else f", holdout opened {_count(openings, 'time', 'times')}"
    line = (
        f"{spec.goal}: {head} after {_count(outcome.tries_this_run, 'try', 'tries')} in this study, "
        f"{_count(lifetime, 'lifetime try', 'lifetime tries')} for {spec.strategy}{opened} · {verdict['text']}"
    )
    rep = {
        "schemaVersion": SCHEMA_VERSION,
        "study": asdict(spec) | {"settings": list(spec.params)},
        "summary": {
            "study": spec.name,
            "strategy": spec.strategy,
            "goal": spec.goal,
            "direction": "max" if goal.maximise else "min",
            "bestValue": best_value,
            "bestTry": best["number"] if best is not None else None,
            "triesThisStudy": outcome.tries_this_run,
            "lifetimeTries": lifetime,
            "holdoutOpenings": openings,
            "verdict": verdict,
            "line": line,
            "ledgerWarning": None if ledger is None else (
                f"These tries are counted in {ledger}, not the lifetime ledger, so the deflated Sharpe check doesn't see the "
                "strategy's lifetime tries and the study yields no candidate."),
        },
        "best": _best(spec, best, defaults),
        "progress": _progress(goal, search),
        "scatter": _scatter(spec, goal, search),
        "gate": _gate(outcome.gate),
        "holdoutCommand": holdout_command if shows_command else None,
        "trials": [_trial(goal, r) for r in records],
        "warnings": _warnings(search, records),
        "manifest": best.get("manifest") if best is not None else None,
        "exitCode": outcome.exit_code,
        "message": outcome.message,
    }
    return _plain(rep)


def write_json(rep: dict, path: Path) -> Path:
    return write_text_atomic(Path(path), json.dumps(rep, indent=2, sort_keys=True, allow_nan=False) + "\n")


def write_html(rep: dict, path: Path) -> Path:
    return write_text_atomic(Path(path), html_page(rep))


# --- the dict ------------------------------------------------------------------------------------------------------------
def _shown(goal: Goal, record: dict) -> float | None:
    """A feasible try's goal value in the goal's own units; None for any other try."""
    if record["status"] != "ok" or record["value"] is None:
        return None
    return goal.shown(record["value"])


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _joined(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _verdict(outcome: Outcome) -> dict:
    """passed, gate not met (naming the failing checks), no setting qualified or stopped, with the text a person reads;
    usedUp (the runner's Outcome.used_up) when the sampler ran out of new settings before the study's tries were done."""
    gate = outcome.gate
    used_up = bool(outcome.used_up)
    if gate is not None and gate.passed:
        status, text = "passed", "all four checks passed"
    elif gate is not None:
        status, text = "gate not met", f"gate not met: {_joined([gate.checks[name].get('label', name) for name in gate.failed()])} failed"
    elif outcome.exit_code == 1:
        status, text = "stopped", outcome.message
    else:
        status, text = "no setting qualified", outcome.message
    if used_up and gate is not None:
        text += " (the search space ran out first)"
    return {"status": status, "text": text, "usedUp": used_up}


def _same(a, b) -> bool:
    real = isinstance(a, numbers.Real) and isinstance(b, numbers.Real) and not isinstance(a, bool) and not isinstance(b, bool)
    if real:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-12)
    return a == b


def _best(spec: StudySpec, best: dict | None, defaults: dict) -> list[dict]:
    if best is None:
        return []
    rows = []
    for name in spec.params:
        value, default = best["params"].get(name), defaults.get(name)
        rows.append({"setting": name, "best": value, "default": default, "moved": not _same(value, default)})
    return rows


def _progress(goal: Goal, search: list[dict]) -> list[dict]:
    rows, top = [], None
    for record in search:
        value = _shown(goal, record)
        if value is not None and (top is None or (value > top if goal.maximise else value < top)):
            top = value
        rows.append({"try": record["number"], "status": record["status"], "value": value, "bestSoFar": top})
    return rows


def _scatter(spec: StudySpec, goal: Goal, search: list[dict]) -> dict[str, list[list]]:
    feasible = [r for r in search if _shown(goal, r) is not None]
    return {name: [[r["params"][name], _shown(goal, r)] for r in feasible if name in r["params"]] for name in spec.params}


def _gate(gate: Judged | None) -> dict | None:
    if gate is None:
        return None
    checks = {}
    for order, (name, check) in enumerate(gate.checks.items()):
        checks[name] = {
            "order": order,  # the gate's own order (PBO, deflated Sharpe, retention, plateau share), kept through a reload
            "label": check.get("label", name),
            "value": check["value"],
            "limit": check["limit"],
            "rule": check["rule"],
            "passed": bool(check["passed"]),
            "reason": check["reason"],
        }
    return {"passed": bool(gate.passed), "checks": checks}


def _trial(goal: Goal, record: dict) -> dict:
    return {
        "number": record["number"],
        "batch": record["batch"],
        "plateau": bool(record["plateau"]),
        "status": record["status"],
        "value": _shown(goal, record),
        "params": record["params"],
        "metrics": record.get("metrics"),
        "trades": record.get("trades"),
        "error": record.get("error"),
    }


def _warnings(search: list[dict], records: list[dict]) -> dict:
    failed = sum(r["status"] == "failed" for r in search)
    infeasible = sum(r["status"] == "infeasible" for r in search)
    plateau = sum(r["plateau"] and r["status"] != "asked" for r in records)
    unfinished = sum(r["status"] == "asked" for r in records)
    share = infeasible / len(search) if search else None
    messages = []
    if failed:
        messages.append(f"{_count(failed, 'try', 'tries')} failed; the try table shows each error.")
    if infeasible:
        messages.append(f"{infeasible} of {_count(len(search), 'try', 'tries')} ({share:.0%}) broke a cap.")
    if plateau:
        runs = _count(plateau, "plateau run", "plateau runs")
        messages.append(f"{runs} around the best try: counted as lifetime tries, not against the {MAX_TRIES}-try cap.")
    if unfinished:
        messages.append(f"{_count(unfinished, 'try is', 'tries are')} unfinished; resume the study to run them.")
    return {"failed": failed, "infeasible": infeasible, "infeasibleShare": share, "plateauRuns": plateau, "unfinished": unfinished, "messages": messages}


def _plain(x):
    """x with plain JSON types only: numpy and other numbers as int or float, non-finite numbers as None, tuples as lists."""
    if x is None or isinstance(x, bool):
        return x
    if isinstance(x, str):
        return str(x)
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, numbers.Integral):
        return int(x)
    if isinstance(x, numbers.Real):
        value = float(x)
        return value if math.isfinite(value) else None
    if isinstance(x, dict):
        return {str(key): _plain(value) for key, value in x.items()}
    if isinstance(x, list | tuple):
        return [_plain(value) for value in x]
    raise TypeError(f"the report holds plain JSON values only (got {type(x).__name__})")


# --- the page ------------------------------------------------------------------------------------------------------------
_CSS = """
:root{color-scheme:light;--bg:#ffffff;--panel:#f5f5f5;--fg:#191919;--muted:#666666;--grid:#e0e0e0;
--s1:#257de0;--s2:#f47230;--good:#008a17;--bad:#ec4647}
@media (prefers-color-scheme: dark){:root{color-scheme:dark;--bg:#191919;--panel:#232323;--fg:#efefef;--muted:#9c9c9c;
--grid:#3a3a3a;--s1:#338ced;--s2:#e76624;--good:#0aac23;--bad:#eb6263}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px 20px 48px}
h1{font-size:1.35rem;margin:.4rem 0 .2rem}h1.pass{color:var(--good)}h1.fail{color:var(--bad)}
h2{font-size:1.1rem;margin:2rem 0 .5rem;padding-bottom:.2rem;border-bottom:1px solid var(--grid)}
.sub,.note{color:var(--muted)}.note{font-size:.88rem}
table{border-collapse:collapse;margin:.4rem 0;font-variant-numeric:tabular-nums}
th,td{padding:3px 10px;border-bottom:1px solid var(--grid);text-align:right;vertical-align:top}
th.t,td.t{text-align:left}th{color:var(--muted);font-weight:600}
.wrap{overflow-x:auto}details{margin:.3rem 0;padding:.3rem .6rem;background:var(--panel);border-radius:6px}
summary{cursor:pointer}pre{white-space:pre-wrap;word-break:break-word;font-size:.8rem}
pre.cmd{background:var(--panel);border-radius:6px;padding:.5rem .7rem;font-size:.85rem}
.chart{width:100%;height:auto;display:block}.chart text{fill:var(--muted);font-size:11px}
.chart .grid{stroke:var(--grid);stroke-width:1}
.line{fill:none;stroke-width:2;stroke-linejoin:round}
.s1{stroke:var(--s1);fill:var(--s1)}.s2{stroke:var(--s2);fill:var(--s2)}path.s1,path.s2{fill:none}
.panels{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}
figure{margin:0}figcaption{font-size:.88rem;color:var(--muted)}
.pos{color:var(--good)}.neg{color:var(--bad)}
"""
_ADDRESS = re.compile(r"(?<![a-z0-9+.\-])[a-z0-9+.\-]+://\S*", re.IGNORECASE)  # from a word's start only: a long word is read once
_ERROR_CHARS = 500  # an error's text on the page; the JSON keeps all of it
_ADDRESS_GAP = "(address left out)"
_LEFT, _RIGHT, _TOP, _BOTTOM = 64, 14, 10, 28


def _esc(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def _short(text: str) -> str:
    return text if len(text) <= _ERROR_CHARS else f"{text[:_ERROR_CHARS]} ... (the JSON report has all {len(text):,} characters)"


def _without_addresses(x):
    """x with every web address inside its string values replaced by a gap (keys stay as they are); the JSON keeps them."""
    if isinstance(x, dict):
        return {key: _without_addresses(value) for key, value in x.items()}
    if isinstance(x, list):
        return [_without_addresses(value) for value in x]
    if isinstance(x, str):
        return _ADDRESS.sub(_ADDRESS_GAP, x)
    return x


def _page_texts(rep: dict) -> dict:
    """The report as the page shows it: addresses left out of its texts, except the holdout command and the setting names,
    which the page shows as they are (no text on the page is a link)."""
    page = _without_addresses(rep)
    page["holdoutCommand"] = rep["holdoutCommand"]
    page["study"]["settings"] = list(rep["study"]["settings"])
    for shown, row in zip(page["best"], rep["best"], strict=True):
        shown["setting"] = row["setting"]
    return page


def _num(x) -> str:
    return "–" if x is None else f"{x:.4g}"


def _setting(x) -> str:
    if x is None:
        return "–"
    if isinstance(x, float):
        return f"{x:.6g}"
    return str(x)


def _table(headers: list[str], rows: list[list[str]], text_columns: set[int]) -> str:
    """A table of cells already in HTML; columns in text_columns are left-aligned."""

    def cell(tag: str, i: int, content: str) -> str:
        return f'<{tag} class="t">{content}</{tag}>' if i in text_columns else f"<{tag}>{content}</{tag}>"

    head = "".join(cell("th", i, _esc(h)) for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(cell("td", i, c) for i, c in enumerate(row)) + "</tr>" for row in rows)
    return f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _span(values: list[float]) -> tuple[float, float]:
    lo, hi = min(values), max(values)
    if hi == lo:
        pad = abs(lo) * 0.1 or 1.0
        return lo - pad, hi + pad
    pad = (hi - lo) * 0.05
    return lo - pad, hi + pad


class _Frame:
    """Maps values onto an SVG of width x height inside the margins."""

    def __init__(self, width: int, height: int, xs: tuple[float, float], ys: tuple[float, float]):
        self.width, self.height, self.xs, self.ys = width, height, xs, ys

    def x(self, value: float) -> float:
        lo, hi = self.xs
        return _LEFT + (value - lo) / (hi - lo) * (self.width - _LEFT - _RIGHT)

    def y(self, value: float) -> float:
        lo, hi = self.ys
        return _TOP + (hi - value) / (hi - lo) * (self.height - _TOP - _BOTTOM)

    def open(self, label: str) -> list[str]:
        parts = [f'<svg class="chart" viewBox="0 0 {self.width} {self.height}" role="img" aria-label="{_esc(label)}">']
        lo, hi = self.ys
        for k in range(5):
            value = lo + k * (hi - lo) / 4
            y = self.y(value)
            parts.append(f'<line class="grid" x1="{_LEFT}" x2="{self.width - _RIGHT}" y1="{y:.1f}" y2="{y:.1f}"/>')
            parts.append(f'<text x="{_LEFT - 6}" y="{y + 4:.1f}" text-anchor="end">{_esc(_num(value))}</text>')
        return parts

    def x_label(self, at: float, text: str) -> str:
        return f'<text x="{self.x(at):.1f}" y="{self.height - 8}" text-anchor="middle">{_esc(text)}</text>'


def _dot(frame: _Frame, x: float, y: float, slot: int, radius: float, title: str) -> str:
    return f'<circle class="s{slot}" cx="{frame.x(x):.1f}" cy="{frame.y(y):.1f}" r="{radius}"><title>{_esc(title)}</title></circle>'


def _progress_chart(rep: dict) -> str:
    rows = rep["progress"]
    values = [v for row in rows for v in (row["value"], row["bestSoFar"]) if v is not None]
    if not values:
        return '<p class="note">No feasible search try to draw.</p>'
    frame = _Frame(900, 260, (-0.5, len(rows) - 0.5), _span(values))
    parts = frame.open(f"best {rep['summary']['goal']} so far by try")
    every = max(1, math.ceil(len(rows) / 10))
    parts += [frame.x_label(i, f"try {rows[i]['try']}") for i in range(0, len(rows), every)]
    path, pen = [], "M"
    for i, row in enumerate(rows):
        if row["bestSoFar"] is None:
            continue
        path.append(f"{pen}{frame.x(i):.1f},{frame.y(row['bestSoFar']):.1f}")
        pen = "L"
    parts.append(f'<path class="line s1" d="{" ".join(path)}"><title>best so far</title></path>')
    parts += [_dot(frame, i, row["value"], 2, 3, f"try {row['try']}: {_num(row['value'])}") for i, row in enumerate(rows) if row["value"] is not None]
    parts.append("</svg>")
    return "".join(parts)


def _scatter_chart(rep: dict, name: str) -> str:
    points = rep["scatter"].get(name, [])
    if not points:
        return '<p class="note">No feasible search try to draw.</p>'
    numeric = all(isinstance(x, int | float) and not isinstance(x, bool) for x, _ in points)
    if numeric:
        position = {x: float(x) for x, _ in points}
        frame = _Frame(440, 220, _span(list(position.values())), _span([y for _, y in points]))
        lo, hi = frame.xs
        marks = [(lo + k * (hi - lo) / 4, _num(lo + k * (hi - lo) / 4)) for k in range(5)]
    else:
        labels = sorted({_setting(x) for x, _ in points})
        position = {x: float(labels.index(_setting(x))) for x, _ in points}
        frame = _Frame(440, 220, (-0.5, len(labels) - 0.5), _span([y for _, y in points]))
        every = max(1, math.ceil(len(labels) / 6))
        marks = [(float(i), labels[i]) for i in range(0, len(labels), every)]
    parts = frame.open(f"{rep['summary']['goal']} against {name}")
    parts += [frame.x_label(at, text) for at, text in marks]
    best = {row["setting"]: row["best"] for row in rep["best"]}.get(name)
    top = rep["summary"]["bestValue"]
    for x, y in points:
        chosen = x == best and y == top
        parts.append(_dot(frame, position[x], y, 2 if chosen else 1, 4.5 if chosen else 3, f"{name} {_setting(x)}: {_num(y)}"))
    parts.append("</svg>")
    return "".join(parts)


def _holdout(rep: dict) -> str:
    if not rep["holdoutCommand"]:
        return ""
    return (
        '<h2>Open the holdout</h2><p class="note">The best try passed all four checks. The holdout is opened with the backtest CLI, '
        f'never by the tuner:</p><pre class="cmd"><code>{_esc(rep["holdoutCommand"])}</code></pre>'
    )


def _best_table(rep: dict) -> str:
    if not rep["best"]:
        return '<h2>Best settings against the defaults</h2><p class="note">No setting qualified, so there is no best try.</p>'
    moved = {True: "moved", False: '<span class="note">same</span>'}
    rows = [[_esc(r["setting"]), _esc(_setting(r["best"])), _esc(_setting(r["default"])), moved[r["moved"]]] for r in rep["best"]]
    note = f'<p class="note">Try {_esc(rep["summary"]["bestTry"])}, against the strategy\'s defaults.</p>'
    return "<h2>Best settings against the defaults</h2>" + note + _table(["Setting", "Best", "Default", ""], rows, {0, 3})


def _charts(rep: dict) -> str:
    goal = rep["summary"]["goal"]
    direction = "higher" if rep["summary"]["direction"] == "max" else "lower"
    panels = "".join(f"<figure><figcaption>{_esc(name)}</figcaption>{_scatter_chart(rep, name)}</figure>" for name in rep["study"]["settings"])
    return (
        f'<h2>Progress</h2><p class="note">Best {_esc(goal)} so far ({direction} is better) by search try; dots are each feasible try. '
        "Failed and infeasible tries have no value; plateau runs are left out.</p>"
        + _progress_chart(rep)
        + f'<h2>{_esc(goal)} against each setting</h2><p class="note">Feasible search tries; the best try is the larger dot.</p>'
        + f'<div class="panels">{panels}</div>'
    )


def _checks(rep: dict) -> str:
    gate = rep["gate"]
    lifetime = rep["summary"]["lifetimeTries"]
    tries = _count(lifetime, "lifetime try", "lifetime tries")
    note = f'<p class="note">The deflated Sharpe is judged against {_esc(tries)} for {_esc(rep["summary"]["strategy"])}.</p>'
    if gate is None:
        return f'<h2>Overfitting checks</h2><p class="note">Not run: {_esc(rep["summary"]["verdict"]["text"])}</p>' + note
    rows = []
    for name in sorted(gate["checks"], key=lambda n: gate["checks"][n].get("order", 0)):
        check = gate["checks"][name]
        result = '<span class="pos">pass</span>' if check["passed"] else '<span class="neg">fail</span>'
        rows.append([_esc(check["label"]), _esc(_num(check["value"])), _esc(f"{check['rule']} {_num(check['limit'])}"), result, _esc(check["reason"] or "")])
    return "<h2>Overfitting checks</h2>" + _table(["Check", "Value", "Limit", "Result", "Why"], rows, {0, 3, 4}) + note


def _warnings_list(rep: dict) -> str:
    messages = rep["warnings"]["messages"]
    if not messages:
        return '<h2>Warnings</h2><p class="note">None.</p>'
    return "<h2>Warnings</h2><ul>" + "".join(f"<li>{_esc(m)}</li>" for m in messages) + "</ul>"


def _tries(rep: dict) -> str:
    if not rep["trials"]:
        return '<h2>Tries</h2><p class="note">No try yet.</p>'
    status_class = {"failed": "neg", "infeasible": "note", "asked": "note"}
    rows = []
    for t in rep["trials"]:
        params = t["params"] or {}
        names = [name for name in rep["study"]["settings"] if name in params] + sorted(name for name in params if name not in rep["study"]["settings"])
        settings = ", ".join(f"{name}={_setting(params[name])}" for name in names)
        status = t["status"] if t["status"] != "asked" else "unfinished"
        css = status_class.get(t["status"])
        rows.append(
            [
                _esc(t["number"]),
                _esc(t["batch"]),
                "plateau" if t["plateau"] else "search",
                f'<span class="{css}">{_esc(status)}</span>' if css else _esc(status),
                _esc(_num(t["value"])) if t["status"] == "ok" else "",
                _esc(settings),
                _esc(_short(t["error"] or "")),
            ]
        )
    return "<h2>Tries</h2>" + _table(["Try", "Batch", "Kind", "Status", "Goal value", "Settings", "Error"], rows, {2, 3, 5, 6})


def _manifest(rep: dict) -> str:
    study = json.dumps(rep["study"], indent=1, sort_keys=True, ensure_ascii=False)
    parts = [f"<h2>Study and manifest</h2><details><summary>Study file as run</summary><pre>{_esc(study)}</pre></details>"]
    if rep["manifest"] is not None:
        manifest = json.dumps(rep["manifest"], indent=1, sort_keys=True, ensure_ascii=False)
        parts.append(f"<details><summary>Manifest of the best try</summary><pre>{_esc(manifest)}</pre></details>")
    return "".join(parts)


def html_page(rep: dict) -> str:
    """The report as one self-contained HTML page (see the module text)."""
    rep = _page_texts(rep)
    summary, study = rep["summary"], rep["study"]
    status = summary["verdict"]["status"]
    css = {"passed": "pass", "gate not met": "fail", "no setting qualified": "fail"}.get(status, "")
    overlays = ", ".join(study["overlays"]) or "none"
    sub = (
        f"study {study['name']} · strategy {study['strategy']} · overlays {overlays} · sampler {study['sampler']}, seed {study['seed']}, "
        f"{_count(study['workers'], 'worker', 'workers')} · {_count(study['tries'], 'try', 'tries')} planned"
    )
    body = [
        f'<h1 class="{css}">{_esc(summary["line"])}</h1>' if css else f"<h1>{_esc(summary['line'])}</h1>",
        f'<p class="sub">{_esc(sub)}</p>',
        f'<p class="neg">{_esc(summary["ledgerWarning"])}</p>' if summary["ledgerWarning"] else "",
        f'<p class="note">{_esc(rep["message"])}</p>',
        _holdout(rep),
        _best_table(rep),
        _charts(rep),
        _checks(rep),
        _warnings_list(rep),
        _tries(rep),
        _manifest(rep),
    ]
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta name="color-scheme" content="light dark"><title>{_esc(summary["line"])}</title><style>{_CSS}</style></head>'
        f"<body><main>{''.join(body)}</main></body></html>\n"
    )
