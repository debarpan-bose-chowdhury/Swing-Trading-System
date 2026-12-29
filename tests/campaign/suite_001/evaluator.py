"""Suite 1, the Evaluator (area "evaluator", S1-EV-nnn), written while evaluator/ and doc/evaluator/ were reviewed (reviews/evaluator.md).

Every figure is asked of evaluator.api in the Evaluator's own environment (ctx.api), on two kinds of series:
- synthetic ones, built in the case, whose figures are worked out here by hand from the conventions the code and docs state
  (evaluator/core/metrics.py's module text, verdict.py, tax.py, guide §4) and the Indian capital-gains rules the schedule encodes;
- series from the real market data store: the configured benchmark's total return index and its price index, cut 800 calendar
  days before the newest TRI day and before backtest/holdout.json's start when it is pinned, so nothing reaches the backtest's locked
  holdout (the last 730 days).
The Evaluator writes no file and reads no home, so its cases are read cases; the real series are read through marketdata.api in
market data's own environment (once per run of the suite, kept in memory). No case prints an amount of the account: what a case
reports is a rate, a share, a count, a date or a synthetic amount (_g formats it so the runner's scrubber leaves it readable).
"""

from __future__ import annotations

import ast
import json
import math
import re
import statistics
from datetime import date, timedelta
from pathlib import Path

from tests.campaign.bench import REPO, SECRET_VARS, Context, Skip, case, check

AREA = "evaluator"
HOLDOUT_MARGIN_DAYS = 800  # backtest: the last 730 days are locked; the real series stop this many days before the newest TRI day
TOL = 1e-6  # the metrics are rounded to 6 decimals (stats.num)

# Runs in the Evaluator's environment before a case's code: the packaged settings (no overlay), the same with every tax rate at 0,
# weekdays between two dates, a fill list and out() (the JSON line the case reads).
PRELUDE = '''
import math
from datetime import date, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
from evaluator import api
CFG = api.settings({})
def zero_tax(cfg=CFG):
    c = json.loads(json.dumps(cfg))
    for r in c["tax"]["schedule"]:
        r.update(stcgPct=0.0, ltcgPct=0.0, cessPct=0.0, ltcgExemptionInr=0)
    return c
def weekdays(first, last):
    d, end, days = date.fromisoformat(first), date.fromisoformat(last), []
    while d <= end:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += timedelta(1)
    return days
def fills(*rows):
    return pd.DataFrame([dict(trade_date=d, ticker=t, side=s, qty=q, price=p, charges=c) for d, t, s, q, p, c in rows])
def year(fl, fy, stt=0.0):
    return api.tax_by_year(fl, stt_pct=stt, cfg=CFG)[fy]
def clean(x):
    if isinstance(x, float) and not math.isfinite(x):
        return str(x)
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    return x
def out(x):
    print(json.dumps(clean(x), default=float))
'''


# --- helpers -------------------------------------------------------------------------------------------------------------------
def _clean(ctx: Context, **extra: str | None) -> dict[str, str]:
    return ctx.env(**dict.fromkeys(SECRET_VARS), **extra)


def _ev(ctx: Context, body: str) -> object:
    return ctx.api("evaluator", PRELUDE + body, env=_clean(ctx))


def _first(text: str) -> str:
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return lines[0][:240] if lines else "(nothing)"


def _close(a: object, b: float, tol: float = TOL) -> bool:
    return isinstance(a, int | float) and abs(a - b) <= tol


def _g(x: object) -> object:
    """x for a seen text: amounts with thousands commas, ratios to 4 significant digits, small ones in e-notation (the runner hides any
    run of 5 digits)."""
    if isinstance(x, dict):
        return {k: _g(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_g(v) for v in x]
    if isinstance(x, float) and math.isfinite(x):
        return f"{x:,.2f}" if abs(x) >= 1000 else f"{x:.3e}" if 0 < abs(x) < 0.1 else f"{x:.4g}"
    return x


def _vs(got: object, want: float) -> str:
    """got against want, with their difference when got is a number (a 1e-6 miss is invisible at 4 digits)."""
    diff = f", off by {got - want:.1e}" if isinstance(got, int | float) else ""
    return f"{_g(got)} vs {_g(want)}{diff}"


def _cagr(values: list[float], days: int = 252) -> float:
    """metrics.py module text: cagr = (last / first) ** (days / number of daily returns) - 1."""
    return (values[-1] / values[0]) ** (days / (len(values) - 1)) - 1


def _max_dd(values: list[float]) -> float:
    """metrics.py module text: the largest fall from a running peak that starts at the starting NAV."""
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


_READ: dict[str, dict] = {}  # the store's series, read once per run of the suite (kept in memory: a read case writes no file)


def _holdout_start() -> str | None:
    """backtest/holdout.json's pinned start (read only; None while it is not pinned or the file does not read)."""
    try:
        start = json.loads((REPO / "backtest" / "holdout.json").read_text(encoding="utf-8")).get("start")
    except (OSError, ValueError, AttributeError):
        return None
    return start if isinstance(start, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", start) else None


def _series(ctx: Context) -> dict:
    """The benchmark's TRI and price index from the real store, cut HOLDOUT_MARGIN_DAYS before the newest TRI day and before the pinned
    holdout start, whichever is earlier (the margin alone would reach a pinned start as the days pass)."""
    if "doc" not in _READ:
        name = ctx.api("evaluator", "from evaluator import api\nprint(json.dumps(api.settings()['evaluator']['benchmark']))", env=_clean(ctx))
        code = f'''
from marketdata.api import MarketData
with MarketData.open() as md:
    tri, px = md.tri({name!r}), md.index({name!r})
print(json.dumps({{"name": {name!r}, "tri": [[str(d)[:10], float(v)] for d, v in zip(tri.date, tri.value)],
                  "px": [[str(d)[:10], float(c)] for d, c in zip(px.date, px.close)]}}))
'''
        _READ["doc"] = ctx.api("marketdata", code, env=_clean(ctx))
    doc = dict(_READ["doc"])
    if not doc["tri"]:
        raise Skip(f"the store holds no {doc['name']} total return index (marketdata import-tri FILE)")
    cut = (date.fromisoformat(doc["tri"][-1][0]) - timedelta(days=HOLDOUT_MARGIN_DAYS)).isoformat()
    if (start := _holdout_start()) is not None:
        cut = min(cut, (date.fromisoformat(start) - timedelta(days=1)).isoformat())
    doc["tri"] = [p for p in doc["tri"] if p[0] <= cut and p[1] > 0]
    doc["px"] = [p for p in doc["px"] if p[0] <= cut and p[1] > 0]
    if len(doc["tri"]) < 2 or date.fromisoformat(doc["tri"][-1][0]) - date.fromisoformat(doc["tri"][0][0]) < timedelta(days=4 * 366):
        raise Skip("less than four years of TRI before the holdout margin")
    doc["cut"] = cut
    return doc


def _with_series(ctx: Context, doc: dict, body: str) -> object:
    """body after PRELUDE with TRI and PX as pd.Series indexed by ISO date (written to the case's scratch folder, read there)."""
    path = ctx.scratch / "series.json"
    path.write_text(json.dumps({"tri": doc["tri"], "px": doc["px"]}), encoding="utf-8")
    load = (f"_doc = json.loads(Path({str(path)!r}).read_text(encoding='utf-8'))\n"
            "TRI = pd.Series([v for _, v in _doc['tri']], index=[d for d, _ in _doc['tri']], dtype=float)\n"
            "PX = pd.Series([v for _, v in _doc['px']], index=[d for d, _ in _doc['px']], dtype=float)\n")
    return _ev(ctx, load + body)


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


# ================================================================================================================================
# The commands
# ================================================================================================================================

# guide §5: `check` loads and checks the settings (with any overlay) and prints them; guide §3: four blocks
@case("S1-EV-001", area=AREA, angle="support", title="evaluator check prints the four blocks of settings",
      expected="exit 0; stdout JSON with the blocks evaluator, tax, pass and overfitting")
def check_cmd(ctx: Context) -> None:
    r = ctx.run("evaluator", "check", env=_clean(ctx))
    check(r.code == 0, f"check exit {r.code}: {_first(r.err)}")
    doc = r.json()
    check({"evaluator", "tax", "pass", "overfitting"} <= set(doc), f"blocks {sorted(doc)}")


# guide §5 health: "ready when the settings check and the portfolio answers its lot facts"; evaluator/health.py report shape
@case("S1-EV-002", area=AREA, angle="support", title="evaluator health is ready in the health contract",
      expected="health --json exit 0: schema health/1, layer evaluator, 'settings' and 'portfolio lot facts' ok")
def health_cmd(ctx: Context) -> None:
    r = ctx.run("evaluator", "health", "--json", env=_clean(ctx))
    doc = r.json()
    check(doc.get("schema") == "health/1" and doc.get("layer") == "evaluator", f"schema {doc.get('schema')}, layer {doc.get('layer')}")
    states = {c["name"]: c["status"] for c in doc.get("checks", [])}
    check(states.get("settings") == "ok" and states.get("portfolio lot facts") == "ok" and r.code == 0, f"checks {states}, exit {r.code}")


# health/config.json: timeoutSeconds 60, dryRunTimeoutSeconds 600; guide §5 --dry-run "compares them with the values worked by hand"
@case("S1-EV-003", area=AREA, angle="performance", title="evaluator health answers in time; the dry run's sample figures match",
      expected="health --json under 60 s; health --json --dry-run under 600 s with 'sample figures' ok")
def health_timing(ctx: Context) -> None:
    r = ctx.run("evaluator", "health", "--json", env=_clean(ctx))
    check(r.seconds < 60, f"health took {r.seconds} s", "health/config.json timeoutSeconds 60")
    d = ctx.run("evaluator", "health", "--json", "--dry-run", env=_clean(ctx))
    check(d.seconds < 600, f"health --dry-run took {d.seconds} s")
    sample = next((c for c in d.json()["checks"] if c["name"] == "sample figures"), {})
    check(sample.get("status") == "ok", f"sample figures {sample.get('status')}")


# CLAUDE.md: never print or log a secret
@case("S1-EV-004", area=AREA, angle="security", severity="high", title="No evaluator command shows a secret the PC holds",
      expected="check, health and health --dry-run print none of the PC's secret values")
def no_secret(ctx: Context) -> None:
    values = [ctx.env_real.get(k, "") for k in SECRET_VARS]  # a short all-digit one (the MPIN) matches the settings' own figures: left out
    secrets = [v for v in values if len(v) >= 6 and not (v.isdigit() and len(v) < 10)]
    if not secrets:
        raise Skip("no secret is set on this PC to look for")
    shown = [" ".join(a) for a in (("check",), ("health",), ("health", "--dry-run"))
             if any(s in ctx.run("evaluator", *a, env=ctx.env()).text for s in secrets)]
    check(not shown, f"a secret value appears in: {shown}")


# ================================================================================================================================
# The tax rule (guide §4, tax.py): dated schedule by sale date, netting, exemption, STT added back
# ================================================================================================================================

# config.json tax.schedule (the owner's values, guide §3) against the law: s.111A 15% from FY 2008-09 (Finance Act 2008), cess 3%
# (education 2% + higher education 1%); s.112A 10% over Rs 1 lakh from 1 Apr 2018 with 4% health and education cess; Finance (No.2)
# Act 2024: 20% STCG and 12.5% LTCG on transfers from 23 Jul 2024, exemption Rs 1.25 lakh
@case("S1-EV-010", area=AREA, angle="economist", severity="high", title="The shipped tax schedule is the law's rates and dates",
      expected="rows 2007-04-01 (10%, 0%, 0, 3%), 2008-04-01 (15%, 0%, 0, 3%), 2018-04-01 (15%, 10%, 100000, 4%), 2024-07-23 (20%, 12.5%, 125000, 4%)")
def schedule_law(ctx: Context) -> None:
    got = _ev(ctx, 'out(CFG["tax"]["schedule"])')
    want = [{"from": "2007-04-01", "stcgPct": 0.10, "ltcgPct": 0.0, "ltcgExemptionInr": 0, "cessPct": 0.03},
            {"from": "2008-04-01", "stcgPct": 0.15, "ltcgPct": 0.0, "ltcgExemptionInr": 0, "cessPct": 0.03},
            {"from": "2018-04-01", "stcgPct": 0.15, "ltcgPct": 0.1, "ltcgExemptionInr": 100000, "cessPct": 0.04},
            {"from": "2024-07-23", "stcgPct": 0.2, "ltcgPct": 0.125, "ltcgExemptionInr": 125000, "cessPct": 0.04}]
    rows = [{k: r.get(k) for k in ("from", "stcgPct", "ltcgPct", "ltcgExemptionInr", "cessPct")} for r in got]
    check(rows == want, f"schedule rows {[r['from'] for r in rows]} differ from the law's")


# guide §3 "rates by sale date"; tax.py: tax = gains x the sale-date rates; the cess of the row in force at the year's end
@case("S1-EV-011", area=AREA, angle="economist", severity="high", title="Short-term rate by sale date across the July 2024 change",
      expected="FY 2024-25: a 1000 gain sold 3 Jun 2024 at 15% and one sold 2 Sep 2024 at 20%: STCG tax 350, cess 14, total 364")
def stcg_july_2024(ctx: Context) -> None:
    got = _ev(ctx, '''
f = fills(("2024-05-01", "A", "BUY", 1, 100.0, 0.0), ("2024-06-03", "A", "SELL", 1, 1100.0, 0.0),
          ("2024-08-01", "B", "BUY", 1, 100.0, 0.0), ("2024-09-02", "B", "SELL", 1, 1100.0, 0.0))
out(year(f, "2024-25"))
''')
    check(_close(got["stcgTaxInr"], 350.0, 0.01) and _close(got["cessInr"], 14.0, 0.01) and _close(got["taxInr"], 364.0, 0.01),
          f"stcg {got['stcgTaxInr']}, cess {got['cessInr']}, tax {got['taxInr']}")


# guide §4 "the long-term exemption applies once" a financial year; s.112A Rs 1.25 lakh in FY 2025-26
@case("S1-EV-012", area=AREA, angle="economist", severity="high", title="The long-term exemption applies once a financial year",
      expected="two long-term gains of 100000 in FY 2025-26: (200000 - 125000) x 12.5% = 9375, cess 375, tax 9750")
def ltcg_exemption_once(ctx: Context) -> None:
    got = _ev(ctx, '''
f = fills(("2024-01-02", "A", "BUY", 1, 100.0, 0.0), ("2025-06-02", "A", "SELL", 1, 100100.0, 0.0),
          ("2024-01-02", "B", "BUY", 1, 100.0, 0.0), ("2025-09-01", "B", "SELL", 1, 100100.0, 0.0))
out(year(f, "2025-26"))
''')
    check(_close(got["ltcgTaxInr"], 9375.0, 0.01) and _close(got["taxInr"], 9750.0, 0.01), f"ltcg {got['ltcgTaxInr']}, tax {got['taxInr']}")


# s.10(38): long-term gains on STT-paid listed shares exempt until 31 Mar 2018 (schedule ltcgPct 0); s.112A from FY 2018-19: 10% over
# Rs 1 lakh, 4% cess; the 2008 row's cess 3%
@case("S1-EV-013", area=AREA, angle="economist", severity="high", title="Long-term gains exempt before April 2018, taxed after",
      expected="FY 2017-18 LT gain: tax 0; FY 2020-21 LT gain 300000: (300000 - 100000) x 10% = 20000 + 4% cess = 20800; "
               "FY 2017-18 ST gain 1000: 150 + 3% cess")
def ltcg_2018(ctx: Context) -> None:
    got = _ev(ctx, '''
old = year(fills(("2016-01-04", "A", "BUY", 1, 100.0, 0.0), ("2017-08-01", "A", "SELL", 1, 500000.0, 0.0)), "2017-18")
new = year(fills(("2019-01-01", "A", "BUY", 1, 100.0, 0.0), ("2020-06-01", "A", "SELL", 1, 300100.0, 0.0)), "2020-21")
st = year(fills(("2017-05-02", "A", "BUY", 1, 100.0, 0.0), ("2017-06-01", "A", "SELL", 1, 1100.0, 0.0)), "2017-18")
out([old["taxInr"], new["taxInr"], st["stcgTaxInr"], st["cessInr"]])
''')
    check(got[0] == 0.0, f"FY 2017-18 long-term tax {got[0]}")
    check(_close(got[1], 20800.0, 0.01), f"FY 2020-21 long-term tax {_g(got[1])}")
    check(_close(got[2], 150.0, 0.01) and _close(got[3], 4.5, 0.01), f"FY 2017-18 short-term {got[2]}, cess {got[3]}")


# guide §4: "The taxed gain of each sale is its net P&L with the securities transaction tax of both sides added back"
@case("S1-EV-014", area=AREA, angle="economist", severity="high", title="STT is added back to the taxed gain, the P&L stays net",
      expected="100 x 1000 -> 1100 with 210 charges, STT 0.1% a side: realised 9790; taxed gain 9790 + 210 = 10000; STCG tax 2000")
def stt_added_back(ctx: Context) -> None:
    got = _ev(ctx, '''
f = fills(("2024-08-01", "A", "BUY", 100, 1000.0, 100.0), ("2024-09-02", "A", "SELL", 100, 1100.0, 110.0))
out(year(f, "2024-25", stt=0.001))
''')
    check(_close(got["realisedNetPlInr"], 9790.0, 0.01), f"realised {got['realisedNetPlInr']}")
    check(_close(got["netShortTermGainInr"], 10000.0, 0.01) and _close(got["stcgTaxInr"], 2000.0, 0.01),
          f"taxed gain {got['netShortTermGainInr']}, tax {got['stcgTaxInr']}")


# guide §4: "short-term losses offset long-term gains, long-term losses offset nothing" (s.70, s.74: a long-term loss only against
# long-term gains)
@case("S1-EV-015", area=AREA, angle="economist", severity="high", title="Set-off: a short-term loss shelters long-term gains, not the reverse",
      expected="LT +200000, ST -500: net LT 199500, LTCG (199500 - 125000) x 12.5%; LT -100000, ST +500: STCG 100 (20% of 500)")
def set_off(ctx: Context) -> None:
    got = _ev(ctx, '''
a = year(fills(("2024-01-02", "L", "BUY", 1, 200000.0, 0.0), ("2025-02-03", "L", "SELL", 1, 400000.0, 0.0),
               ("2024-11-01", "S", "BUY", 1, 1000.0, 0.0), ("2025-01-06", "S", "SELL", 1, 500.0, 0.0)), "2024-25")
b = year(fills(("2024-01-02", "L", "BUY", 1, 200000.0, 0.0), ("2025-02-03", "L", "SELL", 1, 100000.0, 0.0),
               ("2024-11-01", "S", "BUY", 1, 1000.0, 0.0), ("2025-01-06", "S", "SELL", 1, 1500.0, 0.0)), "2024-25")
out([a["netLongTermGainInr"], a["ltcgTaxInr"], b["stcgTaxInr"], b["ltcgTaxInr"]])
''')
    check(_close(got[0], 199500.0, 0.01) and _close(got[1], 0.125 * 74500, 0.01), f"net LT {_g(got[0])}, LTCG {_g(got[1])}")
    check(_close(got[2], 100.0, 0.01) and got[3] == 0.0, f"STCG {got[2]} (a long-term loss sheltered it?), LTCG {got[3]}")


# portfolio.core.lots.holding_is_long: "Held more than 12 months" (s.2(42A): listed shares are long-term when held more than 12 months)
@case("S1-EV-016", area=AREA, angle="market", severity="high", title="Twelve months exactly is short-term; one day more is long-term",
      expected="bought 2024-01-10: sold 2025-01-10 short-term (20% of 1000 = 200); sold 2025-01-11 long-term (inside the exemption: 0)")
def holding_period(ctx: Context) -> None:
    got = _ev(ctx, '''
a = year(fills(("2024-01-10", "A", "BUY", 1, 100.0, 0.0), ("2025-01-10", "A", "SELL", 1, 1100.0, 0.0)), "2024-25")
b = year(fills(("2024-01-10", "A", "BUY", 1, 100.0, 0.0), ("2025-01-11", "A", "SELL", 1, 1100.0, 0.0)), "2024-25")
out([a["netShortTermGainInr"], a["stcgTaxInr"], b["netLongTermGainInr"], b["taxInr"]])
''')
    check(got[0] == 1000.0 and _close(got[1], 200.0, 0.01), f"on the anniversary: ST gain {got[0]}, tax {got[1]}")
    check(got[2] == 1000.0 and got[3] == 0.0, f"a day later: LT gain {got[2]}, tax {got[3]}")


# tax.py fy: "Financial year (April to March) of an ISO date"
@case("S1-EV-017", area=AREA, angle="economist", title="Financial-year labels at the April boundary",
      expected="2025-03-31 -> 2024-25; 2025-04-01 -> 2025-26; 2026-01-15 -> 2025-26; 1999-12-31 -> 1999-00")
def fy_labels(ctx: Context) -> None:
    got = _ev(ctx, 'out([api.fy(d) for d in ("2025-03-31", "2025-04-01", "2026-01-15", "1999-12-31")])')
    check(got == ["2024-25", "2025-26", "2025-26", "1999-00"], f"{got}")


# api.post_tax_curve: "The NAV (date, nav) less each year's tax, taken on its financial year's last simulated day"; tax.py: a year
# still running is charged on the last simulated day
@case("S1-EV-018", area=AREA, angle="economist", title="The post-tax curve takes each year's tax on its last simulated day",
      expected="FY 2023-24 tax 10 taken on 2024-03-28 (29 Mar Good Friday, 31 Mar a Sunday); a running FY's 5 on the curve's last day")
def post_tax_days(ctx: Context) -> None:
    got = _ev(ctx, '''
nav = pd.DataFrame({"date": ["2024-03-27", "2024-03-28", "2024-04-01", "2024-04-02"], "nav": [100.0] * 4})
out([list(api.post_tax_curve(nav, {"2023-24": {"taxInr": 10.0}})), list(api.post_tax_curve(nav, {"2024-25": {"taxInr": 5.0}}))])
''')
    check(got == [[100.0, 90.0, 90.0, 90.0], [100.0, 100.0, 100.0, 95.0]], f"{got}")


# s.111A before FY 2008-09 was 10% (Finance Act 2008 raised it to 15% from AY 2009-10); guide §3 "dated rows, each in force from its
# from date": the store's history starts September 2007, so a sale before the first row needs the earlier rate, not the first row's
@case("S1-EV-019", area=AREA, angle="economist", severity="low", title="A sale before April 2008 is taxed at that year's 10% STCG",
      expected="FY 2007-08 short-term gain 1000: STCG 100 (10%), cess 3")
def stcg_2007(ctx: Context) -> None:
    got = _ev(ctx, 'out(year(fills(("2007-10-01", "A", "BUY", 1, 100.0, 0.0), ("2008-01-15", "A", "SELL", 1, 1100.0, 0.0)), "2007-08"))')
    check(_close(got["stcgTaxInr"], 100.0, 0.01), f"FY 2007-08 STCG {got['stcgTaxInr']} (the 2008-04-01 row's 15% used for an earlier sale)",
          "add a row for 2004-10-01 (10%, LTCG 0, cess 2%/3%) or refuse a sale before the first row (tax.py row_at)")


# economist look-ahead: a figure on a day uses nothing after it. post_tax_curve takes a year's tax on its last day only, so fills after
# a day cannot change the curve before the year's end
@case("S1-EV-020", area=AREA, angle="economist", severity="high", title="No look-ahead: later sales never move the post-tax curve before the year ends",
      expected="two fill lists equal to 2024-08-30 and different after: their post-tax curves are equal on every day before 2025-03-31")
def no_lookahead(ctx: Context) -> None:
    got = _ev(ctx, '''
days = weekdays("2024-04-01", "2025-04-30")
nav = pd.DataFrame({"date": days, "nav": [1e6] * len(days)})
a = fills(("2024-05-02", "A", "BUY", 1, 100.0, 0.0), ("2024-06-03", "A", "SELL", 1, 1100.0, 0.0))
b = pd.concat([a, fills(("2024-09-02", "B", "BUY", 1, 100.0, 0.0), ("2024-10-01", "B", "SELL", 1, 5100.0, 0.0))], ignore_index=True)
pa, pb = (api.post_tax_curve(nav, api.tax_by_year(x, stt_pct=0.0, cfg=CFG)) for x in (a, b))
before = [d for d in days if d < "2025-03-31"]
out([bool((pa[before] == pb[before]).all()), bool((pa[before] == 1e6).all()), float(pa.iloc[-1]) != float(pb.iloc[-1])])
''')
    check(got == [True, True, True], f"equal before the year end {got[0]}, untaxed before it {got[1]}, differ after {got[2]}")


# api.versus_taxed_benchmark: a buy-and-hold of the benchmark bought with the curve's first value, taxed when sold on its last day
# (tax.buy_and_hold_after_tax: capital in INR, one piece, the sale-date rates, the exemption of the year's end); CAGR by metrics' rule
@case("S1-EV-021", area=AREA, angle="economist", severity="high", title="The taxed benchmark: bought with the curve's money, taxed once on exit",
      expected="flat 10 lakh curve, benchmark 100 -> 150 over two years (sold FY 2023-24): tax (500000 - 100000) x 10% x 1.04 = 41600; "
               "benchCagr = (1458400 / 1e6) ** (252 / n) - 1; cagr 0; excess = -benchCagr")
def taxed_benchmark(ctx: Context) -> None:
    got = _ev(ctx, '''
days = weekdays("2022-01-03", "2024-01-02")
curve = pd.Series(1e6, index=days)
bench = pd.Series([100.0 + 50.0 * i / (len(days) - 1) for i in range(len(days))], index=days)
out([len(days), api.versus_taxed_benchmark(curve, bench, CFG)])
''')
    n, v = got
    want = (1_458_400 / 1e6) ** (252 / (n - 1)) - 1
    check(_close(v["benchCagr"], want) and v["cagr"] == 0.0 and _close(v["excess"], -want), f"{_g(v)}, want benchCagr {_vs(v['benchCagr'], want)}")


# verdict.py: windows anchored at the curve's first date + k years, kept while anchor + 3 years <= the last date ("a 10-year curve gives
# 8 three-year windows stepped 1 year"); the benchmark is bought with the strategy's money: the same curve on both sides, no tax, gives
# excess 0 in every window, and "excess 0 is not a win"
@case("S1-EV-022", area=AREA, angle="economist", title="Rolling windows: eight on ten years; the same curve on both sides is a tie",
      expected="10-year weekday curve: 8 windows from 2014-01-01 stepped a year; benchmark = the curve, tax 0: every excess 0, none won; "
               "a day short of ten years: 7 windows")
def windows_identity(ctx: Context) -> None:
    got = _ev(ctx, '''
days = weekdays("2014-01-01", "2024-01-01")
c = pd.Series([1e6 * 1.0004 ** i for i in range(len(days))], index=days)
w = api.windows(c, c / 1e4, zero_tax())
out([list(w.start), [float(x) for x in w.excess], [bool(x) for x in w.won], len(api.windows(c.iloc[:-1], c / 1e4, zero_tax()))])
''')
    check(len(got[0]) == 8 and got[0][0] == "2014-01-01" and got[0][-1] == "2021-01-01", f"window starts {got[0]}")
    check(all(abs(x) <= TOL for x in got[1]) and not any(got[2]), f"excess {got[1]}, won {got[2]}")
    check(got[3] == 7, f"{got[3]} windows a day short of ten years")


# verdict.py module text: "both sides start with the same money, both pay tax"; the same growth must tie whatever days the benchmark
# file happens to lack (the CAGR of each side is annualised by its own count of points: metrics.cagr)
@case("S1-EV-023", area=AREA, angle="economist", severity="high", title="A benchmark missing some days does not change a tie into a loss",
      expected="the same 10.6%-a-year curve on both sides, tax 0, every 10th benchmark day missing: every window's excess 0")
def windows_missing_days(ctx: Context) -> None:
    got = _ev(ctx, '''
days = weekdays("2014-01-01", "2020-01-01")
c = pd.Series([100 * 1.0004 ** i for i in range(len(days))], index=days)
w = api.windows(c * 1e4, c.drop(days[5::10]), zero_tax())
out([[float(x) for x in w.excess], [float(x) for x in w.cagr], [float(x) for x in w.benchCagr]])
''')
    worst = max(abs(x) for x in got[0])
    check(worst <= TOL, f"identical growth: excess up to {worst:.4f} a year (strategy cagr {got[1][0]:.4f}, benchmark {got[2][0]:.4f})",
          "annualise both sides on calendar time, or align the benchmark to the curve's dates before the CAGR (verdict.py versus)")


# ADR 0001 (evaluator) "The live stats compare against the Nifty 50 TRI"; the benchmark's return over a window is its last over its
# first value; a day the TRI lacks must not drop the move across it (stats.frames)
@case("S1-EV-024", area=AREA, angle="economist", severity="medium", title="Weekly stats: one missing TRI day does not drop the benchmark's move",
      expected="TRI 200 -> 220 over 80 sessions with day 41 missing: inception benchmark totalReturn 0.1")
def weekly_gap(ctx: Context) -> None:
    got = _ev(ctx, '''
days = [d.date().isoformat() for d in pd.bdate_range("2026-01-05", periods=80)]
twr = np.linspace(100, 110, 80)
actual = pd.DataFrame({"date": days, "nav": twr * 1000, "flow": 0.0, "positions_value": 1.0, "twr_index": twr, "bench_close": 50.0,
                       "active_regime": "BULL"})
tri = pd.Series(np.linspace(200, 220, 80), index=days).drop(days[40])
journal = pd.DataFrame(columns=["trade_id", "ticker", "qty", "entry_date", "entry_price", "exit_date", "exit_price", "pl", "pl_pct",
                                "est_charges", "net_pl", "source", "term"])
fl = pd.DataFrame(columns=["fill_key", "trade_date", "ticker", "side", "qty", "price", "kind"])
rep = api.weekly_stats(days[-1], actual, pd.DataFrame(), journal, fl, pd.DataFrame(columns=["ticker"]), [], [],
                       lambda d, n: d + timedelta(days=n), tri, CFG)
out(rep["windows"]["inception"]["benchmark"]["totalReturn"])
''')
    check(_close(got, 0.1), f"benchmark totalReturn {_g(got)} (want 0.1): the move across the missing day is lost",
          "take the benchmark's return between consecutive days it has (stats.frames: pct_change with fill_method=None drops two returns)")


# guide §1 and verdict.py: pass needs at least pass.windowPassShare (0.6) of the windows won AND the holdout beaten (excess > 0);
# "not opened" without a holdout
@case("S1-EV-025", area=AREA, angle="economist", severity="high", title="The pass rule: 60% of windows and the holdout beaten",
      expected="3 of 5 won + holdout +0.01: pass; 2 of 5: windows failed; holdout None: 'not opened', no pass; holdout 0: failed")
def pass_rule(ctx: Context) -> None:
    got = _ev(ctx, '''
w = lambda *won: pd.DataFrame({"won": list(won)})
out([api.verdict(w(True, True, True, False, False), 0.01, CFG), api.verdict(w(True, True, False, False, False), 0.01, CFG),
     api.verdict(w(True, True, True, False, False), None, CFG), api.verdict(w(True, True, True, False, False), 0.0, CFG),
     api.verdict(w(), 0.05, CFG)])
''')
    check(got[0]["pass"] is True and got[0]["windowShare"] == 0.6, f"3 of 5 with a beaten holdout: {got[0]}")
    check(got[1]["windows"] == "failed" and got[1]["pass"] is False, f"2 of 5: {got[1]}")
    check(got[2]["holdout"] == "not opened" and got[2]["pass"] is False, f"no holdout: {got[2]}")
    check(got[3]["holdout"] == "failed" and got[3]["pass"] is False, f"holdout excess 0: {got[3]}")
    check(got[4]["windows"] == "failed" and got[4]["windowShare"] is None, f"no windows: {got[4]}")


# ================================================================================================================================
# The metrics (metrics.py module text) on synthetic series, worked out by hand
# ================================================================================================================================

SYNTH = '''
days = weekdays("2023-01-02", "2024-03-29")
vals = [1000.0]
for i in range(1, len(days)):
    vals.append(vals[-1] * (1 + 0.012 * math.sin(i * 0.7) + 0.0004))
'''


# metrics.py: cagr = (1 + total) ** (days / returns) - 1; vol = std(ddof 1) x sqrt(252); Sharpe = mean(r - rf/252) / std(r) x sqrt(252);
# Sortino: mean(excess) / sqrt(mean(min(0, excess)^2)) x sqrt(252); maxDrawdown from a running peak that starts at the first NAV
@case("S1-EV-030", area=AREA, angle="economist", severity="high", title="CAGR, volatility, Sharpe, Sortino and max drawdown by hand",
      expected="each figure of api.metrics on a 15-month synthetic NAV equals the module text's formula worked out here (to 1e-6)")
def metrics_by_hand(ctx: Context) -> None:
    got = _ev(ctx, SYNTH + 'out([days, vals, CFG["evaluator"]["riskFreeRatePct"], api.metrics(pd.Series(vals, index=days), None, cfg=CFG)])')
    days, vals, rf, m = got
    r = [b / a - 1 for a, b in zip(vals, vals[1:], strict=False)]
    ex = [x - rf / 252 for x in r]
    sd = statistics.stdev(r)
    down = math.sqrt(sum(min(0.0, x) ** 2 for x in ex) / len(ex))
    want = {"cagr": _cagr(vals), "vol": sd * math.sqrt(252), "sharpe": statistics.fmean(ex) / sd * math.sqrt(252),
            "sortino": statistics.fmean(ex) / down * math.sqrt(252), "maxDrawdown": _max_dd(vals)}
    bad = {k: _vs(m[k], v) for k, v in want.items() if not _close(m[k], v, 2e-6)}
    check(not bad, f"api vs hand: {bad}")


# metrics.py: "NAV 100, 95, 97 gives -5%"; maxDrawdownDays / timeUnderWaterDays in calendar days from the last date at the peak to the
# first date back at or above it (the last date when never recovered)
@case("S1-EV-031", area=AREA, angle="economist", title="Max drawdown from the starting NAV, and its spell in calendar days",
      expected="100, 95, 97: maxDrawdown -0.05; 100 (Mon), 90, 95, 101 (next Mon), 99: maxDrawdownDays 7, timeUnderWaterDays 7")
def drawdown_days(ctx: Context) -> None:
    got = _ev(ctx, '''
a = api.metrics(pd.Series([100.0, 95.0, 97.0], index=["2025-01-06", "2025-01-07", "2025-01-08"]), None, cfg=CFG)
b = api.metrics(pd.Series([100.0, 90.0, 95.0, 101.0, 99.0], index=["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-13", "2025-01-14"]), None, cfg=CFG)
out([a["maxDrawdown"], b["maxDrawdownDays"], b["timeUnderWaterDays"]])
''')
    check(_close(got[0], -0.05) and got[1] == 7 and got[2] == 7, f"maxDrawdown {got[0]}, maxDrawdownDays {got[1]}, timeUnderWater {got[2]}")


# metrics.py: "A key that cannot be computed from the inputs is None; nothing raises on an empty or short series"
@case("S1-EV-032", area=AREA, angle="chaos", title="A flat NAV and a one-day NAV: no error, no made-up figure",
      expected="flat: cagr 0, vol 0, maxDrawdown 0, Sharpe None; one day: every metric None")
def flat_and_one(ctx: Context) -> None:
    got = _ev(ctx, '''
d = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06"]
out([api.metrics(pd.Series([100.0] * 4, index=d), None, cfg=CFG), api.metrics(pd.Series([100.0], index=d[:1]), None, cfg=CFG)])
''')
    flat, one = got
    check(flat["cagr"] == 0.0 and flat["vol"] == 0.0 and flat["maxDrawdown"] == 0.0 and flat["sharpe"] is None,
          f"flat: cagr {flat['cagr']}, vol {flat['vol']}, maxDrawdown {flat['maxDrawdown']}, sharpe {flat['sharpe']}")
    check(all(v is None for v in one.values()), f"one day: {[k for k, v in one.items() if v is not None]} not None")


# metrics.date_series: "without missing values": a NaN NAV day is dropped, as if absent
@case("S1-EV-033", area=AREA, angle="chaos", title="A NaN NAV day is dropped, not read as a loss",
      expected="api.metrics of 100, NaN, 101, 102 equals that of 100, 101, 102 on the same days")
def nan_day(ctx: Context) -> None:
    got = _ev(ctx, '''
d = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06"]
a = api.metrics(pd.Series([100.0, float("nan"), 101.0, 102.0], index=d), None, cfg=CFG)
b = api.metrics(pd.Series([100.0, 101.0, 102.0], index=[d[0], d[2], d[3]]), None, cfg=CFG)
out([a == b, a["cagr"], b["cagr"]])
''')
    check(got[0] is True, f"with the NaN cagr {got[1]}, without it {got[2]}")


# metrics.py keys: "maxDrawdown (a negative fraction)"; metrics.cagr: None for a curve that starts or ends at or below 0; "A key that
# cannot be computed from the inputs is None". A NAV that crosses zero (a broken record) has no meaningful return figures
@case("S1-EV-034", area=AREA, angle="chaos", severity="low", title="A NAV that crosses zero gives no figure outside its range",
      expected="NAV 100, -10, 20, 30: nothing raises; maxDrawdown None or within [-1, 0]; cagr None or above -1")
def negative_nav(ctx: Context) -> None:
    got = _ev(ctx, 'out(api.metrics(pd.Series([100.0, -10.0, 20.0, 30.0], index=["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06"]), None, cfg=CFG))')
    dd, cagr = got["maxDrawdown"], got["cagr"]
    check(dd is None or -1 <= dd <= 0, f"maxDrawdown {dd}", "a curve with a value at or below 0 has no drawdown fraction: give None")
    check(cagr is None or cagr > -1, f"cagr {cagr}", "give None as metrics.cagr does for a non-positive end")


# metrics.py: vs-benchmark figures "on the two curves aligned on their common dates (returns between consecutive common dates)"
@case("S1-EV-035", area=AREA, angle="economist", title="Against itself, even with benchmark days missing: beta 1, no excess",
      expected="bench = the curve with every 7th day missing: excessCagr 0, beta 1, alpha 0, trackingError 0, up and down capture 1")
def versus_itself(ctx: Context) -> None:
    got = _ev(ctx, SYNTH + '''
c = pd.Series(vals, index=days)
out(api.metrics(c, c.drop(days[3::7]), cfg=CFG))
''')
    want = {"excessCagr": 0.0, "beta": 1.0, "alpha": 0.0, "trackingError": 0.0, "upCapture": 1.0, "downCapture": 1.0}
    bad = {k: _vs(got[k], v) for k, v in want.items() if not _close(got[k], v)}
    check(not bad, f"{bad}")


# metrics.per_year: "each year's last NAV over the previous year's last NAV (the first year: over the first NAV)": compounding the years
# gives the whole span's return
@case("S1-EV-036", area=AREA, angle="economist", title="Calendar-year returns compound to the whole return",
      expected="prod(1 + per_year) - 1 = last / first - 1; 2023's = its last NAV / the first NAV - 1")
def per_year(ctx: Context) -> None:
    got = _ev(ctx, SYNTH + 'out([days, vals, api.per_year(pd.Series(vals, index=days))])')
    days, vals, years = got
    total = math.prod(1 + v for v in years.values()) - 1
    last23 = vals[max(i for i, d in enumerate(days) if d.startswith("2023"))]
    check(_close(total, vals[-1] / vals[0] - 1, 1e-5), f"compounded vs whole: {_vs(total, vals[-1] / vals[0] - 1)}")
    check(_close(years["2023"], last23 / vals[0] - 1), f"2023: {_vs(years['2023'], last23 / vals[0] - 1)}")


# the ratios are scale-free: a NAV seven times larger has the same returns
@case("S1-EV-037", area=AREA, angle="economist", title="Return figures do not depend on the NAV's scale",
      expected="cagr, vol, sharpe, sortino, calmar and maxDrawdown of NAV x 7 equal those of NAV")
def scale_free(ctx: Context) -> None:
    got = _ev(ctx, SYNTH + '''
c = pd.Series(vals, index=days)
a, b = api.metrics(c, None, cfg=CFG), api.metrics(c * 7, None, cfg=CFG)
out({k: [a[k], b[k]] for k in ("cagr", "vol", "sharpe", "sortino", "calmar", "maxDrawdown")})
''')
    bad = {k: _vs(v[0], v[1]) for k, v in got.items() if not _close(v[0], v[1])}
    check(not bad, f"{bad}")


# ================================================================================================================================
# The real store's benchmark (cut 800 days before the newest TRI day)
# ================================================================================================================================

# economist/data: the Evaluator compares every curve against the TRI (ADR 0001) and counts points to annualise (metrics.cagr), so the
# TRI needs a value on every session the price index has inside its span
@case("S1-EV-040", area=AREA, angle="data", severity="medium", title="The benchmark TRI has a value on every session of its span",
      expected="every date the stored price index has between the TRI's first and last date is also a TRI date", needs=("MARKETDATA_HOME",))
def tri_no_gaps(ctx: Context) -> None:
    doc = _series(ctx)
    tri = {d for d, _ in doc["tri"]}
    first, last = min(tri), max(tri)
    gaps = sorted(d for d, _ in doc["px"] if first <= d <= last and d not in tri)
    check(not gaps, f"{len(gaps)} sessions of {doc['name']} with no TRI value (first {gaps[:5]})",
          "re-import the TRI (marketdata import-tri FILE); the windows' and weekly figures assume no gap (reviews/evaluator.md)")


# economist: a total return index holds the dividends the price index leaves out, so it never grows less over a span of years
@case("S1-EV-041", area=AREA, angle="economist", severity="medium", title="The TRI grows more than the price index over the real history",
      expected="on their common dates: TRI last/first > price index last/first, and TRI CAGR - price CAGR between 0.5% and 3% a year",
      needs=("MARKETDATA_HOME",))
def tri_beats_price(ctx: Context) -> None:
    doc = _series(ctx)
    px = dict(doc["px"])
    common = [(d, v, px[d]) for d, v in doc["tri"] if d in px]
    if len(common) < 500:
        raise Skip("fewer than 500 common TRI and price-index days")
    tri, price = [t for _, t, _ in common], [p for _, _, p in common]
    years = (date.fromisoformat(common[-1][0]) - date.fromisoformat(common[0][0])).days / 365.25
    gap = (tri[-1] / tri[0]) ** (1 / years) - (price[-1] / price[0]) ** (1 / years)
    check(tri[-1] / tri[0] > price[-1] / price[0], "the TRI grew less than the price index", "is the stored TRI the benchmark's?", "high")
    check(0.005 <= gap <= 0.03, f"TRI minus price index: {gap:.2%} a year", "Nifty 50's dividend yield is about 1-1.5% a year")


# metrics.py module text, on the real TRI: cagr, vol and maxDrawdown by hand
@case("S1-EV-042", area=AREA, angle="economist", severity="high", title="The real TRI's CAGR, volatility and max drawdown by hand",
      expected="api.metrics(TRI) cagr, vol and maxDrawdown equal the module text's formulas worked out here", needs=("MARKETDATA_HOME",))
def real_metrics(ctx: Context) -> None:
    doc = _series(ctx)
    got = _with_series(ctx, doc, 'out(api.metrics(TRI, None, cfg=CFG))')
    vals = [v for _, v in doc["tri"]]
    r = [b / a - 1 for a, b in zip(vals, vals[1:], strict=False)]
    want = {"cagr": _cagr(vals), "vol": statistics.stdev(r) * math.sqrt(252), "maxDrawdown": _max_dd(vals)}
    bad = {k: _vs(got[k], v) for k, v in want.items() if not _close(got[k], v, 2e-6)}
    check(not bad, f"api vs hand: {bad}")


# verdict.py: the same curve on both sides with no tax ties in every window
@case("S1-EV-043", area=AREA, angle="economist", title="The real TRI against itself ties in every window",
      expected="api.windows(TRI x 1e4, TRI, tax 0): every excess 0, none won", needs=("MARKETDATA_HOME",))
def real_identity(ctx: Context) -> None:
    got = _with_series(ctx, _series(ctx), 'w = api.windows(TRI * 1e4, TRI, zero_tax())\nout([[float(x) for x in w.excess], [bool(x) for x in w.won]])')
    if not got[0]:
        raise Skip("no three-year window in the TRI before the holdout margin")
    check(all(abs(x) <= TOL for x in got[0]) and not any(got[1]), f"{len(got[0])} windows, worst excess {max(map(abs, got[0] or [0])):.1e}")


# economist: with no tax, the price index (dividends left out) loses to its own TRI in every 3-year window (both on the same dates)
@case("S1-EV-044", area=AREA, angle="economist", severity="medium", title="The price index loses to its TRI in every window",
      expected="api.windows(price index, TRI, tax 0) on their common dates: every window's excess below 0", needs=("MARKETDATA_HOME",))
def real_price_vs_tri(ctx: Context) -> None:
    got = _with_series(ctx, _series(ctx), '''
both = pd.concat([PX, TRI], axis=1, keys=["px", "tri"], join="inner").dropna()
w = api.windows(both.px * 1e4, both.tri, zero_tax())
out([[str(s) for s in w.start], [float(x) for x in w.excess]])
''')
    if not got[0]:
        raise Skip("no three-year window on the common TRI and price-index dates")
    won = [s for s, x in zip(*got, strict=True) if x >= 0]
    check(not won, f"the price index tied or beat its TRI in windows starting {won[:5]}", "a TRI that lacks dividends?")


# verdict.py "both sides start with the same money": the real TRI against itself with one day in twenty missing from the benchmark side
# must still tie (reviews/evaluator.md: the CAGR counts each side's points)
@case("S1-EV-045", area=AREA, angle="economist", severity="high", title="The real TRI against itself with benchmark days missing still ties",
      expected="api.windows(TRI x 1e4, TRI without every 20th day, tax 0): every excess 0", needs=("MARKETDATA_HOME",))
def real_missing_days(ctx: Context) -> None:
    got = _with_series(ctx, _series(ctx), 'w = api.windows(TRI * 1e4, TRI.drop(TRI.index[7::20]), zero_tax())\nout([float(x) for x in w.excess])')
    if not got:
        raise Skip("no three-year window in the TRI before the holdout margin")
    worst = max(map(abs, got))
    check(worst <= TOL, f"{len(got)} windows; identical growth shows an excess of up to {worst:.4f} a year",
          "annualise on calendar time or align the benchmark to the curve's dates (verdict.py versus)")


# metrics.per_year on the real TRI compounds to the whole return
@case("S1-EV-046", area=AREA, angle="economist", title="The real TRI's calendar years compound to its whole return",
      expected="prod(1 + per_year(TRI)) - 1 = last/first - 1 (to 1e-4)", needs=("MARKETDATA_HOME",))
def real_per_year(ctx: Context) -> None:
    doc = _series(ctx)
    got = _with_series(ctx, doc, "out(api.per_year(TRI))")
    total = math.prod(1 + v for v in got.values()) - 1
    whole = doc["tri"][-1][1] / doc["tri"][0][1] - 1
    check(abs(total - whole) <= 1e-4 * max(1.0, abs(whole)), f"compounded {total:.4f}, whole {whole:.4f}")


# ================================================================================================================================
# The four overfitting checks (overfitting.py: Bailey et al. 2017 PBO, Bailey and Lopez de Prado 2014 DSR, retention, plateau)
# ================================================================================================================================

# overfitting.pbo: CSCV, the share of splits whose in-sample best ranks in the bottom half out of sample: noise about one half, one try
# with real edge near 0
@case("S1-EV-050", area=AREA, angle="economist", title="PBO: about one half on noise, near zero with one skilled try",
      expected="40 tries of seeded noise, 1600 days: PBO in [0.3, 0.7]; the same with one try drifting +0.3% a day: PBO <= 0.1")
def pbo(ctx: Context) -> None:
    got = _ev(ctx, '''
from evaluator.core.overfitting import pbo
rng = np.random.default_rng(7)
noise = pd.DataFrame(rng.normal(0, 0.01, (1600, 40)))
skill = noise.copy()
skill[0] = skill[0] + 0.003
out([pbo(noise), pbo(skill)])
''')
    check(0.3 <= got[0] <= 0.7, f"PBO on noise {got[0]:.3f}")
    check(got[1] <= 0.1, f"PBO with a skilled try {got[1]:.3f}")


# overfitting.deflated_sharpe: DSR = Phi((SR - SR0) sqrt(T - 1) / sqrt(1 - skew SR + (kurt - 1)/4 SR^2)), SR0 = sqrt(V[SR]) ((1 - g)
# Phi^-1(1 - 1/N) + g Phi^-1(1 - 1/(N e))), per-period Sharpe with the sample sd, population skew and (non-excess) kurtosis
@case("S1-EV-051", area=AREA, angle="economist", title="The deflated Sharpe ratio is Bailey and Lopez de Prado's formula",
      expected="the gate's deflatedSharpe value equals the formula worked out here on the same seeded returns (to 1e-9)")
def dsr(ctx: Context) -> None:
    got = _ev(ctx, '''
rng = np.random.default_rng(11)
m = pd.DataFrame(rng.normal(0.0004, 0.01, (1300, 6)))
best = m[2]
g = api.overfitting(CFG).judge(matrix=m, best_returns=best, n=50, purge_sessions=5, best_value=1.0, neighbour_values=[1.0], tolerance=0.0)
out([best.tolist(), [float(m[c].mean() / m[c].std(ddof=1)) for c in m], g.checks["deflatedSharpe"]["value"]])
''')
    x, sharpes, value = got
    from statistics import NormalDist

    n, t, mean = 50, len(x), statistics.fmean(x)
    sr = mean / statistics.stdev(x)
    m2 = sum((v - mean) ** 2 for v in x) / t
    skew, kurt = sum((v - mean) ** 3 for v in x) / t / m2 ** 1.5, sum((v - mean) ** 4 for v in x) / t / m2 ** 2
    g, nd = 0.5772156649, NormalDist()
    sr0 = math.sqrt(statistics.variance(sharpes)) * ((1 - g) * nd.inv_cdf(1 - 1 / n) + g * nd.inv_cdf(1 - 1 / (n * math.e)))
    want = nd.cdf((sr - sr0) * math.sqrt(t - 1) / math.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr ** 2))
    check(_close(value, want, 1e-9), f"gate vs formula: {_vs(value, want)}")


# overfitting.retention: "Mean test CAGR over mean train CAGR across folds from the first day: train 5 years of 252 sessions, skip
# purge_sessions, test the next year, step a year"
@case("S1-EV-052", area=AREA, angle="economist", title="Retention: mean test CAGR over mean train CAGR on rolling folds",
      expected="returns +0.04% a day for 1600 days then +0.02%: retention equals the folds worked out here (purge 10)")
def retention(ctx: Context) -> None:
    got = _ev(ctx, '''
from evaluator.core.overfitting import retention
r = pd.Series([0.0004] * 1600 + [0.0002] * 700)
out(retention(r, 10))
''')
    r = [0.0004] * 1600 + [0.0002] * 700
    folds, start = [], 0
    while start + 1260 + 10 + 252 <= len(r):
        folds.append((start, start + 1260, start + 1270, start + 1522))
        start += 252
    cg = lambda v: math.prod(1 + x for x in v) ** (252 / len(v)) - 1
    want = statistics.fmean(cg(r[c:d]) for _, _, c, d in folds) / statistics.fmean(cg(r[a:b]) for a, b, _, _ in folds)
    check(_close(got, want, 1e-9), f"retention vs by hand: {_vs(got, want)}")


# overfitting.plateau: "The share of neighbours scoring at least best_value - tolerance (higher is better; None, NaN and -inf are
# below)"; the gate fails a check below its limit and names it (GateResult); the limits are evaluator/config.json's
@case("S1-EV-053", area=AREA, angle="economist", title="Plateau share and the gate's limits and reasons",
      expected="neighbours [best, best - tol, best - tol - 0.01, NaN, None]: 0.4; below plateauMin 0.8 the gate fails naming "
               "'plateau share'; Gate limits = config.json's overfitting block")
def plateau_gate(ctx: Context) -> None:
    got = _ev(ctx, '''
rng = np.random.default_rng(3)
m = pd.DataFrame(rng.normal(0.0005, 0.01, (1600, 4)))
gate = api.overfitting(CFG)
res = gate.judge(matrix=m, best_returns=m[0], n=4, purge_sessions=5, best_value=1.0, neighbour_values=[1.0, 0.9, 0.89, float("nan"), None], tolerance=0.1)
out([res.checks["plateau"], res.passed, [gate.pbo_max, gate.dsr_min, gate.retention_min, gate.plateau_min], CFG["overfitting"]])
''')
    plateau, passed, limits, cfg = got
    check(_close(plateau["value"], 0.4) and plateau["passed"] is False and "plateau share" in str(plateau["reason"]), f"plateau {plateau}")
    check(passed is False, "the gate passed with a failed check")
    check(limits == [cfg["pboMax"], cfg["deflatedSharpeMin"], cfg["retentionMin"], cfg["plateauMin"]], f"gate limits {limits}, config {cfg}")


# ================================================================================================================================
# Architecture, settings and the live estimate
# ================================================================================================================================

# CLAUDE.md Evaluator: "The Engine's evaluate stage, the backtest and HPO ask evaluator.api"; "hpo/adapters/evaluator.py asks
# evaluator.api.overfitting"
@case("S1-EV-060", area=AREA, angle="architect", title="The Engine, the backtest and HPO ask the Evaluator through evaluator.api only",
      expected="no module of app/, backtest/ or hpo/ imports an evaluator module but evaluator.api")
def callers_use_api(ctx: Context) -> None:
    bad = []
    for top in ("app", "backtest", "hpo"):
        for path in sorted((ctx.repo / top).rglob("*.py")):
            if {".venv", "data"} & set(path.relative_to(ctx.repo / top).parts):
                continue
            bad += [f"{path.relative_to(ctx.repo).as_posix()}: {m}" for m in _imports(path)
                    if m.split(".")[0] == "evaluator" and m != "evaluator.api" and not m.startswith("evaluator.api.")]
    check(not bad, f"{bad[:8]}")


# CLAUDE.md Evaluator: "evaluator/core/ imports only the standard library, numpy and pandas; only evaluator/adapters/portfolio.py asks
# another layer (portfolio.api ...); it writes no file"
@case("S1-EV-061", area=AREA, angle="architect", title="evaluator/ imports only what CLAUDE.md allows and writes no file",
      expected="core: stdlib, numpy, pandas, evaluator.core; another layer only portfolio.api, only in adapters/portfolio.py; no write call")
def evaluator_imports(ctx: Context) -> None:
    import sys

    layers = ("app", "backtest", "hpo", "risk", "marketdata", "news", "health", "strategy_sdk", "portfolio")
    writes = re.compile(r"\.write_text\(|\.write_bytes\(|open\([^)]*['\"][wa]|\.to_csv\(|\.to_json\(|\.to_parquet\(|\.mkdir\(|\.unlink\(")
    bad = []
    for path in sorted((ctx.repo / "evaluator").rglob("*.py")):
        if ".venv" in path.parts:
            continue
        rel = path.relative_to(ctx.repo).as_posix()
        for m in _imports(path):
            top = m.split(".")[0]
            core = rel.startswith("evaluator/core/") and top not in sys.stdlib_module_names and top not in ("numpy", "pandas", "evaluator")
            other = top in layers and (rel != "evaluator/adapters/portfolio.py" or not m.startswith("portfolio.api"))
            if core or other:
                bad.append(f"{rel}: {m}")
        if writes.search(path.read_text(encoding="utf-8")):
            bad.append(f"{rel}: writes a file")
    check(not bad, f"{bad[:8]}")


# CLAUDE.md Settings: the dated tax schedule, the pass rule and the overfitting limits are in evaluator/config.json, their one place
@case("S1-EV-062", area=AREA, angle="architect", title="The tax rates, pass rule and overfitting limits live only in evaluator/config.json",
      expected="no JSON file outside evaluator/ and tests/ holds stcgPct, ltcgPct, ltcgExemptionInr, windowPassShare, pboMax, "
               "deflatedSharpeMin, retentionMin or plateauMin")
def one_place(ctx: Context) -> None:
    keys = re.compile(r'"(stcgPct|ltcgPct|ltcgExemptionInr|windowPassShare|pboMax|deflatedSharpeMin|retentionMin|plateauMin)"\s*:')
    found = []
    for path in sorted(ctx.repo.rglob("*.json")):
        parts = path.relative_to(ctx.repo).parts
        if parts[0] in ("evaluator", "tests", ".venv", "graphify-out", "node_modules") or ".venv" in parts or "data" in parts:
            continue
        if keys.search(path.read_text(encoding="utf-8", errors="replace")):
            found.append(path.relative_to(ctx.repo).as_posix())
    check(not found, f"{found[:8]}", "keep each setting in one place (tests/test_one_place.py)")


# doc/evaluator/architecture.md §1: evaluator/api.py is "the one way in" with the functions it lists
@case("S1-EV-063", area=AREA, angle="support", severity="low", title="The architecture's list of api functions is what evaluator.api offers",
      expected="every name architecture.md §1 lists for evaluator/api.py is a function of evaluator.api, and every public function is listed")
def api_listed(ctx: Context) -> None:
    text = (ctx.repo / "doc" / "evaluator" / "architecture.md").read_text(encoding="utf-8")
    row = next((x for x in text.splitlines() if x.startswith("| `evaluator/api.py`")), "")
    listed = set(re.findall(r"`([a-z_]+)`", row.split("|")[2])) if row.count("|") >= 3 else set()
    tree = ast.parse((ctx.repo / "evaluator" / "api.py").read_text(encoding="utf-8"))
    public = {n.name for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")}
    check(listed == public, f"listed but not in the api: {sorted(listed - public)}; in the api but not listed: {sorted(public - listed)}")


# guide §3: an overlay "block in the overlay replaces the packaged block whole; an unknown block is refused by name"; guide §5 check
# "exit 1 names the first bad value"; CONVENTIONS §5 "a validator that refuses unknown keys at any depth"
@case("S1-EV-064", area=AREA, angle="support", title="EVALUATOR_CONFIG: an unknown block is refused by name",
      expected="overlay {\"taxes\": {}}: evaluator check exit 1 naming 'taxes'")
def overlay_unknown_block(ctx: Context) -> None:
    path = ctx.scratch / "overlay.json"
    path.write_text('{"taxes": {}}', encoding="utf-8")
    r = ctx.run("evaluator", "check", env=_clean(ctx, EVALUATOR_CONFIG=str(path)))
    check(r.code == 1 and "taxes" in r.err, f"exit {r.code}: {_first(r.err)}")


@case("S1-EV-065", area=AREA, angle="support", severity="medium", title="EVALUATOR_CONFIG: a misspelt key inside the tax block is refused",
      expected="overlay tax block with 'confimred': false beside the real keys: evaluator check exit 1 naming 'confimred'")
def overlay_tax_typo(ctx: Context) -> None:
    tax = json.loads((ctx.repo / "evaluator" / "config.json").read_text(encoding="utf-8"))["tax"]
    path = ctx.scratch / "overlay.json"
    path.write_text(json.dumps({"tax": {**tax, "confimred": False}}), encoding="utf-8")
    r = ctx.run("evaluator", "check", env=_clean(ctx, EVALUATOR_CONFIG=str(path)))
    check(r.code == 1 and "confimred" in r.err, f"exit {r.code}: the typo was {'accepted' if r.code == 0 else _first(r.err)}",
          "refuse unknown keys in the tax block (evaluator/config.py check)")


@case("S1-EV-066", area=AREA, angle="support", severity="low", title="EVALUATOR_CONFIG that is not an object: one line, no traceback",
      expected="overlay [1, 2]: evaluator check exit 1 with a one-line message naming the file, no Python traceback")
def overlay_list(ctx: Context) -> None:
    path = ctx.scratch / "overlay.json"
    path.write_text("[1, 2]", encoding="utf-8")
    r = ctx.run("evaluator", "check", env=_clean(ctx, EVALUATOR_CONFIG=str(path)))
    check(r.code == 1 and "Traceback" not in r.err and "overlay.json" in r.err, f"exit {r.code}: {_first(r.err)}",
          "refuse an overlay that is not a JSON object by name (config._overlay)")


@case("S1-EV-067", area=AREA, angle="support", title="EVALUATOR_CONFIG: a bad rate and a missing file are refused by name",
      expected="tax row stcgPct 20 (not a fraction): exit 1 'rates and cess are fractions below 1'; a missing overlay file: exit 1")
def overlay_bad_values(ctx: Context) -> None:
    tax = json.loads((ctx.repo / "evaluator" / "config.json").read_text(encoding="utf-8"))["tax"]
    rows = [dict(r) for r in tax["schedule"]]
    rows[-1]["stcgPct"] = 20
    path = ctx.scratch / "overlay.json"
    path.write_text(json.dumps({"tax": {**tax, "schedule": rows}}), encoding="utf-8")
    r = ctx.run("evaluator", "check", env=_clean(ctx, EVALUATOR_CONFIG=str(path)))
    check(r.code == 1 and "fractions below 1" in r.err, f"stcgPct 20: exit {r.code}, {_first(r.err)}")
    r = ctx.run("evaluator", "check", env=_clean(ctx, EVALUATOR_CONFIG=str(ctx.scratch / "missing.json")))
    check(r.code == 1 and "missing.json" in r.err, f"missing overlay: exit {r.code}, {_first(r.err)}")


# tax.estimate: "only TRUSTED rows count, and a row without a real entry or exit date is listed, not taxed"; open lots within 56 days
# of their first anniversary are named (nearTwelveMonth)
@case("S1-EV-068", area=AREA, angle="support", title="The live tax estimate: trusted rows only, unknown dates listed, lots near 12 months named",
      expected="UNKNOWN entry date listed in excludedUnknownEntryDate; an ESTIMATED row not taxed; a lot 54 days from its anniversary named")
def live_estimate(ctx: Context) -> None:
    got = _ev(ctx, '''
cols = ["trade_id", "ticker", "qty", "entry_date", "entry_price", "exit_date", "exit_price", "pl", "pl_pct", "est_charges", "net_pl", "source", "term"]
rows = [("A", "UNKNOWN", "2026-05-10", 100.0, 200.0, 1000, "FILLS"), ("B", "2026-04-10", "2026-05-10", 100.0, 200.0, 1000, "ESTIMATED"),
        ("C", "2026-04-10", "2026-05-10", 100.0, 110.0, 100, "MANUAL_VERIFIED")]
j = pd.DataFrame([{**dict.fromkeys(cols, ""), "trade_id": f"{t}-{i}", "ticker": t, "qty": q, "entry_date": e, "entry_price": a,
                   "exit_date": x, "exit_price": b, "net_pl": (b - a) * q - 10, "pl": (b - a) * q, "est_charges": 10, "source": s}
                  for i, (t, e, x, a, b, q, s) in enumerate(rows)], columns=cols).astype(str)
navs = pd.DataFrame({"date": ["2026-05-01", "2026-06-01"], "nav": [100000.0, 200000.0]})
pos = [{"ticker": "NEAR", "entry_date": "2025-11-25", "avg": 100.0, "close": 130.0}]
r = api.tax_estimate(j, navs, pos, "2026-10-02", stt_pct=0.0, cfg=CFG)["2026-27"]
out([r["excludedUnknownEntryDate"], r["netShortTermGainInr"], [(n["ticker"], n["daysToTwelveMonths"]) for n in r["nearTwelveMonth"]]])
''')
    check(got[0] == ["A-0"], f"excluded {got[0]}")
    check(_close(got[1], 990.0, 0.01), f"taxed short-term gain {got[1]} (only C's 990 is trusted and dated)")
    check(got[2] == [["NEAR", 54]], f"near twelve months {got[2]}")
