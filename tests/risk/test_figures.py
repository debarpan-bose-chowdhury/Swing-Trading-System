"""core.figures.risk_figures (risk.api.risk_figures): the risk manager's figures filled into a signal from the review, the daily run's and
the backtest's one implementation."""

import pytest

from risk.api import risk_figures
from risk.core.manager import review
from tests.risk.factory import account, buy, facts, held


def test_the_review_fills_the_ladder_drawdown_and_exposure_and_keeps_the_rest():
    acc = account()
    rv = review(acc, [buy("AAA", 300)], facts(holdings=[held("BBB", 1000)]))
    sig = {"asOf": "2026-09-21", "nav": {"navInr": 1_000_000.0}, "exposure": {"regimeCap": 0.6}, "actions": []}
    out = risk_figures(sig, rv, acc)
    lim, dd = rv.limits, rv.limits.drawdown
    assert out["asOf"] == "2026-09-21" and out["actions"] == [] and sig == {"asOf": "2026-09-21", "nav": {"navInr": 1_000_000.0},
                                                                          "exposure": {"regimeCap": 0.6}, "actions": []}
    assert out["ladder"] == {"rung": dd.rung, "maxInvestedPct": dd.cap, "reRiskEligible": None, "flatLocked": dd.locked}
    assert out["nav"] == {"navInr": 1_000_000.0, "peakIndex": dd.peak, "drawdownPct": dd.drawdown_pct}
    heat = acc.heat_cap_pct * lim.base_inr - lim.heat_room_inr
    assert out["exposure"] == {"regimeCap": 0.6, "ladderCap": dd.cap, "finalCap": min(0.6, lim.invested_cap_pct),
                               "heatPct": pytest.approx(round(heat / lim.base_inr, 4)), "heatCapPct": acc.heat_cap_pct}


def test_no_regime_cap_reads_as_fully_invested():
    acc = account()
    rv = review(acc, [], facts(holdings=[held("BBB", 1000)]))
    assert risk_figures({}, rv, acc)["exposure"]["finalCap"] == min(1.0, rv.limits.invested_cap_pct)
