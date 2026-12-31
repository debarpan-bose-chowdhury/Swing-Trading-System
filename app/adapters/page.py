"""The daily run's HTML report (design S12, 6.13; Deba, Dec 24: "Own renderer, rule exception", CONVENTIONS §16): one page per run
day, from the signal files the run wrote, readable in any browser with no script, stylesheet file or network.

For each portfolio that ran (live, shadow, each paper entry), in that order: the strategy, its settings file and version, the plan
(runs, rebalance, why), a failed check when there was one, the facts the strategy reported (the market regime, for one), the orders
after the risk manager's review with each verdict, the risk manager's own sells, the trail (for every stock the session touched: why it
was in or out of the universe, its score, rank, kept or new, target, order, stop and the risk manager's verdict), every check, the
warnings and how long each step took. The run time against the 5-minute budget heads the page.

Pure apart from write(): render() takes the signal documents and returns the page, so the same page comes from the same files."""

from __future__ import annotations

import html
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.fileio import write_text_atomic
from app.files import safe_path

TRAIL_COLUMNS = (  # (field in the trail, column heading); verdict is added from the review
    ("ticker", "Stock"), ("group", "Group"), ("universe", "Universe"), ("held_qty", "Held"), ("price", "Price"), ("score", "Score"),
    ("rank", "Rank"), ("status", "Status"), ("rank_reason", "Why"), ("exit", "Exit"), ("exit_qty", "Exit qty"),
    ("target_weight", "Target weight"), ("target_shares", "Target shares"), ("target_reason", "Target reason"), ("order_side", "Order"),
    ("order_qty", "Qty"), ("order_reason", "Order reason"), ("skipped", "Skipped"), ("note", "Note"), ("stop", "Stop"),
)
STYLE = ("body{font-family:system-ui,sans-serif;margin:24px;color:#222}h1{font-size:22px}h2{font-size:18px;margin-top:32px;"
         "border-bottom:1px solid #ccc}h3{font-size:15px}table{border-collapse:collapse;font-size:13px;margin:8px 0}"
         "th,td{border:1px solid #ddd;padding:3px 6px;text-align:left;vertical-align:top}th{background:#f3f3f3}"
         ".bad{color:#a00;font-weight:600}.ok{color:#070}.muted{color:#777}")


def _cell(value: object) -> str:
    """A table cell's text: numbers to 4 decimals at most, objects as compact JSON, None and NaN as empty."""
    if value is None or isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        text = f"{value:,.4f}".rstrip("0").rstrip(".")
        return "0" if text == "-0" else text
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _table(headings: Sequence[str], rows: Sequence[Sequence[object]], empty: str) -> str:
    if not rows:
        return f'<p class="muted">{html.escape(empty)}</p>'
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headings)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(_cell(v))}</td>" for v in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _verdicts(sig: Mapping) -> dict[str, str]:
    """ticker -> the risk manager's verdicts on its orders that day (status, the rule that bound, quantities)."""
    out: dict[str, list[str]] = {}
    for v in sig.get("verdicts") or []:
        text = f"{v.get('side')} {v.get('status')}"
        if v.get("rule"):
            text += f" ({v['rule']})"
        if v.get("qtyIn") is not None and v.get("qtyOut") != v.get("qtyIn"):
            text += f" {v.get('qtyIn')}->{v.get('qtyOut')}"
        out.setdefault(str(v.get("ticker")), []).append(text)
    return {t: "; ".join(vs) for t, vs in out.items()}


def _portfolio(sig: Mapping) -> str:
    s = sig.get("strategy") or {}
    title = f"{sig.get('portfolio', '?')}: {s.get('label') or s.get('name', '?')} {s.get('version', '')}"
    plan = sig.get("plan") or {}
    status = sig.get("status", "?")
    parts = [f"<h2>{html.escape(title)}</h2>",
             f'<p>Status: <span class="{"ok" if status == "ok" else "bad"}">{html.escape(str(status))}</span>'
             f" &middot; settings {html.escape(str(s.get('settingsFile', '')))}"
             f" &middot; runs {html.escape(_cell(plan.get('runs')))}, rebalance {html.escape(_cell(plan.get('rebalance')))}"
             f" &middot; orders execute {html.escape(str(sig.get('executionDate', '')))} at the {html.escape(str(sig.get('executionAt', 'open')))}"
             f"{' &middot; ' + html.escape(str(plan['reason'])) if plan.get('reason') else ''}</p>"]
    if sig.get("strategyCheck"):
        c = sig["strategyCheck"]
        parts.append(f'<p class="bad">Check failed: {html.escape(str(c.get("check")))}: {html.escape(str(c.get("detail")))}. '
                     "No strategy orders today; the risk manager's own sells still go out.</p>")
    if sig.get("cashReason"):
        parts.append(f"<p>Holding cash: {html.escape(str(sig['cashReason']))}</p>")
    nav = sig.get("nav") or {}
    parts.append(f"<p>NAV {html.escape(_cell(nav.get('navInr')))} &middot; cash {html.escape(_cell(nav.get('cashInr')))} &middot; invested "
                 f"{html.escape(_cell(nav.get('investedPct')))}</p>")
    facts = sig.get("facts") or {}
    parts += ["<h3>Facts</h3>", _table(("Fact", "Value"), [(k, facts[k]) for k in sorted(facts)], "No facts reported.")]
    verdicts = _verdicts(sig)
    actions = [(a.get("ticker"), a.get("side"), a.get("kind"), a.get("qty"), a.get("refPriceInr"), a.get("reason"), a.get("stop"),
                verdicts.get(str(a.get("ticker")), "")) for a in sig.get("actions") or []]
    parts += ["<h3>Orders after the risk manager's review</h3>",
              _table(("Stock", "Side", "Kind", "Qty", "Price", "Reason", "Stop", "Verdict"), actions, "No orders.")]
    trail = sig.get("trail") or []
    rows = [[r.get(f) for f, _ in TRAIL_COLUMNS] + [verdicts.get(str(r.get("ticker")), "")] for r in trail]
    parts += ["<h3>Trail</h3>", _table([h for _, h in TRAIL_COLUMNS] + ["Verdict"], rows, "No stock was touched today.")]
    checks = [(c.get("code"), "passed" if c.get("passed") else "FAILED", c.get("detail")) for c in sig.get("checks") or []]
    parts += ["<h3>Checks</h3>", _table(("Check", "Result", "Detail"), checks, "No checks ran.")]
    warnings = sig.get("warnings") or []
    parts += ["<h3>Warnings</h3>", _table(("Warning",), [(w,) for w in warnings], "None.")]
    durations = sig.get("durations") or {}
    parts += ["<h3>Step durations (seconds)</h3>", _table(("Step", "Seconds"), [(k, durations[k]) for k in durations], "Not recorded.")]
    return "\n".join(parts)


def render(asof: str, signals: Sequence[Mapping], run_seconds: float | None = None, budget_seconds: int | None = None) -> str:
    """The day's page from its signal documents (live first, then the shadow, then each paper entry, as given)."""
    head = f"<h1>Daily run {html.escape(asof)}</h1>"
    if run_seconds is not None:
        over = budget_seconds is not None and run_seconds > budget_seconds
        budget = f" of the {budget_seconds // 60}-minute budget" if budget_seconds is not None else ""
        head += f'<p>Run time: <span class="{"bad" if over else "ok"}">{run_seconds:.1f}s</span>{budget}</p>'
    body = "\n".join(_portfolio(s) for s in signals) if signals else '<p class="bad">No signal file was written for this day.</p>'
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Daily run {html.escape(asof)}</title>'
            f"<style>{STYLE}</style></head><body>{head}\n{body}</body></html>\n")


def write(folder: Path, asof: str, files: Sequence[Path], run_seconds: float | None = None, budget_seconds: int | None = None) -> Path:
    """Render the signal files that exist (in the order given) to folder/report_<asof>.html, atomically, inside the working
    directory; the page's path."""
    signals = [json.loads(p.read_text(encoding="utf-8")) for p in files if p.is_file()]
    path = safe_path(Path(folder) / f"report_{asof}.html")
    return write_text_atomic(path, render(asof, signals, run_seconds, budget_seconds))
