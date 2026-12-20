"""The suite's shared fixtures: block_network keeps every test offline (CONVENTIONS §10). Each test still fakes its sources; this
makes a test that forgets to fail instead of reaching NSE, SmartAPI, Yahoo or niftyindices.com."""

from tests.netguard import block_network  # noqa: F401 (an autouse fixture, used by being imported here)
