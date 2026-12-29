"""Suite 1: the first full pass, one module per area, built while each area's files were reviewed (doc in each module)."""

from tests.campaign.suite_001 import (  # noqa: F401 - importing a module registers its cases
    backtest,
    engine,
    evaluator,
    hpo_sdk,
    marketdata,
    marketdata_data,
    portfolio,
    risk,
    system,
)
