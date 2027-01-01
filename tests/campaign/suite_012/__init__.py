"""Suite 12: the computer was off, late, or asked twice. A laptop sleeps, wakes at any hour, misses days and runs its evening's jobs in the
wrong order; and the repairs made for suite 11 must act when they are needed and stay silent when they are not.

Plan, 500 cases (the prefix names the module):
- clock (S12-CLK, 100): which session a try belongs to, which try is the last one, and what the health checks expect, at any hour.
"""

from tests.campaign.suite_012 import clock  # noqa: F401 - importing a module registers its cases
