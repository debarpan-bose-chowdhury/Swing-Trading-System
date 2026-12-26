"""The suite's shared fixtures: block_network keeps every test offline, and every test starts with MARKETDATA_HOME at an empty
temp folder and no MARKETDATA_CONFIG, so code that opens the default market data store never reads a real one (a test that needs
a store writes its own and points MARKETDATA_HOME at it), and STRATEGY_HOME at a copy of the sample strategy."""

import pytest

from tests.netguard import block_network  # noqa: F401 (an autouse fixture, used by being imported here)


@pytest.fixture(autouse=True)
def _no_real_market_data(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("MARKETDATA_HOME", str(tmp_path_factory.mktemp("no-market-data")))
    monkeypatch.delenv("MARKETDATA_CONFIG", raising=False)


@pytest.fixture(scope="session")
def _sample_home(tmp_path_factory):
    """A STRATEGY_HOME with a copy of examples/momentum_rotation (strategies live outside the repository)."""
    from tests.strategy_home import home_with_sample  # noqa: PLC0415 - read when the first test asks for the home

    return home_with_sample(tmp_path_factory.mktemp("strategy-home"))


@pytest.fixture(autouse=True)
def _strategy_home(_sample_home, monkeypatch):
    monkeypatch.setenv("STRATEGY_HOME", str(_sample_home))
