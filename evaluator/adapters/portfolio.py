"""What the Evaluator asks the portfolio (portfolio.api only): the FIFO lot pieces of a fill list, the holding-period rule and the
delivery STT rate of the cost model. Imported lazily, so the Evaluator's core stays free of the portfolio."""

from datetime import date

import pandas as pd


def pieces(fills: pd.DataFrame) -> pd.DataFrame:
    from portfolio.api import fifo_pieces

    return fifo_pieces(fills)


def is_long(buy_day: str, sell_day: str) -> bool:
    from portfolio.api import holding_is_long

    return holding_is_long(buy_day, sell_day)


def anniversary(day: date) -> date:
    from portfolio.api import anniversary as first_anniversary

    return first_anniversary(day)


def stt_pct() -> float:
    from portfolio.api import cost_model

    return float(cost_model()["sttPct"])
