"""Suite 1, area data: the REAL market data store's quality on Beast, read-only through marketdata.api (MarketData.open opens the
store read-only; every read here goes through ctx.api("marketdata", ...), in market data's own environment).

Every case reports counts, symbols and dates (ratios and percentages where a size matters), never a price, a volume or anything of
the account. "Today", the newest session and every window are computed from the store, so a case reads the same on any day; the
fixed dates below are history (crash days, Muhurat sessions, renames, mergers) that does not age. A case whose dates the store does
not reach is skipped, not passed.

Angles: data (the store's own consistency), market (what an NSE specialist knows of the real sessions, lists and events), economist
(benchmark, survivorship, look-ahead), architect / security / support / performance where the store's shape or freshness is the point.
"""

from __future__ import annotations

import textwrap
from datetime import date, timedelta

from tests.campaign.bench import Context, Skip, case, check

AREA = "data"
NEEDS = ("MARKETDATA_HOME",)
FUNDS = ("NIFTYBEES", "GOLDBEES", "LIQUIDBEES", "BANKBEES")

# Prepended to every case's code. It opens the store read-only through the read API and gives the case a few helpers; a case's body
# fills `out` (JSON). A missing store or a store the update holds is a Skip, not a defect (the support cases test those on purpose).
PRE = '''
import json
from datetime import date, timedelta
import numpy as np
import pandas as pd
from marketdata.api import Busy, MarketData, load_config
try:
    cfg = load_config()
    md = MarketData.open(cfg=cfg)
    last = md.date
except FileNotFoundError as e:
    print(json.dumps({"_skip": f"no market data store: {e}"}))
    raise SystemExit(0)
except Busy as e:
    print(json.dumps({"_skip": f"the update holds the store: {e}"}))
    raise SystemExit(0)
if last is None:
    print(json.dumps({"_skip": "the store holds no stock session"}))
    raise SystemExit(0)
cal = md.calendar()
out = {}

def few(xs, n=10):
    xs = list(xs)
    return xs[:n] + ([f"... {len(xs) - n} more"] if len(xs) > n else [])

def first_stock_day():
    return md.instruments("equity").first_bar.dropna().min()

def years(since=None):
    a = first_stock_day()
    a = max(a, since) if since else a
    return range(int(a[:4]), int(last[:4]) + 1)

def panels(fields, adjust="raw", kind="equity", since=None):
    """(year, {field: date x symbol panel}) for every stored year (one year at a time keeps the memory small)."""
    for y in years(since):
        s, e = max(f"{y}-01-01", since or ""), f"{y}-12-31"
        got = {f: md.panel(f, None, s, e, adjust=adjust, kind=kind) for f in fields}
        if len(next(iter(got.values()))):
            yield y, got

def back(day, n):
    """The session n sessions before day (by the stored calendar)."""
    d = date.fromisoformat(day)
    while n > 0:
        d -= timedelta(days=1)
        n -= cal.is_trading_day(d)
    return d.isoformat()

def ahead(day, n):
    return cal.add_sessions(date.fromisoformat(day), n).isoformat()

def day_before(day):
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()

def stock_counts(since=None):
    """date -> how many stocks have a bar that day."""
    counts = {}
    for _, p in panels(["close"], since=since):
        counts.update(p["close"].notna().sum(axis=1).to_dict())
    return counts

def reaches(day):
    return first_stock_day() <= day <= last
'''


def q(ctx: Context, body: str, timeout: float = 900, extra: str = "") -> dict:
    """Run body after PRE (and extra helpers) in market data's environment on the real store; its `out` comes back. Skip when the store
    isn't there or the case's body says so (out = {"skip": why})."""
    code = PRE + extra + textwrap.dedent(body) + "\nprint(json.dumps(out, default=str))\n"
    got = ctx.api("marketdata", code, timeout=timeout)
    if isinstance(got, dict) and ("_skip" in got or "skip" in got):
        raise Skip(got.get("_skip") or got["skip"])
    return got if isinstance(got, dict) else {}


def data_case(id: str, title: str, expected: str, angle: str = "data", severity: str = "medium"):
    return case(id, area=AREA, angle=angle, title=title, expected=expected, needs=NEEDS, severity=severity)


def plus_days(day: str, n: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


# =============================================================================================================== freshness and status
# read/status.py:24-46 (Status: stale, history, gaps, running, wrong_entries, last_run); CLAUDE.md "Daily order": the update runs 20:30.
@data_case("S1-DATA-001", "The newest final session's stock bars are stored", "status().stale is empty: every final session up to now "
           "has its stock bars and the benchmark bar (read/status.py:72-76)", angle="support")
def stale(ctx: Context) -> None:
    o = q(ctx, "s = md.status(); out = {'stale': s.stale, 'final': s.newest_final, 'bars': s.newest_stored.get('bars')}")
    check(not o["stale"], f"stock bars stored through {o['bars']}, newest final session {o['final']}; missing {o['stale'][:10]}",
          "run python -m marketdata update; if it ran, read its log for why the session was not stored")


# read/status.py:77 and services/history.py:43-72: a hole in the history or no backfill covering historyStart is a "history:" line.
@data_case("S1-DATA-002", "The stored history has no hole and a backfill covers historyStart", "status().history is empty "
           "(services/history.py:43-72)", severity="high")
def history(ctx: Context) -> None:
    o = q(ctx, "s = md.status(); out = {'history': s.history}")
    check(not o["history"], o["history"], "run the backfill the line names")


# read/status.py:25-30 newest_stored; services/reference.py:121-147 day_only_step fetches each list for the newest session.
@data_case("S1-DATA-003", "Market caps and surveillance lists are as new as the stock bars", "newest_stored caps and surveillance "
           "equal newest_stored bars (reference.py:121-147: the day-only lists are fetched for the newest session)")
def lists_fresh(ctx: Context) -> None:
    o = q(ctx, "s = md.status(); out = {k: s.newest_stored.get(k) for k in ('bars', 'caps', 'surveillance')}")
    late = {k: v for k, v in o.items() if k != "bars" and v != o["bars"]}
    check(not late, f"bars stored through {o['bars']}, but {late}", "the next update fetches the newest lists; a list missed for a "
          "session can't be recovered (reference.py:143-146)")


# reference.py:150-189 tri_step: the TRI through the newest final session; config.json "tri": ["NIFTY 50"].
@data_case("S1-DATA-004", "The Nifty 50 TRI is as new as the stock bars", "newest_stored tri equals newest_stored bars "
           "(reference.py:150-189)", angle="economist")
def tri_fresh(ctx: Context) -> None:
    o = q(ctx, "s = md.status(); out = {k: s.newest_stored.get(k) for k in ('bars', 'tri')}")
    check(o["tri"] == o["bars"], f"bars through {o['bars']}, TRI through {o['tri']}", "niftyindices.com may publish late: the next "
          "update fetches it; if it stays behind, import-tri the file by hand")


# config.json "indices"; api.py:296-303 index_last; services/history.py:11 BENCHMARK.
@data_case("S1-DATA-005", "Every configured index is as new as the stock bars", "newest_stored 'index <name>' equals newest_stored bars "
           "for each config index (NIFTY 50, NIFTY BANK, SENSEX)")
def indices_fresh(ctx: Context) -> None:
    o = q(ctx, "s = md.status(); out = {'bars': s.newest_stored.get('bars'), 'idx': {k: v for k, v in s.newest_stored.items() "
               "if k.startswith('index ')}, 'want': cfg['indices']}")
    late = {n: o["idx"].get(f"index {n}") for n in o["want"] if o["idx"].get(f"index {n}") != o["bars"]}
    check(not late, f"bars through {o['bars']}; indices behind or missing: {late}", "a lagging index other than the Nifty 50 is a note "
          "(history.py:11); check the update's log for the index step", severity="medium" if "NIFTY 50" in late else "low")


@data_case("S1-DATA-006", "The last update or backfill ended ok", "status().last_run status is ok (read/status.py:119-128; check "
           "exits 1 on a failed run, test_cli.py test_check_exit_codes)", angle="support")
def last_run(ctx: Context) -> None:
    o = q(ctx, "r = md.status().last_run; out = {'id': r.get('run_id'), 'status': r.get('status'), 'error': (r.get('error') or '')[:300]}")
    check(o["status"] == "ok", f"run {o['id']} ended {o['status']}: {o['error']}", "read that run's log in MARKETDATA_HOME/logs")


@data_case("S1-DATA-007", "No run is left marked as writing", "status().running is empty outside the update's evening window "
           "(read/status.py:110-116)", angle="support", severity="low")
def not_running(ctx: Context) -> None:
    o = q(ctx, "out = {'running': md.status().running}")
    check(not o["running"], f"a run is marked writing: {o['running']}", "if no update is running, the next run closes the mark")


@data_case("S1-DATA-008", "No owner-entered action is wrong", "status().wrong_entries is empty (services/owner.py: an add-action the "
           "prices can't show)", severity="high")
def wrong_entries(ctx: Context) -> None:
    o = q(ctx, "out = {'wrong': md.status().wrong_entries}")
    check(not o["wrong"], o["wrong"][:10], "fix or drop each entry with python -m marketdata add-action (guide)")


@data_case("S1-DATA-009", "No day-only list was lost in the last 30 days", "status().gaps is empty (read/status.py:19 RECENT_GAP_DAYS, "
           "103-107): a lost list leaves the previous one in use", severity="low")
def gaps(ctx: Context) -> None:
    o = q(ctx, "out = {'gaps': md.status().gaps}")
    check(not o["gaps"], f"{len(o['gaps'])} list-day(s) lost: {o['gaps'][:10]}", "the update must run every evening: NSE serves "
          "these lists for the newest session only")


@data_case("S1-DATA-010", "No source is skipped by a standing login refusal", "no data set in status().sources lists a skipped source "
           "(read/status.py:80-87)", angle="support", severity="low")
def refusals(ctx: Context) -> None:
    o = q(ctx, "out = {'skipped': {k: v.get('skipped') for k, v in md.status().sources.items() if v.get('skipped')}}")
    check(not o["skipped"], o["skipped"], "fix the credentials, then python -m marketdata clear-refusal <source>")


# =============================================================================================================== the bars themselves
# core/validate.py:105-108 (the OHLC and NON_POSITIVE rules every stored row passed); a row stored any other way must hold them too.
@data_case("S1-DATA-011", "No stock bar has impossible OHLC", "low <= min(open, close) <= max(open, close) <= high on every raw stock "
           "bar (core/validate.py:105-106)", severity="high")
def ohlc(ctx: Context) -> None:
    o = q(ctx, """
        n, bad, rows = 0, {}, 0
        for y, p in panels(["open", "high", "low", "close"]):
            o_, h, l, c = (p[f].to_numpy() for f in ("open", "high", "low", "close"))
            has = ~np.isnan(c)
            rows += int(has.sum())
            with np.errstate(invalid="ignore"):
                wrong = has & ((l > np.fmin(o_, c) + 1e-9) | (np.fmax(o_, c) > h + 1e-9) | (l > h))
            for i, j in zip(*np.nonzero(wrong)):
                bad.setdefault(p["close"].columns[j], []).append(p["close"].index[i])
            n += int(wrong.sum())
        out = {"n": n, "rows": rows, "symbols": few(f"{s} ({len(d)}: {d[0]})" for s, d in bad.items())}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['rows']} stock bars break low <= open/close <= high: {o['symbols']}",
          "find how they were stored (validate rejects them); refetch those days with a backfill")


@data_case("S1-DATA-012", "No stock bar has a price at or below zero, or a missing price", "every raw open, high, low and close is "
           "a number > 0 where the bar exists (core/validate.py:104-107 NULL_VALUE, NON_POSITIVE)", severity="high")
def non_positive(ctx: Context) -> None:
    o = q(ctx, """
        n, bad = 0, set()
        for y, p in panels(["open", "high", "low", "close", "volume"]):
            has = p["volume"].notna().to_numpy()
            wrong = np.zeros(has.shape, bool)
            for f in ("open", "high", "low", "close"):
                a = p[f].to_numpy()
                with np.errstate(invalid="ignore"):
                    wrong |= has & (np.isnan(a) | (a <= 0))
            n += int(wrong.sum())
            bad |= {p["close"].columns[j] for j in np.nonzero(wrong.any(axis=0))[0]}
        out = {"n": n, "symbols": few(sorted(bad))}
    """)
    check(o["n"] == 0, f"{o['n']} stock bars with a price <= 0 or missing: {o['symbols']}", "refetch them; validate drops such rows")


@data_case("S1-DATA-013", "No stock bar has a negative or fractional volume", "volume >= 0 and whole on every raw stock bar "
           "(core/validate.py:102,107)")
def volume_sane(ctx: Context) -> None:
    o = q(ctx, """
        n, bad = 0, set()
        for y, p in panels(["volume"]):
            v = p["volume"].to_numpy()
            with np.errstate(invalid="ignore"):
                wrong = ~np.isnan(v) & ((v < 0) | (v % 1 != 0))
            n += int(wrong.sum())
            bad |= {p["volume"].columns[j] for j in np.nonzero(wrong.any(axis=0))[0]}
        out = {"n": n, "symbols": few(sorted(bad))}
    """)
    check(o["n"] == 0, f"{o['n']} bars with a negative or fractional volume: {o['symbols']}")


# A day's traded value over its volume is the day's average price, which lies between the day's low and high (value is the turnover in
# rupees: tests/marketdata/test_adjust.py:50; api.py:149 "value stays raw (money)").
@data_case("S1-DATA-014", "Each bar's value over its volume lies within the day's range", "low * 0.99 <= value / volume <= high * 1.01 "
           "on raw bars with volume > 0 and a value (turnover in rupees, api.py:149)")
def vwap_in_range(ctx: Context) -> None:
    o = q(ctx, """
        n, rows, bad, years_bad = 0, 0, {}, {}
        for y, p in panels(["high", "low", "volume", "value"]):
            h, l, v, val = (p[f].to_numpy() for f in ("high", "low", "volume", "value"))
            with np.errstate(invalid="ignore", divide="ignore"):
                ok = ~np.isnan(val) & (v > 0)
                avg = np.where(ok, val / np.where(ok, v, 1), np.nan)
                wrong = ok & ((avg < l * 0.99 - 0.05) | (avg > h * 1.01 + 0.05))
            rows += int(ok.sum())
            if wrong.any():
                years_bad[y] = int(wrong.sum())
                for j in np.nonzero(wrong.any(axis=0))[0]:
                    bad[p["value"].columns[j]] = bad.get(p["value"].columns[j], 0) + int(wrong[:, j].sum())
            n += int(wrong.sum())
        out = {"n": n, "rows": rows, "years": years_bad, "symbols": few(f"{s} ({k})" for s, k in sorted(bad.items(), key=lambda x: -x[1]))}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['rows']} bars whose value / volume is outside low..high, by year {o['years']}: {o['symbols']}",
          "a year-wide count points at the value's unit in that year's files (lakhs vs rupees); single rows at a bad row")


@data_case("S1-DATA-015", "The traded value keeps one unit across NSE's file formats", "the median whole-market daily value of the 20 "
           "sessions after 2024-07-08 (NSE's switch to the UDiFF bhavcopy, test_nse_files.py:45-53) is within 0.5x-2x of the 20 before",
           angle="market", severity="high")
def value_unit_switch(ctx: Context) -> None:
    o = q(ctx, """
        if not reaches("2024-09-30") or first_stock_day() > "2024-05-01":
            out = {"skip": "the store does not cover May to September 2024"}
        else:
            p = md.panel("value", None, "2024-05-01", "2024-09-30", adjust="raw")
            day = p.sum(axis=1, min_count=1).dropna()
            before, after = day[day.index < "2024-07-08"].tail(20), day[day.index >= "2024-07-08"].head(20)
            out = {"ratio": round(float(after.median() / before.median()), 3), "n": [len(before), len(after)]}
    """)
    check(0.5 <= o["ratio"] <= 2.0, f"median daily value after / before 2024-07-08: x{o['ratio']} ({o['n']} sessions)",
          "one of the two bhavcopy parsers reads the traded value in another unit")


@data_case("S1-DATA-016", "A zero-volume bar has one price", "a raw stock bar with volume 0 has open = high = low = close: no trade, "
           "no range (test_validate.py:112 'a flat zero-volume bar is valid')")
def zero_volume_flat(ctx: Context) -> None:
    o = q(ctx, """
        n, zero, bad = 0, 0, set()
        for y, p in panels(["open", "high", "low", "close", "volume"]):
            z = p["volume"].to_numpy() == 0
            zero += int(z.sum())
            o_, h, l, c = (p[f].to_numpy() for f in ("open", "high", "low", "close"))
            with np.errstate(invalid="ignore"):
                wrong = z & ((h - l > 1e-9) | (np.abs(o_ - c) > 1e-9))
            n += int(wrong.sum())
            bad |= {p["close"].columns[j] for j in np.nonzero(wrong.any(axis=0))[0]}
        out = {"n": n, "zero": zero, "symbols": few(sorted(bad))}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['zero']} zero-volume bars have a price range: {o['symbols']}",
          "a zero-volume row with a range is a source error (a carried-forward volume or a misread column)")


@data_case("S1-DATA-017", "No stock bar is stored on a day the calendar says was closed", "every date holding stock bars is a trading "
           "day of the stored calendar (core/calendar.py:9-14: sessions on a weekend or holiday are stored as special; validate keeps "
           "a traded bar on a closed day, test_validate.py 'traded on a holiday: kept')")
def bars_on_closed_days(ctx: Context) -> None:
    o = q(ctx, """
        closed = {d: n for d, n in stock_counts().items() if not cal.is_trading_day(d)}
        out = {"days": few(f"{d} ({n} stocks)" for d, n in sorted(closed.items())), "n": len(closed)}
    """)
    check(o["n"] == 0, f"{o['n']} closed day(s) hold stock bars: {o['days']}", "a real session: add it to calendar.SPECIAL_SESSIONS; "
          "a copy of another day's file: drop those bars")


@data_case("S1-DATA-018", "Every session from the first stock day holds a whole market", "every calendar session from the first stored "
           "stock day to the newest holds at least quality.minStocksPerDay stocks (config.json; validate's whole-day rule)", severity="high")
def every_session_whole(ctx: Context) -> None:
    o = q(ctx, """
        counts = stock_counts()
        least = cfg["quality"]["minStocksPerDay"]
        days = cal.sessions_between(day_before(first_stock_day()), last)
        short = [(d, counts.get(d, 0)) for d in days if counts.get(d, 0) < least]
        out = {"short": few(f"{d}: {n}" for d, n in short), "n": len(short), "sessions": len(days), "least": least}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['sessions']} sessions hold fewer than {o['least']} stocks: {o['short']}",
          "a holiday the calendar lacks (day_missing) or a short file: backfill those days")


@data_case("S1-DATA-019", "No session is a partial copy of the market", "no session's stock count is below 85% of the median of the 21 "
           "sessions around it (a cut-short day file can pass minStocksPerDay and still lose stocks)")
def partial_days(ctx: Context) -> None:
    o = q(ctx, """
        s = pd.Series(stock_counts()).sort_index()
        med = s.rolling(21, center=True, min_periods=5).median()
        low = s[s < 0.85 * med]
        out = {"days": few(f"{d}: {int(n)} vs {int(med[d])}" for d, n in low.items()), "n": len(low)}
    """)
    check(o["n"] == 0, f"{o['n']} session(s) hold far fewer stocks than the days around them: {o['days']}",
          "refetch those days from the day files")


@data_case("S1-DATA-020", "The newest session is whole", "the newest session's stock count is at least 95% of the session before",
           angle="support")
def newest_whole(ctx: Context) -> None:
    o = q(ctx, """
        c = stock_counts(since=back(last, 5))
        out = {"last": last, "n": c.get(last, 0), "prev": c.get(back(last, 1), 0)}
    """)
    check(o["n"] >= 0.95 * o["prev"], f"{o['last']} holds {o['n']} stocks, the session before {o['prev']}",
          "a short newest day: the update doesn't refetch a stored day")


@data_case("S1-DATA-021", "No stock name is held by two instruments at once", "instruments('equity') names are unique, and every "
           "'<symbol>~<day>' name (a retired symbol another company took, read/view.py:5-7) ended before the newer holder's first bar",
           severity="high")
def unique_names(ctx: Context) -> None:
    o = q(ctx, """
        i = md.instruments("equity")
        dup = i.symbol[i.symbol.duplicated()].tolist()
        first = dict(zip(i.symbol, i.first_bar))
        overlap = []
        for s, lb in zip(i.symbol, i.last_bar):
            if "~" in s:
                base = s.split("~")[0]
                if isinstance(first.get(base), str) and isinstance(lb, str) and lb >= first[base]:
                    overlap.append(f"{s} ends {lb}, {base} starts {first[base]}")
        out = {"dup": few(dup), "reused": int(i.symbol.str.contains("~").sum()), "overlap": few(overlap)}
    """)
    check(not o["dup"] and not o["overlap"], f"duplicate names {o['dup']}; overlapping holders {o['overlap']} "
          f"({o['reused']} reused symbols in all)", "two companies' histories mixed: see test_store's reused-symbol cases")


@data_case("S1-DATA-022", "The newest year's bars carry no duplicate stock-day", "bars(None) for the last 250 sessions has one row per "
           "symbol and date (store key instrument_id, date; api.py:144-160)", severity="high")
def no_duplicates(ctx: Context) -> None:
    o = q(ctx, """
        b = md.bars(None, back(last, 250), last, adjust="raw")
        d = b[b.duplicated(["symbol", "date"], keep=False)]
        out = {"n": len(d), "rows": len(b), "symbols": few(sorted(set(d.symbol)))}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['rows']} rows repeat a symbol-day: {o['symbols']}")


# =============================================================================================================== indices and the TRI
@data_case("S1-DATA-023", "Every configured index has bars from the start of the history", "each config index's first bar is within 10 "
           "days of the first stock day, except SENSEX (a BSE index NSE's files lack, test_compare.py test_sensex_row)", angle="market")
def index_depth(ctx: Context) -> None:
    o = q(ctx, """
        i = md.instruments("index").set_index("symbol")
        out = {"first": first_stock_day(), "idx": {n: (i.first_bar.get(n) if n in i.index else None) for n in cfg["indices"]}}
    """)
    late = {n: f for n, f in o["idx"].items() if n != "SENSEX" and (not isinstance(f, str) or f > plus_days(o["first"], 10))}
    check(not late, f"stocks from {o['first']}; indices starting late or missing: {late}", "backfill the index bars")


@data_case("S1-DATA-024", "The Nifty 50 has a bar on every stock session", "every date with stock bars has a NIFTY 50 bar and the other "
           "way round (services/history.py:11 BENCHMARK: the live regime checks read it)", angle="economist", severity="high")
def nifty_every_session(ctx: Context) -> None:
    o = q(ctx, """
        idx = set(md.index("NIFTY 50").date)
        days = set(stock_counts())
        miss, extra = sorted(days - idx), sorted(idx - days)
        out = {"miss": few(miss), "n": len(miss), "extra": few(extra), "m": len(extra)}
    """)
    check(o["n"] == 0 and o["m"] == 0, f"{o['n']} stock sessions without a NIFTY 50 bar {o['miss']}; {o['m']} index bars on days "
          f"without stocks {o['extra']}", "backfill the index bars of those days")


@data_case("S1-DATA-025", "Index bars have possible OHLC", "low <= min(open, close) <= max(open, close) <= high and close > 0 on every "
           "bar of every configured index (core/validate.py:105-107)")
def index_ohlc(ctx: Context) -> None:
    o = q(ctx, """
        bad = {}
        for n in cfg["indices"]:
            b = md.index(n)
            if b.empty:
                continue
            w = (b.low > b[["open", "close"]].min(axis=1) + 1e-6) | (b[["open", "close"]].max(axis=1) > b.high + 1e-6) | (b.close <= 0)
            if w.any():
                bad[n] = few(b.date[w])
        out = {"bad": bad}
    """)
    check(not o["bad"], o["bad"], "NSE's index file writes some old days' open as 0 or as the close: refetch them")


@data_case("S1-DATA-026", "No index day moves more than the market allows", "every configured index's close-to-close move is within "
           "1/1.35..1.35 (services/tri_file.py:12 MAX_MOVE: NSE halts at 20%, the largest move since 2007 is under 18%)",
           angle="market", severity="high")
def index_moves(ctx: Context) -> None:
    o = q(ctx, """
        bad = {}
        for n in cfg["indices"]:
            b = md.index(n)
            r = b.close / b.close.shift(1)
            w = (r > 1.35) | (r < 1 / 1.35)
            if w.any():
                bad[n] = few(f"{d} x{x:.3f}" for d, x in zip(b.date[w], r[w]))
        out = {"bad": bad}
    """)
    check(not o["bad"], o["bad"], "a misdated or wrongly scaled index bar")


@data_case("S1-DATA-027", "The Nifty 50 TRI is stored from the start", "tri('NIFTY 50') starts within 10 days of the first stock day "
           "(the backtest's benchmark, CLAUDE.md Backtest 'Data')", angle="economist", severity="high")
def tri_depth(ctx: Context) -> None:
    o = q(ctx, "t = md.tri('NIFTY 50'); out = {'first': t.date.min() if len(t) else None, 'n': len(t), 'stocks': first_stock_day()}")
    check(o["first"] is not None and o["first"] <= plus_days(o["stocks"], 10), f"TRI rows {o['n']}, first {o['first']}; stocks from "
          f"{o['stocks']}", "python -m marketdata backfill (its TRI step) or import-tri")


@data_case("S1-DATA-028", "The TRI has a value on every Nifty 50 session", "every NIFTY 50 bar date from the TRI's first has a TRI value, "
           "and no TRI value is on a day without one (reference.py:150-189)", angle="economist")
def tri_every_session(ctx: Context) -> None:
    o = q(ctx, """
        t = md.tri("NIFTY 50"); i = md.index("NIFTY 50")
        f = t.date.min() if len(t) else "9999"
        miss = sorted(set(i.date[i.date >= f]) - set(t.date)); extra = sorted(set(t.date) - set(i.date))
        out = {"miss": few(miss), "n": len(miss), "extra": few(extra), "m": len(extra)}
    """)
    check(o["n"] == 0 and o["m"] == 0, f"{o['n']} Nifty sessions without a TRI value {o['miss']}; {o['m']} TRI values on no Nifty day "
          f"{o['extra']}", "backfill the TRI of those days, or import-tri the file from niftyindices.com")


@data_case("S1-DATA-029", "The TRI stands where a total return index can", "TRI / NIFTY 50 close is within 0.95..4.0 on every common day "
           "(services/tri_file.py:16 RATIO)", angle="economist", severity="high")
def tri_level(ctx: Context) -> None:
    o = q(ctx, """
        t = md.tri("NIFTY 50").set_index("date").value; c = md.index("NIFTY 50").set_index("date").close
        r = (t / c).dropna()
        w = r[(r < 0.95) | (r > 4.0)]
        out = {"n": len(w), "days": few(f"{d} x{x:.3f}" for d, x in w.items()), "first": round(float(r.iloc[0]), 3) if len(r) else None,
               "last": round(float(r.iloc[-1]), 3) if len(r) else None, "rows": len(r)}
    """)
    if not o["rows"]:
        raise Skip("no day holds both the TRI and the NIFTY 50")
    check(o["n"] == 0, f"{o['n']} days out of range: {o['days']} (ratio first {o['first']}, last {o['last']})", "a wrong index or file")


@data_case("S1-DATA-030", "The TRI gains only dividends over the price index", "from each TRI value to the next (12 days or less apart) "
           "TRI/close moves within x0.9998..x1.005 (services/tri_file.py:19-21 LEAST, MOST)", angle="economist", severity="high")
def tri_steps(ctx: Context) -> None:
    o = q(ctx, """
        t = md.tri("NIFTY 50").set_index("date").value; c = md.index("NIFTY 50").set_index("date").close
        r = (t / c).dropna()
        step = r / r.shift(1)
        gap = pd.Series(pd.to_datetime(r.index), index=r.index).diff().dt.days
        w = step[(gap <= 12) & ((step < 1 - 0.0002) | (step > 1 + 0.005))]
        out = {"n": len(w), "days": few(f"{d} x{x:.5f}" for d, x in w.items()), "of": max(len(step) - 1, 0)}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['of']} TRI steps don't move with the price index: {o['days']}",
          "a value is wrong, rounded, misdated or another index's (tri_file.py:52)")


@data_case("S1-DATA-031", "The dividend yield the TRI implies is plausible", "the TRI's lead over the price index grows 0.8%-2.5% a year "
           "on average over the stored span (services/tri_file.py:14: about 1.3% a year, 1.21x in 2007 to 1.52x in 2026)",
           angle="economist")
def tri_yield(ctx: Context) -> None:
    o = q(ctx, """
        t = md.tri("NIFTY 50").set_index("date").value; c = md.index("NIFTY 50").set_index("date").close
        r = (t / c).dropna()
        yrs = (pd.Timestamp(r.index[-1]) - pd.Timestamp(r.index[0])).days / 365.25 if len(r) > 1 else 0
        out = {"yrs": round(yrs, 1), "yield": round(float((r.iloc[-1] / r.iloc[0]) ** (1 / yrs) - 1), 4) if yrs >= 1 else None}
    """)
    if o["yield"] is None:
        raise Skip(f"the TRI spans {o['yrs']} years: under one")
    check(0.008 <= o["yield"] <= 0.025, f"implied dividend yield {o['yield']:.2%} a year over {o['yrs']} years",
          "a TRI of another index or a scaled series")


@data_case("S1-DATA-032", "The benchmark's long-run returns are plausible", "over the stored span the NIFTY 50 price CAGR is 4%-16% and "
           "the TRI's CAGR exceeds it by 0.8-2.5 points (tri_file.py:14)", angle="economist")
def nifty_cagr(ctx: Context) -> None:
    o = q(ctx, """
        t = md.tri("NIFTY 50").set_index("date").value; c = md.index("NIFTY 50").set_index("date").close
        j = pd.concat([t, c], axis=1, keys=["t", "c"]).dropna()
        yrs = (pd.Timestamp(j.index[-1]) - pd.Timestamp(j.index[0])).days / 365.25 if len(j) > 1 else 0
        g = lambda s: round(float((s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1), 4)
        out = {"yrs": round(yrs, 1), "price": g(j.c) if yrs >= 3 else None, "tri": g(j.t) if yrs >= 3 else None}
    """)
    if o["price"] is None:
        raise Skip(f"{o['yrs']} years stored: under three")
    lead = o["tri"] - o["price"]
    check(0.04 <= o["price"] <= 0.16 and 0.008 <= lead <= 0.025, f"price CAGR {o['price']:.2%}, TRI CAGR {o['tri']:.2%} over {o['yrs']} "
          "years", "a scaled or misdated series")


# Index rows vs constituents: the Nifty 50 moves with the biggest stocks (live buckets from the newest caps, api.py:258-269).
@data_case("S1-DATA-033", "The Nifty 50's daily moves follow its largest stocks", "over the last 250 sessions the NIFTY 50's daily return "
           "correlates >= 0.85 with the equal-weight return of the live LargeCap bucket on the same day, and more than with the day before "
           "(a shifted index or stock date shows as a lag)", angle="market")
def index_vs_constituents(ctx: Context) -> None:
    o = q(ctx, """
        large = md.universe("live").get("LargeCap", [])
        start = back(last, 250)
        p = md.panel("close", large, start, last, adjust="total")
        r = p.pct_change(fill_method=None).mean(axis=1)
        n = md.index("NIFTY 50", start, last).set_index("date").close.pct_change()
        j = pd.concat([n, r], axis=1, keys=["n", "r"]).dropna()
        out = {"n": len(large), "days": len(j), "same": round(float(j.n.corr(j.r)), 3) if len(j) > 20 else None,
               "lag": round(float(j.n.corr(j.r.shift(1))), 3) if len(j) > 20 else None}
    """)
    check(o["n"] >= 30, f"the live LargeCap bucket holds {o['n']} names", "the newest cap snapshot is partial or stale")
    if o["same"] is None:
        raise Skip(f"only {o['days']} sessions with both series")
    check(o["same"] >= 0.85 and o["same"] > o["lag"], f"{o['n']} LargeCap names; correlation same day {o['same']}, "
          f"with the day before {o['lag']} over {o['days']} sessions", "misdated index or stock bars, or a wrong LargeCap list")


# =============================================================================================================== real sessions
CRASHES = (("2008-10-24", -0.14, -0.10, "the 2008 crash, NIFTY 50 about -12%"),
           ("2009-05-18", 0.15, 0.20, "the 2009 election result, two upper circuits and a halt for the day, NIFTY 50 about +17.7%"),
           ("2020-03-23", -0.15, -0.11, "the 2020 lockdown crash, a lower circuit, NIFTY 50 about -13%"))


def _crash(ctx: Context, day: str, low: float, high: float) -> None:
    o = q(ctx, f"""
        if not reaches("{day}"):
            out = {{"skip": "the store does not reach {day}"}}
        else:
            i = md.index("NIFTY 50", back("{day}", 1), "{day}").set_index("date").close
            out = {{"trading": cal.is_trading_day("{day}"), "stocks": stock_counts(since="{day}").get("{day}", 0),
                   "least": cfg["quality"]["minStocksPerDay"],
                   "move": round(float(i.iloc[-1] / i.iloc[0] - 1), 4) if len(i) == 2 and i.index[-1] == "{day}" else None}}
    """)
    check(o["trading"] and o["stocks"] >= o["least"] and o["move"] is not None and low <= o["move"] <= high,
          f"{day}: trading day {o['trading']}, {o['stocks']} stocks, NIFTY 50 move {o['move']}", "backfill the day; a crash day must "
          "never be filtered out as bad data (validate's JUMP is a warning, not a rejection)")


for _n, (_day, _lo, _hi, _why) in enumerate(CRASHES, 34):
    data_case(f"S1-DATA-{_n:03d}", f"{_day} is stored as it happened", f"{_day} ({_why}) is a session with at least minStocksPerDay "
              f"stocks and a NIFTY 50 move of {_lo:+.0%}..{_hi:+.0%} (core/validate.py:5-7 keeps jumps)", angle="market",
              severity="high")(lambda ctx, d=_day, lo=_lo, hi=_hi: _crash(ctx, d, lo, hi))


# Muhurat sessions (NSE circulars): the evening session on Diwali, a holiday or a weekend. nse_site.holidays marks a description
# ending in * "special" (providers/nse_site.py:170-182; its 2020 fixture: 2020-11-14); calendar.py:9-14 adds weekend ones.
MUHURAT = ("2008-10-28", "2009-10-17", "2010-11-05", "2011-10-26", "2012-11-13", "2013-11-03", "2014-10-23", "2015-11-11", "2016-10-30",
           "2017-10-19", "2018-11-07", "2019-10-27", "2020-11-14", "2021-11-04", "2022-10-24", "2023-11-12", "2024-11-01", "2025-10-21")


@data_case("S1-DATA-037", "Every Muhurat session is a session with its stock bars", "each Muhurat day the store spans (2008-2025, NSE's "
           "circulars) is a trading day in the calendar and holds stock bars (nse_site.py:170-182; calendar.py:9-14)", angle="market")
def muhurat(ctx: Context) -> None:
    o = q(ctx, f"""
        days = [d for d in {list(MUHURAT)!r} if reaches(d)]
        c = stock_counts(since=days[0]) if days else {{}}
        out = {{"days": days, "bad": [f"{{d}}: trading {{cal.is_trading_day(d)}}, special {{cal.is_special_day(d)}}, {{c.get(d, 0)}} stocks"
                for d in days if not cal.is_trading_day(d) or c.get(d, 0) == 0]}}
    """)
    if not o["days"]:
        raise Skip("the store reaches no Muhurat session")
    check(not o["bad"], f"{len(o['bad'])} of {len(o['days'])} Muhurat sessions wrong: {o['bad']}", "add a weekend one to "
          "SPECIAL_SESSIONS or check the holiday master's '*'; then backfill it")


@data_case("S1-DATA-038", "Muhurat sessions from 2011 are marked special", "each Muhurat day from 2011 is 'special' in the calendar "
           "(is_special_day): the holiday master's '*' (nse_site.py:181) says its hours differ, which the portfolio's sync keeps open "
           "for (test_calendar.py:25-29)", angle="market", severity="low")
def muhurat_special(ctx: Context) -> None:
    o = q(ctx, f"""
        days = [d for d in {[d for d in MUHURAT if d >= "2011"]!r} if reaches(d)]
        out = {{"days": days, "bad": [d for d in days if not cal.is_special_day(d)]}}
    """)
    if not o["days"]:
        raise Skip("the store reaches no Muhurat session from 2011")
    check(not o["bad"], f"Muhurat days not special: {o['bad']}", "a day stored 'trading' or 'holiday' loses its special hours")


# core/calendar.py:13-14 SPECIAL_SESSIONS (copied: the case checks the store against the code's own list).
SPECIAL = ("2009-10-17", "2010-02-06", "2012-01-07", "2012-03-03", "2012-04-28", "2012-09-08", "2013-05-11", "2014-03-22", "2015-02-28",
           "2020-02-01", "2024-01-20", "2024-03-02", "2024-05-18", "2025-02-01", "2025-10-21", "2026-02-01")


@data_case("S1-DATA-039", "Every weekend and Budget special session holds its bars", "each SPECIAL_SESSIONS day the store spans "
           "(core/calendar.py:13-14) is a trading day with stock bars and a NIFTY 50 bar (reference.py:42-49: a backfill adds them and "
           "fetches their prices)", angle="market")
def special_sessions(ctx: Context) -> None:
    o = q(ctx, f"""
        days = [d for d in {list(SPECIAL)!r} if reaches(d)]
        c = stock_counts(since=days[0]) if days else {{}}
        idx = set(md.index("NIFTY 50").date)
        out = {{"days": days, "bad": [f"{{d}}: trading {{cal.is_trading_day(d)}}, {{c.get(d, 0)}} stocks, index {{d in idx}}" for d in days
                if not cal.is_trading_day(d) or c.get(d, 0) == 0 or d not in idx]}}
    """)
    if not o["days"]:
        raise Skip("the store reaches no special session")
    check(not o["bad"], f"{len(o['bad'])} of {len(o['days'])} special sessions wrong: {o['bad']}", "backfill --from DAY --to DAY")


# Fixed NSE holidays every year: Republic Day 26 Jan, Independence Day 15 Aug, Gandhi Jayanti 2 Oct, Christmas 25 Dec.
@data_case("S1-DATA-040", "The fixed national holidays hold no bars", "26 Jan, 15 Aug, 2 Oct and 25 Dec on a weekday are not sessions "
           "in the calendar and hold no stock bars, every stored year", angle="market")
def fixed_holidays(ctx: Context) -> None:
    o = q(ctx, """
        c = stock_counts()
        bad = []
        for y in years():
            for mmdd in ("01-26", "08-15", "10-02", "12-25"):
                d = f"{y}-{mmdd}"
                if reaches(d) and date.fromisoformat(d).weekday() < 5 and (cal.is_trading_day(d) or c.get(d, 0)):
                    bad.append(f"{d}: session {cal.is_trading_day(d)}, {c.get(d, 0)} stocks")
        out = {"bad": bad}
    """)
    check(not o["bad"], o["bad"], "the calendar lacks the holiday (before 2011 it is inferred from the files, reference.py:55-74)")


@data_case("S1-DATA-041", "Each year has a plausible number of holidays", "every full stored year has 8-22 weekday non-sessions "
           "(NSE closes on 12-17 weekdays a year; before 2011 they are inferred from the files, reference.py:52-74)", angle="market")
def holidays_per_year(ctx: Context) -> None:
    o = q(ctx, """
        res = {}
        for y in years():
            if f"{y}-01-01" < first_stock_day() or f"{y}-12-31" > last:
                continue
            d0 = date(y, 1, 1)
            res[y] = sum(1 for k in range(366 if y % 4 == 0 else 365) if (d := d0 + timedelta(k)).weekday() < 5 and not cal.is_trading_day(d))
        out = {"years": res}
    """)
    if not o["years"]:
        raise Skip("the store holds no full calendar year")
    bad = {y: n for y, n in o["years"].items() if not 8 <= n <= 22}
    check(not bad, f"weekday non-sessions by year out of 8..22: {bad}", "a missing or extra holiday list for that year")


@data_case("S1-DATA-042", "The calendar knows the rest of this year", "the stored calendar holds at least one holiday after the newest "
           "session in its year, unless it is December (NSE publishes the year's list ahead, api.py:113-115)", angle="support",
           severity="low")
def calendar_ahead(ctx: Context) -> None:
    o = q(ctx, "out = {'last': last, 'ahead': sorted(d for d in cal.holidays if d > last and d[:4] == last[:4])}")
    if o["last"][5:] >= "12-01":
        raise Skip("December: the year may have no holiday left")
    check(o["ahead"], f"no holiday stored after {o['last']} this year", "the update's calendar step fetches the year once a day")


# =============================================================================================================== corporate actions
# core/adjust.py:91-94: a dividend needs a raw close above it on the row before its ex-date, else factors() raises (every total read of
# that stock fails); api.py:6-7 "total" reads.
@data_case("S1-DATA-043", "No dividend is as large as the price before it", "every stored dividend is below the raw close of the session "
           "before its ex-date (core/adjust.py:91-94: else every total-return read of the stock raises)", severity="high")
def dividend_vs_price(ctx: Context) -> None:
    o = q(ctx, """
        a = md.actions(None)
        d = a[a.kind == "dividend"]
        closes = md.panel("close", sorted(set(d.symbol)), adjust="raw") if len(d) else pd.DataFrame()
        bad, big = [], []
        for s, ex, amt in d[["symbol", "ex_date", "amount"]].itertuples(index=False):
            if s not in closes.columns:
                continue
            col = closes[s].dropna()
            k = int(np.searchsorted(col.index.to_numpy(), ex)) - 1
            if k < 0:
                continue
            c = float(col.iloc[k])
            if amt >= c:
                bad.append(f"{s} {ex}")
            elif amt >= 0.25 * c:
                big.append(f"{s} {ex} ({amt / c:.0%})")
        out = {"bad": few(bad), "n": len(bad), "big": few(big), "m": len(big), "divs": len(d)}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['divs']} dividends at or above the close before them: {o['bad']}; {o['m']} at 25% or more: "
          f"{o['big']}", "a dividend in paise read as rupees, or on the wrong share basis; fix with add-action")


@data_case("S1-DATA-044", "The whole store reads total-return adjusted", "panel('close', None, adjust='total') over every stored stock "
           "and day returns without an error, within 2 minutes (api.py:177-208; core/adjust.py:91-94)", angle="performance",
           severity="high")
def total_read(ctx: Context) -> None:
    o = q(ctx, """
        import time
        t = time.perf_counter()
        try:
            p = md.panel("close", None, adjust="total")
            out = {"ok": True, "shape": list(p.shape), "s": round(time.perf_counter() - t, 1)}
        except ValueError as e:
            out = {"ok": False, "err": str(e)[:300]}
    """)
    check(o["ok"], f"the total-return read failed: {o.get('err')}", "the action it names can't be right")
    check(o["s"] <= 120, f"panel of {o['shape']} took {o['s']} s", "test_api's full-load test allows 10 s for 8.6 million rows", "low")


@data_case("S1-DATA-045", "Split and bonus ratios are possible", "every split's ratio is within 1/1000..1000, every bonus's within 1..100, "
           "every measured demerger's within 1..100 (services/owner.py:19-20 MOST; a bonus only adds shares)")
def ratios_possible(ctx: Context) -> None:
    o = q(ctx, """
        a = md.actions(None)
        r = a.ratio.astype(float)
        bad = a[((a.kind == "split") & ~((r >= 1 / 1000) & (r <= 1000))) | ((a.kind == "bonus") & ~((r > 1) & (r <= 100)))
                | ((a.kind == "demerger") & r.notna() & ~((r > 1) & (r <= 100)))]
        out = {"bad": few(f"{s} {d} {k} x{x:g}" for s, d, k, x in bad[["symbol", "ex_date", "kind", "ratio"]].itertuples(index=False)),
               "kinds": a.kind.value_counts().to_dict()}
    """)
    check(not o["bad"], f"{o['bad']} (actions by kind {o['kinds']})", "re-measure with recheck-actions; fix with add-action")


@data_case("S1-DATA-046", "Every corporate action falls on one of its stock's sessions", "each action's ex-date is a trading day, after the "
           "stock's first bar and not after its last (an ex-date off a session or outside the bars adjusts nothing, core/adjust.py:7)")
def actions_on_sessions(ctx: Context) -> None:
    o = q(ctx, """
        a = md.actions(None); i = md.instruments("equity").set_index("symbol")
        off = a[[not cal.is_trading_day(d) for d in a.ex_date]]
        f, l = a.symbol.map(i.first_bar), a.symbol.map(i.last_bar)
        outside = a[(a.ex_date <= f) | (a.ex_date > l)]
        row = lambda df: few(f"{s} {d} {k}" for s, d, k in df[["symbol", "ex_date", "kind"]].itertuples(index=False))
        out = {"off": row(off), "n": len(off), "outside": row(outside), "m": len(outside), "all": len(a)}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['all']} actions dated on a closed day: {o['off']}", "a source's ex-date a day off "
          "(adjust.confirm's MATCH_DAYS); the factor then lands a session late")
    check(o["m"] == 0, f"{o['m']} actions on or before the first bar or after the last (they adjust nothing): {o['outside']}",
          "harmless for prices; a dividend there still shows in actions() for the backtest's cash", "low")


# A split the stored actions miss shows in the split-adjusted closes as a one-day move by a usual factor (core/adjust.py:28 NICE_RATIOS)
# with the volume moving the other way; marketdata ADR 0007 stores a price-only split only when a source or the news confirms it.
NICE = (1.5, 5 / 3, 1.75, 2, 2.5, 3, 4, 5, 6, 8, 10, 20, 50, 100)
_JUMPS = f'''
NICE = np.array({list(NICE)!r})
def jumps(since=None):
    """(symbol, day, factor, volume factor) where the split-adjusted close moved by a usual split factor (within 3%) in one session and
    the median volume of the 10 sessions from it over the 10 before moved the other way by at least half that factor."""
    hits = []
    for y, p in panels(["close", "volume"], adjust="splits", since=since):
        c, v = p["close"], p["volume"]
        with np.errstate(invalid="ignore", divide="ignore"):
            r = (c.shift(1) / c).to_numpy()
            vb = v.rolling(10, min_periods=5).median().to_numpy()
            va = v[::-1].rolling(10, min_periods=5).median()[::-1].to_numpy()
            big = np.isfinite(r) & ((r >= 1.45) | (r <= 1 / 1.45))
        for i, j in zip(*np.nonzero(big)):
            k = r[i, j] if r[i, j] >= 1 else 1 / r[i, j]
            near = NICE[np.argmin(np.abs(NICE / k - 1))]
            if abs(near / k - 1) <= 0.03 and i >= 1 and np.isfinite(vb[i - 1, j]) and vb[i - 1, j] > 0:
                vk = va[i, j] / vb[i - 1, j]
                if (r[i, j] >= 1 and vk >= near / 2) or (r[i, j] < 1 and vk <= 2 / near):
                    hits.append((c.columns[j], c.index[i], round(float(r[i, j]), 3), round(float(vk), 2)))
    return hits
'''


@data_case("S1-DATA-047", "No split or bonus of the last year is missing from the actions", "no stock's split-adjusted close moved by a "
           "usual split factor (core/adjust.py:28) in one of the last 250 sessions with its volume scaled the other way "
           "(an unrecorded split reads as a crash to every stop; marketdata ADR 0007)", angle="market", severity="high")
def missed_splits_recent(ctx: Context) -> None:
    o = q(ctx, extra=_JUMPS, body="""
        h = jumps(since=back(last, 250))
        out = {"n": len(h), "hits": few(f"{s} {d} x{k} volume x{v}" for s, d, k, v in h)}
    """)
    check(o["n"] == 0, f"{o['n']} likely unrecorded splits or bonuses (a move below x1 is a reverse split, or a stored action "
          f"the prices do not show, S1-DATA-049): {o['hits']}", "python -m marketdata recheck-actions, then "
          "add-action SYMBOL DAY split|bonus RATIO --confirm for each real one")


@data_case("S1-DATA-048", "No split or bonus in the whole history is missing from the actions", "as S1-DATA-047, over every stored "
           "year (the backtest's in-sample prices)", angle="economist", severity="high")
def missed_splits_all(ctx: Context) -> None:
    o = q(ctx, extra=_JUMPS, body="""
        h = jumps()
        by = pd.Series([d[:4] for _, d, _, _ in h]).value_counts().sort_index().to_dict() if h else {}
        out = {"n": len(h), "by_year": by, "hits": few(f"{s} {d} x{k} volume x{v}" for s, d, k, v in h)}
    """, timeout=1200)
    check(o["n"] == 0, f"{o['n']} likely unrecorded splits or bonuses (by year {o['by_year']}): {o['hits']}",
          "recheck-actions; add-action --confirm the real ones")


@data_case("S1-DATA-049", "Every stored split or bonus shows in the prices", "on each stored split, bonus or demerger's ex-date the "
           "split-adjusted close moves less than x1.4 either way (a stored action the prices don't show makes a fake jump; "
           "services/owner.py:21 FARTHEST)", severity="high")
def actions_show(ctx: Context) -> None:
    o = q(ctx, """
        a = md.actions(None)
        a = a[a.kind.isin(["split", "bonus", "demerger"])]
        closes = md.panel("close", sorted(set(a.symbol)), adjust="splits") if len(a) else pd.DataFrame()
        bad = []
        for s, ex in sorted(set(zip(a.symbol, a.ex_date))):
            if s not in closes.columns:
                continue
            col = closes[s].dropna()
            k = int(np.searchsorted(col.index.to_numpy(), ex))
            if 1 <= k < len(col):
                r = float(col.iloc[k - 1] / col.iloc[k])
                if r >= 1.4 or r <= 1 / 1.4:
                    bad.append(f"{s} {ex} x{r:.2f}")
        out = {"n": len(bad), "of": len(set(zip(a.symbol, a.ex_date))), "bad": few(bad)}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['of']} stored split/bonus/demerger days still jump after adjusting: {o['bad']}",
          "a doubled action, a wrong ratio or a wrong date: recheck-actions finds doubled and crashed ones")


@data_case("S1-DATA-050", "No event is stored twice under two dates", "no stock has two splits or bonuses with the same ratio within 10 "
           "sessions (services/actions.py twins: one event dated twice adjusts twice)", severity="high")
def twins(ctx: Context) -> None:
    o = q(ctx, """
        a = md.actions(None)
        a = a[a.kind.isin(["split", "bonus"])].sort_values(["symbol", "ex_date"])
        bad = []
        for s, g in a.groupby("symbol"):
            rows = list(g[["ex_date", "kind", "ratio"]].itertuples(index=False))
            for x, y in zip(rows, rows[1:]):
                if x.ex_date != y.ex_date and abs(x.ratio / y.ratio - 1) < 0.01 and back(y.ex_date, 10) <= x.ex_date:
                    bad.append(f"{s} {x.ex_date} {x.kind} and {y.ex_date} {y.kind} x{y.ratio:g}")
        out = {"bad": bad}
    """)
    check(not o["bad"], f"{len(o['bad'])} pair(s): {o['bad'][:10]}", "python -m marketdata recheck-actions drops the doubled one")


@data_case("S1-DATA-051", "Dividends are numbers a share can pay", "every dividend amount is finite and > 0, and no stock has two "
           "dividends on one ex-date (the store keys an action by instrument, ex_date, kind)", severity="low")
def dividends_sane(ctx: Context) -> None:
    o = q(ctx, """
        a = md.actions(None); d = a[a.kind == "dividend"]
        amt = d.amount.astype(float)
        bad = d[~np.isfinite(amt) | (amt <= 0)]
        dup = d[d.duplicated(["symbol", "ex_date"], keep=False)]
        row = lambda df: few(f"{s} {x}" for s, x in df[["symbol", "ex_date"]].itertuples(index=False))
        out = {"bad": row(bad), "dup": row(dup), "n": len(d)}
    """)
    check(not o["bad"] and not o["dup"], f"of {o['n']} dividends: not a positive number {o['bad']}; twice on a day {o['dup']}")


@data_case("S1-DATA-052", "Each year has a plausible number of dividends", "every full stored year from 2009 has at least 300 dividends "
           "(NSE's listed companies pay well over a thousand a year; a thin year means a source covered it in part)", angle="economist")
def dividends_per_year(ctx: Context) -> None:
    o = q(ctx, """
        a = md.actions(None); d = a[a.kind == "dividend"]
        by = d.ex_date.str[:4].value_counts().to_dict()
        out = {"by": {y: int(by.get(str(y), 0)) for y in years() if y >= 2009 and f"{y}-01-01" >= first_stock_day() and f"{y}-12-31" <= last}}
    """)
    if not o["by"]:
        raise Skip("the store holds no full year from 2009")
    thin = {y: n for y, n in o["by"].items() if n < 300}
    check(not thin, f"dividends by year below 300: {thin} (all: {o['by']})", "backfill the corporate actions of those years")


# =============================================================================================================== symbols and survivorship
# Renames NSE published (its symbol-change file): an older symbol leads to the newer and keeps one history (api.py:26-27).
RENAMES = (("TATAGLOBAL", "TATACONSUM", "2020"), ("CADILAHC", "ZYDUSLIFE", "2022"), ("LTI", "LTIM", "2022"), ("ADANITRANS", "ADANIENSOL", "2023"),
           ("IBULHSGFIN", "SAMMAANCAP", "2024"), ("ZOMATO", "ETERNAL", "2025"))


@data_case("S1-DATA-053", "A renamed stock keeps one history under its newest name", "for each NSE rename the store spans, bars([old]) "
           "comes back under the new name and its history starts before the rename's year (api.py:26-27, read/view.py:42-55)",
           angle="market", severity="high")
def renames(ctx: Context) -> None:
    o = q(ctx, f"""
        res = []
        names = set(md.instruments("equity").symbol)
        for old, new, year in {list(RENAMES)!r}:
            if not reaches(f"{{int(year) - 1}}-01-01") or new not in names:
                continue
            b = md.bars([old], adjust="raw")
            got, first = sorted(set(b.symbol)), (b.date.min() if len(b) else None)
            res.append((old, new, got == [new] and first is not None and first < f"{{year}}-01-01", got, first))
        out = {{"checked": len(res), "bad": [f"{{a}} -> {{n}}: named {{g}}, first bar {{f}}" for a, n, ok, g, f in res if not ok]}}
    """)
    if not o["checked"]:
        raise Skip("the store holds none of the renamed stocks")
    check(not o["bad"], f"{len(o['bad'])} of {o['checked']} renames broken: {o['bad']}", "the symbol-change file or symbolMap lacks "
          "the link: add it to the map (config symbolMap) and backfill")


@data_case("S1-DATA-054", "A view before a rename names the stock as it was then", "as_of(the year before each rename).instruments() "
           "holds the old symbol and not the new (api.py:1-4: each instrument is named by the symbol it held on the view's day)",
           angle="economist")
def renames_as_of(ctx: Context) -> None:
    o = q(ctx, f"""
        res = []
        names = set(md.instruments("equity").symbol)
        for old, new, year in {list(RENAMES)!r}:
            day = f"{{int(year) - 1}}-06-30"
            if not reaches(day) or new not in names:
                continue
            then = set(md.as_of(day).instruments("equity").symbol)
            res.append((old, new, old in then and new not in then))
        out = {{"checked": len(res), "bad": [f"{{a}}/{{n}}" for a, n, ok in res if not ok]}}
    """)
    if not o["checked"]:
        raise Skip("the store reaches none of the renames' earlier years")
    check(not o["bad"], f"views a year before the rename name these wrongly: {o['bad']}", "a look-ahead in names: a backtest of that "
          "year would see the later symbol")


# Mergers: the companies stay in the history (survivorship). HDFC merged into HDFCBANK (July 2023), MINDTREE into LTI (November 2022),
# GRUH into BANDHANBNK (October 2019).
GONE = (("HDFC", "2023"), ("MINDTREE", "2022"), ("GRUH", "2019"))


@data_case("S1-DATA-055", "Merged companies stay in the history", "HDFC, MINDTREE and GRUH (merged away) are instruments with their last "
           "bar in the year they went and not active now (read/view.py:2-4: an instrument exists from its first bar; survivorship)",
           angle="economist", severity="high")
def gone_kept(ctx: Context) -> None:
    o = q(ctx, f"""
        i = md.instruments("equity").set_index("symbol")
        res, checked = [], 0
        for s, year in {list(GONE)!r}:
            if not reaches(f"{{int(year) - 1}}-01-01"):
                continue
            checked += 1
            if s not in i.index:
                res.append(f"{{s}}: not in the store")
            elif not (str(i.last_bar[s])[:4] == year and not bool(i.active[s])):
                res.append(f"{{s}}: last bar {{i.last_bar[s]}}, active {{bool(i.active[s])}}")
        out = {{"bad": res, "checked": checked}}
    """)
    if not o["checked"]:
        raise Skip("the store does not reach those years")
    check(not o["bad"], o["bad"], "a merged company's history lost: survivorship bias in every backtest")


@data_case("S1-DATA-056", "The history holds hundreds of dead companies", "at least 300 stock instruments have no bar in the last 250 "
           "sessions (NSE has delisted, merged or suspended far more since 2007; read/view.py:2-4)", angle="economist", severity="high")
def dead_count(ctx: Context) -> None:
    o = q(ctx, """
        i = md.instruments("equity")
        out = {"dead": int((i.last_bar < back(last, 250)).sum()), "all": len(i), "first": first_stock_day()}
    """)
    if o["first"] > "2015-01-01":
        raise Skip(f"the store starts {o['first']}: too short to judge")
    check(o["dead"] >= 300, f"{o['dead']} of {o['all']} instruments ended over a year ago", "the history was filled from today's list: "
          "backfill by day from the day files (whole market), not by today's symbols")


@data_case("S1-DATA-057", "A 2010 view's stocks include many now gone", "of the stocks active on 2010-12-31, at least 15% have no bar in "
           "the last 250 sessions under the name they hold now (survivorship: a view sees the market as it was)", angle="economist")
def dead_in_2010(ctx: Context) -> None:
    o = q(ctx, """
        if not reaches("2010-12-31"):
            out = {"skip": "the store does not reach 2010"}
        else:
            then = md.as_of("2010-12-31").instruments("equity")
            then = then[then.active.astype(bool)]
            p = md.panel("close", then.symbol.tolist(), back(last, 250), last, adjust="raw")  # older symbols come back under today's names
            alive = int(p.notna().any().sum())
            out = {"n": len(then), "dead_share": round(1 - alive / max(len(then), 1), 3)}
    """, timeout=1200)
    check(o["dead_share"] >= 0.15, f"of {o['n']} stocks active on 2010-12-31, {o['dead_share']:.0%} have no bar in the last year",
          "too few: the dead companies are missing from the history")


# PIT universe (api.py:257-283): the backtest's ranking by traded value, with backtest/config/backtest.json's "universe" window.
PIT = {"sizes": {"LargeCap": 50, "MidCap": 50, "SmallCap": 50}, "rankWindow": 120, "rankMinObs": 60, "excludePattern": "-RE\\d*$"}


@data_case("S1-DATA-058", "The point-in-time universe is full and holds only names alive then", "universe('pit') as of each year-end from "
           "2009 fills every bucket and each member has a bar within the 10 sessions before the day (core/universe.py: dead names are "
           "ranked while alive)", angle="economist", severity="high")
def pit_alive(ctx: Context) -> None:
    o = q(ctx, f"""
        rules = {PIT!r}
        bad, checked = [], 0
        for y in years():
            d = f"{{y}}-12-31"
            if y < 2009 or d > last or f"{{y}}-06-30" < first_stock_day():
                continue
            v = md.as_of(d)
            u = v.universe("pit", rules)
            checked += 1
            short = {{b: len(s) for b, s in u.items() if len(s) < rules["sizes"][b]}}
            lb = v.instruments("equity").set_index("symbol").last_bar
            stale = [s for m in u.values() for s in m if s not in lb.index or not isinstance(lb[s], str) or lb[s] < back(v.date, 10)]
            if short or stale:
                bad.append(f"{{d}}: short {{short}}, stale {{few(stale, 5)}}")
        out = {{"bad": bad, "checked": checked}}
    """, timeout=1500)
    if not o["checked"]:
        raise Skip("the store reaches no year-end from 2009")
    check(not o["bad"], f"{len(o['bad'])} of {o['checked']} year-ends: {o['bad'][:6]}", "a bucket short of names or a dead name ranked")


@data_case("S1-DATA-059", "No fund is in the point-in-time universe", "NIFTYBEES, GOLDBEES, LIQUIDBEES and BANKBEES are in no PIT "
           "bucket on the newest session (test_market_events.py:200-212, D21: funds are not stocks)", angle="market")
def pit_no_funds(ctx: Context) -> None:
    o = q(ctx, f"""
        u = md.universe("pit", {PIT!r})
        out = {{"funds": sorted({{s for m in u.values() for s in m}} & set({list(FUNDS)!r}))}}
    """, timeout=1500)
    check(not o["funds"], f"funds ranked as stocks: {o['funds']}", "their ISIN must start INF (core/universe.py FUND_ISIN)")


@data_case("S1-DATA-060", "The live cap buckets are full, apart and of live stocks", "universe('live') on the newest session fills each "
           "bucket to its topN, no name is in two buckets, and each is active (config.json liveBuckets; api.py:258-269)", angle="market")
def live_buckets(ctx: Context) -> None:
    o = q(ctx, """
        u = md.universe("live")
        want = {b["name"]: b["topN"] for b in cfg["liveBuckets"]["capBuckets"]}
        i = md.instruments("equity").set_index("symbol")
        names = [s for m in u.values() for s in m]
        out = {"sizes": {b: len(s) for b, s in u.items()}, "want": want, "twice": sorted({s for s in names if names.count(s) > 1}),
               "inactive": few(s for s in names if s not in i.index or not bool(i.active[s]))}
    """)
    short = {b: n for b, n in o["sizes"].items() if n < o["want"].get(b, 0)}
    check(not short and not o["twice"] and not o["inactive"], f"short {short}, in two buckets {o['twice']}, inactive {o['inactive']}",
          "the newest cap snapshot is partial or stale")


@data_case("S1-DATA-061", "India's largest companies are LargeCap", "RELIANCE, HDFCBANK, TCS, INFY, ICICIBANK and BHARTIARTL (each worth "
           "far more than the LargeCap floor, config.json liveBuckets) are in the live LargeCap bucket", angle="market")
def giants_large(ctx: Context) -> None:
    o = q(ctx, "u = md.universe('live'); out = {'missing': sorted({'RELIANCE', 'HDFCBANK', 'TCS', 'INFY', 'ICICIBANK', 'BHARTIARTL'} "
               "- set(u.get('LargeCap', [])))}")
    check(not o["missing"], f"not in LargeCap: {o['missing']}", "market caps in another unit, or the snapshot lacks them")


@data_case("S1-DATA-062", "No fund is in the live cap buckets", "NIFTYBEES, GOLDBEES, LIQUIDBEES and BANKBEES are in no live bucket "
           "(a cap bucket holds companies; the Engine buys from it)", angle="market")
def live_no_funds(ctx: Context) -> None:
    o = q(ctx, f"u = md.universe('live'); out = {{'funds': sorted({{s for m in u.values() for s in m}} & set({list(FUNDS)!r}))}}")
    check(not o["funds"], f"funds in the live buckets: {o['funds']}", "leave funds out of the cap buckets (FUND_ISIN)")


# =============================================================================================================== surveillance
@data_case("S1-DATA-063", "Every surveillance list is stored for the newest session", "surveillance() holds ASM, GSM, T2T and BAND rows "
           "dated the newest stock session (nse_site.py:41-46; the Engine's surveillance stage waits for them, CLAUDE.md Gotchas)",
           angle="market", severity="high")
def surv_present(ctx: Context) -> None:
    o = q(ctx, """
        s = md.surveillance()
        out = {"last": last, "by": {l: max(g.date) for l, g in s.groupby("list")}, "n": s.list.value_counts().to_dict()}
    """)
    bad = {lst: o["by"].get(lst) for lst in ("ASM", "GSM", "T2T", "BAND") if o["by"].get(lst) != o["last"]}
    check(not bad, f"newest session {o['last']}; lists dated otherwise or missing: {bad} (rows {o['n']})",
          "buys are blocked as NO_SURVEILLANCE_DATA until they are stored")


@data_case("S1-DATA-064", "Surveillance stages are readable", "ASM stages are 1-4, GSM 1-6 (stage '0' is an unreadable one kept, "
           "nse_site.py:425-430), T2T is BE or BZ, BAND one of 2, 5, 10, 20 percent (NSE's price bands)", angle="market")
def surv_stages(ctx: Context) -> None:
    o = q(ctx, """
        s = md.surveillance(); s = s[s.date == s.date.max()]
        ok = {"ASM": {"1", "2", "3", "4"}, "GSM": {str(k) for k in range(1, 7)}, "T2T": {"BE", "BZ"}, "BAND": {"2", "5", "10", "20"}}
        out = {"bad": {l: few(sorted(f"{a}:{b}" for a, b in zip(g.symbol, g.stage) if b not in ok.get(l, set())))
                       for l, g in s.groupby("list") if not set(g.stage) <= ok.get(l, set())}}
    """)
    check(not o["bad"], o["bad"], "a stage '0' reaches the risk rules as stage 0; a band of another size is a new NSE band")


@data_case("S1-DATA-065", "Today's surveillance names are live stocks", "every symbol on the newest lists has a bar in the last 5 sessions "
           "(api.py:285-291 names each by the instruments of the view)", angle="market", severity="low")
def surv_live(ctx: Context) -> None:
    o = q(ctx, """
        s = md.surveillance(); s = s[s.date == s.date.max()]
        lb = md.instruments("equity").set_index("symbol").last_bar
        stale = [f"{l}:{x}" for l, x in zip(s.list, s.symbol) if x not in lb.index or not isinstance(lb[x], str) or lb[x] < back(last, 5)]
        out = {"n": len(stale), "few": few(stale), "rows": len(s)}
    """)
    check(o["n"] == 0, f"{o['n']} of {o['rows']} listed names have no recent bar: {o['few']}", "a suspended stock on a list is "
          "possible (GSM stage 6); many means a symbol mismatch")


@data_case("S1-DATA-066", "Surveillance history covers the recent sessions", "for each of the last 20 sessions a view of that day has "
           "lists dated that day; only the days status().gaps names may lack them (reference.py:121-147)", angle="support",
           severity="low")
def surv_history(ctx: Context) -> None:
    o = q(ctx, """
        days = cal.sessions_between(back(last, 20), last)
        miss = [d for d in days if d not in set(md.as_of(d).surveillance().date)]
        out = {"miss": miss, "gaps": md.status().gaps}
    """)
    unexplained = [d for d in o["miss"] if not any(d in g for g in o["gaps"])]
    check(not unexplained, f"sessions without their own lists: {o['miss']} (gaps logged: {o['gaps']})", "a list missed without an issue")


# The price band caps a stock's move from its previous close (NSE's circuit filter); BAND rows give each band (nse_site.py:45).
@data_case("S1-DATA-067", "No banded stock moved past its band on the newest session", "for stocks on the newest BAND list with a raw bar "
           "on the newest and the previous session and no action that day, |close / previous close - 1| <= band + 0.5 point for at "
           "least 99% of them (the band is the day's circuit limit)", angle="market")
def band_moves(ctx: Context) -> None:
    o = q(ctx, """
        s = md.surveillance(); b = s[(s.list == "BAND") & (s.date == s.date.max())]
        band = dict(zip(b.symbol, b.stage.astype(float)))
        p = md.panel("close", list(band), back(last, 1), last, adjust="raw")
        acts = set(md.actions(None, last, last).symbol)
        if len(p) < 2:
            out = {"n": 0, "of": 0, "few": []}
        else:
            r = (p.iloc[-1] / p.iloc[-2] - 1).abs().dropna()
            over = [f"{x} {v:.1%} > {band[x]:g}%" for x, v in r.items() if x not in acts and v > band[x] / 100 + 0.005]
            out = {"n": len(over), "of": len(r), "few": few(over)}
    """)
    if not o["of"]:
        raise Skip("no banded stock has bars on the two newest sessions")
    check(o["n"] <= 0.01 * o["of"], f"{o['n']} of {o['of']} banded stocks moved past their band: {o['few']}",
          "a misdated band list (tomorrow's) or a split the actions lack")


# =============================================================================================================== cross-section and look-ahead
@data_case("S1-DATA-068", "No day moves the whole market by an impossible amount", "the median split-adjusted daily return across stocks is "
           "within -15%..+15% every session (NSE halts the market at a 20% index move; the worst day since 2007 is under 18%, "
           "tri_file.py:12)", angle="market", severity="high")
def market_day(ctx: Context) -> None:
    o = q(ctx, """
        bad, prev = [], None
        for y, p in panels(["close"], adjust="splits"):
            c = p["close"] if prev is None else pd.concat([prev, p["close"]])
            m = (c / c.shift(1) - 1).median(axis=1, skipna=True)
            m = m.iloc[1:] if prev is not None else m
            bad += [f"{d} {v:+.1%}" for d, v in m.items() if np.isfinite(v) and abs(v) > 0.15]
            prev = p["close"].iloc[[-1]]
        out = {"bad": bad}
    """, timeout=1200)
    check(not o["bad"], f"{len(o['bad'])} sessions with an impossible median move: {o['bad'][:10]}", "a day file of another day or "
          "another unit stored for that session")


@data_case("S1-DATA-069", "Few stocks move more than 50% in a session", "on no session do more than 1% of the stocks with a bar move more "
           "than 50% split-adjusted (a mass of jumps is a scaled day, not news)")
def mass_jumps(ctx: Context) -> None:
    o = q(ctx, """
        bad = []
        for y, p in panels(["close"], adjust="splits"):
            c = p["close"]
            r = (c / c.shift(1) - 1).abs()
            share = (r > 0.5).sum(axis=1) / r.notna().sum(axis=1).replace(0, np.nan)
            bad += [f"{d} {v:.1%}" for d, v in share.items() if np.isfinite(v) and v > 0.01]
        out = {"bad": bad}
    """, timeout=1200)
    check(not o["bad"], f"{len(o['bad'])} sessions: {o['bad'][:10]}", "a whole day stored in another unit or for another day")


@data_case("S1-DATA-070", "Actions of the last two years were known within days of their ex-date", "each split, bonus or demerger "
           "with an ex-date in the last 500 sessions is visible to a view of its month's last session, when that is 5 or more sessions "
           "after the ex-date (api.py:236-241: a view sees an action first seen on or before its day; one learnt later makes the "
           "backtest's in-sample prices fall on the ex-date)", angle="economist")
def actions_known_in_time(ctx: Context) -> None:
    o = q(ctx, """
        start = back(last, 500)
        a = md.actions(None, start, last)
        a = a[a.kind.isin(["split", "bonus", "demerger"])]
        days = sorted({d for d in cal.sessions_between(start, last) if ahead(d, 1)[:7] != d[:7]})  # each month's last session
        late, checked = set(), set()
        for d in days:
            due = a[(a.ex_date <= back(d, 5)) & (a.ex_date > back(d, 30))]
            if due.empty:
                continue
            v = md.as_of(d).actions(None, start, d)
            seen = set(zip(v.symbol, v.ex_date, v.kind))
            days_seen = set(zip(v.ex_date, v.kind))  # a stock renamed since is named otherwise in the view: its day and kind still show
            for s, ex, k in due[["symbol", "ex_date", "kind"]].itertuples(index=False):
                checked.add((s, ex, k))
                if (s, ex, k) not in seen and (ex, k) not in days_seen:
                    late.add(f"{s} {ex} {k}")
        out = {"late": few(sorted(late)), "n": len(late), "of": len(checked)}
    """, timeout=1200)
    check(o["n"] == 0, f"{o['n']} of {o['of']} actions were not known by their month's end: {o['late']}",
          "a backtest view in between saw an unadjusted jump; the update's corporate-actions step must run daily")


@data_case("S1-DATA-071", "A view never sees a later bar", "as_of(a day 100 sessions back).bars and panel for 20 stocks spread over the "
           "market hold no row after that day (api.py:1-4)", angle="architect", severity="high")
def no_future_rows(ctx: Context) -> None:
    o = q(ctx, """
        d = back(last, 100)
        v = md.as_of(d)
        names = v.instruments("equity").symbol.tolist()
        pick = names[:: max(len(names) // 20, 1)][:20]
        b = v.bars(pick, adjust="total")
        p = v.panel("close", pick)
        out = {"day": d, "bars": b.date.max() if len(b) else "", "panel": p.index.max() if len(p) else "", "n": len(pick)}
    """)
    check(o["bars"] <= o["day"] and o["panel"] <= o["day"], f"view of {o['day']}: newest bar {o['bars']}, panel row {o['panel']} "
          f"({o['n']} stocks)", "look-ahead in the read API's cut")


# =============================================================================================================== the store's place and speed
# CLAUDE.md Market data: MARKETDATA_HOME must be outside OneDrive and outside the repo (the store refuses a home inside the repo only).
@data_case("S1-DATA-072", "The store's home is outside OneDrive and the repository", "MARKETDATA_HOME resolves outside the repository "
           "and its path has no OneDrive folder (CLAUDE.md Market data)", angle="security", severity="high")
def home_place(ctx: Context) -> None:
    home = ctx.real("MARKETDATA_HOME").resolve()
    inside = ctx.repo == home or ctx.repo in home.parents
    check(not inside and "onedrive" not in str(home).lower(), f"MARKETDATA_HOME is {home}", "move the store and set MARKETDATA_HOME; "
          "the code refuses only a home inside the repository, not one in OneDrive")


@data_case("S1-DATA-073", "The store's folder holds no secrets file", "no credentials.env or other .env file lies in MARKETDATA_HOME "
           "(secrets come from the environment or MARKETDATA_CREDENTIALS, CLAUDE.md Market data)", angle="security")
def no_secret_in_home(ctx: Context) -> None:
    home = ctx.real("MARKETDATA_HOME")
    if not home.is_dir():
        raise Skip(f"{home} is not a folder")
    found = sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file() and p.name.lower().endswith(".env"))
    check(not found, f"secret files in the store's folder: {found}", "keep credentials outside the data folder that backups copy")


@data_case("S1-DATA-074", "The evening's whole-market reads are quick", "status(), universe('live') and one session's bars(None) each "
           "finish within 15 s on Beast (the Engine reads them every evening)", angle="performance", severity="low")
def quick_reads(ctx: Context) -> None:
    o = q(ctx, """
        import time
        for name, f in (("status", lambda: md.status()), ("live", lambda: md.universe("live")), ("day", lambda: md.bars(None, last, last))):
            s = time.perf_counter(); f(); out[name] = round(time.perf_counter() - s, 2)
    """)
    slow = {k: v for k, v in o.items() if v > 15}
    check(not slow, f"seconds: {o}", "profile the slow read")


@data_case("S1-DATA-075", "One stock's whole history reads quickly and whole", "frame_compat('RELIANCE') finishes within 5 s and holds a "
           "row for at least 98% of the sessions since its first bar (api.py:162-175)", angle="performance", severity="low")
def one_stock(ctx: Context) -> None:
    o = q(ctx, """
        import time
        s = time.perf_counter(); f = md.frame_compat("RELIANCE"); t = round(time.perf_counter() - s, 2)
        days = len(cal.sessions_between(day_before(f.Date.min()), last)) if len(f) else 0
        out = {"s": t, "rows": len(f), "sessions": days}
    """)
    if not o["rows"]:
        raise Skip("RELIANCE is not in the store")
    check(o["s"] <= 5 and o["rows"] >= 0.98 * o["sessions"], f"{o['rows']} rows of {o['sessions']} sessions in {o['s']} s",
          "a slow read or a gappy history for the largest stock")
