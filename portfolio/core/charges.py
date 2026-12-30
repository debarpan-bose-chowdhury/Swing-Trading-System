"""Angel One's charges as the portfolio's charge model. NSE delivery comes from the rates in the costs block of the file the
config's costsFile names (portfolio/config/costs.json: the one cost model, which the daily run and the backtest use too); every other segment
(BSE delivery, intraday, futures and options, currency, commodities) from the portfolio config's segmentCosts, Angel One's
published rates, which add only what differs and take brokerage, SEBI, GST and DP from the costs block.
The NSE delivery formula and the slippage of a simulated fill have their one home here (the portfolio imports nothing from
app/, ADR 0011; the app and the backtest import this module).

Angel One charges brokerage per executed order, not per fill, and DP per scrip and day: a sale filled in three tradebook rows of one
order pays one brokerage minimum and one DP charge, and two orders pay two brokerages and one DP charge. The charges of a (ticker,
day, side) group are split across its rows in proportion to value, the last row taking the remainder so the rows add up to the
group's charge exactly.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from numbers import Real

RATES = ("sttPct", "nseTxnPct", "ipftPct", "sebiPct", "stampBuyPct", "gstPct", "dpSellInr", "dpGstPct")
BROKERAGE = ("flatInr", "pct", "minInr")
# Well above any rate charged on a trade's value, and below the same rate typed in percent (STT of 0.1% is 0.001, not 0.1). GST may be
# any fraction. brokerage.pct: SEBI's ceiling for brokerage.
HIGHEST = {"sttPct": 0.01, "nseTxnPct": 0.001, "ipftPct": 0.001, "sebiPct": 0.001, "stampBuyPct": 0.01, "brokerage.pct": 0.025}
MAX_SLIPPAGE_BPS = 1000  # 10% a side: a stress test may set tens of times today's 10 to 50 bps


def check_costs(c: object, where: str, groups: Iterable[str] | None = None) -> None:
    """The cost model (costs.json's costs block, after any overlay): every rate and brokerage key present as a finite number of 0 or more,
    each rate (a key ending in Pct, and brokerage.pct) a fraction below 1 (100%) and, on a trade's value, at most HIGHEST, brokerage.minInr
    at most flatInr, slippageBpsPerSide an object of numbers from 0 to MAX_SLIPPAGE_BPS with one for each size group in groups and no other (when given),
    asOf an ISO date, nothing else. ValueError naming `where` and every faulty key, so
    a bad rate stops the run instead of feeding sizing, simulated fills and the risk review."""
    if not isinstance(c, Mapping):
        raise ValueError(f"{where}: the cost model must be an object")
    bad: list[str] = []

    def number(key: str, v: object) -> None:
        if isinstance(v, bool) or not isinstance(v, Real) or not (math.isfinite(v) and v >= 0):
            bad.append(f"{key}={v!r} (a finite number of 0 or more)")
        elif key.lower().endswith("pct") and v >= 1:
            bad.append(f"{key}={v!r} (a rate below 1, which is 100%)")
        elif v > HIGHEST.get(key, math.inf):
            bad.append(f"{key}={v!r} (a fraction of at most {HIGHEST[key]:g}, which is {HIGHEST[key]:.1%})")
        elif key.startswith("slippageBpsPerSide.") and v > MAX_SLIPPAGE_BPS:
            bad.append(f"{key}={v!r} (at most {MAX_SLIPPAGE_BPS} basis points, which is {MAX_SLIPPAGE_BPS / 10_000:.0%})")

    for k in RATES:
        number(k, c.get(k)) if k in c else bad.append(f"{k} missing")
    b = c.get("brokerage")
    if not isinstance(b, Mapping):
        bad.append("brokerage missing (an object of flatInr, pct and minInr)")
    else:
        for k in BROKERAGE:
            number(f"brokerage.{k}", b.get(k)) if k in b else bad.append(f"brokerage.{k} missing")
        bad += [f"brokerage.{k}: unknown key" for k in b if k not in BROKERAGE]
        if not any(x.startswith("brokerage.") for x in bad) and b["minInr"] > b["flatInr"]:
            bad.append(f"brokerage.minInr={b['minInr']!r} (at most brokerage.flatInr, {b['flatInr']!r}: the flat fee is the most an order pays)")
    sl = c.get("slippageBpsPerSide")
    if not isinstance(sl, Mapping):
        bad.append("slippageBpsPerSide missing (an object of bps per size group)")
    else:
        for k, v in sl.items():
            number(f"slippageBpsPerSide.{k}", v)
        bad += [f"slippageBpsPerSide.{k}: no such size group" for k in sl if groups and k not in groups]
        bad += [f"slippageBpsPerSide.{g} missing (bps for every size group)" for g in (groups or ()) if g not in sl]
    if "asOf" in c and not iso_date(c["asOf"]):
        bad.append(f"asOf={c['asOf']!r} (a date as text, YYYY-MM-DD)")
    bad += [f"{k}: unknown key" for k in c if k not in (*RATES, "brokerage", "slippageBpsPerSide", "asOf")]
    if bad:
        raise ValueError(f"{where}: " + "; ".join(bad))


def iso_date(text: object) -> bool:
    try:
        return isinstance(text, str) and date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def _side(c: Mapping, n: float, buy: bool) -> float:
    """Exchange charges for one executed order of notional n, plus GST (DP is added by the caller)."""
    b = c["brokerage"]
    brokerage = max(min(b["flatInr"], b["pct"] * n), b["minInr"])
    exchange = n * (c["nseTxnPct"] + c["sebiPct"] + c["ipftPct"])
    return brokerage + exchange + c["gstPct"] * (brokerage + exchange) + n * c["sttPct"] + (n * c["stampBuyPct"] if buy else 0.0)


def buy_charges(c: Mapping, n: float) -> float:
    return _side(c, n, True)


def sell_charges(c: Mapping, n: float) -> float:
    """Sell side including the DP charge (one sell per scrip per day)."""
    return _side(c, n, False) + c["dpSellInr"] * (1 + c["dpGstPct"])


def slippage(c: Mapping, bucket: str, n: float) -> float:
    """One side's slippage on notional n for a cap bucket (slippageBpsPerSide; a bucket not listed has none): what a simulated
    fill (the shadow, the paper entries and a backtest's fixed model) adds to its price."""
    return c["slippageBpsPerSide"].get(bucket, 0) / 10000 * n


def segment_charges(c: Mapping, rates: Mapping, side: str, n: float, orders: int, exchange: str) -> float:
    """Charges of a side of `orders` executed orders worth n in total, in a segment other than NSE delivery (the portfolio
    config's segmentCosts, Angel One's published rates). rates: that segment's block. Brokerage is the costsFile's model
    (`brokerage: equity`: the lower of flatInr and pct of n, at least minInr, an order) or flatInr an order (`brokerage: flat`);
    exchange charges at the exchange's rate (txnPct by exchange; NSE equity at the costsFile's nseTxnPct); STT or CTT per side;
    stamp duty on buys; SEBI fees (the costsFile's sebiPct) and IPFT; GST on brokerage, exchange charges, SEBI and IPFT; DP on a delivery sale."""
    b = c["brokerage"]
    if rates["brokerage"] == "equity":
        per = n / orders if orders else 0.0
        brokerage = orders * max(min(b["flatInr"], b["pct"] * per), b["minInr"])
    else:
        brokerage = orders * b["flatInr"]
    txn = rates["txnPct"][exchange] if exchange in rates["txnPct"] else c["nseTxnPct"]  # NSE equity: the costs block's own rate
    fees = n * (txn + c["sebiPct"] + rates.get("ipftPct", 0.0))
    stt = n * rates.get("sttBuyPct" if side == "BUY" else "sttSellPct", 0.0)
    stamp = n * rates.get("stampBuyPct", 0.0) if side == "BUY" else 0.0
    dp = c["dpSellInr"] * (1 + c["dpGstPct"]) if side == "SELL" and rates.get("dpOnSell") else 0.0
    return brokerage + fees + c["gstPct"] * (brokerage + fees) + stt + stamp + dp


class Charges:
    def __init__(self, cost_cfg: Mapping, segments: Mapping | None = None):
        """cost_cfg: the "costs" block of the costsFile (NSE delivery, the strategy's own model). segments: the portfolio config's
        segmentCosts (every other segment and exchange; None: NSE delivery only)."""
        self.c = cost_cfg
        self.segments = segments or {}

    def total(self, side: str, value: float) -> float:
        """The NSE delivery charges of one order (BUY or SELL, value in rupees): what a strategy counts when it sizes its buys (the
        Strategy SDK's ctx.charge), in a backtest and in the daily run alike."""
        if side == "BUY":
            return buy_charges(self.c, value)
        if side == "SELL":
            return sell_charges(self.c, value)
        raise ValueError(f"side {side!r}: expected BUY or SELL")

    def group_total(self, side: str, rows: Sequence[Mapping]) -> float:
        """The charges of one (ticker, day, side) group, brokerage an order (each distinct order id) at a time, as Angel One bills it:
        delivery from the costsFile's model (its rows with no order id are one order, and a sale pays one DP charge a day), any other
        segment from segmentCosts."""
        if side not in ("BUY", "SELL"):
            raise ValueError(f"side {side!r}: expected BUY or SELL")
        whole = sum(int(r["qty"]) * float(r["price"]) for r in rows)
        segment, exchange = str(rows[0].get("segment") or "DELIVERY"), str(rows[0].get("exchange") or "NSE")
        if segment == "DELIVERY" and exchange == "NSE":
            return self._delivery(self.c, side, rows)
        rates = self.segments.get(segment)
        equity_nse = exchange == "NSE" and segment in ("DELIVERY", "INTRADAY")
        if rates is None or not (exchange in rates.get("txnPct", {}) or equity_nse):
            raise ValueError(f"no charges for segment {segment} on {exchange}: add it to the portfolio config's segmentCosts")
        if segment == "DELIVERY":  # the same model on another exchange: only the exchange charge differs
            c = {**self.c, "nseTxnPct": rates["txnPct"][exchange]}
            return self._delivery(c, side, rows)
        orders = len({str(r.get("order_id") or i) for i, r in enumerate(rows)})
        return segment_charges(self.c, rates, side, whole, orders, exchange)

    @staticmethod
    def _delivery(c: Mapping, side: str, rows: Sequence[Mapping]) -> float:
        orders: dict[str, float] = {}
        for r in rows:
            key = str(r.get("order_id") or "")
            orders[key] = orders.get(key, 0.0) + int(r["qty"]) * float(r["price"])
        dp = c["dpSellInr"] * (1 + c["dpGstPct"]) if side == "SELL" else 0.0
        return sum(_side(c, n, side == "BUY") for n in orders.values()) + dp

    def group(self, side: str, rows: Sequence[Mapping], booked: Sequence[float | None] | None = None) -> list[float]:
        """The charges of each row (qty, price, and segment, exchange, order_id when not NSE delivery) of one (ticker, day, side)
        group, in order, shared by value. booked: for each row the charges already recorded for it, or None for a new row (a sync
        rerun the same day, after more fills of the group came in): a booked row keeps its charges, and the new rows share the
        group's total less what is booked, not below 0, so the day's charges still add up and the stored fills stay as they were."""
        booked = list(booked) if booked is not None else [None] * len(rows)
        if len(booked) != len(rows):
            raise ValueError(f"booked: {len(booked)} entries for {len(rows)} rows")
        new = [i for i, b in enumerate(booked) if b is None]
        if not new:
            return [float(b) for b in booked]
        left = max(0.0, self.group_total(side, rows) - sum(float(b) for b in booked if b is not None))
        values = [int(rows[i]["qty"]) * float(rows[i]["price"]) for i in new]
        whole = sum(values)
        shares = [left * v / whole for v in values[:-1]] if whole > 0 else [0.0] * (len(values) - 1)
        out = [float(b) if b is not None else 0.0 for b in booked]
        for i, share in zip(new, [*shares, left - sum(shares)], strict=True):
            out[i] = share
        return out
