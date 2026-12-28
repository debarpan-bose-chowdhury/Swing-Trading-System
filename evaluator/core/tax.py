"""The one capital-gains tax rule, for the live estimate and the backtest's post-tax curve alike (Deba, 28 Dec 2026: the tax rule lives
in the Evaluator and asks the portfolio for the lot facts). An estimate, not tax advice.

Inputs are realised FIFO pieces (portfolio.api.fifo_pieces for fills; the live record's journal rows the same shape): one row per
(buy lot, sale) with buy_date, sell_date, qty, pnl (net of both sides' charges), long (the lot's holding period, the portfolio's
rule) and, where known, buy_price and sell_price. The taxed gain is the net P&L with the securities transaction tax added back
(stt_pct of each side's turnover): the law allows STT as no cost of a capital gain (section 48). Before 28 Dec 2026 the backtest
left it deducted, so its tax was slightly too low; the P&L figures stay net of it.

Rates come from the dated schedule (evaluator/config.json tax.schedule) by sale date. Within a financial year: short-term losses
offset long-term gains, long-term losses offset nothing, the long-term exemption applies once per year (against the lowest-rate
gains first) with the exemption and cess of the row in force at the year's end (31 March), and tax = gains x the sale-date rates.
The backtest takes each year's tax off its equity curve on the year's last simulated day.

Not modelled: surcharge, loss carry-forward, the 31-Jan-2018 grandfathering of old holdings, dividend income tax, indexation,
business-income treatment and the renumbered sections of the Income-tax Act 2025.
"""

from collections.abc import Callable
from datetime import date

import numpy as np
import pandas as pd

NOTE = ("Estimate only, not tax advice. Securities transaction tax is added back to the gain, as section 48 has it. Dividends (taxed "
        "at your slab rate), surcharge, loss carry-forward, indexation, business-income treatment and the renumbered sections of "
        "the Income-tax Act 2025 are not modelled.")
TRUSTED = ("FILLS", "MANUAL_VERIFIED")  # the live journal rows whose dates and prices the estimate trusts
NEAR_DAYS = 56  # an open lot this close to its first anniversary is named (a sale a little later is taxed at the long-term rate)
RATE_KEYS = ("stcgPct", "ltcgPct", "ltcgExemptionInr", "cessPct")
NO_TAX = {"netShortTermGainInr": 0.0, "netLongTermGainInr": 0.0, "stcgTaxInr": 0.0, "ltcgTaxInr": 0.0, "cessInr": 0.0, "taxInr": 0.0}


def fy(day: str) -> str:
    """Financial year (April to March) of an ISO date, e.g. 2026-10-02 -> '2026-27'."""
    start = int(day[:4]) - (int(day[5:7]) < 4)
    return f"{start}-{(start + 1) % 100:02d}"


def row_at(schedule: list[dict], day: str) -> dict:
    """The schedule row in force on `day` (the first row for earlier dates)."""
    return next((r for r in reversed(schedule) if r["from"] <= day), schedule[0])


def gains(pieces: pd.DataFrame, stt_pct: float) -> pd.Series:
    """Each piece's taxed gain: its net P&L with the STT of both sides added back (pieces without prices: the P&L as it is)."""
    pnl = pieces.pnl.astype(float)
    if not stt_pct or not {"buy_price", "sell_price"} <= set(pieces.columns):
        return pnl
    return pnl + stt_pct * pieces.qty.astype(float) * (pieces.buy_price.astype(float) + pieces.sell_price.astype(float))


def _scaled(weights: dict[int, float], total: float) -> dict[int, float]:
    """weights (positive gains per schedule row) scaled to sum to `total`."""
    s = sum(weights.values())
    return {k: v * total / s for k, v in weights.items()} if s > 0 and total > 0 else {}


def _positive_by_row(part: pd.DataFrame) -> dict[int, float]:
    return part[part.gain > 0].groupby("row").gain.sum().to_dict()


def assess(pieces: pd.DataFrame, schedule: list[dict], stt_pct: float = 0.0) -> dict[str, dict]:
    """{financial year: report} with the estimated tax of every year that has a sale. stt_pct: the delivery STT rate of each side
    (the portfolio's cost model sttPct; 0 for a sale with no charges, such as the buy-and-hold benchmark). netLongTermGainInr is
    the year's net long-term figure as it is (a net loss stays negative; it offsets nothing)."""
    out = {}
    if pieces.empty:
        return out
    pieces = pieces.assign(gain=gains(pieces, stt_pct), fy=[fy(d) for d in pieces.sell_date],
                           row=[schedule.index(row_at(schedule, d)) for d in pieces.sell_date])
    for year, g in pieces.groupby("fy"):
        end = row_at(schedule, f"{int(year[:4]) + 1}-03-31")
        long_rows = g.long.astype(bool)
        st_all, lt_all = g[~long_rows], g[long_rows]
        st, lt = float(st_all.gain.sum()), float(lt_all.gain.sum())
        if st < 0 < lt:
            lt, st = max(lt + st, 0.0), 0.0
        st = max(st, 0.0)  # long-term losses never offset short-term gains
        st_tax = sum(schedule[i]["stcgPct"] * v for i, v in _scaled(_positive_by_row(st_all), st).items())
        lt_parts, exemption = _scaled(_positive_by_row(lt_all), lt), end["ltcgExemptionInr"]
        for i in sorted(lt_parts, key=lambda i: schedule[i]["ltcgPct"]):  # the exemption absorbs the lowest-rate gains first
            used = min(exemption, lt_parts[i])
            lt_parts[i] -= used
            exemption -= used
        lt_tax = sum(schedule[i]["ltcgPct"] * v for i, v in lt_parts.items())
        cess = end["cessPct"] * (st_tax + lt_tax)
        out[year] = {"fy": year, "estimate": True, "realisedNetPlInr": round(float(g.pnl.astype(float).sum()), 2),
                     "netShortTermGainInr": round(st, 2), "netLongTermGainInr": round(lt, 2), "stcgTaxInr": round(st_tax, 2),
                     "ltcgTaxInr": round(lt_tax, 2), "cessInr": round(cess, 2), "taxInr": round(st_tax + lt_tax + cess, 2)}
    return out


def post_tax_curve(nav: pd.DataFrame, taxes: dict[str, dict]) -> pd.Series:
    """nav (date, nav columns) minus the cumulative tax, each year's tax taken on its financial year's last simulated day."""
    dates = list(nav.date)
    cum = pd.Series(0.0, index=dates)
    for year, rep in taxes.items():
        due = f"{int(year[:4]) + 1}-03-31"
        day = next((d for d in reversed(dates) if d <= due), dates[0])
        if day <= dates[-1] and (day >= dates[0]):
            cum[cum.index >= day] += rep["taxInr"]
    return pd.Series(nav.nav.to_numpy(float), index=dates) - cum


def buy_and_hold_after_tax(curve: pd.Series, start: str, end: str, schedule: list[dict], *, capital: float,
                           is_long: Callable[[str, str], bool]) -> pd.Series:
    """A buy-and-hold of `curve` (a total-return index, indexed by ISO date) from `start` to `end`, after capital-gains tax.

    Buys `capital` INR worth at the curve's first value on or after `start`, holds, and sells at its last value on or before
    `end`, with no charges (so no STT to add back). `capital` is required (keyword-only, no default): the long-term exemption is in
    INR, so the gain must be on the run's scale. The sale is one piece passed to `assess`, short- or long-term by is_long (the
    portfolio's holding-period rule): the rates of the row in force on the sale date, the exemption and cess of its financial
    year's end. The tax is deducted once, on the last day; before that day the series equals curve x units."""
    s = curve[(curve.index >= start) & (curve.index <= end)].astype(float)
    if s.empty:
        raise ValueError(f"the curve has no value between {start} and {end}")
    buy_day, sell_day = s.index[0], s.index[-1]
    units = capital / s.iloc[0]
    held = s * units
    piece = pd.DataFrame([{"ticker": "BUY_AND_HOLD", "buy_date": buy_day, "sell_date": sell_day, "qty": units,
                           "pnl": float(held.iloc[-1] - held.iloc[0]), "long": is_long(buy_day, sell_day)}])
    held.iloc[-1] -= sum(rep["taxInr"] for rep in assess(piece, schedule).values())
    return held


def is_date(text: object) -> bool:
    """An ISO date (YYYY-MM-DD); a journal's UNKNOWN entry date is not."""
    try:
        date.fromisoformat(str(text))
        return True
    except ValueError:
        return False


def estimate(journal: pd.DataFrame, schedule: list[dict], navs: pd.DataFrame, open_positions: list[dict], asof: str, *, stt_pct: float,
             is_long: Callable[[str, str], bool], anniversary: Callable[[date], date]) -> dict[str, dict]:
    """The live estimate: {fy: report} for every financial year with trusted journal rows, plus the current year (with the open lots
    near their first anniversary). journal: the live record's realised lot pieces (trade_id, ticker, entry_date, exit_date, qty,
    entry_price, exit_price, net_pl, source); only TRUSTED rows count, and a row without a real entry or exit date is listed, not
    taxed. navs: the record's NAV rows (date, nav). open_positions: {ticker, entry_date, avg, close} of each held stock. The tax is
    assess's, on the dated schedule."""
    rows = journal[journal.source.isin(TRUSTED)]
    known = rows[np.array([is_date(e) and is_date(x) for e, x in zip(rows.entry_date, rows.exit_date, strict=True)], dtype=bool)]
    excluded = sorted(set(rows.trade_id) - set(known.trade_id))
    pieces = pd.DataFrame({"buy_date": known.entry_date.astype(str), "sell_date": known.exit_date.astype(str), "qty": known.qty.astype(float),
                           "pnl": known.net_pl.astype(float), "buy_price": known.entry_price.astype(float),
                           "sell_price": known.exit_price.astype(float),
                           "long": [is_long(e, x) for e, x in zip(known.entry_date, known.exit_date, strict=True)]})
    taxed, gain = assess(pieces, schedule, stt_pct), gains(pieces, stt_pct)
    years = np.array([fy(d) for d in pieces.sell_date], dtype=object)
    days_to = lambda p: (anniversary(date.fromisoformat(p["entry_date"])) - date.fromisoformat(asof)).days  # noqa: E731 - two uses below
    near = [{"ticker": p["ticker"], "entryDate": p["entry_date"], "daysToTwelveMonths": days_to(p), "unrealisedGainPct": round(p["close"] / p["avg"] - 1, 4)}
            for p in open_positions if is_date(p["entry_date"]) and 0 <= days_to(p) <= NEAR_DAYS]
    out = {}
    for year in sorted(set(years) | {fy(asof)}):
        mine = years == year
        long_rows = pieces.long[mine].astype(bool).to_numpy()
        short, long = gain[mine][~long_rows], gain[mine][long_rows]
        total = float(pieces.pnl[mine].sum())
        year_navs = navs[np.array([fy(d) == year for d in navs.date], dtype=bool)].nav
        avg_nav = float(year_navs.mean()) if len(year_navs) else None
        t = taxed.get(year, NO_TAX)
        after = total - t["taxInr"]
        out[year] = {"fy": year, "estimate": True, "note": NOTE,
                     "rates": {k: row_at(schedule, f"{int(year[:4]) + 1}-03-31")[k] for k in ("from", *RATE_KEYS)},
                     "shortTerm": {"gainsInr": round(float(short[short > 0].sum()), 2), "lossesInr": round(float(short[short < 0].sum()), 2)},
                     "longTerm": {"gainsInr": round(float(long[long > 0].sum()), 2), "lossesInr": round(float(long[long < 0].sum()), 2)},
                     "netShortTermGainInr": t["netShortTermGainInr"], "netLongTermGainInr": max(t["netLongTermGainInr"], 0.0),
                     **{k: t[k] for k in ("stcgTaxInr", "ltcgTaxInr", "cessInr")},
                     "estimatedTaxInr": t["taxInr"], "realisedNetPlInr": round(total, 2), "postTaxPlInr": round(after, 2),
                     "postTaxPctOfAvgNav": round(after / avg_nav, 4) if avg_nav else None,
                     "excludedUnknownEntryDate": excluded, "nearTwelveMonth": near if year == fy(asof) else []}
    return out
