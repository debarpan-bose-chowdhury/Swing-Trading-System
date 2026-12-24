"""The suite's shared fixtures: block_network keeps every test offline."""

from tests.netguard import block_network  # noqa: F401 (an autouse fixture, used by being imported here)
