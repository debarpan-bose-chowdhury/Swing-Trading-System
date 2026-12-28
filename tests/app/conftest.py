"""The suite's shared fixtures: block_network keeps every test offline, and a stage run's log handlers don't outlive its test."""

import logging

import pytest

from tests.netguard import block_network  # noqa: F401 (an autouse fixture, used by being imported here)


@pytest.fixture(autouse=True)
def fileio_log_detached():
    """app.services.stage gives app.fileio's logger the running stage's handlers (a stale lock taken over is logged with the stage). A
    stage run in one test must not leave them to a later test, whose take-over would reopen the closed log file, folder and all."""
    yield
    logging.getLogger("app.fileio").handlers.clear()
