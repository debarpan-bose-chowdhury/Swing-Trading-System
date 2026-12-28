"""The run report: one dict (schemaVersion 2) built from what a finished run produced, written as JSON and as one HTML file.

build() only formats: it reads the loop's Result, the tax assessment, the post-tax curve, the benchmark, the rolling windows, the
verdict and the holdout block the runner already computed, plus the Evaluator's metrics of those curves. It re-runs nothing.

JSON (backtest/data/runs/<run>.json): plain JSON types only. Dates are ISO strings, NaN and infinity are null, tuples are lists,
so json.loads(json.dumps(rep)) == rep.

HTML (the same name, .html): one self-contained file with inline CSS and inline SVG only (no scripts, no web addresses: each web
address inside a text is replaced by "(address left out)" on the page and stays in the JSON). Every piece of text is escaped. The first text
is the verdict line. Light and dark follow prefers-color-scheme. Charts draw at most MAX_POINTS points per line.
"""

import html
import json
import math
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backtest.files import write_text_atomic
from evaluator import api as evaluator
from portfolio.api import fifo_pieces

SCHEMA_VERSION = 2
MAX_POINTS = 1000

# --- labels every report carries (the runner picks the ones that apply) ------------------------------------------------
LABELS = ["Charges at current Angel One rates for all years",
          "Tax is an estimate: no surcharge, loss carry-forward, 2018 grandfathering or dividend income tax"]
PIT_LABEL = ("Point-in-time universe (liquidity-rank buckets from the market data store, dead names included); residual bias: holes in "
             "the top 150, dividends only where the store has them, mergers exit at the last price")
TODAY_LABEL = "today's names: biased upward (survivorship: today's bucket members with today's bucket labels)"
PRICE_BENCH_LABEL = ("benchmark: Nifty 50 price index — no TRI in the market data store (python -m marketdata import-tri FILE); this "
                     "understates the benchmark")
TRI_BENCH_LABEL = "benchmark: Nifty 50 TRI (from the market data store); the Nifty 50 price index is shown as a second line"
SPLIT_LABEL = ("Prices are split-adjusted as of the store's newest day (the engine trades the adjusted series, not the raw prices): "
               "quantities are in split-adjusted units")
WINDOWS_LABEL = ("Rolling windows are cut from one run (one continuous post-tax curve, each window starting with what the strategy "
                 "held), not separate runs")
NO_DIVIDENDS_LABEL = "No dividends in the market data store for these names: no dividends credited"
VS_BENCH_LABEL = ("vs-benchmark figures compare each curve with the benchmark's pre-tax curve; the verdict compares the post-tax "
                  "curve with a taxed buy-and-hold of the benchmark")
VERDICT_TAX_LABEL = ("The verdict's tax is not like for like: the benchmark is taxed as if sold at each window or holdout end, but the "
                     "strategy is charged only the tax it has realised by each 31 March, so its unrealised gains and the current "
                     "year's realised tax are not charged at a window end. This tilts pass/fail toward the strategy (a little for "
                     "short holds, more for long ones)")

BENCH_NAMES = {"tri": "Nifty 50 TRI", "price": "Nifty 50 price index"}
VS_BENCH = evaluator.VS_BENCH_KEYS
RETURN_KEYS = ("cagr", "vol", "sharpe", "sortino", "calmar", "maxDrawdown", "maxDrawdownDays", "timeUnderWaterDays", "sharpeTV", "sortinoTV")

WARNING_MEANINGS = {
    "DELIST_GRACE": "a held name had no price row on a session and is being held through the grace period (ledger.delistGraceSessions) "
                    "before write-off; meanwhile it is valued at its last close (a one-bar gap that resumes is never written off)",
    "VOLUME_CAP": "an order was larger than the volume cap allows on a session; the rest spilled to the next session's open",
    "CIRCUIT_LOCK": "the session looked locked at a price band (Open = High = Low = Close), so the order waited",
    "SHADOW_NO_OPEN": "an order's name had no usable open on the fill session, so it did not fill that day",
    "SHADOW_SHORTFALL": "a buy cost more than the cash after charges, so it was cut to what the cash covered",
    "INDEX_ROW_ON_CLOSED_DAY": "the index has a row on a day the NSE calendar calls closed",
    "BENCH_GAP": "the Nifty index has no row for this trading day; the previous close was used",
    "NO_ROW": "the strategy's data check: a held name had no price row on the session (DELIST_GRACE says how the ledger held it)",
    "ATR_UNAVAILABLE": "a held name's ATR could not be computed, so it had no ATR stop that session",
    "LIQUIDITY": "a sell was larger than the liquidity limit of the name's average daily traded value",
    "NOT_READY": "after the run's start the strategy's schedule said it was not ready (its readiness should stay once reached), "
                 "so the run's first day may be wrong",
    "CHECK_FAILED": "a check of the strategy's session failed, so the session sent no orders (the item names the check)",
    "NAV_JUMP": "the NAV moved by more than the portfolio's jump limit in one session",
    "CAP_NOT_REACHED": "a cap needed a trim below the minimum order size, so the book stayed over the cap (the item is the excess in rupees)",
}
OTHER_WARNING = "raised by the strategy or the engine; see the strategy's documentation"


def split_label(as_of: str | None) -> str:
    """The price-adjustment label: SPLIT_LABEL for a run with the holdout open (as_of None), else the day a locked run's prices were
    adjusted as of (backtest.data.load_pit adjusts them as of the day before the holdout start)."""
    if as_of is None:
        return SPLIT_LABEL
    return (f"Prices are split-adjusted as of {as_of}, the day before the holdout start (the engine trades the adjusted series, not the "
            "raw prices): quantities are in split-adjusted units")


def definitions(rf: float, days: int) -> dict[str, str]:
    """What each metric that needs it means, in words (the report carries them next to the numbers)."""
    tv = "from TradingView docs: monthly returns, 2% annual risk-free"
    return {
        "sharpe": f"daily returns x sqrt({days}), risk-free {rf:.2%} a year from the config (evaluator/config.json evaluator.riskFreeRatePct)",
        "sortino": f"daily returns x sqrt({days}), downside deviation, risk-free {rf:.2%} a year from the config",
        "sharpeTV": f"{tv}; not annualised",
        "sortinoTV": f"{tv}; not annualised",
        "turnover": "two-sided turnover per year: traded value (buys plus sells) / average NAV / years",
        "chargesShare": "total charges / starting capital",
        "maxDrawdownDays": "calendar days from the peak before the deepest trough to its recovery (or the last day)",
        "timeUnderWaterDays": "the longest spell under a previous peak, in calendar days",
        "trades": "closed round trips (FIFO pieces of a buy lot and a sell)",
        "exposure": "share of sessions with any position",
        "vsBenchmark": VS_BENCH_LABEL,
    }


# --- JSON-safe values --------------------------------------------------------------------------------------------------
def clean(x) -> Any:
    """x with JSON types only: dict keys as text, tuples and arrays as lists, numpy scalars as Python ones, NaN/inf/NA as None, dates
    as ISO text (a datetime at midnight as its date), a Path as text."""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, np.ndarray, pd.Index)):
        return [clean(v) for v in x]
    if x is None or isinstance(x, str):
        return x
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return float(x) if math.isfinite(x) else None
    if x is pd.NaT or x is pd.NA:
        return None
    if isinstance(x, datetime):
        return x.date().isoformat() if x.time() == datetime.min.time() else x.isoformat()
    if isinstance(x, date):
        return x.isoformat()
    return str(x)


def _curve(s: pd.Series, dates: list[str], digits: int) -> list:
    v = s.reindex(dates).to_numpy(float)
    return [round(float(a), digits) if math.isfinite(a) else None for a in v]


def warning_kinds(counts: dict) -> list[dict]:
    """The loop's warnings ("KIND:item" -> sessions raised) grouped by kind: count (one per item per session), names (distinct
    items), the first ten items, and what the kind means."""
    groups: dict[str, dict] = {}
    for key, n in counts.items():
        kind, _, item = str(key).partition(":")
        g = groups.setdefault(kind, {"count": 0, "items": set()})
        g["count"] += int(n)
        if item:
            g["items"].add(item)
    return [{"kind": k, "count": g["count"], "names": len(g["items"]), "examples": sorted(g["items"])[:10],
             "meaning": WARNING_MEANINGS.get(k, OTHER_WARNING)} for k, g in sorted(groups.items())]


def round_trips(fills: pd.DataFrame, reasons: list[str]) -> list[dict]:
    """Closed round trips: one per FIFO (buy lot, sell) piece the portfolio cuts (portfolio.api.fifo_pieces), with both reasons (row-aligned with fills; a
    ValueError otherwise). pnlInr is after the buy and sell charges allocated to the piece; holdingDays are calendar days."""
    if fills.empty:
        return []
    why = _reasons(fills, reasons)
    bucket = fills.bucket.tolist()
    out = []
    for p in fifo_pieces(fills).itertuples():
        out.append({"ticker": p.ticker, "bucket": bucket[p.sell_row], "entryDate": str(p.buy_date), "exitDate": str(p.sell_date),
                    "qty": p.qty, "entryPrice": p.buy_price, "exitPrice": p.sell_price, "pnlInr": round(float(p.pnl), 2),
                    "return": round(p.sell_price / p.buy_price - 1, 6) if p.buy_price else None,
                    "holdingDays": (date.fromisoformat(str(p.sell_date)) - date.fromisoformat(str(p.buy_date))).days,
                    "longTerm": p.long, "entryReason": why[p.buy_row], "exitReason": why[p.sell_row]})
    return out


def _reasons(fills: pd.DataFrame, reasons: list[str]) -> list[str]:
    if len(reasons) != len(fills):
        raise ValueError(f"{len(reasons)} reasons for {len(fills)} fills: the run's reasons must be row-aligned with its fills")
    return list(reasons)


def _split_metrics(m: dict) -> dict:
    return {k: v for k, v in m.items() if k not in VS_BENCH} | {"vsBenchmark": {k: m.get(k) for k in VS_BENCH}}


# --- build -------------------------------------------------------------------------------------------------------------
def build(result, *, config: dict, manifest: dict, labels: list[str], taxes: dict, post_tax: pd.Series, bench: pd.Series, bench_kind: str,
          windows_df: pd.DataFrame, verdict: dict, holdout, holdout_start: str, capital: float, extra_warnings: dict | None = None) -> dict:
    """The whole report dict (see the module text). result: loop.Result. config: {"backtest": the merged run config, "strategy": ...,
    "costs": ..., "evaluator": the Evaluator's settings} as the run used them. taxes: evaluator.api.tax_by_year. post_tax:
    evaluator.api.post_tax_curve. bench: benchmark closes by ISO date ("tri" or "price"). windows_df / verdict / holdout: the
    Evaluator's windows and verdict and the runner's holdout block ("not opened" when locked). capital: the starting capital.
    extra_warnings: more "KIND:item" counts."""
    nav, fills = result.nav, result.fills
    dates = [str(d) for d in nav.date]
    start, end = dates[0], dates[-1]
    bench = pd.Series(bench.to_numpy(float), index=[str(d) for d in bench.index])
    bench_span = bench[(bench.index >= start) & (bench.index <= end)]
    post_frame = nav.assign(nav=post_tax.to_numpy(float))
    ecfg = config["evaluator"]
    rf, days = ecfg["evaluator"]["riskFreeRatePct"], ecfg["evaluator"]["tradingDaysPerYear"]
    pre_m = evaluator.metrics(nav, bench_span, fills, capital=capital, cfg=ecfg)
    post_m = evaluator.metrics(post_frame, bench_span, fills, capital=capital, cfg=ecfg)
    bench_m = evaluator.metrics(bench_span, None, cfg=ecfg)
    why = _reasons(fills, result.reasons)
    counts = dict(result.warnings) | dict(extra_warnings or {})
    charges = fills.charges.astype(float) if len(fills) else pd.Series(dtype=float)
    side = fills.side if len(fills) else pd.Series(dtype=str)
    total_charges = float(charges.sum())
    price_index = pd.Series(nav.bench_close.to_numpy(float), index=dates)
    dividends = round(sum(d["amountInr"] for d in result.dividends), 2)
    rep = {
        "schemaVersion": SCHEMA_VERSION,
        "headline": None,
        "manifest": manifest,
        "verdict": verdict,
        "holdoutStart": holdout_start,
        "holdout": holdout,
        "labels": list(labels),
        "window": {"start": start, "end": end, "sessions": len(nav)},
        "benchmark": bench_kind,
        "benchmarkName": BENCH_NAMES.get(bench_kind, bench_kind),
        "metrics": {"preTax": _split_metrics(pre_m), "postTax": _split_metrics(post_m),
                    "benchmark": {k: bench_m.get(k) for k in RETURN_KEYS}, "definitions": definitions(rf, days)},
        "perYear": {"preTax": evaluator.per_year(nav), "postTax": evaluator.per_year(post_tax), "benchmark": evaluator.per_year(bench_span)},
        "stress": evaluator.stress(nav, config["backtest"]["stress"]),
        "windows": windows_df.to_dict("records"),
        "curves": {"dates": dates, "navPreTax": _curve(pd.Series(nav.nav.to_numpy(float), index=dates), dates, 2),
                   "navPostTax": _curve(pd.Series(post_tax.to_numpy(float), index=dates), dates, 2),
                   "benchmark": _curve(bench_span, dates, 4),
                   "priceIndex": _curve(price_index, dates, 4) if bench_kind == "tri" else None},
        "fills": [r | {"reason": w} for r, w in zip(fills.to_dict("records"), why, strict=True)],
        "trades": round_trips(fills, why),
        "costs": {"chargesInr": round(total_charges, 2), "buyChargesInr": round(float(charges[side == "BUY"].sum()), 2),
                  "sellChargesInr": round(float(charges[side == "SELL"].sum()), 2),
                  "chargesShare": round(total_charges / capital, 6) if capital else None,
                  "taxInr": round(sum(t["taxInr"] for t in taxes.values()), 2),
                  "dividendsInr": dividends},
        "tax": taxes,
        "warnings": {"kinds": warning_kinds(counts), "counts": counts},
        "restarts": list(result.restarts),
        "dividendsInr": dividends,
        "delisted": list(result.delisted),
        "config": config,
    }
    rep = clean(rep)
    rep["headline"] = verdict_line(rep)
    return rep


def verdict_line(rep: dict) -> str:
    """The report's first line: the verdict against the benchmark, with the holdout opening and its reason when it was opened."""
    v, ws = rep["verdict"], rep["windows"]
    won, n = sum(1 for w in ws if w["won"]), len(ws)
    need = rep["config"]["evaluator"]["pass"]["windowPassShare"]
    bench = rep.get("benchmarkName") or BENCH_NAMES.get(rep["benchmark"], rep["benchmark"])
    count = f"{won} of {n} beat the taxed {bench}; need {need:.0%}"
    if v["holdout"] == "not opened":
        line = f"Verdict: windows: {v['windows']} ({count}), holdout: not opened"
    elif v["pass"]:
        line = f"Verdict: PASS — beat the {bench} on the holdout and in {won} of {n} windows (need {need:.0%})"
    else:
        line = f"Verdict: FAIL — holdout: {v['holdout']}, windows: {v['windows']} ({count})"
    h = rep["holdout"]
    if isinstance(h, dict):
        line += f" · holdout opening {h.get('opening')}" + (f", reason: {h['reason']}" if h.get("reason") else "")
    return line


def write_json(rep: dict, path: Path) -> Path:
    path = Path(path)
    write_text_atomic(path, json.dumps(rep, indent=1, ensure_ascii=False, allow_nan=False))
    return path


def write_html(rep: dict, path: Path) -> Path:
    path = Path(path)
    page = html_page(rep)
    write_text_atomic(path, page)
    return path


# --- HTML --------------------------------------------------------------------------------------------------------------
CSS = """
:root{color-scheme:light;--bg:#ffffff;--panel:#f5f5f5;--fg:#191919;--muted:#666666;--grid:#e0e0e0;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--good:#008a17;--bad:#ec4647}
@media (prefers-color-scheme: dark){:root{color-scheme:dark;--bg:#191919;--panel:#232323;--fg:#efefef;--muted:#9c9c9c;--grid:#3a3a3a;
--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--good:#0aac23;--bad:#eb6263}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px 20px 48px}
h1{font-size:1.35rem;margin:.4rem 0 .2rem}h1.pass{color:var(--good)}h1.fail{color:var(--bad)}
h2{font-size:1.1rem;margin:2rem 0 .5rem;border-bottom:1px solid var(--grid);padding-bottom:.2rem}
.sub,.note{color:var(--muted)}.note{font-size:.88rem}
table{border-collapse:collapse;margin:.4rem 0;font-variant-numeric:tabular-nums}
th,td{padding:3px 10px;border-bottom:1px solid var(--grid);text-align:right;vertical-align:top}
th:first-child,td:first-child,td.t,th.t{text-align:left}th{color:var(--muted);font-weight:600}
.wrap{overflow-x:auto}details{margin:.3rem 0;background:var(--panel);border-radius:6px;padding:.3rem .6rem}
summary{cursor:pointer}pre{white-space:pre-wrap;word-break:break-word;font-size:.8rem}
.chart{width:100%;height:auto;display:block}.chart text{fill:var(--muted);font-size:11px}
.chart .grid{stroke:var(--grid);stroke-width:1}.chart .zero{stroke:var(--muted);stroke-width:1}
.ln{fill:none;stroke-width:2;stroke-linejoin:round}.dash{stroke-dasharray:5 4}
.s1{stroke:var(--s1);fill:var(--s1)}.s2{stroke:var(--s2);fill:var(--s2)}.s3{stroke:var(--s3);fill:var(--s3)}.s4{stroke:var(--s4);fill:var(--s4)}
path.ln.s1,path.ln.s2,path.ln.s3,path.ln.s4{fill:none}rect.s1,rect.s2{stroke:var(--bg);stroke-width:2}
.legend{list-style:none;padding:0;margin:.2rem 0;display:flex;flex-wrap:wrap;gap:4px 18px;font-size:.88rem}
.key{display:inline-block;width:18px;height:3px;margin:0 6px 3px 0;vertical-align:middle;border-radius:2px}
.k1{background:var(--s1)}.k2{background:var(--s2)}.k3{background:var(--s3)}.k4{background:var(--s4)}
.pos{color:var(--good)}.neg{color:var(--bad)}
"""
W, H, PL, PR, PT, PB = 900, 280, 70, 16, 12, 26


def e(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


# A word that is, or looks like, a web address: anything with "://" (any scheme), any word holding "http", and a bare www. name.
WORD, WWW = re.compile(r"\S+"), re.compile(r"\bwww\.\S+", re.IGNORECASE)
URL_GAP = "(address left out)"


def _scrub(text: str) -> str:
    """text with each web-address word replaced by URL_GAP; checks word by word so no pattern backtracks over long text."""
    def word(m: re.Match) -> str:
        w = m.group()
        return URL_GAP if "://" in w or "http" in w.lower() else WWW.sub(URL_GAP, w)
    return WORD.sub(word, text)


def _no_urls(x):
    """x with each web address inside its texts replaced by URL_GAP, the rest of each text kept (the page carries no address; the
    JSON keeps them)."""
    if isinstance(x, dict):
        return {k: _no_urls(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_no_urls(v) for v in x]
    if isinstance(x, str):
        return _scrub(x)
    return x


def pct(x, digits: int = 2) -> str:
    return "–" if x is None else f"{x:.{digits}%}"


def fnum(x, digits: int = 2) -> str:
    return "–" if x is None else f"{x:,.{digits}f}"


def inr(x) -> str:
    return "–" if x is None else f"₹{x:,.0f}"


def inr_short(x: float) -> str:
    """An axis label in crore / lakh (₹1.25 Cr, ₹12.3 L), else rupees."""
    a = abs(x)
    return f"₹{x / 1e7:,.2f} Cr" if a >= 1e7 else f"₹{x / 1e5:,.1f} L" if a >= 1e5 else f"₹{x:,.0f}"


def _signed(x, text: str) -> str:
    return f'<span class="{"pos" if x > 0 else "neg"}">{e(text)}</span>' if x else e(text)


def _table(headers: list[str], rows: list[list[str]], left: int = 1) -> str:
    """rows: cells already escaped (or built from escaped parts). The first `left` columns are left-aligned."""
    head = "".join(f'<th class="t">{e(h)}</th>' if i < left else f"<th>{e(h)}</th>" for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(f'<td class="t">{c}</td>' if i < left else f"<td>{c}</td>" for i, c in enumerate(r)) + "</tr>"
                   for r in rows)
    return f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _legend(items: list[tuple[str, int]]) -> str:
    return '<ul class="legend">' + "".join(f'<li><span class="key k{k}"></span>{e(name)}</li>' for name, k in items) + "</ul>"


def _sample(n: int, keep: set[int], cap: int = MAX_POINTS) -> list[int]:
    """At most `cap` indices of 0..n-1: every k-th, the last, and the `keep` ones (each line's extremes)."""
    if n <= cap:
        return list(range(n))
    room = max(cap - len(keep) - 1, 2)
    step = math.ceil(n / room)
    return sorted(set(range(0, n, step)) | {n - 1} | keep)


def _ticks(lo: float, hi: float) -> list[float]:
    return [lo + k * (hi - lo) / 4 for k in range(5)]


def _year_marks(dates: list[str], x) -> str:
    firsts, seen = [], set()
    for i, d in enumerate(dates):
        if d[:4] not in seen:
            seen.add(d[:4])
            firsts.append(i)
    every = max(1, math.ceil(len(firsts) / 12))
    return "".join(f'<text x="{x(i):.1f}" y="{H - 8}" text-anchor="middle">{e(dates[i][:4])}</text>' for i in firsts[::every])


def line_chart(dates: list[str], lines: list[tuple[str, list, int, bool]], fmt, label: str, zero: bool = False) -> str:
    """An SVG line chart on one y-axis. lines: (name, values aligned with dates (None for a gap), colour slot 1-4, dashed)."""
    n = len(dates)
    keep: set[int] = set()
    for _, vals, _, _ in lines:
        finite = [(v, i) for i, v in enumerate(vals) if v is not None]
        if finite:
            keep |= {min(finite)[1], max(finite)[1]}
    idx = _sample(n, keep)
    seen = [v for _, vals, _, _ in lines for i in idx if (v := vals[i]) is not None]
    if n < 2 or not seen:
        return '<p class="note">Not enough data to draw.</p>'
    lo, hi = min(seen), max(seen)
    if zero:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if hi == lo:
        hi = lo + 1.0
    span = hi - lo
    lo, hi = lo - span * 0.04, hi + span * 0.04

    def x(i):
        return PL + i / (n - 1) * (W - PL - PR)

    def y(v):
        return PT + (hi - v) / (hi - lo) * (H - PT - PB)

    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(label)}">']
    for t in _ticks(lo, hi):
        parts.append(f'<line class="grid" x1="{PL}" x2="{W - PR}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>'
                     f'<text x="{PL - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{e(fmt(t))}</text>')
    if zero:
        parts.append(f'<line class="zero" x1="{PL}" x2="{W - PR}" y1="{y(0):.1f}" y2="{y(0):.1f}"/>')
    parts.append(_year_marks(dates, x))
    for name, vals, slot, dashed in lines:
        d, pen = [], "M"
        for i in idx:
            v = vals[i]
            if v is None:
                pen = "M"
                continue
            d.append(f"{pen}{x(i):.1f},{y(v):.1f}")
            pen = "L"
        if d:
            parts.append(f'<path class="ln s{slot}{" dash" if dashed else ""}" d="{" ".join(d)}"><title>{e(name)}</title></path>')
    parts.append("</svg>")
    return "".join(parts)


def bar_chart(years: list[str], series: list[tuple[str, dict, int]], label: str) -> str:
    """Grouped SVG bars per calendar year (a hover title on each bar). series: (name, {year: return}, colour slot)."""
    vals = [s[y] for _, s, _ in series for y in years if s.get(y) is not None]
    if not vals:
        return '<p class="note">No calendar years to draw.</p>'
    lo, hi = min(*vals, 0.0), max(*vals, 0.0)
    if hi == lo:
        hi = lo + 0.01
    span = hi - lo
    lo, hi = lo - span * 0.05, hi + span * 0.05

    def y(v):
        return PT + (hi - v) / (hi - lo) * (H - PT - PB)

    group = (W - PL - PR) / len(years)
    bw = max(min(group * 0.8 / len(series), 28), 2)
    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(label)}">']
    for t in _ticks(lo, hi):
        parts.append(f'<line class="grid" x1="{PL}" x2="{W - PR}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>'
                     f'<text x="{PL - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{e(pct(t, 0))}</text>')
    every = max(1, math.ceil(len(years) / 20))
    for g, yr in enumerate(years):
        x0 = PL + g * group + (group - bw * len(series)) / 2
        for k, (name, s, slot) in enumerate(series):
            v = s.get(yr)
            if v is None:
                continue
            top, bottom = (y(v), y(0)) if v >= 0 else (y(0), y(v))
            parts.append(f'<rect class="s{slot}" x="{x0 + k * bw:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{max(bottom - top, 1):.1f}" '
                         f'rx="2"><title>{e(f"{yr} {name}: {pct(v)}")}</title></rect>')
        if g % every == 0:
            parts.append(f'<text x="{PL + (g + 0.5) * group:.1f}" y="{H - 8}" text-anchor="middle">{e(yr)}</text>')
    parts.append(f'<line class="zero" x1="{PL}" x2="{W - PR}" y1="{y(0):.1f}" y2="{y(0):.1f}"/></svg>')
    return "".join(parts)


def _rescale(vals: list, base) -> list:
    first = next((v for v in vals if v is not None), None)
    if not first or base is None:
        return [None] * len(vals)
    return [None if v is None else v / first * base for v in vals]


def _drawdown(vals: list) -> list:
    out, peak = [], None
    for v in vals:
        if v is None:
            out.append(None)
            continue
        peak = v if peak is None else max(peak, v)
        out.append(v / peak - 1 if peak else None)
    return out


METRIC_ROWS = [("cagr", "CAGR", pct), ("vol", "Annual volatility", pct), ("sharpe", "Sharpe", fnum), ("sortino", "Sortino", fnum),
               ("calmar", "Calmar", fnum), ("maxDrawdown", "Max drawdown", pct), ("maxDrawdownDays", "Max drawdown length (days)", fnum),
               ("timeUnderWaterDays", "Longest time under water (days)", fnum), ("sharpeTV", "Sharpe (TradingView)", fnum),
               ("sortinoTV", "Sortino (TradingView)", fnum), ("profitFactor", "Profit factor", fnum), ("winRate", "Win rate", pct),
               ("avgWin", "Average win", inr), ("avgLoss", "Average loss", inr), ("expectancy", "Expectancy per trade", inr),
               ("exposure", "Exposure", pct), ("turnover", "Turnover (two-sided, per year)", lambda v: fnum(v) + "x"),
               ("chargesShare", "Charges / starting capital", pct), ("trades", "Round trips", lambda v: fnum(v, 0))]
VS_ROWS = [("excessCagr", "Excess CAGR", pct), ("beta", "Beta", fnum), ("alpha", "Alpha (annual)", pct),
           ("trackingError", "Tracking error", pct), ("informationRatio", "Information ratio", fnum),
           ("upCapture", "Up capture", fnum), ("downCapture", "Down capture", fnum)]


def _fmt(f, v) -> str:
    return "–" if v is None else e(f(v))


def _summary(rep: dict) -> str:
    m, bench = rep["metrics"], rep["benchmarkName"]
    pre, post, bm = m["preTax"], m["postTax"], m["benchmark"]
    rows = [[e(label), _fmt(f, pre.get(k)), _fmt(f, post.get(k)), _fmt(f, bm.get(k)) if k in bm else ""] for k, label, f in METRIC_ROWS]
    vs = [[e(label), _fmt(f, pre["vsBenchmark"].get(k)), _fmt(f, post["vsBenchmark"].get(k))] for k, label, f in VS_ROWS]
    defs = "".join(f"<li><b>{e(k)}</b>: {e(v)}</li>" for k, v in m["definitions"].items())
    c = rep["costs"]
    return (f"<h2>Summary against the {e(bench)}</h2>"
            f'<p>After charges: pre-tax CAGR {e(pct(pre.get("cagr")))}, post-tax CAGR {e(pct(post.get("cagr")))}, '
            f'{e(bench)} CAGR {e(pct(bm.get("cagr")))} (pre-tax). Charges {e(inr(c["chargesInr"]))}, tax {e(inr(c["taxInr"]))}.</p>'
            + _table(["Metric", "Strategy pre-tax", "Strategy post-tax", f"{bench} (pre-tax)"], rows)
            + f"<h3>Against the {e(bench)}</h3>" + _table(["Figure", "Pre-tax", "Post-tax"], vs)
            + f'<details><summary>How these figures are computed</summary><ul class="note">{defs}</ul></details>')


def _curves(rep: dict) -> str:
    c, bench = rep["curves"], rep["benchmarkName"]
    dates = c["dates"]
    if not dates:
        return ""
    base = c["navPreTax"][0]
    lines = [("Strategy post-tax NAV", c["navPostTax"], 1, False), (f"{bench}, scaled to the starting NAV", _rescale(c["benchmark"], base), 2, False),
             ("Strategy pre-tax NAV", c["navPreTax"], 3, False)]
    if c.get("priceIndex"):
        lines.append(("Nifty 50 price index, scaled to the starting NAV", _rescale(c["priceIndex"], base), 4, True))
    dd = [("Strategy post-tax drawdown", _drawdown(c["navPostTax"]), 1, False), (f"{bench} drawdown", _drawdown(c["benchmark"]), 2, False)]
    return ("<h2>Equity and drawdown</h2>" + _legend([(n, s) for n, _, s, _ in lines])
            + line_chart(dates, lines, inr_short, "Equity curves")
            + f'<p class="note">Curves drawn with at most {MAX_POINTS} points each; the daily values are in the JSON.</p>'
            + _legend([(n, s) for n, _, s, _ in dd]) + line_chart(dates, dd, lambda v: pct(v, 0), "Drawdown", zero=True))


def _per_year(rep: dict) -> str:
    py, bench = rep["perYear"], rep["benchmarkName"]
    years = sorted(set(py["postTax"]) | set(py["benchmark"]) | set(py["preTax"]))
    if not years:
        return ""
    series = [("Strategy post-tax", py["postTax"], 1), (bench, py["benchmark"], 2)]
    rows = [[e(y), e(pct(py["preTax"].get(y))), e(pct(py["postTax"].get(y))), e(pct(py["benchmark"].get(y)))] for y in years]
    return ("<h2>Returns per calendar year</h2>" + _legend([(n, s) for n, _, s in series]) + bar_chart(years, series, "Returns per year")
            + "<details><summary>Table</summary>" + _table(["Year", "Pre-tax", "Post-tax", bench], rows) + "</details>")


def _windows(rep: dict) -> str:
    ws, v = rep["windows"], rep["verdict"]
    need = rep["config"]["evaluator"]["pass"]["windowPassShare"]
    won = sum(1 for w in ws if w["won"])
    rows = [[e(w["start"]), e(w["end"]), e(pct(w["cagr"])), e(pct(w["maxDrawdown"])), e(pct(w["benchCagr"])),
             _signed(w["excess"], pct(w["excess"])) if w["excess"] is not None else "–", "yes" if w["won"] else "no"] for w in ws]
    head = (f"<p>Won {won} of {len(ws)} windows ({e(pct(v['windowShare'], 0))}); passing needs {e(pct(need, 0))}: windows "
            f"{e(v['windows'])}. Each window's benchmark is a taxed buy-and-hold of the {e(rep['benchmarkName'])}, bought with the "
            f"strategy's post-tax value at the window start.</p><p class=\"note\">{e(VERDICT_TAX_LABEL)}.</p>")
    table = _table(["Start", "End", "CAGR", "Max drawdown", "Benchmark CAGR", "Excess", "Won"], rows, left=2) if ws else \
        '<p class="note">No window fits in the in-sample span.</p>'
    return "<h2>Rolling windows</h2>" + head + table


def _holdout(rep: dict) -> str:
    h = rep["holdout"]
    if not isinstance(h, dict):
        return (f"<h2>Holdout</h2><p>Not opened: the run ends before the holdout start {e(rep['holdoutStart'])}. "
                "Open it with --open-holdout; every opening is recorded.</p>")
    span = " to ".join(h["span"]) if h.get("span") else "–"
    rows = [["Holdout start", e(h["start"])], ["Span", e(span)], ["Opening", e(h.get("opening"))], ["Reason", e(h.get("reason") or "–")],
            ["Strategy post-tax CAGR", e(pct(h.get("cagr")))], ["Taxed benchmark CAGR", e(pct(h.get("benchCagr")))],
            ["Excess", e(pct(h.get("excess")))], ["Result", e(rep["verdict"]["holdout"])]]
    return "<h2>Holdout</h2>" + _table(["", ""], rows) + f'<p class="note">{e(VERDICT_TAX_LABEL)}.</p>'


def _stress(rep: dict) -> str:
    rows = []
    for name, spans in rep["stress"].items():
        for s in spans:
            span = " to ".join(s["span"])
            if "note" in s:
                rows.append([e(name), e(span), e(s["days"]), "", "", "", f'<span class="note">{e(s["note"])}</span>'])
            else:
                rows.append([e(name), e(span), e(s["days"]), e(pct(s.get("strategy"))), e(pct(s.get("maxDrawdown"))),
                             e(pct(s.get("benchmark"))), ""])
    if not rows:
        return ""
    return ("<h2>Stress windows (pre-tax)</h2>"
            + _table(["Window", "Span", "Days", "Strategy", "Max drawdown", "Nifty 50 price index", ""], rows, left=2))


def _trades(rep: dict) -> str:
    trades = rep["trades"]
    if not trades:
        return "<h2>Trades</h2><p>No closed round trips.</p>"
    by_year: dict[str, list] = {}
    for t in trades:
        by_year.setdefault(t["exitDate"][:4], []).append(t)
    wins = sum(1 for t in trades if t["pnlInr"] > 0)
    net = sum(t["pnlInr"] for t in trades)
    out = [f"<h2>Trades</h2><p>{len(trades)} closed round trips (FIFO pieces), {wins} won ({e(pct(wins / len(trades), 0))}), "
           f"net {e(inr(net))} after charges, before tax. {len(rep['fills'])} fills in all. Grouped by exit year.</p>"]
    for yr in sorted(by_year):
        ts = by_year[yr]
        yn = sum(t["pnlInr"] for t in ts)
        rows = [[e(t["ticker"]), e(t["bucket"]), e(t["entryDate"]), e(t["exitDate"]), e(fnum(t["qty"], 0)), e(fnum(t["entryPrice"])),
                 e(fnum(t["exitPrice"])), _signed(t["pnlInr"], fnum(t["pnlInr"], 0)), e(pct(t["return"], 1)), e(t["holdingDays"]),
                 e(t["entryReason"]), e(t["exitReason"])] for t in ts]
        out.append(f"<details><summary>{e(yr)}: {len(ts)} trades, net {e(inr(yn))}</summary>"
                   + _table(["Ticker", "Bucket", "Entry", "Exit", "Qty", "Entry price", "Exit price", "P&L after charges (₹)", "Return",
                             "Days held", "Entry reason", "Exit reason"], rows, left=4) + "</details>")
    return "".join(out)


def _costs(rep: dict) -> str:
    c = rep["costs"]
    rows = [["Charges", e(inr(c["chargesInr"]))], ["on buys", e(inr(c["buyChargesInr"]))], ["on sells", e(inr(c["sellChargesInr"]))],
            ["Charges / starting capital", e(pct(c["chargesShare"]))], ["Tax (estimate)", e(inr(c["taxInr"]))],
            ["Dividends credited", e(inr(c["dividendsInr"]))]]
    years = [[e(t["fy"]), e(inr(t["realisedNetPlInr"])), e(inr(t["netShortTermGainInr"])), e(inr(t["netLongTermGainInr"])),
              e(inr(t["stcgTaxInr"])), e(inr(t["ltcgTaxInr"])), e(inr(t["cessInr"])), e(inr(t["taxInr"]))] for t in rep["tax"].values()]
    return ("<h2>Charges and tax</h2>" + _table(["", "Total"], rows)
            + (_table(["Financial year", "Realised net P&L", "Net short-term gain", "Net long-term gain", "STCG tax", "LTCG tax", "Cess",
                       "Tax"], years) if years else '<p class="note">No sale, so no tax.</p>'))


def _warnings_labels(rep: dict) -> str:
    kinds = rep["warnings"]["kinds"]
    rows = [[e(k["kind"]), e(k["count"]), e(k["names"]), e(", ".join(k["examples"]) + (" ..." if k["names"] > len(k["examples"]) else "")),
             f'<span class="t">{e(k["meaning"])}</span>'] for k in kinds]
    labels = "".join(f"<li>{e(x)}</li>" for x in rep["labels"])
    dl = rep["delisted"]
    extra = (f"<p>Restarts of a drawdown cap locked at 0%: {len(rep['restarts'])}. Names written off after their series ended: {len(dl)}"
             + (f" ({e(', '.join(str(d.get('ticker')) for d in dl[:20]))}{' ...' if len(dl) > 20 else ''})" if dl else "") + ".</p>")
    table = _table(["Warning", "Times (per item per session)", "Distinct items", "Examples", "What it means"], rows) if rows else \
        "<p>No warnings.</p>"
    return "<h2>Warnings and labels</h2>" + table + extra + f"<ul>{labels}</ul>"


def _manifest(rep: dict) -> str:
    m = rep["manifest"]
    rows = [[e(k), e(json.dumps(v, ensure_ascii=False) if isinstance(v, dict | list) else v)] for k, v in m.items()]
    cfg = json.dumps(rep["config"], indent=1, ensure_ascii=False)
    return ("<h2>Manifest and config</h2>" + _table(["", ""], rows)
            + f"<details><summary>Config the run used</summary><pre>{e(cfg)}</pre></details>")


def html_page(rep: dict) -> str:
    """The report as one self-contained HTML page (see the module text)."""
    rep = _no_urls(rep)
    line = rep["headline"] or verdict_line(rep)
    v, m, w = rep["verdict"], rep["manifest"], rep["window"]
    cls = "pass" if v.get("pass") else ("fail" if "FAIL" in line else "")
    cls_name = m.get("strategyClass")
    strategy = f"{m.get('strategy')} ({'' if cls_name in (None, m.get('strategy')) else f'{cls_name}, '}version {m.get('strategyVersion')})"
    sub = (f"{strategy} · {w['start']} to {w['end']} · {w['sessions']} sessions · "
           f"benchmark {rep['benchmarkName']} · engine {m.get('engineVersion')}")  # the strategy's label heads the line under the verdict
    body = [f'<h1 class="{cls}">{e(line)}</h1>', f'<p class="sub">{e(sub)}</p>', _summary(rep), _curves(rep), _per_year(rep),
            _windows(rep), _holdout(rep), _stress(rep), _trades(rep), _costs(rep), _warnings_labels(rep), _manifest(rep)]
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta name="color-scheme" content="light dark"><title>{e(line)}</title><style>{CSS}</style></head>'
            f'<body><main>{"".join(body)}</main></body></html>\n')
