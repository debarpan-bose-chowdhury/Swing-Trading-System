"""Suite 2: aimed at the defects of suite 1 (doc/campaign/findings.md), one module per theme."""

from tests.campaign.suite_002 import (  # noqa: F401 - importing a module registers its cases
    commands,
    figures,
    money,
    orders,
    prices,
    settings,
)
