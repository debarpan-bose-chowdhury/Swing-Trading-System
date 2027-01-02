"""Suite 12: the computer was off, late, or asked twice. A laptop sleeps, wakes at any hour, misses days and runs its evening's jobs in the
wrong order; and the repairs made for suite 11 must act when they are needed and stay silent when they are not.

Plan, 500 cases (the prefix names the module):
- clock (S12-CLK, 88): which session a try belongs to, which try is the last one, and what the health checks expect, at any hour.
- catchup (S12-CAT, 110): the store after missed evenings: it ends as if every update had run, and names what can't be had any more.
- missed (S12-MIS, 138): the portfolio record when its daily sync was missed: trades, dividends, splits and bonuses of the days between.
- repairs (S12-REP, 82): suite 11's repairs: they act once when something is lost and do nothing when nothing is.
- evening (S12-EVE, 82): the evening's run and its evaluation late, early, twice or in the wrong order: one set of orders, one value.
"""

from tests.campaign.suite_012 import catchup, clock, evening, missed, repairs  # noqa: F401 - importing a module registers its cases
