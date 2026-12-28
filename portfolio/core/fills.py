"""Filling one order at a session's open: the execution rule every simulated portfolio shares (the shadow and paper portfolios,
services.simulate, and the backtest broker): the open plus slippage, a sell capped at what is held, a buy shrunk until it and its
charges fit in cash. Pure (the standard library and the cost model)."""

import math

from portfolio.core import charges as charge_model


def fill_action(c: dict, action: dict, open_price: float | None, cash: float, held: int,
                bps: float | None = None) -> tuple[dict | None, str | None]:
    """Fill one action at open_price plus slippage and charges; pure. A sell is capped at held, a buy shrinks until it and its charges
    fit in cash. Returns ({qty, price (rounded to 4), charges, cash_delta (from the unrounded price)} or None, warning or None).
    bps overrides the slippage fraction (the backtest's size-based model); None is the bucket's fixed costs.slippage."""
    t, side = action["ticker"], action["side"]
    if open_price is None or not math.isfinite(open_price) or open_price <= 0:
        return None, f"SHADOW_NO_OPEN:{t}"
    if bps is None:
        bps = charge_model.slippage(c, action["bucket"], 1.0)
    price = open_price * (1 + bps) if side == "BUY" else open_price * (1 - bps)
    qty, warning = int(action["qty"]), None
    if side == "SELL":
        qty = min(qty, held)
    else:
        qty = min(qty, math.floor(cash / price))
        while qty and qty * price + charge_model.buy_charges(c, qty * price) > cash:
            qty -= 1
        if qty < action["qty"]:
            warning = f"SHADOW_SHORTFALL:{t}"
    if qty <= 0:
        return None, warning
    n = qty * price
    charges = charge_model.sell_charges(c, n) if side == "SELL" else charge_model.buy_charges(c, n)
    return {"qty": qty, "price": round(price, 4), "charges": charges, "cash_delta": n - charges if side == "SELL" else -(n + charges)}, warning
