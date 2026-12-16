"""The suite's shared fixtures: block_network keeps every test offline, and every test starts with MARKETDATA_HOME at an empty
temp folder and no MARKETDATA_CONFIG, so code that opens the default market data store never reads a real one (a test that needs
a store writes its own and points MARKETDATA_HOME at it)."""

import pytest

from tests.netguard import block_network  # noqa: F401 (an autouse fixture, used by being imported here)


@pytest.fixture(autouse=True)
def _no_real_market_data(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("MARKETDATA_HOME", str(tmp_path_factory.mktemp("no-market-data")))
    monkeypatch.delenv("MARKETDATA_CONFIG", raising=False)
